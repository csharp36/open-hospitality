# Design Spec: OH-13 STR / Weekly STAR Benchmarking & OPERA Segment Mapping Fix

- **Date:** 2026-12-25
- **Status:** Approved
- **Roadmap:** `OH-13` (*STAR / comp-set ingestion and index reporting*)

---

## 1. Goals & Scope

### Problem Statement
1. **STR / Weekly STAR reports (`OH-13`):** Hotels receive official STR Weekly STAR `.xlsx` workbooks (`SummaryComb`, `SummaryComb 28Day`, `Glance`, `Daily by Month`, etc.) from STR/CoStar via email. Today, when emailed to `@intake.mandati.ai`, these `.xlsx` files land in `/inbox` as `unsupported` because the platform only recognizes HotelKey `.xlsx` exports.
2. **Holiday Inn OPERA `stat_dmy_seg*.xml` failure:** Real Holiday Inn YTD market segment XMLs include three standard IHG/OPERA codes (`A` = Association, `C` = Corporate Group, `R` = Rack) missing from `mapping/segments.yaml`, causing strict promotion to fail.

### In Scope
1. **Holiday Inn OPERA segment fix (`mapping/segments.yaml`):** Add `A` (`GROUP`), `C` (`GROUP`), and `R` (`TRANSIENT`) under `source: OPERA`.
2. **Cross-PMS Weekly STAR `.xlsx` adaptor (`src/usali/adaptors/str_weekly_star.py`):** Magic-byte verified `.xlsx` detection + exact `Decimal` parsing of `Table of Contents`/`Glance` metadata, `SummaryComb` (Weekly + Sun–Sat DOW + Transient/Group/Contract + Rank), `SummaryComb 28Day` (Running 28-Day + Sun–Sat DOW + Rank), and `Daily by Month` (daily Occ/ADR/RevPAR + MPI/ARI/RGI + YoY `% Chg`).
3. **FORCE-RLS schema (`migrations/versions/z1a0str_str_benchmark.py`, down-revision `y1a0inbox`):** `str_report_run` + `str_benchmark_fact` tables, `usali_app` grants, and CI wall pins (`test_l1_org_wall_migration.py`, `test_l2_rls_wall.py`).
4. **Seamless ingestion across all 3 channels:**
   - Automatic detection & ingestion on `POST /api/intake/email` (for ANY property regardless of `pms_source`, so both `OPERA` and `AUTOCLERK` hotels ingest STAR `.xlsx` via their existing `@intake.mandati.ai` address).
   - 1-click **Reprocess** from `/inbox` (`POST /api/inbox/{item_id}/reprocess`) so already-archived STAR files turn green immediately.
   - Direct `.xlsx` upload on `POST /api/benchmarks/str/upload?property=...` (gated to `ORG_ADMIN` | `PROPERTY_GM`, also archiving to `/inbox`).
5. **Benchmarks API (`src/usali/str_api.py`) + Ask AI Copilot tool (`src/usali/ai_tools.py`):**
   - `GET /api/benchmarks/str?property=...&week_end=...` returning latest/selected week & 28-day cards, available weeks, weekly index trend, daily series, day-of-week grid, segmentation breakdown, and **STAR vs. PMS reconciliation** (comparing STAR `my_value` vs. PMS-computed Occ/ADR/RevPAR when overlapping PMS data exists).
   - `tool_str_benchmarks` wired into `ai_tools.py` & `ai_api.py` so Ask AI cites exact MPI/ARI/RGI, Comp-Set values, and Rank.
6. **UI Surfaces:**
   - Dedicated **`/benchmarks`** page (sidebar link **STR Benchmarks**, respecting the top-bar property switcher) with KPI strip, Weekly/Daily index SVG chart (`100` fair-share line), Day-of-Week table (Weekly / Running 28-Day toggle), Segmentation table, STAR vs. PMS Reconciliation card, and **Upload STAR `.xlsx`** button.
   - Compact **STR Comp-Set Strip** on **`/performance`** and **Dashboard** showing latest week's `MPI`, `ARI`, `RGI`, and `Rank` (hidden cleanly when a property has no STR data yet).
7. **Roadmap update:** Mark `OH-13` as `shipped` in `.github/roadmap.yml`.

### Non-Goals / License Posture
- Never pool or aggregate STR comp-set figures across organizations: all STR tables carry `OrgScoped` + `FORCE ROW LEVEL SECURITY`, and every tenant uploads/forwards its own licensed STR workbooks.
- Best Western PMS Excel exports (`all-transactions.xlsx`, `adjustment-activity.xlsx`) are deferred to the next sprint.
- Monthly STAR / dSTAR CSV variants can plug into the same `str_report_run` + `str_benchmark_fact` tables later without schema changes.

---

## 2. OPERA Segment Mapping Fix (`mapping/segments.yaml`)

Add three standard USALI 12th Edition OPERA mappings:
```yaml
- {source: OPERA, code: "A", segment: GROUP, confidence: HIGH, review_status: reviewed, notes: "Association"}
- {source: OPERA, code: "C", segment: GROUP, confidence: HIGH, review_status: reviewed, notes: "Corporate Group"}
- {source: OPERA, code: "R", segment: TRANSIENT, confidence: HIGH, review_status: reviewed, notes: "Rack"}
```

---

## 3. Weekly STAR `.xlsx` Adaptor (`src/usali/adaptors/str_weekly_star.py`)

### 3.1 Detection (`is_weekly_star_xlsx(data: bytes) -> bool`)
- First checks `magic.is_xlsx(data)` (`PK\x03\x04`).
- Opens read-only via `openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)`.
- Matches when workbook contains `SummaryComb` (or `Glance`) AND `Daily by Month` AND header text on `Table of Contents` / `Glance` / `SummaryComb` mentions `STR ID` or `Weekly STAR Report`.
- Never relies on filename; never triggers on HotelKey `.xlsx` or Best Western PMS `.xlsx`.

### 3.2 Metadata Extraction
From `Table of Contents` / `Glance` / `SummaryComb` top rows:
- `str_property_id`: regex `STR ID[:\s]+(\d+)` (e.g. `"33353"`).
- `chain_id`: optional regex `ChainID[:\s]+([A-Za-z0-9_-]+)` (e.g. `"52088"`).
- `property_name_in_report`: from row 2 of `Glance` or `Weekly STAR Report : <name>` on `Table of Contents`.
- `week_start`, `week_end`: regex `For the Week of:\s*([A-Za-z]+ \d{1,2}, \d{4})\s*-\s*([A-Za-z]+ \d{1,2}, \d{4})` (fallback: date range line on `SummaryComb` row 2).
- `currency`: regex `Currency[:\s]+([A-Z]{3}|U\.S\. Dollar)` normalized to ISO 3-letter code (`"USD"`).
- `comp_set_size`: parsed from `Rank` strings (`"3 of 6"` → `rank_position=3, rank_total=6`).

### 3.3 Normalized Unit Convention (Zero Floats!)
Every numeric cell is converted via `Decimal(str(val))` (quantized cleanly at storage `Numeric(14, 4)`):
- **`occupancy`**: ALWAYS normalized to **0–100 percentage scale** (e.g., `77.9449` for 77.94%):
  - On `SummaryComb` and `SummaryComb 28Day`, STR stores occupancy as a `0..1` ratio (`0.7794486`) → multiply by `Decimal("100")` when `abs(val) <= Decimal("1.5")`.
  - On `Daily by Month`, STR already stores `Occupancy (%)` as `0..100` (`84.2105`) → store as-is!
- **`adr`** and **`revpar`**: exact currency `Decimal` (e.g. `104.9820`).
- **`index_value`** (`MPI`, `ARI`, `RGI`): exact `Decimal` around `100.0` (e.g. `111.4801`).
- **`*_yoy_pct`**: exact percentage-change `Decimal` as reported by STR (e.g. `57.8680` for `+57.87%`, `-12.5119` for `-12.51%`).

### 3.4 Parsed Tabs & Grains
1. **`SummaryComb`** (period = `[week_start, week_end]`):
   - Locate each metric section header (`Occupancy`, `ADR`, `RevPAR`) and its day header row (`Sunday`, `Monday`, ..., `Saturday`, `Total`) with `% Chg` in the adjacent right column (`col + 1`).
   - For each segment block (`Total`, `Transient`, `Group`, `Contract`), read `My Property`, `Comp Set`, `Index (...)`, and `Rank` rows:
     - `Total` column → `granularity = "weekly"`, `day_of_week = None`.
     - `Sunday`..`Saturday` columns (for `segment = "total"`) → `granularity = "dow_weekly"`, `day_of_week = "sun".."sat"`.
     - Skip empty rows cleanly (e.g. when Comp Set doesn't report Transient/Group/Contract split, `My Property` still records while `comp_set_value`/`index_value` remain `None`).
2. **`SummaryComb 28Day`** (period = `[week_end - 27d, week_end]`, parsed from row 2 date range):
   - Same structure → emits `granularity = "running_28d"` (`Total` column) and `granularity = "dow_28d"` (`Sunday`..`Saturday` for `segment = "total"`).
3. **`Daily by Month`**:
   - Scan each metric section (`Occupancy (%)`, `ADR`, `RevPAR`).
   - Read the month header row (e.g., `Apr`, `Aug`, `Sep`) and day-number row (`1..31`), resolving each column's exact calendar `date(year, month, day)` using `week_end`'s year/month (handling December/January year wrap cleanly; skipping `Run MTD` / `MTD WD` / `MTD WE` summary columns).
   - Read `My Property`, `Comp Set`, `Index (MPI/ARI/RGI)` rows plus the `% Chg` block right below them (`My Property`, `Comp Set`, `Index`) → emits `granularity = "daily"`, `period_start = period_end = day_date`, `segment = "total"`, `day_of_week = None`.

---

## 4. Data Model & FORCE-RLS Migration (`migrations/versions/z1a0str_str_benchmark.py`)

Down-revision: `y1a0inbox`. Grants `SELECT, INSERT, UPDATE, DELETE` on both tables + `USAGE, SELECT` on both sequences to `usali_app`, with clean `downgrade()` dropping policies, constraints, indexes, and tables in reverse order. Both ORM models and `z1a0str` must match every `server_default` and index definition exactly so `alembic.autogenerate.compare_metadata` (asserted in `test_l1_org_wall_migration.py`) reports zero drift. Updates CI migration pins in `tests/test_l1_org_wall_migration.py` (`ix_str_report_run_org_id`, `ix_str_benchmark_fact_org_id`) and `tests/test_l2_rls_wall.py` (BOTH `_STACKED_ORG_WALL["z1a0str"]` AND `expected = set(_l2.RLS_TABLES) | {...}` in `test_the_rls_inventory_is_complete_and_forced`).

### 4.1 `str_report_run` (`OrgScoped, Base`)
- `run_id`: `BigInteger` PK autoincrement
- `org_id`: `Integer` NOT NULL (`OrgScoped`, `server_default=sa.text("1")`, `index=True`, FORCE-RLS)
- `property_id`: `String(50)` NOT NULL, composite FK `(org_id, property_id)` → `property.(org_id, property_id)`
- `str_property_id`: `String(32)` nullable (e.g. `"33353"`)
- `chain_id`: `String(32)` nullable (e.g. `"52088"`)
- `report_kind`: `String(32)` NOT NULL `server_default=sa.text("'weekly_star'")` — CHECK IN `('weekly_star', 'monthly_star', 'dstar')`
- `week_start`: `Date` NOT NULL
- `week_end`: `Date` NOT NULL
- `currency`: `String(8)` NOT NULL `server_default=sa.text("'USD'")`
- `comp_set_size`: `Integer` nullable
- `file_hash`: `String(64)` NOT NULL
- `source_file`: `String(255)` NOT NULL (PAN-masked safe component)
- `row_count`: `Integer` NOT NULL `server_default=sa.text("0")`
- `ingested_at`: `DateTime(timezone=True)` NOT NULL `server_default=sa.func.now()`
- Unique constraints:
  - `uq_str_report_run_org_prop_hash`: `(org_id, property_id, file_hash)`
  - `uq_str_report_run_org_id_run_id`: `(org_id, run_id)` (supports composite tenant-scoped child FK)
- Indexes (plain ascending, no `DESC` so autogenerate parity stays clean): `ix_str_report_run_org_id`, `ix_str_report_run_org_prop_week` `(org_id, property_id, week_end)`.

### 4.2 `str_benchmark_fact` (`OrgScoped, Base`)
- `fact_id`: `BigInteger` PK autoincrement
- `org_id`: `Integer` NOT NULL (`OrgScoped`, `server_default=sa.text("1")`, `index=True`, FORCE-RLS)
- `property_id`: `String(50)` NOT NULL, composite FK `(org_id, property_id)` → `property.(org_id, property_id)`
- `run_id`: `BigInteger` NOT NULL, composite FK `fk_str_benchmark_fact_run_org`: `(org_id, run_id)` → `str_report_run.(org_id, run_id)` (`ON DELETE CASCADE`)
- `granularity`: `String(20)` NOT NULL — CHECK IN `('daily', 'weekly', 'running_28d', 'dow_weekly', 'dow_28d')`
- `period_start`: `Date` NOT NULL
- `period_end`: `Date` NOT NULL
- `day_of_week`: `String(8)` NOT NULL `server_default=sa.text("'all'")` — CHECK IN `('all', 'sun', 'mon', 'tue', 'wed', 'thu', 'fri', 'sat')`
  *(Using non-null `"all"` avoids NULL-uniqueness subtleties in `ON CONFLICT` upserts!)*
- `segment`: `String(20)` NOT NULL `server_default=sa.text("'total'")` — CHECK IN `('total', 'transient', 'group', 'contract')`
- `metric`: `String(16)` NOT NULL — CHECK IN `('occupancy', 'adr', 'revpar')`
- `my_value`: `Numeric(14, 4)` nullable
- `my_yoy_pct`: `Numeric(14, 4)` nullable
- `comp_set_value`: `Numeric(14, 4)` nullable
- `comp_set_yoy_pct`: `Numeric(14, 4)` nullable
- `index_value`: `Numeric(14, 4)` nullable
- `index_yoy_pct`: `Numeric(14, 4)` nullable
- `rank_position`: `Integer` nullable
- `rank_total`: `Integer` nullable
- `updated_at`: `DateTime(timezone=True)` NOT NULL `server_default=sa.func.now()`
- Unique constraint `uq_str_benchmark_fact_grain`: `(org_id, property_id, granularity, period_start, period_end, day_of_week, segment, metric)`.
- Indexes (plain ascending): `ix_str_benchmark_fact_org_id`, `ix_str_benchmark_fact_lookup` `(org_id, property_id, granularity, period_end)`.

---

## 5. Ingestion Service, Email Intake & Reprocess Wiring (`src/usali/str_service.py`)

### 5.1 `ingest_weekly_star_bytes(session, data, *, property_id, source_file) -> StrIngestResult`
- Computes `file_hash = sha256(data)`.
- Checks `str_report_run` for existing `(org_id, property_id, file_hash)`: if present, returns `StrIngestResult(..., duplicate=True)` cleanly without touching rows!
- Parses via `parse_weekly_star_xlsx(data)` (raises `StrParseError` on malformed file).
- Inserts `StrReportRun` and flushes to obtain `run.run_id` and `run.org_id`. Because Core `postgresql.insert(StrBenchmarkFact).on_conflict_do_update(...)` bypasses ORM `tenancy._stamp_wall`, explicitly stamp `org_id = current_org_id(session) if is_org_instrumented(session) else run.org_id` in every `.values(...)` row dict, target `constraint="uq_str_benchmark_fact_grain"`, and omit `org_id` from `set_={...}` (updating metric values, `run_id`, and `updated_at` when a newer report covers the same calendar day!).
- Caller owns commit.

### 5.2 Email Intake (`intake_api.py`) & Inbox Reprocess (`inbox_api.py`)
- Before PMS-specific validation on an `xlsx` attachment, check `is_weekly_star_xlsx(data)`:
  - If True: ingest via `ingest_weekly_star_bytes(session, data, property_id=property_id, source_file=safe_name)`.
  - Mark `inbox_item`: `status = "duplicate"` if duplicate else `"processed"`, `pms_source = "STR"`, `report_type = "weekly_star"`, `business_date = result.week_end`, `date_source = "report_body"`, `error_message = None`.
  - On `EmailIntakeEvent`: `outcome = "duplicate"` or `"ingested"` (keeping `EmailIntakeEvent`'s closed outcome set unchanged!).
  - **Commit boundary (`intake_api.py`):** Commit immediately after `ingest_weekly_star_bytes` + `InboxItem` + `EmailIntakeEvent` succeed so a subsequent attachment's `ProcessingError` rollback in the same email cannot discard committed STAR rows. Catch `StrParseError` cleanly (rollback, record failed `InboxItem` + `EmailIntakeEvent` with sanitized error message).
  - **Inbox Reprocess (`POST /api/inbox/{item_id}/reprocess` in `inbox_api.py`):** Check `is_weekly_star_xlsx(raw_bytes)` **before** `validate_for_property(...)` so STAR workbooks bypass PMS-specific validation and `IngestBatch` dedup, flipping already-archived Weekly STAR files in `/inbox` straight from `Unsupported` → `Processed` on 1 click! Catch `StrParseError` cleanly: rollback, re-fetch `InboxItem` by `item_id` after rollback (to avoid detached/expired session state), update `status = "failed"` and `error_message`, and commit.
  - In `inbox_preview.py`: enhance XLSX summary detection so STAR workbooks show `detected_pms = "STR"`, `detected_report_type = "weekly_star"`, `detected_date = week_end.isoformat()`.

---

## 6. Benchmarks API & Ask AI Tool

### 6.1 `src/usali/str_api.py` (prefix `/api/benchmarks/str`, mounted under `operator_gates`)
- **`GET /api/benchmarks/str`** (`require_property_access` from `usali.workforce`, params `property_id: Annotated[str, Query(alias="property")]`, `week_end: date | None = None`):
  - Returns exact-decimal strings (zero floats!):
    - `property_id`, `has_data: bool`, `selected_week_end`, `selected_week_start`, `str_property_id`, `currency`, `comp_set_size`
    - `available_weeks`: list of `{ week_start, week_end, run_id, source_file, ingested_at }` newest-first
    - `weekly`: `{ occupancy, adr, revpar }` (each `{ my_value, my_yoy_pct, comp_set_value, comp_set_yoy_pct, index_value, index_yoy_pct, rank_position, rank_total }`)
    - `running_28d`: same shape for Running 28-Day
    - `dow_weekly` & `dow_28d`: list of 7 rows (`sun`..`sat`) with `{ day_of_week, occupancy, adr, revpar }`
    - `segmentation`: `{ weekly: [...], running_28d: [...] }` for `total`, `transient`, `group`, `contract`
    - `weekly_trend`: chronological list of weekly totals across all ingested weeks (`week_start`, `week_end`, `mpi`, `ari`, `rgi`, `my_occ`, `comp_occ`, `my_adr`, `comp_adr`, `my_revpar`, `comp_revpar`, `revpar_rank_position`, `revpar_rank_total`)
    - `daily_series`: last 60 days (or month containing `selected_week_end`) of daily rows (`business_date`, `my_occ`, `comp_occ`, `mpi`, `my_adr`, `comp_adr`, `ari`, `my_revpar`, `comp_revpar`, `rgi`)
    - `reconciliation`: STAR `my_value` vs. PMS-computed `occupancy`, `adr`, `revpar` for `[selected_week_start, selected_week_end]`:
      - First checks that at least one `DAY` `UsaliStatisticFact` exists for `(property_id, [selected_week_start, selected_week_end])` (since `performance.core_metrics` returns zeroes rather than raising when no facts exist).
      - Resolves `basis` from `PropertyStatConfig.adr_room_basis` (defaulting to `"as_reported"`), calls `performance.core_metrics(session, property_id, selected_week_start, selected_week_end, basis=basis)`, multiplies `CoreMetrics.occupancy * Decimal("100")` to match STR's 0–100% scale, and catches `(InventoryNotConfigured, InventoryInconsistent, AdrBasisUnavailable, SegmentInconsistent)` cleanly to return `available: false` (never failing the endpoint!).
- **`POST /api/benchmarks/str/upload`** (`require_grants(ORG_ADMIN, PROPERTY_GM)` + `_require_onboardable_property` from `usali.workforce`, query `property_id: Annotated[str, Query(alias="property")]`, multipart `file: UploadFile`):
  - Enforces `_MAX_UPLOAD_BYTES = 25 MB` and `is_weekly_star_xlsx(payload)` (`422` if not a valid Weekly STAR `.xlsx`).
  - Calls `ingest_weekly_star_bytes` + archives into `inbox_item` (`channel="upload"`, `pms_source="STR"`, `report_type="weekly_star"`), writes `AuditEvent(action="str_upload")`, and returns `{ run_id, property_id, week_start, week_end, row_count, duplicate }`.
  - Support grants: add non-read-only `/api/benchmarks/` routes to `_is_support_blocked_surface()` in `src/usali/auth.py` so support sessions stay strictly read-only.

### 6.2 Ask AI Integration (`src/usali/ai_tools.py`)
- Add `tool_str_benchmarks(session, *, property_id: str)` returning latest week + 28-day MPI/ARI/RGI, Comp-Set Rank, strongest/weakest day of week, and weekly trend summary (all numeric values serialized as exact Decimal strings).
- Wire into `ai_tools.select_and_run_tools(...)`:
  - Use word-boundary regex for short tokens (`\bstr\b`, `\bstar\b`, `\bmpi\b`, `\bari\b`, `\brgi\b`) plus phrase checks (`comp set`, `compset`, `comp-set`, `market share`, `benchmark`, `competitor`, `index`) so words like `strategy` or `structure` never false-match.
  - Because `select_and_run_tools` caps execution at 4 tools and `"rank"` also matches `wants_portfolio`, prioritize `str_benchmarks` ahead of lower-priority general tools whenever explicit STR/comp-set terms match (so it is never dropped by the 4-tool cap), and emit deep link `/benchmarks`.
- Add a grounded rendering block for `str_benchmarks` in `ai_tools.compose_deterministic_answer(...)` citing the exact formatted numbers from `tool_str_benchmarks` so `verify_grounding` passes cleanly in both deterministic and LLM modes.

---

## 7. Frontend UI Surfaces

1. **`frontend/src/pages/BenchmarksPage.tsx`** (`/benchmarks`, sidebar link **STR Benchmarks** under `Executive` in `frontend/src/Layout.tsx`):
   - Follows the top-bar `GlobalPropertySelect` switcher cleanly.
   - **Header:** Property name, `STR ID`, week selector dropdown (`available_weeks`), and **Upload STAR `.xlsx`** button (visible to `org_admin` / `property_gm`).
   - **Empty state** (when a hotel has no STR data yet): polite card explaining you can email Weekly STAR `.xlsx` files to the hotel's `@intake.mandati.ai` address or click **Upload STAR `.xlsx`** right here.
   - **Hero KPI Cards (3 cards: Occupancy / MPI, ADR / ARI, RevPAR / RGI):** My Property vs. Comp Set, Index badge (green ≥ 100, amber 95–99.9, red < 95), Rank pill (`#3 of 6`), YoY `% Chg`, and toggle between **Selected Week** and **Running 28 Days**.
   - **Index Trend SVG Chart:** Toggle between **Weekly Trend** and **Daily Series** showing `MPI`, `ARI`, and `RGI` lines against a dashed `100` fair-share reference line.
   - **Day-of-Week Comp-Set Table (`Sun`–`Sat`):** Shows My Property, Comp Set, Index, and Rank across Occupancy / ADR / RevPAR for quick weekday vs. weekend pricing diagnostics.
   - **Segmentation Table** (`Total`, `Transient`, `Group`, `Contract`) + **STAR vs. PMS Reconciliation** card.
2. **Compact Comp-Set Strip (`frontend/src/components/StrSummaryStrip.tsx`):**
   - Mounted on **`PerformancePage.tsx`** and **`DashboardPage.tsx`** when `has_data === true` (silently renders `null` when no STR data exists for the selected hotel!).
   - Shows latest week range, `MPI`, `ARI`, `RGI`, Comp-Set Rank, and a `"View full STR Benchmarks →"` `<Link to="/benchmarks">`.
3. **Router & Roadmap:**
   - Register `/benchmarks` in `frontend/src/router.tsx` & `frontend/src/router.test.ts` + sidebar entry in `frontend/src/Layout.tsx`.
   - Mark `OH-13` as `shipped` in `.github/roadmap.yml`.

---

## 8. Testing & Rollout Plan

1. **Backend tests (`pytest` against real Postgres + RLS):**
   - `tests/test_str_weekly_star.py`: anonymized Weekly STAR `.xlsx` builder matching the exact multi-tab structure (`Table of Contents`, `SummaryComb`, `SummaryComb 28Day`, `Daily by Month`, including multi-month boundary and `0..1` vs `0..100` occupancy normalization), idempotent re-upload, daily upsert overlap across weeks, email intake & `/inbox` Reprocess integration, `GET /api/benchmarks/str` (zero floats!), `POST /api/benchmarks/str/upload`, STAR vs. PMS reconciliation, Ask AI `str_benchmarks` tool, support-grant read-only block, and FORCE-RLS cross-org isolation.
   - Dry-run verification script against all 7 real STAR workbooks in `/Users/csharpl/Desktop/samples` + `stat_dmy_seg3646511.xml` (read-only, never committing customer data).
2. **Frontend tests (`vitest`):**
   - `frontend/src/pages/BenchmarksPage.test.tsx`: empty state, KPI cards + Weekly/28-Day toggle, Index trend SVG chart, Day-of-Week & Segmentation tables, upload mutation, and `StrSummaryStrip` rendering on Dashboard/Performance.
3. **PROD Deploy:**
   - Commit & push, run `Deploy prod` (migrates `z1a0str` + deploys updated `usali-app`), then let the user 1-click **Reprocess** `stat_dmy_seg3646511.xml` AND all 7 Weekly STAR files in `/inbox`!
