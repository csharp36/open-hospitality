# Design Spec: HotelKey All Transactions Financial Pipeline, Adjustment Activity Audit Ingest & Property PMS Switch

- **Date:** 2026-12-26
- **Status:** Approved
- **Motivation:** Real Best Western (`52088`, SureStay Plus by Best Western San Jose Central City) night-audit exports reveal that Best Western runs **HotelKey PMS** and sends `All Transactions` (`all-transactions.xlsx`) and `Adjustments and Refunds Activity` (`adjustment-activity.xlsx`). Unlocking these two reports gives HotelKey properties full USALI Operating Statements & GL postings while letting admins switch a property's `pms_source` (e.g. `AUTOCLERK` → `HOTELKEY`) and add PMS code detection aliases directly in `/property-config`.

---

## 1. Goals & Scope (Approach A — Approved)

### In Scope
1. **HotelKey Excel shared-shape hardening (`src/usali/adaptors/hotelkey_xlsx.py`):**
   - Support real HotelKey total rows where column B is `"Totals"` (both populated total rows and empty-section `{2: "Totals"}` rows) while preserving 100% compatibility with existing blank-col-B mock total rows and strict closed-classification invariants.
2. **HotelKey `All Transactions` adaptor (`src/usali/adaptors/hotelkey_all_transactions.py`):**
   - Detect via `_Signature("ALL TRANSACTIONS", "HOTELKEY", "all_transactions", anchors=_HOTELKEY_STAMP)` in `src/usali/detect.py`.
   - Parse `Summary All Sections` and cross-foot against the individual sections (`Reservations`, `Groups`, `House Accounts`, `Settlement Payments`) + each section's `Totals` row to the exact penny (`Decimal`).
   - Emit PII-free daily code-level `StagedRecord` rows aggregated by `(business_date, code_key, transaction_type)`:
     - Zero guest PII (`Guest Name`, `First Name`, `Last Name`, `Last 4 Digits`, `Room Number`, `Folio Number`, `Confirmation Number`, `Username`) ever touches `pms_daily_financial_stage`.
     - Card processor codes like `S4CC` where `Transaction Description` carries the card brand (`MASTER`, `VISA`, `AMEX`, `DISCOVER`) qualify the code as `S4CC:<DESC_UPPER>` (e.g. `S4CC:MASTER`, `S4CC:VISA`) so card settlement brands stay distinct.
     - Refunds (`Transaction Type == "REFUND"`) keep their positive sign (offsetting negative payment settlements cleanly, matching OPERA/AutoClerk sign convention) and append `:REFUND` ONLY if needed? **No** — keeping the same code (`S4CC:MASTER`) lets refunds net naturally against Mastercard settlements in the same USALI line (`Settlements -> Credit Card -> MasterCard`, GL `1100`) while `pms_trx_desc` notes `MASTER (REFUND)` vs `MASTER (PAYMENT)` and `(date, code_key, transaction_type)` stays separate rows in staging!
   - Support multi-date files cleanly: return all distinct transaction dates present (usually 1 operating business date like `2026-12-24` even when `Date Range:` ends on `Dec 25, 2026`), transform & GL-post each distinct date, and return the max transaction date as the batch's `business_date`.
3. **HotelKey `Adjustments and Refunds Activity` adaptor (`src/usali/adaptors/hotelkey_adjustment_activity.py`):**
   - Detect via `_Signature("ADJUSTMENTS AND REFUNDS ACTIVITY", "HOTELKEY", "adjustment_activity", anchors=_HOTELKEY_STAMP)` in `src/usali/detect.py`.
   - Parse and validate all expected sections (`Adjustments`, `Manager Charge Adjustments`, `Refunds`, `Manager Refund`, `Adjustment Summary`, `Refund Summary`) and verify section totals foot to the exact penny.
   - Strip all guest PII and record as a **processed audit-only batch** (`IngestBatch(status="transformed")` + `IngestionCoverage` + redacted `night_audit_report`) **without staging duplicate financial rows** (since refunds/adjustments already appear in `All Transactions`).
4. **HotelKey USALI Financial Promotion & Mapping Dictionary (`mapping/hotelkey.yaml`, `src/usali/transform.py`, `src/usali/ingestion.py`, `src/usali/portal_api.py`):**
   - Add reviewed USALI 12th Edition mappings in `mapping/hotelkey.yaml` for real HotelKey transaction codes (`RR`, `CVRR`, `CFT`, `CT`, `OCCTAX`, `S4CC:MASTER`, `S4CC:VISA`, `S4CC:AMEX`, `S4CC:DISCOVER`, `S4CC`, `AAP`, `CHCK`, `LDB`; keep existing `CASH` and mock rows intact without duplication so `test_the_coverage_worklist_sees_hotelkey_codes` stays green!).
   - Keep `D-OH22.6` safety intact:
     - `SOURCE_NOTICES["HOTELKEY"]` remains in `src/usali/detect.py` (preserving `test_detect_signature.py` and `test_sos_source_notice.py`).
     - `transform(session, *, source, business_date, edition, report_type=None)` accepts optional `report_type: str | None = None`. When `source in SOURCE_NOTICES` and `report_type != "all_transactions"`, keep the exact existing `ValueError` refusal! When `report_type is not None`, scope both the stage query and the exact-Decimal reconciliation query to `report_type` (joining `UsaliFinancialFact.stage_id` / `MappingException.stage_id` to `PmsDailyFinancialStage.report_type == report_type`).
     - `portal_api.py` `/api/sos`: when `pms_source in SOURCE_NOTICES`, check whether any `UsaliFinancialFact` exists for `(property_id, start..end)`. If facts exist (from `all_transactions`), serve the full `summary_operating_statement_from_journal(...)`; if none exist, continue serving `statistics_only_statement(..., notice=notice)`.
   - Add `("HOTELKEY", "all_transactions")` and `("HOTELKEY", "adjustment_activity")` to `_PIPELINES` in `src/usali/ingestion.py`, `VENDOR_FORMAT_REGISTRY` in `src/usali/adaptors/registry.py`, and accepted HotelKey report types in `night_audit_validation.py` (NOTE: check `REQUIRED_REPORTS["HOTELKEY"]` vs optional accepted reports — see §3 below!).
5. **Property PMS Switch & Detection Aliases (`src/usali/property_config_api.py`, `frontend/src/pages/PropertyConfigPage.tsx`):**
   - Add `pms_source`, `name`, and `detection_aliases: list[str]` to `GET /api/properties/{property_id}/config`.
   - Add `org_admin`-only `PATCH /api/properties/{property_id}` (`require_property_creator`) to update `pms_source` (validated against `supported_pms_sources()`) and/or `detection_aliases` (e.g., adding `"52088"` alongside property name):
     - Refuses `409 Conflict` when switching `pms_source` if the property ALREADY has promoted `UsaliFinancialFact`, `UsaliStatisticFact`, `UsaliSegmentFact`, or `UsaliLedgerBalanceFact` rows under a different `pms_source` (prevents mixed-PMS corruption; zero-fact properties like Best Western switch cleanly!).
     - Syncs `PropertyDetectionAlias.pms_source` for existing aliases of that property and reconciles the requested `detection_aliases` list (always keeping at least one alias or property name, trimming & deduplicating case-insensitively).
     - Emits `AuditEvent(action="property_updated", resource_type="property", resource_id=property_id)`.
   - Add a **PMS & Report Detection** card on `PropertyConfigPage.tsx` (visible to all readers, editable by `org_admin` only) with PMS selector (`OPERA`, `AUTOCLERK`, `CHOICEADVANTAGE`, `HOTELKEY`), detection aliases input/chips (e.g. `52088`, property name), and Save button that invalidates `['property-config', property]` and `['properties']`.

### Non-Goals
- Do NOT derive approximate `ROOMS_OCCUPIED` / `ROOM_REVENUE` statistics from `all-transactions.xlsx` (Approach A: keep occupancy/ADR/RevPAR honest until HotelKey `Hotel Statistics` PDF is added to Best Western's scheduler).
- Do NOT change `mapping_service.reapply_mapping`'s refusal on `HOTELKEY` (`tests/test_mapping_editor.py:400` pins that).
- Do NOT commit any real customer files from `/Users/csharpl/Desktop/samples`.

---

## 2. Detailed Design — HotelKey Excel Hardening & Adaptors

### 2.1 `src/usali/adaptors/hotelkey_xlsx.py`
In `split_report(words)`:
- Right after `if current is None: continue`, BEFORE checking `if list(cells) == [2]:` (actually: check `Totals` BEFORE `if list(cells) == [2]:` whenever `current is not None and current.header`!):
  ```python
  is_named_total = (
      current is not None
      and bool(current.header)
      and 1 not in cells
      and cells.get(2) == "Totals"
  )
  ```
- When `is_named_total` is True:
  - Build `named = {name: cells.get(c, "") for name, c in zip(current.header, current.header_cols)}`.
  - If `current.total is not None`: raise the same `ValueError(f"HotelKey section {current.label!r} has two total rows; ...")`.
  - Set `current.total = named` and `continue`.
- Note: Existing `elif 1 not in cells and 2 not in cells:` remains unchanged, so every existing test in `tests/adaptors/test_hotelkey_xlsx.py` passes identically!
- Also check `extract_words_from_xlsx_bytes`: in real `all-transactions.xlsx`, `Date` is `datetime(2026, 12, 24, 0, 0)` → `_cell_text` already renders `"2026-12-24"`, and column A ordinals are `1.0` (`float.is_integer()`) → `_cell_text` already renders `"1"`! Verify `_is_ordinal` passes on `"1"`, `"2"`, ..., `"181"`.

### 2.2 `src/usali/adaptors/hotelkey_all_transactions.py` (NEW)
- `parse_all_transactions(words: list[Word], *, property_id: str, business_date: date) -> list[StagedRecord]`:
  - `report = split_report(words)`
  - `expect_title(report, "All Transactions")`
  - Locate `summary = section(report, "Summary All Sections")` and verify required columns: `("Date", "Transaction Code", "Transaction Description", "Transaction Type", "Amount")`.
  - Verify `summary.total is not None` and `sum(detail_amounts) == amount(summary, summary.total, "Amount")`.
  - Cross-check all present detail sections (`Reservations`, `Groups`, `House Accounts`, `Settlement Payments`) when present:
    - Each present section must have its own `total` matching its own detail sum (`Decimal("0")` when empty).
    - Sum of all present detail section totals must equal `summary` total to the exact penny (fail loud with `ValueError` on mismatch!).
  - Aggregate `summary.rows` by `(row_date, code_key, trx_type)`:
    - `row_date = date.fromisoformat(row["Date"])` (falling back to `business_date` only if blank — raise `ValueError` on unparseable date).
    - `raw_code = row["Transaction Code"].strip().upper()` (raise `ValueError` if blank).
    - `raw_desc = row["Transaction Description"].strip()`
    - `trx_type = row["Transaction Type"].strip().upper()` (e.g. `CHARGE`, `TAX`, `PAYMENT`, `REFUND`).
    - `category = row.get("Charge Type Category", "").strip()`
    - **Card-brand qualification:** When `raw_code == "S4CC"` and `raw_desc`: `code_key = f"S4CC:{raw_desc.upper()}"` (e.g. `S4CC:MASTER`, `S4CC:VISA`, `S4CC:AMEX`, `S4CC:DISCOVER`). Otherwise `code_key = raw_code`.
    - **PII-free description:** `f"{raw_desc or raw_code} ({trx_type})"` (plus `f" [{category}]"` if `category` is present). Never includes guest name, room, folio, confirmation, last-4, or username!
    - **Quantity / room_count:** For `code_key == "RR"` (`CHARGE`), sum `Quantity` (if numeric integer > 0) into `room_count: int`; otherwise `0` (since `StagedRecord.room_count` and `PmsDailyFinancialStage.room_count` are non-nullable `int = 0`, never `None`).
    - **Empty-section total guard:** Because `hotelkey_xlsx.amount()` refuses `""`, treat `sec.total.get(col, "") == ""` as `Decimal("0")` ONLY when `not sec.rows` (while still calling `amount()` whenever `sec.rows` is non-empty or the total cell is non-blank).
    - Emit one `StagedRecord(property_id=property_id, pms_source="HOTELKEY", report_type="all_transactions", business_date=row_date, pms_trx_code=code_key, pms_trx_desc=desc, raw_amount=total_amt, room_count=room_cnt, section=trx_type)` per sorted `(row_date, code_key, trx_type)` key!
  - Helper `extract_all_transactions_dates(records: Sequence[StagedRecord], fallback: date) -> list[date]`: sorted unique `business_date`s from `records`, or `[fallback]` if empty.

### 2.3 `src/usali/adaptors/hotelkey_adjustment_activity.py` (NEW) & `src/usali/adaptors/hotelkey.py`
- In `src/usali/adaptors/hotelkey.py`: add `extract_business_date_start(words: list[Word]) -> date` returning `parse_hotelkey_date(m.group(1))` (using the existing `_DATE_RE`, which already captures the start date of `Date Range: Dec 24, 2026 - Dec 25, 2026` in `m.group(1)`).
- In `src/usali/adaptors/hotelkey_adjustment_activity.py`:
  - `parse_adjustment_activity(words: list[Word], *, property_id: str, business_date: date) -> AdjustmentActivitySummary`:
    - `report = split_report(words)`
    - `expect_title(report, "Adjustments and Refunds Activity")`
    - Validate expected sections if present (`Adjustments`, `Manager Charge Adjustments`, `Refunds`, `Manager Refund`, `Adjustment Summary`, `Refund Summary`):
      - For each detail section (`Adjustments`, `Manager Charge Adjustments`, `Refunds`, `Manager Refund`), require `("Date",)` + its amount column (`"Adjusted Amount"` or `"Amount"`), verify `sum(rows) == total` to the exact penny (`Decimal`), treating a blank total cell as `Decimal("0")` only when `not sec.rows`.
      - Collect distinct row `Date`s (so batch `business_date` resolves to the actual transaction date, e.g. `2026-12-24`, falling back to `extract_business_date_start(words)` if all sections have 0 rows!).
    - Return `@dataclass(frozen=True) class AdjustmentActivitySummary`: `business_date: date`, `adjustment_count: int`, `adjustment_total: Decimal`, `refund_count: int`, `refund_total: Decimal`, `row_count: int`. (Zero guest PII!)

---

## 3. Detection, Night-Audit Validation & Ingestion Pipeline

### 3.1 `src/usali/detect.py`
Add two signatures to `_REPORT_SIGNATURES`:
```python
_Signature("ALL TRANSACTIONS", "HOTELKEY", "all_transactions", anchors=_HOTELKEY_STAMP),
_Signature("ADJUSTMENTS AND REFUNDS ACTIVITY", "HOTELKEY", "adjustment_activity", anchors=_HOTELKEY_STAMP),
```

### 3.2 `src/usali/night_audit.py` & `src/usali/night_audit_validation.py`
- **Important backward-compatibility check:** Look at `REQUIRED_REPORTS["HOTELKEY"]` in `src/usali/night_audit.py` (`hotel_statistics`, `settlement`, `all_payments`, `ar_aging`). Changing `REQUIRED_REPORTS["HOTELKEY"]` would change the existing night-audit checklist slots for `HOTELKEY` (and potentially break tests asserting the 4 required slots!).
- Instead, keep `REQUIRED_REPORTS["HOTELKEY"]` intact AND add an **`ACCEPTED_EXTRA_REPORTS: dict[str, frozenset[str]]`** in `src/usali/night_audit.py`:
  ```python
  ACCEPTED_EXTRA_REPORTS: dict[str, frozenset[str]] = {
      "HOTELKEY": frozenset({"all_transactions", "adjustment_activity"}),
  }
  ```
- In `src/usali/night_audit_validation.py`, update `_required_reports` (or add `_accepted_reports(pms_source)`) so validation accepts `REQUIRED_REPORTS | ACCEPTED_EXTRA_REPORTS`!
  - Result: `all_transactions` and `adjustment_activity` pass `validate_for_property(...)` cleanly on email intake, `/inbox` Reprocess, and night-audit upload, WITHOUT breaking any existing `REQUIRED_REPORTS["HOTELKEY"]` checklist tests!

### 3.3 `src/usali/transform.py` & `src/usali/ingestion.py`
- **`transform.py`:**
  - Signature: `def transform(session: Session, *, source: str, business_date: date, edition: int, report_type: str | None = None) -> TransformResult:`
  - Guard:
    ```python
    if source in SOURCE_NOTICES and report_type != "all_transactions":
        raise ValueError(
            f"{source} is a statistics-and-balances source (design D-OH22.6): "
            "its financial rows stay staged and are never transformed"
        )
    ```
  - When `report_type is not None`:
    - Filter `PmsDailyFinancialStage` query by `PmsDailyFinancialStage.report_type == report_type`.
    - Filter `fact_total` and `exc_total` reconciliation queries by joining `PmsDailyFinancialStage` on `stage_id` with `PmsDailyFinancialStage.report_type == report_type` so staged-only `hotel_statistics`/`settlement`/`all_payments` rows on the same date NEVER interfere with `all_transactions` reconciliation!
- **`ingestion.py`:**
  - `_run_hotelkey_all_transactions`:
    1. Parse `records = hk_all_trx.parse_all_transactions(words, property_id=det.property_id, business_date=hk.extract_business_date(words))`.
    2. Compute `dates = hk_all_trx.extract_all_transactions_dates(records, fallback=hk.extract_business_date_start(words))`.
    3. Open batch via `_open_batch(session, det, path, file_hash, len(records))` and `stage_records(session, records, source_file=path.name, file_hash=file_hash, batch=batch)`.
    4. For each `d` in `dates`: call `transform(session, source=det.pms_source, business_date=d, edition=edition, report_type="all_transactions")`, summing `mapped`/`unmapped`/`skipped`.
    5. Return `(batch, max(dates), _Counts(len(records), total_mapped, total_unmapped, total_skipped))` (and in `_process_section`, if `all_transactions` spans multiple dates, record coverage and call `gl_posting.post_and_record` for each date — note: for single-day files `dates == [business_date]`, which `_process_section` already handles cleanly; for multi-day files `_run_hotelkey_all_transactions` can call `record_coverage` + `gl_posting.post_and_record` for any extra dates `< max(dates)`!).
  - `_run_hotelkey_adjustment_activity`:
    1. Parse `summary = hk_adj.parse_adjustment_activity(words, property_id=det.property_id, business_date=hk.extract_business_date_start(words))`.
    2. Open batch via `_open_batch(session, det, path, file_hash, summary.row_count)`.
    3. Return `(batch, summary.business_date, _Counts(summary.row_count, 0, 0, 0))` — zero duplicate financial rows, clean `transformed` batch + `IngestionCoverage`!
  - Register both in `_PIPELINES` and in `src/usali/adaptors/registry.py` (`("HOTELKEY", "xlsx"): ("settlement", "all_payments", "ar_aging", "all_transactions", "adjustment_activity")`).
  - **Retention policies (`src/usali/retention.py`):** Register BOTH `("HOTELKEY", "all_transactions")` and `("HOTELKEY", "adjustment_activity")` in `RETENTION` (required by `tests/test_retention.py::test_every_pipeline_has_a_retention_policy`) using strict PII-stripping `Policy(drop_user_cells=True, keep_columns=...)` (never `KEEP_ALL`!) keeping only non-PII financial/accounting columns (`Date`, `Time`, `Transaction Code`, `Transaction Description`, `Transaction Type`, `Charge Type Category`, `Sub Charge Type name`, `Outlet Name`, `Amount`, `Quantity`, `Adults` for `all_transactions`; `Date`, `Time`, `Transaction Type`, `Charge Type`, `Adjustment Reason Code`, `Adjusted Amount`, `Adjusted Tax`, `Transferred Charge`, `Transferred Tax`, `Refund Code`, `Payment Type Refunded`, `Amount`, `Type`, `Name`, `REFUND AMOUNT` for `adjustment_activity`) — dropping `Guest Name`, `First Name`, `Last Name`, `Last 4 Digits`, `Confirmation Number`, `Room Number`, `Folio Number`, `Username`, `Transaction Name`, `Payment Detail`, `Remarks`. Also confirm `_apply_columns` handles `{2: "Totals"}` caption rows cleanly.
  - **Night-audit upload date extraction (`src/usali/night_audit_api.py`):** Register `("HOTELKEY", "all_transactions")` and `("HOTELKEY", "adjustment_activity")` in `_DATE_FNS` using the same transaction/start-date derivation as the handlers so `/api/night-audit/upload` never hits HTTP 500 or a 422 range-end date mismatch.
  - Update `src/usali/inbox_preview.py` so HotelKey `.xlsx` previews show `detected_pms = "HOTELKEY"` and `detected_report_type = "all_transactions" | "adjustment_activity"` cleanly!

### 3.4 `src/usali/portal_api.py` (`/api/sos`)
In `sos(...)` (lines 810–835):
- When `pms_source is not None and notice is not None`:
  - Check whether any `UsaliFinancialFact` exists for `property_id` in `[start, end]` (`start = business_date or date_from`, `end = business_date or date_to`):
    ```python
    has_fin_facts = (
        session.execute(
            select(UsaliFinancialFact.fact_id)
            .where(
                UsaliFinancialFact.property_id == property_id,
                UsaliFinancialFact.business_date >= win_start,
                UsaliFinancialFact.business_date <= win_end,
            )
            .limit(1)
        ).scalar_one_or_none()
        is not None
    )
    ```
  - Only take the `statistics_only_statement(..., notice=notice)` branch when `not has_fin_facts`!
  - When `has_fin_facts` is True, run `reporting.summary_operating_statement_from_journal(...)` just like OPERA / AutoClerk / choiceADVANTAGE!

### 3.5 `mapping/hotelkey.yaml`
Add reviewed 12th-Edition USALI mappings for real HotelKey transaction codes (keeping all 25 existing mock rows intact!):
- `RR`: Schedule 1, `Operated Departments` / `Rooms` / `Room Revenue`, GL `4000`, `confidence: HIGH`, `review_status: reviewed`
- `CVRR`: Schedule 1, `Operated Departments` / `Rooms` / `Other Rooms Revenue`, GL `4000`, `confidence: HIGH`, `review_status: reviewed` (Late Cancel Room Revenue)
- `OCCTAX`: Schedule `null`, `Taxes (Pass-Through)` / `Occupancy Taxes` / `City/County Tax`, GL `2100`, `confidence: HIGH`, `review_status: reviewed`
- `CT`: Schedule `null`, `Taxes (Pass-Through)` / `Occupancy Taxes` / `City/County Tax`, GL `2100`, `confidence: HIGH`, `review_status: reviewed` (County Tax)
- `CFT`: Schedule `null`, `Taxes (Pass-Through)` / `Occupancy Taxes` / `State/Tourism Tax`, GL `2100`, `confidence: HIGH`, `review_status: reviewed` (California Tourism Assessment)
- `S4CC:MASTER`: Schedule `null`, `Settlements` / `Credit Card` / `MasterCard`, GL `1100`, `confidence: HIGH`, `review_status: reviewed`
- `S4CC:VISA`: Schedule `null`, `Settlements` / `Credit Card` / `Visa`, GL `1100`, `confidence: HIGH`, `review_status: reviewed`
- `S4CC:AMEX`: Schedule `null`, `Settlements` / `Credit Card` / `American Express`, GL `1100`, `confidence: HIGH`, `review_status: reviewed`
- `S4CC:DISCOVER`: Schedule `null`, `Settlements` / `Credit Card` / `Discover`, GL `1100`, `confidence: HIGH`, `review_status: reviewed`
- `S4CC`: Schedule `null`, `Settlements` / `Credit Card` / `Credit Card`, GL `1100`, `confidence: MEDIUM`, `review_status: reviewed` (fallback for other card brands)
- `AAP`: Schedule `null`, `Settlements` / `OTA / ACH` / `Airbnb ACH`, GL `1100`, `confidence: HIGH`, `review_status: reviewed`
- `CHCK`: Schedule `null`, `Settlements` / `Check` / `Check`, GL `1100`, `confidence: HIGH`, `review_status: reviewed`
- `LDB`: Schedule `null`, `Settlements` / `Direct Bill` / `City Ledger`, GL `1200`, `confidence: HIGH`, `review_status: reviewed`

*(Note: verify `mapping/gl_accounts_usali.yaml` has GL codes `4000`, `2100`, `1100`, `1200` — they already exist because existing `hotelkey.yaml` rows use those exact four codes!)*

---

## 4. Property PMS Switch & Detection Aliases

### 4.1 Backend (`src/usali/property_config_api.py`)
1. Extend `ConfigResponse` (`GET /api/properties/{property_id}/config`):
   - Add `name: str`, `pms_source: str`, `detection_aliases: list[str]`.
2. Add `PATCH /api/properties/{property_id}` (`require_property_creator` = `require_grants(ORG_ADMIN)`):
   - Request body `UpdatePropertyRequest` (`ConfigDict(extra="forbid")`):
     - `pms_source: str | None = None` (validated against `detect.supported_pms_sources()`, uppercased)
     - `detection_aliases: list[str] | None = None` (each stripped, non-empty, `<= 200` chars, max 20 aliases, deduplicated case-insensitively)
   - Behavior:
     - Look up `Property` (404 if missing).
     - If `body.pms_source` is given and differs from `prop.pms_source`:
       - Check whether ANY promoted fact (`UsaliFinancialFact`, `UsaliStatisticFact`, `UsaliSegmentFact`, `UsaliLedgerBalanceFact`) exists for `property_id` with `pms_source != new_pms`. If any exists → raise `HTTPException(409, detail=...)`.
       - Update `prop.pms_source = new_pms` and update `PropertyDetectionAlias.pms_source = new_pms` for all existing aliases of this property.
     - If `body.detection_aliases` is given:
       - Require at least 1 alias (`422` if empty).
       - Delete existing `PropertyDetectionAlias` rows for this property, call **`session.flush()`** (avoiding `UniqueConstraint("property_id", "pms_source", "match_phrase")` `IntegrityError` if SQLAlchemy inserts before deletes), then insert the normalized alias list via ORM `session.add` (so `tenancy._stamp_wall` stamps `org_id` automatically) with `pms_source = prop.pms_source`.
     - Emit `AuditEvent(action="property_updated", resource_type="property", resource_id=property_id)`.
     - Return `UpdatePropertyResponse(property_id, name, pms_source, detection_aliases)`.
   - Support-access posture: aligns with `POST /api/properties` (`read_only` support sessions are blocked by `auth.py` mutation enforcement; `read_write` support sessions are permitted, matching `tests/test_support_access.py:353-358`).

### 4.2 Frontend (`frontend/src/pages/PropertyConfigPage.tsx`, `frontend/src/api/types.ts`, `frontend/src/api/client.ts`)
- Extend `PropertyConfig` type with `name?: string`, `pms_source?: string`, `detection_aliases?: string[]`.
- Add `updateProperty(propertyId, body)` (`PATCH /api/properties/${propertyId}`) in `frontend/src/api/client.ts`.
- Add a clean **`PmsAndDetectionSection`** card at the top of `PropertyConfigPage.tsx`:
  - Shows current PMS source (`OPERA`, `AUTOCLERK`, `CHOICEADVANTAGE`, `HOTELKEY`) and detection aliases (e.g. property name + PMS code like `52088`).
  - Editable by `org_admin` (`canAddProperty`), read-only display for other roles.
  - Inline Save button with conditional success feedback (only rendered after save so idle views don't collide with `PropertyConfigPage.test.tsx`'s singular `getByRole('status')` assertion) and 409 error feedback; invalidates `['property-config', property]` and `['properties']`.

---

## 5. Verification & Rollout Plan
1. **Unit & dry-run tests:**
   - `tests/adaptors/test_hotelkey_xlsx.py`: tests for `"Totals"` in col B (populated and empty-section), `parse_all_transactions` (foots exact penny, PII stripped, `S4CC:MASTER`/`S4CC:VISA` brand qualification, refuses mismatch), `parse_adjustment_activity` (foots exact penny, empty sections, refuses mismatch).
   - Dry-run read-only verification against BOTH real Best Western files in `/Users/csharpl/Desktop/samples` (never committing customer files!).
2. **End-to-end backend tests (`tests/test_hotelkey_end_to_end.py` + `tests/test_property_config_api.py` + `tests/test_retention.py`):**
   - Preserve ALL existing `test_hotelkey_end_to_end.py` tests 100% green (`hotel_statistics`/`settlement`/`all_payments` still never promote!).
   - Add end-to-end test: `all_transactions` ingests → promotes `UsaliFinancialFact` → posts balanced `JournalEntry` in GL → `/api/sos` returns real Operating Statement (with `source_notice=None`) → `adjustment_activity` ingests cleanly with 0 duplicate financial rows → re-ingest is idempotent → works through `/api/intake/email` and `/api/inbox/{id}/reprocess`!
   - Add `PATCH /api/properties/{property_id}` tests: `org_admin` switches `AUTOCLERK` → `HOTELKEY` + adds `"52088"` alias; non-admin gets `403`; property with existing facts from another PMS gets `409`; `AuditEvent` recorded.
3. **Frontend tests (`PropertyConfigPage.test.tsx`):**
   - Test rendering and saving PMS source + detection aliases, plus read-only view for non-admins.
4. **PROD Deploy:**
   - Commit, push, run `Deploy prod` (runs `usali seed-base` to upsert the new `mapping/hotelkey.yaml` rows automatically!).
   - User switches Best Western from `AUTOCLERK` → `HOTELKEY` (and adds alias `52088`) on `/property-config`, then clicks **Reprocess** on `all-transactions.xlsx` and `adjustment-activity.xlsx` in `/inbox`!
