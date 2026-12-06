"""OH-20 (ADR-013): mapping editor API, per-org overrides, open-period re-apply,
two-org FORCE RLS isolation, and the p1a0choice SKYTOUCH -> CHOICEADVANTAGE
migration under FORCE RLS."""

from datetime import date
from decimal import Decimal
import importlib.util

from fastapi.testclient import TestClient
from sqlalchemy import select, text

from tests.authkit import DEFAULT_ORG_ALIAS, make_authkit
from tests.grants import grant_role
from usali import gl_chart, gl_posting, reporting
from usali.db import make_session_factory
from usali.keycloak_admin import InMemoryKeycloakAdmin
from usali.mapping.loader import load_mappings
from usali.mapping.schedules import seed_schedules
from usali.models import (
    AuditEvent,
    FiscalCalendar,
    GlAccount,
    GlPostingLedger,
    IngestBatch,
    JournalEntry,
    MappingException,
    Organization,
    Property,
    UsaliFinancialFact,
)
from usali.schemas import StagedRecord
from usali.server import create_app
from usali.stage import stage_records
from usali.tenancy import bind_org_context
from usali.transform import transform


def _make_client(db_engine, tmp_path):
    verifier, mint = make_authkit()
    app = create_app(
        inbox_dir=tmp_path / "inbox",
        processed_dir=tmp_path / "processed",
        failed_dir=tmp_path / "failed",
        session_factory=make_session_factory(db_engine),
        token_verifier=verifier,
        keycloak_admin=InMemoryKeycloakAdmin(),
    )
    return TestClient(app), mint


def _auth_headers(mint, db_session, *, role: str, sub: str, org_id: int = 1, org_alias: str = DEFAULT_ORG_ALIAS):
    grant_role(db_session, role, sub=sub, org_id=org_id)
    tok = mint(roles=[role], sub=sub, organizations=[org_alias])
    return {"Authorization": f"Bearer {tok}"}


def _seed_base(db_session):
    db_session.merge(Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Founding"))
    db_session.flush()
    seed_schedules(db_session, "mapping/usali_schedules.yaml")
    load_mappings(db_session, "mapping/opera.yaml")
    load_mappings(db_session, "mapping/choiceadvantage.yaml")
    db_session.add(
        Property(property_id="HISJ", org_id=1, name="HISJ", pms_source="OPERA")
    )
    db_session.flush()
    db_session.add(
        FiscalCalendar(
            property_id="HISJ",
            calendar_type="calendar_month",
            fiscal_year_start_month=1,
            week_start_weekday=None,
        )
    )
    gl_chart.seed_chart(db_session, org_id=1)
    db_session.commit()


def test_get_mappings_returns_base_entries_unmapped_worklist_and_pickers(
    db_engine, db_session, tmp_path
):
    _seed_base(db_session)
    # Stage one mapped code (1000) and one unmapped franchise code (CUSTOM99).
    stage_records(
        db_session,
        [
            StagedRecord(
                property_id="HISJ",
                pms_source="OPERA",
                report_type="trial_balance",
                business_date=date(2026, 7, 7),
                pms_trx_code="1000",
                pms_trx_desc="Room Charge",
                raw_amount=Decimal("200.00"),
            ),
            StagedRecord(
                property_id="HISJ",
                pms_source="OPERA",
                report_type="trial_balance",
                business_date=date(2026, 7, 7),
                pms_trx_code="CUSTOM99",
                pms_trx_desc="Resort Amenity Fee",
                raw_amount=Decimal("35.00"),
            ),
        ],
        source_file="tb.pdf",
        file_hash="h1",
    )
    res = transform(db_session, source="OPERA", business_date=date(2026, 7, 7), edition=12)
    assert res.mapped == 1 and res.unmapped == 1
    db_session.commit()

    c, mint = _make_client(db_engine, tmp_path)
    h = _auth_headers(mint, db_session, role="accountant", sub="acct-reader")
    r = c.get("/api/mappings?source=OPERA&edition=12", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert body["pms_source"] == "OPERA"
    assert body["usali_edition"] == 12
    assert body["can_reapply"] is True
    assert len(body["schedules"]) > 0
    assert len(body["gl_accounts"]) > 0

    by_code = {e["mapping"]["pms_trx_code"]: e for e in body["entries"]}
    assert by_code["1000"]["mapping"]["origin"] == "base"
    assert by_code["1000"]["mapping"]["base"]["usali_line_item"] == "Room Revenue"
    assert by_code["1000"]["staged_count"] == 1

    assert len(body["unmapped"]) == 1
    assert body["unmapped"][0]["pms_trx_code"] == "CUSTOM99"
    assert body["unmapped"][0]["sample_description"] == "Resort Amenity Fee"
    assert body["unmapped"][0]["exception_count"] == 1
    assert body["unmapped"][0]["total_raw_amount"] == "35.0000"


def test_mutations_require_org_admin_and_validate_inputs(db_engine, db_session, tmp_path):
    _seed_base(db_session)
    c, mint = _make_client(db_engine, tmp_path)
    gm_h = _auth_headers(mint, db_session, role="property_gm", sub="gm-user")
    admin_h = _auth_headers(mint, db_session, role="org_admin", sub="map-admin")

    payload = {
        "usali_schedule_id": 1,
        "usali_major_category": "Operated Departments",
        "usali_sub_category": "Rooms",
        "usali_line_item": "Room Revenue",
        "gl_account_code": "4000",
        "review_status": "reviewed",
        "notes": "confirmed",
    }

    # Non-admin operator gets 403 on every mutation, 200 on read.
    assert c.get("/api/mappings?source=OPERA&edition=12", headers=gm_h).status_code == 200
    assert c.put("/api/mappings/OPERA/12/overrides/1000", json=payload, headers=gm_h).status_code == 403
    assert c.delete("/api/mappings/OPERA/12/overrides/1000", headers=gm_h).status_code == 403
    assert c.post("/api/mappings/OPERA/12/reapply", json={"pms_trx_code": "1000"}, headers=gm_h).status_code == 403

    # Validation refusals (422): unknown source, unknown schedule, unknown GL account, bad review_status.
    assert c.put("/api/mappings/BOGUS/12/overrides/1000", json=payload, headers=admin_h).status_code == 422
    assert c.put("/api/mappings/OPERA/99/overrides/1000", json=payload, headers=admin_h).status_code == 422
    assert c.put(
        "/api/mappings/OPERA/12/overrides/1000",
        json={**payload, "usali_schedule_id": 999},
        headers=admin_h,
    ).status_code == 422
    assert c.put(
        "/api/mappings/OPERA/12/overrides/1000",
        json={**payload, "gl_account_code": "9999-DOES-NOT-EXIST"},
        headers=admin_h,
    ).status_code == 422
    assert c.put(
        "/api/mappings/OPERA/12/overrides/1000",
        json={**payload, "review_status": "bogus"},
        headers=admin_h,
    ).status_code == 422

    # Inactive GL account is also refused.
    acct = db_session.execute(select(GlAccount).where(GlAccount.account_code == "4200")).scalar_one()
    acct.is_active = False
    db_session.commit()
    assert c.put(
        "/api/mappings/OPERA/12/overrides/1000",
        json={**payload, "gl_account_code": "4200"},
        headers=admin_h,
    ).status_code == 422

    # Deleting a non-existent override returns 404.
    assert c.delete("/api/mappings/OPERA/12/overrides/1000", headers=admin_h).status_code == 404


def test_override_lifecycle_special_codes_coverage_and_audit(db_engine, db_session, tmp_path):
    _seed_base(db_session)
    load_mappings(db_session, "mapping/autoclerk.yaml")
    db_session.commit()

    c, mint = _make_client(db_engine, tmp_path)
    h = _auth_headers(mint, db_session, role="org_admin", sub="map-admin")

    # 1. Confirming a needs-review base row (choiceADVANTAGE RM) clears needs_review for THIS org.
    r = c.put(
        "/api/mappings/CHOICEADVANTAGE/12/overrides/RM",
        json={
            "usali_schedule_id": 1,
            "usali_major_category": "Operated Departments",
            "usali_sub_category": "Rooms",
            "usali_line_item": "Room Revenue",
            "gl_account_code": "4000",
            "review_status": "reviewed",
            "notes": "Confirmed for our property",
        },
        headers=h,
    )
    assert r.status_code == 200
    body = r.json()
    assert body["origin"] == "override"
    assert body["review_status"] == "reviewed"
    assert body["confidence"] == "HIGH"
    assert body["base"]["review_status"] == "needs-review"
    assert body["updated_by"] == "map-admin"

    # Coverage immediately reflects the override (RM is no longer in needs_review).
    ca_cov = reporting._financial_coverage(db_session, "CHOICEADVANTAGE", 12)
    assert all(nr.code != "RM" for nr in ca_cov.needs_review)

    # 2. Custom code with pipe character (AutoClerk shape) round-trips cleanly.
    r_pipe = c.put(
        "/api/mappings/AUTOCLERK/12/overrides/ROOM%7CSPECIAL_FEE",
        json={
            "usali_schedule_id": 4,
            "usali_major_category": "Miscellaneous Income",
            "usali_sub_category": "Miscellaneous",
            "usali_line_item": "Special Fee",
            "gl_account_code": "4200",
            "review_status": "reviewed",
            "notes": None,
        },
        headers=h,
    )
    assert r_pipe.status_code == 200
    assert r_pipe.json()["pms_trx_code"] == "ROOM|SPECIAL_FEE"
    assert r_pipe.json()["origin"] == "custom"
    assert r_pipe.json()["base"] is None

    # 3. Deleting the override reverts RM to the global base.
    r_del = c.delete("/api/mappings/CHOICEADVANTAGE/12/overrides/RM", headers=h)
    assert r_del.status_code == 200
    assert r_del.json()["reverted_to"]["origin"] == "base"
    assert r_del.json()["reverted_to"]["review_status"] == "needs-review"

    # Deleting a custom code reverts to None (unmapped).
    r_del_custom = c.delete("/api/mappings/AUTOCLERK/12/overrides/ROOM%7CSPECIAL_FEE", headers=h)
    assert r_del_custom.status_code == 200
    assert r_del_custom.json()["reverted_to"] is None

    audits = db_session.execute(
        select(AuditEvent.action)
        .where(AuditEvent.resource_type == "mapping_override")
        .order_by(AuditEvent.event_id)
    ).scalars().all()
    assert audits == [
        "mapping_override_set",
        "mapping_override_set",
        "mapping_override_reset",
        "mapping_override_reset",
    ]


def test_reapply_updates_open_periods_reposts_gl_and_skips_closed_periods(
    db_engine, db_session, tmp_path
):
    """ADR-011 + ADR-013: saving an override does NOT rewrite history until
    explicit `reapply`; reapply resolves exceptions and reverse-and-reposts GL
    on OPEN periods, while leaving CLOSED periods completely untouched."""
    _seed_base(db_session)

    # Seed two months: June 2026 (will be CLOSED) and July 2026 (stays OPEN).
    # Each day has mapped Room Revenue (1000) + unmapped code (CUSTOM99).
    for biz_date, hsh in ((date(2026, 6, 15), "h-jun"), (date(2026, 7, 15), "h-jul")):
        stage_records(
            db_session,
            [
                StagedRecord(
                    property_id="HISJ",
                    pms_source="OPERA",
                    report_type="trial_balance",
                    business_date=biz_date,
                    pms_trx_code="1000",
                    pms_trx_desc="Room Charge",
                    raw_amount=Decimal("500.00"),
                ),
                StagedRecord(
                    property_id="HISJ",
                    pms_source="OPERA",
                    report_type="trial_balance",
                    business_date=biz_date,
                    pms_trx_code="CUSTOM99",
                    pms_trx_desc="Amenity Fee",
                    raw_amount=Decimal("25.00"),
                ),
            ],
            source_file=f"tb-{biz_date}.pdf",
            file_hash=hsh,
        )
        transform(db_session, source="OPERA", business_date=biz_date, edition=12)
        outcome = gl_posting.post_and_record(
            db_session,
            property_id="HISJ",
            business_date=biz_date,
            source_type="pms_daily",
            actor="seed",
        )
        assert outcome.status == "posted"

    # Close June (2026-P06); leave July (2026-P07) open.
    gl_posting.close_period(db_session, property_id="HISJ", period_key="2026-P06", actor="admin")
    db_session.commit()

    jun_ledger_before = db_session.execute(
        select(GlPostingLedger.entry_id).where(
            GlPostingLedger.property_id == "HISJ",
            GlPostingLedger.business_date == date(2026, 6, 15),
        )
    ).scalar_one()
    jul_ledger_before = db_session.execute(
        select(GlPostingLedger.entry_id).where(
            GlPostingLedger.property_id == "HISJ",
            GlPostingLedger.business_date == date(2026, 7, 15),
        )
    ).scalar_one()

    c, mint = _make_client(db_engine, tmp_path)
    h = _auth_headers(mint, db_session, role="org_admin", sub="map-admin")

    # 1. Save custom mapping for CUSTOM99 — history stays untouched until reapply.
    r_put = c.put(
        "/api/mappings/OPERA/12/overrides/CUSTOM99",
        json={
            "usali_schedule_id": 4,
            "usali_major_category": "Miscellaneous Income",
            "usali_sub_category": "Miscellaneous",
            "usali_line_item": "Amenity Fee",
            "gl_account_code": "4200",
            "review_status": "reviewed",
            "notes": "Property amenity fee",
        },
        headers=h,
    )
    assert r_put.status_code == 200
    assert db_session.execute(select(MappingException)).scalars().all() != []

    # 2. Explicit reapply: resolves July (open) + reposts GL; skips June (closed).
    r_apply = c.post(
        "/api/mappings/OPERA/12/reapply",
        json={"pms_trx_code": "CUSTOM99"},
        headers=h,
    )
    assert r_apply.status_code == 200
    body = r_apply.json()
    assert body["reapplied_dates"] == ["2026-07-15"]
    assert body["skipped_closed_dates"] == ["2026-06-15"]
    assert body["facts_written"] == 1
    assert body["exceptions_resolved"] == 1
    assert body["gl_reposted"] == 1

    db_session.expire_all()
    # June's closed exception & GL entry were never modified.
    jun_excs = db_session.execute(
        select(MappingException).where(MappingException.business_date == date(2026, 6, 15))
    ).scalars().all()
    assert len(jun_excs) == 1
    jun_ledger_after = db_session.execute(
        select(GlPostingLedger.entry_id).where(
            GlPostingLedger.property_id == "HISJ",
            GlPostingLedger.business_date == date(2026, 6, 15),
        )
    ).scalar_one()
    assert jun_ledger_after == jun_ledger_before

    # July's exception is gone, fact is written, and GL entry reversed + reposted.
    jul_excs = db_session.execute(
        select(MappingException).where(MappingException.business_date == date(2026, 7, 15))
    ).scalars().all()
    assert jul_excs == []
    jul_ledger_after = db_session.execute(
        select(GlPostingLedger.entry_id).where(
            GlPostingLedger.property_id == "HISJ",
            GlPostingLedger.business_date == date(2026, 7, 15),
        )
    ).scalar_one()
    assert jul_ledger_after != jul_ledger_before
    # Reversal + replacement entries exist in the immutable journal.
    jul_entries = db_session.execute(
        select(JournalEntry).where(
            JournalEntry.property_id == "HISJ",
            JournalEntry.business_date == date(2026, 7, 15),
        )
    ).scalars().all()
    assert len(jul_entries) == 3  # original + reversal + repost

    # 3. Reapply refuses HOTELKEY (SOURCE_NOTICES) with 422.
    assert (
        c.post("/api/mappings/HOTELKEY/12/reapply", json={"pms_trx_code": "ROOM"}, headers=h)
        .status_code
        == 422
    )


def test_two_org_rls_isolation_on_mapping_overrides(app_role_engine, db_session, tmp_path):
    """FORCE RLS wall on `org_mapping_override`: org 1's override affects org 1's
    transform & API reads and is completely invisible to org 2."""
    db_session.merge(Organization(org_id=1, kc_org_alias="org-one", name="Org One"))
    db_session.merge(Organization(org_id=2, kc_org_alias="org-two", name="Org Two"))
    db_session.flush()
    seed_schedules(db_session, "mapping/usali_schedules.yaml")
    load_mappings(db_session, "mapping/opera.yaml")
    db_session.add(Property(property_id="P1", org_id=1, name="P1", pms_source="OPERA"))
    db_session.add(Property(property_id="P2", org_id=2, name="P2", pms_source="OPERA"))
    db_session.commit()

    # Use the RLS-bound usali_app role for the HTTP surface.
    c, mint = _make_client(app_role_engine, tmp_path)
    h1 = _auth_headers(mint, db_session, role="org_admin", sub="admin-1", org_id=1, org_alias="org-one")
    h2 = _auth_headers(mint, db_session, role="org_admin", sub="admin-2", org_id=2, org_alias="org-two")

    # Org 1 overrides OPERA 1000 to a custom line item.
    r1 = c.put(
        "/api/mappings/OPERA/12/overrides/1000",
        json={
            "usali_schedule_id": 1,
            "usali_major_category": "Operated Departments",
            "usali_sub_category": "Rooms",
            "usali_line_item": "Org 1 Suites Revenue",
            "gl_account_code": "4000",
            "review_status": "reviewed",
            "notes": "Org 1 only",
        },
        headers=h1,
    )
    assert r1.status_code == 200

    # Org 2 still sees the untouched global base for OPERA 1000 and cannot delete org 1's override.
    r2 = c.get("/api/mappings?source=OPERA&edition=12", headers=h2)
    assert r2.status_code == 200
    org2_1000 = {e["mapping"]["pms_trx_code"]: e["mapping"] for e in r2.json()["entries"]}["1000"]
    assert org2_1000["origin"] == "base"
    assert org2_1000["usali_line_item"] == "Room Revenue"
    assert c.delete("/api/mappings/OPERA/12/overrides/1000", headers=h2).status_code == 404

    # Running transform under org 1 vs org 2 produces each org's own classification.
    app_sf = make_session_factory(app_role_engine)
    with app_sf() as s1:
        bind_org_context(s1, 1)
        stage_records(
            s1,
            [
                StagedRecord(
                    property_id="P1", pms_source="OPERA", report_type="trial_balance",
                    business_date=date(2026, 7, 7), pms_trx_code="1000",
                    pms_trx_desc="Room", raw_amount=Decimal("100.00"),
                )
            ],
            source_file="p1.pdf", file_hash="hp1",
        )
        transform(s1, source="OPERA", business_date=date(2026, 7, 7), edition=12)
        s1.commit()
        f1 = s1.execute(select(UsaliFinancialFact)).scalar_one()
        assert f1.usali_line_item == "Org 1 Suites Revenue"

    with app_sf() as s2:
        bind_org_context(s2, 2)
        stage_records(
            s2,
            [
                StagedRecord(
                    property_id="P2", pms_source="OPERA", report_type="trial_balance",
                    business_date=date(2026, 7, 7), pms_trx_code="1000",
                    pms_trx_desc="Room", raw_amount=Decimal("100.00"),
                )
            ],
            source_file="p2.pdf", file_hash="hp2",
        )
        transform(s2, source="OPERA", business_date=date(2026, 7, 7), edition=12)
        s2.commit()
        f2 = s2.execute(select(UsaliFinancialFact)).scalar_one()
        assert f2.usali_line_item == "Room Revenue"


def test_p1a0choice_migration_renames_skytouch_under_force_rls_and_restores_force(db_engine, db_session):
    """Verify p1a0choice's helper renames SKYTOUCH -> CHOICEADVANTAGE across
    FORCE RLS tables and global reference tables, restores FORCE RLS on every
    table, and reverses cleanly on downgrade."""
    spec = importlib.util.spec_from_file_location(
        "p1a0choice",
        "migrations/versions/p1a0choice_rename_skytouch_to_choiceadvantage.py",
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    db_session.merge(Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Founding"))
    db_session.flush()
    db_session.add(Property(property_id="OLDST", org_id=1, name="Old ST", pms_source="SKYTOUCH"))
    db_session.add(
        IngestBatch(
            org_id=1,
            pms_source="SKYTOUCH",
            report_type="hotel_journal",
            source_file="pack.pdf",
            file_hash="h-old",
            status="staged",
            row_count=0,
        )
    )
    db_session.commit()
    db_session.close()

    with db_engine.begin() as conn:
        mod._rename_source(conn, "SKYTOUCH", "CHOICEADVANTAGE")
        # Every forced table still has relforcerowsecurity = true.
        for tbl in mod._FORCED_TABLES:
            forced = conn.execute(
                text("SELECT relforcerowsecurity FROM pg_class WHERE relname = :t"),
                {"t": tbl},
            ).scalar_one()
            assert forced is True, f"{tbl} lost FORCE RLS"

    db_session.expire_all()
    assert db_session.get(Property, "OLDST").pms_source == "CHOICEADVANTAGE"
    assert db_session.execute(select(IngestBatch.pms_source)).scalar_one() == "CHOICEADVANTAGE"
    db_session.close()

    # Symmetric downgrade restores SKYTOUCH.
    with db_engine.begin() as conn:
        mod._rename_source(conn, "CHOICEADVANTAGE", "SKYTOUCH")
    db_session.expire_all()
    assert db_session.get(Property, "OLDST").pms_source == "SKYTOUCH"
