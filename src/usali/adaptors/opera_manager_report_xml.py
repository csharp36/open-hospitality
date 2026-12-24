"""OPERA Oracle Reports 12.2 XML parser for `<MANAGER_REPORT>`.

Handles both Oracle Reports prior-year encodings observed across OPERA exports:
1. Single `<G_LAST_YEAR_01>` (`LAST_YEAR_01=0`) with six `<G_HEADING_1_ORDER>`
   columns spanning two calendar years in `<HEADING_1>` (e.g. `2026` orders 1-3
   and `2025` orders 101-103).
2. Separate `<G_LAST_YEAR_01>` blocks where `<LAST_YEAR_01>` is `"0"` (current
   year) and `"1"` (prior year).

Preserves exact `<DESCRIPTION>` labels (e.g. `"% Rooms Occupied"`, `"ADR"`,
`"Revenue per Available Room minus OOO"`) so `mapping/statistics.yaml` promotes
them identically to the PDF sibling `usali.adaptors.opera_manager_flash`.
"""

import xml.etree.ElementTree as ET
from datetime import date
from decimal import Decimal, InvalidOperation

from usali.schemas import StatisticRecord

_VALID_PERIODS = frozenset({"DAY", "MONTH", "YEAR"})


def extract_resort_code(root: ET.Element) -> str | None:
    """Return the first non-empty `<RESORT>` text in `root`, or `None`."""
    for el in root.findall(".//RESORT"):
        text = (el.text or "").strip()
        if text:
            return text
    return None


def _parse_stat_decimal(raw: str) -> Decimal | None:
    cleaned = raw.strip().replace(",", "").replace("$", "").replace("%", "")
    if not cleaned:
        return None
    if cleaned.startswith("(") and cleaned.endswith(")"):
        cleaned = "-" + cleaned[1:-1].strip()
    try:
        return Decimal(cleaned)
    except InvalidOperation as exc:
        raise ValueError(f"unparseable OPERA manager report amount: {raw!r}") from exc


def _collect_heading_years(root: ET.Element) -> set[int]:
    years: set[int] = set()
    for h in root.findall(".//G_HEADING_1_ORDER/HEADING_1"):
        text = (h.text or "").strip()
        if len(text) == 4 and text.isdigit():
            years.add(int(text))
    return years


def _is_prior_heading(
    heading: ET.Element, *, block_is_prior: bool, current_year: int | None
) -> bool:
    if block_is_prior:
        return True
    h1 = (heading.findtext("HEADING_1") or "").strip()
    if current_year is not None and len(h1) == 4 and h1.isdigit():
        return int(h1) < current_year
    order_text = (heading.findtext("HEADING_1_ORDER") or "").strip()
    if order_text.isdigit():
        return int(order_text) >= 100
    return False


def parse_manager_report_xml(
    root: ET.Element, *, property_id: str, business_date: date
) -> list[StatisticRecord]:
    """Parse `<MANAGER_REPORT>` XML into canonical `StatisticRecord` rows."""
    years = _collect_heading_years(root)
    current_year = max(years) if len(years) >= 2 else None

    ly_blocks = root.findall(".//G_LAST_YEAR_01")
    blocks: list[tuple[ET.Element, bool]]
    if ly_blocks:
        blocks = [
            (block, (block.findtext("LAST_YEAR_01") or "").strip() == "1")
            for block in ly_blocks
        ]
    else:
        blocks = [(root, False)]

    records: list[StatisticRecord] = []
    for block, block_is_prior in blocks:
        for mv in block.findall(".//G_MASTER_VALUE"):
            desc = (mv.findtext("DESCRIPTION") or "").strip()
            sub_grp = (mv.findtext("SUB_GRP_1") or "").strip()
            label = desc or sub_grp
            if not label:
                continue

            for heading in mv.findall(".//G_HEADING_1_ORDER"):
                period = (heading.findtext("HEADING_2") or "").strip().upper()
                if period not in _VALID_PERIODS:
                    continue

                raw_val = (heading.findtext(".//FORMATTED_AMOUNT") or "").strip()
                if not raw_val:
                    raw_val = (heading.findtext(".//SUM_AMOUNT") or "").strip()
                value = _parse_stat_decimal(raw_val)
                if value is None:
                    # Blank spacer rows (empty DESCRIPTION + empty amounts) and
                    # sparse forecast rows (e.g. tomorrow-only metrics) drop cleanly.
                    continue

                is_prior = _is_prior_heading(
                    heading, block_is_prior=block_is_prior, current_year=current_year
                )
                records.append(
                    StatisticRecord(
                        property_id=property_id,
                        pms_source="OPERA",
                        report_type="manager_flash",
                        business_date=business_date,
                        metric_label=label,
                        period_label=period,
                        is_prior_year=is_prior,
                        value=value,
                    )
                )
    return records
