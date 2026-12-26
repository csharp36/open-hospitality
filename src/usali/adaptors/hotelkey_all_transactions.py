"""All Transactions: PII-free daily code-level StagedRecords aggregated from Summary All Sections.

HotelKey's All Transactions spreadsheet contains per-area detail sections
(``Reservations``, ``Groups``, ``House Accounts``, ``Settlement Payments``)
followed by ``Summary All Sections`` repeating every transaction in one table.
This adaptor:

1. Verifies ``Summary All Sections`` foots to its own ``Totals`` row to the exact
   penny (``Decimal``).
2. Cross-foots every present detail section against its own ``Totals`` row and
   verifies the sum of all present detail section totals equals ``Summary All
   Sections`` total to the exact penny.
3. Aggregates ``Summary All Sections`` by ``(business_date, code_key,
   transaction_type)``, qualifying card-processor ``S4CC`` rows with their card
   brand description (``S4CC:MASTER``, ``S4CC:VISA``, etc.).
4. Strips all guest and operator PII (names, room/folio/confirmation numbers,
   card last-4, usernames) so none ever enters ``pms_daily_financial_stage``.
"""

from collections.abc import Sequence
from datetime import date
from decimal import Decimal

from usali.adaptors.hotelkey import extract_business_date_start
from usali.adaptors.hotelkey_xlsx import (
    HkSection,
    amount,
    expect_title,
    require_columns,
    section,
    split_report,
)
from usali.adaptors.pdf import Word
from usali.schemas import StagedRecord

_REQUIRED_SUMMARY_COLUMNS = (
    "Date",
    "Transaction Code",
    "Transaction Description",
    "Transaction Type",
    "Amount",
)
_DETAIL_SECTIONS = (
    "Reservations",
    "Groups",
    "House Accounts",
    "Settlement Payments",
)


def _section_total_amount(sec: HkSection, column: str = "Amount") -> Decimal:
    if sec.total is None:
        raise ValueError(f"HotelKey All Transactions {sec.label!r} has no total row")
    if not sec.rows and sec.total.get(column, "") == "":
        return Decimal("0")
    return amount(sec, sec.total, column)


def _parse_row_date(
    sec: HkSection, row: dict[str, str], fallback: date | None
) -> date | None:
    text = row["Date"].strip()
    if not text:
        return fallback
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(
            f"HotelKey All Transactions {sec.label!r} has invalid Date: {text!r}"
        ) from exc


def parse_all_transactions(
    words: list[Word], *, property_id: str, business_date: date
) -> list[StagedRecord]:
    report = split_report(words)
    expect_title(report, "All Transactions")

    summary = section(report, "Summary All Sections")
    require_columns(summary, _REQUIRED_SUMMARY_COLUMNS)

    summary_detail_sum = sum(
        (amount(summary, row, "Amount") for row in summary.rows),
        Decimal("0"),
    )
    summary_total = _section_total_amount(summary, "Amount")
    if summary_detail_sum != summary_total:
        raise ValueError(
            f"HotelKey All Transactions 'Summary All Sections' does not foot: "
            f"rows sum to {summary_detail_sum}, total row says {summary_total}"
        )

    present_details = [
        sec for sec in report.sections if sec.label in _DETAIL_SECTIONS
    ]
    if present_details:
        detail_totals_sum = Decimal("0")
        for sec in present_details:
            require_columns(sec, ("Amount",))
            sec_rows_sum = sum(
                (amount(sec, row, "Amount") for row in sec.rows),
                Decimal("0"),
            )
            sec_total = _section_total_amount(sec, "Amount")
            if sec_rows_sum != sec_total:
                raise ValueError(
                    f"HotelKey All Transactions {sec.label!r} does not foot: "
                    f"rows sum to {sec_rows_sum}, total row says {sec_total}"
                )
            detail_totals_sum += sec_total
        if detail_totals_sum != summary_total:
            raise ValueError(
                f"HotelKey All Transactions detail sections disagree with "
                f"'Summary All Sections': detail totals sum to {detail_totals_sum}, "
                f"summary total says {summary_total}"
            )

    totals: dict[tuple[date, str, str], Decimal] = {}
    room_counts: dict[tuple[date, str, str], int] = {}
    descs: dict[tuple[date, str, str], str] = {}

    for row in summary.rows:
        row_date = _parse_row_date(summary, row, fallback=business_date)
        assert row_date is not None
        raw_code = row["Transaction Code"].strip().upper()
        if not raw_code:
            raise ValueError(
                "HotelKey All Transactions 'Summary All Sections' row has blank Transaction Code"
            )
        raw_desc = row["Transaction Description"].strip()
        trx_type = row["Transaction Type"].strip().upper()
        category = row.get("Charge Type Category", "").strip()

        if raw_code == "S4CC" and raw_desc:
            code_key = f"S4CC:{raw_desc.upper()}"
        else:
            code_key = raw_code

        desc = f"{raw_desc or raw_code} ({trx_type})"
        if category:
            desc = f"{desc} [{category}]"

        key = (row_date, code_key, trx_type)
        totals[key] = totals.get(key, Decimal("0")) + amount(summary, row, "Amount")
        descs.setdefault(key, desc)

        qty = 0
        if code_key == "RR" and trx_type == "CHARGE":
            qty_text = row.get("Quantity", "").strip()
            if qty_text:
                try:
                    qty_val = int(qty_text)
                except ValueError:
                    qty_val = 0
                if qty_val > 0:
                    qty = qty_val
        room_counts[key] = room_counts.get(key, 0) + qty

    return [
        StagedRecord(
            property_id=property_id,
            pms_source="HOTELKEY",
            report_type="all_transactions",
            business_date=row_date,
            pms_trx_code=code_key,
            pms_trx_desc=descs[(row_date, code_key, trx_type)],
            raw_amount=totals[(row_date, code_key, trx_type)],
            room_count=room_counts[(row_date, code_key, trx_type)],
            section=trx_type,
        )
        for row_date, code_key, trx_type in sorted(totals)
    ]


def extract_all_transactions_dates(
    records: Sequence[StagedRecord], fallback: date
) -> list[date]:
    dates = sorted({r.business_date for r in records})
    return dates or [fallback]


def extract_all_transactions_business_date(words: list[Word]) -> date:
    report = split_report(words)
    expect_title(report, "All Transactions")
    summary = section(report, "Summary All Sections")
    require_columns(summary, ("Date",))
    dates: list[date] = []
    for row in summary.rows:
        parsed = _parse_row_date(summary, row, fallback=None)
        if parsed is not None:
            dates.append(parsed)
    if dates:
        return max(dates)
    return extract_business_date_start(words)
