# Pilot Trust & Operator Polish Sprint — Design Spec

> **Date:** 2026-12-30
> **Status:** Reviewed & Ready for Implementation
> **Alembic Migration:** `g2g0anomalies` (down_revision `f2f0apaleo`) — adds `anomaly_resolution` (`OrgScoped`, RLS `org_wall` ENABLE/FORCE, explicit `usali_app` table + sequence grants, composite FK to `property`, unique `(org_id, property_id, anomaly_id)`).

---

## 1. Objective & Scope

Ship four high-impact trust, operator-workflow, and margin upgrades ahead of the 90-day 10-hotel US pilot and PROD deploy (`app.mandati.ai`):
1. **Occupancy Basis & Data-Freshness Transparency (Jesse's p. 19 Catch):**
   - Expose exact available-room-nights arithmetic (`total_rooms_capacity − ooo_rooms = rooms_available`) from `src/usali/inventory.py` → `src/usali/performance.py` → `GET /api/performance` (`src/usali/portal_api.py`), plus `latest_night_audit_date` on `PerformanceResponse`.
   - Display `(Occupied / Available = Occ%)`, `(Capacity − OOO = Available)`, and `Latest Night Audit: YYYY-MM-DD` clearly on `PerformancePage.tsx` (formatting `occupancy` reconciliation diffs as `%` instead of raw decimal fractions) and clarify the denominator & freshness badge on `DashboardPage.tsx` (preserving existing `HeroPulse` test contracts).
   - Align `scripts/demo_seed.py` `RoomInventory` counts (`HISJ`: 120 rooms, `SSSJ`: 62 rooms) with `src/usali/synthetic_year.py` so the demo no longer produces a phantom 471-room-night discrepancy.
2. **Searchable Night-Audit Inbox (`OH-33`):**
   - Add `q: str | None = Query(default=None, max_length=200)` (wildcard-escaped `ILIKE` across `filename`, `sender`, `subject`, `report_type`, `pms_source`, `error_message`, `property_id`, and `cast(business_date, String)`) plus `date_from: date | None` and `date_to: date | None` (filtering `InboxItem.business_date`) to `GET /api/inbox` (`src/usali/inbox_api.py`), applied to `base_filters` so status tab counts stay accurate under active search.
   - Add search input, business-date range filter, and clear-search controls to `AdminInboxWorkspace` in `frontend/src/pages/InboxPage.tsx` + `frontend/src/api/client.ts`.
3. **Dismissible Ledger Anomaly & Open-Items Lifecycle (`OH-9` / `OH-12`):**
   - Migration `g2g0anomalies` on `f2f0apaleo`: create `anomaly_resolution` (`OrgScoped`, RLS `org_wall` ENABLE/FORCE, explicit `usali_app` grants, composite FK `(org_id, property_id) -> property(org_id, property_id)` ON DELETE CASCADE, `UniqueConstraint("org_id", "property_id", "anomaly_id", name="uq_anomaly_resolution_org_prop_anomaly")`, `status IN ('acknowledged', 'dismissed')`, optional `note String(500)`, `resolved_by String(64)`, `resolved_at DateTime(tz)`).
   - Add `POST /api/ai/anomalies/{anomaly_id}/resolve` (body: `property_id`, `status: Literal["acknowledged", "dismissed"]`, `note: str | None = None`, `extra="forbid"`) and `DELETE /api/ai/anomalies/{anomaly_id}/resolve?property_id=...` on `src/usali/ai_api.py` (enforcing `scope.allows_property(property_id)` and emitting `AuditEvent(action="anomaly_resolved")` / `AuditEvent(action="anomaly_restored")`).
   - In `GET /api/ai/briefing`: load `AnomalyResolution` rows for `property_id`; partition `radar.alerts` into active `alerts` (unresolved) and `resolved_alerts` (resolved, annotated with `resolution: { status, note, resolved_by, resolved_at }`) so dismissed anomalies drop out of active radar and can be inspected & restored in 1 click inside `MorningBriefingCard` on `frontend/src/pages/DashboardPage.tsx`.
4. **US ACH Direct Debit (`us_bank_account`) in Stripe Checkout + PROD Deploy Alignment:**
   - Update `REGIONAL_PAYMENT_METHOD_TYPES["USD"]` in `src/usali/billing_provider.py` from `("card",)` to `("card", "us_bank_account")` (saving `$3.43/prop/mo` vs. US credit cards when `stripe_local_payment_methods_enabled` is turned on).
   - Update `scripts/cloud/deploy_prod.sh` and `.github/workflows/deploy-prod.yml` so PROD defaults `BILLING_PRICE_DISPLAY` to `\$149 / property / month` (replacing stale `\$39`), and forwards optional `STRIPE_CORE_PRICE_ID`, `BILLING_CORE_PRICE_DISPLAY`, and `STRIPE_LOCAL_PAYMENT_METHODS_ENABLED`.

---

## 2. Exact Contracts & Invariants

### 2.1 Occupancy Basis & Freshness
- `src/usali/inventory.py`: add `availability_breakdown(session, property_id, start, end) -> tuple[int, int, int]` returning `(total_capacity, ooo_room_nights, available)`. `rooms_available(...)` delegates to it (preserving exact return type `int`).
- `src/usali/performance.py`: add `total_rooms_capacity: Decimal = Decimal("0")` and `ooo_rooms: Decimal = Decimal("0")` to `CoreMetrics`; populate in `core_metrics(...)` from `availability_breakdown(...)`.
- `src/usali/portal_api.py`:
  - `CoreMetricsModel`: add `total_rooms_capacity: str | None = None`, `ooo_rooms: str | None = None`.
  - `PerformanceResponse`: add `latest_night_audit_date: str | None = None` (queried as `max(IngestionCoverage.business_date)` for `property_id`, falling back to `NightAuditState.current_business_date` or `max(UsaliStatisticFact.business_date)`).
- `scripts/demo_seed.py`: update `HISJ` `RoomInventory` (`2025-01-01: 122`, `2026-03-01: 120`) and `SSSJ` (`2025-01-01: 62`) AND make `_room()` repair legacy demo defaults (`140->122`, `138->120`, `90->62`) on re-runs so `_count(RoomInventory)` stays `3` AND existing demo DBs reconcile cleanly with `synthetic_year.py` (`120` / `62`).

### 2.2 Searchable Night-Audit Inbox (`GET /api/inbox`)
- Query params added to `list_inbox_items` (`src/usali/inbox_api.py`):
  - `q: str | None = Query(default=None, max_length=200)`
  - `date_from: date | None = Query(default=None)`
  - `date_to: date | None = Query(default=None)`
- When `date_from` and `date_to` are both provided and `date_from > date_to`, return `422`.
- Escape `%`, `_`, `\` in `q.strip()` before `ilike(f"%{escaped}%", escape="\\")` across `InboxItem.filename`, `InboxItem.sender`, `InboxItem.subject`, `InboxItem.report_type`, `InboxItem.pms_source`, `InboxItem.error_message`, `InboxItem.property_id`, and `cast(InboxItem.business_date, String)`.
- Apply `q`, `date_from`, and `date_to` to `base_filters` so tab counts (`all`, `needs_attention`, `processed`, `duplicate`) match the search/date scope.

### 2.3 Dismissible Anomaly Lifecycle (`g2g0anomalies` + `src/usali/ai_api.py`)
- Migration `migrations/versions/g2g0anomalies_anomaly_resolutions.py`:
  - `revision = "g2g0anomalies"`, `down_revision = "f2f0apaleo"`.
  - Exact `OrgScoped.org_id` parity: `sa.Column("org_id", sa.Integer(), sa.ForeignKey("organization.org_id", name="fk_anomaly_resolution_org"), server_default=sa.text("1"), nullable=False, index=True)` (no duplicate `op.create_index`).
  - RLS `org_wall` ENABLE + FORCE using byte-identical `_PREDICATE` from `l2a0rlswall`.
  - Explicit `GRANT SELECT, INSERT, UPDATE, DELETE ON anomaly_resolution TO usali_app` + `GRANT USAGE, SELECT ON SEQUENCE anomaly_resolution_resolution_id_seq TO usali_app`.
  - Update pins: `tests/test_l1_org_wall_migration.py` (`ix_anomaly_resolution_org_id`), `tests/test_l2_rls_wall.py` (`_STACKED_ORG_WALL` + `anomaly_resolution`), `tests/test_l4_org_grants.py` (`"g2g0anomalies"`).
- Endpoints on `src/usali/ai_api.py`:
  - `POST /api/ai/anomalies/{anomaly_id}/resolve` (`require_operator` + `scope.allows_property(body.property_id)`):
    - Body (`ResolveAnomalyBody`, `extra="forbid"`): `property_id: str`, `status: Literal["acknowledged", "dismissed"]`, `note: str | None = Field(default=None, max_length=500)`.
    - Validates `property_id` exists in active org (`404` if not), upserts `AnomalyResolution`, logs `AuditEvent(actor_subject=principal.subject, action="anomaly_resolved", resource_type="property", resource_id=body.property_id)`, returns `AnomalyResolutionResponse`.
  - `DELETE /api/ai/anomalies/{anomaly_id}/resolve` (`property_id: str = Query(...)`):
    - Checks `scope.allows_property(property_id)`, deletes matching `AnomalyResolution` (`404` if not found), logs `AuditEvent(action="anomaly_restored")`, returns `{"restored": True, "anomaly_id": anomaly_id}`.
  - `GET /api/ai/briefing`:
    - Loads all `AnomalyResolution` rows for `property_id`, maps `anomaly_id -> row`.
    - Active `alerts` excludes resolved alerts (`resolved_alerts` contains the resolved ones with `resolution: { status, note, resolved_by, resolved_at }`).
    - Also includes `resolved_count: int = len(resolved_alerts)`.

### 2.4 US ACH Stripe LPM + PROD Deploy Script
- `src/usali/billing_provider.py`: `REGIONAL_PAYMENT_METHOD_TYPES["USD"] = ("card", "us_bank_account")` (update `tests/test_phase0d_intl_rails.py:423` pin).
- `scripts/cloud/deploy_prod.sh`: default `BILLING_PRICE_DISPLAY="${BILLING_PRICE_DISPLAY:-\$149 / property / month}"`, add optional `BILLING_CORE_PRICE_DISPLAY="${BILLING_CORE_PRICE_DISPLAY:-\$49 / property / month}"`, `STRIPE_CORE_PRICE_ID`, and `STRIPE_LOCAL_PAYMENT_METHODS_ENABLED` appended to `APP_ENV` when `BILLING_PROVIDER == "stripe"`, plus fail-fast guard rejecting commas in display strings; mirror optional vars in `.github/workflows/deploy-prod.yml`.

---

## 3. Frontend UI (`frontend/`)
- **`frontend/src/api/types.ts` & `frontend/src/api/client.ts`:**
  - `CoreMetrics`: add `total_rooms_capacity?: string | null`, `ooo_rooms?: string | null`.
  - `PerformanceResponse`: add `latest_night_audit_date?: string | null`.
  - `InboxListParams`: add `q?: string`, `date_from?: string`, `date_to?: string`.
  - `BriefingAlert` / `AiBriefing`: add `AnomalyResolutionInfo`, optional `resolution?: AnomalyResolutionInfo | null`, `resolved_alerts?: BriefingAlert[]`, `resolved_count?: number`.
  - `client.ts`: add `resolveAnomaly(anomalyId, body)` & `restoreAnomaly(anomalyId, propertyId)`; pass `q`, `date_from`, `date_to` in `getInboxItems`.
- **`frontend/src/pages/PerformancePage.tsx` & `DashboardPage.tsx`:**
  - `PerformancePage`: show `Latest Night Audit` badge, explicit `Room-night basis` (`Capacity − OOO = Available`) on Occupancy KPI & Window card, and format `occupancy` reconciliation diffs as `%`.
  - `DashboardPage`: clarify `Latest Night Audit` date badge and Occupancy denominator (`occ / avail available`), AND add `Acknowledge` / `Dismiss` (with optional note prompt/input) + collapsible `"N resolved"` toggle with 1-click `Restore` inside `MorningBriefingCard`.
- **`frontend/src/pages/InboxPage.tsx`:**
  - Add search bar (`aria-label="Search inbox"`, placeholder `"Search filename, sender, subject, report, or error…"`) + business-date `From` / `To` inputs + `Clear filters` action.
- **Tests:** Update & expand `PerformancePage.test.tsx`, `DashboardPage.test.tsx`, and `InboxPage.test.tsx`.

---

## 4. Verification & Acceptance Criteria
1. **Backend:** `pytest tests/test_pilot_polish.py tests/test_inbox_api.py tests/test_ai_copilot.py tests/test_performance*.py tests/test_demo_seed_performance.py tests/test_billing.py tests/test_phase0d_intl_rails.py tests/test_l1_org_wall_migration.py tests/test_l2_rls_wall.py tests/test_l4_org_grants.py`, `ruff check`, `mypy --strict`.
2. **Frontend:** `npx vitest run`, `npm run lint`, `npm run build`.
3. **PROD Deploy:** Commit & push to `origin/main`, then trigger and watch `.github/workflows/deploy-prod.yml` (`https://app.mandati.ai`).
