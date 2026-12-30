# Phase 1A Design Spec — Multilingual Kiosk (`es-US`, `fr-CA`), Keycloak `es`/`fr` Bundles & Flexible Pay Schedules

> **Date:** 2026-12-30
> **Parent Strategy:** [international-expansion-research.md](../../strategy/international-expansion-research.md)
> **Status:** Ready for Review & Autonomous Execution
> **Alembic Migration:** None required (`Employee.preferred_locale`, `Property.locale`, and `PaySchedule.frequency: String(20)` already exist!)

---

## 1. Objective & Scope

Ship the highest-ROI Wave 1 localization & payroll-cadence capabilities on top of our completed Phase 0 (0A–0D) foundation:
1. **Multilingual Kiosk (3-Layer Locale Model — Immediate US Win + Quebec Bill 96 Kiosk Gate):**
   - Ship complete **Spanish (`es`)** and **French (`fr` / `fr-CA`)** translation bundles (`common`, `nav`, `kiosk`), plus Anglophone regional terminology overrides (`en-GB`, `en-AU`, `en-CA`).
   - Add a **1-Tap Language Pill (`EN | ES | FR`)** on `KioskPage.tsx` that defaults to the property's locale, auto-switches to an employee's `preferred_locale` upon selection/identification, and resets cleanly to the kiosk default on `resetToIdle()` without affecting any manager's session.
   - Expose `preferred_locale` editor on `EmployeesPage.tsx` and surface `property_locale` on `GET /api/kiosk/config` + `preferred_locale` on kiosk roster/search/identify responses.
2. **Keycloak Login Localization (`es` & `fr`):**
   - Ship `messages_es.properties` and `messages_fr.properties` in both `scripts/cloud/keycloak-theme/open-hospitality/login/messages/` and `keycloak/themes/usali/login/messages/`.
3. **Flexible International Pay Schedules (`weekly`, `biweekly`, `semi_monthly`, `monthly`):**
   - Unlock UK/EU **monthly**, **semi-monthly**, and **weekly** payroll periods in `src/usali/timecards.py` (`period_for`, `assemble_timecard`) and `src/usali/pii_api.py` (`PUT /api/payroll/properties/{property_id}/pay-schedule`), preserving 100% existing biweekly US behavior and tests.

---

## 2. Backend Changes

### 2.1 Flexible Pay Schedules (`src/usali/timecards.py`, `src/usali/pii_api.py`)
- Define `PAY_FREQUENCIES: frozenset[str] = frozenset({"weekly", "biweekly", "semi_monthly", "monthly"})`.
- Upgrade `period_for(business_date: date, anchor: date, *, frequency: str = "biweekly") -> tuple[date, date]` in `src/usali/timecards.py`:
  - `"biweekly"` (default): unchanged 14-day grid from `anchor`.
  - `"weekly"`: 7-day grid from `anchor` (`index = (business_date - anchor).days // 7`).
  - `"semi_monthly"`: `1st–15th` of `business_date`'s month if `business_date.day <= 15`, else `16th–last_day_of_month` (`calendar.monthrange`).
  - `"monthly"`: `1st–last_day_of_month` (`calendar.monthrange`).
  - Unknown frequency raises `ValueError(f"unsupported pay frequency: {frequency!r}")`.
- Add helper `resolve_employee_pay_schedule(session: Session, employee_id: int, on_date: date, *, default_anchor: date) -> tuple[str, date]` in `src/usali/timecards.py`:
  - Uses `assignments.primary_assignment_on(session, employee_id, on_date)` (`src/usali/assignments.py:197`) — NEVER unordered `property_ids_on`.
  - If `None`, falls back to `assignments.assignments_on(session, employee_id, on_date, active_only=False)` looking for `a.is_primary` (handles reopened terminated cards cleanly).
  - Catches `AmbiguousPrimaryError` so a kiosk punch never 500s under the wage rule, falling back cleanly to `("biweekly", default_anchor)`.
  - Loads `PaySchedule` for the resolved `property_id`; returns `(schedule.frequency, schedule.anchor)` if found, else `("biweekly", default_anchor)`.
- Update `assemble_timecard(session, employee_id, in_period, *, anchor, frequency: str | None = None)`:
  - When `frequency is None`: call `resolve_employee_pay_schedule(session, employee_id, in_period, default_anchor=anchor)`.
- Update `src/usali/payroll_run.py:734-737` (`assemble_pay_run_entries`):
  - Load `PaySchedule` for `property_id` BEFORE calling `period_for(...)`, passing `schedule.anchor` and `frequency=schedule.frequency` when present so `weekly`/`semi_monthly`/`monthly` pay runs align with `assemble_timecard`!
- Update `src/usali/schedule_api.py:745` & `:1551`:
  - Replace single-period `Timecard.period_start == period_start` lookup with range overlap (`Timecard.period_start <= week_end, Timecard.period_end >= sched.week_start`) so monthly/semi-monthly periods straddling a Mon–Sun schedule week match cleanly!
- Update `PUT /api/payroll/properties/{property_id}/pay-schedule` in `src/usali/pii_api.py`:
  - Validate `body.frequency in PAY_FREQUENCIES` (else `422`).
  - For `body.frequency == "biweekly"`: preserve the exact existing `(body.anchor - platform_anchor).days % 14 != 0` 422 check!
  - For `body.frequency == "weekly"`: check `(body.anchor - platform_anchor).days % 7 != 0` (`422`).
  - For `body.frequency in ("semi_monthly", "monthly")`: accept any valid `date` anchor (no modulo-14 restriction).

### 2.2 Kiosk Locale Surfaces (`src/usali/kiosk.py`)
- Add `property_locale: str = "en-US"` to `KioskConfigModel` (`GET /api/kiosk/config`), populated from `prop.locale` (updating exact-dict assertions in `tests/test_kiosk_face.py:508-537` AND `tests/test_phase0b_kiosk_pin_biometrics.py:244-249` where `BER1` has `locale="de-DE"`).
- Add `preferred_locale: str | None = None` to `KioskEmployeeModel` (inherited by `KioskRosterEmployeeModel`) and `IdentifyResultModel`, populated from `employee.preferred_locale` in `GET /api/kiosk/employees`, `GET /api/kiosk/search`, and `POST /api/kiosk/identify` (updating exact key-set assertions in `tests/test_kiosk_face.py:457` and `tests/test_kiosk_punch_api.py:381` to `{"employee_id", "full_name", "preferred_locale"}`).

---

## 3. Frontend & Keycloak Localization

### 3.1 `i18next` Translation Bundles (`frontend/src/i18n/`)
- Add complete, natural hospitality translations for:
  - `frontend/src/i18n/locales/es/{common,nav,kiosk}.json` (North American Spanish — *Registrar entrada*, *Iniciar almuerzo*, *Terminar almuerzo*, *Registrar salida*, *Ingrese su PIN*, *En turno*, etc.)
  - `frontend/src/i18n/locales/fr/{common,nav,kiosk}.json` (Quebec French / Bill 96 — *Pointage d'entrée*, *Début du dîner*, *Fin du dîner*, *Pointage de sortie*, *Entrez votre NIP*, *En service*, etc.)
  - `frontend/src/i18n/locales/en-GB/nav.json` (UK terminology overrides: `"Debtors & Creditors"` for AR/AP, `"Nominal Ledger"` for GL)
  - `frontend/src/i18n/locales/en-AU/nav.json` (AU terminology overrides: `"Payables & Receivables"`, `"General Ledger"`)
- Register all bundles synchronously in `frontend/src/i18n/index.ts` with `fallbackLng: 'en'`, `supportedLngs: ['en', 'en-US', 'en-CA', 'en-GB', 'en-AU', 'en-NZ', 'es', 'es-US', 'es-MX', 'fr', 'fr-CA', 'fr-FR']`, `nonExplicitSupportedLngs: true`.
- Keep default active language `'en'` on app startup and in `setupTests.ts` so every existing English test assertion stays 100% untouched!

### 3.2 Kiosk 3-Layer Locale Switcher (`frontend/src/pages/KioskPage.tsx`)
- Add `property_locale?: string` to `KioskConfig` and `preferred_locale?: string | null` to `KioskEmployee` / `KioskRosterEmployee` / `KioskIdentifyResult` (`types.ts:754`) in `frontend/src/api/types.ts`.
- Extend `selected` state (`KioskPage.tsx:340`) to carry `preferredLocale?: string | null` populated from roster (`:704`), search (`:773`), and identify (`:496`).
- Compute effective kiosk language cleanly with `i18n.getFixedT(kioskLang, 'kiosk')` (so switching kiosk language NEVER mutates the global `i18next` language of other pages or leaks across tests!):
  1. If `manualLang` is set by the 1-tap pill → use `manualLang`.
  2. Else if an employee is selected and has a supported `preferredLocale` (`es*` → `'es'`, `fr*` → `'fr'`, `en*` → `'en'`) → use that language.
  3. Else use `config.data?.property_locale` (`fr*` → `'fr'`, `es*` → `'es'`, default `'en'`).
- **Pass `t` (from `getFixedT(kioskLang, 'kiosk')`) as a prop into `RosterTile` (`KioskPage.tsx:245-290`)** so roster status badges translate cleanly in `ES`/`FR` mode!
- Pass effective locale into `KioskClock` (`KioskPage.tsx:77-95`) so time & date format in the active kiosk language!
- Render a compact, accessible **1-Tap Language Pill (`EN` / `ES` / `FR`)** in the kiosk top bar (`aria-label="Kiosk language"`), and reset `manualLang` back to `null` inside `resetToIdle()`.

### 3.3 Employee Preferred Kiosk Language Control (`frontend/src/pages/EmployeesPage.tsx`)
- Add a clean **Kiosk language** selector (`Default`, `English`, `Español`, `Français`) in the employee row/actions outside `EditModal` (so existing `EditModal` exact-payload test `EmployeesPage.test.tsx:235` stays 100% green!), calling `updateEmployee(id, { preferred_locale: value || null })`.

### 3.4 Keycloak `es` & `fr` Login Message Bundles
- Create matching translated property bundles (using Java `MessageFormat` doubled apostrophes `''` in French strings so `{0}` placeholders interpolate cleanly!):
  - `scripts/cloud/keycloak-theme/open-hospitality/login/messages/messages_es.properties` (all 7 `ohOtp*` keys)
  - `scripts/cloud/keycloak-theme/open-hospitality/login/messages/messages_fr.properties` (all 7 `ohOtp*` keys)
  - `keycloak/themes/usali/login/messages/messages_es.properties` (all 11 `usali*` keys)
  - `keycloak/themes/usali/login/messages/messages_fr.properties` (all 11 `usali*` keys)

---

## 4. Verification & Acceptance Criteria
1. **Backend:** Full pytest suite covering `period_for` (`weekly`, `biweekly`, `semi_monthly` incl. Feb leap/non-leap, `monthly`), `assemble_timecard` with property-level `PaySchedule`, `PUT /api/payroll/properties/{id}/pay-schedule` across all 4 frequencies, and `kiosk.py` `property_locale` + `preferred_locale` on `/config`, `/roster`, `/search`, `/identify`.
2. **Frontend:** Vitest covering `i18n` `es` & `fr` bundles, `KioskPage` 1-tap `EN/ES/FR` pill + auto-switching to employee's `preferred_locale` + reset on idle without mutating global i18n, and `EmployeesPage` preferred language update, plus `oxlint` and `tsc -b && vite build` clean.
