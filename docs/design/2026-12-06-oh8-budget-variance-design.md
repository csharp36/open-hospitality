# OH-8 — Budget Import and Variance Reporting (Design)

**Date:** 2026-12-06
**Branch:** `feat/oh8-budget-variance`
**Roadmap ID:** `OH-8` (issue #10)

## 1. Goal

Enable hotel operators to import, version, and manage annual property budgets across GL accounts (money), operating statistics, and labor hours — with one DB-enforced reporting baseline per `(property, fiscal_year)` — and inspect Actual vs. Budget / Variance / Variance % across any fiscal period (`P01..P12`) or YTD/full-year window.

## 2. Schema (`s1a0budget`, revises `r1a0dailyrep`)

Two new `OrgScoped` tables with `FORCE ROW LEVEL SECURITY` (`org_wall`), composite `(org_id, property_id)` FKs, and full 5-list RLS inventory registration:

- **`budget_version`**:
  - `budget_version_id` (BigInt PK), `org_id` (OrgScoped), `property_id` (composite FK to `property`), `fiscal_year` (Integer, CHECK `2000 <= fiscal_year <= 2100`), `name` (`String(120)`), `status` (`'draft' | 'active' | 'archived'`), `is_baseline` (Boolean, default `false`), `notes` (`String(500)` nullable), `created_by` (`String(120)`), `created_at`, `activated_at` (nullable).
  - `UniqueConstraint("org_id", "budget_version_id", name="uq_budget_version_org_id_version_id")` (composite child FK target).
  - `UniqueConstraint("org_id", "property_id", "fiscal_year", "name", name="uq_budget_version_prop_year_name")`.
  - **Partial unique index** `uq_budget_version_one_baseline` on `(org_id, property_id, fiscal_year) WHERE is_baseline IS TRUE`: guarantees at most one reporting baseline per property per fiscal year at the DB layer.
  - Check constraint `ck_budget_version_baseline_active`: `NOT is_baseline OR status = 'active'`.

- **`budget_line`**:
  - `budget_line_id` (BigInt PK), `org_id` (OrgScoped), `budget_version_id` (BigInt, composite FK `(org_id, budget_version_id)` -> `budget_version` with `ON DELETE CASCADE`), `line_kind` (`'account' | 'statistic' | 'labor_hours'`), `line_code` (`String(80)`), `period_num` (`Integer`, CHECK `1 <= period_num <= 12`), `amount` (`Numeric(15, 4)` exact `Decimal`).
  - `UniqueConstraint("org_id", "budget_version_id", "line_kind", "line_code", "period_num", name="uq_budget_line_key")`.

## 3. Import, Templates, & Version Lifecycle

- **Template (`GET /api/budgets/template`):** CSV with `line_kind,line_code,label,P01..P12` pre-populated from the org's active income/expense `gl_account` rows, the 5 canonical statistics (`ROOMS_AVAILABLE`, `ROOMS_OCCUPIED`, `OCCUPANCY_PCT`, `ADR`, `REVPAR`), and property departments + `TOTAL` for `labor_hours`.
- **Import (`POST /api/budgets/import`):** Accepts CSV or XLSX (`openpyxl`) in memory. Parses every amount via `Decimal` (no floats), validates every `line_kind`, active `gl_account` code, KPI code, and period column (`P01..P12` or `1..12`) before writing anything (422 with row-level errors on any invalid line).
- **Lifecycle:**
  - `PUT /api/budgets/{version_id}/lines`: edits cells on `draft` versions only (refuses mutating `active`/`archived` versions).
  - `POST /api/budgets/{version_id}/clone`: clones any version into a new `draft` for reforecasting.
  - `POST /api/budgets/{version_id}/activate`: atomically promotes version to the single reporting baseline (`is_baseline = True`, `status = 'active'`, demoting any prior baseline) + `AuditEvent`.
  - `POST /api/budgets/{version_id}/archive`: archives a non-baseline version (409 if active baseline).

## 4. Actual vs. Budget Variance Engine

- **Fail-closed fiscal resolution (ADR-010):** `fiscal.require_config(fiscal.config_for(session, property_id))` resolves `(start, end)` for single period (`P01..P12`), custom period range (`from_period..to_period`), or full fiscal year (`1..12`).
- **Money (`account`):** Summed from posted `JournalLine` joined to `JournalEntry` (`status == 'posted'`) over `[start, end]`. `income` = `credit - debit` (positive variance favorable); `expense` = `debit - credit` (negative variance favorable). Unbudgeted active income/expense GL activity is included with `budget = 0.00` so actuals tie cleanly to the GL. Rollup totals: `Total Operating Revenue`, `Total Operating Expenses`, `Net Operating Contribution`.
- **Statistics (`statistic`):** Computed from `UsaliStatisticFact` + `RoomInventory`/`OutOfOrderRoom` + room revenue (`UsaliFinancialFact` / GL) over `[start, end]`, withholding ratios (`null`) on zero denominators.
- **Labor hours (`labor_hours`):** Prefers `UsaliActualLaborFact` (pay-run actuals) over `UsaliLaborFact` (timecard estimates), exposing `labor_basis: "actual" | "estimated" | "none"` without blending; lower actual hours than budget is favorable.
- **Variance %:** `((actual - budget) / abs(budget)) * 100` (2 dp), withheld (`null`) when `budget == 0` or `actual is None`.

## 5. Authorization, UI, & Marketing Sync

- **RBAC:** Reads require `require_operator` + `_require_readable_property`. Mutations require `require_grants(ORG_ADMIN, ACCOUNTANT, PROPERTY_GM)` + `_require_readable_property`.
- **Frontend:** `BudgetPage.tsx` at `/budgets` with `Budgets` sidebar link in `Layout.tsx`, quick link from `SosPage.tsx`, template download, CSV/XLSX import, version management, Actual vs. Budget variance view, and inline draft editor.
- **Marketing sync:** Mark `OH-8` shipped in `.github/roadmap.yml` and replace `OH-8` in `marketing/src/lib/roadmap.ts` `FEATURED` with `OH-29` (Receivables & payables).
