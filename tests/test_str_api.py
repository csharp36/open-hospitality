"""Tests for OH-13 STR / Weekly STAR Benchmarking service, API, FORCE-RLS, and Ask AI.

Every HTTP test connects through `app_role_engine` (`usali_app` — no BYPASSRLS,
not the table owner) so FORCE ROW LEVEL SECURITY genuinely applies to
`str_report_run`, `str_benchmark_fact`, `inbox_item`, and `audit_event`.
"""

from __future__ import annotations

import io
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import openpyxl
import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from tests.authkit import DEFAULT_ORG_ALIAS, make_authkit
from tests.grants import grant_role
from usali.adaptors.str_weekly_star import (
    ParsedStrWorkbook,
    StrFactRecord,
    StrParseError,
    StrWorkbookMetadata,
)
from usali.ai_tools import compose_deterministic_answer, select_and_run_tools
from usali.auth import (
    PLATFORM_SUPPORT,
    SUPPORT_GRANT_HEADER,
    _is_support_blocked_surface,
    require_active_org,
    require_operator,
)
from usali.db import make_session_factory
from usali.inbox_store import InMemoryInboxStore
from usali.keycloak_admin import InMemoryKeycloakAdmin
from usali.llm_provider import verify_grounding
from usali.mapping.property_registry import ensure_default_org
from usali.models import (
    AuditEvent,
    InboxItem,
    IngestBatch,
    Organization,
    PmsDailyStatisticStage,
    Property,
    RoomInventory,
    StrBenchmarkFact,
    StrReportRun,
    UsaliStatisticFact,
)
from usali.opener import SoftwareOpener
from usali.photo_store import InMemoryPhotoStore
from usali.server import create_app
from usali.str_api import router as str_router
from usali.str_service import get_str_benchmarks_payload, ingest_weekly_star_bytes
from usali.tenancy import RLS_ORG_VAR, bind_org_context

RIVAL_ALIAS = "rival-hotel-group"
ADMIN_A_SUB = "str-admin-a"
ADMIN_B_SUB = "str-admin-b"
ACCT_A_SUB = "str-acct-a"
GM_A_SUB = "str-gm-a"
GM_OTHER_SUB = "str-gm-other"
SUPPORT_SUB = "str-support-1"


def _auth(token: str, **extra: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", **extra}


def _assert_no_floats(obj: Any, path: str = "$") -> None:
    """Recursively verify ZERO Python `float` values exist anywhere in JSON payload."""
    assert not isinstance(obj, float), f"Found Python float at {path}: {obj!r}"
    if isinstance(obj, dict):
        for k, v in obj.items():
            _assert_no_floats(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            _assert_no_floats(item, f"{path}[{idx}]")


def _make_weekly_star_xlsx(
    *,
    week_start: date = date(2026, 9, 13),
    week_end: date = date(2026, 9, 19),
    str_id: str = "33353",
    chain_id: str = "52088",
    property_name: str = "Holiday Inn Express SV",
    my_occ_ratio: float = 0.7850,
    comp_occ_ratio: float = 0.7100,
    my_adr: float = 148.50,
    comp_adr: float = 140.00,
    my_revpar: float = 116.5725,
    comp_revpar: float = 99.40,
    daily_overlap_occ: float = 82.50,
    daily_overlap_adr: float = 152.00,
    daily_overlap_revpar: float = 125.40,
) -> bytes:
    """Build a synthetic multi-tab Weekly STAR `.xlsx` matching STR's exact layout."""
    wb = openpyxl.Workbook()

    # 1. Table of Contents
    ws_toc = wb.active
    assert ws_toc is not None
    ws_toc.title = "Table of Contents"
    ws_toc.append([f"Weekly STAR Report : {property_name}"])
    ws_toc.append([f"STR ID: {str_id}    ChainID: {chain_id}"])
    ws_toc.append(
        [
            f"For the Week of: {week_start.strftime('%B %d, %Y')} - "
            f"{week_end.strftime('%B %d, %Y')}"
        ]
    )
    ws_toc.append(["Currency: U.S. Dollar / USD"])

    def _populate_summary(ws: Any, start_d: date, end_d: date, scale: float) -> None:
        ws.append([property_name])
        ws.append(
            [
                f"For the Week of: {start_d.strftime('%B %d, %Y')} - "
                f"{end_d.strftime('%B %d, %Y')}"
            ]
        )
        ws.append([f"STR ID: {str_id}  Currency: USD"])

        day_header_cols = [
            "Sunday", "",
            "Monday", "",
            "Tuesday", "",
            "Wednesday", "",
            "Thursday", "",
            "Friday", "",
            "Saturday", "",
            "Total", "",
        ]
        pct_header_row = ["", ""] + ["", "% Chg"] * 8

        metrics_spec = [
            ("Occupancy", my_occ_ratio * scale, comp_occ_ratio * scale, "2 of 6"),
            ("ADR", my_adr * scale, comp_adr * scale, "3 of 6"),
            ("RevPAR", my_revpar * scale, comp_revpar * scale, "2 of 6"),
        ]
        dow_multipliers = [0.90, 0.96, 1.02, 1.05, 1.01, 1.08, 0.98]

        for metric_label, my_v, comp_v, rank_str in metrics_spec:
            ws.append([])
            ws.append([metric_label, ""] + day_header_cols)
            ws.append(pct_header_row)
            idx_v = round((my_v / comp_v) * 100.0, 4)

            ws.append(["Total"])
            my_row: list[Any] = ["", "My Property"]
            comp_row: list[Any] = ["", "Comp Set"]
            idx_row: list[Any] = ["", f"Index ({metric_label})"]
            rank_row: list[Any] = ["", "Rank"]
            for m_mult in dow_multipliers:
                dm = round(my_v * m_mult, 4)
                dc = round(comp_v, 4)
                di = round((dm / dc) * 100.0, 4)
                my_row.extend([dm, 4.25])
                comp_row.extend([dc, 1.50])
                idx_row.extend([di, 2.71])
                rank_row.extend([rank_str, None])
            my_row.extend([round(my_v, 4), 5.10])
            comp_row.extend([round(comp_v, 4), 1.80])
            idx_row.extend([idx_v, 3.24])
            rank_row.extend([rank_str, None])
            ws.append(my_row)
            ws.append(comp_row)
            ws.append(idx_row)
            ws.append(rank_row)

            # Transient & Group segmentation rows (Total column populated)
            for seg_name, seg_mult in (("Transient", 0.85), ("Group", 0.15)):
                ws.append([seg_name])
                s_my = round(my_v * seg_mult, 4)
                s_comp = round(comp_v * seg_mult, 4)
                s_idx = round((s_my / s_comp) * 100.0, 4)
                ws.append(["", "My Property"] + [None] * 14 + [s_my, 3.0])
                ws.append(["", "Comp Set"] + [None] * 14 + [s_comp, 1.0])
                ws.append(["", f"Index ({metric_label})"] + [None] * 14 + [s_idx, 1.98])

    ws_sum = wb.create_sheet("SummaryComb")
    _populate_summary(ws_sum, week_start, week_end, 1.0)

    ws_28 = wb.create_sheet("SummaryComb 28Day")
    _populate_summary(ws_28, week_end - timedelta(days=27), week_end, 0.98)

    # Daily by Month tab covering week_start..week_end
    ws_daily = wb.create_sheet("Daily by Month")
    ws_daily.append([property_name])
    ws_daily.append([f"STR ID: {str_id}  Currency: USD"])
    days = [week_start + timedelta(days=i) for i in range((week_end - week_start).days + 1)]

    month_cols: list[Any] = [d.strftime("%b") for d in days] + ["Run MTD"]
    day_row: list[Any] = [""] + [d.day for d in days] + ["Run MTD"]

    daily_metrics = [
        ("Occupancy (%)", daily_overlap_occ, 72.00),
        ("ADR", daily_overlap_adr, 141.00),
        ("RevPAR", daily_overlap_revpar, 101.52),
    ]
    for m_label, my_base, comp_base in daily_metrics:
        ws_daily.append([])
        ws_daily.append([m_label] + month_cols)
        ws_daily.append(day_row)
        r_my: list[Any] = ["My Property"]
        r_comp: list[Any] = ["Comp Set"]
        r_idx: list[Any] = ["Index"]
        for i, _d in enumerate(days):
            mv = round(my_base + i * 0.5, 4)
            cv = round(comp_base, 4)
            iv = round((mv / cv) * 100.0, 4)
            r_my.append(mv)
            r_comp.append(cv)
            r_idx.append(iv)
        r_my.append(999.0)  # Run MTD column must be skipped
        r_comp.append(999.0)
        r_idx.append(999.0)
        ws_daily.append(r_my)
        ws_daily.append(r_comp)
        ws_daily.append(r_idx)
        ws_daily.append(["% Chg"])
        ws_daily.append(["My Property"] + [2.5] * len(days) + [9.9])
        ws_daily.append(["Comp Set"] + [1.1] * len(days) + [9.9])
        ws_daily.append(["Index"] + [1.38] * len(days) + [9.9])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _make_non_star_xlsx() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "HotelKey Export"
    ws.append(["Transaction Code", "Amount"])
    ws.append(["1000", 500.0])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _add_pms_day_stat(
    session: Session,
    *,
    property_id: str,
    business_date: date,
    metric_code: str,
    value: Decimal,
    org_id: int = 1,
) -> None:
    batch = IngestBatch(
        org_id=org_id,
        pms_source="OPERA",
        report_type="manager_flash",
        source_file="flash.xml",
        file_hash=f"h-{metric_code}-{business_date.isoformat()}",
        status="transformed",
        row_count=1,
        error_count=0,
    )
    session.add(batch)
    session.flush()
    stage = PmsDailyStatisticStage(
        org_id=org_id,
        property_id=property_id,
        pms_source="OPERA",
        report_type="manager_flash",
        business_date=business_date,
        metric_label=metric_code,
        period_label="DAY",
        is_prior_year=False,
        value=value,
        source_file="flash.xml",
        ingest_batch_id=batch.batch_id,
        row_hash=f"r-{property_id}-{metric_code}-{business_date.isoformat()}",
    )
    session.add(stage)
    session.flush()
    session.add(
        UsaliStatisticFact(
            org_id=org_id,
            property_id=property_id,
            pms_source="OPERA",
            business_date=business_date,
            metric_code=metric_code,
            period="DAY",
            is_prior_year=False,
            value=value,
            ingest_batch_id=batch.batch_id,
            stat_stage_id=stage.stat_stage_id,
        )
    )


@pytest.fixture
def str_world(db_session: Session) -> dict[str, object]:
    """Two orgs, properties, and role grants."""
    ensure_default_org(db_session)
    db_session.add(
        Organization(org_id=2, name="Rival Hotel Group", kc_org_alias=RIVAL_ALIAS)
    )
    db_session.flush()
    db_session.add(
        Property(
            property_id="HIE_SV",
            org_id=1,
            name="Holiday Inn Express SV",
            pms_source="OPERA",
        )
    )
    db_session.add(
        Property(
            property_id="BW_SV",
            org_id=1,
            name="Best Western SV",
            pms_source="AUTOCLERK",
        )
    )
    db_session.add(
        Property(
            property_id="RIVAL1",
            org_id=2,
            name="Rival Hotel",
            pms_source="OPERA",
        )
    )
    db_session.commit()

    grant_role(db_session, "org_admin", sub=ADMIN_A_SUB, org_id=1)
    grant_role(db_session, "org_admin", sub=ADMIN_B_SUB, org_id=2)
    grant_role(db_session, "accountant", sub=ACCT_A_SUB, org_id=1)
    grant_role(db_session, "property_gm", sub=GM_A_SUB, property_id="HIE_SV", org_id=1)
    grant_role(
        db_session, "property_gm", sub=GM_OTHER_SUB, property_id="BW_SV", org_id=1
    )
    return {}


def _make_client(
    app_role_engine: Engine,
    tmp_path: Path,
    verifier: object,
    inbox_store: InMemoryInboxStore,
) -> TestClient:
    app = create_app(
        inbox_dir=tmp_path / "in",
        processed_dir=tmp_path / "p",
        failed_dir=tmp_path / "f",
        dist_dir=tmp_path / "no-dist",
        session_factory=make_session_factory(app_role_engine),
        token_verifier=verifier,  # type: ignore[arg-type]
        keycloak_admin=InMemoryKeycloakAdmin(),
        photo_store=InMemoryPhotoStore(),
        opener=SoftwareOpener.generate(key_id="str-test"),
    )
    app.state.inbox_store = inbox_store
    if not any(
        getattr(r, "path", "").startswith("/api/benchmarks/str") for r in app.routes
    ):
        app.include_router(
            str_router,
            dependencies=[Depends(require_operator), Depends(require_active_org)],
        )
    return TestClient(app)


# =============================================================================
# 1. Service idempotency, multi-week daily upsert overlap & FORCE-RLS isolation
# =============================================================================


def test_ingest_idempotency_and_daily_overlap_upsert_with_force_rls(
    app_role_engine: Engine,
    str_world: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _ = str_world
    factory = make_session_factory(app_role_engine)

    # Week 1 workbook (real xlsx)
    w1_bytes = _make_weekly_star_xlsx(
        week_start=date(2026, 9, 13),
        week_end=date(2026, 9, 19),
        my_occ_ratio=0.7850,
        daily_overlap_occ=80.00,
    )

    with factory() as s1:
        bind_org_context(s1, 1)
        res1 = ingest_weekly_star_bytes(
            s1, w1_bytes, property_id="HIE_SV", source_file="star_w1.xlsx"
        )
        s1.commit()
        assert res1.duplicate is False
        assert res1.row_count > 0
        assert res1.str_property_id == "33353"
        assert res1.chain_id == "52088"
        assert res1.week_start == date(2026, 9, 13)
        assert res1.week_end == date(2026, 9, 19)

        # Re-ingesting exact same bytes -> idempotent duplicate=True
        res1_dup = ingest_weekly_star_bytes(
            s1, w1_bytes, property_id="HIE_SV", source_file="star_w1_copy.xlsx"
        )
        s1.commit()
        assert res1_dup.duplicate is True
        assert res1_dup.run_id == res1.run_id
        assert res1_dup.row_count == res1.row_count

    # Week 2 workbook with overlapping daily date (2026-09-19 revised from 83.0 -> 91.25)
    parsed_w2 = ParsedStrWorkbook(
        metadata=StrWorkbookMetadata(
            str_property_id="33353",
            chain_id="52088",
            property_name_in_report="Holiday Inn Express SV",
            week_start=date(2026, 9, 20),
            week_end=date(2026, 9, 26),
            currency="USD",
            comp_set_size=6,
            report_kind="weekly_star",
        ),
        facts=[
            StrFactRecord(
                granularity="weekly",
                period_start=date(2026, 9, 20),
                period_end=date(2026, 9, 26),
                day_of_week="all",
                segment="total",
                metric="occupancy",
                my_value=Decimal("81.0000"),
                my_yoy_pct=Decimal("4.0000"),
                comp_set_value=Decimal("74.0000"),
                comp_set_yoy_pct=Decimal("1.5000"),
                index_value=Decimal("109.4595"),
                index_yoy_pct=Decimal("2.4600"),
                rank_position=1,
                rank_total=6,
            ),
            # Overlapping daily fact on 2026-09-19 -> MUST upsert cleanly!
            StrFactRecord(
                granularity="daily",
                period_start=date(2026, 9, 19),
                period_end=date(2026, 9, 19),
                day_of_week="all",
                segment="total",
                metric="occupancy",
                my_value=Decimal("91.2500"),
                my_yoy_pct=Decimal("6.0000"),
                comp_set_value=Decimal("73.0000"),
                comp_set_yoy_pct=Decimal("1.0000"),
                index_value=Decimal("125.0000"),
                index_yoy_pct=Decimal("4.9500"),
                rank_position=None,
                rank_total=None,
            ),
        ],
    )
    monkeypatch.setattr("usali.str_service.parse_weekly_star_xlsx", lambda _b: parsed_w2)

    with factory() as s1:
        bind_org_context(s1, 1)
        res2 = ingest_weekly_star_bytes(
            s1, b"synthetic-week-2-bytes", property_id="HIE_SV", source_file="star_w2.xlsx"
        )
        s1.commit()
        assert res2.duplicate is False
        assert res2.run_id != res1.run_id

        # Overlapping daily fact updated in place (single row, updated run_id & my_value)
        overlap_rows = (
            s1.execute(
                select(StrBenchmarkFact).where(
                    StrBenchmarkFact.property_id == "HIE_SV",
                    StrBenchmarkFact.granularity == "daily",
                    StrBenchmarkFact.period_end == date(2026, 9, 19),
                    StrBenchmarkFact.metric == "occupancy",
                )
            )
            .scalars()
            .all()
        )
        assert len(overlap_rows) == 1
        assert overlap_rows[0].run_id == res2.run_id
        assert overlap_rows[0].my_value == Decimal("91.2500")

    # FORCE-RLS cross-org isolation via raw SQL as usali_app
    with app_role_engine.begin() as conn:
        conn.execute(text("SELECT set_config(:v, '2', true)"), {"v": RLS_ORG_VAR})
        assert conn.execute(text("SELECT count(*) FROM str_report_run")).scalar() == 0
        assert (
            conn.execute(text("SELECT count(*) FROM str_benchmark_fact")).scalar() == 0
        )

    # Org 2 session via ORM also sees zero Org 1 rows
    with factory() as s2:
        bind_org_context(s2, 2)
        assert s2.execute(select(StrReportRun)).scalars().all() == []
        empty_payload = get_str_benchmarks_payload(s2, property_id="HIE_SV")
        assert empty_payload["has_data"] is False


# =============================================================================
# 2. HTTP API: GET /api/benchmarks/str, POST /upload, RBAC, Reconciliation, Support
# =============================================================================


def test_str_api_upload_query_reconciliation_rbac_and_support_block(
    app_role_engine: Engine,
    db_session: Session,
    tmp_path: Path,
    str_world: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _ = str_world
    verifier, mint = make_authkit()
    store = InMemoryInboxStore()
    client = _make_client(app_role_engine, tmp_path, verifier, store)

    admin_a = mint(
        sub=ADMIN_A_SUB, roles=["org_admin"], organizations=[DEFAULT_ORG_ALIAS]
    )
    admin_b = mint(sub=ADMIN_B_SUB, roles=["org_admin"], organizations=[RIVAL_ALIAS])
    acct_a = mint(
        sub=ACCT_A_SUB, roles=["accountant"], organizations=[DEFAULT_ORG_ALIAS]
    )
    gm_a = mint(
        sub=GM_A_SUB, roles=["property_gm"], organizations=[DEFAULT_ORG_ALIAS]
    )
    gm_other = mint(
        sub=GM_OTHER_SUB, roles=["property_gm"], organizations=[DEFAULT_ORG_ALIAS]
    )
    support_tok = mint(sub=SUPPORT_SUB, roles=[PLATFORM_SUPPORT], organizations=None)

    # 1. Empty state GET -> 200, has_data=False, zero floats
    r_empty = client.get("/api/benchmarks/str?property=HIE_SV", headers=_auth(admin_a))
    assert r_empty.status_code == 200, r_empty.text
    empty_body = r_empty.json()
    _assert_no_floats(empty_body)
    assert empty_body["has_data"] is False
    assert empty_body["available_weeks"] == []
    assert empty_body["reconciliation"]["available"] is False

    # 2. Non-STAR xlsx rejected 422
    r_bad = client.post(
        "/api/benchmarks/str/upload?property=HIE_SV",
        files={
            "file": (
                "not_star.xlsx",
                _make_non_star_xlsx(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        headers=_auth(admin_a),
    )
    assert r_bad.status_code == 422

    # 3. RBAC: accountant & unassigned GM refused 403; cross-org admin refused 403
    w1_bytes = _make_weekly_star_xlsx(
        week_start=date(2026, 9, 13),
        week_end=date(2026, 9, 19),
        my_occ_ratio=0.8000,
        comp_occ_ratio=0.7200,
        my_adr=150.00,
        comp_adr=140.00,
        my_revpar=120.00,
        comp_revpar=100.80,
    )
    for denied_tok in (acct_a, gm_other, admin_b):
        r_deny = client.post(
            "/api/benchmarks/str/upload?property=HIE_SV",
            files={"file": ("star_w1.xlsx", w1_bytes, "application/octet-stream")},
            headers=_auth(denied_tok),
        )
        assert r_deny.status_code == 403

    # 4. Assigned property_gm upload succeeds, archives to InboxItem + AuditEvent
    r_up1 = client.post(
        "/api/benchmarks/str/upload?property=HIE_SV",
        files={"file": ("star_w1.xlsx", w1_bytes, "application/octet-stream")},
        headers=_auth(gm_a),
    )
    assert r_up1.status_code == 200, r_up1.text
    up1 = r_up1.json()
    assert up1["duplicate"] is False
    assert up1["property_id"] == "HIE_SV"
    assert up1["week_start"] == "2026-09-13"
    assert up1["week_end"] == "2026-09-19"
    assert up1["row_count"] > 0
    assert isinstance(up1["inbox_item_id"], int)

    inbox_row = db_session.get(InboxItem, up1["inbox_item_id"])
    assert inbox_row is not None
    assert inbox_row.channel == "upload"
    assert inbox_row.pms_source == "STR"
    assert inbox_row.report_type == "weekly_star"
    assert inbox_row.business_date == date(2026, 9, 19)
    assert inbox_row.date_source == "report_body"
    assert inbox_row.status == "processed"
    assert inbox_row.gcs_object_key is not None
    assert store.get(inbox_row.gcs_object_key) == w1_bytes

    audit_rows = (
        db_session.execute(
            select(AuditEvent).where(
                AuditEvent.action == "str_upload",
                AuditEvent.resource_type == "str_report_run",
                AuditEvent.resource_id == str(up1["run_id"]),
            )
        )
        .scalars()
        .all()
    )
    assert len(audit_rows) == 1

    # 5. Duplicate upload -> duplicate=True + InboxItem(status="duplicate")
    r_dup = client.post(
        "/api/benchmarks/str/upload?property=HIE_SV",
        files={"file": ("star_w1.xlsx", w1_bytes, "application/octet-stream")},
        headers=_auth(admin_a),
    )
    assert r_dup.status_code == 200, r_dup.text
    dup = r_dup.json()
    assert dup["duplicate"] is True
    assert dup["run_id"] == up1["run_id"]
    dup_inbox = db_session.get(InboxItem, dup["inbox_item_id"])
    assert dup_inbox is not None
    assert dup_inbox.status == "duplicate"

    # 6. Upload second week (2026-09-20..2026-09-26) as org_admin
    w2_bytes = _make_weekly_star_xlsx(
        week_start=date(2026, 9, 20),
        week_end=date(2026, 9, 26),
        my_occ_ratio=0.8400,
        comp_occ_ratio=0.7500,
        my_adr=160.00,
        comp_adr=145.00,
        my_revpar=134.40,
        comp_revpar=108.75,
    )
    r_up2 = client.post(
        "/api/benchmarks/str/upload?property=HIE_SV",
        files={"file": ("star_w2.xlsx", w2_bytes, "application/octet-stream")},
        headers=_auth(admin_a),
    )
    assert r_up2.status_code == 200, r_up2.text
    assert r_up2.json()["duplicate"] is False

    # 7. GET populated (defaults to latest week 2026-09-26) -> ZERO floats!
    r_get = client.get("/api/benchmarks/str?property=HIE_SV", headers=_auth(acct_a))
    assert r_get.status_code == 200, r_get.text
    body = r_get.json()
    _assert_no_floats(body)
    assert body["has_data"] is True
    assert body["selected_week_start"] == "2026-09-20"
    assert body["selected_week_end"] == "2026-09-26"
    assert body["str_property_id"] == "33353"
    assert body["currency"] == "USD"
    assert body["comp_set_size"] == 6
    assert [w["week_end"] for w in body["available_weeks"]] == [
        "2026-09-26",
        "2026-09-19",
    ]
    assert body["weekly"]["occupancy"]["my_value"] == "84.0000"
    assert body["weekly"]["adr"]["my_value"] == "160.0000"
    assert body["weekly"]["revpar"]["my_value"] == "134.4000"
    assert body["weekly"]["revpar"]["rank_position"] == 2
    assert body["weekly"]["revpar"]["rank_total"] == 6
    assert body["running_28d"]["occupancy"] is not None
    assert len(body["dow_weekly"]) == 7
    assert len(body["dow_28d"]) == 7
    assert len(body["segmentation"]["weekly"]) >= 3
    assert [t["week_end"] for t in body["weekly_trend"]] == [
        "2026-09-19",
        "2026-09-26",
    ]
    assert len(body["daily_series"]) >= 14
    # No PMS stats yet -> reconciliation cleanly unavailable
    assert body["reconciliation"]["available"] is False

    # 8. Week selection (?week_end=2026-09-19) switches selected week cleanly
    r_w1 = client.get(
        "/api/benchmarks/str?property=HIE_SV&week_end=2026-09-19",
        headers=_auth(admin_a),
    )
    assert r_w1.status_code == 200
    w1_body = r_w1.json()
    _assert_no_floats(w1_body)
    assert w1_body["selected_week_end"] == "2026-09-19"
    assert w1_body["weekly"]["occupancy"]["my_value"] == "80.0000"
    assert w1_body["weekly"]["adr"]["my_value"] == "150.0000"

    # 9. STAR vs. PMS reconciliation with PMS RoomInventory + DAY UsaliStatisticFact
    db_session.add(
        RoomInventory(
            org_id=1,
            property_id="HIE_SV",
            effective_date=date(2026, 1, 1),
            total_rooms=100,
        )
    )
    for offset in range(7):
        d = date(2026, 9, 13) + timedelta(days=offset)
        _add_pms_day_stat(
            db_session,
            property_id="HIE_SV",
            business_date=d,
            metric_code="ROOMS_OCCUPIED",
            value=Decimal("78"),
        )
        _add_pms_day_stat(
            db_session,
            property_id="HIE_SV",
            business_date=d,
            metric_code="ROOM_REVENUE",
            value=Decimal("11700"),
        )
    db_session.commit()

    r_rec = client.get(
        "/api/benchmarks/str?property=HIE_SV&week_end=2026-09-19",
        headers=_auth(admin_a),
    )
    assert r_rec.status_code == 200
    rec_body = r_rec.json()
    _assert_no_floats(rec_body)
    rec = rec_body["reconciliation"]
    assert rec["available"] is True
    assert rec["basis"] == "as_reported"
    assert rec["star_occupancy"] == "80.0000"
    assert rec["pms_occupancy"] == "78.0000"
    assert rec["occupancy_diff"] == "2.0000"
    assert rec["star_adr"] == "150.0000"
    assert rec["pms_adr"] == "150.0000"
    assert rec["adr_diff"] == "0.0000"
    assert rec["star_revpar"] == "120.0000"
    assert rec["pms_revpar"] == "117.0000"
    assert rec["revpar_diff"] == "3.0000"

    # 10. StrParseError cleanly returns 422
    monkeypatch.setattr(
        "usali.str_service.parse_weekly_star_xlsx",
        lambda _b: (_ for _ in ()).throw(StrParseError("corrupt weekly dates")),
    )
    r_parse_err = client.post(
        "/api/benchmarks/str/upload?property=HIE_SV",
        files={
            "file": (
                "corrupt_star.xlsx",
                _make_weekly_star_xlsx(week_start=date(2026, 9, 27), week_end=date(2026, 10, 3)),
                "application/octet-stream",
            )
        },
        headers=_auth(admin_a),
    )
    assert r_parse_err.status_code == 422
    assert "corrupt weekly dates" in r_parse_err.json()["detail"]

    # 11. Support-grant read-only enforcement (even with read_write grant!)
    assert not _is_support_blocked_surface("GET", "/api/benchmarks/str")
    assert _is_support_blocked_surface("POST", "/api/benchmarks/str/upload")

    code = client.post(
        "/api/support/grants",
        json={
            "scope": "read_write",
            "ttl_hours": 1,
            "reason": "Inspect STR benchmarks",
        },
        headers=_auth(admin_a),
    ).json()["one_time_code"]
    sup_session_tok = client.post(
        "/api/support/redeem", json={"code": code}, headers=_auth(support_tok)
    ).json()["support_session_token"]
    sup_headers = _auth(support_tok, **{SUPPORT_GRANT_HEADER: sup_session_tok})

    assert (
        client.get(
            "/api/benchmarks/str?property=HIE_SV", headers=sup_headers
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/benchmarks/str/upload?property=HIE_SV",
            files={"file": ("star_w1.xlsx", w1_bytes, "application/octet-stream")},
            headers=sup_headers,
        ).status_code
        == 403
    )

    # 12. Rival org cannot read Org 1's STR data via API
    r_rival = client.get(
        "/api/benchmarks/str?property=HIE_SV", headers=_auth(admin_b)
    )
    assert r_rival.status_code == 200
    assert r_rival.json()["has_data"] is False


# =============================================================================
# 3. Ask AI: routing, word-boundary guard, 4-tool cap priority, and grounding
# =============================================================================


def test_ai_tools_str_benchmarks_routing_and_grounding(
    app_role_engine: Engine,
    str_world: dict[str, object],
) -> None:
    _ = str_world
    factory = make_session_factory(app_role_engine)
    w_bytes = _make_weekly_star_xlsx(
        week_start=date(2026, 9, 20),
        week_end=date(2026, 9, 26),
        my_occ_ratio=0.8200,
        comp_occ_ratio=0.7400,
        my_adr=155.00,
        comp_adr=142.00,
        my_revpar=127.10,
        comp_revpar=105.08,
    )

    with factory() as session:
        bind_org_context(session, 1)
        ingest_weekly_star_bytes(
            session, w_bytes, property_id="HIE_SV", source_file="star_ai.xlsx"
        )
        session.commit()

        # 1. Explicit STR question + competing keywords ("rank", "compare", "budget",
        #    "occupancy", "dscr") -> str_benchmarks MUST NOT be dropped by 4-tool cap!
        bundle = select_and_run_tools(
            session,
            question=(
                "How does our STR RGI rank compare against our comp set "
                "budget, occupancy, and DSCR?"
            ),
            property_id="HIE_SV",
            as_of_date=date(2026, 9, 26),
            allowed_properties=["HIE_SV", "BW_SV"],
        )
        assert "str_benchmarks" in bundle.tools_used
        assert len(bundle.tools_used) <= 4
        assert any(
            ev["tool"] == "str_benchmarks" and ev["deep_link"] == "/benchmarks"
            for ev in bundle.evidence
        )
        _assert_no_floats(bundle.facts["str_benchmarks"])

        answer = compose_deterministic_answer(
            "How is our STR RGI and comp set rank?", bundle
        )
        assert "STR Comp-Set Benchmarks" in answer
        assert "MPI" in answer and "ARI" in answer and "RGI" in answer
        assert "#2 of 6" in answer

        grounded, warnings = verify_grounding(answer, bundle.facts)
        assert grounded is True, f"Grounding failed: {warnings}\nAnswer:\n{answer}"

        # 2. Word-boundary guard: "strategy" and "structure" must NOT trigger str_benchmarks
        non_str_bundle = select_and_run_tools(
            session,
            question="What is our revenue strategy and operating structure this month?",
            property_id="HIE_SV",
            as_of_date=date(2026, 9, 26),
            allowed_properties=["HIE_SV"],
        )
        assert "str_benchmarks" not in non_str_bundle.tools_used


# =============================================================================
# 4. End-to-End Email Intake & Inbox 1-Click Reprocess for Weekly STAR
# =============================================================================


def test_email_intake_and_inbox_reprocess_for_weekly_star(
    app_role_engine: Engine,
    db_session: Session,
    tmp_path: Path,
    str_world: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import hashlib
    import hmac
    from datetime import UTC, datetime
    from email.message import EmailMessage

    from usali.inbox_api import archive_inbox_item
    from usali.models import PropertyIntakeAddress

    _ = str_world
    secret = "str-intake-test-secret"
    monkeypatch.setenv("USALI_EMAIL_INTAKE_SECRET", secret)
    monkeypatch.setenv("USALI_EMAIL_INTAKE_DOMAIN", "intake.test.local")

    # Mint an intake address on BW_SV (registered as AUTOCLERK, proving cross-PMS STAR ingest)
    db_session.add(
        PropertyIntakeAddress(
            org_id=1,
            property_id="BW_SV",
            local_part="na-bwsv",
            sender_domains=["str.com"],
        )
    )
    db_session.commit()

    verifier, mint = make_authkit()
    store = InMemoryInboxStore()
    app = create_app(
        inbox_dir=tmp_path / "inbox",
        processed_dir=tmp_path / "processed",
        failed_dir=tmp_path / "failed",
        session_factory=make_session_factory(app_role_engine),
        token_verifier=verifier,
        inbox_store=store,
    )
    client = TestClient(app)
    admin_a = mint(
        sub=ADMIN_A_SUB, roles=["org_admin"], organizations=[DEFAULT_ORG_ALIAS]
    )

    star_email_bytes = _make_weekly_star_xlsx(
        week_start=date(2026, 9, 6),
        week_end=date(2026, 9, 12),
        my_occ_ratio=0.8972,
        comp_occ_ratio=0.7740,
        my_adr=117.27,
        comp_adr=116.50,
        my_revpar=105.22,
        comp_revpar=90.17,
    )

    def _send_star_email(payload: bytes, filename: str) -> object:
        msg = EmailMessage()
        msg["From"] = "reports@str.com"
        msg["To"] = "na-bwsv@intake.test.local"
        msg["Subject"] = "Weekly STAR Report"
        msg.set_content("Attached is your Weekly STAR report.")
        msg.add_attachment(
            payload,
            maintype="application",
            subtype="vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            filename=filename,
        )
        raw = msg.as_bytes()
        ts = str(int(datetime.now(UTC).timestamp()))
        sig = "sha256=" + hmac.new(
            secret.encode(), f"{ts}\n".encode() + raw, hashlib.sha256
        ).hexdigest()
        return client.post(
            "/api/intake/email",
            content=raw,
            headers={
                "Content-Type": "message/rfc822",
                "X-Intake-Timestamp": ts,
                "X-Intake-Signature": sig,
                "X-Intake-To": "na-bwsv@intake.test.local",
                "X-Intake-From": "reports@str.com",
                "X-Intake-Auth": "mx.test; spf=pass smtp.mailfrom=str.com",
            },
        )

    # 1. First email delivery -> ingested + processed InboxItem + populated /api/benchmarks/str
    r1 = _send_star_email(star_email_bytes, "Weekly_STAR_33353-20260912.xlsx")
    assert r1.status_code == 200, r1.text
    assert r1.json()["outcome"] == "ingested"
    assert r1.json()["attachments"][0]["outcome"] == "ingested"

    # 2. Re-delivering exact same email -> idempotent duplicate
    r2 = _send_star_email(star_email_bytes, "Weekly_STAR_33353-20260912.xlsx")
    assert r2.status_code == 200, r2.text
    assert r2.json()["outcome"] == "duplicate"

    # 3. Verify GET /api/benchmarks/str returns the emailed week cleanly
    r_bench = client.get("/api/benchmarks/str?property=BW_SV", headers=_auth(admin_a))
    assert r_bench.status_code == 200, r_bench.text
    bench = r_bench.json()
    _assert_no_floats(bench)
    assert bench["has_data"] is True
    assert bench["selected_week_end"] == "2026-09-12"
    assert bench["chain_id"] == "52088"
    assert bench["available_weeks"][0]["row_count"] > 0

    # 4. Simulate an already-archived 'unsupported' Weekly STAR item in /inbox
    #    and click Reprocess -> flips straight to status='processed'!
    archived_star_bytes = _make_weekly_star_xlsx(
        week_start=date(2026, 8, 30),
        week_end=date(2026, 9, 5),
        my_occ_ratio=0.9223,
        comp_occ_ratio=0.7892,
        my_adr=114.33,
        comp_adr=123.78,
        my_revpar=105.44,
        comp_revpar=97.69,
    )
    factory = make_session_factory(app_role_engine)
    with factory() as s:
        bind_org_context(s, 1)
        old_item = archive_inbox_item(
            s,
            store,
            property_id="BW_SV",
            channel="email",
            filename="Weekly_STAR_33353-20260905.xlsx",
            data=archived_star_bytes,
            status="unsupported",
            pms_source="AUTOCLERK",
            error_message="not a recognized night-audit report for this property's PMS",
        )
        s.commit()
        old_item_id = old_item.item_id

    r_reproc = client.post(
        f"/api/inbox/{old_item_id}/reprocess",
        json={},
        headers=_auth(admin_a),
    )
    assert r_reproc.status_code == 200, r_reproc.text
    reproc_item = r_reproc.json()["item"]
    assert reproc_item["status"] == "processed"
    assert reproc_item["pms_source"] == "STR"
    assert reproc_item["report_type"] == "weekly_star"
    assert reproc_item["business_date"] == "2026-09-05"
    assert reproc_item["error_message"] is None

    # Confirm both weeks now appear in /api/benchmarks/str
    r_both = client.get("/api/benchmarks/str?property=BW_SV", headers=_auth(admin_a))
    assert r_both.status_code == 200
    assert [w["week_end"] for w in r_both.json()["available_weeks"]] == [
        "2026-09-12",
        "2026-09-05",
    ]
