"""OH-7 completion tests: GOPPAR, GOP margin, non-labor CPOR, total CPOR,
ADR-010 withholding, below-GOP exclusion, disclosure safety, and API deltas."""

from datetime import UTC, date, datetime
from decimal import Decimal

from tests.authkit import make_authkit
from tests.employees import make_employee
from tests.test_property_config_api import _admin_headers, _client, _org_and_property
from usali import gl_chart
from usali.labor import promote_timecard
from usali.models import (
    Department,
    GlAccount,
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
from usali.performance import (
    compare,
    core_metrics,
    labor_productivity,
    operating_profitability,
    profitability_deltas,
)
from usali.timecards import assemble_timecard

_ANCHOR = date(2026, 1, 5)
_DAY = date(2026, 1, 5)
_PRIOR = date(2026, 1, 4)


def _seed_property(db_session, pid="HISJ"):
    db_session.merge(Organization(org_id=1, name="Org"))
    db_session.add(
        Property(
            property_id=pid,
            org_id=1,
            name="Test Hotel",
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
        source_file="t.pdf",
        file_hash=f"h-{code}-{d}",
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
        source_file="t.pdf",
        ingest_batch_id=batch.batch_id,
        row_hash=f"{pid}-{code}-{d}",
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


def _post_je(db_session, pid, d, source_type, lines, *, suffix="1"):
    je = JournalEntry(
        property_id=pid,
        business_date=d,
        source_type=source_type,
        source_hash=f"{source_type}-{pid}-{d.isoformat()}-{suffix}",
        memo=f"{source_type} {d.isoformat()}",
        posted_by="tester",
    )
    db_session.add(je)
    db_session.flush()
    for code, posting, amt in lines:
        db_session.add(
            JournalLine(
                entry_id=je.entry_id,
                account_code=code,
                posting=posting,
                amount=Decimal(str(amt)),
                memo=f"{code} {posting}",
            )
        )
    db_session.flush()
    return je


def test_adr010_withholds_goppar_and_cpor_when_no_expenses_posted(db_session):
    _seed_property(db_session)
    _stat(db_session, "HISJ", _DAY, "ROOMS_OCCUPIED", 80)
    _stat(db_session, "HISJ", _DAY, "ROOM_REVENUE", 12000)
    _stat(db_session, "HISJ", _DAY, "TOTAL_REVENUE", 15000)
    db_session.commit()

    m = core_metrics(db_session, "HISJ", _DAY, _DAY, basis="as_reported")
    p = operating_profitability(db_session, "HISJ", _DAY, _DAY, metrics=m)

    assert p.has_operating_expenses is False
    assert p.has_non_labor_expenses is False
    assert p.gop is None
    assert p.gop_margin is None
    assert p.goppar is None
    assert p.non_labor_operating_expenses is None
    assert p.non_labor_cpor is None
    assert p.total_operating_expenses is None
    assert p.total_cpor is None
    assert p.expense_breakdown == []


def test_goppar_and_cpor_exclude_below_gop_non_operating_accounts(db_session):
    _seed_property(db_session)
    # Add a Schedule 10 Management Fees account to confirm it is excluded from GOP.
    db_session.add(
        GlAccount(
            org_id=1,
            account_code="6100",
            name="Management Fees",
            account_type="expense",
            usali_schedule_id=10,
            usali_major_category="Management Fees",
            is_active=True,
        )
    )
    _stat(db_session, "HISJ", _DAY, "ROOMS_OCCUPIED", 80)
    _stat(db_session, "HISJ", _DAY, "ROOM_REVENUE", 12000)
    _stat(db_session, "HISJ", _DAY, "TOTAL_REVENUE", 16000)

    # Posted GL revenue: $16,000
    _post_je(
        db_session,
        "HISJ",
        _DAY,
        "pms_daily",
        [("1000", "Debit", "16000"), ("4000", "Credit", "16000")],
    )
    # Posted non-labor operating expenses: $1,600 (5100) + $800 (5500) = $2,400
    _post_je(
        db_session,
        "HISJ",
        _DAY,
        "ap_bill",
        [
            ("5100", "Debit", "1600"),
            ("5500", "Debit", "800"),
            ("2000", "Credit", "2400"),
        ],
        suffix="opex",
    )
    # Posted labor accrual (no UsaliLaborFact solo-employee suppression): $3,600
    _post_je(
        db_session,
        "HISJ",
        _DAY,
        "payroll_accrual",
        [("5000", "Debit", "3600"), ("2200", "Credit", "3600")],
        suffix="labor",
    )
    # Below-GOP non-operating expense (6000) + Schedule 10 management fees (6100):
    # MUST NOT reduce GOP or enter operating CPOR!
    _post_je(
        db_session,
        "HISJ",
        _DAY,
        "ap_bill",
        [
            ("6000", "Debit", "1000"),
            ("6100", "Debit", "500"),
            ("2000", "Credit", "1500"),
        ],
        suffix="below-gop",
    )
    db_session.commit()

    m = core_metrics(db_session, "HISJ", _DAY, _DAY, basis="as_reported")
    p = operating_profitability(db_session, "HISJ", _DAY, _DAY, metrics=m)

    assert p.revenue_basis == "gl"
    assert p.operating_revenue == Decimal("16000.0000")
    assert p.non_labor_operating_expenses == Decimal("2400.0000")
    assert p.labor_operating_expenses == Decimal("3600.0000")
    assert p.total_operating_expenses == Decimal("6000.0000")
    assert p.gop == Decimal("10000.0000")  # 16000 - 6000 (below-GOP 1500 excluded!)
    assert p.gop_margin == Decimal("0.6250")  # 10000 / 16000
    assert p.goppar == Decimal("100.0000")  # 10000 / 100 rooms available
    assert p.non_labor_cpor == Decimal("30.0000")  # 2400 / 80 rooms sold
    assert p.total_cpor == Decimal("75.0000")  # 6000 / 80 rooms sold
    assert p.gop_suppressed is False
    assert [ln.account_code for ln in p.expense_breakdown] == ["5100", "5500"]
    assert p.expense_breakdown[0].cpor == Decimal("20.0000")  # 1600 / 80
    assert p.expense_breakdown[1].cpor == Decimal("10.0000")  # 800 / 80


def test_solo_priced_employee_suppresses_gop_and_total_cpor_but_not_non_labor(db_session):
    """Differencing-oracle guard: if a solo priced employee worked a day in the
    window and payroll posted to the GL, GOP/GOPPAR/total CPOR must be withheld
    while non-labor CPOR stays visible."""
    _seed_property(db_session)
    dept = Department(
        property_id="HISJ", name="Housekeeping", usali_schedule_id=14, usali_edition=12
    )
    db_session.add(dept)
    db_session.flush()
    pos = Position(department_id=dept.department_id, title="Attendant", flsa_exempt=False)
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
        full_name="Solo S",
        pay_type="hourly",
        pay_rate="25.00",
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
    _stat(db_session, "HISJ", _DAY, "TOTAL_REVENUE", 16000)
    _post_je(
        db_session,
        "HISJ",
        _DAY,
        "pms_daily",
        [("1000", "Debit", "16000"), ("4000", "Credit", "16000")],
    )
    _post_je(
        db_session,
        "HISJ",
        _DAY,
        "ap_bill",
        [("5100", "Debit", "1600"), ("2000", "Credit", "1600")],
    )
    _post_je(
        db_session,
        "HISJ",
        _DAY,
        "payroll_accrual",
        [("5000", "Debit", "200"), ("2200", "Credit", "200")],
    )
    db_session.commit()

    m = core_metrics(db_session, "HISJ", _DAY, _DAY, basis="as_reported")
    lp = labor_productivity(db_session, "HISJ", _DAY, _DAY)
    assert lp.cost_suppressed is True

    p = operating_profitability(db_session, "HISJ", _DAY, _DAY, metrics=m, labor=lp)
    assert p.gop_suppressed is True
    assert p.gop is None
    assert p.gop_margin is None
    assert p.goppar is None
    assert p.labor_operating_expenses is None
    assert p.total_operating_expenses is None
    assert p.total_cpor is None
    # Non-labor operating expenses contain zero employee money and stay visible!
    assert p.non_labor_operating_expenses == Decimal("1600.0000")
    assert p.non_labor_cpor == Decimal("20.0000")
    assert len(p.expense_breakdown) == 1


def test_profitability_deltas_prior_period(db_session):
    _seed_property(db_session)
    # Prior day: revenue 10000, non-labor opex 2000, rooms sold 50, avail 100 -> GOP 8000, GOPPAR 80, non_labor_cpor 40
    _stat(db_session, "HISJ", _PRIOR, "ROOMS_OCCUPIED", 50)
    _stat(db_session, "HISJ", _PRIOR, "TOTAL_REVENUE", 10000)
    _post_je(
        db_session,
        "HISJ",
        _PRIOR,
        "ap_bill",
        [("5100", "Debit", "2000"), ("2000", "Credit", "2000")],
    )
    # Current day: revenue 12000, non-labor opex 2400, rooms sold 80, avail 100 -> GOP 9600, GOPPAR 96 (+20%), non_labor_cpor 30 (-25%)
    _stat(db_session, "HISJ", _DAY, "ROOMS_OCCUPIED", 80)
    _stat(db_session, "HISJ", _DAY, "TOTAL_REVENUE", 12000)
    _post_je(
        db_session,
        "HISJ",
        _DAY,
        "ap_bill",
        [("5100", "Debit", "2400"), ("2000", "Credit", "2400")],
    )
    db_session.commit()

    cmp = compare(db_session, "HISJ", _DAY, _DAY, basis="as_reported")
    cur_prof = operating_profitability(db_session, "HISJ", _DAY, _DAY, metrics=cmp.current)
    pp_deltas, py_deltas = profitability_deltas(
        db_session,
        "HISJ",
        current=cur_prof,
        prior_period=cmp.prior_period,
        prior_year=cmp.prior_year,
    )
    assert cur_prof.revenue_basis == "pms_statistics"
    assert cur_prof.goppar == Decimal("96.0000")
    assert cur_prof.non_labor_cpor == Decimal("30.0000")
    assert pp_deltas["goppar"] == Decimal("20.0")
    assert pp_deltas["non_labor_cpor"] == Decimal("-25.0")
    assert py_deltas["goppar"] is None


def test_performance_api_returns_profitability_and_deltas(
    db_engine, db_session, tmp_path
):
    _org_and_property(db_session)
    gl_chart.seed_chart(db_session, org_id=1)
    db_session.add(
        RoomInventory(property_id="HISJ", effective_date=date(2025, 1, 1), total_rooms=100)
    )
    _stat(db_session, "HISJ", _DAY, "ROOMS_OCCUPIED", 80)
    _stat(db_session, "HISJ", _DAY, "ROOM_REVENUE", 12000)
    _stat(db_session, "HISJ", _DAY, "TOTAL_REVENUE", 16000)
    _post_je(
        db_session,
        "HISJ",
        _DAY,
        "pms_daily",
        [("1000", "Debit", "16000"), ("4000", "Credit", "16000")],
    )
    _post_je(
        db_session,
        "HISJ",
        _DAY,
        "ap_bill",
        [("5100", "Debit", "2400"), ("2000", "Credit", "2400")],
    )
    db_session.commit()

    verifier, mint = make_authkit()
    client = _client(db_engine, tmp_path, verifier)
    resp = client.get(
        "/api/performance",
        params={"property": "HISJ", "from": "2026-01-05", "to": "2026-01-05"},
        headers=_admin_headers(mint, db_session),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    prof = body["profitability"]
    assert prof["revenue_basis"] == "gl"
    assert prof["gop"] == "13600.0000"
    assert prof["goppar"] == "136.0000"
    assert prof["non_labor_cpor"] == "30.0000"
    assert prof["total_cpor"] == "30.0000"
    assert prof["gop_suppressed"] is False
    assert "goppar" in body["prior_period_delta_pct"]
    assert "non_labor_cpor" in body["prior_period_delta_pct"]
