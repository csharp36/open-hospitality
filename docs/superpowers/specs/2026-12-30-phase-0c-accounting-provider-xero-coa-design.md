# Phase 0C Design Spec — `AccountingProvider` Protocol, Non-QBO Ledger Ports (Xero + DATEV EXTF) & Regional USALI CoA Templates

> **Date:** 2026-12-30
> **Parent Strategy:** [international-expansion-research.md](../../strategy/international-expansion-research.md)
> **Status:** Approved Design — Ready for Implementation
> **Alembic Migration:** `c2c0acct` (down_revision: `b2b0kiosk`)

---

## 1. Objective & Scope

Decouple Open Hospitality's accounting export and chart-of-accounts architecture from US-only QuickBooks Online so Wave 1 (Canada, UK/Ireland, ANZ) and Wave 2 (DACH) markets can plug in cleanly:
1. **Multi-Provider Accounting Credential & Push Schema:** Extend `org_integration_credential` to support `xero` (OAuth2) and `datev_extf` (consultant/client export config), add `provider` to `qbo_push_ledger`, and add `statutory_account_code` + `tax_code` to `gl_account`.
2. **`AccountingProvider` Port & Adapters:** Introduce `src/usali/accounting_provider.py` (`AccountingProvider` protocol, `AccountingError`, `AccountingUnreachable`, `QboAccountingAdapter`), plus a production-ready **`XeroAdapter`** targeting Xero's `POST /api.xro/2.0/ManualJournals` (Starter/Core/Plus tier-safe) and an in-process **`xero_mock.py`** for tests.
3. **Provider-Agnostic Accounting Push & OAuth Wiring:** Generalize `integrations.py`, `qbo_push.py`, and `integrations_api.py` (`authorize?provider=qbo|xero` + signed `state` carrying `provider`) while keeping 100% backwards compatibility with existing QBO callers and tests.
4. **Regional USALI CoA Templates & UI:** Add Wave 1 YAML templates (`mapping/gl_accounts_usali_uk_vat.yaml`, `mapping/gl_accounts_usali_ca_gst.yaml`, `mapping/gl_accounts_usali_au_gst.yaml`), `template_for_country()`, `statutory_account_code`/`tax_code` on `gl_api.py`, and multi-provider OAuth/accounting UI updates on `IntegrationsPage.tsx` and `GlPage.tsx`/`QboPage.tsx`.

---

## 2. Database Schema & Migration (`c2c0acct`)

### `migrations/versions/c2c0acct_accounting_provider_and_coa_crosswalk.py`
- `revision = "c2c0acct"`, `down_revision = "b2b0kiosk"`.
- Must pass `compare_metadata` parity and `downgrade("j3a0crmref")` → `upgrade("head")` round-trip!
- **Alter `org_integration_credential`:**
  - Drop and recreate `ck_org_integration_credential_provider_fields` keeping all 5 existing arms (`payroll/gusto`, `payroll/adp`, `accounting/qbo`, `demand_feed/delphi`, `demand_feed/tripleseat`) and adding 2 new accounting arms:
    - `integration = 'accounting' AND provider = 'xero' AND refresh_token IS NOT NULL AND realm_id IS NOT NULL` (with all other credential columns `IS NULL`; `realm_id` stores Xero's `tenant_id`).
    - `integration = 'accounting' AND provider = 'datev_extf' AND company_id IS NOT NULL` (with all other credential columns `IS NULL`; `company_id` stores `Beraternummer/Mandantennummer`).
- **Alter `qbo_push_ledger`:**
  - Add `provider VARCHAR(20) NOT NULL DEFAULT 'qbo'` (tracks which accounting provider received each posted JE).
- **Alter `gl_account`:**
  - Add `statutory_account_code VARCHAR(32) NULL` (for SKR03/SKR04/SKR70/PCG/PGC cross-walks).
  - Add `tax_code VARCHAR(32) NULL` (for HMRC VAT / CA GST-HST-QST / AU GST tax coding).
- **Downgrade:**
  - Drop `tax_code` and `statutory_account_code` from `gl_account`, drop `provider` from `qbo_push_ledger`, and restore the original 5-arm `ck_org_integration_credential_provider_fields`.
- Mirror all changes verbatim in `src/usali/models.py` (`OrgIntegrationCredential`, `QboPushLedger` with BOTH `default="qbo"` and `server_default="qbo"`, `GlAccount`).
- Export `_CHECK` from `migrations/versions/c2c0acct_accounting_provider_and_coa_crosswalk.py` and update `_check_parity_pair()` in `tests/test_integrations.py:29-39` to compare against `c2c0acct._CHECK` (leaving `b3a0integcred` intact as migration history).
- Update pinned Alembic head in `tests/test_l4_org_grants.py` from `["b2b0kiosk"]` to `["c2c0acct"]`.

---

## 3. `AccountingProvider` Protocol, Xero Adapter & Config

### 3.1 `src/usali/accounting_provider.py` (New Module)
- Base exceptions:
  - `class AccountingError(Exception)` (with `.status: int`, `.message: str`)
  - `class AccountingUnreachable(AccountingError)`
- Make `QboError(AccountingError)` and `QboUnreachable(QboError, AccountingUnreachable)` in `src/usali/qbo_client.py` so every existing `except QboError`/`except QboUnreachable` keeps working unchanged AND provider-agnostic callers can catch `AccountingError`/`AccountingUnreachable`.
- Protocol:
  ```python
  @runtime_checkable
  class AccountingProvider(Protocol):
      @property
      def provider_name(self) -> str: ...
      def post_journal_entry(self, plan: JePlan, *, idempotency_key: str) -> str: ...
  ```
- `QboAccountingAdapter`: thin wrapper around `QboClient` (`provider_name = "qbo"`) translating `plan` via `qbo_push.journal_entry_body(plan)` and delegating to `self._client.post_journal_entry(body, request_id=idempotency_key[:50])`.

### 3.2 `src/usali/xero_adapter.py` & `src/usali/xero_mock.py` (New Modules)
- **Settings (`src/usali/config.py`):**
  - Add Xero deployment settings mirroring QBO:
    - `xero_base_url: str = "http://127.0.0.1:9201"`
    - `xero_authorize_url: str = "http://127.0.0.1:9201/identity/connect/authorize"`
    - `xero_token_url: str = ""` (defaults to `xero_base_url + "/connect/token"`)
    - `xero_connections_url: str = ""` (defaults to `xero_base_url + "/connections"`)
    - `xero_client_id: str = "mock"`
    - `xero_client_secret: str = "mock"`
  - Enforce HTTPS-in-prod check on `xero_base_url` and `xero_authorize_url` in `_CREDENTIAL_URL_FIELDS` (`src/usali/config.py:33-51`), plus non-empty `xero_token_url` AND `xero_connections_url` (which receives `Bearer <access_token>`).
- **`xero_manual_journal_body(plan: JePlan) -> dict[str, Any]`:**
  - Maps `JePlan` cleanly to Xero's `POST /api.xro/2.0/ManualJournals` payload:
    - `"Narration": f"USALI daily push {plan.property_id} {plan.business_date.isoformat()}"`
    - `"Date": plan.business_date.isoformat()`
    - `"Status": "POSTED"`
    - `"LineAmountTypes": "NoTax"`
    - `"JournalLines"`: list of `{"LineAmount": str(line.amount) if line.posting == "Debit" else str(-line.amount), "AccountCode": line.gl_account_code, "Description": line.memo, "TaxType": "NONE"}` (signed `Decimal` strings: debit positive, credit negative — guaranteed balanced to 0.00).
- **`XeroAdapter` (`provider_name = "xero"`):**
  - Uses `DbTokenStore` (exact same rotating refresh-token store as QBO!) via HTTP Basic auth (`xero_client_id:xero_client_secret`) against `xero_token_url`.
  - Sends `Authorization: Bearer <access>`, `Xero-tenant-id: <tenant_id>`, `Idempotency-Key: <idempotency_key>`, `Accept: application/json`.
  - Handles 401 refresh-retry (once), 429 `Retry-After` backoff (up to 3 attempts), and extracts `ManualJournals[0].ManualJournalID`.
  - Raises `AccountingUnreachable` on transport/timeout errors and `AccountingError` on HTTP failures (never echoing raw upstream proxy HTML).
- **`exchange_xero_code(...) -> tuple[str, str]`:**
  - Exchanges authorization code at `xero_token_url` for `(access_token, refresh_token)`, calls `GET /connections` with `Bearer <access_token>` to discover the connected Xero `tenantId`, and returns `(tenant_id, refresh_token)`.
- **`src/usali/xero_mock.py`:** In-process FastAPI mock implementing `/connect/token` (rotating refresh tokens), `/connections` (returning a tenantId), and `/api.xro/2.0/ManualJournals` (enforcing `Xero-tenant-id`, `Idempotency-Key` replay, balanced lines, 401 expiry, and 429 throttling).

---

## 4. Integration Registry, OAuth State & Accounting Push

### 4.1 `src/usali/integrations.py`
- Add to `PROVIDERS`:
  - `ProviderSpec(ACCOUNTING, "xero", ("refresh_token",), ("realm_id",), oauth=True)`
  - `ProviderSpec(ACCOUNTING, "datev_extf", (), ("company_id",), oauth=False)`
- Update `tests/test_integrations.py:138-140` (`test_every_spec_names_at_least_one_secret` -> exempt non-secret export provider `datev_extf` or assert `spec.fields`) and `:794-798` (`test_only_qbo_is_an_oauth_provider` -> `["qbo", "xero"]`).
- Update `verify_credentials` (`src/usali/integrations.py:360-440`): add explicit validation for `datev_extf` (non-empty `company_id` / Beraternummer-Mandantennummer) and explicit OAuth `CannotVerify` message for `xero` (matching QBO's). Add `AccountingError` to `_VERIFY_ERRORS` in `src/usali/integrations_api.py:82`.
- Harden `DbTokenStore` (`integrations.py:460-548`) with optional `provider: str | None = None`: when set, refuse with `IntegrationNotConfigured` if `row.provider != self._provider` so switching providers mid-push never triggers a DB CHECK `IntegrityError`.
- Add to `_PRODUCT_NAMES`: `"xero": "Xero"`, `"datev_extf": "DATEV (EXTF Export)"`.
- Add `ResolvedAccounting(provider: str, client: AccountingProvider)` and `resolve_accounting(factory: SessionFactory) -> ResolvedAccounting | None`:
  - Dispatches `"qbo"` → `QboAccountingAdapter(...)`, `"xero"` → `XeroAdapter(...)`, `"datev_extf"` → `DatevExtfAdapter` (whose `post_journal_entry` raises `AccountingError(409, "DATEV EXTF uses batch file export rather than live API push")`).
- Keep `resolve_qbo(factory) -> QboClient | None` intact for existing QBO-specific callers.

### 4.2 `src/usali/qbo_push.py`, `src/usali/server.py` & `src/usali/portal_api.py`
- Generalize `push_day(session, client: AccountingProvider | QboClient, *, property_id, business_date)` and `push_month(...)`:
  - If `isinstance(client, QboClient)`, wrap transparently in `QboAccountingAdapter(client)` so ALL existing callers passing `QboClient` work verbatim!
  - Catch `AccountingUnreachable` (re-raise) and `AccountingError` (mark row `failed`).
  - Stamp `row.provider = adapter.provider_name` on `QboPushLedger`.
- Wire `app.state.get_accounting_provider` in `src/usali/server.py` (defaulting to `integrations.resolve_accounting`, while preserving `qbo_client_factory` injection for `tests/test_portal_qbo_api.py:78, 303`).
- Update `portal_api._get_qbo_client` (`portal_api.py:108-145`) and `_run_qbo` (`portal_api.py:730-739`) to support `AccountingProvider` and catch `(httpx.HTTPError, AccountingUnreachable)` while keeping `"cannot reach QBO"` in QBO error details (`test_portal_qbo_api.py:365`).
- Keep `PushResultModel` (`portal_api.py:438-441`) exact fields unchanged (`status`, `qbo_je_id`, `message`); add `provider: str = "qbo"` to `PushLedgerRowModel` (`portal_api.py:427-435`).

### 4.3 `src/usali/integrations_api.py`
- Update `sign_state(*, org_id: int, subject: str, provider: str = "qbo", now: float | None = None)`:
  - Emit the exact existing 4-part token (`org_id:subject:exp:mac`) when `provider == "qbo"` (preserves `tests/test_integrations_oauth.py:204`), and 5-part (`org_id:subject:exp:provider:mac`) for non-QBO providers!
  - Keep `hmac.compare_digest(` directly inside `verify_state` (preserves `tests/test_integrations_oauth.py:248` source inspection!) and add `verify_state_with_provider(state: str) -> tuple[int, str, str] | None` (also using `hmac.compare_digest(`).
- Update `GET /api/integrations/accounting/authorize`:
  - Accept optional `provider: str = Query(default="qbo")`.
  - Validate `provider in ("qbo", "xero")` (else `422`).
  - For `"qbo"`, build Intuit URL exactly as today.
  - For `"xero"`, build Xero OAuth2 URL (`xero_authorize_url`, `response_type=code`, `scope=openid profile email accounting.journals.read accounting.transactions offline_access`, `redirect_uri=accounting_redirect_uri(settings)`, `state=...`).
- Update `GET /api/integrations/accounting/callback`:
  - Extract `(org_id, subject, provider)` from verified signed `state`.
  - For `"qbo"`: exact existing flow (`code` + `realmId` → `exchange_qbo_code` → store `qbo`).
  - For `"xero"`: requires `code` (Xero does not pass `realmId` in callback query; `exchange_xero_code(code)` returns `(tenant_id, refresh_token)` → store `xero` with `realm_id=tenant_id`, `refresh_token=refresh_token`).
- Wire `app.state.exchange_xero_code` in `src/usali/server.py` (mirroring `app.state.exchange_qbo_code`).

---

## 5. Regional USALI CoA Templates & GL API

### 5.1 Chart of Accounts (`mapping/`, `src/usali/gl_chart.py`, `src/usali/gl_api.py`)
- Update `TemplateAccount` in `src/usali/gl_chart.py` with optional `statutory_account_code: str | None = None` and `tax_code: str | None = None`, persisted in `seed_chart()`.
- Add 3 Wave 1 regional templates (preserving ALL 5 required `system_role` values — `ar_clearing` (`1200`), `guest_ledger_clearing` (`1210`), `accounts_payable` (`2000`), `accrued_payroll` (`2200`), `labor_wages_expense` (`5000`) — and remaining a superset of `mapping/qbo_accounts.yaml` codes):
  - `mapping/gl_accounts_usali_uk_vat.yaml` — Output VAT (`2100`), Input VAT Recoverable (`1180`), Local Visitor Levy (`2120`), UK terminology (`Debtors — City Ledger`, `Trade Creditors`, `National Insurance & PAYE Payable`).
  - `mapping/gl_accounts_usali_ca_gst.yaml` — GST/HST Payable (`2100`), PST/QST Payable (`2110`), Municipal Accommodation Tax Payable (`2120`), GST/HST Input Tax Credits (`1180`).
  - `mapping/gl_accounts_usali_au_gst.yaml` — GST Collected (`2100`), GST Paid / ITC (`1180`), BAS Clearing (`2110`), Superannuation Payable (`2220`).
- Add `template_for_country(country_code: str) -> Path` in `src/usali/gl_chart.py` (`GB` → UK VAT, `CA` → CA GST, `AU`/`NZ` → AU GST, default → `gl_accounts_usali.yaml`).
- Update `AccountModel` and `AccountPut` in `src/usali/gl_api.py` to expose and accept optional `statutory_account_code: str | None = None` and `tax_code: str | None = None` (max 32 chars). Do **not** alter `TrialBalanceLineModel` fields (`tests/test_gl_api.py:305-314`).

### 5.2 Frontend Updates (`frontend/`)
- **`frontend/src/api/client.ts` & `frontend/src/pages/IntegrationsPage.tsx`:**
  - Update `getAuthorizeUrl(provider?: string)` to call `/api/integrations/accounting/authorize` with no query param when `provider` is omitted or `'qbo'` (preserving existing unit tests!), and `?provider=${encodeURIComponent(provider)}` for other OAuth providers (like `'xero'`).
  - Update `OauthConnect` in `IntegrationsPage.tsx:93` to `mutationFn: () => getAuthorizeUrl(spec.provider)`.
  - Fix connected-notice label at `IntegrationsPage.tsx:284-286` to resolve `item.providers.find((p) => p.provider === item.provider)?.label ?? item.providers[0]?.label ?? item.integration` so Xero OAuth announces `"Xero is connected."` instead of `"QuickBooks Online is connected."`.
- **`frontend/src/api/types.ts`, `frontend/src/api/gl.ts` & `frontend/src/pages/GlPage.tsx`:**
  - Add `GlAccount` type (with optional `statutory_account_code?: string | null` and `tax_code?: string | null`) to `frontend/src/api/types.ts` and `getGlAccounts()` to `frontend/src/api/gl.ts`.
  - Add an optional collapsible **Chart of Accounts (Statutory & Tax Codes)** drawer/card on `GlPage.tsx` (updating `GlPage.test.tsx`'s `vi.mock('../api/gl', ...)` cleanly so existing tests stay green).
- **`frontend/src/pages/QboPage.tsx`:**
  - Add optional `provider?: string` on `QboPushLedgerRow` in `types.ts`; keep `aria-label="QBO push status"` and default QBO wording when `provider` is absent or `'qbo'`, showing provider badge (`Xero`, etc.) when non-`'qbo'`.

---

## 6. Verification & Acceptance Criteria
1. **Backend:** Full pytest suite including PostgresContainer `compare_metadata` + `downgrade("j3a0crmref")` & `downgrade("l3a0aliaslookup")` round-trips, `XeroAdapter` end-to-end against `xero_mock.py` (OAuth code exchange + tenant discovery, ManualJournals balanced posting, 401 refresh-token rotation, 429 retry, idempotency replay), `QboAccountingAdapter` parity, `DATEV EXTF` credential storage, `integrations_api` multi-provider OAuth callback, regional CoA template loading & `gl_api` `statutory_account_code`/`tax_code` round-trip.
2. **Frontend:** Vitest (`IntegrationsPage.test.tsx`, `GlPage.test.tsx`, `QboPage.test.tsx`), `oxlint`, and `tsc -b && vite build` clean.
