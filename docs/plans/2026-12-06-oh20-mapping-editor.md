# OH-20 — Implementation Plan

Design: [`../design/2026-12-06-oh20-mapping-editor-design.md`](../design/2026-12-06-oh20-mapping-editor-design.md)
ADR: [`../adr/adr-013-mapping-dictionary-tenancy.md`](../adr/adr-013-mapping-dictionary-tenancy.md)

## Tasks

1. **Phase A — `SKYTOUCH` → `CHOICEADVANTAGE` rename**
   - Add Alembic migration `p1a0choice_rename_skytouch_to_choiceadvantage` updating all 13 `pms_source` tables (with symmetric `downgrade()`).
   - Rename `mapping/skytouch.yaml` → `mapping/choiceadvantage.yaml`, `src/usali/adaptors/skytouch_hotel_*.py` → `choiceadvantage_hotel_*.py`, `scripts/gen_skytouch_mock_fixtures.py` → `gen_choiceadvantage_mock_fixtures.py`.
   - Update all backend, mapping YAML, script, frontend, and test references (`SKYTOUCH`/`skytouch` → `CHOICEADVANTAGE`/`choiceadvantage`).
   - Run backend & frontend tests to confirm Phase A green before starting Phase B.

2. **Phase B1 — Global base hardening & `org_mapping_override` schema**
   - Add `OrgMappingOverride` to `src/usali/models.py` + CHECK constraints on `UsaliMappingDictionary` and `OrgMappingOverride`.
   - Add Alembic migration `p2a0mapovr_org_mapping_override` (CHECKs on base table, `org_mapping_override` table, index, `ENABLE + FORCE RLS`, `org_wall` policy).
   - Register `org_mapping_override` in all 5 RLS inventory test files (`test_models`, `test_l1_org_wall_migration`, `test_l2_rls_wall`, `test_l4_org_grants`, `test_migration_on_populated_data`).
   - Add `BASE_MAPPING_FILES`, `load_all_base_mappings`, closed-set validation in `mapping/loader.py`, and `--all` support in `cli.py`.

3. **Phase B2 — `mapping_service.py` & transform/reporting integration**
   - Implement `effective_mappings`, `list_mapping_entries` (including unmapped exception worklist + schedule/GL options), `upsert_override`, `delete_override`, and `reapply_mapping`.
   - Wire `transform.py` and `reporting._financial_coverage` to `effective_mappings`.

4. **Phase B3 — `/api/mappings` router & tests**
   - Implement `src/usali/mapping_api.py` and mount in `src/usali/server.py`.
   - Write comprehensive tests covering global base validation, 2-org RLS isolation, `org_admin` authz, audit trails, open-period re-apply with GL reverse-and-repost, closed-period immutability, and `HOTELKEY` refusal.

5. **Phase B4 — Frontend interactive editor (`CoveragePage.tsx`)**
   - Add mapping types & client helpers (`getMappings`, `putMappingOverride`, `deleteMappingOverride`, `reapplyMapping`).
   - Add filterable Financial Mappings table + `SlideOverShell` editor + 1-click Confirm + Reset to default + Re-apply to open periods in `CoveragePage.tsx`, plus tests.

6. **Roadmap sync & full verification**
   - Update `docs/ROADMAP.md` and `.github/roadmap.yml` (OH-20 `shipped`, ADR-013 settled).
   - Run `ruff`, `mypy --strict`, `pytest`, `tsc -b --force`, `oxlint`, `npm test`.
