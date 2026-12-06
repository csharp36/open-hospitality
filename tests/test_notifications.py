"""OH-26 tests: Notification routes, local mock transport, disclosure-safe
daily digest (withholding solo-employee pay rates & names), append-only
delivery log grants, and API CRUD/dispatch."""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from tests.authkit import DEFAULT_ORG_ALIAS, make_authkit
from tests.employees import make_employee
from tests.test_property_config_api import _admin_headers, _client
from usali import gl_chart, notifications
from usali.labor import promote_timecard
from usali.models import (
    Department,
    IngestBatch,
    JournalEntry,
    JournalLine,
    KioskDevice,
    Organization,
    PmsDailyStatisticStage,
    Position,
    Property,
    Punch,
    RoomInventory,
    UsaliStatisticFact,
)
from usali.timecards import assemble_timecard

_ANCHOR = date(2026, 1, 5)
_DAY = date(2026, 1, 5)


def _seed(db_session, pid="HISJ"):
    db_session.merge(Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Org"))
    db_session.add(
        Property(
            property_id=pid,
            org_id=1,
            name="Harbor Hotel",
            pms_source="OPERA",
            wage_jurisdiction="US-CA",
        )
    )
    db_session.flush()
    gl_chart.seed_chart(db_session, org_id=1)
    db_session.add(
        RoomInventory(property_id=pid, effective_date=date(2025, 1, 1), total_rooms=100)
    )
    db_session.flush()


def _stat(db_session, pid, d, code, value):
    batch = IngestBatch(
        pms_source="OPERA",
        report_type="manager_flash",
        source_file="s.pdf",
        file_hash=f"fh-{pid}-{code}-{d}",
        status="staged",
        row_count=1,
        error_count=0,
    )
    db_session.add(batch)
    db_session.flush()
    stage = PmsDailyStatisticStage(
        property_id=pid,
        pms_source="OPERA",
        report_type="manager_flash",
        business_date=d,
        metric_label=code,
        period_label="DAY",
        is_prior_year=False,
        value=value,
        source_file="s.pdf",
        ingest_batch_id=batch.batch_id,
        row_hash=f"rh-{pid}-{code}-{d}",
    )
    db_session.add(stage)
    db_session.flush()
    db_session.add(
        UsaliStatisticFact(
            property_id=pid,
            pms_source="OPERA",
            business_date=d,
            metric_code=code,
            period="DAY",
            is_prior_year=False,
            value=value,
            ingest_batch_id=batch.batch_id,
            stat_stage_id=stage.stat_stage_id,
        )
    )
    db_session.flush()


def test_digest_redacts_solo_employee_labor_and_gop_and_never_leaks_name(db_session):
    """Solo priced employee on `_DAY`: daily digest MUST redact labor CPOR and
    GOPPAR, set disclosure_redacted=True, and never include employee name/rate."""
    _seed(db_session)
    dept = Department(
        property_id="HISJ", name="Front Desk", usali_schedule_id=14, usali_edition=12
    )
    db_session.add(dept)
    db_session.flush()
    pos = Position(department_id=dept.department_id, title="Clerk", flsa_exempt=False)
    device = KioskDevice(
        property_id="HISJ", name="iPad", token_hash="h" * 64, enrolled_by="a"
    )
    db_session.add_all([pos, device])
    db_session.flush()

    emp = make_employee(
        db_session,
        property_id="HISJ",
        department_id=dept.department_id,
        position_id=pos.position_id,
        full_name="Secret Solo Worker",
        pay_type="hourly",
        pay_rate="27.50",
    )
    db_session.flush()
    for ptype, h in (("clock_in", 9), ("clock_out", 17)):
        db_session.add(
            Punch(
                employee_id=emp.employee_id,
                kiosk_device_id=device.device_id,
                punch_type=ptype,
                punched_at=datetime(2026, 1, 5, h, tzinfo=UTC),
                business_date=_DAY,
                photo_key=f"k/solo/{ptype}",
            )
        )
    db_session.commit()
    card = assemble_timecard(db_session, emp.employee_id, _DAY, anchor=_ANCHOR)
    card.status = "approved"
    card.approved_at = datetime.now(UTC)
    db_session.commit()
    promote_timecard(db_session, card, anchor=_ANCHOR)

    _stat(db_session, "HISJ", _DAY, "ROOMS_OCCUPIED", 80)
    _stat(db_session, "HISJ", _DAY, "ROOM_REVENUE", 12000)
    _stat(db_session, "HISJ", _DAY, "TOTAL_REVENUE", 15000)
    je = JournalEntry(
        property_id="HISJ",
        business_date=_DAY,
        source_type="payroll_accrual",
        source_hash="pay-1",
        memo="payroll",
        posted_by="tester",
    )
    db_session.add(je)
    db_session.flush()
    db_session.add_all(
        [
            JournalLine(entry_id=je.entry_id, account_code="5000", posting="Debit", amount=Decimal("220"), memo="wages"),
            JournalLine(entry_id=je.entry_id, account_code="2200", posting="Credit", amount=Decimal("220"), memo="accrual"),
        ]
    )

    notifications.create_route(
        db_session,
        property_id="HISJ",
        channel="slack",
        event_type="daily_digest",
        recipient="#ops-hisj",
        recipient_name="Ops Channel",
        actor_subject="u1",
        actor_username="admin",
    )
    notifications.create_route(
        db_session,
        property_id=None,  # org-wide route also receives property digests!
        channel="email",
        event_type="daily_digest",
        recipient="owner@hotel.example",
        recipient_name="Owner",
        actor_subject="u1",
        actor_username="admin",
    )
    db_session.commit()

    logs = notifications.send_daily_digest(
        db_session,
        property_id="HISJ",
        business_date=_DAY,
        triggered_by="admin",
        actor_subject="u1",
    )
    db_session.commit()

    assert len(logs) == 2
    assert {ln.channel for ln in logs} == {"slack", "email"}
    for ln in logs:
        assert ln.status == "mock_sent"
        assert ln.disclosure_redacted is True
        assert "Withheld (disclosure guard)" in ln.body_preview
        assert "Secret Solo Worker" not in ln.body_preview
        assert "27.50" not in ln.body_preview
        assert "220" not in ln.body_preview


def test_delivery_log_is_append_only_for_app_role(app_role_engine, db_session):
    """`notification_delivery_log` revokes UPDATE and DELETE from `usali_app`."""
    _seed(db_session)
    notifications.create_route(
        db_session,
        property_id="HISJ",
        channel="email",
        event_type="ap_bill_approval",
        recipient="ap@hotel.example",
        recipient_name="AP",
        actor_subject="u1",
        actor_username="admin",
    )
    logs = notifications.dispatch_event(
        db_session,
        property_id="HISJ",
        event_type="ap_bill_approval",
        subject="Bill ready",
        body="Approve bill INV-1",
        triggered_by="admin",
        actor_subject="u1",
    )
    db_session.commit()
    did = logs[0].delivery_id

    with app_role_engine.connect() as conn:
        conn.execute(text("SET LOCAL app.current_org_id = '1'"))
        with pytest.raises(ProgrammingError):
            conn.execute(
                text("UPDATE notification_delivery_log SET status = 'failed' WHERE delivery_id = :d"),
                {"d": did},
            )
        conn.rollback()
        conn.execute(text("SET LOCAL app.current_org_id = '1'"))
        with pytest.raises(ProgrammingError):
            conn.execute(
                text("DELETE FROM notification_delivery_log WHERE delivery_id = :d"),
                {"d": did},
            )
        conn.rollback()


def test_notifications_api_crud_and_dispatch(db_engine, db_session, tmp_path):
    _seed(db_session)
    _stat(db_session, "HISJ", _DAY, "ROOMS_OCCUPIED", 80)
    _stat(db_session, "HISJ", _DAY, "ROOM_REVENUE", 12000)
    _stat(db_session, "HISJ", _DAY, "TOTAL_REVENUE", 15000)
    db_session.commit()

    verifier, mint = make_authkit()
    client = _client(db_engine, tmp_path, verifier)
    hdrs = _admin_headers(mint, db_session)

    r_create = client.post(
        "/api/notifications/routes",
        json={
            "property_id": "HISJ",
            "channel": "sms",
            "event_type": "daily_digest",
            "recipient": "+14155550100",
            "recipient_name": "GM Mobile",
        },
        headers=hdrs,
    )
    assert r_create.status_code == 201, r_create.text
    rid = r_create.json()["route_id"]

    r_send = client.post(
        "/api/notifications/dispatch/digest",
        json={"property_id": "HISJ", "business_date": "2026-01-05"},
        headers=hdrs,
    )
    assert r_send.status_code == 200, r_send.text
    assert r_send.json()["dispatched_count"] == 1

    r_logs = client.get("/api/notifications/deliveries", params={"property_id": "HISJ"}, headers=hdrs)
    assert r_logs.status_code == 200
    assert len(r_logs.json()) == 1
    assert r_logs.json()[0]["status"] == "mock_sent"

    r_del = client.delete(f"/api/notifications/routes/{rid}", headers=hdrs)
    assert r_del.status_code == 200
    assert r_del.json()["is_active"] is False
