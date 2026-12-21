# Design: Sprint 1 — Hardened PROD Foundation, Multi-Property Self-Serve, OPERA Email Intake & Real QBO

Date: 2026-12-21
Status: Approved
Scope: Production pilot foundation for a new dedicated GCP project (`app.mandati.ai`, `auth.mandati.ai`, `intake.mandati.ai`) with Cloud KMS CMEK + daily Cloud SQL backups, zero-mock PROD runtime (`USALI_ENV=prod`), self-serve `POST /api/properties` + UI, real Intuit QBO split-host OAuth (`qbo_token_url`), and parameterized Cloudflare Email Intake worker.

*(Follow-on sprints: Sprint 2 Passwordless Email OTP + Passkeys/MFA before live hotel data lands; Sprint 3 Consent-Gated Support Access; Sprint 4 Self-Serve Stripe Billing OH-19.)*

---

## 1. Self-Serve Multi-Property Creation (`POST /api/properties`)

- **Backend (`src/usali/property_config_api.py`):**
  - `POST /api/properties` mounted under `operator_gates`, gated by `require_grants(ORG_ADMIN)` (`403` for non-`org_admin` roles).
  - Request body (`extra="forbid"`):
    - `property_id: str` — normalized uppercase, `^[A-Z0-9_-]{2,16}$`.
    - `name: str` — required non-empty display name (max 200 chars).
    - `pms_source: str` — validated against `detect.supported_pms_sources()`.
    - `wage_jurisdiction: str = "US-FEDERAL"` — non-empty jurisdiction tag.
    - `total_rooms: int | None = None` — optional positive room count; when provided, inserts initial `RoomInventory` effective `date(today.year, 1, 1)`.
    - `calendar_type: Literal["calendar_month", "4-4-5"] | None = None` and `fiscal_year_start_month: int = 1` — when `calendar_type` is provided, inserts `FiscalCalendar`.
  - Rejects duplicate `property_id` within the org with `409 Conflict`.
  - Records `AuditEvent(action="property_created", resource_type="property", resource_id=property_id)`.
- **Frontend (`frontend/src/pages/PropertyConfigPage.tsx`, `api/client.ts`, `api/types.ts`):**
  - `org_admin`-only **"+ Add Property"** button opening a modal form.
  - On success: invalidates `['properties']`, calls `setProperty(created.property_id)` so the operator lands directly on their newly added hotel to configure rooms/calendar and mint its `intake.mandati.ai` email address.

---

## 2. Real Intuit QBO Split-Host OAuth (`qbo_token_url`)

Real Intuit QuickBooks Online uses three distinct hosts:
1. Consent UI: `https://appcenter.intuit.com/connect/oauth2` (`USALI_QBO_AUTHORIZE_URL`)
2. OAuth2 token exchange & refresh: `https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer` (`USALI_QBO_TOKEN_URL`)
3. Accounting v3 API: `https://sandbox-quickbooks.api.intuit.com` (free sandbox) or `https://quickbooks.api.intuit.com` (live) (`USALI_QBO_BASE_URL`)

- Add `qbo_token_url: str = ""` to `Settings` (`src/usali/config.py`).
- Enforce HTTPS in production (`_refuse_dev_secrets_in_prod`) whenever `qbo_token_url` is non-empty and non-loopback.
- Update `exchange_authorization_code()` and `QboClient` (`src/usali/qbo_client.py`) to accept optional `token_url: str = ""`; when empty, retain existing `base_url + "/oauth2/v1/tokens/bearer"` behavior so `qbo-mock` and all tests remain unchanged.
- Pass `settings.qbo_token_url` through `integrations.py` and `server.py`.

---

## 3. Zero-Mock PROD Entrypoints & Base-Only Reference Seed

- **`src/usali/cli.py`**: Add `usali seed-base` command running only idempotent USALI schedule seeding (`seed_schedules`) and global PMS mapping dictionaries (`load_mappings`) — zero properties, zero employees, zero synthetic financials.
- **`scripts/cloud/entrypoint.prod.sh`**: `exec usali serve --host 0.0.0.0 --port "${PORT:-8080}" --proxy-headers` (no loopback mocks).
- **`scripts/cloud/job.prod.sh`**: `alembic upgrade head && usali seed-base` (no mocks, no `demo_seed.py`).

---

## 4. Hardened PROD GCP Bootstrap (CMEK + Backups), Clean Keycloak & Deploy Workflow

- **`scripts/cloud/make_cloud_realm.py` & `scripts/cloud/configure_auth.py` (`--prod`):**
  - Strips all `dev-*` users and demo organizations completely when `--prod` is set; `configure_auth.py --prod` configures only `usali-admin` client secret, runtime realm-management roles, and login theme (never reads `usali-demo-persona-passwords`).
- **`scripts/cloud/bootstrap.sh` (`ENV_MODE=prod`, `ENABLE_CMEK=true`):**
  - Enables `cloudkms.googleapis.com`, creates regional KMS keyring `usali-prod` + symmetric key `usali-data-key` (`90d` rotation), binds Cloud SQL and GCS service agents with `roles/cloudkms.cryptoKeyEncrypterDecrypter`.
  - Provisions Cloud SQL Postgres 16 (`usali-prod`, `db-f1-micro`, 10 GB HDD, `--no-storage-auto-increase`, `--backup-start-time=09:00`, `--retained-backups-count=14`, CMEK disk encryption when enabled) and GCS photos bucket (CMEK default encryption when enabled).
  - Skips `usali-demo-persona-passwords` in prod; provisions `usali-email-intake-secret`.
- **`scripts/cloud/deploy_prod.sh` & `.github/workflows/deploy-prod.yml`:**
  - Dedicated `prod` GitHub environment with `USALI_ENV=prod`, `USALI_BIOMETRIC_MATCHING_ENABLED=false`, `USALI_CRM_PROVIDER=""`, `app.mandati.ai` / `auth.mandati.ai` / `intake.mandati.ai`, Postmark SMTP, optional Gemini (`PROD_LLM_PROVIDER`), and optional Intuit QBO (`PROD_QBO_BASE_URL`, `PROD_QBO_AUTHORIZE_URL`, `PROD_QBO_TOKEN_URL`, `PROD_QBO_CLIENT_ID`, `usali-qbo-client-secret`).

---

## 5. Cloudflare Email Intake & PROD Pilot Runbook

- Update `.github/workflows/deploy-email-intake.yml` to pass `--var "INTAKE_URL:${INTAKE_URL}"` from `vars.EMAIL_INTAKE_URL` (defaulting to `https://app.mandati.ai/api/intake/email`).
- Add `docs/deploy/prod-pilot-runbook.md` detailing the full setup sequence (new GCP project → CMEK bootstrap → Keycloak `--prod` + Cloudflare DNS → `deploy-prod.yml` → `intake.mandati.ai` + OPERA 2nd email → free Intuit QBO Sandbox → clean teardown of old demo).
