# OH-29 — Basic Receivables & Payables (AR/AP) (Design)

**Date:** 2026-12-06
**Branch:** `feat/oh29-ar-ap`
**Roadmap ID:** `OH-29`

## 1. Goal & Build-vs-Integrate Boundary

Deliver city-ledger Accounts Receivable (customer accounts, aging, receipt application, PMS city-ledger mirror) and Accounts Payable (vendor master, USALI-coded multi-line bills, approval workflow, payment recording, aging) integrated directly into the OH general ledger (OH-27), bank transactions (OH-28), and budget variance (OH-8).

Per `docs/reference/build-vs-integrate.md`:
- **OH owns:** USALI/GL coding, sub-ledger aging, approval state, and double-entry GL journal effects.
- **Explicitly excluded:** OCR invoice capture, ACH/wire/check payment execution rails, and vendor bank/routing numbers.

## 2. GL Chart & Schema (`t1a0arap`, revises `s1a0budget`)

- **Chart template (`mapping/gl_accounts_usali.yaml`):**
  - Add `2000 Accounts Payable` (`account_type: liability`, `system_role: accounts_payable`).
  - Tag `1200 Accounts Receivable Clearing` with `system_role: ar_clearing` (preserving `usali_major_category: "Settlements"` and `usali_schedule_id: null` so `sos_journal_parity` stays untouched).
- **7 `OrgScoped` FORCE-RLS tables** (`org_wall` policy, composite `(org_id, ...)` FKs, registered across all 5 RLS inventory suites; `ar_receipt` and `ap_payment` also **append-only by grant** via `REVOKE UPDATE, DELETE FROM usali_app`):
  1. `ar_account`: city-ledger customer accounts per property (`account_name`, `account_code`, `payment_terms_days`, `is_active`, `notes`).
  2. `ar_invoice`: city-ledger invoices (`ar_account_id`, `invoice_number`, `invoice_date`, `due_date`, `amount`, `status`: `open | partial | paid | void`, `source`: `manual | pms_aging`).
  3. `ar_receipt` (append-only): cash receipt applied to an invoice (`ar_invoice_id`, `receipt_date`, `amount`, `cash_account_code`, optional `bank_txn_id`, `journal_entry_id`, `reference`, `recorded_by`).
  4. `ap_vendor`: vendor master (`property_id` nullable for org-wide or property-scoped vendors, `name`, `default_account_code`, `payment_terms_days`, `is_1099`, `is_active`, `notes`).
  5. `ap_bill`: vendor bill header (`property_id`, `vendor_id`, `invoice_number`, `bill_date`, `due_date`, `total_amount`, `status`: `draft | approved | partial | paid | void`, `journal_entry_id`, `reversal_entry_id`, `created_by`, `approved_by`, `approved_at`).
  6. `ap_bill_line`: multi-line GL expense coding (`bill_id`, `account_code` composite FK to `gl_account`, `description`, `amount`; sum must equal `ap_bill.total_amount`).
  7. `ap_payment` (append-only): recorded payment against an approved bill (`bill_id`, `payment_date`, `amount`, `cash_account_code`, optional `bank_txn_id`, `journal_entry_id`, `reference`, `recorded_by`).

## 3. Double-Entry GL Effects & Closed-Period Safety

Every GL-posting action checks `gl_posting.period_state` via `fiscal.require_config` (refusing closed fiscal periods with `409`) and emits balanced `JournalEntry` + `JournalLine` rows verified by `ck_journal_entry_balanced`:
- **AR receipt (`source_type='ar_receipt'`):** `Debit cash_account_code` / `Credit role_account('ar_clearing')`.
- **AP bill approval (`source_type='ap_bill'`):** `Debit` each USALI/GL expense line / `Credit role_account('accounts_payable')`.
- **AP bill void (approved, unpaid):** appends balanced reversal `JournalEntry` (`reversal_of=bill.journal_entry_id`). Refuses voiding bills with recorded payments.
- **AP payment (`source_type='ap_payment'`):** `Debit role_account('accounts_payable')` / `Credit cash_account_code`.

## 4. Aging, PMS City-Ledger Sync, & RBAC

- **Aging (`GET /api/arap/ar/aging`, `GET /api/arap/ap/aging`):** Deterministic `Decimal` aging buckets (`current`, `1_30`, `31_60`, `61_90`, `90_plus`) as of any `as_of` date, rolled up per customer/vendor and property total.
- **PMS sync (`POST /api/arap/ar/sync-from-pms`):** Idempotently mirrors the property's latest `UsaliLedgerBalanceFact` (`AR_LEDGER`, `kind='balance'`) into an `ar_account` + `ar_invoice` (`source='pms_aging'`) without duplicating existing entries.
- **RBAC:** Reads require `require_operator` + `_require_readable_property`. Mutations require `require_grants(ORG_ADMIN, ACCOUNTANT, PROPERTY_GM)` + `_require_readable_property`.
