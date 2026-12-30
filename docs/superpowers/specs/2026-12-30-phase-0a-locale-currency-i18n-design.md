# Phase 0A Design Spec — Property Locale/Currency Schema, Locale-Safe Parsing/Formatting & i18n Plumbing

> **Date:** 2026-12-30
> **Parent Strategy:** [international-expansion-research.md](../../strategy/international-expansion-research.md)
> **Status:** Approved Design — Ready for Implementation
> **Alembic Migration:** `a2a0locale` (down_revision: `z1a0str`)

---

## 1. Objective & Scope

Lay the non-breaking multi-currency, locale, and internationalization (i18n) foundation required before any Wave 1 international market (Canada, UK/Ireland, ANZ) or Phase 0B–0D tracks (photo-free PIN kiosk, `AccountingProvider`, international Plaid/Stripe/deposit rails) can ship.

### In Scope (Phase 0A)
1. **Property Schema & Config API:** Add `country_code`, `currency`, and `locale` to `property`, widen `wage_jurisdiction` to `String(20)`, expose on read/create/patch APIs, and enforce a `409 Conflict` currency-lock once financial facts exist.
2. **Backend Locale-Safe Parsing & Formatting:**
   - Pure `src/usali/locale_fmt.py` formatting module (`currency_symbol`, `fmt_money`, `fmt_currency`).
   - Locale-parameterized `parse_amount`, `parse_paren_amount`, and international date parsing in `src/usali/normalize.py`.
   - Thread property `currency` & `locale` through `packet.py`, `packet_render.py`, `notifications.py`, `anomalies.py`, and `ai_tools.py`.
   - Upgrade AI numeric grounding (`src/usali/llm_provider.py`) to verify international currency symbols and comma decimals.
3. **Frontend Multi-Currency Formatting & i18n Plumbing:**
   - Add `country_code`, `currency`, `locale` to `PropertyInfo`, `CreatePropertyRequest`, `UpdatePropertyRequest`, and `PropertyConfigPage`.
   - Replace hardcoded `'en-US'`, `'USD'`, and literal `$` formatting across `frontend/src/lib/format.ts` and the 12+ pages using `usePropertyFormat()` backed by `useGlobalProperty().selected`.
   - Install `i18next` + `react-i18next`, initialize modular namespaces (`common`, `nav`, `kiosk`), migrate `Layout.tsx` nav labels & `KioskPage.tsx` strings as proof-of-pipeline.
4. **Keycloak Theme i18n Plumbing:** Enable `internationalizationEnabled: true` in `keycloak/realm-usali.json` and migrate `scripts/cloud/keycloak-theme/open-hospitality/login/oh-email-otp.ftl` and `keycloak/themes/usali/login/login.ftl` to `${msg("...")}` keys backed by `messages_en.properties`.

### Explicitly Out of Scope (Deferred to Phase 0B–0D & Wave 1)
- Kiosk photo optionality / PIN pad / biometric per-property toggle (**Phase 0B**).
- `AccountingProvider` protocol & Xero adapter (**Phase 0C** / Wave 1).
- Plaid `country_codes`, Stripe multi-currency/tax, rail-tagged `DepositAccount` (**Phase 0D**).
- Full string extraction across the other 32 frontend pages and translated `fr-CA`/`es-US`/`de-DE` copy packs (Wave 1).

---

## 2. Database Schema & Migration (`a2a0locale`)

### `migrations/versions/a2a0locale_property_locale_currency.py`
- `revision = "a2a0locale"`, `down_revision = "z1a0str"`.
- All DB tests run on Postgres 16 (`PostgresContainer("postgres:16")`) and `tests/test_l1_org_wall_migration.py` enforces **both** `compare_metadata(..., Base.metadata)` parity and `downgrade("j3a0crmref")` → `upgrade("head")` round-tripping.
- `upgrade()` alters `property`:
  - Add `country_code VARCHAR(2) NOT NULL DEFAULT 'US'`
  - Add `currency VARCHAR(3) NOT NULL DEFAULT 'USD'`
  - Add `locale VARCHAR(16) NOT NULL DEFAULT 'en-US'`
  - Alter `wage_jurisdiction` from `VARCHAR(10)` to `VARCHAR(20)` (`existing_type=sa.String(10), existing_nullable=True`, **NO `server_default`** — `tests/test_assignments_migration.py:70-77` asserts `column_default IS NULL`).
  - Add `CheckConstraint("length(country_code) = 2", name="ck_property_country_code_iso2")`
  - Add `CheckConstraint("length(currency) = 3", name="ck_property_currency_iso3")`
- `downgrade()` cleanly reverses every change:
  - Drop `ck_property_currency_iso3` and `ck_property_country_code_iso2`
  - Alter `wage_jurisdiction` back to `VARCHAR(10)` (`existing_type=sa.String(20), existing_nullable=True`)
  - Drop `locale`, `currency`, `country_code`
- Update pinned Alembic head in `tests/test_l4_org_grants.py:358` from `["z1a0str"]` to `["a2a0locale"]`.

### SQLAlchemy Model (`src/usali/models.py` — `Property`)
Declare matching `CheckConstraint`s in `Property.__table_args__` so `compare_metadata` passes cleanly:
```python
__table_args__ = (
    UniqueConstraint("org_id", "property_id", name="uq_property_org"),
    CheckConstraint("length(country_code) = 2", name="ck_property_country_code_iso2"),
    CheckConstraint("length(currency) = 3", name="ck_property_currency_iso3"),
)
country_code: Mapped[str] = mapped_column(String(2), server_default="US", default="US")
currency: Mapped[str] = mapped_column(String(3), server_default="USD", default="USD")
locale: Mapped[str] = mapped_column(String(16), server_default="en-US", default="en-US")
wage_jurisdiction: Mapped[str | None] = mapped_column(String(20), nullable=True)
```

---

## 3. Backend API Contracts

### Validation Rules (`src/usali/property_config_api.py` & `src/usali/signup_api.py`)
- `country_code`: trimmed uppercase `^[A-Z]{2}$` (default `"US"` on `CreatePropertyRequest`).
- `currency`: trimmed uppercase `^[A-Z]{3}$` (default `"USD"` on `CreatePropertyRequest`).
- `locale`: trimmed BCP 47 tag `^[a-z]{2,3}(-[A-Za-z0-9]{2,8})*$` max 16 chars (default `"en-US"` on `CreatePropertyRequest`).
- `wage_jurisdiction`: max 20 chars (up from 10) in both `property_config_api.py` and `signup_api.py:82` (`CompleteRequest.wage_jurisdiction`).
- `timezone`: optional `str | None = None` on `CreatePropertyRequest` and `UpdatePropertyRequest` (validated against `zoneinfo.ZoneInfo` when provided; preserves existing `"America/Los_Angeles"` server default when omitted).

### Endpoints Updated
1. **`GET /api/properties` (`src/usali/portal_api.py` — `PropertyInfoModel`):**
   - Add `country_code: str = "US"`, `currency: str = "USD"`, `locale: str = "en-US"`, `timezone: str = "America/Los_Angeles"`.
   - Populate from `Property` registry row when present; default cleanly when a fact-only synthetic test property has no registry row.
2. **`POST /api/properties` (`CreatePropertyRequest` / `CreatePropertyResponse`):**
   - Accept optional `country_code`, `currency`, `locale`, `timezone` (defaulting to `"US"`, `"USD"`, `"en-US"`, `"America/Los_Angeles"` for full backwards compatibility).
   - Return them in `CreatePropertyResponse` (and update exact-dict assertion in `tests/test_sprint1_prod_foundation.py:68-76`).
3. **`PATCH /api/properties/{property_id}` (`UpdatePropertyRequest` / `UpdatePropertyResponse`):**
   - Accept optional `country_code`, `currency`, `locale`, `timezone` alongside existing `pms_source` and `detection_aliases`.
   - **Currency-lock invariant:** If `body.currency is not None` and `body.currency != prop.currency.upper()`, check if any promoted facts or GL entries (`UsaliFinancialFact`, `UsaliStatisticFact`, `UsaliLedgerBalanceFact`, `UsaliSegmentFact`, `JournalEntry`) exist for `property_id`; if so, raise `HTTPException(409, detail=f"Cannot change currency for {property_id} to {body.currency}: financial facts or journal entries already exist under {prop.currency}")`.
   - Return `country_code`, `currency`, `locale`, `timezone` in `UpdatePropertyResponse` (and update exact-dict assertion in `tests/test_property_config_api.py:446-451`).
4. **`GET /api/properties/{property_id}/config` (`ConfigResponse` at `src/usali/property_config_api.py:133-142`):**
   - Include `country_code`, `currency`, `locale`, `timezone` so `PropertyConfigPage` reads and edits them seamlessly.
5. **`GET /api/portfolio/rollup` (`src/usali/portfolio.py`):**
   - Include per-property `currency` and `locale` on each property row AND `currencies_aligned: bool` + `currency: str | None` (the shared currency when aligned, `None` when mixed — mirroring `fiscal_calendars_aligned`) so `PortfolioPage` safely labels/guards mixed-currency rollups.

---

## 4. Backend Parsing, Formatting & AI Grounding

### 4.1 `src/usali/locale_fmt.py` (New Pure Module)
- `CURRENCY_SYMBOLS: dict[str, str]`:
  - `USD -> "$"`, `CAD -> "CA$"`, `GBP -> "£"`, `EUR -> "€"`, `AUD -> "A$"`, `NZD -> "NZ$"`, `CHF -> "CHF "`, `INR -> "₹"`, `AED -> "AED "`. Fallback for unknown ISO code `XYZ` → `"XYZ "`.
- `currency_symbol(currency: str = "USD") -> str`
- `fmt_money(value: Decimal | int | float | str, *, currency: str = "USD", locale: str = "en-US", decimals: int = 2) -> str`:
  - Handles negative sign cleanly (`-£1,234.56`, `-1.234,56 €`, `-CA$1,234.56`).
  - Grouping & decimal rules by locale prefix:
    - `de-CH` / `fr-CH` / `it-CH`: `’` (or `'`) thousands, `.` decimal, prefix `CHF ` (`CHF 1'234.56`).
    - `de-DE` / `de-AT` / `fr-FR` / `es-ES` / `it-IT`: `.` (or space for `fr-FR`) thousands, `,` decimal, trailing ` €` (`1.234,56 €`).
    - `fr-CA`: space thousands, `,` decimal, trailing ` $` (`1 234,56 $`).
    - `en-IN`: Indian grouping (`12,34,567.89`), prefix `₹`.
    - Default (`en-US`, `en-GB`, `en-CA`, `en-AU`, `en-NZ`, `en-AE`): `,` thousands, `.` decimal, symbol prefix (`$1,234.56`, `£1,234.56`, `CA$1,234.56`, `A$1,234.56`, `AED 1,234.56`).
- `currency_header_unit(currency: str = "USD") -> str`: Returns `"$"` for `USD`, `"£"` for `GBP`, `"€"` for `EUR`, or ISO code (`"CAD"`, `"AUD"`, `"CHF"`, `"AED"`) for multi-char prefixes so report table headers read cleanly (`Amount ($)`, `Amount (£)`, `Amount (CAD)`).

### 4.2 `src/usali/normalize.py` (Locale-Safe Parsing)
- `parse_amount(text: str, *, decimal_sep: str = ".", thousands_sep: str = ",") -> Decimal`:
  - Strips common currency markers (`CA$`, `NZ$`, `A$`, `US$`, `CHF`, `AED`, `USD`, `CAD`, `GBP`, `EUR`, `AUD`, `NZD`, `INR`, `$`, `£`, `€`, `₹`), whitespace, and non-breaking spaces (`\u00a0`, `\u202f`).
  - Removes `thousands_sep` (including apostrophe `'` / `’` when `thousands_sep == "'"` or spaces when `thousands_sep == " "`), then replaces `decimal_sep` with `.`.
  - Default args (`decimal_sep="."`, `thousands_sep=","`) keep 100% existing US behavior.
- `parse_paren_amount(text: str, *, decimal_sep: str = ".", thousands_sep: str = ",") -> Decimal`:
  - Preserves strict US regex path when `decimal_sep == "."` and `thousands_sep == ","`, and supports European/Swiss/French accounting negatives like `(1.234,56)`, `(1 234,56)`, `-1.234,56` when parameterized.
- `parse_localized_date(text: str, *, date_order: Literal["MDY", "DMY", "YMD"] = "MDY") -> date`:
  - Always accepts ISO `YYYY-MM-DD`; otherwise parses `/` or `.` or `-` separated 4-digit or 2-digit year dates according to `date_order`.

### 4.3 Parameterize Backend Renderers & Formatters
- `src/usali/packet.py`: Include `"currency": prop_currency, "locale": prop_locale` on the returned `ReportingPacket` dict (defaulting `"USD"` / `"en-US"`). Replace hardcoded `$` in `_build_executive_summary()` (`packet.py:319-373`) with `fmt_money(..., currency=currency, locale=locale)`.
- `src/usali/packet_render.py`: Read `currency = packet.get("currency", "USD")` and use `currency_header_unit(currency)` instead of hardcoded `"Amount ($)"`, `"ADR ($)"`, `"RevPAR ($)"`, `"TRevPAR ($)"`, `"Room Revenue ($)"`, `"Total Revenue ($)"`, `"GOPPAR ($)"`, `"Non-Labor CPOR ($)"`, `"Total CPOR ($)"`. Keep table cell values as raw decimal strings so `tests/test_packet.py:215` figure-parity assertions stay green.
- `src/usali/notifications.py`: Update `_fmt_money(v, currency="USD", locale="en-US")` to delegate to `locale_fmt.fmt_money`, loading the property's currency/locale where a property is in scope.
- `src/usali/anomalies.py` & `src/usali/ai_tools.py`: Update `_fmt_money(v, ..., currency="USD", locale="en-US")` to accept optional `currency`/`locale` and thread property currency from DB where fetched.

### 4.4 Upgrade AI Grounding (`src/usali/llm_provider.py`)
- Expand `_CURRENCY_TOKEN_RE`, `_PERCENT_TOKEN_RE`, and `_STANDALONE_NUMERIC_RE` to recognize:
  - Prefix symbols/codes: `$`, `US$`, `CA$`, `A$`, `NZ$`, `£`, `€`, `₹`, `CHF `, `AED `, `INR `, `GBP `, `EUR `, `CAD `, `AUD `, `NZD `, `USD `
  - Trailing symbols: `€`, `£`, `$` (e.g., `1.234,56 €`, `1 234,56 $`)
  - Thousands separators: `,`, `.`, space/`\u00a0`/`\u202f`, and Swiss apostrophe `'`/`’` (`CHF 1'234.56`, `12,34,567.89`)
  - Decimal-vs-thousands disambiguation: when both `.` and `,` appear, the rightmost separator is decimal; when only `,` appears followed by 1–2 digits at end, `,` is decimal (also accepted in `_PERCENT_TOKEN_RE`, e.g., `86,4%`); when `,` is followed by 3 digits, it is thousands; plus optional `k`/`K`/`M` suffixes.
- Normalize matched tokens to `Decimal` reliably before comparing against `raw_numbers`.

---

## 5. Frontend Multi-Currency Formatting & i18n Plumbing

### 5.1 Types & Property Context (`frontend/src/api/types.ts`, `frontend/src/api/client.ts`)
- Extend `PropertyInfo`, `CreatePropertyRequest`, `CreatePropertyResponse`, `UpdatePropertyRequest`, `UpdatePropertyResponse`, and `PropertyConfig` with **optional** (`?: string`) `country_code`, `currency`, `locale`, `timezone` so all ~20+ existing test mocks continue to typecheck cleanly under `tsc -b`.
- Update optimistic cache write in `frontend/src/pages/PropertyConfigPage.tsx:153-166` to include `country_code`, `currency`, `locale`, `timezone` from `created`.

### 5.2 Formatting Layer (`frontend/src/lib/format.ts` & `frontend/src/lib/usePropertyFormat.ts`)
- Upgrade `frontend/src/lib/format.ts`:
  - `fmtMoney(s: string, locale = 'en-US'): string` — formats decimal string using cached `Intl.NumberFormat(locale, { minimumFractionDigits: 2, maximumFractionDigits: 2 })`.
  - `fmtCurrency(s: string | number, currency = 'USD', locale = 'en-US', opts?: { decimals?: number }): string` — formats with currency symbol using cached `Intl.NumberFormat(locale, { style: 'currency', currency, minimumFractionDigits, maximumFractionDigits })`.
  - `fmtDate(isoDate: string, locale = 'en-US'): string` — formats `YYYY-MM-DD` cleanly via `Intl.DateTimeFormat(locale, { timeZone: 'UTC', year: 'numeric', month: 'short', day: 'numeric' })`.
- Add `frontend/src/lib/usePropertyFormat.ts`:
  - Reads `currency = selected?.currency ?? 'USD'` and `locale = selected?.locale ?? 'en-US'` from `useGlobalProperty()`.
  - Returns memoized `{ currency, locale, countryCode, fmtMoney, fmtCurrency, fmtDate }`.
- Update hardcoded `'en-US'` / `'USD'` / literal `$` across:
  - `DashboardPage.tsx`, `PayrollDashboardPage.tsx`, `EmployeesPage.tsx`, `PortfolioPage.tsx`, `BenchmarksPage.tsx`, `BridgePage.tsx`, `BillingPage.tsx`, `SchedulePage.tsx`, `PerformancePage.tsx` (L40), `BankPage.tsx` (L545), `TimecardsPage.tsx` (L36), `StrSummaryStrip.tsx`, `PropertyConfigPage.tsx`.
  - **Do NOT touch:** `SignupPage.tsx` (unauthenticated pre-workspace Stripe USD signup — deferred to Phase 0D) and `PropertyConfigPage.tsx:625` (`'en-CA'` intentional `YYYY-MM-DD` helper).
  - **PortfolioPage mixed-currency guard:** Use `currencies_aligned` and per-property `currency`/`locale` from `PortfolioRollupResponse` to format each property row in its native currency and display a clear currency notice when mixed currencies are selected.

### 5.3 Property Config UI (`frontend/src/pages/PropertyConfigPage.tsx`)
- Add a dedicated **Region & Currency** card with Country preset dropdown + editable Country Code, Currency, Locale, Timezone (`PATCH /api/properties/{id}`) — kept cleanly separate from the existing PMS & Aliases save form so existing `PropertyConfigPage.test.tsx:344-347` assertions stay green.
- Add optional Region & Currency preset selector inside `AddPropertyModal` (omitting default US fields when untouched, or updating `PropertyConfigPage.test.tsx:186-194` cleanly).
- Regional quick-presets: United States (`US/USD/en-US`), Canada — English (`CA/CAD/en-CA`), Canada — Quebec (`CA/CAD/fr-CA`), United Kingdom (`GB/GBP/en-GB`), Ireland (`IE/EUR/en-IE`), Australia (`AU/AUD/en-AU`), New Zealand (`NZ/NZD/en-NZ`), Germany (`DE/EUR/de-DE`), UAE (`AE/AED/en-AE`), India (`IN/INR/en-IN`).

### 5.4 `i18next` & Keycloak i18n Plumbing
- Install `i18next` and `react-i18next` in `frontend/package.json`.
- Create `frontend/src/i18n/index.ts` (synchronous initialization with bundled JSON resources — zero async Suspense!) and JSON bundles preserving verbatim strings asserted by `App.test.tsx` & `KioskPage.test.tsx` (`SOS`, `Coverage`, `Upload`, `Reports`, `QBO`, `Sign out`, `Device token`, `Clock In`, etc.):
  - `frontend/src/i18n/locales/en/common.json`
  - `frontend/src/i18n/locales/en/nav.json`
  - `frontend/src/i18n/locales/en/kiosk.json`
- Import `frontend/src/i18n/index.ts` in `frontend/src/main.tsx` and `frontend/src/setupTests.ts`.
- Wire `Layout.tsx` sidebar navigation labels (`nav` namespace) and `KioskPage.tsx` action/status labels (`kiosk` namespace) via `useTranslation()`.
- Keycloak i18n:
  - Add `"internationalizationEnabled": true`, `"supportedLocales": ["en", "fr", "es", "de"]`, `"defaultLocale": "en"` to `keycloak/realm-usali.json` (and mirror in `scripts/cloud/configure_auth.py` if it updates realm attributes).
  - Add `scripts/cloud/keycloak-theme/open-hospitality/login/messages/messages_en.properties` & `keycloak/themes/usali/login/messages/messages_en.properties` and migrate hardcoded English strings in `oh-email-otp.ftl` and `login.ftl` to `${msg("...")}`.

---

## 6. Verification & Acceptance Criteria
1. **Backend tests:** Full `pytest` passes (including new tests for `locale_fmt.py`, European/Swiss/Canadian `normalize.py`, multi-currency `llm_provider.py` grounding, `property_config_api.py` locale/currency create/patch & `409` currency-lock, `packet_render.py` GBP/EUR/CAD packets, and updated Alembic head `a2a0locale`).
2. **Frontend tests & build:** `npm run test`, `npm run lint`, and `npm run build` (`tsc -b && vite build`) all pass cleanly with zero warnings/errors.
3. **Zero regressions on existing US properties:** Every existing US test and PROD/DEMO property defaults transparently to `US / USD / en-US`.
