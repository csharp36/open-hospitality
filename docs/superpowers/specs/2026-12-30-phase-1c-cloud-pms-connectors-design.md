# Phase 1C Design Spec — Direct Cloud PMS API Connectors (Mews Connector API & Cloudbeds REST API)

> **Date:** 2026-12-30
> **Parent Strategy:** [international-expansion-research.md](../../strategy/international-expansion-research.md)
> **Status:** Reviewed & Ready for Implementation
> **Alembic Migration:** `e2e0pmsapi` (down_revision `d2d0rails`) — adds `pms_connection` (`OrgScoped` + RLS `org_wall` ENABLE/FORCE + `usali_app` grants) and extends `night_audit_report.intake_channel` CHECK to include `'pms_api'`.

---

## 1. Objective & Scope

Add native direct Cloud PMS API connectors for **Mews** and **Cloudbeds** alongside existing Opera/AutoClerk/choiceADVANTAGE/HotelKey file-based night-audit ingestion, enabling audited on-demand/automated daily financial & KPI pulls across UK/IE, Canada, EU, ANZ, and US independent/boutique hotels:
1. **Per-Property PMS Connection Storage (`e2e0pmsapi` migration + `PmsConnection` model):**
   - Multi-property hotel groups routinely operate mixed PMS fleets, and both Mews (`AccessToken` per enterprise) and Cloudbeds (`propertyID` + OAuth2 tokens) issue per-property credentials.
   - New `pms_connection` table (`OrgScoped`, RLS `org_wall` ENABLE + FORCE, composite FK `(org_id, property_id) -> property(org_id, property_id)`, `UniqueConstraint("org_id", "property_id", name="uq_pms_connection_org_property")`), with AES-256-GCM `EncryptedString` columns for `access_token` and `refresh_token`.
   - Extend `night_audit_report.intake_channel` CHECK (`REPORT_INTAKE_CHANNELS` + `NightAuditReport.__table_args__`) to allow `'pms_api'` so every Cloud PMS API sync creates an immutable, auditable `NightAuditReport` record alongside staged facts and GL postings.
2. **Provider Protocol, Adapters & Deterministic Mocks (`src/usali/`):**
   - **`src/usali/pms_provider.py`** — `PmsProvider` Protocol + `PmsPropertyInfo` + `PmsSyncPayload(financials, statistics, ledgers, segments, raw_snapshot_json)` + `PmsError` / `PmsAuthError` / `PmsUnreachable`.
   - **`src/usali/mews_adapter.py`** & **`src/usali/mews_mock.py`** — Mews Connector API (`POST /api/connector/v1/configuration/get` for `verify()`, `/orderItems/getAll` + `/payments/getAll` + `/reservations/getAll` + `/resources/getAll` + `/accountingCategories/getAll` using app-level `ClientToken` from `Settings` + per-property `AccessToken`).
   - **`src/usali/cloudbeds_adapter.py`** & **`src/usali/cloudbeds_mock.py`** — Cloudbeds REST API v1.2/v1.3 (supports both OAuth2 `authorize`/`callback` with domain-tagged HMAC `state` + rotating `refresh_token`, AND direct API key/token connect for self-hosted/demo setups; `GET /getHotelDetails` for `verify()`, `GET /getTransactions` + `GET /getDashboard` for financials & daily KPIs).
3. **Zero-Duplication Sync Orchestrator (`src/usali/pms_sync.py`):**
   - Calls `provider.fetch_night_audit(property_id, business_date)` and feeds the returned canonical `StagedRecord`, `StatisticRecord`, `LedgerRecord`, and `SegmentRecord` lists directly into the **exact existing ingestion pipeline**:
     - `stage.stage_records` → `transform.transform` (exact `Decimal` reconciliation; revenue/tax positive = Credit, payments/settlements negative = Debit per `gl_posting.py:291`)
     - `stats_stage.stage_statistics` (extended with optional `batch: IngestBatch | None = None`) → `stats_promote.promote_statistics(session, _STATISTICS_MAPPING_PATH, source=..., business_date=...)`
     - Optional `ledger_stage.stage_ledgers` → `ledger_promote.promote_ledgers` and `segment_stage.stage_segments` → `segment_promote.promote_segments`
     - `ingestion.record_coverage` (marks `"pms_api_sync"` coverage)
     - `gl_posting.post_and_record(session, property_id=..., business_date=..., source_type="pms_daily", actor="pms_api")` (already catches `FiscalCalendarNotConfigured` / `ChartAccountMissingError` and returns `PostOutcome`)
     - `retention.retain_section(RetainedSection(...))` + `daily_reports.record_retained_report(..., kind="single", intake_channel="pms_api")` using `ingestion._lines_to_words(...)` on PAN-redacted canonical summary lines + deterministic `sha256` of canonical snapshot bytes for 100% idempotency on re-sync.
   - Updates `PmsConnection.last_synced_at`, `last_sync_business_date`, `last_sync_status` (`"ok"` | `"error"`), `last_sync_error` (scrubbed of tokens, <= 500 chars), and emits `AuditEvent(actor_subject=..., action="pms_api_synced", resource_type="property", resource_id=property_id)`.
4. **Canonical Mappings & Source Registry:**
   - Add `mapping/mews.yaml` and `mapping/cloudbeds.yaml` with standard USALI-12 base codes matching seeded CoA invariants (`tests/test_mapping_invariants.py`):
     - `ROOM_REVENUE`: `schedule_id: 1, major: "Operated Departments", sub: "Rooms", gl_account_code: "4000"`
     - `FB_REVENUE`: `schedule_id: 3, major: "Operated Departments", sub: "Food & Beverage", gl_account_code: "4100"` (uses seeded `4100` under `schedule_id=3` to preserve global `gl_account_code -> (schedule_id, major)` uniqueness across all CoA templates!)
     - `OTHER_REVENUE`: `schedule_id: 3, major: "Operated Departments", sub: "Other Operated Departments", gl_account_code: "4100"`
     - `PARKING_REVENUE`: `schedule_id: 4, major: "Miscellaneous Income", sub: "Parking", gl_account_code: "4200"`
     - `TAX_OCCUPANCY`, `TAX_SALES`: `schedule_id: null, major: "Taxes (Pass-Through)", gl_account_code: "2100"`
     - `PAYMENT_CARD`: `schedule_id: null, major: "Settlements", sub: "Credit Card", gl_account_code: "1100"`
     - `PAYMENT_CASH`, `PAYMENT_BANK`: `schedule_id: null, major: "Settlements", sub: "Cash", gl_account_code: "1000"`
     - `PAYMENT_DIRECT_BILL`: `schedule_id: null, major: "Settlements", sub: "Direct Bill", gl_account_code: "1200"`
   - Add `MEWS` and `CLOUDBEDS` metric rows to `mapping/statistics.yaml`.
   - Register `_API_PMS_SOURCES = frozenset({"mews", "cloudbeds"})` in `src/usali/detect.py` so `supported_pms_sources()` includes `"mews"` and `"cloudbeds"`.
   - Update ALL cross-module pins: `src/usali/mapping/loader.py` (`BASE_MAPPING_FILES`), `src/usali/recognition.py` (`_DISPLAY_NAMES`), `src/usali/signup_api.py` (`CompleteRequest.pms_source`), `tests/test_detect_signature.py`, `tests/test_mapping_invariants.py` (`_KNOWN_DICTIONARIES`), `frontend/src/api/signup.ts`, `frontend/src/pages/SignupPage.tsx`, `frontend/src/pages/PropertyConfigPage.tsx`.
   - Do **NOT** add `MEWS` or `CLOUDBEDS` to `night_audit.REQUIRED_REPORTS` (file-upload report checklist remains strictly for file-based PMS sources).
5. **FastAPI Router (`src/usali/pms_api.py`) + Frontend UI (`PropertyConfigPage.tsx` & `IntegrationsPage.tsx`):**
   - Authenticated routes (mounted in `server.py` under `operator_gates`):
     - `GET /api/pms/connections` — (`require_operator`) list org's PMS API connections (filtered by caller's readable property scope; never returns decrypted secrets).
     - `GET /api/properties/{property_id}/pms-connection` — (`require_operator` + `_require_readable_property`) returns `{"connection": PmsConnectionStatus | null}`.
     - `PUT /api/properties/{property_id}/pms-connection` — (`require_grants(ORG_ADMIN)` + `_require_readable_property`) connect/update Mews (`access_token`, optional `external_property_id`, `api_base_url`) or Cloudbeds API key (`access_token`, optional `external_property_id`, `api_base_url`), calling `provider.verify()` **before** persisting.
     - `GET /api/properties/{property_id}/pms-connection/authorize` — (`require_grants(ORG_ADMIN)` + `_require_readable_property`) returns Cloudbeds OAuth2 authorization URL with domain-tagged HMAC-signed `state` (`pms_cloudbeds:{org_id}:{property_id}:{subject}:{expiry}:{mac}`).
     - `DELETE /api/properties/{property_id}/pms-connection` — (`require_grants(ORG_ADMIN)` + `_require_readable_property`) disconnect & wipe encrypted tokens.
     - `POST /api/properties/{property_id}/pms-connection/sync` — (`require_grants(ORG_ADMIN, PROPERTY_GM)` + `_require_readable_property`) triggers an audited on-demand night-audit pull for `business_date` (default: yesterday in property timezone).
   - Public callback router (`pms_callback_router`, mounted alongside `integrations_callback_router` in `src/usali/server.py` without auth gates):
     - `GET /api/pms/cloudbeds/callback` — verifies domain-tagged `pms_cloudbeds:...` HMAC `state`, exchanges OAuth2 code for `access_token` + `refresh_token`, fetches `propertyID` via `verify()`, persists `PmsConnection` under `OrgBoundSessionFactory(request.app.state.db_session_factory, org_id)`, redirects to `/property-config?pms_connected=cloudbeds&property=...` (or `?pms_error=...`).
   - Support-session exclusion: block `/pms-connection/authorize` (all methods) and non-GET `/pms-connection` paths in `_is_support_blocked_surface` (`src/usali/auth.py`).

---

## 2. Database Migration (`migrations/versions/e2e0pmsapi_cloud_pms_connections.py`)

- `revision = "e2e0pmsapi"`, `down_revision = "d2d0rails"`.
- Create table `pms_connection`:
  - `connection_id`: `BigInteger`, PK, autoincrement
  - `org_id`: `sa.Column("org_id", sa.Integer(), sa.ForeignKey("organization.org_id", name="fk_pms_connection_org"), server_default=sa.text("1"), nullable=False, index=True)` (exact `OrgScoped` parity — do NOT call separate `op.create_index` for `ix_pms_connection_org_id`)
  - `property_id`: `String(50)`, `nullable=False`
  - `provider`: `String(20)`, `nullable=False` — `CheckConstraint("provider IN ('mews', 'cloudbeds')", name="ck_pms_connection_provider")`
  - `external_property_id`: `String(128)`, `nullable=True`
  - `access_token`: `Text`, `nullable=True` (ORM uses `EncryptedString`)
  - `refresh_token`: `Text`, `nullable=True` (ORM uses `EncryptedString`)
  - `token_expires_at`: `DateTime(timezone=True)`, `nullable=True`
  - `api_base_url`: `String(255)`, `nullable=True`
  - `last_synced_at`: `DateTime(timezone=True)`, `nullable=True`
  - `last_sync_business_date`: `Date`, `nullable=True`
  - `last_sync_status`: `String(20)`, `nullable=True` — `CheckConstraint("last_sync_status IS NULL OR last_sync_status IN ('ok', 'error')", name="ck_pms_connection_last_sync_status")`
  - `last_sync_error`: `String(500)`, `nullable=True`
  - `connected_at`: `DateTime(timezone=True)`, `nullable=False`, `server_default=sa.func.now()`
  - `connected_by`: `String(64)`, `nullable=False`
  - Composite FK `ForeignKeyConstraint(["org_id", "property_id"], ["property.org_id", "property.property_id"], name="fk_pms_connection_property", ondelete="CASCADE")`
  - `UniqueConstraint("org_id", "property_id", name="uq_pms_connection_org_property")`
- RLS & Grants on `pms_connection`:
  - `ALTER TABLE pms_connection ENABLE ROW LEVEL SECURITY`
  - `ALTER TABLE pms_connection FORCE ROW LEVEL SECURITY`
  - `CREATE POLICY org_wall ON pms_connection USING (org_id = NULLIF(current_setting('usali.org_id', true), '')::int) WITH CHECK (org_id = NULLIF(current_setting('usali.org_id', true), '')::int)` (byte-identical `_PREDICATE` from `l2a0rlswall`)
  - `GRANT SELECT, INSERT, UPDATE, DELETE ON pms_connection TO usali_app`
  - `GRANT USAGE, SELECT ON SEQUENCE pms_connection_connection_id_seq TO usali_app`
- Alter `night_audit_report`:
  - Drop & recreate `ck_night_audit_report_intake_channel` allowing `('upload', 'night_audit', 'email', 'cli', 'pms_api')` (and update `REPORT_INTAKE_CHANNELS` + `NightAuditReport.__table_args__` in `src/usali/models.py`).
  - In `downgrade()`: delete `night_audit_report_review` rows referencing `pms_api` reports, then `DELETE FROM night_audit_report WHERE intake_channel = 'pms_api'`, BEFORE restoring the 4-channel CHECK; drop `pms_connection`.
- Mandatory pin updates:
  - `tests/test_l4_org_grants.py`: update Alembic head pin from `"d2d0rails"` to `"e2e0pmsapi"`.
  - `tests/test_l2_rls_wall.py`: add `"e2e0pmsapi"` to `_STACKED_ORG_WALL` and `"pms_connection"` to expected RLS table set.
  - `tests/test_l1_org_wall_migration.py`: add `"ix_pms_connection_org_id"` to `org_indexes()`.

---

## 3. Configuration & Security Invariants

### 3.1 `src/usali/config.py`
Add settings (all optional, default safe/empty):
- `mews_base_url: str = "https://api.mews.com"`
- `mews_client_token: str = ""`
- `cloudbeds_base_url: str = "https://api.cloudbeds.com/api/v1.2"`
- `cloudbeds_authorize_url: str = "https://hotels.cloudbeds.com/api/v1.1/oauth"`
- `cloudbeds_token_url: str = "https://hotels.cloudbeds.com/api/v1.1/access_token"`
- `cloudbeds_client_id: str = ""`
- `cloudbeds_client_secret: str = ""`
- Include `mews_base_url`, `cloudbeds_base_url`, `cloudbeds_authorize_url`, `cloudbeds_token_url` in `_CREDENTIAL_URL_FIELDS` (and `tests/test_config_failfast.py`) so production enforces HTTPS!
- Validate any per-connection `api_base_url` override: must be `http://` or `https://` (HTTPS-only when `app_env == "prod"`), and reject cloud metadata / loopback SSRF in prod (`169.254.169.254`, `metadata.google.internal`, etc.).

### 3.2 Security & Secrets Handling
- `access_token` and `refresh_token` are ALWAYS stored via `EncryptedString` (AES-256-GCM) and NEVER returned by any API response (responses expose only `has_access_token: bool`, `has_refresh_token: bool`).
- `last_sync_error` is truncated to 500 chars and stripped of any bearer/token values before persisting.
- Cloudbeds OAuth2 `state` uses HKDF-derived `oauth_state_key()` HMAC-SHA256 with 10-minute TTL and explicit domain prefix **`pms_cloudbeds:`** (`pms_cloudbeds:{org_id}:{property_id}:{subject}:{expiry}:{mac}`) verified with constant-time `hmac.compare_digest` — strictly isolated from `integrations_api`'s accounting OAuth state parser!
- Cloudbeds refresh token rotation persists updated `(access_token, refresh_token, token_expires_at)` back to `pms_connection` immediately when refreshed.

---

## 4. Provider Mapping & Financial Normalization

### 4.1 Mews Connector API (`src/usali/mews_adapter.py`)
- Auth payload sent in JSON body: `{"ClientToken": client_token, "AccessToken": access_token, "Client": "OpenHospitality 1.0"}`.
- `verify()` -> `POST {base_url}/api/connector/v1/configuration/get` → extracts `Enterprise.Id`, `Enterprise.Name`, `Enterprise.DefaultCurrencyCode`, `Enterprise.TimeZoneIdentifier`.
- `fetch_night_audit(property_id, business_date)`:
  - Fetches `accountingCategories/getAll`, `orderItems/getAll`, `payments/getAll`, `resources/getAll`, and `reservations/getAll` for `business_date`.
  - Emits exact `Decimal` `StagedRecord(pms_source="MEWS", report_type="pms_api_sync", ...)` — **positive `raw_amount`** for revenue (`ROOM_REVENUE`, `FB_REVENUE`, `PARKING_REVENUE`, `OTHER_REVENUE`) & taxes (`TAX_OCCUPANCY`, `TAX_SALES`), and **negative `raw_amount`** for settlements (`PAYMENT_CARD`, `PAYMENT_CASH`, `PAYMENT_BANK`, `PAYMENT_DIRECT_BILL`) so GL postings Credit revenue/tax and Debit cash/AR/card clearing!
  - Emits `StatisticRecord(pms_source="MEWS", report_type="pms_api_sync", period_label="DAY", ...)` matching `mapping/statistics.yaml`.
- `MewsMock` (`src/usali/mews_mock.py`): deterministic `httpx.MockTransport` / Starlette mock for tests & dev/demo.

### 4.2 Cloudbeds REST API (`src/usali/cloudbeds_adapter.py`)
- Auth header: `Authorization: Bearer {access_token}` (auto-refreshes via `POST {token_url}` when `token_expires_at` is near/past and `refresh_token` is present, returning rotated tokens to persist).
- `verify()` -> `GET {base_url}/getHotelDetails` (with optional `propertyID`) → extracts `propertyID`, `propertyName`, `propertyCurrency.currencyCode`, `propertyTimezone`.
- `fetch_night_audit(property_id, business_date)`:
  - Calls `GET {base_url}/getTransactions` for `business_date` and `GET {base_url}/getDashboard` for `date=business_date`.
  - Emits exact `Decimal` `StagedRecord(pms_source="CLOUDBEDS", report_type="pms_api_sync", ...)` (positive revenue/tax, **negative** payments/settlements) + `StatisticRecord` KPIs.
- `CloudbedsMock` (`src/usali/cloudbeds_mock.py`): deterministic mock supporting `verify()`, OAuth2 token exchange + refresh rotation, `/getTransactions`, and `/getDashboard`.

---

## 5. Frontend UI (`frontend/`)

- **`frontend/src/api/types.ts`:**
  - `PmsApiProvider = 'mews' | 'cloudbeds'`
  - `PmsConnectionStatus`, `PmsConnectionsResponse`, `PropertyPmsConnectionResponse`, `SavePmsConnectionRequest`, `PmsSyncResult`.
- **`frontend/src/api/client.ts`:**
  - `getPmsConnections()`, `getPropertyPmsConnection(propertyId)`, `savePropertyPmsConnection(propertyId, body)`, `getCloudbedsAuthorizeUrl(propertyId)`, `deletePropertyPmsConnection(propertyId)`, `syncPropertyPms(propertyId, businessDate?)`.
- **`frontend/src/api/signup.ts` & `frontend/src/pages/SignupPage.tsx`:**
  - Add `'mews'` and `'cloudbeds'` to `PmsSource` and `SUPPORTED_PMS` to stay aligned with `signup_api.py`.
- **`frontend/src/router.tsx`:**
  - Add `validateSearch` on `propertyConfigRoute` parsing optional `pms_connected`, `property`, `pms_error` query params (matching `integrationsRoute`).
- **`frontend/src/pages/PropertyConfigPage.tsx`:**
  - Update `PMS_SOURCES` to `['OPERA', 'AUTOCLERK', 'CHOICEADVANTAGE', 'HOTELKEY', 'MEWS', 'CLOUDBEDS'] as const`.
  - Read OAuth callback query params (`pms_connected`, `property`, `pms_error`), show toast/banner, and clear search params.
  - Add **`PmsConnectorSection`** card on property detail:
    - Shows current direct API connection status (provider badge, external property ID, last synced timestamp/business date/status, error detail if any).
    - Allows admins to connect **Mews** (Access Token + optional Enterprise ID / API Base URL) or **Cloudbeds** (Connect via OAuth button OR direct API Token + Property ID), and disconnect.
    - Allows admins/GMs to pick a Business Date (defaults yesterday) and click **Sync Night Audit**, displaying inline summary (`X financial rows, Y KPIs, Z facts promoted`).
- **`frontend/src/pages/IntegrationsPage.tsx`:**
  - Add a **Cloud PMS Connectors** card (matching the Bank Feeds card style) displaying connected Cloud PMS property count (`Mews / Cloudbeds`) via `getPmsConnections()` and linking to `/property-config`.
- **Tests:** Update mocks in `PropertyConfigPage.test.tsx` (`getPropertyPmsConnection` etc.) and `IntegrationsPage.test.tsx` (`getPmsConnections`), and add thorough unit tests for both!

---

## 6. Verification & Acceptance Criteria
1. **Migration, Schema Parity & RLS:** `tests/test_l1_org_wall_migration.py`, `tests/test_l2_rls_wall.py`, `tests/test_l4_org_grants.py` pass with `e2e0pmsapi` as head and `pms_connection` under forced `org_wall` RLS.
2. **Existing Registry & Config Pins:** `tests/test_detect_signature.py`, `tests/mapping/test_loader.py`, `tests/test_mapping_invariants.py`, `tests/test_recognition.py`, `tests/test_b1_signup_api.py`, `tests/test_night_audit.py`, `tests/test_config_failfast.py` all pass cleanly.
3. **Phase 1C Suite (`tests/test_phase1c_pms_api.py`):**
   - Mews verify + night-audit pull → stages/promotes USALI financial facts & statistics, posts balanced GL journal entry, records `NightAuditReport(intake_channel='pms_api')`, and is 100% idempotent on second sync.
   - Cloudbeds OAuth2 authorize + domain-tagged HMAC state tampering & cross-callback isolation + callback + refresh-token rotation + API key connect + night-audit pull → full end-to-end promotion.
   - Security: zero decrypted secrets leaked in API responses or `last_sync_error`; support-session blocked on authorize/write; cross-org & non-admin write attempts rejected (`403`/`404`).
   - `ruff check` 0 errors, `mypy --strict` 0 issues.
4. **Frontend:** Full `vitest run` (including updated `PropertyConfigPage.test.tsx` & `IntegrationsPage.test.tsx`), `oxlint` 0 errors, `tsc -b && vite build` clean.
