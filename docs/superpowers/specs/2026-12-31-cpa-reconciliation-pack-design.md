# CPA / Accountant Reconciliation Pack & Proactive Variance Detectors — Design Spec

> **Date:** 2026-12-31
> **Status:** Reviewed & Ready for Implementation
> **Alembic Migration:** None required (all underlying tables — `ar_account`, `ar_invoice`, `ar_receipt`, `usali_financial_fact`, `usali_ledger_balance_fact`, `bank_account`, `bank_transaction`, `bank_match`, `journal_entry`, `journal_line`, `gl_account` — already exist with FORCE `org_wall` RLS!).

---

## 1. Objective & Real-World Problem Statement

External hotel accountants routinely send month-end reconciliation requests when QuickBooks/GL Accounts Receivable diverges from property records (e.g., a real-world `$119,588.39` AR variance) asking for four exact schedules:
1. **Customer-wise AR Activity Roll-Forward (`Opening + Charges − Collections ± Adjustments = Closing`)** tied to the GL AR Control (`1200` `ar_clearing`) balance.
2. **Collection Breakdown by Tender** (Cash, Check, Visa, MasterCard, American Express, Discover, Electronic/Processor, Direct Bill, Other) by month and period total from PMS Settlement facts.
3. **Detailed Bank Account Ledger** (chronological deposits, withdrawals, running balance, cleared/matched status, and linked GL/PMS reference per bank account).
4. **Uncleared & Stale Deposits Schedule** (both book-side Deposits-in-Transit on Cash `1000` / Card Clearing `1100` / linked bank GL accounts not matched to a bank deposit, AND bank-side unmatched inflows, aged in days as of `to_date` and classified into **Cash Pending Deposit** vs. **Card / OTA Settlement Timing**).

Plus **two proactive detectors in `src/usali/anomalies.py`** so AR-vs-GL drift and stale uncleared deposits (>5 days) trigger an alert in **week 1**, not 11 months later.

---

## 2. Backend Architecture (`src/usali/`)

### 2.1 Pure Service Module: `src/usali/reconciliation_pack.py`
All arithmetic uses exact `Decimal` (2dp formatted via `_fmt` on JSON wire; numeric `float` with Excel currency `number_format` in `.xlsx` so CPA formulas work live).

1. **Schedule 1 — Customer-wise AR Activity Roll-Forward & GL Control Tie-Out (`build_ar_rollforward`):**
   - Point-in-time across `[from_date, to_date]` for `property_id`:
     - Loads all `ArAccount` rows for `property_id` (ordered by `account_name`).
     - Loads all `ArInvoice` rows for `property_id` where `status != 'void'` (includes `open`, `partial`, AND `paid` so invoices paid *after* `to_date` stay accurately open as of `to_date`!).
     - Loads all `ArReceipt` rows joined to non-void `ArInvoice` for `property_id`.
     - Per customer (`ArAccount`):
       - `opening_balance = SUM(invoice.amount where invoice_date < from_date) - SUM(receipt.amount where receipt_date < from_date)`
       - `charges = SUM(invoice.amount where from_date <= invoice_date <= to_date)`
       - `collections = SUM(receipt.amount where from_date <= receipt_date <= to_date)`
       - `adjustments = Decimal("0.00")` (explicit column preserved for CPA parity; any future credit memos/write-offs slot here)
       - `closing_balance = opening_balance + charges - collections + adjustments`
       - `monthly_breakdown`: list of `{month: "YYYY-MM", charges, collections}` for every month in `[from_date, to_date]` with activity (plus zero-filled months in range).
     - **Control Tie-Out (as of `to_date`):**
       - `subledger_closing_total = SUM(closing_balance)`
       - `gl_ar_account_code`: resolved via `gl_posting.role_account(session, "ar_clearing")` (catching `SystemRoleMissingError` -> `None` when no active chart).
       - `gl_ar_closing_balance`: `SUM(Debit) - SUM(Credit)` on `JournalLine` joined to `JournalEntry` where `property_id == property_id`, `account_code == gl_ar_account_code`, `business_date <= to_date` (reversals net cleanly!). `None` when no active chart.
       - `ar_control_variance`: `subledger_closing_total - gl_ar_closing_balance` when GL balance exists, else `None`.
       - `pms_ar_ledger_balance`: latest `UsaliLedgerBalanceFact` (`ledger_code == "AR_LEDGER"`, `kind == "balance"`, `business_date <= to_date`) if present, else `None`.

2. **Schedule 2 — Collections by Tender (`build_collections_by_tender`):**
   - Queries `UsaliFinancialFact` where `property_id == property_id`, `from_date <= business_date <= to_date`, and `usali_major_category == reporting.SETTLEMENTS_MAJOR` (`"Settlements"`).
   - **Sign convention:** Settlements are stored negative in `UsaliFinancialFact.amount` (`gl_posting.py:291`), so `collected = -Decimal(str(fact.amount))` nets collections against refunds/paid-outs accurately.
   - Normalizes each line into clear CPA tender buckets (retaining exact `sub_category`, `line_item`, `gl_account_code`):
     - `Cash` (`sub == "Cash"` and `"check"` not in line lower and `"bank"` not in line lower)
     - `Check` (`"check"` in line lower)
     - `Bank Transfer / EFT` (`"bank"` or `"eft"` in line lower or `sub == "Electronic"`)
     - `Visa`, `MasterCard` (`"mastercard"` or `"master card"`), `American Express` (`"american express"` or `"amex"`), `Discover`, `Other Credit Card` (under `sub in ("Credit Card", "Payment Processor")`)
     - `Direct Bill / City Ledger` (`sub == "Direct Bill"`)
     - `Other / Adjustments` (fallback)
   - Outputs per-tender rows with `tender`, `sub_category`, `gl_account_code`, `monthly: dict[str, str]` (`"YYYY-MM"` -> `"1234.56"`), and `total`, plus `total_collections`, `cash_and_card_total` (excluding Direct Bill), and `direct_bill_total`, plus `matched_bank_inflows` total (joined `BankTransaction` → `BankAccount` filtered by `BankAccount.property_id == property_id`, `amount > 0`, `status == "matched"`, `from_date <= posted_date <= to_date`) for instant comparison.

3. **Schedule 3 — Detailed Bank Account Ledger (`build_bank_ledger`):**
   - Queries `BankAccount` where `property_id == property_id` (ordered by `name`, `bank_account_id`).
   - For each account:
     - Computes `opening_balance`: when `acct.balance_as_of is not None` (`opening_basis = "bank_balance_derived"`), works back from `Decimal(str(acct.current_balance))` across non-pending (`pending == False`) transactions `>= from_date`; otherwise (`opening_basis = "transaction_cumulative"`), sums non-pending transactions `< from_date`.
     - Loads all `BankTransaction` rows in `[from_date, to_date]` ordered by `(posted_date, bank_txn_id)` with optional joined `BankMatch` (`match_kind`, `target_ref`, `notes`).
     - Each row carries: `bank_txn_id`, `posted_date`, `name`, `merchant_name`, `deposit` (`amount` if `amount > 0` else `"0.00"`), `withdrawal` (`abs(amount)` if `amount < 0` else `"0.00"`), `net_amount`, `running_balance`, `pending`, `status` (`unmatched | matched | excluded`), `match_kind`, `target_ref`, `notes`.
     - Account summary: `total_deposits`, `total_withdrawals`, `net_change`, `matched_count`, `unmatched_count`, `excluded_count`, `pending_count`.

4. **Schedule 4 — Uncleared & Stale Deposits Aging (`build_uncleared_deposits`):**
   - Evaluates as of `to_date` with `stale_days: int = 5` (configurable, default 5 days):
   - **Source A — Book-side Deposits in Transit (GL cash/card debits not yet cleared on bank):**
     - Determines excluded control codes dynamically via `gl_posting.role_account(session, "ar_clearing")` and `role_account(session, "guest_ledger_clearing")` (fallback `{"1200", "1210"}`), and cash/clearing codes = `(linked BankAccount.gl_account_code set ∪ {"1000", "1100"}) - excluded_codes`.
     - Loads non-reversed `JournalEntry` + `JournalLine` for `property_id` (`JournalEntry.reversal_of.is_(None)`, `entry_id` not in property-scoped `reversed_ids`, `JournalEntry.business_date <= to_date`, `JournalLine.posting == "Debit"`, `JournalLine.account_code.in_(clearing_codes)`).
     - Loads all `BankMatch.target_ref` values for the org + property-scoped `ArReceipt.journal_entry_id` where `property_id == property_id` and `bank_txn_id.is_not(None)`.
     - **CRITICAL partial-day & multi-tender clearing:** Because `gl_posting.py` aggregates multiple settlement facts sharing a `gl_account_code` into ONE `JournalLine` (`fact_id=None`), for `entry.source_type == "pms_daily"` debit lines (when `f"je:{entry.entry_id}"` is NOT in `matched_refs`):
       - Batch-load underlying `UsaliFinancialFact` rows for `(property_id, business_date <= to_date, usali_major_category == SETTLEMENTS_MAJOR, gl_account_code.in_(clearing_codes))` grouped by `(business_date, gl_account_code)`.
       - If underlying settlement facts exist for `(entry.business_date, line.account_code)`: mark each fact cleared if `f"settlement:{property_id}:{bdate}:fact:{f.fact_id}" in matched_refs` OR (`f.usali_sub_category == "Credit Card"` and `f"settlement:{property_id}:{bdate}:credit_card_batch" in matched_refs`). Emit one uncleared item for each remaining unmatched negative-amount settlement fact (`amt = -Decimal(str(f.amount)) > 0`), classifying `"cash_pending_deposit"` when `f.usali_sub_category == "Cash"` or `"cash"`/`"check"` in `f.usali_line_item.lower()` (and not `"bank transfer"`), else `"card_ota_settlement_timing"`.
       - Fall back to the raw `JournalLine` only when no underlying settlement facts exist for that `(business_date, account_code)` (e.g., manually seeded JEs).
     - For `entry.source_type == "ar_receipt"`: cleared if `f"je:{entry.entry_id}" in matched_refs` OR `entry.entry_id in linked_ar_receipt_je_ids`.
     - For any other source: cleared if `f"je:{entry.entry_id}" in matched_refs`.
   - **Source B — Bank-side Unmatched Deposits (bank inflows not matched to books):**
     - Queries `BankTransaction` joined to `BankAccount` (`property_id == property_id`) where `amount > 0`, `status == "unmatched"`, `posted_date <= to_date`.
     - Classifies `"cash_pending_deposit"` if `"cash"` / `"branch"` / `"atm"` / `"deposit"` in description and not card/merchant keywords, else `"card_ota_settlement_timing"` if card/processor/OTA keywords (`visa`, `mastercard`, `amex`, `discover`, `stripe`, `adyen`, `shift4`, `elavon`, `worldpay`, `booking`, `expedia`, `airbnb`, `merchant`), else `"unclassified_bank_deposit"`.
     - Emits with `side: "bank_unmatched_deposit"`, `days_outstanding = (to_date - txn.posted_date).days`, `is_stale = days_outstanding > stale_days`, `pending = txn.pending`.
   - Summary totals: `total_uncleared_book`, `total_uncleared_bank`, `stale_count`, `stale_total`, `cash_pending_total`, `card_ota_timing_total`, `aging_buckets` (`0_5_days`, `6_15_days`, `16_30_days`, `31_plus_days`).

### 2.2 Excel Renderer: `src/usali/reconciliation_render.py`
- Builds a polished 5-tab `openpyxl` workbook (Summary + the 4 exact accountant tabs):
  1. `Executive Summary` — Property, Date Range, Currency, AR Sub-Ledger vs. GL Control (`1200`) Tie-Out, Collections Summary, Bank Accounts Summary, Uncleared & Stale Deposits Summary.
  2. `AR Activity Roll-Forward` — Customer-wise Opening, Charges, Collections, Adjustments, Closing + Totals row + GL Control tie-out block.
  3. `Collections by Tender` — Tender × Month pivot + Period Total + Matched Bank Inflows comparison.
  4. `Bank Account Ledger` — Per-account header + Date, Account, Description, Deposit, Withdrawal, Running Balance, Status, Match Ref.
  5. `Uncleared Deposits` — Side, Date, Days Outstanding, Stale Flag, Classification, Account/Ref, Description, Amount + Aging Bucket summary.
- Uses numeric `float` values with accounting Excel number format (`#,##0.00;(#,##0.00);"-"`) + bold dark slate headers (`#1E293B`), teal accent totals (`#EEF7F5`), frozen top header panes, and auto-fitted column widths!
- Formula injection neutralization on all text cells (`=`, `+`, `-`, `@` prefixed with `'`).

### 2.3 API Endpoint (`src/usali/packet_api.py`)
- Add `GET /api/reports/reconciliation-pack` on existing `packet_api.router` (`/api/reports`, already mounted with `operator_gates`):
  - Params: `property_id: str = Query(min_length=1, max_length=50)`, `from_date: date`, `to_date: date`, `format: Literal["json", "xlsx"] = "json"`, `stale_days: int = Query(default=5, ge=1, le=90)`.
  - Validation: `422` if `from_date > to_date` or range > 366 days.
  - Auth: `require_operator` + `_require_readable_property(session, resolve_scope(principal, session), property_id)`.
  - Audit: emits `AuditEvent(actor_subject=principal.subject[:64], action="reconciliation_pack_exported", resource_type="property", resource_id=property_id[:64])`.
  - `format=json` returns the full structured JSON payload; `format=xlsx` returns `Response(content=xlsx_bytes, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", headers={"Content-Disposition": f'attachment; filename="reconciliation_pack_{safe_prop}_{from_date}_{to_date}.xlsx"'})`.

### 2.4 Proactive Anomaly Detectors (`src/usali/anomalies.py`)
- Add Detector 7 inside `build_anomaly_radar(session, property_id, as_of_date, ...)`:
  1. **AR Sub-Ledger vs. GL Control (`1200`) Variance (`recon-ar-control-variance-{as_of_date}`):**
     - Runs only when `gl_ar_closing_balance is not None` AND `(subledger_closing_total != 0 or gl_ar_closing_balance != 0)` (no false positives on empty properties per ADR-010!).
     - Triggers when `abs(ar_control_variance) > Decimal("0.01")`: `severity = "critical"` if `abs(var) >= Decimal("1000")` else `"warning"`, `category = "Reconciliation"`, `deep_link = "/reports"`, clear `title`, `detail`, `metric_label`, `ask_prompt`.
  2. **Stale Uncleared Deposits (`recon-stale-deposits-{as_of_date}`):**
     - Triggers when `uncleared.stale_count > 0` (`days_outstanding > 5` as of `as_of_date`): `severity = "critical"` if any deposit is `> 15` days old or `stale_total >= Decimal("5000")` else `"warning"`, `category = "Reconciliation"`, `deep_link = "/reports"`, breaking out `cash_pending_total` vs. `card_ota_timing_total` in `detail`.
  - **CRITICAL Grounding Invariant:** Record ALL cited dollar figures, counts, and max days outstanding in `facts["reconciliation_pack"]` (`subledger_closing_total`, `gl_ar_closing_balance`, `ar_control_variance`, `abs_ar_control_variance`, `stale_count`, `stale_total`, `cash_pending_total`, `card_ota_timing_total`, `max_days_outstanding`, `stale_days_threshold`), format money with `_fmt_money(..., currency=prop_currency, locale=prop_locale)`, and expose `"reconciliation_pack": radar.facts.get("reconciliation_pack")` in `src/usali/ai_tools.py:tool_anomalies_and_open_items` so `verify_grounding` stays `True`!

---

## 3. Frontend UI (`frontend/`)
- **`frontend/src/api/types.ts`:** Add `ReconciliationPackResponse`, `ArRollforwardCustomer`, `TenderCollectionRow`, `BankLedgerAccount`, `UnclearedDepositItem`.
- **`frontend/src/api/client.ts`:** Add `getReconciliationPack(params: { property_id: string; from_date: string; to_date: string; stale_days?: number }): Promise<ReconciliationPackResponse>` and `downloadReconciliationPackXlsx(params: { property_id: string; from_date: string; to_date: string; stale_days?: number }): Promise<{ blob: Blob; filename: string }>`.
- **`frontend/src/pages/ReportsPage.tsx`:**
  - Add a dedicated **`AccountantReconciliationPackCard`** (`<section role="region" aria-label="Accountant reconciliation pack">`) — separate from the existing `Accounts receivable` section so `ReportsPage.test.tsx:96-98` stays untouched!
  - Includes:
    - Date range inputs (`Reconciliation from`, `Reconciliation to` — defaulting to YTD / selected month range, distinct labels from `ReportingPacketCard`'s inputs!).
    - **Preview Reconciliation** button (loads `getReconciliationPack` on click — NOT auto-fetched on initial render so existing `ReportsPage.test.tsx` tests never fail from unmocked fetches!) AND **Download Reconciliation Excel (.xlsx)** button (`downloadReconciliationPackXlsx`).
    - When previewed: renders a crisp 4-KPI tie-out strip (**AR Sub-Ledger vs. GL Control Variance**, **Total Collections by Tender**, **Bank Ledger Net**, **Stale Uncleared Deposits >5d**) plus tabbed preview tables (`AR Roll-Forward`, `Collections by Tender`, `Bank Ledger`, `Uncleared Deposits`).
- **`frontend/src/pages/ArApPage.tsx`:**
  - Add a clean secondary **Download CPA Reconciliation (.xlsx)** button on the AR (`ReceivablesPanel`) header (visible to all operators, triggers `downloadReconciliationPackXlsx` for YTD through today) so owners/accountants can grab it right from AR/AP as well!
- **Tests:** Update `ReportsPage.test.tsx` and `ArApPage.test.tsx` mocks (`getReconciliationPack`, `downloadReconciliationPackXlsx`) and add thorough unit tests for previewing all 4 schedules, AR variance display, stale deposits alert badges, and Excel download!

---

## 4. Verification & Acceptance Criteria
1. **Backend:** `pytest tests/test_reconciliation_pack.py tests/test_packet.py tests/test_ai_copilot.py tests/test_pilot_polish.py tests/test_arap.py tests/test_bank_reconciliation.py tests/test_cpa_pack.py` — verifies exact AR roll-forward math across mid-period invoices/post-cutoff receipts, GL `1200` tie-out variance, tender breakdown sign netting, bank ledger running balance, book-vs-bank uncleared deposit detection & stale aging, valid 5-tab `openpyxl` `.xlsx` parsing, proactive anomaly detectors with `grounding_verified == True`, and `ruff check` + `mypy --strict` clean.
2. **Frontend:** `npx vitest run`, `npm run lint`, and `npm run build` all pass cleanly.
