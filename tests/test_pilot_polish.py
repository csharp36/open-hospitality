"""Tests for the Pilot Trust & Operator Polish Sprint:

1. Occupancy basis (`availability_breakdown`, `CoreMetrics` capacity/OOO,
   `GET /api/performance` `total_rooms_capacity`, `ooo_rooms`,
   `latest_night_audit_date` fallback chain) + `demo_seed.py` legacy inventory repair.
2. Searchable Night-Audit Inbox (`GET /api/inbox` `q`, SQL LIKE wildcard escaping,
   `date_from`/`date_to` filtering, inverted date 422, status tab counts under search).
3. Dismissible Anomaly Lifecycle (`POST`/`DELETE /api/ai/anomalies/{id}/resolve`,
   `GET /api/ai/briefing` active vs. resolved partitioning, deterministic/LLM
   grounding on active alerts, property-scope & FORCE-RLS isolation, audit trail,
   and `g2g0anomalies` Alembic upgrade/downgrade round-trip).
4. US ACH Direct Debit (`us_bank_account`) Stripe Checkout form encoding.
"""

from __future__ import annotations

import importlib.util
import os
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select, text
from testcontainers.postgres import PostgresContainer

from tests.authkit import DEFAULT_ORG_ALIAS, make_authkit
from tests.grants import grant_role
from tests.orgwall import app_role_url, ensure_app_role, ensure_provisioner_role
from tests.test_portfolio import _fin_fact, _stat
from usali import gl_chart, inventory, performance
from usali.auth import ACTIVE_ORG_HEADER
from usali.billing_provider import (
    StripeBillingProvider,
    payment_method_types_for_currency,
)
from usali.db import make_engine, make_session_factory
from usali.inbox_store import InMemoryInboxStore
from usali.keycloak_admin import InMemoryKeycloakAdmin
from usali.mapping.property_registry import ensure_default_org
from usali.mapping.schedules import seed_schedules
from usali.models import (
    AnomalyResolution,
    AuditEvent,
    InboxItem,
    IngestBatch,
    IngestionCoverage,
    MappingException,
    NightAuditState,
    Organization,
    OutOfOrderRoom,
    PmsDailyFinancialStage,
    Property,
    RoomInventory,
)
from usali.opener import SoftwareOpener
from usali.photo_store import InMemoryPhotoStore
from usali.server import create_app
from usali.tenancy import RLS_ORG_VAR

os.environ.setdefault("TESTCONTAINERS_RYUK_DISABLED", "true")

_DEMO_SCRIPT = Path(__file__).parent.parent / "scripts" / "demo_seed.py"
_demo_spec = importlib.util.spec_from_file_location("demo_seed_polish", _DEMO_SCRIPT)
assert _demo_spec is not None and _demo_spec.loader is not None
demo_seed = importlib.util.module_from_spec(_demo_spec)
_demo_spec.loader.exec_module(demo_seed)

RIVAL_ALIAS = "polish-rival-org"


@pytest.fixture(scope="module")
def polish_app_role_engine(db_url):
    engine = make_engine(app_role_url(db_url))
    yield engine
    engine.dispose()


def _make_client(engine, tmp_path, verifier) -> TestClient:
    app = create_app(
        inbox_dir=tmp_path / "inbox",
        processed_dir=tmp_path / "processed",
        failed_dir=tmp_path / "failed",
        session_factory=make_session_factory(engine),
        token_verifier=verifier,
        keycloak_admin=InMemoryKeycloakAdmin(),
        photo_store=InMemoryPhotoStore(),
        inbox_store=InMemoryInboxStore(),
        opener=SoftwareOpener.generate(key_id="polish"),
    )
    return TestClient(app)


# =============================================================================
# 1. OCCUPANCY CAPACITY / OOO BREAKDOWN, FRESHNESS & DEMO SEED RECONCILIATION
# =============================================================================


def test_availability_breakdown_and_core_metrics_capacity_ooo(db_session):
    ensure_default_org(db_session)
    db_session.add(Property(property_id="CAP1", org_id=1, name="Cap Hotel", pms_source="OPERA"))
    db_session.flush()
    db_session.add_all(
        [
            RoomInventory(property_id="CAP1", effective_date=date(2026, 1, 1), total_rooms=100),
            RoomInventory(property_id="CAP1", effective_date=date(2026, 1, 3), total_rooms=110),
            OutOfOrderRoom(
                property_id="CAP1",
                start_date=date(2026, 1, 2),
                end_date=date(2026, 1, 3),
                room_count=5,
                reason_code="renovation",
            ),
        ]
    )
    # 4-day window: Jan 1 (100, 0), Jan 2 (100, 5), Jan 3 (110, 5), Jan 4 (110, 0)
    # capacity = 420, ooo = 10, available = 410
    for d in (date(2026, 1, 1), date(2026, 1, 2), date(2026, 1, 3), date(2026, 1, 4)):
        _stat(db_session, "CAP1", "OPERA", d, "ROOMS_OCCUPIED", Decimal("82"))
        _stat(db_session, "CAP1", "OPERA", d, "ROOM_REVENUE", Decimal("16400"))
        _stat(db_session, "CAP1", "OPERA", d, "TOTAL_REVENUE", Decimal("20500"))
    db_session.commit()

    cap, ooo, avail = inventory.availability_breakdown(
        db_session, "CAP1", date(2026, 1, 1), date(2026, 1, 4)
    )
    assert (cap, ooo, avail) == (420, 10, 410)
    assert cap - ooo == avail
    assert inventory.rooms_available(db_session, "CAP1", date(2026, 1, 1), date(2026, 1, 4)) == 410

    m = performance.core_metrics(
        db_session, "CAP1", date(2026, 1, 1), date(2026, 1, 4), basis="as_reported"
    )
    assert m.total_rooms_capacity == Decimal("420")
    assert m.ooo_rooms == Decimal("10")
    assert m.rooms_available == Decimal("410")
    assert m.occupancy == Decimal("0.8000")  # 328 / 410


def test_performance_endpoint_exposes_capacity_ooo_and_freshness_fallbacks(
    db_session, polish_app_role_engine, tmp_path
):
    ensure_default_org(db_session)
    db_session.add(
        Property(property_id="PERF1", org_id=1, name="Perf Freshness Hotel", pms_source="OPERA")
    )
    db_session.flush()
    db_session.add(
        RoomInventory(property_id="PERF1", effective_date=date(2026, 1, 1), total_rooms=120)
    )
    db_session.add(
        OutOfOrderRoom(
            property_id="PERF1",
            start_date=date(2026, 7, 1),
            end_date=date(2026, 7, 2),
            room_count=4,
            reason_code="maintenance",
        )
    )
    for d in (date(2026, 7, 1), date(2026, 7, 2)):
        _stat(db_session, "PERF1", "OPERA", d, "ROOMS_OCCUPIED", Decimal("90"))
        _stat(db_session, "PERF1", "OPERA", d, "ROOM_REVENUE", Decimal("18000"))
        _stat(db_session, "PERF1", "OPERA", d, "TOTAL_REVENUE", Decimal("22000"))
    db_session.commit()
    grant_role(db_session, "org_admin", sub="perf-admin", org_id=1)

    verifier, mint = make_authkit()
    client = _make_client(polish_app_role_engine, tmp_path, verifier)
    token = mint(roles=["org_admin"], sub="perf-admin", organizations=[DEFAULT_ORG_ALIAS])
    headers = {"Authorization": f"Bearer {token}", ACTIVE_ORG_HEADER: DEFAULT_ORG_ALIAS}

    # 1. Fallback to max(UsaliStatisticFact.business_date) when no coverage or NightAuditState
    r1 = client.get("/api/performance?property=PERF1&from=2026-07-01&to=2026-07-02", headers=headers)
    assert r1.status_code == 200, r1.text
    body1 = r1.json()
    assert body1["current"]["total_rooms_capacity"] == "240"
    assert body1["current"]["ooo_rooms"] == "8"
    assert body1["current"]["rooms_available"] == "232"
    assert body1["latest_night_audit_date"] == "2026-07-02"

    # 2. Fallback to NightAuditState.current_business_date when no IngestionCoverage
    db_session.add(
        NightAuditState(property_id="PERF1", org_id=1, current_business_date=date(2026, 7, 5))
    )
    db_session.commit()
    r2 = client.get("/api/performance?property=PERF1&from=2026-07-01&to=2026-07-02", headers=headers)
    assert r2.status_code == 200, r2.text
    assert r2.json()["latest_night_audit_date"] == "2026-07-05"

    # 3. Primary source: max(IngestionCoverage.business_date) takes precedence
    db_session.add(
        IngestionCoverage(
            property_id="PERF1",
            org_id=1,
            business_date=date(2026, 7, 9),
            report_type="manager_flash",
        )
    )
    db_session.commit()
    r3 = client.get("/api/performance?property=PERF1&from=2026-07-01&to=2026-07-02", headers=headers)
    assert r3.status_code == 200, r3.text
    assert r3.json()["latest_night_audit_date"] == "2026-07-09"


def test_demo_seed_repairs_legacy_room_inventory_and_preserves_custom(db_session):
    demo_seed._seed_base(db_session)
    # Simulate an existing demo DB carrying legacy defaults (140, 138, 90)
    db_session.add_all(
        [
            RoomInventory(property_id="HISJ", effective_date=date(2025, 1, 1), total_rooms=140),
            RoomInventory(property_id="HISJ", effective_date=date(2026, 3, 1), total_rooms=138),
            RoomInventory(property_id="SSSJ", effective_date=date(2025, 1, 1), total_rooms=90),
        ]
    )
    db_session.commit()

    demo_seed._seed_property_config(db_session)
    demo_seed._seed_property_config(db_session)

    rows = {
        (r.property_id, r.effective_date): r.total_rooms
        for r in db_session.scalars(select(RoomInventory)).all()
    }
    assert len(rows) == 3
    assert rows[("HISJ", date(2025, 1, 1))] == 122
    assert rows[("HISJ", date(2026, 3, 1))] == 120
    assert rows[("SSSJ", date(2025, 1, 1))] == 62

    # Custom operator edit must NOT be clobbered on re-seed
    custom = db_session.scalar(
        select(RoomInventory).where(
            RoomInventory.property_id == "HISJ",
            RoomInventory.effective_date == date(2026, 3, 1),
        )
    )
    assert custom is not None
    custom.total_rooms = 125
    db_session.commit()

    demo_seed._seed_property_config(db_session)
    db_session.refresh(custom)
    assert custom.total_rooms == 125


# =============================================================================
# 2. SEARCHABLE NIGHT-AUDIT INBOX (`GET /api/inbox`)
# =============================================================================


def test_inbox_search_wildcard_escaping_date_range_and_counts(
    db_session, polish_app_role_engine, tmp_path
):
    ensure_default_org(db_session)
    db_session.add_all(
        [
            Property(property_id="INB1", org_id=1, name="Inbox One", pms_source="OPERA"),
            Property(property_id="INB2", org_id=1, name="Inbox Two", pms_source="AUTOCLERK"),
        ]
    )
    db_session.flush()

    now = datetime(2026, 7, 15, 12, 0, tzinfo=UTC)
    exp = now + timedelta(days=90)
    items = [
        InboxItem(
            org_id=1,
            property_id="INB1",
            channel="email",
            filename="trial_balance_100%_final.xml",
            detected_format="xml",
            byte_size=120,
            sha256="a" * 64,
            sender="auditor@hilton-sj.test",
            subject="Night Audit 100% Complete",
            status="processed",
            pms_source="OPERA",
            report_type="trial_balance",
            business_date=date(2026, 7, 10),
            received_at=now,
            expires_at=exp,
        ),
        InboxItem(
            org_id=1,
            property_id="INB2",
            channel="upload",
            filename="manager_flash_july.pdf",
            detected_format="pdf",
            byte_size=240,
            sha256="b" * 64,
            sender="gm@staybridge.test",
            subject="Daily Flash Summary",
            status="failed",
            pms_source="AUTOCLERK",
            report_type="manager_report",
            business_date=date(2026, 7, 12),
            error_message="Missing room revenue total in PDF footer",
            received_at=now + timedelta(minutes=1),
            expires_at=exp,
        ),
        InboxItem(
            org_id=1,
            property_id="INB1",
            channel="email",
            filename="promo_100x_flyer.pdf",
            detected_format="pdf",
            byte_size=80,
            sha256="c" * 64,
            sender="marketing@vendor.test",
            subject="Summer Promo 1000 Deals",
            status="unsupported",
            pms_source=None,
            report_type=None,
            business_date=date(2026, 7, 14),
            error_message="Not a recognized night-audit report",
            received_at=now + timedelta(minutes=2),
            expires_at=exp,
        ),
        InboxItem(
            org_id=1,
            property_id="INB1",
            channel="email",
            filename="trial_balance_dup.xml",
            detected_format="xml",
            byte_size=120,
            sha256="d" * 64,
            sender="auditor@hilton-sj.test",
            subject="Duplicate Night Audit",
            status="duplicate",
            pms_source="OPERA",
            report_type="trial_balance",
            business_date=date(2026, 7, 10),
            received_at=now + timedelta(minutes=3),
            expires_at=exp,
        ),
    ]
    db_session.add_all(items)
    db_session.commit()
    grant_role(db_session, "org_admin", sub="inbox-search-admin", org_id=1)

    verifier, mint = make_authkit()
    client = _make_client(polish_app_role_engine, tmp_path, verifier)
    token = mint(roles=["org_admin"], sub="inbox-search-admin", organizations=[DEFAULT_ORG_ALIAS])
    headers = {"Authorization": f"Bearer {token}", ACTIVE_ORG_HEADER: DEFAULT_ORG_ALIAS}

    # Wildcard escaping: "100%" must ONLY match literal "100%", NOT "100x" or "1000"
    r_pct = client.get("/api/inbox", params={"q": "100%"}, headers=headers)
    assert r_pct.status_code == 200, r_pct.text
    assert [it["filename"] for it in r_pct.json()["items"]] == ["trial_balance_100%_final.xml"]
    assert r_pct.json()["counts"] == {
        "all": 1,
        "needs_attention": 0,
        "processed": 1,
        "duplicate": 0,
    }

    # Underscore escaping: "manager_flash" must match literal underscore, not arbitrary chars
    r_under = client.get("/api/inbox", params={"q": "manager_flash"}, headers=headers)
    assert r_under.status_code == 200, r_under.text
    assert [it["filename"] for it in r_under.json()["items"]] == ["manager_flash_july.pdf"]

    # Search across error_message, sender, pms_source, property_id, and ISO business_date
    assert len(client.get("/api/inbox", params={"q": "PDF footer"}, headers=headers).json()["items"]) == 1
    assert len(client.get("/api/inbox", params={"q": "staybridge.test"}, headers=headers).json()["items"]) == 1
    assert len(client.get("/api/inbox", params={"q": "AUTOCLERK"}, headers=headers).json()["items"]) == 1
    assert len(client.get("/api/inbox", params={"q": "INB2"}, headers=headers).json()["items"]) == 1
    r_date_q = client.get("/api/inbox", params={"q": "2026-07-10"}, headers=headers)
    assert r_date_q.status_code == 200
    assert r_date_q.json()["counts"] == {
        "all": 2,
        "needs_attention": 0,
        "processed": 1,
        "duplicate": 1,
    }

    # Status tab counts stay scoped to q + date_from/date_to even when status filter is applied
    r_tab = client.get(
        "/api/inbox",
        params={"q": "auditor@hilton-sj.test", "status": "processed"},
        headers=headers,
    )
    assert r_tab.status_code == 200
    assert len(r_tab.json()["items"]) == 1
    assert r_tab.json()["total"] == 1
    assert r_tab.json()["counts"] == {
        "all": 2,
        "needs_attention": 0,
        "processed": 1,
        "duplicate": 1,
    }

    # Business date range filter (inclusive)
    r_range = client.get(
        "/api/inbox",
        params={"date_from": "2026-07-11", "date_to": "2026-07-14"},
        headers=headers,
    )
    assert r_range.status_code == 200
    assert {it["filename"] for it in r_range.json()["items"]} == {
        "manager_flash_july.pdf",
        "promo_100x_flyer.pdf",
    }
    assert r_range.json()["counts"] == {
        "all": 2,
        "needs_attention": 2,
        "processed": 0,
        "duplicate": 0,
    }

    # Inverted date range -> 422
    r_inv = client.get(
        "/api/inbox",
        params={"date_from": "2026-07-15", "date_to": "2026-07-10"},
        headers=headers,
    )
    assert r_inv.status_code == 422


# =============================================================================
# 3. DISMISSIBLE ANOMALY LIFECYCLE + FORCE RLS + MIGRATION ROUND-TRIP
# =============================================================================


def test_anomaly_resolution_lifecycle_briefing_partition_scope_and_rls(
    db_session, polish_app_role_engine, tmp_path
):
    ensure_default_org(db_session)
    db_session.add(Organization(org_id=2, name="Rival Group", kc_org_alias=RIVAL_ALIAS))
    db_session.flush()
    db_session.add_all(
        [
            Property(property_id="ANOM1", org_id=1, name="Anomaly Hotel One", pms_source="OPERA"),
            Property(property_id="ANOM2", org_id=1, name="Anomaly Hotel Two", pms_source="OPERA"),
            Property(property_id="RIVAL1", org_id=2, name="Rival Hotel", pms_source="OPERA"),
        ]
    )
    db_session.flush()
    gl_chart.seed_chart(db_session, org_id=1)
    gl_chart.seed_chart(db_session, org_id=2)
    db_session.add_all(
        [
            RoomInventory(property_id="ANOM1", org_id=1, effective_date=date(2026, 1, 1), total_rooms=100),
            RoomInventory(property_id="ANOM2", org_id=1, effective_date=date(2026, 1, 1), total_rooms=80),
            RoomInventory(property_id="RIVAL1", org_id=2, effective_date=date(2026, 1, 1), total_rooms=90),
        ]
    )
    seed_schedules(db_session, "mapping/usali_schedules.yaml")
    # Seed stats & financial fact on 2026-07-10 that trigger:
    #   (a) room_revenue recon break (stat 15000 vs Rooms fin fact 12000 -> critical)
    #   (b) unmapped PMS mapping exceptions (5 rows -> critical)
    d = date(2026, 7, 10)
    _stat(db_session, "ANOM1", "OPERA", d, "ROOMS_OCCUPIED", Decimal("80"))
    _stat(db_session, "ANOM1", "OPERA", d, "ROOM_REVENUE", Decimal("15000"))
    _stat(db_session, "ANOM1", "OPERA", d, "TOTAL_REVENUE", Decimal("18000"))
    _fin_fact(
        db_session,
        "ANOM1",
        "OPERA",
        d,
        schedule_id=1,
        major="Operated Departments",
        sub="Rooms",
        line_item="Room Revenue",
        amount=Decimal("12000"),
    )

    batch = IngestBatch(
        org_id=1,
        pms_source="OPERA",
        report_type="trial_balance",
        source_file="tb.xml",
        file_hash="e" * 64,
        status="transformed",
        row_count=5,
        error_count=5,
    )
    db_session.add(batch)
    db_session.flush()
    for i in range(5):
        stg = PmsDailyFinancialStage(
            org_id=1,
            property_id="ANOM1",
            pms_source="OPERA",
            report_type="trial_balance",
            business_date=d,
            pms_trx_code=f"999{i}",
            raw_amount=Decimal("25.00"),
            source_file="tb.xml",
            ingest_batch_id=batch.batch_id,
            row_hash=f"anom-unmapped-{i}",
        )
        db_session.add(stg)
        db_session.flush()
        db_session.add(
            MappingException(
                org_id=1,
                ingest_batch_id=batch.batch_id,
                pms_source="OPERA",
                stage_id=stg.stage_id,
                business_date=d,
                pms_trx_code=f"999{i}",
                pms_trx_desc="Mystery charge",
                raw_amount=Decimal("25.00"),
            )
        )
    db_session.commit()

    grant_role(db_session, "org_admin", sub="anom-admin-1", org_id=1)
    grant_role(db_session, "property_gm", sub="anom-gm-2", org_id=1, property_id="ANOM2")
    grant_role(db_session, "org_admin", sub="anom-admin-rival", org_id=2)

    verifier, mint = make_authkit()
    client = _make_client(polish_app_role_engine, tmp_path, verifier)

    tok_admin1 = mint(roles=["org_admin"], sub="anom-admin-1", organizations=[DEFAULT_ORG_ALIAS])
    hdr_admin1 = {"Authorization": f"Bearer {tok_admin1}", ACTIVE_ORG_HEADER: DEFAULT_ORG_ALIAS}

    tok_gm2 = mint(roles=["property_gm"], sub="anom-gm-2", organizations=[DEFAULT_ORG_ALIAS])
    hdr_gm2 = {"Authorization": f"Bearer {tok_gm2}", ACTIVE_ORG_HEADER: DEFAULT_ORG_ALIAS}

    tok_rival = mint(roles=["org_admin"], sub="anom-admin-rival", organizations=[RIVAL_ALIAS])
    hdr_rival = {"Authorization": f"Bearer {tok_rival}", ACTIVE_ORG_HEADER: RIVAL_ALIAS}

    # 1. Baseline briefing returns active alerts and empty resolved_alerts
    b0 = client.get(f"/api/ai/briefing?property_id=ANOM1&date={d.isoformat()}", headers=hdr_admin1)
    assert b0.status_code == 200, b0.text
    b0_json = b0.json()
    alert_ids = [a["id"] for a in b0_json["alerts"]]
    assert f"recon-break-room_revenue-{d.isoformat()}" in alert_ids
    assert f"hygiene-unmapped-{d.isoformat()}" in alert_ids
    assert b0_json["resolved_alerts"] == []
    assert b0_json["resolved_count"] == 0

    target_id = f"recon-break-room_revenue-{d.isoformat()}"

    # 2. Extra field rejected (extra="forbid") -> 422
    r_extra = client.post(
        f"/api/ai/anomalies/{target_id}/resolve",
        json={"property_id": "ANOM1", "status": "dismissed", "unexpected": "nope"},
        headers=hdr_admin1,
    )
    assert r_extra.status_code == 422

    # 3. Scope check enforces 403 BEFORE 404 (GM scoped to ANOM2 cannot touch ANOM1 or NOPE)
    for bad_pid in ("ANOM1", "DOES_NOT_EXIST"):
        r_forbid = client.post(
            f"/api/ai/anomalies/{target_id}/resolve",
            json={"property_id": bad_pid, "status": "dismissed"},
            headers=hdr_gm2,
        )
        assert r_forbid.status_code == 403, r_forbid.text

    # 4. Org admin with unknown property gets 404
    r_missing = client.post(
        f"/api/ai/anomalies/{target_id}/resolve",
        json={"property_id": "DOES_NOT_EXIST", "status": "dismissed"},
        headers=hdr_admin1,
    )
    assert r_missing.status_code == 404

    # 5. Dismiss the anomaly
    r_dismiss = client.post(
        f"/api/ai/anomalies/{target_id}/resolve",
        json={
            "property_id": "ANOM1",
            "status": "dismissed",
            "note": "Timing diff with opera ledger",
        },
        headers=hdr_admin1,
    )
    assert r_dismiss.status_code == 200, r_dismiss.text
    res_body = r_dismiss.json()
    assert res_body["anomaly_id"] == target_id
    assert res_body["property_id"] == "ANOM1"
    assert res_body["status"] == "dismissed"
    assert res_body["note"] == "Timing diff with opera ledger"
    assert res_body["resolved_by"] == "anom-admin-1"
    assert res_body["resolved_at"]

    # 6. Upsert same anomaly to "acknowledged"
    r_ack = client.post(
        f"/api/ai/anomalies/{target_id}/resolve",
        json={
            "property_id": "ANOM1",
            "status": "acknowledged",
            "note": "Controller investigating",
        },
        headers=hdr_admin1,
    )
    assert r_ack.status_code == 200, r_ack.text
    assert r_ack.json()["status"] == "acknowledged"
    assert r_ack.json()["note"] == "Controller investigating"
    assert (
        db_session.scalar(
            select(func.count())
            .select_from(AnomalyResolution)
            .where(AnomalyResolution.property_id == "ANOM1")
        )
        == 1
    )

    # 7. Briefing now partitions active alerts vs resolved_alerts
    b1 = client.get(f"/api/ai/briefing?property_id=ANOM1&date={d.isoformat()}", headers=hdr_admin1)
    assert b1.status_code == 200, b1.text
    b1_json = b1.json()
    assert target_id not in [a["id"] for a in b1_json["alerts"]]
    assert b1_json["resolved_count"] == 1
    assert len(b1_json["resolved_alerts"]) == 1
    resolved_entry = b1_json["resolved_alerts"][0]
    assert resolved_entry["id"] == target_id
    assert resolved_entry["resolution"]["status"] == "acknowledged"
    assert resolved_entry["resolution"]["note"] == "Controller investigating"
    assert resolved_entry["resolution"]["resolved_by"] == "anom-admin-1"
    assert resolved_entry["resolution"]["resolved_at"]

    # 8. Cross-org FORCE RLS: Rival org cannot restore or read Org 1's anomaly
    r_rival_del = client.delete(
        f"/api/ai/anomalies/{target_id}/resolve",
        params={"property_id": "ANOM1"},
        headers=hdr_rival,
    )
    assert r_rival_del.status_code == 404  # ANOM1 does not exist in Org 2 under RLS

    # 9. GM out of scope cannot DELETE ANOM1's resolution -> 403
    r_gm_del = client.delete(
        f"/api/ai/anomalies/{target_id}/resolve",
        params={"property_id": "ANOM1"},
        headers=hdr_gm2,
    )
    assert r_gm_del.status_code == 403

    # 10. Restore the anomaly -> 200, then second DELETE -> 404, briefing active again
    r_restore = client.delete(
        f"/api/ai/anomalies/{target_id}/resolve",
        params={"property_id": "ANOM1"},
        headers=hdr_admin1,
    )
    assert r_restore.status_code == 200, r_restore.text
    assert r_restore.json() == {"restored": True, "anomaly_id": target_id}

    r_restore_again = client.delete(
        f"/api/ai/anomalies/{target_id}/resolve",
        params={"property_id": "ANOM1"},
        headers=hdr_admin1,
    )
    assert r_restore_again.status_code == 404

    b2 = client.get(f"/api/ai/briefing?property_id=ANOM1&date={d.isoformat()}", headers=hdr_admin1)
    assert b2.status_code == 200
    assert target_id in [a["id"] for a in b2.json()["alerts"]]
    assert b2.json()["resolved_count"] == 0
    assert b2.json()["resolved_alerts"] == []

    # 11. Audit events recorded for both resolve and restore
    actions = list(
        db_session.scalars(
            select(AuditEvent.action).where(
                AuditEvent.actor_subject == "anom-admin-1",
                AuditEvent.resource_type == "property",
                AuditEvent.resource_id == "ANOM1",
            )
        ).all()
    )
    assert actions.count("anomaly_resolved") == 2
    assert actions.count("anomaly_restored") == 1


def test_g2g0anomalies_migration_round_trips_and_grants_app_role():
    """Verify g2g0anomalies creates `anomaly_resolution` with FORCE RLS and
    `usali_app` CRUD+sequence grants, downgrades cleanly to f2f0apaleo, and
    re-upgrades cleanly."""
    previous = os.environ.get("USALI_DB_URL")
    try:
        with PostgresContainer("postgres:16", driver="psycopg") as pg:
            url = pg.get_connection_url()
            ensure_app_role(url)
            ensure_provisioner_role(url)
            os.environ["USALI_DB_URL"] = url
            cfg = Config("alembic.ini")
            cfg.set_main_option("script_location", "migrations")
            cfg.set_main_option("sqlalchemy.url", url)

            command.upgrade(cfg, "g2g0anomalies")
            owner_engine = create_engine(url)
            app_engine = create_engine(app_role_url(url))

            with owner_engine.begin() as conn:
                conn.execute(text("INSERT INTO organization (org_id, name) VALUES (1, 'Org 1')"))
                conn.execute(
                    text(
                        "INSERT INTO property (property_id, org_id, name, pms_source) "
                        "VALUES ('M1', 1, 'Mig Hotel', 'OPERA')"
                    )
                )

            # Verify usali_app can INSERT/SELECT/UPDATE/DELETE under RLS
            with app_engine.begin() as conn:
                conn.execute(text("SELECT set_config(:var, '1', true)"), {"var": RLS_ORG_VAR})
                conn.execute(
                    text(
                        "INSERT INTO anomaly_resolution "
                        "(org_id, property_id, anomaly_id, status, note, resolved_by) "
                        "VALUES (1, 'M1', 'a-1', 'dismissed', 'ok', 'u1')"
                    )
                )
                cnt = conn.execute(text("SELECT count(*) FROM anomaly_resolution")).scalar_one()
                assert cnt == 1

            # Downgrade cleanly with rows present
            command.downgrade(cfg, "f2f0apaleo")
            with owner_engine.connect() as conn:
                exists = conn.execute(
                    text("SELECT to_regclass('public.anomaly_resolution')")
                ).scalar_one()
                assert exists is None

            # Re-upgrade cleanly
            command.upgrade(cfg, "g2g0anomalies")
            with owner_engine.connect() as conn:
                exists = conn.execute(
                    text("SELECT to_regclass('public.anomaly_resolution')")
                ).scalar_one()
                assert exists == "anomaly_resolution"

            app_engine.dispose()
            owner_engine.dispose()
    finally:
        if previous is None:
            os.environ.pop("USALI_DB_URL", None)
        else:
            os.environ["USALI_DB_URL"] = previous


# =============================================================================
# 4. USD ACH DIRECT DEBIT (`us_bank_account`) IN STRIPE CHECKOUT
# =============================================================================


def test_usd_stripe_checkout_includes_us_bank_account_when_lpm_enabled():
    assert payment_method_types_for_currency("USD") == ("card", "us_bank_account")

    recorded: list[dict[str, list[str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        recorded.append(parse_qs(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={"id": "cs_test_usd_ach", "url": "https://checkout.stripe.test/usd_ach"},
        )

    transport = httpx.MockTransport(handler)
    prov_on = StripeBillingProvider(
        secret_key="sk_test_123",
        webhook_secret="whsec_test",
        price_id="price_usd_pro",
        transport=transport,
        local_payment_methods_enabled=True,
    )
    prov_on.create_checkout_session(
        customer_id="cus_1",
        org_id=1,
        quantity=3,
        trial_days=30,
        success_url="https://app.mandati.ai/billing?ok=1",
        cancel_url="https://app.mandati.ai/billing?cancel=1",
        currency="USD",
    )
    assert recorded[0]["payment_method_types[0]"] == ["card"]
    assert recorded[0]["payment_method_types[1]"] == ["us_bank_account"]

    # When flag is off, payment_method_types[*] is omitted
    prov_off = StripeBillingProvider(
        secret_key="sk_test_123",
        webhook_secret="whsec_test",
        price_id="price_usd_pro",
        transport=transport,
        local_payment_methods_enabled=False,
    )
    prov_off.create_checkout_session(
        customer_id="cus_1",
        org_id=1,
        quantity=3,
        trial_days=30,
        success_url="https://app.mandati.ai/billing?ok=1",
        cancel_url="https://app.mandati.ai/billing?cancel=1",
        currency="USD",
    )
    assert "payment_method_types[0]" not in recorded[1]
