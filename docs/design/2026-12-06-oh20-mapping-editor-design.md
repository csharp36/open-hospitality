# OH-20 — Mapping editor, per-org overrides, and `SKYTOUCH` → `CHOICEADVANTAGE` rename (design)

Status: **APPROVED (2026-12-06)** — paired with [ADR-013](../adr/adr-013-mapping-dictionary-tenancy.md).

## 1. Goals

1. Rename the misattributed in-code `SKYTOUCH` identifier to `CHOICEADVANTAGE` across schema data, YAML, adapters, API, frontend, and tests (ROADMAP §4).
2. Harden the global base dictionary (`usali_mapping_dictionary`) with a canonical `BASE_MAPPING_FILES` registry, closed-set DB CHECKs, and fail-loud loader validation.
3. Add an RLS-isolated `org_mapping_override` table so each tenant can resolve `MappingException` codes, confirm `needs-review` base defaults, and customize USALI/GL mappings without affecting other tenants.
4. Provide an explicit, ADR-011-compliant **Re-apply to open periods** operation that re-transforms open dates and reverse-and-reposts open GL entries while refusing to mutate closed periods.
5. Upgrade `CoveragePage.tsx` from read-only into an interactive mapping editor gated to `org_admin` on writes.

## 2. Decisions

- **D-OH20.1 (`SKYTOUCH` → `CHOICEADVANTAGE` first):** Migration `p1a0choice_rename_skytouch_to_choiceadvantage` updates all 13 `pms_source` tables in-place (`"CHOICEADVANTAGE"` is 15 chars ≤ `String(20)`) with a symmetric `downgrade()`.
- **D-OH20.2 (Global base stays read-only to `usali_app`):** Preserves `l2a0rlswall`'s `REVOKE INSERT, UPDATE, DELETE ON usali_mapping_dictionary FROM usali_app`. Adds DB CHECK constraints on `confidence` (`HIGH`, `MEDIUM`, `LOW`) and `review_status` (`reviewed`, `needs-review`, `unreviewed`). `mapping/loader.py` owns `BASE_MAPPING_FILES` pinned to `detect.supported_pms_sources()`.
- **D-OH20.3 (`org_mapping_override` joins the L2 RLS wall):** `OrgScoped`, `ENABLE + FORCE ROW LEVEL SECURITY`, byte-identical `org_wall` predicate, `ix_org_mapping_override_org_id`, unique on `(org_id, pms_source, pms_trx_code, usali_edition)`, registered across all 5 RLS inventory suites.
- **D-OH20.4 (One resolution seam):** `mapping_service.effective_mappings(session, source, edition)` merges base + org overrides (`origin: "base" | "override" | "custom"`, carrying `base` for comparison). Both `transform.py` and `reporting._financial_coverage` read through it.
- **D-OH20.5 (Forward-only edits + explicit open-period re-apply):** `PUT`/`DELETE` override applies to future ingests. `POST /api/mappings/{source}/{edition}/{trx_code}/reapply` re-transforms open dates for that code (deleting prior facts/exceptions for matching `stage_id`s, re-running `transform()` with exact Decimal reconciliation, and calling `gl_posting.post_and_record()` when an active GL chart exists), skips closed periods untouched, and refuses `SOURCE_NOTICES` sources (e.g. `HOTELKEY`) with 422.
- **D-OH20.6 (`org_admin`-only mutations, audited):** `GET /api/mappings` is operator-readable; `PUT`/`DELETE`/`POST .../reapply` require `ORG_ADMIN` (mirroring `gl_api.py`) and write `AuditEvent` rows (`mapping_override_set`, `mapping_override_reset`, `mapping_reapplied`).
