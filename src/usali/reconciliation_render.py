"""5-tab Excel (.xlsx) workbook renderer for the CPA / Accountant Reconciliation Pack.

Pure function reading exclusively from the already-computed `reconciliation_pack`
dictionary returned by `usali.reconciliation_pack.build_reconciliation_pack`:
1. `Executive Summary`
2. `AR Activity Roll-Forward`
3. `Collections by Tender`
4. `Bank Account Ledger`
5. `Uncleared Deposits`

Numeric values are written as `float` with Excel accounting number format so CPA
formulas work live; all string cells are neutralized against spreadsheet formula
injection (`=`, `+`, `-`, `@`, `\\t`, `\\r`).
"""

from __future__ import annotations

import io
from collections.abc import Sequence
from decimal import Decimal
from typing import Any, cast

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

_ACCOUNTING_FMT = '#,##0.00;(#,##0.00);"-"'
_INT_FMT = "#,##0"
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")

_HEADER_FILL = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
_HEADER_FONT = Font(color="FFFFFF", bold=True)

_SECTION_FILL = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")
_SECTION_FONT = Font(color="0F172A", bold=True)

_TOTAL_FILL = PatternFill(start_color="EEF7F5", end_color="EEF7F5", fill_type="solid")
_TOTAL_FONT = Font(color="115E59", bold=True)

_ALERT_FILL = PatternFill(start_color="FEF2F2", end_color="FEF2F2", fill_type="solid")
_ALERT_FONT = Font(color="991B1B", bold=True)

_ALIGN_LEFT = Alignment(horizontal="left", vertical="center")
_ALIGN_RIGHT = Alignment(horizontal="right", vertical="center")


def _as_dict(value: object) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _as_list(value: object) -> list[Any]:
    return value if isinstance(value, list) else []


def _safe_str(val: object) -> str:
    if val is None:
        return ""
    s = str(val)
    if s and s[0] in _FORMULA_PREFIXES:
        return f"'{s}"
    return s


def _as_float(val: object) -> float | None:
    if val is None:
        return None
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    try:
        return float(Decimal(str(val)))
    except Exception:
        return None


def _style_header_row(ws: Worksheet, row_idx: int, col_count: int) -> None:
    for c_idx in range(1, col_count + 1):
        cell = ws.cell(row=row_idx, column=c_idx)
        cell.fill = _HEADER_FILL
        cell.font = _HEADER_FONT
        cell.alignment = _ALIGN_LEFT


def _style_section_row(ws: Worksheet, row_idx: int, col_count: int) -> None:
    for c_idx in range(1, col_count + 1):
        cell = ws.cell(row=row_idx, column=c_idx)
        cell.fill = _SECTION_FILL
        cell.font = _SECTION_FONT


def _style_total_row(
    ws: Worksheet,
    row_idx: int,
    col_count: int,
    *,
    money_cols: set[int] | None = None,
) -> None:
    for c_idx in range(1, col_count + 1):
        cell = ws.cell(row=row_idx, column=c_idx)
        cell.fill = _TOTAL_FILL
        cell.font = _TOTAL_FONT
        if money_cols and c_idx in money_cols and isinstance(cell.value, (int, float)):
            cell.number_format = _ACCOUNTING_FMT
            cell.alignment = _ALIGN_RIGHT


def _append_typed_row(
    ws: Worksheet,
    values: Sequence[object],
    *,
    money_cols: set[int] | None = None,
    int_cols: set[int] | None = None,
) -> int:
    row_idx = ws.max_row + 1
    for c_idx, raw in enumerate(values, start=1):
        cell = ws.cell(row=row_idx, column=c_idx)
        if money_cols and c_idx in money_cols:
            num = _as_float(raw)
            if num is not None:
                cell.value = num
                cell.number_format = _ACCOUNTING_FMT
                cell.alignment = _ALIGN_RIGHT
            else:
                cell.value = _safe_str(raw) if raw is not None else "—"
                cell.alignment = _ALIGN_RIGHT
        elif int_cols and c_idx in int_cols:
            if isinstance(raw, int) and not isinstance(raw, bool):
                cell.value = raw
                cell.number_format = _INT_FMT
                cell.alignment = _ALIGN_RIGHT
            else:
                cell.value = _safe_str(raw)
                cell.alignment = _ALIGN_RIGHT
        else:
            cell.value = _safe_str(raw)
            cell.alignment = _ALIGN_LEFT
    return row_idx


def _autofit_and_freeze(ws: Worksheet, freeze_cell: str = "A2") -> None:
    ws.freeze_panes = freeze_cell
    for col_idx in range(1, ws.max_column + 1):
        col_letter = get_column_letter(col_idx)
        max_len = 0
        for row_idx in range(1, ws.max_row + 1):
            val = ws.cell(row=row_idx, column=col_idx).value
            if val is None:
                continue
            if isinstance(val, float):
                text = f"{val:,.2f}"
            else:
                text = str(val)
            if len(text) > max_len:
                max_len = len(text)
        ws.column_dimensions[col_letter].width = min(max(max_len + 4, 12), 48)


# =============================================================================
# SHEET 1: EXECUTIVE SUMMARY
# =============================================================================


def _build_executive_summary(wb: Workbook, pack: dict[str, object]) -> None:
    ws = wb.create_sheet(title="Executive Summary")
    ws.append(["CPA Reconciliation Pack — Executive Summary", "Value", "Notes"])
    _style_header_row(ws, 1, 3)

    ar = _as_dict(pack.get("ar_rollforward"))
    ar_tot = _as_dict(ar.get("totals"))
    coll = _as_dict(pack.get("collections_by_tender"))
    bank = _as_dict(pack.get("bank_ledger"))
    uncl = _as_dict(pack.get("uncleared_deposits"))
    accounts = _as_list(bank.get("accounts"))

    # Property & Window
    sec = _append_typed_row(ws, ["Property & Reporting Window", "", ""])
    _style_section_row(ws, sec, 3)
    _append_typed_row(
        ws,
        [
            "Property",
            f"{pack.get('property_name', '')} ({pack.get('property_id', '')})",
            f"Currency: {pack.get('currency', 'USD')} | Locale: {pack.get('locale', 'en-US')}",
        ],
    )
    _append_typed_row(
        ws,
        [
            "Date Range",
            f"{pack.get('from_date', '')} to {pack.get('to_date', '')}",
            f"{len(_as_list(pack.get('months')))} month(s)",
        ],
    )
    _append_typed_row(
        ws,
        [
            "Stale Deposit Threshold (Days)",
            pack.get("stale_days_threshold", 5),
            "Deposits older than threshold flagged stale",
        ],
        int_cols={2},
    )

    # AR Tie-Out
    ws.append(["", "", ""])
    sec = _append_typed_row(ws, ["Schedule 1 — AR Sub-Ledger vs. GL Control Tie-Out", "", ""])
    _style_section_row(ws, sec, 3)
    _append_typed_row(
        ws, ["AR Sub-Ledger Opening Balance", ar_tot.get("opening_balance"), "Point-in-time prior to from_date"], money_cols={2}
    )
    _append_typed_row(
        ws, ["Period AR Charges (Invoices)", ar_tot.get("charges"), "Non-void invoices in window"], money_cols={2}
    )
    _append_typed_row(
        ws, ["Period AR Collections (Receipts)", ar_tot.get("collections"), "Receipts applied in window"], money_cols={2}
    )
    _append_typed_row(
        ws, ["Period Adjustments", ar_tot.get("adjustments"), "Credit memos / write-offs"], money_cols={2}
    )
    r_sub = _append_typed_row(
        ws, ["AR Sub-Ledger Closing Balance", ar_tot.get("closing_balance"), "As of to_date"], money_cols={2}
    )
    _style_total_row(ws, r_sub, 3, money_cols={2})

    gl_code = ar.get("gl_ar_account_code")
    _append_typed_row(
        ws,
        [
            f"GL AR Control Closing Balance ({gl_code or 'No Active Chart'})",
            ar.get("gl_ar_closing_balance"),
            "Net GL Debits - Credits through to_date",
        ],
        money_cols={2},
    )
    r_var = _append_typed_row(
        ws,
        [
            "AR Control Variance (Sub-Ledger - GL)",
            ar.get("ar_control_variance"),
            "Zero indicates clean tie-out",
        ],
        money_cols={2},
    )
    var_num = _as_float(ar.get("ar_control_variance"))
    if var_num is not None and abs(var_num) > 0.01:
        for c_idx in range(1, 4):
            ws.cell(row=r_var, column=c_idx).fill = _ALERT_FILL
            ws.cell(row=r_var, column=c_idx).font = _ALERT_FONT
    else:
        _style_total_row(ws, r_var, 3, money_cols={2})

    _append_typed_row(
        ws,
        [
            "PMS AR Ledger Balance (Reference)",
            ar.get("pms_ar_ledger_balance"),
            "Latest PMS trial-balance AR_LEDGER fact <= to_date",
        ],
        money_cols={2},
    )

    # Collections Summary
    ws.append(["", "", ""])
    sec = _append_typed_row(ws, ["Schedule 2 — Collections by Tender", "", ""])
    _style_section_row(ws, sec, 3)
    _append_typed_row(
        ws, ["Total PMS Collections", coll.get("total_collections"), "All settlement tenders"], money_cols={2}
    )
    _append_typed_row(
        ws, ["Cash & Card Collections (Excl. Direct Bill)", coll.get("cash_and_card_total"), "Expected bankable inflows"], money_cols={2}
    )
    _append_typed_row(
        ws, ["Direct Bill / City Ledger Transfers", coll.get("direct_bill_total"), "Billed to AR accounts"], money_cols={2}
    )
    r_mbi = _append_typed_row(
        ws, ["Matched Bank Inflows (Period)", coll.get("matched_bank_inflows"), "Matched bank deposits in window"], money_cols={2}
    )
    _style_total_row(ws, r_mbi, 3, money_cols={2})

    # Bank Summary
    ws.append(["", "", ""])
    sec = _append_typed_row(ws, ["Schedule 3 — Bank Account Ledger", "", ""])
    _style_section_row(ws, sec, 3)
    _append_typed_row(ws, ["Linked Bank Accounts", len(accounts), "Property-linked accounts"], int_cols={2})
    _append_typed_row(ws, ["Total Bank Deposits (Posted)", bank.get("total_deposits"), "In window"], money_cols={2})
    _append_typed_row(ws, ["Total Bank Withdrawals (Posted)", bank.get("total_withdrawals"), "In window"], money_cols={2})
    r_bnet = _append_typed_row(ws, ["Net Bank Cash Flow (Posted)", bank.get("net_change"), "Deposits - Withdrawals"], money_cols={2})
    _style_total_row(ws, r_bnet, 3, money_cols={2})

    # Uncleared Summary
    ws.append(["", "", ""])
    sec = _append_typed_row(ws, ["Schedule 4 — Uncleared & Stale Deposits", "", ""])
    _style_section_row(ws, sec, 3)
    _append_typed_row(ws, ["Book Deposits in Transit", uncl.get("total_uncleared_book"), "GL cash/card debits not cleared on bank"], money_cols={2})
    _append_typed_row(ws, ["Bank Unmatched Deposits", uncl.get("total_uncleared_bank"), "Bank inflows not matched to books"], money_cols={2})
    _append_typed_row(ws, ["Stale Deposits Count", uncl.get("stale_count", 0), f"Older than {pack.get('stale_days_threshold', 5)} days"], int_cols={2})
    r_st = _append_typed_row(ws, ["Stale Deposits Total", uncl.get("stale_total"), "Requires immediate follow-up"], money_cols={2})
    stale_cnt = uncl.get("stale_count")
    if isinstance(stale_cnt, int) and stale_cnt > 0:
        for c_idx in range(1, 4):
            ws.cell(row=r_st, column=c_idx).fill = _ALERT_FILL
            ws.cell(row=r_st, column=c_idx).font = _ALERT_FONT
    else:
        _style_total_row(ws, r_st, 3, money_cols={2})
    _append_typed_row(ws, ["Cash Pending Deposit", uncl.get("cash_pending_total"), "Cash/check deposit transit"], money_cols={2})
    _append_typed_row(ws, ["Card / OTA Settlement Timing", uncl.get("card_ota_timing_total"), "Processor / OTA settlement lag"], money_cols={2})
    _append_typed_row(ws, ["Unclassified Bank Deposits", uncl.get("unclassified_bank_total"), "Unmatched bank credits"], money_cols={2})

    _autofit_and_freeze(ws, "A2")


# =============================================================================
# SHEET 2: AR ACTIVITY ROLL-FORWARD
# =============================================================================


def _build_ar_rollforward_sheet(wb: Workbook, pack: dict[str, object]) -> None:
    ws = wb.create_sheet(title="AR Activity Roll-Forward")
    headers = [
        "Customer Name",
        "Account Code",
        "Opening Balance",
        "Charges",
        "Collections",
        "Adjustments",
        "Closing Balance",
    ]
    ws.append(headers)
    _style_header_row(ws, 1, len(headers))

    ar = _as_dict(pack.get("ar_rollforward"))
    customers = _as_list(ar.get("customers"))
    money_cols = {3, 4, 5, 6, 7}

    for cust_raw in customers:
        c = _as_dict(cust_raw)
        _append_typed_row(
            ws,
            [
                c.get("account_name", ""),
                c.get("account_code") or "",
                c.get("opening_balance"),
                c.get("charges"),
                c.get("collections"),
                c.get("adjustments"),
                c.get("closing_balance"),
            ],
            money_cols=money_cols,
        )

    totals = _as_dict(ar.get("totals"))
    r_tot = _append_typed_row(
        ws,
        [
            "Total AR Sub-Ledger",
            "",
            totals.get("opening_balance", "0.00"),
            totals.get("charges", "0.00"),
            totals.get("collections", "0.00"),
            totals.get("adjustments", "0.00"),
            totals.get("closing_balance", "0.00"),
        ],
        money_cols=money_cols,
    )
    _style_total_row(ws, r_tot, len(headers), money_cols=money_cols)

    # Control Tie-Out Block
    ws.append([""] * len(headers))
    sec = _append_typed_row(ws, ["GL AR Control Tie-Out (as of to_date)", "", "", "", "", "", ""])
    _style_section_row(ws, sec, len(headers))

    gl_code = ar.get("gl_ar_account_code")
    _append_typed_row(
        ws,
        [
            "GL AR Control Closing Balance",
            gl_code or "N/A",
            None,
            None,
            None,
            None,
            ar.get("gl_ar_closing_balance"),
        ],
        money_cols={7},
    )
    r_var = _append_typed_row(
        ws,
        [
            "AR Control Variance (Sub-Ledger - GL)",
            "",
            None,
            None,
            None,
            None,
            ar.get("ar_control_variance"),
        ],
        money_cols={7},
    )
    _style_total_row(ws, r_var, len(headers), money_cols={7})
    _append_typed_row(
        ws,
        [
            "PMS AR Ledger Closing Balance",
            "AR_LEDGER",
            None,
            None,
            None,
            None,
            ar.get("pms_ar_ledger_balance"),
        ],
        money_cols={7},
    )

    _autofit_and_freeze(ws, "A2")


# =============================================================================
# SHEET 3: COLLECTIONS BY TENDER
# =============================================================================


def _build_collections_sheet(wb: Workbook, pack: dict[str, object]) -> None:
    ws = wb.create_sheet(title="Collections by Tender")
    months = [str(m) for m in _as_list(pack.get("months"))]
    headers = ["Tender", "Sub-Category", "GL Account", *months, "Period Total"]
    ws.append(headers)
    _style_header_row(ws, 1, len(headers))

    money_cols = set(range(4, len(headers) + 1))
    coll = _as_dict(pack.get("collections_by_tender"))
    rows = _as_list(coll.get("rows"))

    month_totals: dict[str, Decimal] = {m: Decimal("0") for m in months}
    for row_raw in rows:
        r = _as_dict(row_raw)
        monthly = _as_dict(r.get("monthly"))
        m_vals: list[object] = []
        for m in months:
            val_s = monthly.get(m, "0.00")
            m_vals.append(val_s)
            try:
                month_totals[m] += Decimal(str(val_s))
            except Exception:
                pass
        _append_typed_row(
            ws,
            [
                r.get("tender", ""),
                r.get("sub_category", ""),
                r.get("gl_account_code") or "",
                *m_vals,
                r.get("total", "0.00"),
            ],
            money_cols=money_cols,
        )

    r_tot = _append_typed_row(
        ws,
        [
            "Total Collections",
            "",
            "",
            *[str(month_totals[m]) for m in months],
            coll.get("total_collections", "0.00"),
        ],
        money_cols=money_cols,
    )
    _style_total_row(ws, r_tot, len(headers), money_cols=money_cols)

    ws.append([""] * len(headers))
    blank_months: list[object] = [None] * len(months)
    _append_typed_row(
        ws,
        [
            "Cash & Card Subtotal (Excl. Direct Bill)",
            "",
            "",
            *blank_months,
            coll.get("cash_and_card_total", "0.00"),
        ],
        money_cols={len(headers)},
    )
    _append_typed_row(
        ws,
        [
            "Direct Bill / City Ledger Subtotal",
            "",
            "",
            *blank_months,
            coll.get("direct_bill_total", "0.00"),
        ],
        money_cols={len(headers)},
    )
    r_mbi = _append_typed_row(
        ws,
        [
            "Matched Bank Inflows (Period)",
            "",
            "",
            *blank_months,
            coll.get("matched_bank_inflows", "0.00"),
        ],
        money_cols={len(headers)},
    )
    _style_total_row(ws, r_mbi, len(headers), money_cols={len(headers)})

    _autofit_and_freeze(ws, "A2")


# =============================================================================
# SHEET 4: BANK ACCOUNT LEDGER
# =============================================================================


def _build_bank_ledger_sheet(wb: Workbook, pack: dict[str, object]) -> None:
    ws = wb.create_sheet(title="Bank Account Ledger")
    headers = [
        "Bank Account",
        "Date",
        "Description",
        "Merchant",
        "Deposit",
        "Withdrawal",
        "Net Amount",
        "Running Balance",
        "Pending",
        "Status",
        "Match Kind",
        "Match Ref",
        "Notes",
    ]
    ws.append(headers)
    _style_header_row(ws, 1, len(headers))

    money_cols = {5, 6, 7, 8}
    bank = _as_dict(pack.get("bank_ledger"))
    accounts = _as_list(bank.get("accounts"))

    for acct_raw in accounts:
        acct = _as_dict(acct_raw)
        mask = acct.get("mask")
        acct_label = f"{acct.get('name', '')}" + (f" (••••{mask})" if mask else "")
        gl_note = f"GL {acct.get('gl_account_code')}" if acct.get("gl_account_code") else ""

        r_open = _append_typed_row(
            ws,
            [
                acct_label,
                pack.get("from_date", ""),
                f"Opening Balance ({acct.get('opening_basis', '')})",
                "",
                None,
                None,
                None,
                acct.get("opening_balance", "0.00"),
                "",
                "",
                "",
                "",
                gl_note,
            ],
            money_cols={8},
        )
        _style_section_row(ws, r_open, len(headers))

        for txn_raw in _as_list(acct.get("transactions")):
            t = _as_dict(txn_raw)
            _append_typed_row(
                ws,
                [
                    acct_label,
                    t.get("posted_date", ""),
                    t.get("name", ""),
                    t.get("merchant_name") or "",
                    t.get("deposit", "0.00"),
                    t.get("withdrawal", "0.00"),
                    t.get("net_amount", "0.00"),
                    t.get("running_balance", "0.00"),
                    "Yes" if t.get("pending") else "No",
                    t.get("status", ""),
                    t.get("match_kind") or "",
                    t.get("target_ref") or "",
                    t.get("notes") or "",
                ],
                money_cols=money_cols,
            )

        summary_desc = (
            f"Matched: {acct.get('matched_count', 0)}, "
            f"Unmatched: {acct.get('unmatched_count', 0)}, "
            f"Excluded: {acct.get('excluded_count', 0)}, "
            f"Pending: {acct.get('pending_count', 0)}"
        )
        r_close = _append_typed_row(
            ws,
            [
                f"{acct_label} — Closing",
                pack.get("to_date", ""),
                summary_desc,
                "",
                acct.get("total_deposits", "0.00"),
                acct.get("total_withdrawals", "0.00"),
                acct.get("net_change", "0.00"),
                acct.get("closing_balance", "0.00"),
                "",
                "",
                "",
                "",
                "",
            ],
            money_cols=money_cols,
        )
        _style_total_row(ws, r_close, len(headers), money_cols=money_cols)

    r_grand = _append_typed_row(
        ws,
        [
            "All Bank Accounts — Period Totals",
            "",
            "",
            "",
            bank.get("total_deposits", "0.00"),
            bank.get("total_withdrawals", "0.00"),
            bank.get("net_change", "0.00"),
            None,
            "",
            "",
            "",
            "",
            "",
        ],
        money_cols={5, 6, 7},
    )
    _style_total_row(ws, r_grand, len(headers), money_cols={5, 6, 7})

    _autofit_and_freeze(ws, "A2")


# =============================================================================
# SHEET 5: UNCLEARED DEPOSITS
# =============================================================================


def _build_uncleared_sheet(wb: Workbook, pack: dict[str, object]) -> None:
    ws = wb.create_sheet(title="Uncleared Deposits")
    headers = [
        "Side",
        "Date",
        "Days Outstanding",
        "Stale",
        "Classification",
        "GL Account",
        "Source",
        "Reference",
        "Description",
        "Pending",
        "Amount",
    ]
    ws.append(headers)
    _style_header_row(ws, 1, len(headers))

    uncl = _as_dict(pack.get("uncleared_deposits"))
    items = _as_list(uncl.get("items"))

    for item_raw in items:
        it = _as_dict(item_raw)
        side_label = (
            "Book Deposit in Transit"
            if it.get("side") == "book_deposit_in_transit"
            else "Bank Unmatched Deposit"
        )
        cls_map = {
            "cash_pending_deposit": "Cash Pending Deposit",
            "card_ota_settlement_timing": "Card / OTA Settlement Timing",
            "unclassified_bank_deposit": "Unclassified Bank Deposit",
        }
        cls_label = cls_map.get(str(it.get("classification", "")), str(it.get("classification", "")))
        r_idx = _append_typed_row(
            ws,
            [
                side_label,
                it.get("date", ""),
                it.get("days_outstanding", 0),
                "STALE" if it.get("is_stale") else "Current",
                cls_label,
                it.get("account_code") or "",
                it.get("source_type", ""),
                it.get("reference", ""),
                it.get("memo") or "",
                "Yes" if it.get("pending") else "No",
                it.get("amount", "0.00"),
            ],
            money_cols={11},
            int_cols={3},
        )
        if it.get("is_stale"):
            ws.cell(row=r_idx, column=4).fill = _ALERT_FILL
            ws.cell(row=r_idx, column=4).font = _ALERT_FONT

    # Summary & Aging Bucket Block
    ws.append([""] * len(headers))
    sec = _append_typed_row(ws, ["Uncleared Deposits Summary & Aging Buckets"] + [""] * (len(headers) - 1))
    _style_section_row(ws, sec, len(headers))

    summary_rows: list[tuple[str, object]] = [
        ("Total Book Deposits in Transit", uncl.get("total_uncleared_book", "0.00")),
        ("Total Bank Unmatched Deposits", uncl.get("total_uncleared_bank", "0.00")),
        ("Stale Deposits Total", uncl.get("stale_total", "0.00")),
        ("Cash Pending Deposit", uncl.get("cash_pending_total", "0.00")),
        ("Card / OTA Settlement Timing", uncl.get("card_ota_timing_total", "0.00")),
        ("Unclassified Bank Deposits", uncl.get("unclassified_bank_total", "0.00")),
    ]
    for label, val in summary_rows:
        r_s = _append_typed_row(
            ws,
            [label, "", None, "", "", "", "", "", "", "", val],
            money_cols={11},
        )
        if label == "Stale Deposits Total":
            _style_total_row(ws, r_s, len(headers), money_cols={11})

    buckets = _as_dict(uncl.get("aging_buckets"))
    for label, key in (
        ("Aging Bucket: 0–5 Days", "0_5_days"),
        ("Aging Bucket: 6–15 Days", "6_15_days"),
        ("Aging Bucket: 16–30 Days", "16_30_days"),
        ("Aging Bucket: 31+ Days", "31_plus_days"),
    ):
        _append_typed_row(
            ws,
            [label, "", None, "", "", "", "", "", "", "", buckets.get(key, "0.00")],
            money_cols={11},
        )

    _autofit_and_freeze(ws, "A2")


# =============================================================================
# PUBLIC RENDERER ENTRY POINT
# =============================================================================


def render_reconciliation_xlsx(pack: dict[str, object]) -> bytes:
    """Render the 5-tab CPA Reconciliation Pack Excel workbook from `pack`."""
    wb = Workbook()
    default_ws = wb.active

    _build_executive_summary(wb, pack)
    _build_ar_rollforward_sheet(wb, pack)
    _build_collections_sheet(wb, pack)
    _build_bank_ledger_sheet(wb, pack)
    _build_uncleared_sheet(wb, pack)

    if default_ws is not None:
        wb.remove(default_ws)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
