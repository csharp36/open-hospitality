from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from usali.adaptors.hotelkey import extract_business_date, extract_business_date_start
from usali.adaptors.hotelkey_adjustment_activity import (
    AdjustmentActivitySummary,
    extract_adjustment_activity_business_date,
    parse_adjustment_activity,
)
from usali.adaptors.hotelkey_all_payments import parse_all_payments
from usali.adaptors.hotelkey_all_transactions import (
    extract_all_transactions_business_date,
    extract_all_transactions_dates,
    parse_all_transactions,
)
from usali.adaptors.hotelkey_ar_aging import parse_ar_aging
from usali.adaptors.hotelkey_settlement import parse_settlement
from usali.adaptors.hotelkey_xlsx import split_report
from usali.adaptors.pdf import Word
from usali.adaptors.reader import read_words
from usali.adaptors.xlsx import XLSX_COL_STEP, XLSX_ROW_STEP
from usali.inbox_preview import build_safe_preview

FIX = Path("tests/fixtures/hotelkey")
BD = date(2026, 8, 13)


def _words(name: str) -> list[Word]:
    return read_words(FIX / name)


def _cell(cell: str) -> tuple[float, float]:
    """Sheet cell address (e.g. "N20") -> (x0, top) on the synthetic XLSX grid."""
    col, row = ord(cell[0]) - ord("A") + 1, int(cell[1:])
    return col * XLSX_COL_STEP, row * XLSX_ROW_STEP


def _at(cell: str, text: str) -> Word:
    x0, top = _cell(cell)
    return Word(text=text, x0=x0, top=top)


def _only(words: list[Word], cell: str) -> Word:
    x0, top = _cell(cell)
    hits = [w for w in words if w.x0 == x0 and w.top == top]
    assert len(hits) == 1, (cell, hits)
    return hits[0]


def _mutated(words: list[Word], cell: str, text: str) -> list[Word]:
    """Replace the one word at sheet cell ``cell`` with ``text``."""
    hit = _only(words, cell)
    return [Word(text=text, x0=w.x0, top=w.top) if w is hit else w for w in words]


def _without(words: list[Word], *cells: str) -> list[Word]:
    """Drop the one word at each of ``cells``; every cell must be populated."""
    gone = {id(_only(words, c)) for c in cells}
    return [w for w in words if id(w) not in gone]


def _grid(rows: list[dict[int, str]]) -> list[Word]:
    """Hand-built sheet: one dict per sheet row (1-based), column number -> text."""
    return [
        Word(text=t, x0=c * XLSX_COL_STEP, top=(i + 1) * XLSX_ROW_STEP)
        for i, cells in enumerate(rows)
        for c, t in cells.items()
    ]


def test_split_report_recovers_the_shared_shape():
    report = split_report(_words("Settlement By Payment Type.xlsx"))
    assert (report.property_name, report.property_code, report.title) == (
        "Lakeside Test Lodge", "HKTEST", "Settlement By Payment Type",
    )
    assert [s.label for s in report.sections] == ["Details", "Summary"]
    details, summary = report.sections
    assert details.header[:3] == ["Account Category", "Date", "Time"]
    assert len(details.rows) == 5 and details.rows[0]["Payment Type"] == "MASTER"
    assert details.rows[0]["Date"] == "2026-08-12"
    assert [r[0] for r in details.subtotals] == ["700", "200"]
    assert details.total is not None and details.total["Amount"] == "900"
    assert summary.total is not None
    assert (summary.total["Amount"], summary.total["Count"]) == ("900", "5")


def test_split_report_refuses_a_truncated_export():
    words = [w for w in _words("All Payments.xlsx") if w.text != "END OF REPORT"]
    with pytest.raises(ValueError, match="END OF REPORT"):
        split_report(words)


def test_settlement_rows_are_transaction_grain_without_guest_names():
    rows = parse_settlement(_words("Settlement By Payment Type.xlsx"), property_id="HKDEMO", business_date=BD)
    assert len(rows) == 5
    assert {r.pms_trx_code for r in rows} == {"MASTER", "VISA"}
    assert sum(r.raw_amount for r in rows) == Decimal("900.00")
    assert {r.business_date for r in rows} == {date(2026, 8, 12), date(2026, 8, 13)}
    assert all(r.report_type == "settlement" and r.section == "Details" for r in rows)
    first = rows[0]
    assert first.pms_trx_desc == "Reservation txn 10000001 folio 000101 room 201"
    joined = " ".join(r.pms_trx_desc or "" for r in rows)
    for pii in ("TESTGUEST", "ALPHA", "1111", "testusr01"):
        assert pii not in joined


def test_settlement_refuses_when_the_summary_disagrees_with_the_details():
    # C25 is the Summary MASTER amount (row 25: 1, MASTER, 700, 3); the Details
    # subtotal at N16 also reads 700 and is left alone.
    bad = _mutated(_words("Settlement By Payment Type.xlsx"), "C25", "701")
    with pytest.raises(ValueError, match="MASTER"):
        parse_settlement(bad, property_id="HKDEMO", business_date=BD)


def test_all_payments_rows_and_total():
    rows = parse_all_payments(_words("All Payments.xlsx"), property_id="HKDEMO", business_date=BD)
    assert {(r.pms_trx_code, r.raw_amount) for r in rows} == {("MASTER", Decimal("700")), ("VISA", Decimal("200"))}
    assert all(r.report_type == "all_payments" and r.section == "All Payments" for r in rows)


def test_ar_aging_emits_section_qualified_balances():
    recs = parse_ar_aging(_words("AR Invoice Aging.xlsx"), property_id="HKDEMO", business_date=BD)
    by = {r.ledger_label: r.amount for r in recs}
    assert by["AR Aging Details - Transaction Type / Total / Total"] == Decimal("3400")
    assert by["AR Aging Details - Transaction Type / Total / Over 150"] == Decimal("-100")
    assert by["AR Aging Details - Company Name / TEST CORP TRAVEL / Total"] == Decimal("3000")
    assert by["AR Aging Details - Transaction Status / CLOSED / Over 150"] == Decimal("-100")
    assert not any(label.startswith("AR Aging Details - Date / 2026") for label in by)
    assert "AR Aging Details - Date / Total / Total" in by
    assert all(r.kind == "balance" and r.report_type == "ar_aging" for r in recs)


def test_ar_aging_refuses_when_sections_disagree():
    # J31 is the Total cell of the Company Name section's total row (generator
    # row map: 27 label, 28 header, 29-30 rows, 31 total).
    bad = _mutated(_words("AR Invoice Aging.xlsx"), "J31", "3401")
    with pytest.raises(ValueError, match="Company Name"):
        parse_ar_aging(bad, property_id="HKDEMO", business_date=BD)


def test_settlement_refuses_when_details_do_not_foot_to_their_total():
    # N20 is the Details grand total (generator: row 20, column 14, unnumbered).
    bad = _mutated(_words("Settlement By Payment Type.xlsx"), "N20", "901")
    with pytest.raises(ValueError, match="Details do not foot"):
        parse_settlement(bad, property_id="HKDEMO", business_date=BD)


def test_settlement_refuses_when_a_summary_count_disagrees():
    # D25 is the Summary MASTER count (row 25: 1, MASTER, 700, 3); three details carry MASTER.
    bad = _mutated(_words("Settlement By Payment Type.xlsx"), "D25", "4")
    with pytest.raises(ValueError, match="MASTER.*x4"):
        parse_settlement(bad, property_id="HKDEMO", business_date=BD)


def test_settlement_refuses_when_the_summary_total_disagrees():
    # C27 is the Summary total amount (row 27: C = 900, D = 5).
    bad = _mutated(_words("Settlement By Payment Type.xlsx"), "C27", "901")
    with pytest.raises(ValueError, match="Summary total disagrees.*901.*900"):
        parse_settlement(bad, property_id="HKDEMO", business_date=BD)


def test_settlement_refuses_when_the_summary_omits_a_payment_type():
    # Row 26 is the Summary VISA row (2, VISA, 200, 2); the Details still carry VISA.
    bad = _without(_words("Settlement By Payment Type.xlsx"), "A26", "B26", "C26", "D26")
    with pytest.raises(ValueError, match="Summary lists"):
        parse_settlement(bad, property_id="HKDEMO", business_date=BD)


def test_all_payments_refuses_when_rows_do_not_foot():
    # C18 is the unnumbered total under rows 16-17 (700 + 200).
    bad = _mutated(_words("All Payments.xlsx"), "C18", "901")
    with pytest.raises(ValueError, match="All Payments does not foot"):
        parse_all_payments(bad, property_id="HKDEMO", business_date=BD)


def test_ar_aging_refuses_when_a_section_column_does_not_foot():
    # D29 is TEST CORP TRAVEL's Current cell in the Company Name section (row 29;
    # B = Company Name, C = Payment On Account, D = Current). The section's total
    # row still equals the other sections', so only the column footing can catch it.
    bad = _mutated(_words("AR Invoice Aging.xlsx"), "D29", "1001")
    with pytest.raises(ValueError, match="Company Name.*Current"):
        parse_ar_aging(bad, property_id="HKDEMO", business_date=BD)


def test_expect_title_refuses_the_wrong_report():
    with pytest.raises(ValueError, match="expected a HotelKey 'Settlement By Payment Type' export"):
        parse_settlement(_words("All Payments.xlsx"), property_id="HKDEMO", business_date=BD)


def test_a_missing_section_is_refused():
    # Rows 23-27 are the whole Summary block (label, header, two rows, total);
    # without it the Details section runs to END OF REPORT and the section
    # lookup is what refuses.
    without = _without(
        _words("Settlement By Payment Type.xlsx"),
        "B23", "B24", "C24", "D24", "A25", "B25", "C25", "D25", "A26", "B26", "C26", "D26", "C27", "D27",
    )
    with pytest.raises(ValueError, match="has no 'Summary' section"):
        parse_settlement(without, property_id="HKDEMO", business_date=BD)


def test_a_blank_amount_cell_is_refused():
    # C16 is the MASTER amount in All Payments (row 16: 1, MASTER, 700).
    bad = _without(_words("All Payments.xlsx"), "C16")
    with pytest.raises(ValueError, match="is not an amount"):
        parse_all_payments(bad, property_id="HKDEMO", business_date=BD)


@pytest.mark.parametrize("text", ["1,000", "NaN"])
def test_a_non_numeric_amount_is_refused(text: str):
    # N13 is the first Details row's Amount in the settlement export.
    bad = _mutated(_words("Settlement By Payment Type.xlsx"), "N13", text)
    with pytest.raises(ValueError, match="'Details' row 1: column 'Amount' is not an amount"):
        parse_settlement(bad, property_id="HKDEMO", business_date=BD)


def test_a_renamed_header_column_is_refused():
    # N12 is the Details header's "Amount".
    bad = _mutated(_words("Settlement By Payment Type.xlsx"), "N12", "Amt")
    with pytest.raises(ValueError, match=r"'Details' header lacks \['Amount'\]"):
        parse_settlement(bad, property_id="HKDEMO", business_date=BD)


PII_IN_ROW_13 = ("TESTGUEST", "ALPHA", "1111", "testusr01")


def test_a_row_whose_column_a_is_not_an_ordinal_is_refused():
    # A13 is the first Details row's ordinal; the row also carries guest name,
    # card descriptor and username, none of which may reach the message.
    bad = _mutated(_words("Settlement By Payment Type.xlsx"), "A13", "1.0")
    with pytest.raises(ValueError) as excinfo:
        split_report(bad)
    message = str(excinfo.value)
    assert "'Details'" in message and "A '1.0'" in message
    assert "is not a detail, subtotal or total row" in message
    for pii in PII_IN_ROW_13:
        assert pii not in message


def test_a_row_with_cells_but_no_ordinal_is_refused():
    # Row 13 without its A13 ordinal has column B populated and column A empty.
    bad = _without(_words("Settlement By Payment Type.xlsx"), "A13")
    with pytest.raises(ValueError) as excinfo:
        split_report(bad)
    message = str(excinfo.value)
    assert "'Details': row with cells in B, C, D, E, F, G, H, I, K, L, M, N, O" in message
    assert "is not a detail, subtotal or total row" in message
    for pii in PII_IN_ROW_13:
        assert pii not in message


def test_a_second_total_row_is_refused():
    # Row 19 of All Payments is blank between the C18 total and A20 END OF REPORT.
    bad = _words("All Payments.xlsx") + [_at("C19", "900")]
    with pytest.raises(ValueError, match="'All Payments - Payment Type' has two total rows; the second has cells in C$"):
        split_report(bad)


def test_a_header_row_with_a_column_a_cell_is_refused():
    # Row 12 is the Details header; a cell in A12 makes it look like a detail row.
    bad = _words("Settlement By Payment Type.xlsx") + [_at("A12", "1")]
    with pytest.raises(
        ValueError, match=r"expected a header row from column B, found column A '1' and cells in B, C, D"
    ):
        split_report(bad)


def test_two_consecutive_label_rows_are_refused():
    words = _grid([
        {1: "Lodge"}, {1: "CODE"}, {1: "All Payments"},
        {2: "First"}, {2: "Second"}, {2: "Payment Type", 3: "Amount"},
        {1: "END OF REPORT"},
    ])
    with pytest.raises(ValueError, match="'First' has no header row"):
        split_report(words)


def test_a_label_directly_before_end_of_report_is_refused():
    words = _grid([{1: "Lodge"}, {1: "CODE"}, {1: "All Payments"}, {2: "Only"}, {1: "END OF REPORT"}])
    with pytest.raises(ValueError, match="'Only' has no header row"):
        split_report(words)


def test_a_blank_count_cell_is_refused():
    # D25 is the Summary MASTER count.
    bad = _without(_words("Settlement By Payment Type.xlsx"), "D25")
    with pytest.raises(ValueError, match="'Summary' row 1: column 'Count' is not a count: ''"):
        parse_settlement(bad, property_id="HKDEMO", business_date=BD)


def test_a_refusal_names_the_row_ordinal_not_the_first_column_value():
    # D29 is TEST CORP TRAVEL's Current cell in the AR aging Company Name
    # section: the first column there is an account name, which a refusal that
    # echoed it would carry into IngestBatch.message and the HTTP response.
    bad = _mutated(_words("AR Invoice Aging.xlsx"), "D29", "NaN")
    with pytest.raises(ValueError) as excinfo:
        parse_ar_aging(bad, property_id="HKDEMO", business_date=BD)
    message = str(excinfo.value)
    assert "row 1: column 'Current' is not an amount" in message
    assert "TEST CORP TRAVEL" not in message


def test_extract_business_date_start_handles_range_and_single_date() -> None:
    range_words = _grid([
        {1: "Sample Inn", 10: "Date Range: Dec 24, 2026 - Dec 25, 2026"},
        {1: "50001", 10: "Report run date: Dec 25, 2026"},
    ])
    assert extract_business_date(range_words) == date(2026, 12, 25)
    assert extract_business_date_start(range_words) == date(2026, 12, 24)

    single_words = _grid([
        {1: "Sample Inn", 10: "Date: Aug 13, 2026"},
        {1: "50001", 10: "Report run date: Aug 14, 2026"},
    ])
    assert extract_business_date_start(single_words) == date(2026, 8, 13)

    run_only = _grid([
        {1: "Sample Inn", 10: "Report Run Date: Dec 25, 2026"},
        {1: "50001"},
    ])
    with pytest.raises(ValueError, match="no HotelKey 'Date:' or 'Date Range:'"):
        extract_business_date_start(run_only)


def test_split_report_supports_named_totals_populated_and_empty_sections() -> None:
    words = _grid([
        {1: "Sample Inn", 6: "Date Range: Dec 24, 2026 - Dec 25, 2026"},
        {1: "50001", 6: "Report run date: Dec 25, 2026"},
        {1: "Sample Report"},
        {2: "Populated"},
        {2: "Date", 3: "Amount"},
        {1: "1", 2: "2026-12-24", 3: "125.50"},
        {2: "Totals", 3: "125.50"},
        {2: "EmptyBlankTotal"},
        {2: "Date", 3: "Amount"},
        {2: "Totals"},
        {2: "EmptyZeroTotal"},
        {2: "Date", 3: "Amount"},
        {2: "Totals", 3: "0"},
        {1: "END OF REPORT"},
    ])
    report = split_report(words)
    assert [s.label for s in report.sections] == [
        "Populated",
        "EmptyBlankTotal",
        "EmptyZeroTotal",
    ]
    pop, empty_blank, empty_zero = report.sections
    assert len(pop.rows) == 1
    assert pop.total == {"Date": "Totals", "Amount": "125.50"}
    assert empty_blank.rows == []
    assert empty_blank.total == {"Date": "Totals", "Amount": ""}
    assert empty_zero.rows == []
    assert empty_zero.total == {"Date": "Totals", "Amount": "0"}


def test_split_report_refuses_duplicate_named_totals_row() -> None:
    words = _grid([
        {1: "Sample Inn"},
        {1: "50001"},
        {1: "Sample Report"},
        {2: "Populated"},
        {2: "Date", 3: "Amount"},
        {1: "1", 2: "2026-12-24", 3: "10"},
        {2: "Totals", 3: "10"},
        {2: "Totals", 3: "10"},
        {1: "END OF REPORT"},
    ])
    with pytest.raises(ValueError, match="'Populated' has two total rows"):
        split_report(words)


def _sample_all_transactions_words() -> list[Word]:
    res_header = {
        2: "Date",
        3: "Guest Name",
        4: "Room Number",
        5: "Folio Number",
        6: "Confirmation Number",
        7: "Transaction Code",
        8: "Transaction Description",
        9: "Last 4 Digits",
        10: "Transaction Type",
        11: "Charge Type Category",
        12: "Amount",
        13: "Username",
        14: "Quantity",
    }
    rows: list[dict[int, str]] = [
        {1: "Sample Inn", 15: "Date Range: Dec 24, 2026 - Dec 25, 2026"},
        {1: "50001", 15: "Report run date: Dec 25, 2026"},
        {15: "Report run time: 03:30:00"},
        {1: "All Transactions"},
        {2: "Reservations"},
        res_header,
        {
            1: "1", 2: "2026-12-24", 3: "ALICE SYNTHETIC", 4: "204", 5: "000901",
            6: "50001000900", 7: "RR", 8: "GUEST ROOM", 10: "CHARGE",
            11: "ROOM RENT", 12: "100.00", 13: "deskuser1", 14: "1",
        },
        {
            1: "2", 2: "2026-12-24", 3: "BOB SYNTHETIC", 4: "205", 5: "000902",
            6: "50001000901", 7: "RR", 8: "GUEST ROOM", 10: "CHARGE",
            11: "ROOM RENT", 12: "150.25", 13: "deskuser1", 14: "2",
        },
        {
            1: "3", 2: "2026-12-24", 3: "ALICE SYNTHETIC", 4: "204", 5: "000901",
            6: "50001000900", 7: "OCCTAX", 8: "OCCTAX", 10: "TAX",
            11: "ROOM RENT", 12: "25.00", 13: "deskuser1", 14: "0",
        },
        {
            1: "4", 2: "2026-12-24", 3: "ALICE SYNTHETIC", 4: "204", 5: "000901",
            6: "50001000900", 7: "S4CC", 8: "MASTER", 9: "4242", 10: "PAYMENT",
            12: "-200.00", 13: "deskuser1",
        },
        {
            1: "5", 2: "2026-12-24", 3: "ALICE SYNTHETIC", 4: "204", 5: "000901",
            6: "50001000900", 7: "S4CC", 8: "MASTER", 9: "4242", 10: "REFUND",
            12: "50.00", 13: "mgruser2",
        },
        {
            1: "6", 2: "2026-12-25", 3: "BOB SYNTHETIC", 4: "205", 5: "000902",
            6: "50001000901", 7: "S4CC", 8: "VISA", 9: "1881", 10: "PAYMENT",
            12: "-175.25", 13: "deskuser1",
        },
        {2: "Totals", 12: "-50.00", 14: "3"},
        {2: "Groups"},
        {2: "Date", 3: "Transaction Code", 4: "Amount"},
        {2: "Totals", 4: "0"},
        {2: "House Accounts"},
        {2: "Date", 3: "Transaction Code", 4: "Amount"},
        {2: "Totals"},
        {2: "Settlement Payments"},
        {2: "Date", 3: "Transaction Code", 4: "Transaction Description", 5: "Transaction Type", 6: "Amount"},
        {1: "1", 2: "2026-12-24", 3: "CHCK", 4: "CHECK", 5: "PAYMENT", 6: "-25.50"},
        {2: "Totals", 6: "-25.50"},
        {2: "Summary All Sections"},
        res_header,
        {
            1: "1", 2: "2026-12-24", 3: "ALICE SYNTHETIC", 4: "204", 5: "000901",
            6: "50001000900", 7: "RR", 8: "GUEST ROOM", 10: "CHARGE",
            11: "ROOM RENT", 12: "100.00", 13: "deskuser1", 14: "1",
        },
        {
            1: "2", 2: "2026-12-24", 3: "BOB SYNTHETIC", 4: "205", 5: "000902",
            6: "50001000901", 7: "RR", 8: "GUEST ROOM", 10: "CHARGE",
            11: "ROOM RENT", 12: "150.25", 13: "deskuser1", 14: "2",
        },
        {
            1: "3", 2: "2026-12-24", 3: "ALICE SYNTHETIC", 4: "204", 5: "000901",
            6: "50001000900", 7: "OCCTAX", 8: "OCCTAX", 10: "TAX",
            11: "ROOM RENT", 12: "25.00", 13: "deskuser1", 14: "0",
        },
        {
            1: "4", 2: "2026-12-24", 3: "ALICE SYNTHETIC", 4: "204", 5: "000901",
            6: "50001000900", 7: "S4CC", 8: "MASTER", 9: "4242", 10: "PAYMENT",
            12: "-200.00", 13: "deskuser1",
        },
        {
            1: "5", 2: "2026-12-24", 3: "ALICE SYNTHETIC", 4: "204", 5: "000901",
            6: "50001000900", 7: "S4CC", 8: "MASTER", 9: "4242", 10: "REFUND",
            12: "50.00", 13: "mgruser2",
        },
        {
            1: "6", 2: "2026-12-25", 3: "BOB SYNTHETIC", 4: "205", 5: "000902",
            6: "50001000901", 7: "S4CC", 8: "VISA", 9: "1881", 10: "PAYMENT",
            12: "-175.25", 13: "deskuser1",
        },
        {
            1: "7", 2: "2026-12-24", 7: "CHCK", 8: "CHECK", 10: "PAYMENT",
            12: "-25.50", 13: "deskuser1",
        },
        {2: "Totals", 12: "-75.50", 14: "3"},
        {1: "END OF REPORT"},
    ]
    return _grid(rows)


def test_parse_all_transactions_aggregates_foots_and_strips_pii() -> None:
    words = _sample_all_transactions_words()
    records = parse_all_transactions(words, property_id="BW_TEST", business_date=date(2026, 12, 25))
    assert sum((r.raw_amount for r in records), Decimal("0")) == Decimal("-75.50")
    assert extract_all_transactions_dates(records, fallback=date(2026, 12, 24)) == [
        date(2026, 12, 24),
        date(2026, 12, 25),
    ]
    assert extract_all_transactions_business_date(words) == date(2026, 12, 25)
    assert extract_all_transactions_dates([], fallback=date(2026, 12, 24)) == [date(2026, 12, 24)]

    by_key = {(r.business_date, r.pms_trx_code, r.section): r for r in records}
    rr = by_key[(date(2026, 12, 24), "RR", "CHARGE")]
    assert rr.raw_amount == Decimal("250.25")
    assert rr.room_count == 3
    assert rr.pms_trx_desc == "GUEST ROOM (CHARGE) [ROOM RENT]"

    mc_pay = by_key[(date(2026, 12, 24), "S4CC:MASTER", "PAYMENT")]
    assert mc_pay.raw_amount == Decimal("-200.00")
    assert mc_pay.room_count == 0
    assert mc_pay.pms_trx_desc == "MASTER (PAYMENT)"

    mc_ref = by_key[(date(2026, 12, 24), "S4CC:MASTER", "REFUND")]
    assert mc_ref.raw_amount == Decimal("50.00")
    assert mc_ref.room_count == 0
    assert mc_ref.pms_trx_desc == "MASTER (REFUND)"

    visa = by_key[(date(2026, 12, 25), "S4CC:VISA", "PAYMENT")]
    assert visa.raw_amount == Decimal("-175.25")
    assert visa.room_count == 0

    assert all(
        r.pms_source == "HOTELKEY"
        and r.report_type == "all_transactions"
        and isinstance(r.room_count, int)
        for r in records
    )

    serialized = " ".join(
        f"{r.pms_trx_code} {r.pms_trx_desc or ''} {r.section or ''}" for r in records
    )
    for pii in (
        "ALICE", "BOB", "SYNTHETIC", "204", "205", "000901", "000902",
        "50001000900", "4242", "1881", "deskuser1", "mgruser2",
    ):
        assert pii not in serialized


def test_parse_all_transactions_refuses_footing_and_cross_section_mismatches() -> None:
    # Summary total disagrees with its own rows
    bad_summary = [
        Word(text="-75.51", x0=w.x0, top=w.top) if w.text == "-75.50" else w
        for w in _sample_all_transactions_words()
    ]
    with pytest.raises(ValueError, match="'Summary All Sections' does not foot"):
        parse_all_transactions(bad_summary, property_id="BW_TEST", business_date=date(2026, 12, 25))

    # Detail section disagrees with Summary All Sections (modify Settlement Payments row + total together)
    bad_cross = _grid([
        {1: "Sample Inn", 6: "Date Range: Dec 24, 2026 - Dec 25, 2026"},
        {1: "50001", 6: "Report run date: Dec 25, 2026"},
        {1: "All Transactions"},
        {2: "Reservations"},
        {2: "Date", 3: "Amount"},
        {1: "1", 2: "2026-12-24", 3: "99.00"},
        {2: "Totals", 3: "99.00"},
        {2: "Summary All Sections"},
        {2: "Date", 3: "Transaction Code", 4: "Transaction Description", 5: "Transaction Type", 6: "Amount"},
        {1: "1", 2: "2026-12-24", 3: "RR", 4: "GUEST ROOM", 5: "CHARGE", 6: "100.00"},
        {2: "Totals", 6: "100.00"},
        {1: "END OF REPORT"},
    ])
    with pytest.raises(ValueError, match="detail sections disagree with 'Summary All Sections'"):
        parse_all_transactions(bad_cross, property_id="BW_TEST", business_date=date(2026, 12, 25))


def test_parse_all_transactions_empty_summary_falls_back_to_start_date() -> None:
    empty_words = _grid([
        {1: "Sample Inn", 6: "Date Range: Dec 24, 2026 - Dec 25, 2026"},
        {1: "50001", 6: "Report run date: Dec 25, 2026"},
        {1: "All Transactions"},
        {2: "Reservations"},
        {2: "Date", 3: "Amount"},
        {2: "Totals"},
        {2: "Summary All Sections"},
        {2: "Date", 3: "Transaction Code", 4: "Transaction Description", 5: "Transaction Type", 6: "Amount"},
        {2: "Totals"},
        {1: "END OF REPORT"},
    ])
    assert parse_all_transactions(empty_words, property_id="BW_TEST", business_date=date(2026, 12, 25)) == []
    assert extract_all_transactions_business_date(empty_words) == date(2026, 12, 24)


def _sample_adjustment_activity_words() -> list[Word]:
    return _grid([
        {1: "Sample Inn", 10: "Date Range: Dec 24, 2026 - Dec 25, 2026"},
        {1: "50001", 10: "Report run date: Dec 25, 2026"},
        {10: "Report run time: 03:32:46"},
        {1: "Adjustments and Refunds Activity"},
        {2: "Adjustments"},
        {2: "Date", 3: "First Name", 4: "Adjusted Amount", 5: "Adjusted Tax", 6: "Transferred Charge", 7: "Transferred Tax"},
        {1: "1", 2: "2026-12-24", 3: "ALICE", 4: "-12.50", 5: "-1.50", 6: "0", 7: "0"},
        {2: "Totals", 4: "-12.50", 5: "-1.50", 6: "0", 7: "0"},
        {2: "Manager Charge Adjustments"},
        {2: "Date", 3: "Adjusted Amount", 4: "Adjusted Tax"},
        {2: "Totals", 3: "0", 4: "0"},
        {2: "Refunds"},
        {2: "Date", 3: "First Name", 4: "Amount"},
        {1: "1", 2: "2026-12-24", 3: "BOB", 4: "50"},
        {2: "Totals", 4: "50"},
        {2: "Manager Refund"},
        {2: "Date", 3: "Amount"},
        {2: "Totals"},
        {2: "Adjustment Summary"},
        {2: "Type", 3: "Name", 4: "Adjusted Amount"},
        {2: "Totals"},
        {2: "Refund Summary"},
        {2: "Type", 3: "Name", 4: "REFUND AMOUNT"},
        {1: "1", 2: "Payment Type", 3: "CREDIT CARD", 4: "50"},
        {1: "2", 2: "Reason Code", 3: "MANAGER", 4: "50"},
        {2: "Totals"},
        {1: "END OF REPORT"},
    ])


def test_parse_adjustment_activity_foots_and_handles_empty_sections() -> None:
    words = _sample_adjustment_activity_words()
    summary = parse_adjustment_activity(
        words, property_id="BW_TEST", business_date=date(2026, 12, 25)
    )
    assert summary == AdjustmentActivitySummary(
        business_date=date(2026, 12, 24),
        adjustment_count=1,
        adjustment_total=Decimal("-12.50"),
        refund_count=1,
        refund_total=Decimal("50"),
        row_count=2,
    )
    assert extract_adjustment_activity_business_date(words) == date(2026, 12, 24)

    empty_words = _grid([
        {1: "Sample Inn", 6: "Date Range: Dec 24, 2026 - Dec 25, 2026"},
        {1: "50001", 6: "Report run date: Dec 25, 2026"},
        {1: "Adjustments and Refunds Activity"},
        {2: "Adjustments"},
        {2: "Date", 3: "Adjusted Amount"},
        {2: "Totals"},
        {2: "Refunds"},
        {2: "Date", 3: "Amount"},
        {2: "Totals", 3: "0"},
        {1: "END OF REPORT"},
    ])
    empty_summary = parse_adjustment_activity(
        empty_words, property_id="BW_TEST", business_date=date(2026, 12, 24)
    )
    assert empty_summary == AdjustmentActivitySummary(
        business_date=date(2026, 12, 24),
        adjustment_count=0,
        adjustment_total=Decimal("0"),
        refund_count=0,
        refund_total=Decimal("0"),
        row_count=0,
    )
    assert extract_adjustment_activity_business_date(empty_words) == date(2026, 12, 24)


def test_parse_adjustment_activity_refuses_footing_mismatch() -> None:
    bad = _grid([
        {1: "Sample Inn", 6: "Date Range: Dec 24, 2026 - Dec 25, 2026"},
        {1: "50001", 6: "Report run date: Dec 25, 2026"},
        {1: "Adjustments and Refunds Activity"},
        {2: "Refunds"},
        {2: "Date", 3: "Amount"},
        {1: "1", 2: "2026-12-24", 3: "50"},
        {2: "Totals", 3: "51"},
        {1: "END OF REPORT"},
    ])
    with pytest.raises(ValueError, match="'Refunds' \\(Amount\\) does not foot"):
        parse_adjustment_activity(bad, property_id="BW_TEST", business_date=date(2026, 12, 24))


def test_inbox_preview_detects_hotelkey_xlsx() -> None:
    preview = build_safe_preview(101, (FIX / "All Payments.xlsx").read_bytes())
    assert preview["detected_format"] == "xlsx"
    assert preview["renderable"] is True
    assert preview["summary"]["detected_pms"] == "HOTELKEY"  # type: ignore[index]
    assert preview["summary"]["detected_report_type"] == "all_payments"  # type: ignore[index]
    assert preview["summary"]["detected_date"] == "2026-08-13"  # type: ignore[index]
