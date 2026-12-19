# Design: AI Owner Copilot, Morning Briefing Radar, UI Pop & Demo Accounting Backfill

Date: 2026-12-19
Status: Approved
Scope: `OH-21` (Ask Open Hospitality Copilot), `OH-9` / `OH-12` / `OH-15` (Deterministic Anomaly Radar + Grounded Morning Briefing), Flagship UI Polish & Data Visualizations, Demo Seed Accounting Backfill, and Cloud Run Gemini Wiring.

---

## 1. Goals & Architectural Invariants

1. **Computed-only numbers:** All monetary, KPI, variance, DSCR, and labor figures are computed deterministically in Python (`Decimal`) by existing USALI engines. LLMs receive only frozen, disclosure-safe JSON facts and never invent numbers. A server-side numeric grounding verifier flags any unverified currency/percentage figure in prose.
2. **ADR-006 disclosure & suppression:** AI tools never query `Employee.full_name`, `AssignmentRate`, `EmployeePayrollProfile`, or `PayRunLine`. Any metric withheld by `_discloses` stays withheld, and `disclosure_redacted` / `disclosure_notes` explicitly explain why.
3. **ADR-010 fail-closed, loud posture & multi-tenant RLS:** Zero new database tables/migrations. All `/api/ai/*` routes require `require_operator` + `require_active_org`, execute exclusively through `request_session_factory(request)` (FORCE RLS), enforce property-level scoping, and log `AuditEvent` on money-bearing reads. When live Gemini is configured and fails/times out, the API fails loudly via `provider_mode="deterministic_fallback"` + `provider_warning` rather than silently hiding errors or crashing the live demo.
4. **Zero heavy dependencies:** `LLMProvider` uses existing `httpx`. Frontend visualizations use lean inline SVG with existing OKLCH design tokens (`index.css`, `BarGradients`, `chartBars`).

---

## 2. Backend AI Core (`src/usali/`)

### 2.1 `LLMProvider` Port (`src/usali/llm_provider.py`) & Settings (`src/usali/config.py`)
- Settings (`USALI_` prefix):
  - `llm_provider: str = "deterministic"` (`"gemini" | "deterministic"`)
  - `llm_model: str = "gemini-2.5-flash"`
  - `llm_api_key: str = ""`
  - `llm_base_url: str = "https://generativelanguage.googleapis.com"`
- `LLMProvider` Protocol with `GeminiLLMProvider` (calls `v1beta/models/{model}:generateContent` via `httpx`) and `DeterministicFallbackProvider`.
- `verify_grounding(prose: str, facts: object) -> tuple[bool, list[str]]`: extracts dollar/percent/multiplier tokens from prose and verifies each against computed numbers in `facts` (supporting rounded/abbreviated forms like `$12.3k`).

### 2.2 Deterministic Anomaly & Alert Radar (`src/usali/anomalies.py`)
Pure-Python detectors over existing engines for `(property_id, as_of_date)`:
1. 30-day rolling KPI statistical outliers & WoW swings (`performance.trends`).
2. PMS-vs-computed reconciliation discrepancies (`performance.reconciliation`).
3. Labor overtime & unpriced hours (`reporting.summary_operating_statement`, honoring `_discloses`).
4. Forward CRM group demand surges (`crm_demand` snapshots, e.g., Delphi "Fat Thursday").
5. DSCR & lender covenant headroom (`bridge.compute_bridge`).
6. Accounting hygiene: open items (`packet._assemble_open_items`), unmatched bank txns, overdue AR/AP.

### 2.3 Grounded Tools & HTTP API (`src/usali/ai_tools.py`, `src/usali/ai_api.py`, `src/usali/server.py`)
- 7 read-only, disclosure-safe tools (`portfolio_rollup`, `performance_summary`, `sos_summary`, `budget_variance`, `gop_bridge_dscr`, `anomalies_and_open_items`, `forward_crm_demand`) + explicit `labor_privacy_check` for ADR-006 explanations.
- Endpoints:
  - `GET /api/ai/status`
  - `GET /api/ai/briefing?property_id=...&date=...`
  - `POST /api/ai/ask`

---

## 3. Frontend UI Pop & Copilot (`frontend/src/`)

1. **Fix broken Tailwind tokens** (`bg-brand-600`, `border-border`, `bg-surface-subtle/50` → `accent`, `line`, `surface-sunken`) in `PortfolioPage.tsx`, `BridgePage.tsx`, `PerformancePage.tsx`, and `BudgetPage.tsx`.
2. **Executive Sidebar IA & `⌘K` Ask Open Hospitality Bar (`Layout.tsx`, `AskDrawer.tsx`, `aiDrawerContext.tsx`, `icons.tsx`)**:
   - 4 owner-first sections (**Executive**, **Financials**, **Operations & Labor**, **Workspace & Feeds**) keeping all existing link labels and role gates intact.
   - Replace disabled search stub with an active `⌘K` bar opening `AskDrawer` (instant route quick-jump + AI Analyst chat + 5 owner quick prompts including ADR-006 test + collapsible Computed Evidence chips + deep links).
3. **Dashboard Transformation (`DashboardPage.tsx`, `index.css`)**:
   - Default to `selected?.last_date ?? todayIso()` (eliminating the empty-today trap).
   - Refined Midnight Slate → Royal Indigo hero with warm terracotta/amber accent glow and executive CTAs.
   - **Owner Morning Briefing & Anomaly Radar** card with severity pills, deep links, and 1-click *"Ask AI"* trigger.
   - Interactive hover tooltips on `TrendChart`.
4. **Crown-Jewel Data Visualizations**:
   - `BridgePage.tsx`: SVG GOP-to-Net-Income Waterfall Chart + DSCR Covenant Headroom Gauge Bar.
   - `PortfolioPage.tsx`: Revenue Mix Stacked Bar + Property RevPAR vs. GOPPAR Comparison Chart + icon-chipped KPI cards.
   - `BudgetPage.tsx` & `PerformancePage.tsx`: 3-Tile Executive Variance Strip + inline variance bars (`BudgetPage`); pill trend badges + expense proportion bars (`PerformancePage`).
   - One-click *"Load latest"* empty states on `SosPage.tsx` and `ReportsPage.tsx`.

---

## 4. Demo Seed Backfill & Cloud Run Gemini Wiring

- **Idempotent, sentinel-outside `_seed_accounting_demo(session)` in `scripts/demo_seed.py`**:
  - Posts GL journals for May–July 2026 (`HISJ` & `SSSJ`), seeds posted operating AP bills (unlocking live GOP/GOPPAR/CPOR), seeds 2026 baseline `BudgetVersion` for both properties, and seeds `PropertyBridgeConfig` + `PropertyDebtTranche` (unlocking live Waterfall + DSCR headroom/covenant watch).
- **Safe Gemini binding in `scripts/cloud/deploy_app.sh`**:
  - Checks `gcloud secrets describe usali-gemini-api-key --project "${PROJECT}"`; when present, binds `USALI_LLM_PROVIDER=gemini`, `USALI_LLM_MODEL=gemini-2.5-flash`, and `USALI_LLM_API_KEY=usali-gemini-api-key:latest` on `usali-app`; otherwise deploys cleanly in `deterministic` mode.
