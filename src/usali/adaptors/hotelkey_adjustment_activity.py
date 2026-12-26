"""Adjustments and Refunds Activity: audit-only summary parser with zero PII.

Validates that every present detail section (``Adjustments``,
``Manager Charge Adjustments``, ``Refunds``, ``Manager Refund``) foots to its
``Totals`` row to the exact penny (``Decimal``) and returns aggregate counts
and totals without staging duplicate financial rows or carrying guest PII.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from usali.adaptors.hotelkey import extract_business_date_start
from usali.adaptors.hotelkey_xlsx import (
    HkSection,
    amount,
    expect_title,
    require_columns,
    split_report,
)
from usali.adaptors.pdf import Word

_ADJUSTMENT_SECTIONS: dict[str, tuple[str, tuple[str, ...]]] = {
    "Adjustments": (
        "Adjusted Amount",
        ("Adjusted Tax", "Transferred Charge", "Transferred Tax"),
    ),
    "Manager Charge Adjustments": (
        "Adjusted Amount",
        ("Adjusted Tax",),
    ),
}
_REFUND_SECTIONS: dict[str, tuple[str, tuple[str, ...]]] = {
    "Refunds": ("Amount", ()),
    "Manager Refund": ("Amount", ()),
}


@dataclass(frozen=True)
class AdjustmentActivitySummary:
    business_date: date
    adjustment_count: int
    adjustment_total: Decimal
    refund_count: int
    refund_total: Decimal
    row_count: int


def _section_total_amount(sec: HkSection, column: str) -> Decimal:
    if sec.total is None:
        raise ValueError(
            f"HotelKey Adjustments and Refunds Activity {sec.label!r} has no total row"
        )
    if not sec.rows and sec.total.get(column, "") == "":
        return Decimal("0")
    return amount(sec, sec.total, column)


def _foot_detail_section(
    sec: HkSection,
    primary_col: str,
    extra_cols: tuple[str, ...],
) -> tuple[Decimal, list[date]]:
    require_columns(sec, ("Date", primary_col))
    if sec.total is None:
        raise ValueError(
            f"HotelKey Adjustments and Refunds Activity {sec.label!r} has no total row"
        )

    primary_sum = sum(
        (amount(sec, row, primary_col) for row in sec.rows),
        Decimal("0"),
    )
    primary_total = _section_total_amount(sec, primary_col)
    if primary_sum != primary_total:
        raise ValueError(
            f"HotelKey Adjustments and Refunds Activity {sec.label!r} "
            f"({primary_col}) does not foot: rows sum to {primary_sum}, "
            f"total row says {primary_total}"
        )

    for extra_col in extra_cols:
        if extra_col not in sec.header:
            continue
        has_row_value = any(row.get(extra_col, "") != "" for row in sec.rows)
        has_total_value = sec.total.get(extra_col, "") != ""
        if not has_row_value and not has_total_value:
            continue
        extra_sum = sum(
            (
                amount(sec, row, extra_col)
                if row.get(extra_col, "") != ""
                else Decimal("0")
                for row in sec.rows
            ),
            Decimal("0"),
        )
        extra_total = _section_total_amount(sec, extra_col)
        if extra_sum != extra_total:
            raise ValueError(
                f"HotelKey Adjustments and Refunds Activity {sec.label!r} "
                f"({extra_col}) does not foot: rows sum to {extra_sum}, "
                f"total row says {extra_total}"
            )

    dates: list[date] = []
    for row in sec.rows:
        date_text = row["Date"].strip()
        if not date_text:
            continue
        try:
            dates.append(date.fromisoformat(date_text))
        except ValueError as exc:
            raise ValueError(
                f"HotelKey Adjustments and Refunds Activity {sec.label!r} "
                f"has invalid Date: {date_text!r}"
            ) from exc

    return primary_sum, dates


def parse_adjustment_activity(
    words: list[Word], *, property_id: str, business_date: date
) -> AdjustmentActivitySummary:
    _ = property_id
    report = split_report(words)
    expect_title(report, "Adjustments and Refunds Activity")

    adjustment_count = 0
    adjustment_total = Decimal("0")
    refund_count = 0
    refund_total = Decimal("0")
    row_dates: list[date] = []
    found_detail = False

    for sec in report.sections:
        if sec.label in _ADJUSTMENT_SECTIONS:
            found_detail = True
            primary_col, extra_cols = _ADJUSTMENT_SECTIONS[sec.label]
            sec_sum, dates = _foot_detail_section(sec, primary_col, extra_cols)
            adjustment_count += len(sec.rows)
            adjustment_total += sec_sum
            row_dates.extend(dates)
        elif sec.label in _REFUND_SECTIONS:
            found_detail = True
            primary_col, extra_cols = _REFUND_SECTIONS[sec.label]
            sec_sum, dates = _foot_detail_section(sec, primary_col, extra_cols)
            refund_count += len(sec.rows)
            refund_total += sec_sum
            row_dates.extend(dates)

    if not found_detail:
        raise ValueError(
            "HotelKey 'Adjustments and Refunds Activity' has no detail sections"
        )

    resolved_date = max(row_dates) if row_dates else business_date
    return AdjustmentActivitySummary(
        business_date=resolved_date,
        adjustment_count=adjustment_count,
        adjustment_total=adjustment_total,
        refund_count=refund_count,
        refund_total=refund_total,
        row_count=adjustment_count + refund_count,
    )


def extract_adjustment_activity_business_date(words: list[Word]) -> date:
    return parse_adjustment_activity(
        words,
        property_id="_",
        business_date=extract_business_date_start(words),
    ).business_date
