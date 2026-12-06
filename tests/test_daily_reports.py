"""OH-24: Night-audit report repository with append-only sign-off.

Pins:
- Ingestion persistence (single report, pack with dropped guest-PII sections,
  HotelKey XLSX with dropped Guest Name / User: cells, intake_channel tagging).
- Idempotent exact re-upload vs. append-only revised re-upload versioning.
- Day summary, substring search over redacted extracts, and detail inspection.
- Append-only review lifecycle (flag validation, approve, re-approve after flag,
  day-level sign-off, AuditEvent emission).
- RBAC (department_manager read-only; property_gm confined to assigned property;
  accountant/org_admin org-wide).
- DB-level append-only grants (`REVOKE UPDATE, DELETE` from `usali_app`) and
  2-org FORCE RLS isolation under `usali_app`.
"""

from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import ProgrammingError

from tests.authkit import DEFAULT_ORG_ALIAS, make_authkit
from tests.grants import grant_role
from tests.orgwall import app_role_url
from usali.auth import ACTIVE_ORG_HEADER
from usali.db import make_engine, make_session_factory
from usali.ingestion import process_bytes, process_pack_bytes
from usali.keycloak_admin import InMemoryKeycloakAdmin
from usali.mapping.loader import load_mappings
from usali.mapping.property_registry import ensure_default_org, seed_properties
from usali.mapping.schedules import seed_schedules
from usali.models import (
    AuditEvent,
    NightAuditReport,
    NightAuditReportReview,
    Organization,
    Property,
)
from usali.opener import SoftwareOpener
from usali.photo_store import InMemoryPhotoStore
from usali.server import create_app
from usali.tenancy import bind_org_context

SAMPLES = Path("docs/reference/samples")
OPERA_FLASH = SAMPLES / "Manager Flash 07.07.2026 - Opera.pdf"
OPERA_TB = SAMPLES / "Trial Balance 07.07.2026 - Opera.pdf"
OPERA_MARKET = SAMPLES / "Market Code Statistics 07.07.2026 - Opera.pdf"
CA_PACK = SAMPLES / "choiceADVANTAGE - Standard Audit Pack (mock).pdf"
HK_SETTLEMENT = Path("tests/fixtures/hotelkey/settlement_2026-09-07.xlsx")


def _seed(db_session, *dicts: str) -> None:
    db_session.merge(Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Org One"))
    db_session.flush()
    seed_schedules(db_session, "mapping/usali_schedules.yaml")
    for d in dicts:
        load_mappings(db_session, f"mapping/{d}.yaml")
    seed_properties(db_session, "mapping/properties.yaml")
    db_session.commit()


def _make_client(db_engine, tmp_path: Path, verifier) -> TestClient:
    app = create_app(
        inbox_dir=tmp_path / "in",
        processed_dir=tmp_path / "done",
        failed_dir=tmp_path / "fail",
        session_factory=make_session_factory(db_engine),
        token_verifier=verifier,
        keycloak_admin=InMemoryKeycloakAdmin(),
        photo_store=InMemoryPhotoStore(),
        opener=SoftwareOpener.generate(key_id="oh24"),
    )
    return TestClient(app)


def _headers(
    mint, *, roles: list[str], sub: str, username: str = "reviewer", alias: str = DEFAULT_ORG_ALIAS
) -> dict[str, str]:
    tok = mint(
        roles=roles,
        sub=sub,
        organizations=[alias],
        extra_claims={"preferred_username": username},
    )
    return {"Authorization": f"Bearer {tok}", ACTIVE_ORG_HEADER: alias}


def test_single_report_persists_redacted_extract_idempotently_and_versions_revisions(
    db_session, tmp_path
):
    _seed(db_session, "opera")
    raw = OPERA_FLASH.read_bytes()

    process_bytes(
        db_session,
        raw,
        OPERA_FLASH.name,
        processed_dir=tmp_path / "done",
        failed_dir=tmp_path / "fail",
        intake_channel="night_audit",
    )
    rows = db_session.execute(select(NightAuditReport)).scalars().all()
    assert len(rows) == 1
    first = rows[0]
    assert first.property_id == "HISJ"
    assert first.pms_source == "OPERA"
    assert first.report_type == "manager_flash"
    assert first.business_date == date(2026, 7, 7)
    assert first.kind == "single"
    assert first.intake_channel == "night_audit"
    assert first.rendered_text.strip() != ""
    assert len(first.words) > 0

    # Identical bytes re-ingested -> idempotent (still 1 row).
    process_bytes(
        db_session,
        raw,
        OPERA_FLASH.name,
        processed_dir=tmp_path / "done",
        failed_dir=tmp_path / "fail",
        intake_channel="upload",
    )
    assert len(db_session.execute(select(NightAuditReport)).scalars().all()) == 1

    # Revised bytes (trailing PDF comment changes sha256) -> appends revision 2.
    revised = raw + b"\n% revised export\n"
    process_bytes(
        db_session,
        revised,
        "Manager Flash 07.07.2026 - Opera (revised).pdf",
        processed_dir=tmp_path / "done",
        failed_dir=tmp_path / "fail",
        intake_channel="upload",
    )
    all_rows = db_session.execute(
        select(NightAuditReport).order_by(NightAuditReport.report_id.asc())
    ).scalars().all()
    assert len(all_rows) == 2
    assert all_rows[0].file_sha256 != all_rows[1].file_sha256


def test_pack_and_hotelkey_xlsx_enforce_oh32_redaction_before_postgres(
    db_session, tmp_path
):
    _seed(db_session, "choiceadvantage")
    process_pack_bytes(
        db_session,
        CA_PACK.read_bytes(),
        CA_PACK.name,
        processed_dir=tmp_path / "done",
        failed_dir=tmp_path / "fail",
        intake_channel="email",
    )
    pack_rows = db_session.execute(
        select(NightAuditReport).where(NightAuditReport.property_id == "STDEMO")
    ).scalars().all()
    assert {r.report_type for r in pack_rows} == {"hotel_journal", "hotel_statistics"}
    for r in pack_rows:
        assert r.kind == "pack"
        assert r.intake_channel == "email"
        assert set(r.sections_dropped) == {"A/R Aging", "Cancellation List"}
        # Guest identity from the dropped Cancellation List must never reach Postgres.
        assert "Test Guest One" not in r.rendered_text
        assert all("Test Guest One" not in str(w.get("text", "")) for w in r.words)

    if HK_SETTLEMENT.exists():
        process_bytes(
            db_session,
            HK_SETTLEMENT.read_bytes(),
            HK_SETTLEMENT.name,
            processed_dir=tmp_path / "done",
            failed_dir=tmp_path / "fail",
            intake_channel="upload",
        )
        hk_row = db_session.execute(
            select(NightAuditReport).where(NightAuditReport.report_type == "settlement")
        ).scalar_one()
        assert hk_row.redaction_stats.get("cells_dropped", 0) > 0
        assert hk_row.redaction_stats.get("header_cells_dropped", 0) > 0
        assert "Guest Name" not in hk_row.rendered_text
        assert "User:" not in hk_row.rendered_text


def test_api_search_day_rollup_signoff_lifecycle_and_rbac(
    db_session, db_engine, tmp_path
):
    _seed(db_session, "opera", "choiceadvantage")
    for pdf in (OPERA_FLASH, OPERA_TB, OPERA_MARKET):
        process_bytes(
            db_session,
            pdf.read_bytes(),
            pdf.name,
            processed_dir=tmp_path / "done",
            failed_dir=tmp_path / "fail",
            intake_channel="night_audit",
        )
    # Also ingest a revised Manager Flash so revision switching is exercised.
    process_bytes(
        db_session,
        OPERA_FLASH.read_bytes() + b"\n% rev2\n",
        "Manager Flash 07.07.2026 - rev2.pdf",
        processed_dir=tmp_path / "done",
        failed_dir=tmp_path / "fail",
        intake_channel="upload",
    )
    # And ingest STDEMO pack to test GM property confinement.
    process_pack_bytes(
        db_session,
        CA_PACK.read_bytes(),
        CA_PACK.name,
        processed_dir=tmp_path / "done",
        failed_dir=tmp_path / "fail",
        intake_channel="email",
    )

    grant_role(db_session, "org_admin", sub="admin-1", org_id=1)
    grant_role(db_session, "accountant", sub="acct-1", org_id=1)
    grant_role(db_session, "property_gm", sub="gm-hisj", org_id=1, property_id="HISJ")
    grant_role(db_session, "department_manager", sub="dm-hisj", org_id=1, property_id="HISJ")

    verifier, mint = make_authkit()
    client = _make_client(db_engine, tmp_path, verifier)

    admin_h = _headers(mint, roles=["org_admin"], sub="admin-1", username="alice.admin")
    acct_h = _headers(mint, roles=["accountant"], sub="acct-1", username="bob.acct")
    gm_h = _headers(mint, roles=["property_gm"], sub="gm-hisj", username="gina.gm")
    dm_h = _headers(mint, roles=["department_manager"], sub="dm-hisj", username="dan.mgr")

    # 1. Day rollup shows 3/3 required Opera reports, pending review.
    days_resp = client.get("/api/daily-reports/days?property_id=HISJ", headers=admin_h)
    assert days_resp.status_code == 200, days_resp.text
    days = days_resp.json()["days"]
    assert len(days) == 1
    assert days[0]["business_date"] == "2026-07-07"
    assert days[0]["expected_count"] == 3
    assert days[0]["received_count"] == 3
    assert days[0]["unreviewed_count"] == 3
    assert days[0]["day_status"] == "pending_review"

    # 2. Default list hides superseded revision; include_superseded=true shows all 4.
    list_resp = client.get("/api/daily-reports?property_id=HISJ", headers=dm_h)
    assert list_resp.status_code == 200, list_resp.text
    reports = list_resp.json()["reports"]
    assert len(reports) == 3
    flash_row = next(r for r in reports if r["report_type"] == "manager_flash")
    assert flash_row["revision_count"] == 2
    assert flash_row["is_latest"] is True

    all_resp = client.get(
        "/api/daily-reports?property_id=HISJ&include_superseded=true", headers=admin_h
    )
    assert len(all_resp.json()["reports"]) == 4

    # 3. Substring search matches rendered_text.
    search_resp = client.get(
        "/api/daily-reports?property_id=HISJ&q=Trial%20Balance", headers=admin_h
    )
    assert search_resp.status_code == 200
    assert any(r["report_type"] == "trial_balance" for r in search_resp.json()["reports"])

    # 4. Detail endpoint includes rendered_text, words, revisions.
    flash_id = flash_row["report_id"]
    detail_resp = client.get(f"/api/daily-reports/{flash_id}", headers=dm_h)
    assert detail_resp.status_code == 200, detail_resp.text
    detail = detail_resp.json()
    assert len(detail["revisions"]) == 2
    assert detail["rendered_text"] != ""
    assert detail["reviews"] == []

    # 5. RBAC: department_manager is read-only (403 on review and sign-off-day).
    assert (
        client.post(
            f"/api/daily-reports/{flash_id}/review",
            json={"status": "approved"},
            headers=dm_h,
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/daily-reports/sign-off-day",
            json={"property_id": "HISJ", "business_date": "2026-07-07"},
            headers=dm_h,
        ).status_code
        == 403
    )

    # 6. RBAC: property_gm confined to HISJ (403 on STDEMO read or sign-off).
    assert (
        client.get("/api/daily-reports?property_id=STDEMO", headers=gm_h).status_code == 403
    )
    stdemo_id = db_session.execute(
        select(NightAuditReport.report_id).where(NightAuditReport.property_id == "STDEMO")
    ).scalars().first()
    assert stdemo_id is not None
    assert client.get(f"/api/daily-reports/{stdemo_id}", headers=gm_h).status_code == 403
    assert (
        client.post(
            f"/api/daily-reports/{stdemo_id}/review",
            json={"status": "approved"},
            headers=gm_h,
        ).status_code
        == 403
    )

    # 7. Flagging requires a note >= 3 chars (whitespace-only rejected).
    bad_flag = client.post(
        f"/api/daily-reports/{flash_id}/review",
        json={"status": "flagged", "note": "   "},
        headers=gm_h,
    )
    assert bad_flag.status_code == 422

    # 8. GM flags flash -> day_status becomes flagged.
    flag_resp = client.post(
        f"/api/daily-reports/{flash_id}/review",
        json={"status": "flagged", "note": "Verify complimentary rooms count"},
        headers=gm_h,
    )
    assert flag_resp.status_code == 201, flag_resp.text
    assert flag_resp.json()["review_status"] == "flagged"
    assert flag_resp.json()["reviewed_by"] == "gina.gm"
    assert (
        client.get("/api/daily-reports/days?property_id=HISJ", headers=admin_h).json()["days"][0][
            "day_status"
        ]
        == "flagged"
    )

    # 9. Accountant approves flash -> append-only timeline now has 2 reviews.
    approve_resp = client.post(
        f"/api/daily-reports/{flash_id}/review",
        json={"status": "approved", "note": "Comp rooms verified against folio log"},
        headers=acct_h,
    )
    assert approve_resp.status_code == 201, approve_resp.text
    assert approve_resp.json()["review_status"] == "approved"
    assert len(approve_resp.json()["reviews"]) == 2
    assert approve_resp.json()["reviews"][0]["status"] == "approved"
    assert approve_resp.json()["reviews"][1]["status"] == "flagged"

    # 10. Day-level sign-off approves the remaining 2 reports and skips the already-approved 1.
    sign_off = client.post(
        "/api/daily-reports/sign-off-day",
        json={"property_id": "HISJ", "business_date": "2026-07-07", "note": "All tie"},
        headers=admin_h,
    )
    assert sign_off.status_code == 201, sign_off.text
    assert sign_off.json()["signed_off_count"] == 2
    assert sign_off.json()["already_approved_count"] == 1

    days_after = client.get("/api/daily-reports/days?property_id=HISJ", headers=admin_h).json()["days"]
    assert days_after[0]["day_status"] == "complete_approved"
    assert days_after[0]["approved_count"] == 3
    assert days_after[0]["unreviewed_count"] == 0

    # Signing off a date with no archived reports returns 409.
    empty_day = client.post(
        "/api/daily-reports/sign-off-day",
        json={"property_id": "HISJ", "business_date": "2026-01-01"},
        headers=admin_h,
    )
    assert empty_day.status_code == 409

    # Audit events emitted for reviews and day sign-off.
    actions = {
        a
        for (a,) in db_session.execute(select(AuditEvent.action)).all()
    }
    assert "night_audit_report_reviewed" in actions
    assert "night_audit_day_signed_off" in actions


def test_append_only_grants_and_two_org_force_rls_isolation(
    db_session, db_url, tmp_path
):
    ensure_default_org(db_session)
    db_session.merge(Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Org One"))
    db_session.add(Organization(org_id=2, kc_org_alias="rival-org", name="Rival Org"))
    db_session.flush()
    seed_schedules(db_session, "mapping/usali_schedules.yaml")
    load_mappings(db_session, "mapping/opera.yaml")
    seed_properties(db_session, "mapping/properties.yaml")
    db_session.add(Property(property_id="RIVAL1", org_id=2, name="Rival Hotel", pms_source="opera"))
    db_session.commit()

    process_bytes(
        db_session,
        OPERA_FLASH.read_bytes(),
        OPERA_FLASH.name,
        processed_dir=tmp_path / "done",
        failed_dir=tmp_path / "fail",
    )
    rep = db_session.execute(select(NightAuditReport)).scalar_one()
    rev = NightAuditReportReview(
        org_id=1,
        report_id=rep.report_id,
        property_id=rep.property_id,
        status="approved",
        note="ok",
        reviewer_subject="admin-1",
        reviewer_username="alice",
    )
    db_session.add(rev)
    db_session.commit()
    report_id = rep.report_id
    review_id = rev.review_id
    db_session.close()

    app_engine = make_engine(app_role_url(db_url))
    try:
        app_factory = make_session_factory(app_engine)

        # 1. Org 1 sees its own rows; Org 2 sees zero rows under FORCE RLS.
        with app_factory() as s1:
            bind_org_context(s1, 1)
            assert len(s1.execute(select(NightAuditReport)).scalars().all()) == 1
            assert len(s1.execute(select(NightAuditReportReview)).scalars().all()) == 1

        with app_factory() as s2:
            bind_org_context(s2, 2)
            assert s2.execute(select(NightAuditReport)).scalars().all() == []
            assert s2.execute(select(NightAuditReportReview)).scalars().all() == []

        # 2. Both tables are append-only by grant: UPDATE and DELETE refused for usali_app.
        with app_engine.connect() as conn:
            conn.execute(text("SELECT set_config('app.org_id', '1', false)"))
            for sql in (
                f"UPDATE night_audit_report SET title = 'tampered' WHERE report_id = {report_id}",
                f"DELETE FROM night_audit_report WHERE report_id = {report_id}",
                f"UPDATE night_audit_report_review SET status = 'flagged' WHERE review_id = {review_id}",
                f"DELETE FROM night_audit_report_review WHERE review_id = {review_id}",
            ):
                with pytest.raises(ProgrammingError):
                    conn.execute(text(sql))
                conn.rollback()
    finally:
        app_engine.dispose()
