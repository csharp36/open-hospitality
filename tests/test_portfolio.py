"""OH-11 tests: Portfolio roll-up across properties — rooms-weighted KPIs,
consolidated USALI SOS, fiscal-calendar mismatch handling, ADR-010 withholding,
disclosure safety, and property/org scope enforcement."""

from datetime import date
from decimal import Decimal

from tests.authkit import DEFAULT_ORG_ALIAS, make_authkit
from tests.grants import grant_role
from tests.test_property_config_api import _admin_headers, _client
from usali import gl_chart, portfolio
from usali.models import (
    FiscalCalendar,
    IngestBatch,
    JournalEntry,
    JournalLine,
    Organization,
    PmsDailyFinancialStage,
    PmsDailyStatisticStage,
    Property,
    RoomInventory,
    UsaliFinancialFact,
    UsaliStatisticFact,
)

_DAY = date(2026, 7, 7)


def _seed_org_and_props(db_session):
    db_session.merge(
        Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Alpha Group")
    )
    db_session.add_all(
        [
            Property(
                property_id="BIG1",
                org_id=1,
                name="Grand Harbor Hotel",
                pms_source="OPERA",
                wage_jurisdiction="US-CA",
            ),
            Property(
                property_id="SML2",
                org_id=1,
                name="Boutique Inn",
                pms_source="AUTOCLERK",
                wage_jurisdiction="US-CA",
            ),
        ]
    )
    db_session.flush()
    gl_chart.seed_chart(db_session, org_id=1)
    db_session.add_all(
        [
            RoomInventory(property_id="BIG1", effective_date=date(2025, 1, 1), total_rooms=200),
            RoomInventory(property_id="SML2", effective_date=date(2025, 1, 1), total_rooms=50),
        ]
    )
    db_session.flush()


def _stat(db_session, pid, pms, d, code, value):
    batch = IngestBatch(
        pms_source=pms,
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
        pms_source=pms,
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
            pms_source=pms,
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


def _fin_fact(db_session, pid, pms, d, *, schedule_id, major, sub, line_item, amount, trx="1000"):
    batch = IngestBatch(
        pms_source=pms,
        report_type="trial_balance",
        source_file="tb.pdf",
        file_hash=f"f-{pid}-{trx}-{d}",
        status="staged",
        row_count=1,
        error_count=0,
    )
    db_session.add(batch)
    db_session.flush()
    stage = PmsDailyFinancialStage(
        property_id=pid,
        pms_source=pms,
        report_type="trial_balance",
        business_date=d,
        pms_trx_code=trx,
        raw_amount=amount,
        source_file="tb.pdf",
        ingest_batch_id=batch.batch_id,
        row_hash=f"frh-{pid}-{trx}-{d}-{amount}",
    )
    db_session.add(stage)
    db_session.flush()
    db_session.add(
        UsaliFinancialFact(
            property_id=pid,
            pms_source=pms,
            business_date=d,
            usali_edition=12,
            usali_schedule_id=schedule_id,
            usali_major_category=major,
            usali_sub_category=sub,
            usali_line_item=line_item,
            amount=amount,
            gl_account_code="4000" if schedule_id == 1 else "4200",
            ingest_batch_id=batch.batch_id,
            stage_id=stage.stage_id,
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


def test_rooms_weighted_kpis_and_consolidated_sos(db_session):
    """Rooms-weighted portfolio KPIs across unequally sized hotels:
    BIG1: 200 avail, 180 sold (90% occ), $36,000 room rev ($200 ADR), $40,000 total rev.
    SML2:  50 avail,  20 sold (40% occ),  $2,000 room rev ($100 ADR),  $2,500 total rev.
    Portfolio: 250 avail, 200 sold -> Occ 0.8000 (NOT 0.6500), ADR 190.0000 (NOT 150.0000),
    RevPAR 152.0000 (38000/250), TRevPAR 170.0000 (42500/250).
    """
    _seed_org_and_props(db_session)
    _stat(db_session, "BIG1", "OPERA", _DAY, "ROOMS_OCCUPIED", 180)
    _stat(db_session, "BIG1", "OPERA", _DAY, "ROOM_REVENUE", 36000)
    _stat(db_session, "BIG1", "OPERA", _DAY, "TOTAL_REVENUE", 40000)

    _stat(db_session, "SML2", "AUTOCLERK", _DAY, "ROOMS_OCCUPIED", 20)
    _stat(db_session, "SML2", "AUTOCLERK", _DAY, "ROOM_REVENUE", 2000)
    _stat(db_session, "SML2", "AUTOCLERK", _DAY, "TOTAL_REVENUE", 2500)

    _fin_fact(
        db_session,
        "BIG1",
        "OPERA",
        _DAY,
        schedule_id=1,
        major="Operated Departments",
        sub="Rooms",
        line_item="Room Revenue",
        amount=Decimal("36000.00"),
    )
    _fin_fact(
        db_session,
        "SML2",
        "AUTOCLERK",
        _DAY,
        schedule_id=1,
        major="Operated Departments",
        sub="Rooms",
        line_item="Room Revenue",
        amount=Decimal("2000.00"),
    )
    _fin_fact(
        db_session,
        "BIG1",
        "OPERA",
        _DAY,
        schedule_id=4,
        major="Miscellaneous Income",
        sub="Miscellaneous",
        line_item="Parking",
        amount=Decimal("4000.00"),
        trx="4200",
    )
    # Post operating expenses for BOTH properties so portfolio GOPPAR publishes!
    _post_je(
        db_session,
        "BIG1",
        _DAY,
        "ap_bill",
        [("5100", "Debit", "10000"), ("2000", "Credit", "10000")],
    )
    _post_je(
        db_session,
        "SML2",
        _DAY,
        "ap_bill",
        [("5100", "Debit", "1000"), ("2000", "Credit", "1000")],
    )
    db_session.commit()

    res = portfolio.portfolio_rollup(
        db_session,
        allowed_property_ids=["BIG1", "SML2"],
        from_date=_DAY,
        to_date=_DAY,
    )
    kpis = res["kpis"]
    assert isinstance(kpis, dict)
    assert kpis["rooms_available"] == "250"
    assert kpis["rooms_sold"] == "200"
    assert kpis["occupancy"] == "0.8000"  # rooms-weighted, NOT unweighted 0.6500
    assert kpis["adr"] == "190.0000"  # rooms-weighted, NOT unweighted 150.0000
    assert kpis["revpar"] == "152.0000"
    assert kpis["trevpar"] == "170.0000"
    # Portfolio GOP = (40000 + 2500) - (10000 + 1000) = 31500; GOPPAR = 31500/250 = 126.0000
    assert kpis["gop"] == "31500.00"
    assert kpis["goppar"] == "126.0000"
    assert kpis["non_labor_cpor"] == "55.0000"  # 11000 / 200

    sos = res["consolidated_sos"]
    assert isinstance(sos, dict)
    assert sos["total_operating_revenue"] == "42000.00"
    assert sos["misc_income_total"] == "4000.00"

    props = res["properties"]
    assert isinstance(props, list)
    # Ranked by RevPAR descending: BIG1 ($180) ahead of SML2 ($40)
    assert [p["property_id"] for p in props] == ["BIG1", "SML2"]


def test_fiscal_calendar_mismatch_and_adr010_partial_expenses(db_session):
    _seed_org_and_props(db_session)
    # BIG1 uses calendar_month (Jan start); SML2 uses 4-4-5 (Jan start, Monday)
    db_session.add_all(
        [
            FiscalCalendar(
                property_id="BIG1",
                calendar_type="calendar_month",
                fiscal_year_start_month=1,
            ),
            FiscalCalendar(
                property_id="SML2",
                calendar_type="445",
                fiscal_year_start_month=1,
                week_start_weekday=0,
            ),
        ]
    )
    _stat(db_session, "BIG1", "OPERA", date(2026, 1, 10), "ROOMS_OCCUPIED", 100)
    _stat(db_session, "BIG1", "OPERA", date(2026, 1, 10), "TOTAL_REVENUE", 20000)
    _stat(db_session, "SML2", "AUTOCLERK", date(2026, 1, 10), "ROOMS_OCCUPIED", 25)
    _stat(db_session, "SML2", "AUTOCLERK", date(2026, 1, 10), "TOTAL_REVENUE", 5000)
    # Only BIG1 has posted operating expenses -> portfolio GOPPAR must be withheld (ADR-010)!
    _post_je(
        db_session,
        "BIG1",
        date(2026, 1, 10),
        "ap_bill",
        [("5100", "Debit", "4000"), ("2000", "Credit", "4000")],
    )
    db_session.commit()

    # Fiscal-period mode detects mismatched resolved date windows!
    res_p = portfolio.portfolio_rollup(
        db_session,
        allowed_property_ids=["BIG1", "SML2"],
        period="2026-P01",
    )
    assert res_p["fiscal_calendars_aligned"] is False
    warnings = res_p["calendar_warnings"]
    assert isinstance(warnings, list) and len(warnings) >= 1
    assert "Mismatched fiscal calendars" in warnings[0]
    kpis = res_p["kpis"]
    assert isinstance(kpis, dict)
    assert kpis["goppar"] is None  # withheld because only 1 of 2 has expenses
    assert "1 of 2" in str(kpis["gop_note"])


def test_portfolio_api_enforces_property_scope(db_engine, db_session, tmp_path):
    _seed_org_and_props(db_session)
    _stat(db_session, "BIG1", "OPERA", _DAY, "ROOMS_OCCUPIED", 100)
    _stat(db_session, "BIG1", "OPERA", _DAY, "ROOM_REVENUE", 15000)
    _stat(db_session, "BIG1", "OPERA", _DAY, "TOTAL_REVENUE", 18000)
    db_session.commit()

    verifier, mint = make_authkit()
    client = _client(db_engine, tmp_path, verifier)

    # Org admin sees both properties
    r_ok = client.get(
        "/api/portfolio/rollup",
        params={"from": "2026-07-07", "to": "2026-07-07"},
        headers=_admin_headers(mint, db_session),
    )
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["property_count"] == 2

    # Property GM scoped ONLY to BIG1 gets 403 if requesting SML2
    grant_role(db_session, "property_gm", sub="gm-big1", org_id=1, property_id="BIG1")
    db_session.commit()
    gm_tok = mint(sub="gm-big1", roles=["property_gm"])
    r_403 = client.get(
        "/api/portfolio/rollup",
        params={"from": "2026-07-07", "to": "2026-07-07", "properties": "BIG1,SML2"},
        headers={"Authorization": f"Bearer {gm_tok}"},
    )
    assert r_403.status_code == 403

    r_gm_ok = client.get(
        "/api/portfolio/rollup",
        params={"from": "2026-07-07", "to": "2026-07-07"},
        headers={"Authorization": f"Bearer {gm_tok}"},
    )
    assert r_gm_ok.status_code == 200
    assert r_gm_ok.json()["property_count"] == 1
