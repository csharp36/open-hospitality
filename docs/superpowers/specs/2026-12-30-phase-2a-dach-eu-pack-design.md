# Phase 2A Design Spec — Wave 2 DACH/EU Pack (German `de` Localization, Apaleo Headless PMS & Enable Banking / TrueLayer Open Banking)

> **Date:** 2026-12-30
> **Parent Strategy:** [international-expansion-research.md](../../strategy/international-expansion-research.md)
> **Status:** Reviewed & Ready for Implementation
> **Alembic Migration:** `f2f0apaleo` (down_revision `e2e0pmsapi`) — extends `ck_pms_connection_provider` on `pms_connection` to admit `'apaleo'` (zero change to `bank_connection` — `enable_banking` and `truelayer` are already admitted in `d2d0rails`!).

---

## 1. Objective & Scope

Complete the DACH & EU/UK Wave 2 readiness milestone across three cohesive tracks:
1. **German (`de` / DACH) Full Localization:**
   - Full German `i18next` bundles (`frontend/src/i18n/locales/de/{common,nav,kiosk}.json`) registered in `frontend/src/i18n/index.ts` for `de`, `de-DE`, `de-AT`, `de-CH`.
   - 1-tap `EN | ES | FR | DE` Kiosk switcher in `KioskPage.tsx` (isolated via `getFixedT`) + auto-switch on `de*` employee `preferred_locale` or property locale.
   - Add `Deutsch (de-DE)` (and `de-AT`/`de-CH`) to `EmployeesPage.tsx` `KIOSK_LOCALE_OPTIONS`, and add DACH presets `'AT' | 'CH'` to `RegionPresetKey` and `REGION_PRESETS` (`Austria · EUR · de-AT · Europe/Vienna`, `Switzerland · CHF · de-CH · Europe/Zurich`) alongside existing `DE` in `PropertyConfigPage.tsx`.
   - Add `keycloak/themes/usali/login/messages/messages_de.properties` (all 11 keys, exact parity with `messages_en.properties`, doubling any apostrophe per Java `MessageFormat`) — completing all 4 locales already declared in `keycloak/realm-usali.json` (`en`, `fr`, `es`, `de`) — and pin locale/key parity + escaped-apostrophe check in `tests/test_oidc_realm_contract.py`.
2. **Apaleo Headless Cloud PMS Connector (`f2f0apaleo` migration + `apaleo_adapter.py` + `apaleo_mock.py`):**
   - Extend `PMS_API_PROVIDERS` and `ck_pms_connection_provider` (`'mews', 'cloudbeds', 'apaleo'`) via migration `f2f0apaleo` on `e2e0pmsapi` (with safe downgrade deleting `'apaleo'` rows before restoring the 2-provider CHECK).
   - Add `src/usali/apaleo_adapter.py` and `src/usali/apaleo_mock.py` implementing `PmsProvider` with both OAuth2 Authorization Code (`https://identity.apaleo.com/connect/authorize` + `/connect/token` + rotating `refresh_token`) and direct Bearer token connect (`GET /inventory/v1/properties/{id}`, `POST /finance/v1/accounts/aggregate-daily`, `GET /inventory/v1/units`, `GET /booking/v1/reservations`).
   - Exact `Decimal` amounts honoring `gl_posting.py:291` sign convention (positive revenues/taxes = Credit; negative payments/settlements = Debit) and `mapping/apaleo.yaml` (`FB_REVENUE` on `schedule_id: 3, gl_account_code: "4100"` preserving global GL uniqueness) + 14 KPI rows in `mapping/statistics.yaml`.
   - Wire into `detect.py` (`_API_PMS_SOURCES`), `mapping/loader.py`, `recognition.py`, `retention.py` (`_API_RETENTION`), `signup_api.py`, `config.py` (`apaleo_base_url`, `apaleo_authorize_url`, `apaleo_token_url`, `apaleo_client_id`, `apaleo_client_secret`), `pms_api.py` (replacing BOTH 2-provider ternaries at lines 153-155 and 558-560 with a 3-provider validator helper; domain-tagged `pms_apaleo:{org_id}:{property_id}:{subject}:{expiry}:{mac}` HMAC state; `GET /api/properties/{id}/pms-connection/authorize?provider=cloudbeds|apaleo`; public `GET /api/pms/apaleo/callback`), `server.py` (optional `exchange_apaleo_code`), and frontend (`PropertyConfigPage.tsx`, `IntegrationsPage.tsx`, `SignupPage.tsx`, `frontend/src/api/signup.ts`, `types.ts`, `client.ts`).
3. **EU/UK Open Banking Multi-Provider Support (`EnableBankingAdapter` & `TrueLayerAdapter`):**
   - Aligned with `docs/strategy/international-expansion-research.md` (which notes GoCardless/Nordigen closed self-serve in 2025 and designates Enable Banking + TrueLayer for EU/DACH/UK) and `d2d0rails` (`enable_banking` and `truelayer` are already in `ck_bank_connection_provider` — zero `bank_connection` migration needed!).
   - Lift the single-provider Plaid bottleneck in `src/usali/server.py` and `src/usali/bank_api.py` while maintaining **100% backwards compatibility** with existing Plaid tests (`app.state.bank_provider` stays supported; `create_app(..., bank_providers: dict[str, BankFeedProvider] | None = None)` populates `app.state.bank_providers` including any injected `bank_provider`).
   - Add `src/usali/enable_banking_adapter.py` + `src/usali/enable_banking_mock.py` (EU/DACH PSD2 + FinTS/EBICS; Bearer/JWT auth, `/auth`, `/sessions`, `/accounts/{uid}/balances`, `/accounts/{uid}/transactions`, canonical sign: `CRDT` positive inflow, `DBIT` negative outflow, last-4 `mask` only per ADR-012 §1).
   - Add `src/usali/truelayer_adapter.py` + `src/usali/truelayer_mock.py` (UK FCA + EU Open Banking; OAuth2 token exchange/refresh, `/data/v1/accounts`, `/data/v1/accounts/{id}/transactions`, canonical sign: `CREDIT` positive, `DEBIT` negative, last-4 `mask` only per ADR-012 §1).
   - Multi-provider API upgrades in `src/usali/bank_api.py`:
     - `GET /api/bank/providers` (inherits `operator_gates`): returns canonical `{"providers": [{"provider": str, "label": str, "regions": list[str], "countries": list[str], "configured": bool}]}`.
     - `POST /api/bank/link-token` (`require_bank_admin`, `ORG_ADMIN` only!): accepts `provider: str | None = Query(default=None)` (default `"plaid"`), passes raw property country codes & locale prefix to adapter (only applying Plaid allowlist for `"plaid"`), returns `{"link_token": str, "expiration": str, "provider": str, "auth_url": str | None}`.
     - `POST /api/bank/connections` (`require_bank_admin`, `ORG_ADMIN` only!): `ConnectBankBody` adds optional `provider: str | None = None` (defaults to default provider `"plaid"`), dispatches `exchange_public_token` + `get_accounts` to the selected provider (`bank_reconciliation.connect_bank` already persists `provider.provider_name`).
     - `POST /api/bank/connections/{id}/sync` (`require_reconciler`) and `DELETE /api/bank/connections/{id}` (`require_bank_admin`): load `session.get(BankConnection, connection_id)` first (`404` if absent under RLS) and dispatch strictly on `conn.provider`!
   - Frontend `BankPage.tsx` upgrade: add a Bank Feed Provider selector (`Plaid`, `Enable Banking (EU/DACH PSD2)`, `TrueLayer (UK/EU Open Banking)`), optional **Start Open Banking Session** button calling `createBankLinkToken(provider)`, and provider-aware token/code connect form — keeping the `"Plaid public token"` label and omitting `provider` from `connectBank(...)` payload when `provider === 'plaid'` so existing `BankPage.test.tsx` assertions stay 100% green!

---

## 2. Database Migration (`migrations/versions/f2f0apaleo_apaleo_pms_provider.py`)

- `revision = "f2f0apaleo"`, `down_revision = "e2e0pmsapi"`.
- `upgrade()`:
  - Drop `ck_pms_connection_provider` on `pms_connection`.
  - Create `ck_pms_connection_provider` on `pms_connection` with `"provider IN ('mews', 'cloudbeds', 'apaleo')"`.
- `downgrade()`:
  - `DELETE FROM pms_connection WHERE provider = 'apaleo'`.
  - Drop `ck_pms_connection_provider` and recreate `"provider IN ('mews', 'cloudbeds')"`.
- No new tables or indexes (so `test_l1_org_wall_migration.py` and `test_l2_rls_wall.py` remain green automatically).
- Update `tests/test_l4_org_grants.py:358`: head pin `"e2e0pmsapi"` -> `"f2f0apaleo"`.
- Update `tests/test_detect_signature.py:182-191`: add `"apaleo"` to expected `supported_pms_sources()` set.
- Update `tests/test_mapping_invariants.py:26-33`: add `"apaleo.yaml"` to `_KNOWN_DICTIONARIES`.
- Update `src/usali/models.py`: `PMS_API_PROVIDERS = ("mews", "cloudbeds", "apaleo")` and matching `CheckConstraint` in `PmsConnection.__table_args__`.

---

## 3. Configuration & Security Invariants

### 3.1 `src/usali/config.py`
Add optional settings:
- Apaleo:
  - `apaleo_base_url: str = "https://api.apaleo.com"`
  - `apaleo_authorize_url: str = "https://identity.apaleo.com/connect/authorize"`
  - `apaleo_token_url: str = "https://identity.apaleo.com/connect/token"`
  - `apaleo_client_id: str = ""`
  - `apaleo_client_secret: str = ""`
- Enable Banking:
  - `enable_banking_base_url: str = "https://api.enablebanking.com"`
  - `enable_banking_app_id: str = ""`
  - `enable_banking_private_key: str = ""`
- TrueLayer:
  - `truelayer_base_url: str = "https://api.truelayer.com"`
  - `truelayer_auth_url: str = "https://auth.truelayer.com"`
  - `truelayer_client_id: str = ""`
  - `truelayer_client_secret: str = ""`
- Register ALL 6 new URL fields (`apaleo_base_url`, `apaleo_authorize_url`, `apaleo_token_url`, `enable_banking_base_url`, `truelayer_base_url`, `truelayer_auth_url`) in BOTH `src/usali/config.py:_CREDENTIAL_URL_FIELDS` AND `tests/test_config_failfast.py:_CREDENTIAL_URL_FIELDS`.

### 3.2 Security & Isolation
- Apaleo OAuth2 state uses distinct domain prefix **`pms_apaleo:`** (`pms_apaleo:{org_id}:{property_id}:{subject}:{expiry}:{mac}`), rejected by both `integrations_api` (QBO/Xero) AND Cloudbeds callback (`pms_cloudbeds:`).
- Support-session exclusion in `src/usali/auth.py` already blocks `/pms-connection/authorize` (regardless of `?provider=apaleo`) and non-GET `/pms-connection` paths.
- Enable Banking & TrueLayer strictly honor ADR-012 §1 (read-only balances/transactions; store only last-4 `mask`, NEVER full IBAN/account/routing numbers) and ADR-012 §2 (revoke provider consent/session before deleting `BankConnection`).

---

## 4. API & Frontend Contracts

### 4.1 PMS Connector API (`src/usali/pms_api.py` & `frontend/src/api/client.ts`)
- `GET /api/properties/{property_id}/pms-connection/authorize?provider=cloudbeds|apaleo` (default `"cloudbeds"`) -> `{"url": "..."}`.
- `GET /api/pms/apaleo/callback` (public `pms_callback_router`) -> verifies `pms_apaleo:` HMAC state, exchanges code via Apaleo token URL, calls `verify()`, persists `PmsConnection(provider='apaleo')` under `OrgBoundSessionFactory`, redirects to `/property-config?pms_connected=apaleo&property={property_id}` (or `?pms_error=...`).
- Frontend: keep `getCloudbedsAuthorizeUrl(propertyId)` (called when `providerChoice === 'cloudbeds'`) and add `getPmsAuthorizeUrl(propertyId, provider: 'cloudbeds' | 'apaleo' = 'cloudbeds')` (called for `'apaleo'`), keeping existing `PropertyConfigPage.test.tsx:746` green!

### 4.2 Open Banking Multi-Provider API (`src/usali/bank_api.py` & `frontend/src/api/client.ts`)
- `GET /api/bank/providers` (under `operator_gates`): returns `{"providers": [{"provider": "plaid" | "enable_banking" | "truelayer", "label": str, "regions": list[str], "countries": list[str], "configured": bool}]}`.
- `POST /api/bank/link-token` (`require_bank_admin`): accepts `provider: str | None = Query(default=None)` (default `"plaid"`), returns `{"link_token": str, "expiration": str, "provider": str, "auth_url": str | None}`.
- `POST /api/bank/connections` (`require_bank_admin`): `ConnectBankBody` adds optional `provider: str | None = None` (default `"plaid"`), persists `BankConnection.provider = resolved_provider.provider_name`.
- `POST /api/bank/connections/{id}/sync` (`require_reconciler`) & `DELETE /api/bank/connections/{id}` (`require_bank_admin`): load `BankConnection` first (`404` if missing) and dispatch strictly on `conn.provider` (raising `503` if that provider is unconfigured).

---

## 5. Verification & Acceptance Criteria
1. **Migration, Grants, Realm & Config Pins:** `test_l4_org_grants.py`, `test_l1_org_wall_migration.py`, `test_l2_rls_wall.py`, `test_config_failfast.py`, `test_detect_signature.py`, `test_mapping_invariants.py`, `test_recognition.py`, `test_loader.py`, `test_b1_signup_api.py`, `test_oidc_realm_contract.py` all pass.
2. **Phase 2A Backend Suite (`tests/test_phase2a_dach_eu.py`):**
   - Apaleo OAuth2 authorize + domain-tagged `pms_apaleo:` state isolation (rejected by Cloudbeds & QBO callbacks) + callback + refresh-token rotation + direct bearer token + night-audit pull → full USALI financial/KPI promotion, balanced GL posting, `NightAuditReport(intake_channel='pms_api')`, and 100% idempotent re-sync.
   - Enable Banking (`enable_banking`) & TrueLayer (`truelayer`) multi-provider connect, `GET /api/bank/providers`, last-4 mask privacy enforcement (zero full IBAN stored), canonical inflow/outflow transaction signs, cursor sync, disconnect revocation, AND existing Plaid tests (`test_bank_reconciliation.py`, `test_phase0d_intl_rails.py`) 100% green.
   - `ruff check` 0 errors, `mypy --strict` 0 issues.
3. **Frontend & Keycloak:**
   - Full `de` (`de-DE`, `de-AT`, `de-CH`) i18n parity in `format.test.ts`, 1-tap `EN | ES | FR | DE` + auto-switch in `KioskPage.test.tsx`, DACH presets & Apaleo connector in `PropertyConfigPage.test.tsx`, Apaleo badge in `IntegrationsPage.test.tsx`, and multi-provider bank feed selector in `BankPage.test.tsx`.
   - `npx vitest run`, `npm run lint`, and `npm run build` all pass cleanly.
