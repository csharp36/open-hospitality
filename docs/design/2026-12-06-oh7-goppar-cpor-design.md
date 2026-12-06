# OH-7 Completion Design — GOPPAR & Non-Labor CPOR

**Date:** 2026-12-06  
**Roadmap ID:** `OH-7` (Issue #9 completion; closes the #26 deferral)  
**Branch:** `feat/oh7-goppar-cpor`

## 1. Goal

Complete `OH-7` by adding authoritative **GOPPAR** (Gross Operating Profit per Available Room), **GOP / GOP Margin**, **Non-Labor CPOR** (non-labor operating cost per occupied room), and **Total CPOR** to `usali.performance`, `GET /api/performance`, reporting packet exports (`usali.packet`), and the `/performance` UI — backed directly by posted General Ledger operating expenses (`OH-27` + `OH-29`).

## 2. Chart of Accounts & USALI Scope

Extend `mapping/gl_accounts_usali.yaml` (idempotent, additive, zero DB migration) with standard above-GOP operating expense accounts:

- `5100` — Rooms Operating Expenses (`expense`, Schedule `1`, `Operated Departments`)
- `5200` — Administrative & General (`expense`, Schedule `5`, `Undistributed Operating Expenses`)
- `5300` — Sales & Marketing (`expense`, Schedule `7`, `Undistributed Operating Expenses`)
- `5400` — Property Operations & Maintenance (`expense`, Schedule `8`, `Undistributed Operating Expenses`)
- `5500` — Utilities — Energy, Water & Waste (`expense`, Schedule `9`, `Undistributed Operating Expenses`)

Existing accounts remain unchanged:
- `5000` (`system_role: labor_wages_expense`, Schedule `14`) = labor operating expense.
- `6000` (`usali_major_category: Non-Operating`) and Schedules `10` (Management Fees) / `11` (Non-Operating Income & Expenses) sit **strictly below GOP** and are excluded from GOPPAR and operating CPOR (they belong in the `OH-10` GOP-to-net-income bridge).

## 3. Formulas (Exact `Decimal`, 4dp Quantization)

Over `[start, end]` for a property:

- **Above-GOP Operating Expense accounts:** `account_type == "expense"` AND `usali_major_category != "Non-Operating"` AND `usali_schedule_id not in (10, 11)`.
  - **Labor operating expense:** `system_role == "labor_wages_expense"` OR `usali_schedule_id == 14`. Net = `Σ(Debit) − Σ(Credit)`.
  - **Non-labor operating expense:** all other above-GOP expense accounts. Net = `Σ(Debit) − Σ(Credit)`.
- **Operating Revenue for GOP:**
  - If any active `income` account (`usali_major_category != "Non-Operating"` and `usali_schedule_id not in (10, 11)`) has posted GL lines in `[start, end]`, use posted GL net `Σ(Credit) − Σ(Debit)` (`revenue_basis = "gl"`).
  - Otherwise, if `CoreMetrics.total_revenue > 0`, use `CoreMetrics.total_revenue` (`revenue_basis = "pms_statistics"`).
  - Otherwise `operating_revenue = None` (`revenue_basis = "none"`).
- **Ratios:**
  - `non_labor_cpor = non_labor_operating_expenses ÷ rooms_sold`
  - `total_cpor = total_operating_expenses ÷ rooms_sold`
  - `gop = operating_revenue − total_operating_expenses`
  - `gop_margin = gop ÷ operating_revenue` (fraction; `None` if `operating_revenue <= 0`)
  - `goppar = gop ÷ rooms_available`

## 4. Hard Invariants (ADR-010 & Disclosure Safety)

1. **No invented zeros (ADR-010):** If zero operating-expense GL lines posted in `[start, end]`, `has_operating_expenses = False` and `gop`, `gop_margin`, `goppar`, `total_operating_expenses`, `total_cpor` are all `None`. Likewise if zero non-labor operating-expense GL lines posted, `has_non_labor_expenses = False` and `non_labor_operating_expenses`, `non_labor_cpor` are `None`.
2. **Differencing-oracle guard (`reporting._discloses`):** If labor GL expense posted in `[start, end]` AND `labor_productivity(session, property_id, start, end).cost_suppressed` is `True`, withhold `labor_operating_expenses`, `total_operating_expenses`, `total_cpor`, `gop`, `gop_margin`, and `goppar` (`gop_suppressed = True`). Non-labor operating expenses (`non_labor_operating_expenses`, `non_labor_cpor`, `expense_breakdown`) contain zero per-employee money and remain visible.

## 5. API, Packet & UI

- `GET /api/performance`: adds `profitability: OperatingProfitabilityModel` and adds `goppar`, `non_labor_cpor`, `total_cpor` keys to `prior_period_delta_pct` and `prior_year_delta_pct`.
- `usali.packet` & `usali.packet_render`: includes `goppar`, `gop_margin_pct`, `non_labor_cpor`, `total_cpor` in the `statistics` section when available.
- `/performance` UI: adds GOPPAR & Non-Labor CPOR KPI cards (lower-is-favorable color logic for CPOR) plus an Operating Profitability & Non-Labor Expense Breakdown card linking to `/gl`.
