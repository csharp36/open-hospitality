# Phase 0D Design Spec — International Open Banking, Multi-Currency Stripe Billing & Rail-Tagged Employee Deposits

> **Date:** 2026-12-30
> **Parent Strategy:** [international-expansion-research.md](../../strategy/international-expansion-research.md)
> **Status:** Approved Design — Ready for Implementation
> **Alembic Migration:** `d2d0rails` (down_revision: `c2c0acct`)

---

## 1. Objective & Scope

Complete the final foundation slice of Phase 0 so international banking, subscription billing, and employee payroll PII vaults support Canada, UK/Ireland, ANZ, and Continental Europe without breaking any US PROD/DEMO tenants or tests:
1. **International Open Banking:** Expand `BankConnection.provider` to allow Wave 1/2 Open Banking aggregators, persist ISO 4217 `currency` on `BankAccount` and `BankTransaction`, parse Plaid's `iso_currency_code`, and parameterize `PlaidAdapter.create_link_token` with org-derived `country_codes` and `language`.
2. **Multi-Currency Stripe Billing, Stripe Tax & Local Payment Methods:** Add `currency` to `OrgSubscription`, support per-currency Stripe Price IDs + `automatic_tax` + `tax_id_collection` + regional LPMs (`acss_debit`, `bacs_debit`, `au_becs_debit`, `sepa_debit`), and handle async LPM webhook events (`invoice.paid`, `invoice.payment_failed`).
3. **Rail-Tagged Employee Deposit Accounts & Polymorphic Tax ID:** Support regional Tax IDs (`us_ssn`, `uk_nino`, `ca_sin`, `au_tfn`, `nz_ird`, `de_steuer_id`, `in_pan`, `ae_emirates_id`) and non-ACH deposit rails (`uk_bacs`, `sepa_iban`, `ca_eft`, `au_becs`, `nz_bank`, `in_neft`, `ae_iban`) via HPKE-sealed JSON payloads (`{employee_id}:deposit:{ordinal}:payload`) while keeping existing `us_ach` rows 100% untouched.

---

## 2. Database Schema & Migration (`d2d0rails`)

### `migrations/versions/d2d0rails_intl_banking_billing_deposit_rails.py`
- `revision = "d2d0rails"`, `down_revision = "c2c0acct"`.
- Must pass `compare_metadata` parity AND `downgrade("j3a0crmref")` → `upgrade("head")` AND `downgrade("l3a0aliaslookup")` round-trips!
- **`bank_connection`:**
  - Drop & recreate `ck_bank_connection_provider`:
    `provider IN ('plaid', 'basiq', 'akahu', 'tink', 'enable_banking', 'truelayer', 'flinks', 'lean')`.
- **`bank_account` & `bank_transaction`:**
  - Add `currency VARCHAR(3) NOT NULL DEFAULT 'USD'` on both tables + `CheckConstraint("length(currency) = 3", name=...)`.
- **`org_subscription`:**
  - Add `currency VARCHAR(3) NOT NULL DEFAULT 'USD'` + `CheckConstraint("length(currency) = 3", name="ck_org_subscription_currency_iso3")`.
- **`employee_payroll_profile`:**
  - Add `tax_id_type VARCHAR(16) NOT NULL DEFAULT 'us_ssn'` + `CheckConstraint("tax_id_type IN ('us_ssn', 'uk_nino', 'ca_sin', 'au_tfn', 'nz_ird', 'de_steuer_id', 'in_pan', 'ae_emirates_id')", name="ck_employee_payroll_profile_tax_id_type")`.
- **`deposit_account`:**
  - Add `rail_scheme VARCHAR(16) NOT NULL DEFAULT 'us_ach'` + `CheckConstraint("rail_scheme IN ('us_ach', 'uk_bacs', 'sepa_iban', 'ca_eft', 'au_becs', 'nz_bank', 'in_neft', 'ae_iban')", name="ck_deposit_account_rail_scheme")`.
  - Add `sealed_payload TEXT NULL` (HPKE envelope for non-`us_ach` rails; NULL for `us_ach`).
  - Keep existing `sealed_account` (Python-only `default=""` — do **not** add `server_default`, preserving `e5a0deposit` parity in `compare_metadata`), `sealed_routing` (Python-only `default=""`), and `account_type` (`nullable=True`) columns compatible with both `us_ach` and non-`us_ach` rows (non-`us_ach` rows store `sealed_account=""`, `sealed_routing=""`, `account_type=None`, `sealed_payload=<hpke envelope>`).
- **Downgrade:** Run `DELETE FROM bank_connection WHERE provider != 'plaid'` before recreating the original `ck_bank_connection_provider` (`provider IN ('plaid')`), and reverse every constraint and column cleanly back to `c2c0acct`.
- Mirror all columns, defaults, constants (`BANK_PROVIDERS`, `TAX_ID_TYPES`, `DEPOSIT_RAIL_SCHEMES`), and `CheckConstraint`s in `src/usali/models.py`.
- Update pinned Alembic head in `tests/test_l4_org_grants.py` from `["c2c0acct"]` to `["d2d0rails"]`.

---

## 3. International Open Banking (`bank_provider.py`, `plaid_adapter.py`, `plaid_mock.py`, `bank_reconciliation.py`, `bank_api.py`)

- **`src/usali/bank_provider.py`:**
  - Add `currency: str = "USD"` to `ProviderBankAccount` and `ProviderTransaction`.
  - Update `BankFeedProvider.create_link_token(self, *, client_user_id: str, country_codes: list[str] | None = None, language: str = "en") -> LinkTokenResult`.
- **`src/usali/plaid_adapter.py`:**
  - Supported Plaid countries constant: `PLAID_SUPPORTED_COUNTRIES = frozenset({"US", "CA", "GB", "IE", "FR", "DE", "ES", "IT", "NL"})`; supported Plaid languages: `PLAID_SUPPORTED_LANGUAGES = frozenset({"en", "fr", "es", "de", "it", "nl"})`.
  - `create_link_token(..., country_codes=None, language="en")`: normalize/filter `country_codes` against `PLAID_SUPPORTED_COUNTRIES` (falling back to `["US"]` when empty/None) and normalize `language` prefix (`en-GB` -> `en`, `fr-CA` -> `fr`, falling back to `"en"`). Keep `PLAID_PRODUCTS = ("transactions",)` strictly intact (ADR-012 §1)!
  - `get_accounts(...)`: read `balances.get("iso_currency_code") or balances.get("unofficial_currency_code") or "USD"` (uppercased 3-char ISO, fallback `"USD"`).
  - `sync_transactions(...)`: read `raw.get("iso_currency_code") or raw.get("unofficial_currency_code") or "USD"`.
- **`src/usali/plaid_mock.py`:** Accept optional `country_codes` & `language` on `/link/token/create` (keeping existing behavior intact) and include `iso_currency_code` on mock accounts/transactions.
- **`src/usali/bank_reconciliation.py` & `src/usali/bank_api.py`:**
  - Persist `currency` onto `BankAccount` and `BankTransaction` during both `connect_bank` and `sync_connection`.
  - In `POST /api/bank/link-token`, derive `country_codes` and `language` from the active org's `Property` rows (distinct Plaid-supported `country_code`s ordered deterministically, plus primary property's language prefix) and pass to `provider.create_link_token(...)`.
  - Expose `currency: str = "USD"` on `BankAccountModel` and `BankTransactionModel` (`src/usali/bank_api.py:140`).

---

## 4. Multi-Currency Stripe Billing, Tax & LPMs (`config.py`, `billing_provider.py`, `billing_api.py`)

- **`src/usali/config.py`:**
  - Add optional settings (all safe defaults so existing US PROD/DEMO behavior is 100% unchanged):
    - `stripe_price_ids_by_currency: str = ""` (JSON object mapping ISO currency -> Stripe price ID, e.g. `{"CAD": "price_ca", "GBP": "price_gb"}`)
    - `stripe_automatic_tax_enabled: bool = False`
    - `stripe_tax_id_collection_enabled: bool = False`
    - `stripe_local_payment_methods_enabled: bool = False`
- **`src/usali/billing_provider.py`:**
  - Regional LPM map: `USD -> ("card",)`, `CAD -> ("card", "acss_debit")`, `GBP -> ("card", "bacs_debit")`, `AUD -> ("card", "au_becs_debit")`, `EUR -> ("card", "sepa_debit")`, default `("card",)`.
  - Update `BillingProvider.create_checkout_session`, `StripeBillingProvider`, `LocalMockBillingProvider`, AND `DisabledBillingProvider` (`billing_provider.py:398-408`) with optional `currency: str = "USD"`:
    - Resolve `price_id` from `price_ids_by_currency.get(currency.upper(), self._price_id)`.
    - When `automatic_tax_enabled=True`: add `automatic_tax[enabled]=true` and `customer_update[address]=auto`.
    - When `tax_id_collection_enabled=True`: add `tax_id_collection[enabled]=true` and `customer_update[name]=auto`.
    - When `local_payment_methods_enabled=True`: emit `payment_method_types[i]` for the currency's regional rails.
  - Update `billing_provider_from_settings()` (`billing_provider.py:424-436`) to parse `settings.stripe_price_ids_by_currency` safely (handling empty/malformed JSON) and pass all 4 new settings into `StripeBillingProvider`.
- **`src/usali/billing_api.py`:**
  - Resolve org's primary property currency (`select(Property.currency).order_by(Property.created_at, Property.property_id).limit(1)`, defaulting `"USD"`).
  - Pass `currency` to `create_checkout_session`, store `sub.currency = currency`, and expose `currency: str = "USD"` on `BillingStatusResponse`.
  - Add `"invoice.paid"` to `_HANDLED_EVENTS` (`billing_api.py:53-61`), capture `existing_sub_id = sub.stripe_subscription_id` BEFORE assigning `sub.stripe_subscription_id` (`billing_api.py:428-429`), and guard `invoice.*` events so a stale invoice for a different subscription ID cannot overwrite or reactivate a newer subscription! Handle `invoice.paid` (`incomplete`/`past_due` -> `active`) and `invoice.payment_failed` (-> `past_due`).

---

## 5. Rail-Tagged Employee Deposit Accounts & Polymorphic Tax ID (`deposit_accounts.py`, `pii_api.py`, `payroll_run.py`, `frontend/`)

- **`src/usali/deposit_accounts.py`:**
  - Add `payload_slot(ordinal: int) -> str` returning `f"deposit:{ordinal}:payload"`.
  - Update `deposit_problems(...)`:
    - When `r.rail_scheme == "us_ach"`: preserve exact existing validation (`sealed_account`, `sealed_routing`, `account_type in ('checking', 'savings')`).
    - When `r.rail_scheme != "us_ach"`: validate `bool(r.sealed_payload)` (report `missing bank payload` if empty/None; do NOT require US `routing` or `checking/savings`!).
- **`src/usali/pii_api.py`:**
  - Extend `ProfileBody` with optional `tax_id_type: str | None = None` (validated against `TAX_ID_TYPES`; defaults unchanged when omitted) and `ProfileStatus` with `tax_id_type: str = "us_ssn"` (updating exact-dict assertions in `tests/test_pii_api.py:187-191, 259-263`).
  - Extend `DepositAccountBody` (`pii_api.py:195`) / `DepositAccountStatus`:
    - Accept optional `rail_scheme: str = "us_ach"`, `sealed_payload: str | None = None`, and make `account_type`, `sealed_account`, `sealed_routing` optional with defaults (`None` / `""`).
    - Enforce strict validator for `us_ach` (`sealed_account` non-empty, `sealed_routing` non-empty, `account_type in ('checking', 'savings')` so `tests/test_pii_api.py:222-246` still gets 422 on missing/invalid `account_type`).
    - For non-`us_ach` (`uk_bacs`, `sepa_iban`, `ca_eft`, `au_becs`, `nz_bank`, `in_neft`, `ae_iban`): require valid HPKE `sealed_payload` (validated via `_validate_sealed`), storing `sealed_account=""`, `sealed_routing=""`, `account_type=None`.
    - Surface `rail_scheme` and `payload_on_file` on deposit status responses (preserving zero `"sealed"`/`"enc"` leakage in `tests/test_e5_deposit_api.py:110`).
- **`src/usali/payroll_provider.py` & `src/usali/payroll_run.py`:**
  - Add optional `rail_scheme: str = "us_ach"` and `payload: str | None = None` to `PlainDepositAccount` (`payroll_provider.py:39-52`, keeping redacted `__repr__`).
  - Update `_build_payroll_employee` (`payroll_run.py:1369-1386`) to branch on `r.rail_scheme`: when `!= "us_ach"`, open `r.sealed_payload` via `payload_slot(r.ordinal)` with `routing=""`, `account=""`.
  - Update `payload_fingerprint` (`payroll_run.py:1250-1257`) to include `row.rail_scheme`, `row.sealed_payload`, and `profile.tax_id_type` so edits trigger re-sync.
- **Frontend (`frontend/`):**
  - `frontend/src/lib/piiSeal.ts`: add `depositPayloadAad(employeeId: number, ordinal: number): string` returning `` `${employeeId}:deposit:${ordinal}:payload` `` and `sealDepositPayload(pubKeyB64, keyId, employeeId, ordinal, payloadObj)` helper.
  - `frontend/src/api/types.ts`: add optional `currency?: string` on `BankAccount`, `BankTransaction`, `BillingStatus`; add optional `tax_id_type?: TaxIdType` on `PayrollProfileStatus` (`types.ts:544`) & `SealedProfileBody` (`types.ts:552`); keep `sealed_account: string` and `sealed_routing: string` non-optional on `DepositAccountBody` (`types.ts:570-571`, sending `""` for non-ACH rails so `EmployeesPage.test.tsx:371-372` stays type-clean), adding optional `rail_scheme?: DepositRailScheme`, `sealed_payload?: string`, `payload_on_file?: boolean`.
  - `frontend/src/pages/BankPage.tsx`: import `fmtCurrency` directly from `../lib/format` and format each account/transaction using `account.currency ?? propertyCurrency` / `txn.currency ?? propertyCurrency` with `locale`.
  - `frontend/src/pages/BillingPage.tsx`: display active subscription currency badge when non-USD (or alongside plan info).
  - `frontend/src/pages/EmployeesPage.tsx`: add regional Tax ID type selector (all 8 `TAX_ID_TYPES`) and Deposit Rail selector (all 8 `DEPOSIT_RAIL_SCHEMES`) in the Payroll PII vault modal, sealing non-ACH fields as a JSON payload via `depositPayloadAad` while preserving default `aria-label="SSN"`, `aria-label="Bank Account 1"`, and `aria-label="Bank Routing 1"` when defaults `us_ssn` / `us_ach` are selected!

---

## 6. Verification & Acceptance Criteria
1. **Backend:** Full pytest suite including PostgresContainer `compare_metadata` + `downgrade("j3a0crmref")` & `downgrade("l3a0aliaslookup")` round-trips, Plaid multi-country link token & `iso_currency_code` persistence, Stripe multi-currency price lookup + `automatic_tax` + `tax_id_collection` + LPMs + `invoice.paid`/`invoice.payment_failed` webhooks, and HPKE non-ACH rail (`uk_bacs`, `sepa_iban`, `ca_eft`, `au_becs`) + polymorphic `tax_id_type` vault round-trips + `deposit_problems` validation.
2. **Frontend:** Vitest (`piiSeal.test.ts`, `BankPage.test.tsx`, `BillingPage.test.tsx`, `EmployeesPage.test.tsx`), `oxlint`, and `tsc -b && vite build` clean.
