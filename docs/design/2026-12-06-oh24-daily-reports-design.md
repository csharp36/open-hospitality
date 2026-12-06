# OH-24 — Night-Audit Report Repository with Sign-Off (Design)

**Date:** 2026-12-06
**Branch:** `feat/oh24-daily-reports`
**Roadmap ID:** `OH-24` (builds directly on `OH-32` ingestion-boundary redaction and `OH-23` emailed night-audit intake)

## 1. Goal

Turn the redacted extracts produced at ingestion (`usali.retention`) into a durable, multi-tenant, searchable daily-report repository with an immutable review/sign-off trail — replacing the `Daily Reports (soon)` placeholder in the Accounting sidebar.

## 2. Architecture & Key Decisions

1. **Durable PostgreSQL storage of redacted extracts (no raw bytes, no separate bucket needed):**
   - OH-32 settled that raw uploaded PDFs/XLSX never persist; only the redacted words extract is kept (~5–60 KB JSON per recognized report, ~6 KB TOAST-compressed).
   - Storing the redacted extract in PostgreSQL (`night_audit_report`) gives immediate durability on Cloud Run, native `FORCE ROW LEVEL SECURITY` (`org_wall`) tenant isolation, and SQL search across business dates, report types, review states, and extract text.
   - `processed_dir/*.redacted.json` filing continues post-commit so existing CLI/filesystem workflows and `test_ingestion.py` / `test_ingestion_boundary.py` pins remain intact.

2. **OH-32 redaction invariant enforced at the persistence boundary:**
   - Every `night_audit_report` row is constructed exclusively from `retention.retain_section(...)` — the exact closed-set `RETENTION` policy table (`keep_columns`, `drop_user_cells`, `redact_words` PAN masking).
   - Unrecognized pack sections are recorded by title only in `sections_dropped`; their words are never written to Postgres.
   - `retention.render_words_text(words)` deterministically clusters redacted words into lines (`cluster_rows` + `x0` ordering) and stores `rendered_text` at write time for both the in-app viewer and case-insensitive substring search.

3. **Append-only by DB grant (compliance immutability):**
   - Both `night_audit_report` and `night_audit_report_review` are `OrgScoped`, enforce `FORCE ROW LEVEL SECURITY` (`org_wall`), carry composite `(org_id, property_id)` FKs to `property`, and have `REVOKE UPDATE, DELETE ON <table> FROM usali_app` (matching `night_audit_adjustment` and `journal_entry`).
   - Exact re-uploads (`org_id, property_id, business_date, pms_source, report_type, file_sha256`) are idempotent (no duplicate row). Uploading a *revised* file for the same report slot appends a new revision rather than mutating history; list views default to the latest revision while preserving full revision history.
   - A report's current review state (`unreviewed` | `approved` | `flagged`) is derived from its latest `night_audit_report_review` row; full history stays immutable and visible.

4. **Authorization & workflow:**
   - Reads (`GET /api/daily-reports/days`, `GET /api/daily-reports`, `GET /api/daily-reports/{report_id}`): `require_operator` + `_require_readable_property`.
   - Sign-off / flag (`POST /api/daily-reports/{report_id}/review`, `POST /api/daily-reports/sign-off-day`): `require_grants(ORG_ADMIN, PROPERTY_GM, ACCOUNTANT)` + `_require_readable_property`. GMs are confined to their assigned properties; `department_manager` and `payroll_admin` remain read-only.
   - Flagging requires a trimmed note of at least 3 characters; approving accepts an optional note. Every review/day sign-off emits an `AuditEvent`.
   - Sign-off is decoupled from the 00:00–05:00 night-audit business-date roll so morning GM/accountant review never blocks the 3am desk roll.

## 3. Data Model (`r1a0dailyrep`, revises `q1a0bankrec`)

- `night_audit_report`: `report_id` (BigInt PK), `org_id` (OrgScoped), `property_id`, `ingest_batch_id` (FK `ingest_batch.batch_id`), `pms_source`, `report_type`, `business_date`, `title`, `source_file`, `file_sha256`, `file_bytes`, `kind` (`single` | `pack`), `intake_channel` (`upload` | `night_audit` | `email` | `cli`), `sections_dropped` (JSONB), `redaction_stats` (JSONB), `words` (JSONB), `rendered_text` (Text), `created_at`.
  - Unique constraints: `(org_id, report_id)` (for composite child FK) and `uq_night_audit_report_dedup (org_id, property_id, business_date, pms_source, report_type, file_sha256)`.
- `night_audit_report_review`: `review_id` (BigInt PK), `org_id` (OrgScoped), `report_id` (composite FK `(org_id, report_id)`), `property_id` (composite FK `(org_id, property_id)`), `status` (`approved` | `flagged`), `note` (`String(500)` nullable), `reviewer_subject` (`String(64)`), `reviewer_username` (`String(120)`), `created_at`.

## 4. Verification Plan

- Schema parity, FORCE RLS, and append-only `REVOKE UPDATE, DELETE` grant tests across all 5 RLS inventory files + `tests/test_daily_reports.py`.
- End-to-end ingestion persistence tests (single report, pack with dropped guest-PII section, HotelKey XLSX with dropped `Guest Name`/`User:` cells, identical re-upload idempotency, revised re-upload versioning, intake channel tagging).
- Review lifecycle tests (approve, flag validation, re-approve after flag, day-level sign-off, RBAC confinement for `property_gm`, read-only enforcement for `department_manager`, 2-org FORCE RLS isolation under `usali_app`).
- Frontend unit & interaction tests (`DailyReportsPage.test.tsx`), `tsc -b --force`, `oxlint`, Vitest, and marketing roadmap build guard.
