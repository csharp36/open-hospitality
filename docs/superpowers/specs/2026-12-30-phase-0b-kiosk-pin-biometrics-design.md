# Phase 0B Design Spec — Photo-Free PIN Kiosk, Per-Property Biometric Controls & Multi-Org Kiosk Tenancy

> **Date:** 2026-12-30
> **Parent Strategy:** [international-expansion-research.md](../../strategy/international-expansion-research.md)
> **Status:** Approved Design — Ready for Implementation
> **Alembic Migration:** `b2b0kiosk` (down_revision: `a2a0locale`)

---

## 1. Objective & Scope

Resolve the P0 international workplace privacy & multi-tenant kiosk blockers identified in the codebase readiness audit before Wave 1 (Canada, UK/Ireland, ANZ) and Wave 2 (DACH/EU) expansion:
1. **Photo-Free PIN / Badge Kiosk Mode:** Stop requiring a webcam JPEG photo on every punch (unlawful/disproportionate in Germany/EU under GDPR Art. 9 + BetrVG § 87 and UK under ICO *Serco* 2024). Add `kiosk_auth_mode` (`pin | badge_nfc | photo_audit | biometric_opt_in`) with hashed employee PINs and a photo-free Kiosk PIN pad that never activates `getUserMedia`.
2. **Per-Property Biometric Controls & Jurisdiction Postures:** Move biometric toggle, localized notice version, punch-photo retention days, and Quebec Law 25 60-day CAI declaration date onto `property`. Encode explicit **prohibited** (`GB`, `IE`, `DE`, `AT`, `CH`, `FR`, `ES`, `IT`, `NZ`) and **written-release opt-in** (`AU`, `CA-QC`) postures in `biometric_rules.py`, and wire `biometric_opt_out` + `written_release_signed_on` in `face_enrollment.py` and `kiosk.py`.
3. **Multi-Org Kiosk Tenancy under FORCE-RLS:** Replace founding-org-bound `_device_session()` with a narrow `app.kiosk_token_hash` RLS SELECT policy on `kiosk_device` (mirroring `l3a0aliaslookup` verbatim) so every kiosk request binds to its device's actual `org_id`.

---

## 2. Database Schema & Migration (`b2b0kiosk`)

### `migrations/versions/b2b0kiosk_kiosk_pin_biometrics_multiorg.py`
- `revision = "b2b0kiosk"`, `down_revision = "a2a0locale"`.
- Must pass `tests/test_l1_org_wall_migration.py` `compare_metadata` parity AND `downgrade("j3a0crmref")` → `upgrade("head")` round-trip!
- **Alter `property`:**
  - `kiosk_auth_mode VARCHAR(20) NOT NULL DEFAULT 'photo_audit'`
  - `biometric_enabled BOOLEAN NOT NULL DEFAULT false`
  - `biometric_notice_version VARCHAR(50) NULL`
  - `punch_photo_retention_days INTEGER NOT NULL DEFAULT 90`
  - `biometric_cai_declaration_date DATE NULL`
  - Check constraints (mirrored in `Property.__table_args__`):
    - `ck_property_kiosk_auth_mode`: `kiosk_auth_mode IN ('pin', 'badge_nfc', 'photo_audit', 'biometric_opt_in')`
    - `ck_property_punch_photo_retention_days`: `punch_photo_retention_days >= 0`
- **Alter `employee`:**
  - `kiosk_pin_hash VARCHAR(128) NULL`
  - `biometric_opt_out BOOLEAN NOT NULL DEFAULT false`
  - `preferred_locale VARCHAR(16) NULL`
- **Alter `employee_face_template`:**
  - `written_release_signed_on DATE NULL`
- **RLS Policy on `kiosk_device` (mirroring `l3a0aliaslookup`):**
  - `CREATE POLICY kiosk_token_lookup ON kiosk_device FOR SELECT USING (token_hash = NULLIF(current_setting('app.kiosk_token_hash', true), ''))`
  - `downgrade()` drops `kiosk_token_lookup` policy, drops check constraints, and drops all added columns cleanly.
- Update pinned Alembic head in `tests/test_l4_org_grants.py` from `["a2a0locale"]` to `["b2b0kiosk"]`.

---

## 3. Multi-Org Kiosk Resolution (`src/usali/tenancy.py`, `src/usali/kiosk.py`, `src/usali/server.py`)

- Add `RLS_KIOSK_TOKEN_VAR = "app.kiosk_token_hash"` and `resolve_kiosk_device_org(session: Session, token_hash: str) -> int | None` in `src/usali/tenancy.py`:
  - Runs on a short-lived un-instrumented base session from `request.app.state.db_session_factory` (`src/usali/server.py:385`), falling back to `request.app.state.device_session_factory` only if `db_session_factory` is absent in a synthetic test app.
  - Keep `app.state.device_session_factory` founding-org-bound in `server.py:386-388` so `tests/test_l3_org_resolution.py:589-596` stays green.
  - Sets `SELECT set_config('app.kiosk_token_hash', :token_hash, true)`, selects `KioskDevice.org_id` where `KioskDevice.token_hash == token_hash`, and rolls back the transaction before returning so the setting never leaks.
- Update `require_kiosk_device` in `src/usali/kiosk.py`:
  - Resolves `org_id` from `hash_device_token(x_kiosk_token)` via `resolve_kiosk_device_org`; if `None`, raises `401 unknown kiosk token`.
  - Stores resolved `org_id` on `request.state.kiosk_org_id` and opens an org-bound session via `OrgBoundSessionFactory(base_factory, org_id)` to load/validate `KioskDevice` (`revoked_at`, `last_seen_at`).
- Update `_device_session(request)` to return an org-bound session for `request.state.kiosk_org_id` (using `db_session_factory`), falling back to `request.app.state.device_session_factory` when `kiosk_org_id` is absent.

---

## 4. Biometric Rules & Per-Property Controls

### 4.1 `src/usali/biometric_rules.py`
- Add `BiometricProhibitedError(ValueError)` (subclass of `ValueError` for clean refusal handling).
- Add fields to `BiometricRules`:
  - `prohibited: bool = False`
  - `requires_cai_declaration_days: int = 0` (set to `60` for `CA-QC`)
- Encode explicit postures:
  - `US-CA`: `consent_mode="notice_at_collection"`, `requires_written_release=False`, `retention_after_separation_days=30` (unchanged).
  - **Explicitly Prohibited (`prohibited=True`):** `GB`, `IE`, `DE`, `AT`, `CH`, `FR`, `ES`, `IT`, `NZ` (plus prefix matching for sub-jurisdictions like `GB-ENG`, `DE-BY`, `FR-IDF` if needed, while keeping unknown codes like `US-TX` / `US` raising `UnknownBiometricJurisdiction`).
    - When `biometric_rules_for(jurisdiction)` matches a prohibited jurisdiction, raise `BiometricProhibitedError(...)` naming the jurisdiction and statutory basis (e.g., UK GDPR Art. 9 + ICO *Serco Leisure* Feb 2024; EU GDPR Art. 9 + BDSG § 26 / CNIL / AEPD / Garante; NZ Biometric Processing Privacy Code 2025).
    - Also add a read-only helper `biometric_posture_for(jurisdiction: str | None) -> dict` returning `{ "status": "allowed" | "prohibited" | "unknown", "requires_written_release": bool, "requires_cai_declaration_days": int, "citation": str | None }` for Property Config UI & API responses without throwing!
  - **Strict Opt-In / Written Release (`prohibited=False`, `requires_written_release=True`):**
    - `AU` (and `AU-*` states): Privacy Act 1988 APP 3 + *Jeremy Lee v. Superior Wood Pty Ltd* [2019] FWCFB 2946; `retention_after_separation_days=30`.
    - `CA-QC`: Quebec Law 25 + AELFIT §§ 44–45; `requires_written_release=True`, `requires_cai_declaration_days=60`, `retention_after_separation_days=30`.

### 4.2 Per-Property Enablement & Backwards Compatibility (`kiosk.py`, `face_enrollment.py`, `property_config_api.py`)
- **Compatibility with existing tests & deployments:**
  - `settings.biometric_matching_enabled` acts as the deployment-level capability/kill-switch (if `False` in an existing test that asserts dark-flag `409`, keep behavior predictable!).
  - Wait — let's make sure the interaction between `settings.biometric_matching_enabled` and `Property.biometric_enabled` is crystal clear and doesn't break existing F1–F8 tests:
    - Existing tests set `USALI_BIOMETRIC_MATCHING_ENABLED=true` on a `US-CA` property WITHOUT explicitly toggling `Property.biometric_enabled` or `Property.kiosk_auth_mode`!
    - Therefore, define `_property_biometric_effective(prop: Property, settings: Settings) -> bool`:
      1. If `prop.kiosk_auth_mode in ("pin", "badge_nfc")`: ALWAYS `False` (photo-free modes never run biometrics).
      2. If `prop.kiosk_auth_mode == "biometric_opt_in"`: `prop.biometric_enabled` (allows multi-tenant per-property opt-in even without turning it on for every property in the deployment!).
      3. If `prop.kiosk_auth_mode == "photo_audit"` (legacy default): `prop.biometric_enabled or settings.biometric_matching_enabled` (preserves 100% of existing US-CA F1–F8 tests while letting any property switch to `pin` or turn off biometrics cleanly!).
    - In ALL cases, matching AND enrollment still MUST pass `biometric_rules_for(prop.wage_jurisdiction)` (fail-closed on unknown or prohibited jurisdictions) AND for `CA-QC` verify `prop.biometric_cai_declaration_date is not None and date.today() >= prop.biometric_cai_declaration_date + timedelta(days=60)`.
- **Per-Property Config (`property_config_api.py`):**
  - On `POST /api/properties`:
    - Optional `kiosk_auth_mode: Literal["pin", "badge_nfc", "photo_audit", "biometric_opt_in"] | None = None`. If omitted, default to `"photo_audit"` when `country_code == "US"`, and `"pin"` when `country_code != "US"`!
    - Optional `punch_photo_retention_days: int | None = Field(default=None, ge=0, le=3650)` (default `90` for US, `0` for `pin`/`badge_nfc` if omitted).
    - Enforce the same `422` prohibited/unknown jurisdiction guard if `kiosk_auth_mode="biometric_opt_in"` is requested at creation time.
    - Update exact-dict assertions in `tests/test_sprint1_prod_foundation.py:68-80` and `tests/test_phase0a_locale_currency.py:353-365`.
  - On `PATCH /api/properties/{property_id}`:
    - Accept optional `kiosk_auth_mode`, `biometric_enabled`, `biometric_notice_version`, `punch_photo_retention_days`, `biometric_cai_declaration_date`.
    - Validation guard: if setting `biometric_enabled=True` or `kiosk_auth_mode="biometric_opt_in"` on a property whose `wage_jurisdiction` is prohibited (`BiometricProhibitedError`) or unknown (`UnknownBiometricJurisdiction`), reject with **`422 Unprocessable Entity`** naming the exact legal reason!
    - Also reject `biometric_enabled=True` combined with `kiosk_auth_mode in ("pin", "badge_nfc")` (`422`).
    - Update exact-dict assertion in `tests/test_property_config_api.py:446-455`.
  - Expose `kiosk_auth_mode`, `biometric_enabled`, `biometric_notice_version`, `punch_photo_retention_days`, `biometric_cai_declaration_date`, and `biometric_posture` on `ConfigResponse` (`GET /api/properties/{id}/config`).

### 4.3 Enrollment & Opt-Out Guards (`face_enrollment.py`, `workforce.py`, `kiosk.py`)
- **`POST /api/employees/{employee_id}/face-template`:**
  - Accept optional `written_release_signed_on: Annotated[date | None, Form()] = None`.
  - **Gate order (preserves `test_terminated_employee_cannot_be_enrolled`):** check `terminated` (`409`) and `employee.biometric_opt_out` (`409`) BEFORE per-placement enablement/jurisdiction checks!
  - Check effective biometric enablement on each placement property (refuse `409` if disabled everywhere).
  - Refuse `422` if `biometric_rules_for(jurisdiction)` raises `BiometricProhibitedError` or `UnknownBiometricJurisdiction` (keep exact match for `CA-QC` so bare `"CA"` continues raising `UnknownBiometricJurisdiction`).
  - Refuse `422` if `rules.requires_written_release` and `written_release_signed_on is None`.
  - Refuse `422` if `rules.requires_cai_declaration_days > 0` and any placement property lacks `biometric_cai_declaration_date` or `date.today() < decl + timedelta(days=rules.requires_cai_declaration_days)`.
  - Resolve `notice_version` from placement property's `biometric_notice_version` first, falling back to `settings.biometric_notice_version`.
  - Persist `written_release_signed_on` on `EmployeeFaceTemplate`.
- **`PATCH /api/employees/{employee_id}` (`src/usali/workforce.py`):**
  - Accept optional `biometric_opt_out: bool | None = None` and `preferred_locale: str | None = None` on `EmployeePatchBody`.
  - Reject explicit `{"biometric_opt_out": null}` with `422` and validate `preferred_locale` BCP-47 / `<= 16` chars with `422`.
  - When `biometric_opt_out` flips to `True`, **immediately delete** any existing `EmployeeFaceTemplate` row (and its reference photo from `PhotoStore`, mirroring termination cleanup) and emit an `AuditEvent(action="employee_biometric_opt_out")`.
  - Include `has_kiosk_pin: bool`, `biometric_opt_out: bool`, `preferred_locale: str | None` on `EmployeeModel` and `EmployeeClassificationModel` (keep optional on frontend TS types for test mock compatibility!).
- **Opt-out behavior at punch time (`kiosk.py`):**
  - In `_verify_punch_photo(...)`: if `employee.biometric_opt_out` is `True`, return `(None, None)` immediately (never runs face matching and never flags `no_template`!).
  - In `POST /api/kiosk/identify`: exclude employees with `Employee.biometric_opt_out.is_(True)` from the 1:N candidate query.

### 4.4 Per-Property Punch Photo Retention (`src/usali/timecards.py`)
- Update `purge_approved_photos(session, photo_store, *, retention_days: int | None = None)` so each punch evaluates cutoff against its property's `Property.punch_photo_retention_days` (resolved via `KioskDevice.property_id -> Property`, falling back to `retention_days` arg / 90 if needed).
- When `retention == 0`, treat approved photos as immediately eligible for purge.
- **Multi-property card safety:** Only stamp `card.photos_purged_at` when **all** photo-bearing punches on that card have been purged (`remaining_photos == 0` and `failed == 0`). Keep existing `retention_days=90` callers 100% compatible.

---

## 5. Photo-Free PIN Kiosk API & Frontend UI

### 5.1 Kiosk PIN Management (`src/usali/kiosk.py` `admin_router`)
- Helper functions in `src/usali/kiosk.py`:
  - `hash_kiosk_pin(pin: str) -> str`: validates `^\d{4,6}$`, generates 16-byte random salt, returns `f"pbkdf2_sha256${iterations}${salt_hex}${digest_hex}"` (using `hashlib.pbkdf2_hmac("sha256", ..., 200_000)`).
  - `verify_kiosk_pin(pin: str, stored_hash: str) -> bool`: constant-time `hmac.compare_digest`.
- Endpoints (gated on `require_kiosk_admin` + employee property scope, audited):
  - `PUT /api/employees/{employee_id}/kiosk-pin` with `{ "pin": "1234" }` → returns `200 { "employee_id": ..., "has_kiosk_pin": true }`.
  - `DELETE /api/employees/{employee_id}/kiosk-pin` → clears `kiosk_pin_hash`, returns `204`.

### 5.2 Kiosk Device Endpoints (`src/usali/kiosk.py` `kiosk_router`)
- **`GET /api/kiosk/config` (`KioskConfigModel`):**
  ```python
  class KioskConfigModel(BaseModel):
      matching_enabled: bool
      kiosk_auth_mode: str = "photo_audit"
      require_photo: bool = True
      require_pin: bool = False
  ```
- **`POST /api/kiosk/punch`:**
  - `photo: Annotated[UploadFile | None, File()] = None`
  - `pin: Annotated[str | None, Form()] = None`
  - Mode enforcement:
    - `pin`: **requires valid `pin`** (`409 "kiosk PIN not configured for employee"` if `employee.kiosk_pin_hash is None`; `401 "invalid kiosk PIN"` if missing or mismatch). **Photo is NOT required and NOT stored** (`photo_key=None`, `match_state=None`, `match_score=None`).
    - `badge_nfc`: photo is optional; if omitted, `photo_key=None`, `match_state=None`, `match_score=None`.
    - `photo_audit` / `biometric_opt_in`: `photo` is mandatory (`422 "photo is required for this kiosk mode"` if missing), validated for JPEG magic + size cap, stored in `PhotoStore`, and matched only if `_matching_available` and `not employee.biometric_opt_out`.

### 5.3 Frontend UI Changes (`frontend/`)
- **`frontend/src/api/types.ts` & `frontend/src/api/client.ts`:**
  - Extend `KioskConfig` with optional `kiosk_auth_mode?: 'pin' | 'badge_nfc' | 'photo_audit' | 'biometric_opt_in'`, `require_photo?: boolean`, `require_pin?: boolean`.
  - Extend `postPunch` to accept `photo: Blob | null` and optional `pin?: string` (only appending `photo` / `pin` to `FormData` when present).
  - Add `setEmployeeKioskPin(employeeId, pin)` (`PUT /api/employees/{id}/kiosk-pin`) and `clearEmployeeKioskPin(employeeId)` (`DELETE /api/employees/{id}/kiosk-pin`).
  - Extend `Employee`, `EmployeeUpdate` (`frontend/src/api/types.ts:410`), `PropertyConfig`, `UpdatePropertyRequest`, `UpdatePropertyResponse` with optional Phase 0B fields (`has_kiosk_pin`, `biometric_opt_out`, `preferred_locale`, `kiosk_auth_mode`, `biometric_enabled`, `biometric_notice_version`, `punch_photo_retention_days`, `biometric_cai_declaration_date`, `biometric_posture`).
- **`frontend/src/pages/KioskPage.tsx`:**
  - Read `requirePhoto = config.data?.require_photo ?? true` and `requirePin = config.data?.require_pin ?? false`.
  - **CRITICAL BUG GUARD (`deadTokenError` at lines 523–539):** Narrow `deadTokenError` so `punch.error` ONLY triggers tablet unenrollment on actual device-token errors (`missing kiosk token`, `unknown kiosk token`, `kiosk revoked`) — NEVER on `401 invalid kiosk PIN` or employee-scope `403`!
  - **CRITICAL PRIVACY RULE:** Only call `navigator.mediaDevices.getUserMedia(...)` when `requirePhoto || matching` is `true`! In `pin` or `badge_nfc` mode, the camera is NEVER requested or turned on.
  - **Light-theme contrast when `!cameraOn` (lines 765–799):** Use `chrome.ink` / `chrome.mutedInk` / `chrome.chip` instead of hardcoded `text-white` / `border-white/15` when `!cameraOn`.
  - **Preserve 4-arg `postPunch` calls in existing tests:** Only pass the 5th `pin` arg when `requirePin` is `true`.
  - When `requirePin` is `true` and an employee is selected, render a touch-friendly numeric **PIN pad** (digits 0–9, Backspace, Reset PIN, 4–6 masked dots) right in the kiosk dock before enabling the punch buttons; submit `postPunch(token, employeeId, punchType, null, pin)` and clear the PIN immediately on settle.
  - Add all new Kiosk PIN pad strings cleanly to `frontend/src/i18n/locales/en/kiosk.json` via `useTranslation('kiosk')`.
- **`frontend/src/pages/PropertyConfigPage.tsx`:**
  - Add a dedicated **Time-Clock & Biometric Privacy** card (separate from PMS & Region cards so existing tests stay green; avoid `"reason"` in `<label>` text and avoid a duplicate button named `"Clear"`) allowing Org Admins to configure `kiosk_auth_mode`, `punch_photo_retention_days`, `biometric_enabled`, `biometric_notice_version`, and (for `CA-QC`) `biometric_cai_declaration_date`, with a clear status badge showing the jurisdiction's `biometric_posture`.
- **`frontend/src/pages/EmployeesPage.tsx`:**
  - Add **Set / Clear Kiosk PIN** modal/inline control (4–6 numeric digits) and a dedicated **Biometric Opt-Out** toggle outside the Edit modal form (preserving existing `updateEmployee` & `enrollFaceTemplate` test assertions).

---

## 6. Verification & Acceptance Criteria
1. **Backend:** Full pytest coverage including PostgresContainer migration parity (`compare_metadata` + downgrade/re-upgrade), multi-org kiosk token RLS isolation (Org 2 device authenticates and punches in Org 2 while invisible to Org 1), photo-free PIN punch (`201` with `photo_key=None`, `401` wrong PIN, `409` unset PIN), prohibited jurisdiction refusals (`GB`, `DE`, `NZ`), `AU` written-release requirement, `CA-QC` 60-day CAI declaration gate, `biometric_opt_out` auto-deletion of face template + zero `no_template` flag at punch time, and per-property photo purge retention.
2. **Frontend:** Vitest unit tests covering Kiosk PIN mode (verifying `getUserMedia` is NOT called, PIN pad entry, photo-free `postPunch`), PropertyConfig Time-Clock Privacy card, EmployeesPage PIN & opt-out controls, plus `npm run lint` and `npm run build` clean.
