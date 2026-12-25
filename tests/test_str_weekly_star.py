"""Unit and integration tests for Track 1 of OH-13:
- STR Weekly STAR `.xlsx` detector & exact-Decimal parser (`usali.adaptors.str_weekly_star`)
- Vendor registry entry `("STR", "xlsx")` (`usali.adaptors.registry`)
- Safe Preview enrichment for Weekly STAR workbooks (`usali.inbox_preview`)
- OPERA `stat_dmy_seg` XML parsing & strict promotion with codes `A`, `C`, `R` (`mapping/segments.yaml`)

All fixtures are 100% synthetic/anonymized data shaped to match official STR Weekly STAR
multi-tab workbooks and Oracle Reports 12.2 OPERA XML exports.
"""

from __future__ import annotations

import dataclasses
import io
from datetime import date
from decimal import Decimal
from pathlib import Path

import openpyxl
from openpyxl.worksheet.worksheet import Worksheet
import pytest
import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from usali.adaptors import registry, xml_safe
from usali.adaptors.opera_market_stats_xml import parse_market_stats_xml
from usali.adaptors.str_weekly_star import (
    ParsedStrWorkbook,
    StrFactRecord,
    StrParseError,
    StrWorkbookMetadata,
    is_weekly_star_xlsx,
    parse_weekly_star_xlsx,
)
from usali.inbox_preview import build_safe_preview
from usali.ingestion import process_document_bytes
from usali.mapping.loader import load_mappings
from usali.mapping.property_registry import ensure_default_org
from usali.mapping.schedules import seed_schedules
from usali.models import Property, UsaliSegmentFact

# ---------------------------------------------------------------------------
# Synthetic Weekly STAR `.xlsx` builder
# ---------------------------------------------------------------------------


def _write_summary_sheet(
    ws: Worksheet,
    *,
    tab_title: str,
    date_range_label: str,
    occ_my_days: list[float],
    occ_my_total: float,
    occ_comp_days: list[float],
    occ_comp_total: float,
    adr_my_days: list[float],
    adr_my_total: float,
    adr_comp_days: list[float],
    adr_comp_total: float,
    revpar_my_days: list[float],
    revpar_my_total: float,
    revpar_comp_days: list[float],
    revpar_comp_total: float,
    duplicate_occ_block: bool = False,
) -> None:
    ws.cell(row=1, column=2, value=tab_title)
    ws.cell(row=1, column=23, value="Currency USD")
    ws.cell(row=2, column=2, value=date_range_label)

    day_names = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Total"]
    # Real STR column offsets (1-indexed for openpyxl): col 5, 8, 11, 14, 17, 20, 23, 26
    val_cols = [5, 8, 11, 14, 17, 20, 23, 26]

    sections = [
        (
            "Occupancy",
            "Index (MPI)",
            occ_my_days + [occ_my_total],
            [12.5, 8.0, -5.0, 0.0, 4.2, 10.0, 15.0, 6.25],
            occ_comp_days + [occ_comp_total],
            [3.0, 1.5, -2.0, 0.5, 1.0, 2.0, 4.0, 1.8],
            ["2 of 6", "3 of 6", "2 of 6", "1 of 6", "2 of 6", "2 of 6", "1 of 6", "2 of 6"],
        ),
        (
            "ADR",
            "Index (ARI)",
            adr_my_days + [adr_my_total],
            [-2.5, 1.0, 3.0, 2.5, 4.0, 5.5, 6.0, 2.75],
            adr_comp_days + [adr_comp_total],
            [1.0, 1.2, 1.5, 1.0, 2.0, 2.5, 3.0, 1.75],
            ["4 of 6", "3 of 6", "3 of 6", "4 of 6", "3 of 6", "2 of 6", "2 of 6", "3 of 6"],
        ),
        (
            "RevPAR",
            "Index (RGI)",
            revpar_my_days + [revpar_my_total],
            [9.7, 9.1, -2.2, 2.5, 8.4, 16.0, 21.9, 9.17],
            revpar_comp_days + [revpar_comp_total],
            [4.0, 2.7, -0.5, 1.5, 3.0, 4.6, 7.1, 3.58],
            ["3 of 6", "3 of 6", "2 of 6", "2 of 6", "2 of 6", "2 of 6", "1 of 6", "2 of 6"],
        ),
    ]
    if duplicate_occ_block:
        sections.append(sections[0])

    row_cursor = 3
    for metric_name, idx_label, my_vals, my_chgs, comp_vals, comp_chgs, ranks in sections:
        ws.cell(row=row_cursor, column=2, value=metric_name)
        for dname, vcol in zip(day_names, val_cols, strict=True):
            ws.cell(row=row_cursor, column=vcol, value=dname)
            ws.cell(row=row_cursor + 1, column=vcol + 1, value="% Chg")
        row_cursor += 2

        # Segment: Total (full My Property, Comp Set, Index, Rank)
        ws.cell(row=row_cursor, column=2, value="Total")
        ws.cell(row=row_cursor, column=4, value="My Property")
        ws.cell(row=row_cursor + 1, column=4, value="Comp Set")
        ws.cell(row=row_cursor + 2, column=4, value=idx_label)
        ws.cell(row=row_cursor + 3, column=4, value="Rank")
        for idx_c, vcol in enumerate(val_cols):
            mv = my_vals[idx_c]
            cv = comp_vals[idx_c]
            idx_v = (mv / cv) * 100.0 if cv else 0.0
            ws.cell(row=row_cursor, column=vcol, value=mv)
            ws.cell(row=row_cursor, column=vcol + 1, value=my_chgs[idx_c])
            ws.cell(row=row_cursor + 1, column=vcol, value=cv)
            ws.cell(row=row_cursor + 1, column=vcol + 1, value=comp_chgs[idx_c])
            ws.cell(row=row_cursor + 2, column=vcol, value=idx_v)
            ws.cell(row=row_cursor + 2, column=vcol + 1, value=my_chgs[idx_c] - comp_chgs[idx_c])
            ws.cell(row=row_cursor + 3, column=vcol, value=ranks[idx_c])
            ws.cell(row=row_cursor + 3, column=vcol + 1, value="1 of 6")
        row_cursor += 5

        # Segment: Transient (My Property populated, Comp Set / Index / Rank blank — real STR pattern)
        ws.cell(row=row_cursor, column=2, value="Transient")
        ws.cell(row=row_cursor, column=4, value="My Property")
        ws.cell(row=row_cursor + 1, column=4, value="Comp Set")
        ws.cell(row=row_cursor + 2, column=4, value="Index")
        ws.cell(row=row_cursor + 3, column=4, value="Rank")
        for idx_c, vcol in enumerate(val_cols):
            ws.cell(row=row_cursor, column=vcol, value=my_vals[idx_c])
            ws.cell(row=row_cursor, column=vcol + 1, value=my_chgs[idx_c])
        row_cursor += 5

        # Segment: Group (zeros for My Property, blank Comp Set)
        ws.cell(row=row_cursor, column=2, value="Group")
        ws.cell(row=row_cursor, column=4, value="My Property")
        ws.cell(row=row_cursor + 1, column=4, value="Comp Set")
        ws.cell(row=row_cursor + 2, column=4, value="Index")
        ws.cell(row=row_cursor + 3, column=4, value="Rank")
        for vcol in val_cols:
            ws.cell(row=row_cursor, column=vcol, value=0)
            ws.cell(row=row_cursor, column=vcol + 1, value=0)
        row_cursor += 5

        # Segment: Contract (zeros for My Property, blank Comp Set)
        ws.cell(row=row_cursor, column=2, value="Contract")
        ws.cell(row=row_cursor, column=4, value="My Property")
        ws.cell(row=row_cursor + 1, column=4, value="Comp Set")
        ws.cell(row=row_cursor + 2, column=4, value="Index")
        ws.cell(row=row_cursor + 3, column=4, value="Rank")
        for vcol in val_cols:
            ws.cell(row=row_cursor, column=vcol, value=0)
            ws.cell(row=row_cursor, column=vcol + 1, value=0)
        row_cursor += 5


def _build_synthetic_star_xlsx(
    *,
    str_id: str = "99001",
    chain_id: str = "88002",
    property_name: str = "Synthetic Harbor Inn",
    week_label: str = "April 12, 2026 - April 18, 2026",
    range_28d_label: str = "March 22, 2026 - April 18, 2026",
    currency_toc: str = "Currency: U.S. Dollar / Competitive Set Data Excludes Subject Property",
    include_toc: bool = True,
    include_28d: bool = True,
    daily_month_headers: list[tuple[int, str]] | None = None,
    daily_day_numbers: list[int] | None = None,
    daily_occ_my: list[float | None] | None = None,
    duplicate_occ_block: bool = False,
) -> bytes:
    wb = openpyxl.Workbook()
    first = wb.active
    assert first is not None

    if include_toc:
        ws_toc = first
        ws_toc.title = "Table of Contents"
        ws_toc.cell(row=2, column=2, value=f"STR ID {str_id} / Created April 29, 2026 / Live Data")
        ws_toc.cell(row=3, column=2, value=f"Weekly STAR Report : {property_name}")
        ws_toc.cell(row=4, column=2, value=f"For the Week of: {week_label}")
        ws_toc.cell(row=5, column=2, value=currency_toc)
        ws_summary = wb.create_sheet("SummaryComb")
    else:
        ws_summary = first
        ws_summary.title = "SummaryComb"

    _write_summary_sheet(
        ws_summary,
        tab_title="Tab 2 - Combined Summary - My Hotel vs. Comp Set - Performance Set",
        date_range_label=week_label,
        occ_my_days=[0.6842105, 0.7017544, 0.8947368, 1.0, 0.75, 0.82, 0.85],
        occ_my_total=0.7794486,
        occ_comp_days=[0.5726872, 0.7268722, 0.7224670, 0.80, 0.70, 0.75, 0.78],
        occ_comp_total=0.6991820,
        adr_my_days=[106.07333, 109.656, 101.8175, 110.0, 105.0, 115.0, 120.0],
        adr_my_total=104.9820,
        adr_comp_days=[106.45969, 112.9078, 118.7727, 115.0, 110.0, 118.0, 122.0],
        adr_comp_total=112.8250,
        revpar_my_days=[72.57649, 76.95158, 91.1000, 110.0, 78.75, 94.30, 102.0],
        revpar_my_total=81.8281,
        revpar_comp_days=[60.9681, 82.0695, 85.8093, 92.0, 77.0, 88.50, 95.16],
        revpar_comp_total=78.8853,
        duplicate_occ_block=duplicate_occ_block,
    )

    if include_28d:
        ws_28 = wb.create_sheet("SummaryComb 28Day")
        _write_summary_sheet(
            ws_28,
            tab_title="Tab 3 - 28 Day Combined Summary - My Hotel vs. Comp Set - Performance Set",
            date_range_label=range_28d_label,
            occ_my_days=[0.71, 0.74, 0.88, 0.92, 0.80, 0.85, 0.87],
            occ_my_total=0.8243,
            occ_comp_days=[0.65, 0.70, 0.78, 0.81, 0.76, 0.80, 0.82],
            occ_comp_total=0.7600,
            adr_my_days=[108.0, 110.0, 105.0, 112.0, 109.0, 118.0, 122.0],
            adr_my_total=112.0000,
            adr_comp_days=[110.0, 114.0, 115.0, 118.0, 115.0, 120.0, 124.0],
            adr_comp_total=116.5000,
            revpar_my_days=[76.68, 81.40, 92.40, 103.04, 87.20, 100.30, 106.14],
            revpar_my_total=92.3216,
            revpar_comp_days=[71.50, 79.80, 89.70, 95.58, 87.40, 96.00, 101.68],
            revpar_comp_total=88.5400,
        )

    ws_glance = wb.create_sheet("Glance")
    ws_glance.cell(row=1, column=2, value="Tab 4 - Weekly Performance at a Glance")
    ws_glance.cell(
        row=2,
        column=2,
        value=f"{property_name}        100 Harbor Way        Test City, CA 90001",
    )
    ws_glance.cell(row=2, column=28, value="Currency USD - U.S. Dollar")
    ws_glance.cell(row=3, column=2, value=f"STR ID: {str_id}        ChainID: {chain_id}")
    ws_glance.cell(row=4, column=2, value=f"For the Week of: {week_label}")

    ws_daily = wb.create_sheet("Daily by Month")
    ws_daily.cell(row=1, column=2, value="Tab 5 - Daily Data for the Month - Performance Set")
    ws_daily.cell(row=1, column=37, value="Currency USD - U.S. Dollar")
    ws_daily.cell(row=2, column=2, value=f"{property_name}        100 Harbor Way")
    ws_daily.cell(row=3, column=2, value=f"STR ID: {str_id}        ChainID: {chain_id}")
    ws_daily.cell(row=4, column=2, value=f"For the Week of: {week_label}")
    # Include stale template date in row 6 (mirrors real STR workbooks) to prove parser ignores it
    ws_daily.cell(row=6, column=2, value="November 15, 2020 - November 21, 2020")

    month_hdrs = daily_month_headers if daily_month_headers is not None else [(3, "Apr")]
    day_nums = daily_day_numbers if daily_day_numbers is not None else [1, 2, 3, 4]
    occ_vals: list[float | None] = (
        daily_occ_my if daily_occ_my is not None else [84.2105, 1.25, 100.0, None]
    )

    summary_start_col = 3 + len(day_nums) + 1
    daily_blocks = [
        ("Occupancy (%)", "Index (MPI)", occ_vals, 75.0, 12.5, 4.0),
        ("ADR", "Index (ARI)", [112.5 if v is not None else None for v in occ_vals], 115.0, -3.2, 1.5),
        ("RevPAR", "Index (RGI)", [94.74 if v is not None else None for v in occ_vals], 86.25, 8.9, 5.5),
    ]
    r = 24
    for metric_hdr, idx_lbl, my_series, comp_val, my_chg, comp_chg in daily_blocks:
        ws_daily.cell(row=r, column=2, value=metric_hdr)
        for mcol, mname in month_hdrs:
            ws_daily.cell(row=r, column=mcol, value=mname)
        ws_daily.cell(row=r, column=summary_start_col, value="Run")
        ws_daily.cell(row=r, column=summary_start_col + 1, value="MTD")
        ws_daily.cell(row=r, column=summary_start_col + 2, value="MTD")

        for offset, dnum in enumerate(day_nums):
            ws_daily.cell(row=r + 1, column=3 + offset, value=dnum)
        ws_daily.cell(row=r + 1, column=summary_start_col, value="MTD")
        ws_daily.cell(row=r + 1, column=summary_start_col + 1, value="WD")
        ws_daily.cell(row=r + 1, column=summary_start_col + 2, value="WE")

        ws_daily.cell(row=r + 2, column=2, value="My Property")
        ws_daily.cell(row=r + 3, column=2, value="Comp Set")
        ws_daily.cell(row=r + 4, column=2, value=idx_lbl)
        ws_daily.cell(row=r + 6, column=2, value="     % Chg")
        ws_daily.cell(row=r + 7, column=2, value="My Property")
        ws_daily.cell(row=r + 8, column=2, value="Comp Set")
        ws_daily.cell(row=r + 9, column=2, value=idx_lbl)

        for offset, mv in enumerate(my_series):
            col = 3 + offset
            if mv is None:
                continue
            ws_daily.cell(row=r + 2, column=col, value=mv)
            ws_daily.cell(row=r + 3, column=col, value=comp_val)
            ws_daily.cell(row=r + 4, column=col, value=(mv / comp_val) * 100.0)
            ws_daily.cell(row=r + 7, column=col, value=my_chg)
            ws_daily.cell(row=r + 8, column=col, value=comp_chg)
            ws_daily.cell(row=r + 9, column=col, value=my_chg - comp_chg)

        # Populate Run MTD / MTD WD / MTD WE summary columns (MUST be skipped!)
        for scol in (summary_start_col, summary_start_col + 1, summary_start_col + 2):
            ws_daily.cell(row=r + 2, column=scol, value=999.99)
            ws_daily.cell(row=r + 3, column=scol, value=888.88)
            ws_daily.cell(row=r + 4, column=scol, value=112.50)

        r += 12

    ws_daily.cell(row=r + 1, column=2, value="Exchange Rate*")
    ws_daily.cell(row=r + 2, column=3, value=100)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _build_non_star_xlsx() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Report"
    ws.append(["Date", "Transaction Code", "Amount"])
    ws.append(["2026-04-12", "1000", 250.00])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 1. Registry tests
# ---------------------------------------------------------------------------


def test_vendor_registry_registers_str_weekly_star() -> None:
    assert registry.VENDOR_FORMAT_REGISTRY[("STR", "xlsx")] == ("weekly_star",)
    assert registry.supported_formats_for("STR") == frozenset({"xlsx"})
    assert registry.is_format_supported("str", "XLSX") is True
    assert registry.is_format_supported("STR", "pdf") is False
    assert registry.supported_reports_for("STR", "xlsx") == ("weekly_star",)


# ---------------------------------------------------------------------------
# 2. Detection (`is_weekly_star_xlsx`) tests
# ---------------------------------------------------------------------------


def test_is_weekly_star_xlsx_positive_and_negative() -> None:
    star_bytes = _build_synthetic_star_xlsx()
    assert is_weekly_star_xlsx(star_bytes) is True

    # Without Table of Contents (Glance + SummaryComb + Daily by Month still detected)
    star_no_toc = _build_synthetic_star_xlsx(include_toc=False)
    assert is_weekly_star_xlsx(star_no_toc) is True

    # Negatives: non-STAR xlsx, non-xlsx formats, corrupt zip, empty bytes
    assert is_weekly_star_xlsx(_build_non_star_xlsx()) is False
    assert is_weekly_star_xlsx(b"") is False
    assert is_weekly_star_xlsx(b"%PDF-1.7\nhello") is False
    assert is_weekly_star_xlsx(b"<?xml version='1.0'?><TRIAL_BALANCE/>") is False
    assert is_weekly_star_xlsx(b"PK\x03\x04corrupt-not-a-valid-zip") is False


# ---------------------------------------------------------------------------
# 3. Full parsing, normalization, multi-month wrap, dedup & error tests
# ---------------------------------------------------------------------------


def test_parse_weekly_star_xlsx_metadata_grains_units_and_zero_floats() -> None:
    data = _build_synthetic_star_xlsx()
    parsed = parse_weekly_star_xlsx(data)
    assert isinstance(parsed, ParsedStrWorkbook)

    meta = parsed.metadata
    assert isinstance(meta, StrWorkbookMetadata)
    assert meta.str_property_id == "99001"
    assert meta.chain_id == "88002"
    assert meta.property_name_in_report == "Synthetic Harbor Inn"
    assert meta.week_start == date(2026, 4, 12)
    assert meta.week_end == date(2026, 4, 18)
    assert meta.currency == "USD"
    assert meta.comp_set_size == 6
    assert meta.report_kind == "weekly_star"

    # Zero Python floats anywhere in returned facts
    for fact in parsed.facts:
        assert isinstance(fact, StrFactRecord)
        for fld in dataclasses.fields(fact):
            assert not isinstance(getattr(fact, fld.name), float), f"Float in {fld.name}"

    # No duplicate keys
    keys = [
        (f.granularity, f.period_start, f.period_end, f.day_of_week, f.segment, f.metric)
        for f in parsed.facts
    ]
    assert len(keys) == len(set(keys))

    by_key = {
        (f.granularity, f.period_start, f.period_end, f.day_of_week, f.segment, f.metric): f
        for f in parsed.facts
    }

    # Weekly total Occupancy normalized from 0.7794486 -> 77.9449
    wk_occ = by_key[("weekly", date(2026, 4, 12), date(2026, 4, 18), "all", "total", "occupancy")]
    assert wk_occ.my_value == Decimal("77.9449")
    assert wk_occ.comp_set_value == Decimal("69.9182")
    assert wk_occ.my_yoy_pct == Decimal("6.2500")
    assert wk_occ.comp_set_yoy_pct == Decimal("1.8000")
    assert wk_occ.rank_position == 2
    assert wk_occ.rank_total == 6

    # Weekly ADR & RevPAR
    wk_adr = by_key[("weekly", date(2026, 4, 12), date(2026, 4, 18), "all", "total", "adr")]
    assert wk_adr.my_value == Decimal("104.9820")
    assert wk_adr.comp_set_value == Decimal("112.8250")
    assert wk_adr.rank_position == 3 and wk_adr.rank_total == 6

    # Day-of-week weekly (Wednesday occupancy = 1.0 -> 100.0000!)
    dow_wed = by_key[
        ("dow_weekly", date(2026, 4, 12), date(2026, 4, 18), "wed", "total", "occupancy")
    ]
    assert dow_wed.my_value == Decimal("100.0000")
    assert dow_wed.comp_set_value == Decimal("80.0000")
    assert dow_wed.rank_position == 1 and dow_wed.rank_total == 6

    # Segmentation: Transient records My Property while Comp Set / Index / Rank stay None
    wk_trans = by_key[
        ("weekly", date(2026, 4, 12), date(2026, 4, 18), "all", "transient", "occupancy")
    ]
    assert wk_trans.my_value == Decimal("77.9449")
    assert wk_trans.comp_set_value is None
    assert wk_trans.index_value is None
    assert wk_trans.rank_position is None

    # Group & Contract zero rows recorded cleanly
    wk_grp = by_key[("weekly", date(2026, 4, 12), date(2026, 4, 18), "all", "group", "adr")]
    assert wk_grp.my_value == Decimal("0.0000")
    assert wk_grp.comp_set_value is None

    # Running 28-day & dow_28d use SummaryComb 28Day row-2 date range
    r28_occ = by_key[
        ("running_28d", date(2026, 3, 22), date(2026, 4, 18), "all", "total", "occupancy")
    ]
    assert r28_occ.my_value == Decimal("82.4300")
    assert r28_occ.comp_set_value == Decimal("76.0000")
    dow28_sun = by_key[
        ("dow_28d", date(2026, 3, 22), date(2026, 4, 18), "sun", "total", "occupancy")
    ]
    assert dow28_sun.my_value == Decimal("71.0000")

    # Daily by Month: 0..100 occupancy kept as-is (including low 1.25% NOT multiplied by 100!)
    # Day 4 was blank (None) and Run MTD/WD/WE columns (999.99) must be skipped -> only 3 days * 3 metrics = 9 daily rows
    daily_facts = [f for f in parsed.facts if f.granularity == "daily"]
    assert len(daily_facts) == 9
    d1_occ = by_key[("daily", date(2026, 4, 1), date(2026, 4, 1), "all", "total", "occupancy")]
    assert d1_occ.my_value == Decimal("84.2105")
    assert d1_occ.my_yoy_pct == Decimal("12.5000")
    assert d1_occ.comp_set_value == Decimal("75.0000")
    assert d1_occ.comp_set_yoy_pct == Decimal("4.0000")

    d2_occ = by_key[("daily", date(2026, 4, 2), date(2026, 4, 2), "all", "total", "occupancy")]
    assert d2_occ.my_value == Decimal("1.2500")  # NOT multiplied by 100 on Daily by Month!
    assert all(f.my_value != Decimal("999.9900") for f in daily_facts)


def test_parse_weekly_star_daily_dec_to_jan_year_wrap_and_optional_tabs() -> None:
    # Multi-month Dec -> Jan year boundary, missing optional SummaryComb 28Day & Table of Contents
    data = _build_synthetic_star_xlsx(
        week_label="December 28, 2025 - January 03, 2026",
        include_toc=False,
        include_28d=False,
        daily_month_headers=[(3, "Dec"), (7, "Jan")],
        daily_day_numbers=[28, 29, 30, 31, 1, 2, 3],
        daily_occ_my=[70.0, 72.0, 75.0, 95.0, 80.0, 82.0, 85.0],
        duplicate_occ_block=True,
    )
    parsed = parse_weekly_star_xlsx(data)
    assert parsed.metadata.week_start == date(2025, 12, 28)
    assert parsed.metadata.week_end == date(2026, 1, 3)
    assert parsed.metadata.property_name_in_report == "Synthetic Harbor Inn"
    assert not any(f.granularity in ("running_28d", "dow_28d") for f in parsed.facts)

    daily_dates = sorted({f.period_start for f in parsed.facts if f.granularity == "daily"})
    assert daily_dates == [
        date(2025, 12, 28),
        date(2025, 12, 29),
        date(2025, 12, 30),
        date(2025, 12, 31),
        date(2026, 1, 1),
        date(2026, 1, 2),
        date(2026, 1, 3),
    ]
    # Duplicate Occupancy block in SummaryComb was cleanly deduplicated
    keys = [
        (f.granularity, f.period_start, f.period_end, f.day_of_week, f.segment, f.metric)
        for f in parsed.facts
    ]
    assert len(keys) == len(set(keys))


def test_parse_weekly_star_xlsx_errors_on_malformed_inputs() -> None:
    with pytest.raises(StrParseError):
        parse_weekly_star_xlsx(b"not an xlsx")
    with pytest.raises(StrParseError):
        parse_weekly_star_xlsx(b"PK\x03\x04corrupt")
    with pytest.raises(StrParseError):
        parse_weekly_star_xlsx(_build_non_star_xlsx())

    # Valid STAR markers but missing week date range -> StrParseError
    wb = openpyxl.Workbook()
    ws1 = wb.active
    assert ws1 is not None
    ws1.title = "SummaryComb"
    ws1.cell(row=1, column=2, value="STR ID: 99001")
    wb.create_sheet("Daily by Month")
    buf = io.BytesIO()
    wb.save(buf)
    with pytest.raises(StrParseError, match="week_start"):
        parse_weekly_star_xlsx(buf.getvalue())

    # Valid STAR markers + week range but zero facts -> StrParseError
    wb2 = openpyxl.Workbook()
    ws2 = wb2.active
    assert ws2 is not None
    ws2.title = "SummaryComb"
    ws2.cell(row=1, column=2, value="STR ID: 99001")
    ws2.cell(row=2, column=2, value="April 12, 2026 - April 18, 2026")
    wb2.create_sheet("Daily by Month")
    buf2 = io.BytesIO()
    wb2.save(buf2)
    with pytest.raises(StrParseError, match="No benchmark facts"):
        parse_weekly_star_xlsx(buf2.getvalue())


# ---------------------------------------------------------------------------
# 4. Safe Preview (`inbox_preview`) integration tests
# ---------------------------------------------------------------------------


def test_inbox_preview_enriches_weekly_star_xlsx_and_handles_parse_error() -> None:
    star_bytes = _build_synthetic_star_xlsx(week_label="September 06, 2026 - September 12, 2026")
    preview = build_safe_preview(101, star_bytes)
    assert preview["detected_format"] == "xlsx"
    assert preview["renderable"] is True
    summary = preview["summary"]
    assert isinstance(summary, dict)
    assert summary["detected_pms"] == "STR"
    assert summary["detected_report_type"] == "weekly_star"
    assert summary["detected_date"] == "2026-09-12"

    # Malformed STAR workbook (detected as STAR but missing dates) -> never crashes preview
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "SummaryComb"
    ws.cell(row=1, column=2, value="STR ID: 99001")
    wb.create_sheet("Daily by Month")
    bad_buf = io.BytesIO()
    wb.save(bad_buf)
    bad_preview = build_safe_preview(102, bad_buf.getvalue())
    assert bad_preview["renderable"] is True
    bad_summary = bad_preview["summary"]
    assert isinstance(bad_summary, dict)
    assert bad_summary["detected_pms"] == "STR"
    assert bad_summary["detected_report_type"] == "weekly_star"
    assert bad_summary["detected_date"] is None

    # Non-STAR xlsx leaves STR fields untouched (None)
    non_star_preview = build_safe_preview(103, _build_non_star_xlsx())
    ns_summary = non_star_preview["summary"]
    assert isinstance(ns_summary, dict)
    assert ns_summary["detected_pms"] is None
    assert ns_summary["detected_report_type"] is None
    assert ns_summary["detected_date"] is None


# ---------------------------------------------------------------------------
# 5. OPERA `stat_dmy_seg` XML + `mapping/segments.yaml` codes A, C, R
# ---------------------------------------------------------------------------

STAT_DMY_SEG_ACR_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<STAT_DMY_SEG>
  <LIST_G_GRP1>
    <G_GRP1>
      <PARENT_MARKET_CODE>A</PARENT_MARKET_CODE>
      <MARKET_GROUP_DESCRIPTION>Association - A</MARKET_GROUP_DESCRIPTION>
      <PM_DAY_ROOM>4</PM_DAY_ROOM>
      <PM_MONTH_ROOM>40</PM_MONTH_ROOM>
      <PM_YEAR_ROOM>400</PM_YEAR_ROOM>
      <PM_DAY_CREV>600.00</PM_DAY_CREV>
      <PM_MONTH_CREV>6000.00</PM_MONTH_CREV>
      <PM_YEAR_CREV>60000.00</PM_YEAR_CREV>
    </G_GRP1>
    <G_GRP1>
      <PARENT_MARKET_CODE>C</PARENT_MARKET_CODE>
      <MARKET_GROUP_DESCRIPTION>Corporate Group - C</MARKET_GROUP_DESCRIPTION>
      <PM_DAY_ROOM>6</PM_DAY_ROOM>
      <PM_MONTH_ROOM>60</PM_MONTH_ROOM>
      <PM_YEAR_ROOM>600</PM_YEAR_ROOM>
      <PM_DAY_CREV>900.00</PM_DAY_CREV>
      <PM_MONTH_CREV>9000.00</PM_MONTH_CREV>
      <PM_YEAR_CREV>90000.00</PM_YEAR_CREV>
    </G_GRP1>
    <G_GRP1>
      <PARENT_MARKET_CODE>R</PARENT_MARKET_CODE>
      <MARKET_GROUP_DESCRIPTION>Rack - R</MARKET_GROUP_DESCRIPTION>
      <PM_DAY_ROOM>10</PM_DAY_ROOM>
      <PM_MONTH_ROOM>100</PM_MONTH_ROOM>
      <PM_YEAR_ROOM>1000</PM_YEAR_ROOM>
      <PM_DAY_CREV>1500.00</PM_DAY_CREV>
      <PM_MONTH_CREV>15000.00</PM_MONTH_CREV>
      <PM_YEAR_CREV>150000.00</PM_YEAR_CREV>
    </G_GRP1>
  </LIST_G_GRP1>
  <S_DAY_ROOMS>20</S_DAY_ROOMS>
  <S_MONTH_RMS>200</S_MONTH_RMS>
  <S_YEAR_RMS>2000</S_YEAR_RMS>
  <S_DAY_CREV>3000.00</S_DAY_CREV>
  <S_MONTH_CREV>30000.00</S_MONTH_CREV>
  <S_YEAR_CREV>300000.00</S_YEAR_CREV>
</STAT_DMY_SEG>
"""


def test_opera_segments_yaml_and_xml_parsing_for_codes_a_c_r() -> None:
    entries = yaml.safe_load(Path("mapping/segments.yaml").read_text())
    opera_by_code = {row["code"]: row for row in entries if row["source"] == "OPERA"}

    assert opera_by_code["A"]["segment"] == "GROUP"
    assert opera_by_code["A"]["confidence"] == "HIGH"
    assert opera_by_code["A"]["review_status"] == "reviewed"

    assert opera_by_code["C"]["segment"] == "GROUP"
    assert opera_by_code["C"]["confidence"] == "HIGH"
    assert opera_by_code["C"]["review_status"] == "reviewed"

    assert opera_by_code["R"]["segment"] == "TRANSIENT"
    assert opera_by_code["R"]["confidence"] == "HIGH"
    assert opera_by_code["R"]["review_status"] == "reviewed"

    root = xml_safe.parse_xml_bytes(STAT_DMY_SEG_ACR_XML)
    recs = parse_market_stats_xml(root, property_id="HIE_ACR", business_date=date(2026, 12, 25))
    codes = {r.segment_code for r in recs}
    assert {"A", "C", "R", "TOTAL"} == codes


def test_opera_stat_dmy_seg_acr_promotes_cleanly_in_db(
    db_session: Session, tmp_path: Path
) -> None:
    ensure_default_org(db_session)
    seed_schedules(db_session, "mapping/usali_schedules.yaml")
    load_mappings(db_session, "mapping/opera.yaml")
    db_session.merge(
        Property(property_id="HIE_ACR", org_id=1, name="Test Opera Hotel", pms_source="OPERA")
    )
    db_session.commit()

    bdate = date(2026, 12, 25)
    (res,) = process_document_bytes(
        db_session,
        STAT_DMY_SEG_ACR_XML,
        "stat_dmy_seg_acr.xml",
        processed_dir=tmp_path / "processed",
        failed_dir=tmp_path / "failed",
        target_property_id="HIE_ACR",
        business_date_override=bdate,
    )
    assert res.report_type == "market_stats"
    assert res.unmapped == 0

    facts = db_session.scalars(
        select(UsaliSegmentFact).where(
            UsaliSegmentFact.property_id == "HIE_ACR",
            UsaliSegmentFact.business_date == bdate,
            UsaliSegmentFact.period == "DAY",
        )
    ).all()
    by_seg = {f.usali_segment: f for f in facts}
    # A (4 rooms, $600) + C (6 rooms, $900) -> GROUP (10 rooms, $1500)
    assert by_seg["GROUP"].rooms == Decimal("10")
    assert by_seg["GROUP"].room_revenue == Decimal("1500.0000")
    # R (10 rooms, $1500) -> TRANSIENT (10 rooms, $1500)
    assert by_seg["TRANSIENT"].rooms == Decimal("10")
    assert by_seg["TRANSIENT"].room_revenue == Decimal("1500.0000")
