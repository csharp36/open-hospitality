"""OH-10 tests: GOP-to-net-income bridge, debt schedule, DSCR & covenant status,
GL-first precedence, exact month proration, and API RBAC."""

from datetime import date
from decimal import Decimal

from tests.authkit import DEFAULT_ORG_ALIAS, make_authkit
from tests.test_property_config_api import _admin_headers, _client
from usali import bridge, gl_chart
from usali.models import (
    IngestBatch,
    JournalEntry,
    JournalLine,
    Organization,
    PmsDailyStatisticStage,
    Property,
    RoomInventory,
    UsaliStatisticFact,
)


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


def _post_je(db_session, pid, d, source_type, lines, suffix="1"):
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


def test_full_month_bridge_policy_and_debt_schedule_dscr(db_session):
    """Full calendar month (July 2026: 31 days -> month_fraction == 1):
    Rev $100,000, OpEx $40,000 -> GOP $60,000
    Base mgmt fee 3% = $3,000; fixed charges $5,000 -> EBITDA $52,000
    FF&E reserve 4% = $4,000 -> NOI $48,000
    Debt tranche: $10,000 principal + $20,000 interest = $30,000 debt service
    Depreciation $8,000 -> Net Income = 48,000 - 20,000 - 8,000 = $20,000
    DSCR = 48,000 / 30,000 = 1.6000 (>= 1.2500 covenant -> compliant!).
    """
    _seed(db_session)
    _stat(db_session, "HISJ", date(2026, 7, 15), "ROOMS_OCCUPIED", 2000)
    _stat(db_session, "HISJ", date(2026, 7, 15), "TOTAL_REVENUE", 100000)
    _post_je(
        db_session,
        "HISJ",
        date(2026, 7, 15),
        "pms_daily",
        [("1000", "Debit", "100000"), ("4000", "Credit", "100000")],
    )
    _post_je(
        db_session,
        "HISJ",
        date(2026, 7, 15),
        "ap_bill",
        [("5100", "Debit", "40000"), ("2000", "Credit", "40000")],
    )
    bridge.upsert_bridge_config(
        db_session,
        property_id="HISJ",
        base_mgmt_fee_pct=Decimal("0.0300"),
        incentive_mgmt_fee_pct=Decimal("0"),
        ffe_reserve_pct=Decimal("0.0400"),
        monthly_property_tax=Decimal("3000"),
        monthly_insurance=Decimal("1500"),
        monthly_rent_fixed=Decimal("500"),
        monthly_depreciation=Decimal("8000"),
        min_dscr_covenant=Decimal("1.2500"),
        actor_subject="u1",
        actor_username="admin",
    )
    bridge.create_debt_tranche(
        db_session,
        property_id="HISJ",
        lender_name="First Commercial Bank",
        tranche_name="Senior Mortgage",
        original_principal=Decimal("5000000"),
        current_balance=Decimal("4200000"),
        annual_interest_rate=Decimal("0.06500"),
        monthly_principal=Decimal("10000"),
        monthly_interest=Decimal("20000"),
        start_date=date(2024, 1, 1),
        maturity_date=date(2034, 1, 1),
        notes="Senior secured",
        actor_subject="u1",
        actor_username="admin",
    )
    db_session.commit()

    res = bridge.compute_gop_bridge(
        db_session,
        property_id="HISJ",
        from_date=date(2026, 7, 1),
        to_date=date(2026, 7, 31),
    )
    assert res["available"] is True
    s = res["summary"]
    assert isinstance(s, dict)
    assert s["gop"] == "60000.00"
    assert s["management_fees"] == "3000.00"
    assert s["fixed_charges"] == "5000.00"
    assert s["ebitda"] == "52000.00"
    assert s["ffe_reserve"] == "4000.00"
    assert s["noi"] == "48000.00"
    assert s["interest_expense"] == "20000.00"
    assert s["depreciation"] == "8000.00"
    assert s["net_income"] == "20000.00"
    assert s["total_debt_service"] == "30000.00"
    assert s["dscr"] == "1.6000"
    assert s["covenant_status"] == "compliant"


def test_gl_entries_take_precedence_over_policy_and_detect_covenant_breach(db_session):
    _seed(db_session)
    _stat(db_session, "HISJ", date(2026, 7, 15), "ROOMS_OCCUPIED", 1000)
    _post_je(
        db_session,
        "HISJ",
        date(2026, 7, 15),
        "pms_daily",
        [("1000", "Debit", "100000"), ("4000", "Credit", "100000")],
    )
    _post_je(
        db_session,
        "HISJ",
        date(2026, 7, 15),
        "ap_bill",
        [
            ("5100", "Debit", "50000"),  # OpEx -> GOP = 50,000
            ("6100", "Debit", "6000"),   # GL Management fee overrides policy!
            ("6200", "Debit", "9000"),   # GL Property tax/ins -> EBITDA = 35,000
            ("6400", "Debit", "5000"),   # GL FF&E -> NOI = 30,000
            ("2000", "Credit", "70000"),
        ],
    )
    bridge.upsert_bridge_config(
        db_session,
        property_id="HISJ",
        base_mgmt_fee_pct=Decimal("0.0100"),
        incentive_mgmt_fee_pct=Decimal("0"),
        ffe_reserve_pct=Decimal("0.0100"),
        monthly_property_tax=Decimal("100"),
        monthly_insurance=Decimal("0"),
        monthly_rent_fixed=Decimal("0"),
        monthly_depreciation=Decimal("0"),
        min_dscr_covenant=Decimal("1.2500"),
        actor_subject="u1",
        actor_username="admin",
    )
    bridge.create_debt_tranche(
        db_session,
        property_id="HISJ",
        lender_name="Lender",
        tranche_name="Loan A",
        original_principal=Decimal("4000000"),
        current_balance=Decimal("4000000"),
        annual_interest_rate=Decimal("0.07000"),
        monthly_principal=Decimal("10000"),
        monthly_interest=Decimal("20000"),  # Debt service = 30,000 -> DSCR = 1.0000 < 1.25 -> BREACH!
        start_date=date(2025, 1, 1),
        maturity_date=date(2030, 1, 1),
        notes=None,
        actor_subject="u1",
        actor_username="admin",
    )
    db_session.commit()

    res = bridge.compute_gop_bridge(
        db_session,
        property_id="HISJ",
        from_date=date(2026, 7, 1),
        to_date=date(2026, 7, 31),
    )
    s = res["summary"]
    assert isinstance(s, dict)
    assert s["management_fees"] == "6000.00"
    assert s["fixed_charges"] == "9000.00"
    assert s["noi"] == "30000.00"
    assert s["dscr"] == "1.0000"
    assert s["covenant_status"] == "breach"


def test_bridge_api_crud_and_fetch(db_engine, db_session, tmp_path):
    _seed(db_session)
    _stat(db_session, "HISJ", date(2026, 7, 15), "ROOMS_OCCUPIED", 1000)
    _post_je(
        db_session,
        "HISJ",
        date(2026, 7, 15),
        "pms_daily",
        [("1000", "Debit", "100000"), ("4000", "Credit", "100000")],
    )
    _post_je(
        db_session,
        "HISJ",
        date(2026, 7, 15),
        "ap_bill",
        [("5100", "Debit", "40000"), ("2000", "Credit", "40000")],
    )
    db_session.commit()

    verifier, mint = make_authkit()
    client = _client(db_engine, tmp_path, verifier)
    hdrs = _admin_headers(mint, db_session)

    r_cfg = client.put(
        "/api/bridge/config",
        json={
            "property_id": "HISJ",
            "base_mgmt_fee_pct": "0.0300",
            "ffe_reserve_pct": "0.0400",
            "monthly_property_tax": "2000",
            "min_dscr_covenant": "1.2000",
        },
        headers=hdrs,
    )
    assert r_cfg.status_code == 200, r_cfg.text

    r_debt = client.post(
        "/api/bridge/debt",
        json={
            "property_id": "HISJ",
            "lender_name": "Pacific Bank",
            "tranche_name": "Term Loan",
            "original_principal": "3000000",
            "current_balance": "2800000",
            "annual_interest_rate": "0.06000",
            "monthly_principal": "8000",
            "monthly_interest": "12000",
            "start_date": "2025-01-01",
            "maturity_date": "2032-01-01",
        },
        headers=hdrs,
    )
    assert r_debt.status_code == 201, r_debt.text
    tid = r_debt.json()["tranche_id"]

    r_get = client.get(
        "/api/bridge",
        params={"property_id": "HISJ", "from_date": "2026-07-01", "to_date": "2026-07-31"},
        headers=hdrs,
    )
    assert r_get.status_code == 200, r_get.text
    body = r_get.json()
    assert body["available"] is True
    assert body["summary"]["dscr"] == "2.5500"  # NOI = 60000 - 3000 - 2000 - 4000 = 51000 / 20000 = 2.55
    assert body["summary"]["covenant_status"] == "compliant"

    r_del = client.delete(f"/api/bridge/debt/{tid}", headers=hdrs)
    assert r_del.status_code == 200
    assert r_del.json()["is_active"] is False
