# OH-24 Implementation Plan — Night-Audit Report Repository with Sign-Off

1. **Schema & ORM (`r1a0dailyrep`):**
   - Add `NightAuditReport` and `NightAuditReportReview` (`OrgScoped`) models and status/channel constants to `src/usali/models.py`.
   - Create Alembic migration `migrations/versions/r1a0dailyrep_night_audit_report_repository.py` revising `q1a0bankrec` with FORCE RLS (`org_wall`), composite FKs, and `REVOKE UPDATE, DELETE FROM usali_app` on both tables.
   - Register both tables across the 5 RLS inventory suites (`tests/test_models.py`, `tests/test_l1_org_wall_migration.py`, `tests/test_l2_rls_wall.py`, `tests/test_l4_org_grants.py`; `test_migration_on_populated_data.py` runs automatically).

2. **Redaction Rendering & Ingestion Persistence:**
   - Add `render_words_text(words)` to `src/usali/retention.py` using `cluster_rows` + `x0` ordering.
   - Add `src/usali/daily_reports.py` with `record_retained_report(...)`, `list_report_days(...)`, `list_reports(...)`, `get_report_detail(...)`, `review_report(...)`, and `sign_off_day(...)`.
   - Wire `ingestion.py` (`process_bytes`, `process_pack_bytes`, `process_document_bytes`, path wrappers) to accept `intake_channel: str = "upload"`, apply `retain_section`, and persist every recognized section before commit while preserving existing post-commit `write_artifact` semantics.
   - Pass explicit `intake_channel` from `night_audit_api.py` (`"night_audit"`), `intake_api.py` (`"email"`), `server.py` (`"upload"`), and `cli.py` (`"cli"`).

3. **API & Backend Tests:**
   - Implement `src/usali/daily_reports_api.py` mounted at `/api/daily-reports` in `src/usali/server.py` with `operator_gates`.
   - Add `tests/test_daily_reports.py` covering persistence, OH-32 redaction invariants, revisioning, search/day summaries, approve/flag/day sign-off, RBAC, append-only DB grants, and 2-org FORCE RLS isolation.

4. **Frontend UI & Roadmap Sync:**
   - Extend `frontend/src/api/types.ts` and `frontend/src/api/client.ts`.
   - Build `frontend/src/pages/DailyReportsPage.tsx` and `frontend/src/pages/DailyReportsPage.test.tsx`.
   - Wire `/daily-reports` in `frontend/src/router.tsx`, promote `Daily Reports` in `frontend/src/Layout.tsx`, and add an archive link from `frontend/src/pages/NightAuditPage.tsx`.
   - Mark `OH-24` shipped in `.github/roadmap.yml` and `docs/ROADMAP.md`.

5. **Verification & Atomic Commits:**
   - Run `ruff check`, `mypy --strict`, `alembic heads`, `pytest` (all daily-report, ingestion, retention, night-audit, and RLS suites), frontend `tsc -b --force`, `oxlint`, `npm test`, and marketing `npm run build && npm test`.
   - Commit cleanly on `feat/oh24-daily-reports`.
