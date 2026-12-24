"""OPERA Oracle Reports 12.2 XML parser for `<STAT_DMY_SEG>`.

In Oracle OPERA's `stat_dmy_seg` export:
- `<G_GRP1>` represents each market code (`PARENT_MARKET_CODE`, e.g. `D`, `G`,
  `J`, `P`, `Z`, with `MARKET_GROUP_DESCRIPTION` like `"Discount - D"`) and
  carries pre-aggregated `PM_*` totals across DAY/MONTH/YEAR that reconcile
  exactly with the root `S_*` grand totals and match `mapping/segments.yaml`
  1-to-1 (identical to the PDF sibling `usali.adaptors.opera_market_stats`).
- `<G_GRP2>` holds optional rate-code sub-detail (`GRP2_CODE`, `ROOMS_DAY`, ...)
  under each market code. When a `<G_GRP1>` element omits `PM_*` summary fields
  (e.g. a simplified XML export carrying only `<G_GRP2>` rows), this parser
  falls back cleanly to `<G_GRP2>` (using `<GRP2_CODE>`, or `<PARENT_MARKET_CODE>`
  when `<GRP2_CODE>` is blank or `{NULL}`).
"""

import xml.etree.ElementTree as ET
from datetime import date
from decimal import Decimal, InvalidOperation

from usali.schemas import SegmentRecord

# (measure, period_label, xml_tag) on <G_GRP1>
_GRP1_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("ROOMS", "DAY", "PM_DAY_ROOM"),
    ("ROOMS", "MONTH", "PM_MONTH_ROOM"),
    ("ROOMS", "YEAR", "PM_YEAR_ROOM"),
    ("ROOM_REVENUE", "DAY", "PM_DAY_CREV"),
    ("ROOM_REVENUE", "MONTH", "PM_MONTH_CREV"),
    ("ROOM_REVENUE", "YEAR", "PM_YEAR_CREV"),
    ("ADR", "DAY", "PM_DAY_ARR"),
    ("ADR", "MONTH", "PM_MONTH_ARR"),
    ("ADR", "YEAR", "PM_YEAR_ARR"),
    ("OCC_PCT", "DAY", "PM_DAY_PER_OCC"),
    ("OCC_PCT", "MONTH", "PM_MTD_PER_OCC"),
    ("OCC_PCT", "YEAR", "PM_YTD_PER_OCC"),
    ("PERSONS", "DAY", "PM_DAY_PERSON"),
    ("PERSONS", "MONTH", "PM_MONTH_PERSON"),
    ("PERSONS", "YEAR", "PM_YEAR_PRS"),
)

# Fallback (measure, period_label, xml_tag) on <G_GRP2> when <G_GRP1> has no PM_* tags
_GRP2_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("ROOMS", "DAY", "ROOMS_DAY"),
    ("ROOMS", "MONTH", "ROOMS_MTD"),
    ("ROOMS", "YEAR", "ROOMS_YTD"),
    ("ROOM_REVENUE", "DAY", "ROOM_REV_DAY"),
    ("ROOM_REVENUE", "MONTH", "ROOM_REV_MTD"),
    ("ROOM_REVENUE", "YEAR", "ROOM_REV_YTD"),
    ("ADR", "DAY", "ADR_DAY"),
    ("ADR", "MONTH", "ADR_MTD"),
    ("ADR", "YEAR", "ADR_YTD"),
    ("OCC_PCT", "DAY", "PER_OCC_DAY"),
    ("OCC_PCT", "MONTH", "PER_OCC_MTD"),
    ("OCC_PCT", "YEAR", "PER_OCC_YTD"),
    ("PERSONS", "DAY", "GUEST_DAY"),
    ("PERSONS", "MONTH", "GUEST_MTD"),
    ("PERSONS", "YEAR", "GUEST_YTD"),
)

# Root grand-total (measure, period_label, xml_tag) -> segment_code="TOTAL"
_ROOT_TOTAL_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("ROOMS", "DAY", "S_DAY_ROOMS"),
    ("ROOMS", "MONTH", "S_MONTH_RMS"),
    ("ROOMS", "YEAR", "S_YEAR_RMS"),
    ("ROOM_REVENUE", "DAY", "S_DAY_CREV"),
    ("ROOM_REVENUE", "MONTH", "S_MONTH_CREV"),
    ("ROOM_REVENUE", "YEAR", "S_YEAR_CREV"),
    ("ADR", "DAY", "S_DAY_ARR"),
    ("ADR", "MONTH", "S_MONTH_ARR"),
    ("ADR", "YEAR", "S_YEAR_ARR"),
    ("OCC_PCT", "DAY", "S_DAY_PER_OCC"),
    ("OCC_PCT", "MONTH", "S_MTD_PER_OCC"),
    ("OCC_PCT", "YEAR", "S_YTD_PER_OCC"),
    ("PERSONS", "DAY", "S_DAY_PERSONS"),
    ("PERSONS", "MONTH", "S_MONTH_PRS"),
    ("PERSONS", "YEAR", "S_YEAR_PRS"),
)


def _parse_decimal(raw: str, *, field_name: str) -> Decimal:
    cleaned = raw.strip().replace(",", "").rstrip("%")
    if not cleaned:
        return Decimal("0")
    try:
        return Decimal(cleaned)
    except InvalidOperation as exc:
        raise ValueError(f"unparseable decimal in {field_name}: {raw!r}") from exc


def _emit_fields(
    el: ET.Element,
    fields: tuple[tuple[str, str, str], ...],
    *,
    property_id: str,
    business_date: date,
    segment_code: str,
    segment_desc: str | None,
) -> list[SegmentRecord]:
    out: list[SegmentRecord] = []
    for measure, period, tag in fields:
        child = el.find(tag)
        if child is None:
            continue
        text = (child.text or "").strip()
        if not text:
            continue
        out.append(
            SegmentRecord(
                property_id=property_id,
                pms_source="OPERA",
                report_type="market_stats",
                business_date=business_date,
                segment_code=segment_code,
                segment_desc=segment_desc,
                measure=measure,
                period_label=period,
                value=_parse_decimal(text, field_name=tag),
            )
        )
    return out


def parse_market_stats_xml(
    root: ET.Element, *, property_id: str, business_date: date
) -> list[SegmentRecord]:
    """Parse `<STAT_DMY_SEG>` XML into canonical `SegmentRecord` rows."""
    records: list[SegmentRecord] = []

    for g1 in root.findall(".//G_GRP1"):
        parent_code = (
            (g1.findtext("PARENT_MARKET_CODE") or "").strip()
            or (g1.findtext("GRP1_CODE_DESC") or "").strip()
        )
        parent_desc = (
            (g1.findtext("MARKET_GROUP_DESCRIPTION") or "").strip()
            or (g1.findtext("GRP1_CODE_DESC") or "").strip()
            or None
        )

        has_pm_totals = any(g1.find(tag) is not None for _, _, tag in _GRP1_FIELDS)
        if has_pm_totals and parent_code:
            records.extend(
                _emit_fields(
                    g1,
                    _GRP1_FIELDS,
                    property_id=property_id,
                    business_date=business_date,
                    segment_code=parent_code,
                    segment_desc=parent_desc,
                )
            )
            continue

        # Fallback: no PM_* rollups on <G_GRP1>; emit directly from <G_GRP2>.
        for g2 in g1.findall(".//G_GRP2"):
            raw_code = (g2.findtext("GRP2_CODE") or "").strip()
            code = parent_code if (not raw_code or raw_code.upper() == "{NULL}") else raw_code
            if not code:
                continue
            desc = (
                (g2.findtext("DESCRIPTION") or "").strip()
                or (g2.findtext("SUB_GRP_CODE_DESC") or "").strip()
                or parent_desc
            )
            records.extend(
                _emit_fields(
                    g2,
                    _GRP2_FIELDS,
                    property_id=property_id,
                    business_date=business_date,
                    segment_code=code,
                    segment_desc=desc,
                )
            )

    records.extend(
        _emit_fields(
            root,
            _ROOT_TOTAL_FIELDS,
            property_id=property_id,
            business_date=business_date,
            segment_code="TOTAL",
            segment_desc=None,
        )
    )
    return records
