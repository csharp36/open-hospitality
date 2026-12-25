"""STR / CoStar Weekly STAR `.xlsx` workbook detector and exact-Decimal parser.

Parses official STR Weekly STAR Excel workbooks across their core benchmark tabs:
- Metadata (`Table of Contents`, `Glance`, `SummaryComb`, `Daily by Month`)
- `SummaryComb`: Weekly totals (`weekly`), Sun–Sat day-of-week (`dow_weekly`),
  and segment splits (`total`, `transient`, `group`, `contract`) with Comp-Set Rank.
- `SummaryComb 28Day`: Running 28-day totals (`running_28d`), Sun–Sat day-of-week
  (`dow_28d`), and segment splits with Comp-Set Rank.
- `Daily by Month`: Daily Occupancy, ADR, RevPAR + MPI/ARI/RGI + YoY `% Chg`
  (`daily`), handling multi-month columns and December/January year wraps while
  skipping `Run MTD` / `MTD WD` / `MTD WE` summary columns.

Unit convention (zero Python `float`s in returned dataclasses):
- `occupancy` (`my_value`, `comp_set_value`): normalized to `0..100` percentage
  scale (Summary tabs store `0..1` ratios and are multiplied by 100 when
  `abs(val) <= Decimal("1.5")`; `Daily by Month` already reports `0..100`).
- `adr`, `revpar`: exact currency `Decimal` quantized to 4 decimal places.
- `index_value` (`MPI`, `ARI`, `RGI`): exact `Decimal` around `100.0000`.
- `*_yoy_pct`: exact percentage-point `Decimal` (e.g. `+5.1200` for `+5.12%`).
"""

from __future__ import annotations

import io
import math
import re
import warnings
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

import openpyxl
from openpyxl.workbook.workbook import Workbook

from usali.adaptors.magic import is_xlsx

_QUANT4 = Decimal("0.0001")
_HUNDRED = Decimal("100")
_OCC_RATIO_THRESHOLD = Decimal("1.5")
_ZERO_Q4 = Decimal("0.0000")

_STR_ID_RE = re.compile(r"\bSTR\s*ID[:\s]+([A-Za-z0-9_-]+)", re.IGNORECASE)
_CHAIN_ID_RE = re.compile(r"\bChain\s*ID[:\s]+([A-Za-z0-9_-]+)", re.IGNORECASE)
_WEEK_OF_RE = re.compile(
    r"For\s+the\s+Week\s+of[:\s]+([A-Za-z]+\s+\d{1,2},\s*\d{4})\s*[-–]\s*([A-Za-z]+\s+\d{1,2},\s*\d{4})",
    re.IGNORECASE,
)
_DATE_RANGE_RE = re.compile(
    r"([A-Za-z]+\s+\d{1,2},\s*\d{4})\s*[-–]\s*([A-Za-z]+\s+\d{1,2},\s*\d{4})"
)
_TOC_PROP_RE = re.compile(r"Weekly\s+STAR\s+Report\s*:\s*(.+)", re.IGNORECASE)
_CURRENCY_ISO_RE = re.compile(r"\bCurrency[:\s]+([A-Z]{3})\b")
_CURRENCY_NAME_RE = re.compile(r"\bCurrency[:\s]+([^/\n(]+)", re.IGNORECASE)
_RANK_RE = re.compile(r"(?:T-?)?(\d+)\s+of\s+(\d+)", re.IGNORECASE)

_CURRENCY_NAME_MAP: dict[str, str] = {
    "u.s. dollar": "USD",
    "us dollar": "USD",
    "united states dollar": "USD",
    "canadian dollar": "CAD",
    "euro": "EUR",
    "british pound": "GBP",
    "pound sterling": "GBP",
    "mexican peso": "MXN",
    "japanese yen": "JPY",
    "australian dollar": "AUD",
    "swiss franc": "CHF",
    "chinese yuan": "CNY",
    "indian rupee": "INR",
}

_DOW_HEADER_MAP: dict[str, str] = {
    "sunday": "sun",
    "monday": "mon",
    "tuesday": "tue",
    "wednesday": "wed",
    "thursday": "thu",
    "friday": "fri",
    "saturday": "sat",
    "sun": "sun",
    "mon": "mon",
    "tue": "tue",
    "wed": "wed",
    "thu": "thu",
    "fri": "fri",
    "sat": "sat",
}

_SUMMARY_METRIC_MAP: dict[str, str] = {
    "occupancy": "occupancy",
    "occupancy (%)": "occupancy",
    "occ": "occupancy",
    "adr": "adr",
    "revpar": "revpar",
}

_SEGMENT_MAP: dict[str, str] = {
    "total": "total",
    "transient": "transient",
    "group": "group",
    "contract": "contract",
}

_MONTH_MAP: dict[str, int] = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}

_DAILY_SUMMARY_TOKENS = frozenset({"run", "mtd", "wd", "we", "run mtd", "mtd wd", "mtd we", "total"})

_NULL_STRINGS = frozenset(
    {"", "-", "--", "n/a", "na", "#div/0!", "#value!", "#n/a", "#ref!", "#name?"}
)


class StrParseError(ValueError):
    """Raised when an `.xlsx` payload is not a valid Weekly STAR workbook."""


@dataclass(frozen=True)
class StrWorkbookMetadata:
    str_property_id: str | None
    chain_id: str | None
    property_name_in_report: str | None
    week_start: date
    week_end: date
    currency: str
    comp_set_size: int | None
    report_kind: str = "weekly_star"


@dataclass(frozen=True)
class StrFactRecord:
    granularity: str
    period_start: date
    period_end: date
    day_of_week: str
    segment: str
    metric: str
    my_value: Decimal | None
    my_yoy_pct: Decimal | None
    comp_set_value: Decimal | None
    comp_set_yoy_pct: Decimal | None
    index_value: Decimal | None
    index_yoy_pct: Decimal | None
    rank_position: int | None
    rank_total: int | None


@dataclass(frozen=True)
class ParsedStrWorkbook:
    metadata: StrWorkbookMetadata
    facts: list[StrFactRecord]


def _open_workbook(data: bytes) -> Workbook:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        return openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)


def _cell_text(val: object) -> str:
    if val is None:
        return ""
    return str(val).strip()


def _parse_raw_decimal(val: object) -> Decimal | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, Decimal):
        if val.is_nan() or val.is_infinite():
            return None
        return val
    if isinstance(val, int):
        return Decimal(val)
    if isinstance(val, float):
        if math.isnan(val) or math.isinf(val):
            return None
        return Decimal(str(val))
    if isinstance(val, str):
        cleaned = val.strip().replace(",", "").rstrip("%").strip()
        if cleaned.lower() in _NULL_STRINGS:
            return None
        try:
            dec = Decimal(cleaned)
        except InvalidOperation:
            return None
        if dec.is_nan() or dec.is_infinite():
            return None
        return dec
    return None


def _quantize(val: Decimal | None) -> Decimal | None:
    if val is None:
        return None
    q = val.quantize(_QUANT4, rounding=ROUND_HALF_UP)
    return _ZERO_Q4 if q == 0 else q


def _to_decimal(val: object, *, normalize_occ_ratio: bool = False) -> Decimal | None:
    raw = _parse_raw_decimal(val)
    if raw is None:
        return None
    if normalize_occ_ratio and abs(raw) <= _OCC_RATIO_THRESHOLD:
        raw = raw * _HUNDRED
    return _quantize(raw)


def _parse_rank(val: object) -> tuple[int | None, int | None]:
    text = _cell_text(val)
    if not text:
        return None, None
    match = _RANK_RE.search(text)
    if not match:
        return None, None
    return int(match.group(1)), int(match.group(2))


def _parse_long_date(text: str) -> date | None:
    cleaned = re.sub(r"\s+", " ", text.strip())
    for fmt in ("%B %d, %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
    return None


def _extract_date_range(text: str, *, require_week_prefix: bool = False) -> tuple[date, date] | None:
    pattern = _WEEK_OF_RE if require_week_prefix else _DATE_RANGE_RE
    match = pattern.search(text)
    if not match:
        return None
    start = _parse_long_date(match.group(1))
    end = _parse_long_date(match.group(2))
    if start is None or end is None or start > end:
        return None
    return start, end


def _sheet_rows(wb: Workbook, sheet_name: str, *, max_rows: int | None = None) -> list[tuple[object, ...]]:
    if sheet_name not in wb.sheetnames:
        return []
    ws = wb[sheet_name]
    rows: list[tuple[object, ...]] = []
    for idx, row in enumerate(ws.iter_rows(values_only=True)):
        if max_rows is not None and idx >= max_rows:
            break
        rows.append(row)
    return rows


def _workbook_has_star_markers(wb: Workbook) -> bool:
    names = set(wb.sheetnames)
    if "Daily by Month" not in names:
        return False
    if "SummaryComb" not in names and "Glance" not in names:
        return False

    for sheet_name in ("Table of Contents", "Glance", "SummaryComb", "Daily by Month"):
        if sheet_name not in names:
            continue
        for row in _sheet_rows(wb, sheet_name, max_rows=10):
            for cell in row:
                if not isinstance(cell, str):
                    continue
                low = cell.lower()
                if "str id" in low or "weekly star report" in low:
                    return True
    return False


def is_weekly_star_xlsx(data: bytes) -> bool:
    """Detect an STR Weekly STAR `.xlsx` workbook strictly from content bytes."""
    if not data or not is_xlsx(data):
        return False
    try:
        wb = _open_workbook(data)
    except Exception:
        return False
    try:
        return _workbook_has_star_markers(wb)
    except Exception:
        return False
    finally:
        wb.close()


def _normalize_currency(text: str) -> str | None:
    iso = _CURRENCY_ISO_RE.search(text)
    if iso:
        return iso.group(1).upper()
    name_match = _CURRENCY_NAME_RE.search(text)
    if name_match:
        candidate = re.sub(r"\s+", " ", name_match.group(1)).strip().lower()
        if candidate in _CURRENCY_NAME_MAP:
            return _CURRENCY_NAME_MAP[candidate]
        if len(candidate) == 3 and candidate.isalpha():
            return candidate.upper()
    return None


def _extract_metadata(wb: Workbook) -> tuple[str | None, str | None, str | None, date, date, str]:
    str_property_id: str | None = None
    chain_id: str | None = None
    property_name: str | None = None
    week_range: tuple[date, date] | None = None
    currency: str | None = None

    toc_rows = _sheet_rows(wb, "Table of Contents", max_rows=10)
    glance_rows = _sheet_rows(wb, "Glance", max_rows=8)
    summary_rows = _sheet_rows(wb, "SummaryComb", max_rows=6)
    daily_rows = _sheet_rows(wb, "Daily by Month", max_rows=5)

    # Scan for STR ID, ChainID, Week Of, and Currency (prefer ISO-bearing tabs first for currency)
    for rows in (toc_rows, glance_rows, daily_rows, summary_rows):
        for row in rows:
            for cell in row:
                text = _cell_text(cell)
                if not text:
                    continue
                if str_property_id is None:
                    m = _STR_ID_RE.search(text)
                    if m:
                        str_property_id = m.group(1)
                if chain_id is None:
                    m = _CHAIN_ID_RE.search(text)
                    if m:
                        chain_id = m.group(1)
                if week_range is None:
                    week_range = _extract_date_range(text, require_week_prefix=True)

    # Currency: check ISO-code-bearing sheets first, then Table of Contents
    for rows in (summary_rows, glance_rows, daily_rows, toc_rows):
        if currency is not None:
            break
        for row in rows:
            for cell in row:
                text = _cell_text(cell)
                if text and "currency" in text.lower():
                    found = _normalize_currency(text)
                    if found is not None:
                        currency = found
                        break
            if currency is not None:
                break

    # Fallback week_range from SummaryComb row 2 (or top 5 rows)
    if week_range is None:
        for row in summary_rows:
            for cell in row:
                text = _cell_text(cell)
                if text:
                    week_range = _extract_date_range(text, require_week_prefix=False)
                    if week_range is not None:
                        break
            if week_range is not None:
                break

    if week_range is None:
        raise StrParseError("Could not parse week_start / week_end from Weekly STAR workbook")

    # Property name: Table of Contents `Weekly STAR Report : <name>` first, else Glance row 2
    for row in toc_rows:
        for cell in row:
            text = _cell_text(cell)
            m = _TOC_PROP_RE.search(text)
            if m:
                candidate = m.group(1).strip()
                if candidate:
                    property_name = candidate
                    break
        if property_name is not None:
            break

    if property_name is None:
        for rows in (glance_rows, daily_rows):
            if len(rows) >= 2:
                for cell in rows[1]:
                    text = _cell_text(cell)
                    if text and not text.lower().startswith("currency"):
                        property_name = re.split(r"\s{3,}", text)[0].strip() or None
                        if property_name is not None:
                            break
            if property_name is not None:
                break

    week_start, week_end = week_range
    return (
        str_property_id,
        chain_id,
        property_name,
        week_start,
        week_end,
        currency or "USD",
    )


def _classify_series_label(label: str) -> str | None:
    low = label.strip().lower()
    if low == "my property":
        return "my"
    if low == "comp set":
        return "comp"
    if low == "index" or low.startswith("index "):
        return "index"
    if low == "rank":
        return "rank"
    return None


def _parse_summary_tab(
    wb: Workbook,
    sheet_name: str,
    *,
    summary_granularity: str,
    dow_granularity: str,
    default_start: date,
    default_end: date,
) -> list[StrFactRecord]:
    rows = _sheet_rows(wb, sheet_name)
    if not rows:
        return []

    period_start, period_end = default_start, default_end
    for row in rows[:4]:
        for cell in row:
            text = _cell_text(cell)
            if text:
                parsed_range = _extract_date_range(text, require_week_prefix=False)
                if parsed_range is not None:
                    period_start, period_end = parsed_range
                    break
        if (period_start, period_end) != (default_start, default_end):
            break

    facts: list[StrFactRecord] = []
    idx = 0
    total_rows = len(rows)

    while idx < total_rows:
        row = rows[idx]
        # Detect metric section header: metric label in left columns + day/total headers across row
        metric: str | None = None
        day_cols: dict[str, int] = {}
        total_col: int | None = None

        for col_i, cell in enumerate(row):
            text = _cell_text(cell)
            if not text:
                continue
            low = text.lower()
            if col_i <= 3 and metric is None and low in _SUMMARY_METRIC_MAP:
                metric = _SUMMARY_METRIC_MAP[low]
            elif low in _DOW_HEADER_MAP:
                day_cols[_DOW_HEADER_MAP[low]] = col_i
            elif low == "total" and col_i >= 3:
                total_col = col_i

        if metric is None or (not day_cols and total_col is None):
            idx += 1
            continue

        # Locate `% Chg` column adjacent to each value column (checking the next row)
        col_pairs: dict[str, tuple[int, int | None]] = {}
        next_row = rows[idx + 1] if idx + 1 < total_rows else ()
        all_value_cols: dict[str, int] = dict(day_cols)
        if total_col is not None:
            all_value_cols["all"] = total_col
        occupied_val_cols = set(all_value_cols.values())

        for key, vcol in all_value_cols.items():
            chg_col: int | None = None
            if vcol + 1 < len(next_row) and "% chg" in _cell_text(next_row[vcol + 1]).lower():
                chg_col = vcol + 1
            elif vcol + 1 not in occupied_val_cols:
                chg_col = vcol + 1
            col_pairs[key] = (vcol, chg_col)

        min_val_col = min(occupied_val_cols)
        idx += 1
        # Advance past the `% Chg` header row if present
        if idx < total_rows and any("% chg" in _cell_text(c).lower() for c in rows[idx]):
            idx += 1

        # Parse segment blocks until next metric section or sheet footer
        current_segment: str | None = None
        segment_data: dict[str, dict[str, dict[str, object]]] = {}

        def _flush_segment(seg_name: str, seg_metric: str) -> None:
            seg_cols = segment_data.get(seg_name)
            if not seg_cols:
                return
            normalize_occ = seg_metric == "occupancy"

            # Total column -> summary_granularity (`weekly` or `running_28d`)
            if "all" in seg_cols:
                entry = seg_cols["all"]
                my_val = _to_decimal(entry.get("my_val"), normalize_occ_ratio=normalize_occ)
                my_chg = _to_decimal(entry.get("my_chg"))
                comp_val = _to_decimal(entry.get("comp_val"), normalize_occ_ratio=normalize_occ)
                comp_chg = _to_decimal(entry.get("comp_chg"))
                idx_val = _to_decimal(entry.get("index_val"))
                idx_chg = _to_decimal(entry.get("index_chg"))
                r_pos, r_tot = _parse_rank(entry.get("rank_raw"))
                if any(
                    v is not None
                    for v in (my_val, my_chg, comp_val, comp_chg, idx_val, idx_chg, r_pos)
                ):
                    facts.append(
                        StrFactRecord(
                            granularity=summary_granularity,
                            period_start=period_start,
                            period_end=period_end,
                            day_of_week="all",
                            segment=seg_name,
                            metric=seg_metric,
                            my_value=my_val,
                            my_yoy_pct=my_chg,
                            comp_set_value=comp_val,
                            comp_set_yoy_pct=comp_chg,
                            index_value=idx_val,
                            index_yoy_pct=idx_chg,
                            rank_position=r_pos,
                            rank_total=r_tot,
                        )
                    )

            # Sun..Sat columns (for `segment == "total"`) -> dow_granularity
            if seg_name == "total":
                for dow in ("sun", "mon", "tue", "wed", "thu", "fri", "sat"):
                    if dow not in seg_cols:
                        continue
                    entry = seg_cols[dow]
                    my_val = _to_decimal(entry.get("my_val"), normalize_occ_ratio=normalize_occ)
                    my_chg = _to_decimal(entry.get("my_chg"))
                    comp_val = _to_decimal(
                        entry.get("comp_val"), normalize_occ_ratio=normalize_occ
                    )
                    comp_chg = _to_decimal(entry.get("comp_chg"))
                    idx_val = _to_decimal(entry.get("index_val"))
                    idx_chg = _to_decimal(entry.get("index_chg"))
                    r_pos, r_tot = _parse_rank(entry.get("rank_raw"))
                    if any(
                        v is not None
                        for v in (my_val, my_chg, comp_val, comp_chg, idx_val, idx_chg, r_pos)
                    ):
                        facts.append(
                            StrFactRecord(
                                granularity=dow_granularity,
                                period_start=period_start,
                                period_end=period_end,
                                day_of_week=dow,
                                segment="total",
                                metric=seg_metric,
                                my_value=my_val,
                                my_yoy_pct=my_chg,
                                comp_set_value=comp_val,
                                comp_set_yoy_pct=comp_chg,
                                index_value=idx_val,
                                index_yoy_pct=idx_chg,
                                rank_position=r_pos,
                                rank_total=r_tot,
                            )
                        )

        while idx < total_rows:
            r = rows[idx]
            # Check if a new metric header starts here
            starts_new_metric = False
            left_has_metric = False
            right_has_days = False
            for col_i, cell in enumerate(r):
                low = _cell_text(cell).lower()
                if not low:
                    continue
                if col_i <= 3 and low in _SUMMARY_METRIC_MAP:
                    left_has_metric = True
                elif low in _DOW_HEADER_MAP or (low == "total" and col_i >= 3):
                    right_has_days = True
            if left_has_metric and right_has_days:
                starts_new_metric = True
            if starts_new_metric:
                break

            # Scan label columns left of data columns for segment & series
            seg_found: str | None = None
            series_found: str | None = None
            for col_i in range(min(min_val_col, len(r))):
                text = _cell_text(r[col_i])
                if not text:
                    continue
                low = text.lower()
                if seg_found is None and low in _SEGMENT_MAP:
                    seg_found = _SEGMENT_MAP[low]
                elif series_found is None:
                    series_found = _classify_series_label(text)

            if seg_found is not None:
                if current_segment is not None and current_segment != seg_found:
                    _flush_segment(current_segment, metric)
                current_segment = seg_found
                segment_data.setdefault(current_segment, {})

            if current_segment is not None and series_found is not None:
                seg_bucket = segment_data[current_segment]
                for key, (vcol, chg_col) in col_pairs.items():
                    cell_bucket = seg_bucket.setdefault(key, {})
                    raw_val = r[vcol] if vcol < len(r) else None
                    raw_chg = (
                        r[chg_col]
                        if (chg_col is not None and chg_col < len(r))
                        else None
                    )
                    if series_found == "my":
                        cell_bucket["my_val"] = raw_val
                        cell_bucket["my_chg"] = raw_chg
                    elif series_found == "comp":
                        cell_bucket["comp_val"] = raw_val
                        cell_bucket["comp_chg"] = raw_chg
                    elif series_found == "index":
                        cell_bucket["index_val"] = raw_val
                        cell_bucket["index_chg"] = raw_chg
                    elif series_found == "rank":
                        cell_bucket["rank_raw"] = raw_val

            idx += 1

        if current_segment is not None:
            _flush_segment(current_segment, metric)

    return facts


def _resolve_daily_year(month: int, *, week_start: date, week_end: date) -> int:
    if month == week_start.month:
        return week_start.year
    if month == week_end.month:
        return week_end.year
    best_year = week_end.year
    best_dist = 10_000
    for candidate_year in (week_end.year - 1, week_end.year, week_end.year + 1):
        dist = abs((date(candidate_year, month, 15) - week_end).days)
        if dist < best_dist:
            best_dist = dist
            best_year = candidate_year
    return best_year


def _parse_day_number(val: object) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val if 1 <= val <= 31 else None
    if isinstance(val, float):
        if math.isfinite(val) and val.is_integer():
            ival = int(val)
            return ival if 1 <= ival <= 31 else None
        return None
    text = _cell_text(val)
    if text.isdigit():
        ival = int(text)
        return ival if 1 <= ival <= 31 else None
    return None


def _parse_daily_by_month(
    wb: Workbook,
    *,
    week_start: date,
    week_end: date,
) -> list[StrFactRecord]:
    rows = _sheet_rows(wb, "Daily by Month")
    if not rows:
        return []

    facts: list[StrFactRecord] = []
    idx = 0
    total_rows = len(rows)

    while idx < total_rows:
        row = rows[idx]
        # Detect metric header row: metric in col 0..2 AND at least one month name to the right
        metric: str | None = None
        label_col = -1
        month_markers: dict[int, int] = {}
        summary_cols: set[int] = set()

        for col_i, cell in enumerate(row):
            text = _cell_text(cell)
            if not text:
                continue
            low = text.lower()
            if col_i <= 2 and metric is None and low in _SUMMARY_METRIC_MAP:
                metric = _SUMMARY_METRIC_MAP[low]
                label_col = col_i
            elif col_i > max(label_col, 0):
                if low in _DAILY_SUMMARY_TOKENS or low.startswith("run ") or low.startswith("mtd"):
                    summary_cols.add(col_i)
                elif low in _MONTH_MAP:
                    month_markers[col_i] = _MONTH_MAP[low]

        if metric is None or not month_markers or idx + 1 >= total_rows:
            idx += 1
            continue

        day_row = rows[idx + 1]
        col_dates: dict[int, date] = {}
        active_month: int | None = None
        prev_day: int | None = None
        first_data_col = min(month_markers.keys())

        max_col = max(len(row), len(day_row))
        for col_i in range(first_data_col, max_col):
            if col_i in summary_cols:
                continue
            day_cell = day_row[col_i] if col_i < len(day_row) else None
            day_text = _cell_text(day_cell).lower()
            if day_text in _DAILY_SUMMARY_TOKENS or day_text.startswith("mtd"):
                continue

            month_changed = False
            if col_i in month_markers:
                active_month = month_markers[col_i]
                month_changed = True

            day_num = _parse_day_number(day_cell)
            if day_num is None or active_month is None:
                continue

            if not month_changed and prev_day is not None and day_num < prev_day:
                active_month = (active_month % 12) + 1
            prev_day = day_num

            year = _resolve_daily_year(active_month, week_start=week_start, week_end=week_end)
            try:
                col_dates[col_i] = date(year, active_month, day_num)
            except ValueError:
                continue

        if not col_dates:
            idx += 1
            continue

        idx += 2  # Move past metric+month header and day-number row
        daily_buckets: dict[date, dict[str, Decimal | None]] = {}
        in_pct_chg = False

        while idx < total_rows:
            r = rows[idx]
            # Stop if next metric header or Exchange Rate footer begins
            first_label = ""
            for col_i in range(min(first_data_col, len(r))):
                text = _cell_text(r[col_i])
                if text:
                    first_label = text
                    break

            low_label = first_label.lower()
            if low_label.startswith("exchange rate"):
                break
            if low_label in _SUMMARY_METRIC_MAP and any(
                _cell_text(c).lower() in _MONTH_MAP for c in r[first_data_col:]
            ):
                break

            if low_label in ("% chg", "%chg", "pct chg"):
                in_pct_chg = True
                idx += 1
                continue

            series = _classify_series_label(first_label) if first_label else None
            if series in ("my", "comp", "index"):
                field_key = {
                    ("my", False): "my_value",
                    ("comp", False): "comp_set_value",
                    ("index", False): "index_value",
                    ("my", True): "my_yoy_pct",
                    ("comp", True): "comp_set_yoy_pct",
                    ("index", True): "index_yoy_pct",
                }[(series, in_pct_chg)]
                for col_i, day_date in col_dates.items():
                    raw_val = r[col_i] if col_i < len(r) else None
                    dec_val = _to_decimal(raw_val, normalize_occ_ratio=False)
                    if dec_val is not None:
                        bucket = daily_buckets.setdefault(day_date, {})
                        bucket[field_key] = dec_val

            idx += 1

        for day_date in sorted(daily_buckets):
            bucket = daily_buckets[day_date]
            if not any(v is not None for v in bucket.values()):
                continue
            facts.append(
                StrFactRecord(
                    granularity="daily",
                    period_start=day_date,
                    period_end=day_date,
                    day_of_week="all",
                    segment="total",
                    metric=metric,
                    my_value=bucket.get("my_value"),
                    my_yoy_pct=bucket.get("my_yoy_pct"),
                    comp_set_value=bucket.get("comp_set_value"),
                    comp_set_yoy_pct=bucket.get("comp_set_yoy_pct"),
                    index_value=bucket.get("index_value"),
                    index_yoy_pct=bucket.get("index_yoy_pct"),
                    rank_position=None,
                    rank_total=None,
                )
            )

    return facts


def parse_weekly_star_xlsx(data: bytes) -> ParsedStrWorkbook:
    """Parse an STR Weekly STAR `.xlsx` workbook into typed metadata + Decimal facts.

    Raises `StrParseError` when `data` is not a valid Weekly STAR workbook,
    when `week_start`/`week_end` cannot be determined, or when zero facts are extracted.
    """
    if not data or not is_xlsx(data):
        raise StrParseError("Payload is not a valid XLSX archive")

    try:
        wb = _open_workbook(data)
    except (zipfile.BadZipFile, KeyError, ValueError, OSError, SyntaxError) as exc:
        raise StrParseError(f"Could not open XLSX workbook: {exc}") from exc
    except Exception as exc:
        raise StrParseError(f"Could not open XLSX workbook: {exc}") from exc

    try:
        if not _workbook_has_star_markers(wb):
            raise StrParseError("Workbook does not match STR Weekly STAR layout")

        (
            str_property_id,
            chain_id,
            property_name,
            week_start,
            week_end,
            currency,
        ) = _extract_metadata(wb)

        raw_facts: list[StrFactRecord] = []
        raw_facts.extend(
            _parse_summary_tab(
                wb,
                "SummaryComb",
                summary_granularity="weekly",
                dow_granularity="dow_weekly",
                default_start=week_start,
                default_end=week_end,
            )
        )
        raw_facts.extend(
            _parse_summary_tab(
                wb,
                "SummaryComb 28Day",
                summary_granularity="running_28d",
                dow_granularity="dow_28d",
                default_start=week_end - timedelta(days=27),
                default_end=week_end,
            )
        )
        raw_facts.extend(
            _parse_daily_by_month(
                wb,
                week_start=week_start,
                week_end=week_end,
            )
        )
    finally:
        wb.close()

    # Deduplicate by unique DB grain key (preserving insertion order, last wins)
    deduped: dict[tuple[str, date, date, str, str, str], StrFactRecord] = {}
    for fact in raw_facts:
        key = (
            fact.granularity,
            fact.period_start,
            fact.period_end,
            fact.day_of_week,
            fact.segment,
            fact.metric,
        )
        deduped[key] = fact

    facts = list(deduped.values())
    if not facts:
        raise StrParseError("No benchmark facts extracted from Weekly STAR workbook")

    # Derive comp_set_size from Rank totals (preferring weekly total metrics)
    comp_set_size: int | None = None
    for fact in facts:
        if fact.granularity == "weekly" and fact.segment == "total" and fact.rank_total is not None:
            comp_set_size = fact.rank_total
            break
    if comp_set_size is None:
        for fact in facts:
            if fact.rank_total is not None:
                comp_set_size = fact.rank_total
                break

    metadata = StrWorkbookMetadata(
        str_property_id=str_property_id,
        chain_id=chain_id,
        property_name_in_report=property_name,
        week_start=week_start,
        week_end=week_end,
        currency=currency,
        comp_set_size=comp_set_size,
        report_kind="weekly_star",
    )
    return ParsedStrWorkbook(metadata=metadata, facts=facts)
