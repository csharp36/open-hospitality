"""HotelKey through the real pipeline: four synthetic exports, one property.

Format fidelity is the ceiling (design §5): the figures are invented, so
nothing here claims a HotelKey number is classified correctly. What IS pinned:
every export lands, statistics and AR balances promote, financial rows stage
and never post, and the whole thing is one batch per file.
"""
import shutil
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from openpyxl import Workbook
import pytest
from sqlalchemy import func, select

from tests.grants import grant_role
from tests.test_gl_posting import _seed_calendar
from tests.test_portal_api import _make_client
from usali import gl_chart, night_audit, night_audit_validation
from usali.db import make_session_factory
from usali.detect import SOURCE_NOTICES
from usali.ingestion import ProcessingError, process_file
from usali.mapping.loader import load_mappings
from usali.mapping.property_registry import create_first_property, seed_properties
from usali.mapping.schedules import seed_schedules
from usali.models import (
    GlPostingLedger,
    IngestBatch,
    IngestionCoverage,
    JournalEntry,
    JournalLine,
    MappingException,
    NightAuditReport,
    PmsDailyFinancialStage,
    PmsDailyStatisticStage,
    PmsLedgerBalanceStage,
    UsaliFinancialFact,
    UsaliLedgerBalanceFact,
    UsaliStatisticFact,
)
from usali.tenancy import bind_org_context
from usali.transform import transform

FIX = Path("tests/fixtures/hotelkey")
PDF = Path("docs/reference/samples/HotelKey - Hotel Statistics (mock).pdf")
BD = date(2026, 8, 13)


@pytest.fixture
def seeded(db_session, founding_org):
    seed_schedules(db_session, "mapping/usali_schedules.yaml")
    load_mappings(db_session, "mapping/hotelkey.yaml")
    seed_properties(db_session, "mapping/properties.yaml")
    db_session.commit()
    return db_session


def _ingest(session, tmp_path, src: Path):
    drop = tmp_path / src.name
    shutil.copy(src, drop)
    return process_file(
        session, drop, processed_dir=tmp_path / "done", failed_dir=tmp_path / "fail"
    )


def test_all_four_exports_land_for_the_seeded_property(seeded, tmp_path):
    results = [_ingest(seeded, tmp_path, p) for p in (
        PDF,
        FIX / "Settlement By Payment Type.xlsx",
        FIX / "All Payments.xlsx",
        FIX / "AR Invoice Aging.xlsx",
    )]
    assert [(r.pms_source, r.report_type, r.property_id) for r in results] == [
        ("HOTELKEY", "hotel_statistics", "HKDEMO"),
        ("HOTELKEY", "settlement", "HKDEMO"),
        ("HOTELKEY", "all_payments", "HKDEMO"),
        ("HOTELKEY", "ar_aging", "HKDEMO"),
    ]
    assert all(r.business_date == BD for r in results)
    assert all(r.destination.parent == tmp_path / "done" for r in results)
    landed = set(seeded.scalars(select(IngestionCoverage.report_type).where(
        IngestionCoverage.property_id == "HKDEMO", IngestionCoverage.business_date == BD)))
    assert landed == {"hotel_statistics", "settlement", "all_payments", "ar_aging"}


def test_statistics_promote_with_distinct_occupancy_codes(seeded, tmp_path):
    _ingest(seeded, tmp_path, PDF)
    facts = {
        (f.metric_code, f.period, f.is_prior_year): Decimal(str(f.value))
        for f in seeded.scalars(
            select(UsaliStatisticFact).where(UsaliStatisticFact.property_id == "HKDEMO")
        )
    }
    assert facts[("TOTAL_ROOMS", "DAY", False)] == Decimal("80")
    assert facts[("ROOMS_OCCUPIED", "DAY", False)] == Decimal("40")
    assert facts[("ROOM_REVENUE", "DAY", False)] == Decimal("5000.00")
    assert facts[("ADR", "MTD", True)] == Decimal("124.00")
    occ = {code: facts[(code, "DAY", False)] for code in (
        "OCCUPANCY_PCT", "OCCUPANCY_PCT_EX_OOO_EX_COMP",
        "OCCUPANCY_PCT_EX_COMP", "OCCUPANCY_PCT_EX_OOO",
    )}
    assert len(set(occ.values())) == 4, occ


def test_hotelkey_never_produces_financial_facts_or_journal_entries(seeded, tmp_path):
    # GL is ON for this test: a chart and a fiscal calendar are seeded so
    # post_and_record reaches build_plan and a transforming handler WOULD post.
    # Without them it returns "skipped" before looking at any facts, and the
    # journal claim in this test's name would hold vacuously.
    gl_chart.seed_chart(seeded, org_id=1)
    _seed_calendar(seeded, "HKDEMO")
    seeded.commit()
    for p in (PDF, FIX / "Settlement By Payment Type.xlsx", FIX / "All Payments.xlsx"):
        _ingest(seeded, tmp_path, p)
    staged = seeded.scalar(
        select(func.count()).select_from(PmsDailyFinancialStage)
        .where(PmsDailyFinancialStage.pms_source == "HOTELKEY")
    )
    # Fixture counts: 16 financial lines in the statistics PDF (Room Revenue 2,
    # Misc Revenue 5, Taxes 4, Payments 5), 5 settlement detail rows, 2 payment
    # types -- scripts/gen_hotelkey_mock_fixtures.py::STATISTICS_PAGES,
    # build_settlement, build_all_payments.
    assert staged == 16 + 5 + 2
    assert seeded.scalar(
        select(func.count()).select_from(UsaliFinancialFact)
        .where(UsaliFinancialFact.pms_source == "HOTELKEY")
    ) == 0
    assert seeded.scalar(
        select(func.count()).select_from(MappingException)
        .where(MappingException.pms_source == "HOTELKEY")
    ) == 0
    assert seeded.scalar(select(func.count()).select_from(JournalEntry)) == 0
    # The outcome was "skipped" with no facts: neither "posted" nor "failed",
    # both of which leave a gl_posting_ledger row for the property-day.
    ledger_rows = seeded.scalars(
        select(GlPostingLedger).where(GlPostingLedger.property_id == "HKDEMO")
    ).all()
    assert ledger_rows == [], [(r.status, r.message) for r in ledger_rows]


def test_the_transform_cli_cannot_promote_hotelkey_rows(seeded, tmp_path):
    """The handlers never call transform(); this closes the other door. `usali
    transform --source HOTELKEY` calls transform() directly, and without a gate
    it would promote the staged rows and the next upload's gl_posting would
    post them. Same GL-ON setup as the journal test, so a promoted row WOULD
    have had a chart to post against."""
    gl_chart.seed_chart(seeded, org_id=1)
    _seed_calendar(seeded, "HKDEMO")
    seeded.commit()
    _ingest(seeded, tmp_path, PDF)
    with pytest.raises(ValueError, match=r"HOTELKEY .*D-OH22\.6.*never transformed"):
        transform(seeded, source="HOTELKEY", business_date=BD, edition=12)
    seeded.rollback()
    assert seeded.scalar(
        select(func.count()).select_from(UsaliFinancialFact)
        .where(UsaliFinancialFact.pms_source == "HOTELKEY")
    ) == 0
    assert seeded.scalar(select(func.count()).select_from(JournalEntry)) == 0


def test_hotelkey_statistics_file_opens_exactly_one_batch(seeded, tmp_path):
    _ingest(seeded, tmp_path, PDF)
    batches = seeded.scalars(select(IngestBatch)).all()
    assert len(batches) == 1
    assert (batches[0].pms_source, batches[0].report_type, batches[0].status) == (
        "HOTELKEY", "hotel_statistics", "transformed")
    statistic_rows = seeded.scalar(select(func.count()).select_from(PmsDailyStatisticStage))
    financial_rows = seeded.scalar(select(func.count()).select_from(PmsDailyFinancialStage))
    assert batches[0].row_count == statistic_rows + financial_rows


def test_ar_balances_promote_from_the_transaction_type_totals(seeded, tmp_path):
    _ingest(seeded, tmp_path, FIX / "AR Invoice Aging.xlsx")
    by = {
        f.ledger_code: Decimal(str(f.amount))
        for f in seeded.scalars(
            select(UsaliLedgerBalanceFact).where(UsaliLedgerBalanceFact.property_id == "HKDEMO")
        )
    }
    assert by["AR_LEDGER"] == Decimal("3400.00")
    assert by["AR_AGING_OVER_150"] == Decimal("-100.00")
    assert by["AR_AGING_31_60"] == Decimal("2000.00")


def test_the_coverage_worklist_sees_hotelkey_codes(seeded, tmp_path):
    from usali.reporting import coverage_report

    _ingest(seeded, tmp_path, PDF)
    report = coverage_report(seeded)
    hk = next(s for s in report.sources if s.pms_source == "HOTELKEY")
    assert "DIFFERENCE DROP" in hk.financial.missing_codes
    assert any(e.code == "Taxable Room Revenue" for e in hk.financial.needs_review)


def test_an_unknown_format_is_quarantined_loudly(seeded, tmp_path):
    bogus = tmp_path / "report.xlsx"
    bogus.write_bytes(b"hello, not a workbook")
    with pytest.raises(ProcessingError, match="PDF, XLSX, or XML"):
        process_file(seeded, bogus, processed_dir=tmp_path / "done", failed_dir=tmp_path / "fail")
    assert len(list((tmp_path / "fail").glob("*.error.json"))) == 1


def test_reingest_is_idempotent(seeded, tmp_path):
    _ingest(seeded, tmp_path, FIX / "Settlement By Payment Type.xlsx")
    again = tmp_path / "again"
    again.mkdir()
    _ingest(seeded, again, FIX / "Settlement By Payment Type.xlsx")
    assert seeded.scalar(
        select(func.count()).select_from(PmsDailyFinancialStage)
        .where(PmsDailyFinancialStage.pms_source == "HOTELKEY")
    ) == 5
    # One IngestBatch per process_file call is the contract; row idempotency is the
    # row_hash's (file_hash + ordinal), not the batch's.
    assert seeded.scalar(select(func.count()).select_from(IngestBatch)) == 2


_TENANT_TABLES = (
    IngestBatch,
    PmsDailyFinancialStage,
    PmsDailyStatisticStage,
    PmsLedgerBalanceStage,
    UsaliStatisticFact,
    UsaliLedgerBalanceFact,
    IngestionCoverage,
)


def test_hotelkey_ingest_under_the_app_role_stays_inside_its_org(
    db_session, two_tenant_world, app_role_engine, tmp_path
):
    """The whole HotelKey path on an org-2-bound `usali_app` session: a
    signup-created property, all four exports through process_file, and every
    row it writes carries org 2. Org 1 holds the seeded HKDEMO under the SAME
    match phrase, so detection under org 2 has a decoy to get wrong; an
    org-1-bound session then sees none of org 2's rows."""
    seed_schedules(db_session, "mapping/usali_schedules.yaml")
    load_mappings(db_session, "mapping/hotelkey.yaml")
    seed_properties(db_session, "mapping/properties.yaml")  # HKDEMO, org 1
    db_session.commit()
    org2 = two_tenant_world.org2_id
    factory = make_session_factory(app_role_engine)

    with factory() as s:
        bind_org_context(s, org2)
        pid = create_first_property(s, org2, name="Lakeside Test Lodge", pms_source="hotelkey")
        s.commit()
        for src in (
            PDF,
            FIX / "Settlement By Payment Type.xlsx",
            FIX / "All Payments.xlsx",
            FIX / "AR Invoice Aging.xlsx",
        ):
            assert _ingest(s, tmp_path, src).property_id == pid

    with factory() as s:
        bind_org_context(s, org2)
        for table in _TENANT_TABLES:
            rows = s.scalars(select(table)).all()
            assert rows, table.__tablename__
            assert {r.org_id for r in rows} == {org2}, table.__tablename__
            if hasattr(table, "property_id"):
                assert {r.property_id for r in rows} == {pid}, table.__tablename__

    with factory() as s:
        bind_org_context(s, 1)
        for table in _TENANT_TABLES:
            assert s.scalar(select(func.count()).select_from(table)) == 0, table.__tablename__


def _write_all_transactions_xlsx(path: Path, trx_date: date = date(2026, 12, 24)) -> Path:
    """Build a synthetic HotelKey All Transactions workbook matching real layout."""
    wb = Workbook()
    ws = wb.active
    assert ws is not None

    # Header block (cols A & L)
    ws.cell(1, 1, "Lakeside Test Lodge")
    ws.cell(1, 12, "Report Run Date: Dec 25 2026")
    ws.cell(2, 1, "HKTEST")
    ws.cell(2, 12, "Report Run Time: 03:15:00 AM")
    ws.cell(3, 1, "Date Range: Dec 24, 2026 - Dec 25, 2026")
    ws.cell(3, 12, "User: Sample TESTUSER")
    ws.cell(4, 1, "All Transactions")

    headers = [
        "Date",
        "Time",
        "Guest Name",
        "Room Number",
        "Folio Number",
        "Confirmation Number",
        "Last 4 Digits",
        "Username",
        "Transaction Code",
        "Transaction Description",
        "Transaction Type",
        "Charge Type Category",
        "Quantity",
        "Amount",
    ]
    dt = datetime(trx_date.year, trx_date.month, trx_date.day, 0, 0)
    res_rows = [
        [dt, "23:55:00", "DOE, JANE", "101", "F-1001", "CONF-999", "4242", "jdoe_clerk",
         "RR", "Room Charge", "CHARGE", "Room", 1, Decimal("200.00")],
        [dt, "23:55:00", "SMITH, JOHN", "102", "F-1002", "CONF-998", "1111", "jdoe_clerk",
         "RR", "Room Charge", "CHARGE", "Room", 1, Decimal("150.00")],
        [dt, "23:56:00", "SMITH, JOHN", "102", "F-1002", "CONF-998", "1111", "jdoe_clerk",
         "CVRR", "Late Cancel Room Revenue", "CHARGE", "Room", 1, Decimal("50.00")],
        [dt, "23:57:00", "DOE, JANE", "101", "F-1001", "CONF-999", "4242", "jdoe_clerk",
         "OCCTAX", "Occupancy Tax", "TAX", "Tax", 1, Decimal("40.00")],
        [dt, "23:57:00", "DOE, JANE", "101", "F-1001", "CONF-999", "4242", "jdoe_clerk",
         "CFT", "CA Tourism", "TAX", "Tax", 1, Decimal("5.00")],
        [dt, "23:58:00", "DOE, JANE", "101", "F-1001", "CONF-999", "4242", "jdoe_clerk",
         "S4CC", "MASTER", "PAYMENT", "", 1, Decimal("-300.00")],
        [dt, "23:59:00", "DOE, JANE", "101", "F-1001", "CONF-999", "4242", "jdoe_clerk",
         "S4CC", "MASTER", "REFUND", "", 1, Decimal("25.00")],
    ]
    settlement_rows = [
        [dt, "23:59:30", "WALKIN, PAT", "103", "F-1003", "CONF-997", "5555", "jdoe_clerk",
         "S4CC", "VISA", "PAYMENT", "", 1, Decimal("-100.00")],
    ]
    all_rows = res_rows + settlement_rows

    r = 6

    def _write_section(label: str, rows: list[list[object]]) -> None:
        nonlocal r
        ws.cell(r, 2, label)
        r += 1
        for idx, h in enumerate(headers, start=2):
            ws.cell(r, idx, h)
        r += 1
        for ord_num, row_vals in enumerate(rows, start=1):
            ws.cell(r, 1, ord_num)
            for idx, val in enumerate(row_vals, start=2):
                ws.cell(r, idx, val)
            r += 1
        ws.cell(r, 2, "Totals")
        if rows:
            total_amt = sum((Decimal(str(rv[-1])) for rv in rows), Decimal("0"))
            ws.cell(r, 15, total_amt)
        r += 1

    _write_section("Reservations", res_rows)
    _write_section("Groups", [])
    _write_section("House Accounts", [])
    _write_section("Settlement Payments", settlement_rows)
    _write_section("Summary All Sections", all_rows)

    ws.cell(r, 1, "END OF REPORT")
    wb.save(path)
    return path


def _write_adjustment_activity_xlsx(
    path: Path, trx_date: date = date(2026, 12, 24)
) -> Path:
    """Build a synthetic HotelKey Adjustments and Refunds Activity workbook."""
    wb = Workbook()
    ws = wb.active
    assert ws is not None

    ws.cell(1, 1, "Lakeside Test Lodge")
    ws.cell(1, 10, "Report Run Date: Dec 25 2026")
    ws.cell(2, 1, "HKTEST")
    ws.cell(2, 10, "Report Run Time: 03:16:00 AM")
    ws.cell(3, 1, "Date Range: Dec 24, 2026 - Dec 25, 2026")
    ws.cell(3, 10, "User: Sample TESTUSER")
    ws.cell(4, 1, "Adjustments and Refunds Activity")

    dt = datetime(trx_date.year, trx_date.month, trx_date.day, 0, 0)
    r = 6

    # Adjustments (1 row)
    ws.cell(r, 2, "Adjustments")
    r += 1
    adj_headers = [
        "Date", "Time", "Guest Name", "Room Number", "Folio Number",
        "Username", "Charge Type", "Adjustment Reason Code", "Adjusted Amount",
    ]
    for idx, h in enumerate(adj_headers, start=2):
        ws.cell(r, idx, h)
    r += 1
    ws.cell(r, 1, 1)
    for idx, val in enumerate(
        [dt, "14:20:00", "DOE, JANE", "101", "F-1001", "jdoe_clerk", "RR", "RATE", Decimal("-10.00")],
        start=2,
    ):
        ws.cell(r, idx, val)
    r += 1
    ws.cell(r, 2, "Totals")
    ws.cell(r, 10, Decimal("-10.00"))
    r += 1

    # Manager Charge Adjustments (empty)
    ws.cell(r, 2, "Manager Charge Adjustments")
    r += 1
    for idx, h in enumerate(adj_headers, start=2):
        ws.cell(r, idx, h)
    r += 1
    ws.cell(r, 2, "Totals")
    r += 1

    # Refunds (1 row)
    ws.cell(r, 2, "Refunds")
    r += 1
    ref_headers = [
        "Date", "Time", "Guest Name", "Room Number", "Folio Number",
        "Username", "Refund Code", "Payment Type Refunded", "Amount",
    ]
    for idx, h in enumerate(ref_headers, start=2):
        ws.cell(r, idx, h)
    r += 1
    ws.cell(r, 1, 1)
    for idx, val in enumerate(
        [dt, "16:45:00", "DOE, JANE", "101", "F-1001", "jdoe_clerk", "RFND", "MASTER", Decimal("25.00")],
        start=2,
    ):
        ws.cell(r, idx, val)
    r += 1
    ws.cell(r, 2, "Totals")
    ws.cell(r, 10, Decimal("25.00"))
    r += 1

    # Manager Refund (empty)
    ws.cell(r, 2, "Manager Refund")
    r += 1
    for idx, h in enumerate(ref_headers, start=2):
        ws.cell(r, idx, h)
    r += 1
    ws.cell(r, 2, "Totals")
    r += 1

    ws.cell(r, 1, "END OF REPORT")
    wb.save(path)
    return path


def test_hotelkey_all_transactions_promotes_posts_gl_and_serves_sos(
    seeded, db_engine, tmp_path
):
    gl_chart.seed_chart(seeded, org_id=1)
    _seed_calendar(seeded, "HKDEMO")
    grant_role(seeded, "accountant")
    seeded.commit()

    trx_date = date(2026, 12, 24)
    all_trx_path = _write_all_transactions_xlsx(tmp_path / "all-transactions.xlsx", trx_date)

    # Validator accepts all_transactions without changing REQUIRED_REPORTS["HOTELKEY"].
    assert [rt for rt, _ in night_audit.REQUIRED_REPORTS["HOTELKEY"]] == [
        "hotel_statistics", "settlement", "all_payments", "ar_aging",
    ]
    assert (
        night_audit_validation.validate_for_property(
            seeded, all_trx_path.read_bytes(), "HKDEMO", "HOTELKEY"
        )
        is None
    )

    res = process_file(
        seeded,
        all_trx_path,
        processed_dir=tmp_path / "done",
        failed_dir=tmp_path / "fail",
    )
    assert (res.pms_source, res.report_type, res.property_id, res.business_date) == (
        "HOTELKEY", "all_transactions", "HKDEMO", trx_date,
    )
    assert res.unmapped == 0
    assert res.mapped == 7  # RR, CVRR, OCCTAX, CFT, S4CC:MASTER (PAYMENT), S4CC:MASTER (REFUND), S4CC:VISA

    # Zero mapping exceptions; all codes promoted cleanly.
    assert seeded.scalar(select(func.count()).select_from(MappingException)) == 0
    facts = seeded.scalars(
        select(UsaliFinancialFact).where(
            UsaliFinancialFact.property_id == "HKDEMO",
            UsaliFinancialFact.business_date == trx_date,
        )
    ).all()
    assert len(facts) == 7

    # Zero guest PII in financial stage or NightAuditReport.
    stage_rows = seeded.scalars(
        select(PmsDailyFinancialStage).where(PmsDailyFinancialStage.report_type == "all_transactions")
    ).all()
    stage_blob = " ".join(
        f"{r.pms_trx_code} {r.pms_trx_desc or ''}" for r in stage_rows
    )
    for pii in ("DOE", "SMITH", "WALKIN", "4242", "CONF-999", "F-1001", "jdoe_clerk", "TESTUSER"):
        assert pii not in stage_blob

    archived = seeded.scalars(
        select(NightAuditReport).where(
            NightAuditReport.property_id == "HKDEMO",
            NightAuditReport.report_type == "all_transactions",
        )
    ).one()
    for pii in ("DOE", "SMITH", "WALKIN", "4242", "CONF-999", "F-1001", "jdoe_clerk", "User:"):
        assert pii not in archived.rendered_text

    # Balanced JournalEntry posted in GL, including Guest Ledger Clearing plug:
    # Revenue = 400 (Cr 4000), Taxes = 45 (Cr 2100), Settlements = -375 (Dr 1100)
    # Remainder = 445 - 375 = 70 -> Dr Guest Ledger Clearing.
    entries = seeded.scalars(
        select(JournalEntry).where(
            JournalEntry.property_id == "HKDEMO",
            JournalEntry.business_date == trx_date,
        )
    ).all()
    assert len(entries) == 1
    lines = seeded.scalars(
        select(JournalLine).where(JournalLine.entry_id == entries[0].entry_id)
    ).all()
    total_debits = sum(
        (Decimal(str(ln.amount)) for ln in lines if ln.posting == "Debit"), Decimal("0")
    )
    total_credits = sum(
        (Decimal(str(ln.amount)) for ln in lines if ln.posting == "Credit"), Decimal("0")
    )
    assert total_debits == total_credits == Decimal("445.00")
    clearing_lines = [
        ln for ln in lines
        if ln.posting == "Debit" and Decimal(str(ln.amount)) == Decimal("70.00")
    ]
    assert len(clearing_lines) == 1

    # /api/sos returns full Operating Statement (source_notice=None) on trx_date.
    client = _make_client(db_engine, tmp_path)
    sos_r = client.get("/api/sos", params={"property": "HKDEMO", "date": trx_date.isoformat()})
    assert sos_r.status_code == 200
    body = sos_r.json()
    assert body["source_notice"] is None
    assert Decimal(body["total_operating_revenue"]) == Decimal("400.00")
    assert Decimal(body["taxes_total"]) == Decimal("45.00")
    assert Decimal(body["settlements_total"]) == Decimal("-375.00")

    # On a date with only hotel_statistics (no financial facts), /api/sos still serves the notice.
    _ingest(seeded, tmp_path, PDF)
    sos_stats = client.get("/api/sos", params={"property": "HKDEMO", "date": BD.isoformat()})
    assert sos_stats.status_code == 200
    assert sos_stats.json()["source_notice"] == SOURCE_NOTICES["HOTELKEY"]

    # Direct transform() without report_type="all_transactions" still refuses HOTELKEY (D-OH22.6).
    with pytest.raises(ValueError, match=r"HOTELKEY .*D-OH22\.6.*never transformed"):
        transform(seeded, source="HOTELKEY", business_date=trx_date, edition=12)


def test_hotelkey_adjustment_activity_audit_only_and_reingest_idempotent(seeded, tmp_path):
    gl_chart.seed_chart(seeded, org_id=1)
    _seed_calendar(seeded, "HKDEMO")
    seeded.commit()

    trx_date = date(2026, 12, 24)
    all_trx_path = _write_all_transactions_xlsx(tmp_path / "all-transactions.xlsx", trx_date)
    adj_path = _write_adjustment_activity_xlsx(tmp_path / "adjustment-activity.xlsx", trx_date)

    # Validator accepts adjustment_activity cleanly.
    assert (
        night_audit_validation.validate_for_property(
            seeded, adj_path.read_bytes(), "HKDEMO", "HOTELKEY"
        )
        is None
    )

    # Ingest All Transactions first.
    process_file(
        seeded, all_trx_path, processed_dir=tmp_path / "done", failed_dir=tmp_path / "fail"
    )
    stage_count_before = seeded.scalar(
        select(func.count()).select_from(PmsDailyFinancialStage)
    )
    fact_count_before = seeded.scalar(
        select(func.count()).select_from(UsaliFinancialFact)
    )
    je_count_before = seeded.scalar(select(func.count()).select_from(JournalEntry))

    # Ingest Adjustments and Refunds Activity: audit-only, zero duplicate financial rows.
    adj_res = process_file(
        seeded, adj_path, processed_dir=tmp_path / "done", failed_dir=tmp_path / "fail"
    )
    assert (adj_res.pms_source, adj_res.report_type, adj_res.property_id, adj_res.business_date) == (
        "HOTELKEY", "adjustment_activity", "HKDEMO", trx_date,
    )
    assert adj_res.staged == 2 and adj_res.mapped == 0 and adj_res.unmapped == 0
    assert seeded.scalar(select(func.count()).select_from(PmsDailyFinancialStage)) == stage_count_before
    assert seeded.scalar(select(func.count()).select_from(UsaliFinancialFact)) == fact_count_before
    assert seeded.scalar(select(func.count()).select_from(JournalEntry)) == je_count_before

    # PII stripped from adjustment_activity NightAuditReport.
    adj_report = seeded.scalars(
        select(NightAuditReport).where(
            NightAuditReport.property_id == "HKDEMO",
            NightAuditReport.report_type == "adjustment_activity",
        )
    ).one()
    for pii in ("DOE", "F-1001", "jdoe_clerk", "User:"):
        assert pii not in adj_report.rendered_text
    assert "Totals" in adj_report.rendered_text

    # Coverage includes both new reports.
    landed = set(
        seeded.scalars(
            select(IngestionCoverage.report_type).where(
                IngestionCoverage.property_id == "HKDEMO",
                IngestionCoverage.business_date == trx_date,
            )
        )
    )
    assert landed == {"all_transactions", "adjustment_activity"}

    # Re-ingest both files: idempotent across stage, facts, GL, and night_audit_report.
    again = tmp_path / "again"
    again.mkdir()
    r_all_2 = _ingest(seeded, again, all_trx_path)
    r_adj_2 = _ingest(seeded, again, adj_path)
    assert r_all_2.mapped == 0 and r_all_2.skipped == 7
    assert r_adj_2.staged == 2 and r_adj_2.mapped == 0
    assert seeded.scalar(select(func.count()).select_from(PmsDailyFinancialStage)) == stage_count_before
    assert seeded.scalar(select(func.count()).select_from(UsaliFinancialFact)) == fact_count_before
    assert seeded.scalar(select(func.count()).select_from(JournalEntry)) == je_count_before
    assert seeded.scalar(select(func.count()).select_from(NightAuditReport)) == 2
