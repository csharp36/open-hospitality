"""Phase 1A backend tests: flexible pay schedules & kiosk locale surfaces."""

from __future__ import annotations

import io
from datetime import UTC, date, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.authkit import make_authkit
from tests.employees import make_employee
from tests.grants import grant_role
from tests.test_kiosk_face import FakeEngine, _JPEG, _MARIA, _V
from tests.test_payroll_run import _sealed_profile
from tests.test_pii_api import _client as _pii_client
from tests.test_schedule_api import (
    _add as _add_shift,
    _admin as _sched_admin,
    _client as _sched_client,
    _kiosk as _sched_kiosk,
    _make_week,
    _punch_day,
    _seed as _sched_seed,
    _shift as _shift_body,
)
from usali.db import make_session_factory
from usali.face_match import embedding_to_bytes
from usali.keycloak_admin import InMemoryKeycloakAdmin
from usali.kiosk import mint_device_token
from usali.mapping.property_registry import DEFAULT_ORG_ALIAS
from usali.models import (
    Department,
    EmployeeAssignment,
    EmployeeFaceTemplate,
    KioskDevice,
    Organization,
    PaySchedule,
    Position,
    Property,
    Punch,
)
from usali.opener import SoftwareOpener
from usali.payroll_run import assemble_pay_run_entries
from usali.photo_store import InMemoryPhotoStore
from usali.server import create_app
from usali.timecards import (
    PAY_FREQUENCIES,
    assemble_timecard,
    period_for,
    resolve_employee_pay_schedule,
)

_ANCHOR = date(2026, 1, 5)  # Monday


# --- 1. period_for across all 4 frequencies -----------------------------------


def test_pay_frequencies_constant():
    assert PAY_FREQUENCIES == frozenset({"weekly", "biweekly", "semi_monthly", "monthly"})


def test_period_for_biweekly_default_and_explicit():
    assert period_for(date(2026, 1, 5), _ANCHOR) == (date(2026, 1, 5), date(2026, 1, 18))
    assert period_for(date(2026, 1, 18), _ANCHOR, frequency="biweekly") == (
        date(2026, 1, 5),
        date(2026, 1, 18),
    )
    assert period_for(date(2026, 1, 19), _ANCHOR, frequency="biweekly") == (
        date(2026, 1, 19),
        date(2026, 2, 1),
    )
    # Before anchor
    assert period_for(date(2026, 1, 4), _ANCHOR, frequency="biweekly") == (
        date(2025, 12, 22),
        date(2026, 1, 4),
    )


def test_period_for_weekly():
    assert period_for(date(2026, 1, 5), _ANCHOR, frequency="weekly") == (
        date(2026, 1, 5),
        date(2026, 1, 11),
    )
    assert period_for(date(2026, 1, 11), _ANCHOR, frequency="weekly") == (
        date(2026, 1, 5),
        date(2026, 1, 11),
    )
    assert period_for(date(2026, 1, 12), _ANCHOR, frequency="weekly") == (
        date(2026, 1, 12),
        date(2026, 1, 18),
    )
    assert period_for(date(2026, 1, 4), _ANCHOR, frequency="weekly") == (
        date(2025, 12, 29),
        date(2026, 1, 4),
    )


def test_period_for_semi_monthly_including_feb_leap_and_non_leap():
    # First half: 1st–15th
    assert period_for(date(2026, 7, 1), _ANCHOR, frequency="semi_monthly") == (
        date(2026, 7, 1),
        date(2026, 7, 15),
    )
    assert period_for(date(2026, 7, 15), _ANCHOR, frequency="semi_monthly") == (
        date(2026, 7, 1),
        date(2026, 7, 15),
    )
    # Second half: 16th–31st (31-day month)
    assert period_for(date(2026, 7, 16), _ANCHOR, frequency="semi_monthly") == (
        date(2026, 7, 16),
        date(2026, 7, 31),
    )
    # 30-day month
    assert period_for(date(2026, 4, 20), _ANCHOR, frequency="semi_monthly") == (
        date(2026, 4, 16),
        date(2026, 4, 30),
    )
    # February non-leap year (2026)
    assert period_for(date(2026, 2, 16), _ANCHOR, frequency="semi_monthly") == (
        date(2026, 2, 16),
        date(2026, 2, 28),
    )
    # February leap year (2024)
    assert period_for(date(2024, 2, 29), _ANCHOR, frequency="semi_monthly") == (
        date(2024, 2, 16),
        date(2024, 2, 29),
    )


def test_period_for_monthly_including_feb_leap_and_non_leap():
    assert period_for(date(2026, 1, 15), _ANCHOR, frequency="monthly") == (
        date(2026, 1, 1),
        date(2026, 1, 31),
    )
    assert period_for(date(2026, 4, 1), _ANCHOR, frequency="monthly") == (
        date(2026, 4, 1),
        date(2026, 4, 30),
    )
    # Feb non-leap
    assert period_for(date(2026, 2, 14), _ANCHOR, frequency="monthly") == (
        date(2026, 2, 1),
        date(2026, 2, 28),
    )
    # Feb leap
    assert period_for(date(2024, 2, 14), _ANCHOR, frequency="monthly") == (
        date(2024, 2, 1),
        date(2024, 2, 29),
    )


def test_period_for_unknown_frequency_raises():
    with pytest.raises(ValueError, match="unsupported pay frequency"):
        period_for(date(2026, 1, 5), _ANCHOR, frequency="quarterly")


# --- 2. resolve_employee_pay_schedule -----------------------------------------


def test_resolve_employee_pay_schedule_primary_fallback_and_ambiguous(db_session):
    db_session.add(Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Org"))
    db_session.add(Property(property_id="LON1", org_id=1, name="London", pms_source="OPERA"))
    db_session.add(Property(property_id="MAN1", org_id=1, name="Manchester", pms_source="OPERA"))
    db_session.flush()
    db_session.add(
        PaySchedule(
            property_id="LON1",
            frequency="monthly",
            anchor=date(2026, 1, 1),
            check_date_offset_days=5,
        )
    )
    emp = make_employee(db_session, property_id="LON1", full_name="Alice UK", pay_type="hourly")
    db_session.flush()

    # Active primary at LON1 -> monthly
    assert resolve_employee_pay_schedule(
        db_session, emp.employee_id, date(2026, 7, 10), default_anchor=_ANCHOR
    ) == ("monthly", date(2026, 1, 1))

    # Terminated / inactive primary without effective_to -> falls back to active_only=False
    asgn = db_session.execute(
        select(EmployeeAssignment).where(EmployeeAssignment.employee_id == emp.employee_id)
    ).scalar_one()
    asgn.status = "inactive"
    db_session.flush()
    assert resolve_employee_pay_schedule(
        db_session, emp.employee_id, date(2026, 7, 10), default_anchor=_ANCHOR
    ) == ("monthly", date(2026, 1, 1))

    # Ambiguous primary assignments (an open primary + overlapping dated primary)
    # -> never raises, falls back cleanly to ("biweekly", default_anchor)
    asgn.status = "active"
    db_session.add(
        EmployeeAssignment(
            employee_id=emp.employee_id,
            property_id="MAN1",
            is_primary=True,
            status="active",
            effective_from=date(2026, 1, 1),
            effective_to=date(2030, 1, 1),
        )
    )
    db_session.flush()
    assert resolve_employee_pay_schedule(
        db_session, emp.employee_id, date(2026, 7, 10), default_anchor=_ANCHOR
    ) == ("biweekly", _ANCHOR)

    # Employee at property with no PaySchedule -> default biweekly
    emp2 = make_employee(db_session, property_id="MAN1", full_name="Bob UK", pay_type="hourly")
    db_session.flush()
    assert resolve_employee_pay_schedule(
        db_session, emp2.employee_id, date(2026, 7, 10), default_anchor=_ANCHOR
    ) == ("biweekly", _ANCHOR)


# --- 3. PUT /api/payroll/properties/{id}/pay-schedule -------------------------


def test_put_pay_schedule_all_four_frequencies_and_invalid_422(
    db_engine, db_session, tmp_path
):
    db_session.add(Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Org"))
    db_session.add(Property(property_id="HISJ", org_id=1, name="HISJ", pms_source="OPERA"))
    grant_role(db_session, "payroll_admin", sub="pa")
    db_session.commit()

    op = SoftwareOpener.generate(key_id="dev-1")
    verifier, mint = make_authkit()
    c = _pii_client(db_engine, tmp_path, verifier, op)
    pa = {"Authorization": f"Bearer {mint(roles=['payroll_admin'], sub='pa')}"}

    # Invalid frequency -> 422, nothing stored
    r_bad = c.put(
        "/api/payroll/properties/HISJ/pay-schedule",
        headers=pa,
        json={"frequency": "quarterly", "anchor": "2026-01-05"},
    )
    assert r_bad.status_code == 422
    assert db_session.execute(select(PaySchedule)).scalars().all() == []

    # Weekly: off-grid (+3d) -> 422; on-grid (+7d) -> 200
    r_w_bad = c.put(
        "/api/payroll/properties/HISJ/pay-schedule",
        headers=pa,
        json={"frequency": "weekly", "anchor": "2026-01-08"},
    )
    assert r_w_bad.status_code == 422
    r_w_ok = c.put(
        "/api/payroll/properties/HISJ/pay-schedule",
        headers=pa,
        json={"frequency": "weekly", "anchor": "2026-01-12", "check_date_offset_days": 3},
    )
    assert r_w_ok.status_code == 200
    assert r_w_ok.json()["frequency"] == "weekly"
    assert r_w_ok.json()["anchor"] == "2026-01-12"

    # Biweekly: +7d (not % 14) -> 422; +14d -> 200
    r_bw_bad = c.put(
        "/api/payroll/properties/HISJ/pay-schedule",
        headers=pa,
        json={"frequency": "biweekly", "anchor": "2026-01-12"},
    )
    assert r_bw_bad.status_code == 422
    r_bw_ok = c.put(
        "/api/payroll/properties/HISJ/pay-schedule",
        headers=pa,
        json={"frequency": "biweekly", "anchor": "2026-01-19"},
    )
    assert r_bw_ok.status_code == 200
    assert r_bw_ok.json()["frequency"] == "biweekly"

    # Semi-monthly: any date (not on Monday grid) -> 200
    r_sm = c.put(
        "/api/payroll/properties/HISJ/pay-schedule",
        headers=pa,
        json={"frequency": "semi_monthly", "anchor": "2026-01-01", "check_date_offset_days": 4},
    )
    assert r_sm.status_code == 200
    assert r_sm.json()["frequency"] == "semi_monthly"
    assert r_sm.json()["anchor"] == "2026-01-01"

    # Monthly: any date (not on Monday grid) -> 200
    r_mo = c.put(
        "/api/payroll/properties/HISJ/pay-schedule",
        headers=pa,
        json={"frequency": "monthly", "anchor": "2026-01-01", "check_date_offset_days": 5},
    )
    assert r_mo.status_code == 200
    assert r_mo.json()["frequency"] == "monthly"
    assert r_mo.json()["anchor"] == "2026-01-01"


# --- 4. assemble_timecard + assemble_pay_run_entries for monthly property -----


def test_monthly_assemble_timecard_and_pay_run_entries(db_session):
    db_session.add(Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Org"))
    db_session.add(
        Property(
            property_id="LON1",
            org_id=1,
            name="London Hotel",
            pms_source="OPERA",
            wage_jurisdiction="US",
        )
    )
    db_session.flush()
    dept = Department(property_id="LON1", name="Front Office")
    db_session.add(dept)
    db_session.flush()
    pos = Position(department_id=dept.department_id, title="Receptionist", flsa_exempt=False)
    db_session.add(pos)
    device = KioskDevice(
        property_id="LON1", name="Lobby Tablet", token_hash="m" * 64, enrolled_by="adm"
    )
    db_session.add(device)
    db_session.add(
        PaySchedule(
            property_id="LON1",
            frequency="monthly",
            anchor=date(2026, 1, 1),
            check_date_offset_days=5,
        )
    )
    db_session.flush()

    emp = make_employee(
        db_session,
        property_id="LON1",
        department_id=dept.department_id,
        position_id=pos.position_id,
        full_name="Clara UK",
        pay_type="hourly",
        pay_rate="18.00",
    )
    db_session.flush()
    _sealed_profile(db_session, emp.employee_id)

    # Punches spanning two different biweekly windows inside July 2026
    for day in (date(2026, 7, 2), date(2026, 7, 20)):
        db_session.add(
            Punch(
                employee_id=emp.employee_id,
                kiosk_device_id=device.device_id,
                punch_type="clock_in",
                punched_at=datetime(day.year, day.month, day.day, 9, 0, tzinfo=UTC),
                business_date=day,
            )
        )
        db_session.add(
            Punch(
                employee_id=emp.employee_id,
                kiosk_device_id=device.device_id,
                punch_type="clock_out",
                punched_at=datetime(day.year, day.month, day.day, 17, 0, tzinfo=UTC),
                business_date=day,
            )
        )
    db_session.flush()

    # assemble_timecard resolves LON1's monthly PaySchedule automatically
    card = assemble_timecard(db_session, emp.employee_id, date(2026, 7, 2), anchor=_ANCHOR)
    assert card.period_start == date(2026, 7, 1)
    assert card.period_end == date(2026, 7, 31)

    # Both days' punches (4 rows) are linked to the one monthly card
    linked = db_session.execute(
        select(Punch).where(Punch.timecard_id == card.timecard_id)
    ).scalars().all()
    assert len(linked) == 4

    # Approve card and run pay-run preflight on a mid-month date
    card.status = "approved"
    card.approved_by = "gm"
    card.approved_at = datetime(2026, 8, 1, 10, 0, tzinfo=UTC)
    db_session.flush()

    report = assemble_pay_run_entries(
        db_session, "LON1", date(2026, 7, 15), anchor=_ANCHOR
    )
    assert report.period_start == date(2026, 7, 1)
    assert report.period_end == date(2026, 7, 31)
    assert report.check_date == date(2026, 8, 5)
    assert report.problems == []
    assert len(report.entries) == 1
    assert report.entries[0].employee_id == emp.employee_id
    assert report.entries[0].regular_hours == 16


# --- 5. schedule_api straddling-week overlap (monthly cards across month end) -


def test_schedule_projection_and_adherence_overlap_straddling_monthly_cards(
    db_engine, db_session, tmp_path
):
    """Mon 2026-06-29 – Sun 2026-07-05 straddles June and July monthly cards.
    Both /projection (current-week merge) and /adherence must read punches from
    BOTH overlapping monthly Timecard rows cleanly."""
    ids = _sched_seed(db_session)
    db_session.add(
        PaySchedule(
            property_id="HISJ",
            frequency="monthly",
            anchor=date(2026, 1, 1),
            check_date_offset_days=5,
        )
    )
    db_session.commit()
    device_id = _sched_kiosk(db_session)

    verifier, mint = make_authkit()
    c = _sched_client(db_engine, tmp_path, verifier)
    admin = _sched_admin(mint)

    # Monday 2026-06-29 is on the Monday grid and straddles June/July
    week_start = date(2026, 6, 29)
    wed = date(2026, 7, 1)
    week_id = _make_week(c, admin, week_start=week_start.isoformat())
    _add_shift(c, admin, week_id, _shift_body(ids, business_date=week_start.isoformat()))
    _add_shift(c, admin, week_id, _shift_body(ids, business_date=wed.isoformat()))

    # Punch on Monday (June card) and Wednesday (July card)
    _punch_day(db_session, device_id, ids["emp"], week_start)
    _punch_day(db_session, device_id, ids["emp"], wed)
    june_card = assemble_timecard(db_session, ids["emp"], week_start, anchor=_ANCHOR)
    july_card = assemble_timecard(db_session, ids["emp"], wed, anchor=_ANCHOR)
    db_session.commit()

    assert (june_card.period_start, june_card.period_end) == (
        date(2026, 6, 1),
        date(2026, 6, 30),
    )
    assert (july_card.period_start, july_card.period_end) == (
        date(2026, 7, 1),
        date(2026, 7, 31),
    )

    # /projection with as_of=2026-07-03 (mid-week) merges both elapsed days without error
    proj = c.get(
        f"/api/schedule/weeks/{week_id}/projection",
        params={"as_of": "2026-07-03"},
        headers=admin,
    )
    assert proj.status_code == 200, proj.text
    proj_body = proj.json()
    assert proj_body["merged_through"] == "2026-07-02"
    [emp_row] = proj_body["employees"]
    assert emp_row["total_hours"] == "15.00"

    # /adherence with as_of=2026-07-03 sees punched 7.50 on both 06-29 and 07-01
    adh = c.get(
        f"/api/schedule/weeks/{week_id}/adherence",
        params={"as_of": "2026-07-03"},
        headers=admin,
    )
    assert adh.status_code == 200, adh.text
    adh_body = adh.json()
    assert adh_body["exceptions"] == []
    [dept_row] = adh_body["departments"]
    assert dept_row["punched_total"] == "15.00"
    by_day = {d["business_date"]: d["punched_hours"] for d in dept_row["days"]}
    assert by_day["2026-06-29"] == "7.50"
    assert by_day["2026-07-01"] == "7.50"


# --- 6. Kiosk locale surfaces (/config, /employees, /search, /identify) -------


def test_kiosk_locale_surfaces(db_engine, db_session, tmp_path, monkeypatch):
    monkeypatch.setenv("USALI_BIOMETRIC_MATCHING_ENABLED", "true")
    db_session.add(Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Org"))
    db_session.add(
        Property(
            property_id="MTL1",
            org_id=1,
            name="Montreal Hotel",
            pms_source="OPERA",
            wage_jurisdiction="US-CA",  # biometric-allowed jurisdiction for identify test
            locale="fr-CA",
        )
    )
    db_session.flush()
    token, token_hash = mint_device_token()
    device = KioskDevice(
        property_id="MTL1", name="Lobby iPad", token_hash=token_hash, enrolled_by="adm"
    )
    maria = make_employee(
        db_session,
        property_id="MTL1",
        full_name="Maria Lopez",
        pay_type="hourly",
        preferred_locale="es-US",
    )
    make_employee(
        db_session,
        property_id="MTL1",
        full_name="Jean Tremblay",
        pay_type="hourly",
        preferred_locale="fr-CA",
    )
    make_employee(
        db_session,
        property_id="MTL1",
        full_name="Alex Default",
        pay_type="hourly",
    )
    db_session.add(device)
    db_session.flush()
    db_session.add(
        EmployeeFaceTemplate(
            employee_id=maria.employee_id,
            embedding=embedding_to_bytes(_MARIA),
            model_version=_V,
            created_by="adm",
        )
    )
    db_session.commit()

    engine = FakeEngine()
    engine.next_result = list(_MARIA)
    app = create_app(
        inbox_dir=tmp_path / "inbox",
        processed_dir=tmp_path / "processed",
        failed_dir=tmp_path / "failed",
        session_factory=make_session_factory(db_engine),
        token_verifier=make_authkit()[0],
        keycloak_admin=InMemoryKeycloakAdmin(),
        photo_store=InMemoryPhotoStore(),
        face_engine_factory=lambda: engine,
    )
    c = TestClient(app)
    hdr = {"X-Kiosk-Token": token}

    # 1. GET /api/kiosk/config -> property_locale == "fr-CA"
    cfg = c.get("/api/kiosk/config", headers=hdr)
    assert cfg.status_code == 200
    assert cfg.json()["property_locale"] == "fr-CA"

    # 2. GET /api/kiosk/employees -> preferred_locale present per employee
    roster = c.get("/api/kiosk/employees", headers=hdr)
    assert roster.status_code == 200
    by_name = {r["full_name"]: r for r in roster.json()}
    assert by_name["Maria Lopez"]["preferred_locale"] == "es-US"
    assert by_name["Jean Tremblay"]["preferred_locale"] == "fr-CA"
    assert by_name["Alex Default"]["preferred_locale"] is None

    # 3. GET /api/kiosk/search -> preferred_locale present
    search = c.get("/api/kiosk/search", params={"q": "mar"}, headers=hdr)
    assert search.status_code == 200
    assert search.json() == [
        {
            "employee_id": maria.employee_id,
            "full_name": "Maria Lopez",
            "preferred_locale": "es-US",
        }
    ]

    # 4. POST /api/kiosk/identify -> preferred_locale present on match
    ident = c.post(
        "/api/kiosk/identify",
        files={"photo": ("p.jpg", io.BytesIO(_JPEG), "image/jpeg")},
        headers=hdr,
    )
    assert ident.status_code == 200
    assert ident.json() == {
        "state": "matched",
        "employee_id": maria.employee_id,
        "full_name": "Maria Lopez",
        "preferred_locale": "es-US",
    }

    # 5. POST /api/kiosk/identify no_face -> preferred_locale is None
    engine.next_result = None
    ident_nf = c.post(
        "/api/kiosk/identify",
        files={"photo": ("p.jpg", io.BytesIO(_JPEG), "image/jpeg")},
        headers=hdr,
    )
    assert ident_nf.status_code == 200
    assert ident_nf.json()["state"] == "no_face"
    assert ident_nf.json()["preferred_locale"] is None
