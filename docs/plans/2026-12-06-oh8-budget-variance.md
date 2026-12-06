# OH-8 Implementation Plan — Budget Import & Variance Reporting

1. **Schema & ORM (`s1a0budget`):**
   - Add `BUDGET_VERSION_STATUSES`, `BUDGET_LINE_KINDS`, `BUDGET_STATISTIC_CODES`, `BudgetVersion`, and `BudgetLine` to `src/usali/models.py`.
   - Create Alembic migration `migrations/versions/s1a0budget_budget_versions_and_lines.py` revising `r1a0dailyrep` with FORCE RLS (`org_wall`), composite FKs, and partial unique index `uq_budget_version_one_baseline`.
   - Register both tables across all 5 RLS inventory files (`tests/test_models.py`, `tests/test_l1_org_wall_migration.py`, `tests/test_l2_rls_wall.py`, `tests/test_l4_org_grants.py`).

2. **Budget Service & Variance Engine (`src/usali/budget.py`):**
   - CSV template generator, CSV & XLSX (`openpyxl`) strict `Decimal` parser/validator, transactional import, draft line upsert, clone, atomic baseline activation (single baseline per property/year), and archive.
   - Variance calculator across fiscal periods (`P01..P12` or period range / YTD) combining posted GL `JournalLine`s, operating statistics, and labor hours (`UsaliActualLaborFact` / `UsaliLaborFact` with explicit `labor_basis`).

3. **API & Backend Tests (`src/usali/budget_api.py`, `tests/test_budget.py`):**
   - Mount `/api/budgets` in `src/usali/server.py` with `operator_gates`.
   - Test CSV & XLSX imports, strict validation refusals, single-baseline DB uniqueness + atomic switching, draft immutability once active, variance math (revenue favorable vs. expense unfavorable vs. labor hours, zero-budget withholding, unbudgeted GL activity), RBAC, and 2-org FORCE RLS isolation under `usali_app`.

4. **Frontend UI & Marketing Sync:**
   - Add budget types/client wrappers in `frontend/src/api/types.ts` and `frontend/src/api/client.ts`.
   - Build `frontend/src/pages/BudgetPage.tsx` and `frontend/src/pages/BudgetPage.test.tsx`.
   - Wire `/budgets` in `frontend/src/router.tsx`, `Layout.tsx`, and link from `SosPage.tsx`.
   - Update `.github/roadmap.yml`, `docs/ROADMAP.md`, and `marketing/src/lib/roadmap.ts` (swap `OH-8` for `OH-29` in `FEATURED`).

5. **Verification & Atomic Commits:**
   - Run `ruff check`, `mypy --strict`, `alembic heads`, `pytest` (budget + all RLS/migration suites), frontend `tsc -b --force`, `oxlint`, `npm test`, and marketing `npm run build && npm test`.
   - Commit cleanly on `feat/oh8-budget-variance`.
