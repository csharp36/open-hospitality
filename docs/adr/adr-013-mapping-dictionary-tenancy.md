# ADR-013: Mapping dictionary tenancy — global base plus per-org override layer

- **Status:** Accepted
- **Date:** 2026-12-06
- **Deciders:** Open Hospitality maintainers

## Context

`usali_mapping_dictionary` maps `(pms_source, pms_trx_code, usali_edition)` to
a USALI schedule, major/sub/line item, and GL account code. Until OH-20, it
was a single global table seeded from `mapping/*.yaml` via `usali
seed-mappings` and locked read-only to the tenant-facing `usali_app` role
(`l2a0rlswall`: `REVOKE INSERT, UPDATE, DELETE ON usali_mapping_dictionary FROM
usali_app`).

That global-only shape works for fixed-code demo samples, but breaks as soon as
real properties onboard:

1. **Franchise-configurable transaction codes.** choiceADVANTAGE (formerly
   `SKYTOUCH` in code) and HotelKey allow properties to customize transaction
   codes, so two tenants on the same PMS can assign different USALI lines — or
   invent brand-new codes absent from the repo YAML — for the same code string.
2. **Becoming the general ledger (OH-27 / ADR-011).** A wrong or unmapped code
   is no longer a reporting cosmetic; it stalls GL posting (`UnmappedGlError`)
   or misposts a journal entry.
3. **Confirming `needs-review` defaults.** Franchise sources ship with
   `confidence: LOW, review_status: needs-review`. One tenant confirming a code
   for their property must not mark it reviewed for every other tenant.

## Decision

We adopt a **two-layer dictionary**: a platform-curated **global base** plus a
tenant-isolated **per-org override layer**.

1. **Global base stays shared and read-only to tenants.**
   `usali_mapping_dictionary` keeps its global `(pms_source, pms_trx_code,
   usali_edition)` key, stays outside RLS, and keeps its `usali_app`
   read-only privilege wall. Writes happen only via owner/CLI seeding from
   version-controlled YAML (`mapping/loader.py`'s canonical
   `BASE_MAPPING_FILES` registry). DB `CHECK` constraints enforce closed sets
   for `confidence` (`HIGH`, `MEDIUM`, `LOW`) and `review_status` (`reviewed`,
   `needs-review`, `unreviewed`), and the loader validates `pms_source`,
   `usali_edition`, and `usali_schedule_id` at seed time.
2. **Per-org overrides live in `org_mapping_override` behind RLS.**
   A new `OrgScoped` table keyed uniquely on `(org_id, pms_source,
   pms_trx_code, usali_edition)` joins the L2 database wall (`ENABLE + FORCE
   ROW LEVEL SECURITY`, `org_wall` policy, `ix_org_mapping_override_org_id`).
   An org may override any global base code (including simply confirming a
   `needs-review` base default as `reviewed` for itself) or map a brand-new
   property-specific code with no base row (`origin = "custom"`). Deleting an
   override reverts cleanly to the global base (or back to unmapped).
3. **One resolution seam.** `usali.mapping_service.effective_mappings` merges
   base rows with the active org's RLS-scoped overrides. Both `transform.py`
   and `reporting._financial_coverage` read through this single helper.
   Re-seeding the global base upserts `usali_mapping_dictionary` and never
   touches `org_mapping_override`, so upstream fixes flow automatically to
   uncustomized codes while customized orgs keep their overrides and can
   compare against the live base default.
4. **Edits are forward-only; historical backfill is explicit and respects
   closed periods.** Saving or deleting an override affects future ingests.
   An explicit `reapply` action re-transforms staged rows for that code on
   **open** fiscal periods (re-verifying exact Decimal reconciliation and
   reverse-and-reposting open GL entries via `gl_posting.post_and_record`),
   while leaving **closed** periods completely untouched per ADR-011 and
   reporting both sets loudly.
5. **Bundle the `SKYTOUCH` → `CHOICEADVANTAGE` rename.** Both touch dictionary
   keying and `pms_source` values across the schema; landing the rename first
   avoids migrating overrides twice.

## Consequences

- Tenants can resolve `MappingException` rows, confirm `needs-review` codes,
  and customize USALI/GL mappings self-serve without risking cross-tenant
  contamination — enforced by Postgres privileges on the base table and FORCE
  RLS on the override table.
- Unlike `gl_account` (ADR-011 §1, copied per org at provisioning), mapping
  dictionaries stay lightweight across thousands of PMS codes and automatically
  receive central YAML improvements for non-overridden codes.
- Re-applying a mapping change across open periods creates visible GL
  reversals and reposts rather than silent in-place edits, preserving the
  ADR-011 audit trail.

## Alternatives considered

- **Add `org_id` to `usali_mapping_dictionary` and copy YAML defaults per org
  at provisioning.** Rejected: permanently forks every tenant from upstream
  PMS dictionary fixes, bloats tenant provisioning, and loses the ability to
  compare against or reset to the platform default.
- **Auto-re-transform all open periods on every save.** Rejected: an admin
  correcting several codes in a row would trigger repeated GL reversal chains
  before finishing review; an explicit re-apply step lets them review first and
  backfill deliberately.
