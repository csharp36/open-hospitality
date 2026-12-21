# Design: Sprint 3 (Consent-Gated Support Access) & Sprint 4 (Self-Serve Stripe Billing OH-19)

Date: 2026-12-21
Status: Approved

---

## Sprint 3 — Consent-Gated One-Time Support Access (`w1a0support`)

### 1. Security Model
- **Zero standing developer access:** Platform support engineers hold Keycloak realm role `platform_support` (NOT in `OPERATOR_ROLES`; zero `role_assignment` rows in any tenant org → `403` everywhere without an active tenant grant).
- **100% FORCE-RLS `support_access_grant` table (migration `w1a0support`, head after `v1a0notify`):**
  - Columns: `grant_id` (PK), `org_id` (OrgScoped, NOT NULL, `ix_support_access_grant_org_id`), `code_hash` (SHA-256 hex, UNIQUE), `scope` (`CHECK IN ('read_only', 'read_write')`), `reason` (non-empty text), `created_by_subject`, `created_by_username`, `created_at`, `expires_at`, `redeemed_at`, `redeemed_by_subject`, `redeemed_by_username`, `session_token_hash` (SHA-256 hex, nullable, UNIQUE), `revoked_at`, `revoked_by_subject`.
  - One-time codes carry `<org_alias>.<24-byte-secret>` and redeemed session tokens carry `<org_alias>.<32-byte-secret>`. Because `<org_alias>` prefixes the token, redemption and request validation bind `ActiveOrgSessionFactory` FIRST and query `support_access_grant` strictly inside `FORCE RLS` (zero RLS exclusion needed).
- **Request-gate enforcement (`src/usali/auth.py`):**
  - `X-Support-Grant` header accepted ONLY when the bearer JWT carries `platform_support`.
  - `require_active_org` verifies `session_token_hash`, `redeemed_by_subject == principal.subject`, `revoked_at is None`, `expires_at > now()`, stashes `request.state.support_grant = SupportGrantContext(...)`.
  - **Hard read-only gate:** if `scope == "read_only"` and `request.method not in ("GET", "HEAD", "OPTIONS")` (except `POST /api/support/end`), refuses with `403 "support session is read-only"`.
  - **Permanent exclusions:** support sessions NEVER gain `payroll_admin`, are refused (`403`) on `/api/pii/*` (ADR-004), `/api/payroll/*` writes, `/api/integrations` mutations, and `/api/support/grants` create/revoke. ADR-006 suppression remains fully enforced.
  - Every grant creation, redemption, revocation, and support-session end emits an `AuditEvent` visible to the tenant's `org_admin`.

### 2. HTTP API (`src/usali/support_api.py`)
- `POST /api/support/grants` (`org_admin`, `operator_gates`): creates grant (`scope`, `ttl_hours` 1..24, `reason`), returns `one_time_code` once.
- `GET /api/support/grants` (`org_admin`, `operator_gates`): lists org's grants + recent support `AuditEvent` entries.
- `POST /api/support/grants/{grant_id}/revoke` (`org_admin`, `operator_gates`): sets `revoked_at = now()`, killing any active support session on the very next request.
- `POST /api/support/redeem` (`require_roles(PLATFORM_SUPPORT)` — no `require_active_org`): parses `<org_alias>.<secret>`, atomically redeems single-use grant inside org RLS, returns `{ support_session_token, grant_id, org_alias, org_name, scope, expires_at }`.
- `POST /api/support/end` (`require_roles(PLATFORM_SUPPORT)` + `X-Support-Grant`): immediately revokes/ends the caller's active support session.

### 3. Frontend (`frontend/src/pages/SupportPage.tsx`, `Layout.tsx`, `api/client.ts`)
- Tab-scoped `sessionStorage` support session (`frontend/src/lib/supportSession.ts`) attached automatically as `X-Support-Grant` + `X-Active-Org` by `api/client.ts`.
- Persistent amber top banner in `Layout.tsx` whenever a support session is active (`SUPPORT SESSION · <Org> · Read-Only · Expires ... · End Session`).
- `/support` page: Owner view (create one-time grant, 1-click copy, active/past grants with instant Revoke, immutable support activity log) + Support Engineer tab (redeem one-time code).

---

## Sprint 4 — Self-Serve Stripe Billing (`OH-19`, `x1a0billing`)

### 1. Data Model & Port (`x1a0billing`, `src/usali/billing_provider.py`)
- FORCE-RLS `org_subscription` table (unique on `org_id`): `stripe_customer_id`, `stripe_subscription_id`, `plan_code`, `status` (`trialing` | `active` | `past_due` | `canceled` | `incomplete`), `property_seats`, `trial_ends_at`, `current_period_end`, `cancel_at_period_end`, `updated_at`.
- `BillingProvider` Protocol (ADR-009):
  - `StripeBillingProvider`: Stripe REST API v1 over existing `httpx` (zero new pip dependencies) + HMAC-SHA256 `Stripe-Signature` verification (±300s tolerance).
  - `LocalMockBillingProvider`: zero-network in-memory/deterministic adapter for CI & local dev.
- Checkout sessions configure `subscription_data[trial_period_days]=30`, `payment_method_collection=always`, `allow_promotion_codes=true` (supports 100%-off founder/pilot coupons), and `quantity = max(1, property_count)`.

### 2. Onboarding, Seat Sync & API (`src/usali/billing_api.py`)
- `POST /api/signup/complete`: when live billing is enabled (`USALI_BILLING_PROVIDER=stripe`), automatically creates a Checkout Session and returns `checkout_url` so new owners add their card on file immediately ($0.00 due today for 30 days, auto-converts on day 31).
- `POST /api/properties`: best-effort syncs `quantity` on active Stripe subscriptions when a hotel adds another property.
- Endpoints: `GET /api/billing/status`, `POST /api/billing/checkout` (`org_admin`), `POST /api/billing/portal` (`org_admin`), `POST /api/billing/webhook` (ungated, HMAC-verified).
- Adds `billing` item to `src/usali/checklist.py` and `/billing` page in frontend.
