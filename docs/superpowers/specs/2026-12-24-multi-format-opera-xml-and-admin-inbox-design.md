# Design Spec: Multi-Format Vendor Ingestion (OPERA XML) & Admin Night-Audit Inbox

- **Date:** 2026-12-24
- **Status:** Approved (Spec Review Passed)
- **Authors:** Open Hospitality Team (dogfooded with Holiday Inn Express Silicon Valley & Best Western pilot)

---

## 1. Goals & Scope

### Problem Statement
Real-world dogfooding with a live Holiday Inn (legacy Oracle OPERA) and Best Western (AutoClerk) surfaced two blocking gaps before widening the pilot to additional hotel owners:

1. **Legacy OPERA emits XML as well as PDF.** Three daily Oracle Reports 12.2 XML exports—`<TRIAL_BALANCE>`, `<MANAGER_REPORT>`, and `<STAT_DMY_SEG>`—arrive cleanly via scheduled email, yet `usali.adaptors.magic` currently only accepts `%PDF-` and `PK\x03\x04` (XLSX). XML attachments are dropped before ingestion, and future OPERA Cloud migrations will also need a direct API transport slot.
2. **Org admins lack visibility into received files and failures.** Today, `email_intake_event` stores only redacted metadata per property on `/property-config` and drops non-PDF/XLSX attachments and raw bytes. When a PMS sends an unexpected file, a new format, or a report that fails validation/parsing, an `org_admin` cannot inspect what arrived safely, see why it failed, override an inferred business date, or trigger a 1-click reprocess.

### In Scope
1. **Multi-format per vendor architecture** (`(pms_source, format, report_type)` registry) + **OPERA XML adaptors** for `<TRIAL_BALANCE>`, `<MANAGER_REPORT>`, and `<STAT_DMY_SEG>` with full parity through staging, `/coverage` mapping, GL posting, SOS, and AI Copilot.
2. **Smart business-date resolution** for dateless Oracle Reports XMLs (`Subject` date → same-run `trial_balance` `TRX_DATE` → `email Date - 1 day` in property timezone) with transparent `date_source` badges and 1-click admin date override.
3. **First-class `inbox_item` archive + 90-day CMEK GCS storage** covering every emailed attachment (all formats, including unsupported/unknown) and every manual `/night-audit` upload across all properties in an org.
4. **Conservative magic-byte Safe Preview API & 1-click Reprocess** (`org_admin` only), applying `mask_pans()` redaction before returning any content and refusing raw HTML/JS/PDF embeds or unknown binaries.
5. **Email-inbox-style Admin UI (`/inbox`)** with org-wide filter bar (property, status, format, channel), split-pane message list + detail/preview pane, attention badge in sidebar, and 1-click Reprocess / Date Override controls.
6. **Roadmap additions (`.github/roadmap.yml`)** for two follow-on features:
   - Searchable Night-Audit Inbox
   - Missing-File Alerts

### Non-Goals (Explicitly Deferred)
- Live OPERA Cloud OHIP REST polling implementation (we only reserve the clean `api` transport boundary in the format registry).
- Full-text Inbox search and scheduled Missing-File Alert jobs (tracked on `.github/roadmap.yml` as follow-ons).
- `property_gm` access to `/inbox` (explicitly scoped to `org_admin` for this release).
- Non-AutoClerk Best Western formats (pilot Best Western runs AutoClerk PDFs, already supported and ready to validate once forwarded into `/inbox`).

---

## 2. Architecture Overview

### 2.1 Transport × Format × Canonical Domain Separation

```
Transports                  Archive & Safety Gate                Format-Aware Parsers             Canonical Pipeline
──────────                  ─────────────────────                ────────────────────             ──────────────────
POST /api/intake/email ──┐                                  ┌──► opera / pdf  (existing)   ──┐
                         ├──► InboxStore (CMEK GCS, 90d)    ├──► opera / xml  (NEW: 3x)    ──┼──► StagedRecord
POST /night-audit/upload ┤    + inbox_item (FORCE-RLS)      ├──► autoclerk / pdf           ──┤    LedgerRecord
                         │    + magic.sniff_format(bytes)   ├──► choiceadvantage / pdf     ──┤    StatisticRecord
POST /api/inbox/{id}/ ───┘    + XXE / size / PAN gates      ├──► hotelkey / pdf + xlsx     ──┘    SegmentRecord
     reprocess                                              └──► (future) opera / api                  │
                                                                                                       ▼
                                                                                     stage -> transform -> GL -> SOS
```

Every downstream module (`stage.py`, `ledger_stage.py`, `stats_stage.py`, `segment_stage.py`, `transform.py`, `gl_posting.py`, `reporting.py`, `ai_api.py`) stays **100% format-agnostic** because every XML parser produces the exact same canonical dataclasses (`StagedRecord`, `LedgerRecord`, `StatisticRecord`, `SegmentRecord`) as its PDF sibling.

---

## 3. Multi-Format Vendor Registry & OPERA XML Adaptors

### 3.1 Conservative Magic-Byte Sniffer (`src/usali/adaptors/magic.py`)
`magic.py` remains a zero-dependency leaf module (preserving `tests/test_intake.py::test_intake_imports_no_parser`).

- `DetectedFormat = Literal["pdf", "xlsx", "xml", "text", "unknown"]`
- `sniff_format(data: bytes) -> DetectedFormat`:
  1. `data.startswith(b"%PDF-")` → `"pdf"`
  2. `data.startswith(b"PK\x03\x04")` → `"xlsx"`
  3. Strip optional UTF-8 BOM (`\xef\xbb\xbf`) and leading ASCII whitespace (bounded to first 4 KB); if it starts with `b"<?xml"` or `b"<"` followed by an ASCII letter (and NOT an HTML/script prefix like `<!DOCTYPE html`, `<html`, `<script`, `<svg` — those classify as `"text"` or `"unknown"`, never executable XML report) AND passes well-formed non-HTML XML header check → `"xml"`.
  4. Else if sample of first 8 KB contains no NUL bytes (`\x00`) and decodes cleanly as UTF-8 with ≥95% printable/whitespace characters → `"text"`.
  5. Otherwise → `"unknown"`.
- Helper predicates `is_pdf(data)`, `is_xlsx(data)`, `is_xml(data)` stay exported; `ACCEPTED_FORMATS` expands to `"PDF, XLSX, or XML"`.
- **XML XXE/DTD Refusal (`src/usali/adaptors/xml_safe.py`):**
  - Reject UTF-16/UTF-32 BOMs (`\xff\xfe`, `\xfe\xff`, `\x00\x00\xfe\xff`, `\xff\xfe\x00\x00`) and enforce a hard raw byte limit (`_MAX_UPLOAD_BYTES = 25 MB`).
  - Parse via Python's stdlib `xml.parsers.expat` (`xml.etree.ElementTree.XMLParser`) with `StartDoctypeDeclHandler`, `EntityDeclHandler`, `UnparsedEntityDeclHandler`, and `ExternalEntityRefHandler` all raising `UnsafeXmlError` — immune to encoding/UTF-16 tricks and zero external dependencies.
  - Also enforce a maximum element count guard (`500_000`) to prevent resource exhaustion.

### 3.2 Vendor Format Registry (`src/usali/adaptors/registry.py`)
Single source of truth mapping `(pms_source, format)` capabilities:

| `pms_source` | `format` | Supported `report_type` values | Detection mechanism |
| --- | --- | --- | --- |
| `OPERA` | `pdf` | `trial_balance`, `manager_flash`, `market_stats` | Header phrase signatures (`detect.py`) |
| `OPERA` | `xml` | `trial_balance`, `manager_flash`, `market_stats` | XML root element (`<TRIAL_BALANCE>`, `<MANAGER_REPORT>`, `<STAT_DMY_SEG>`) |
| `OPERA` | `api` | *(reserved for OHIP)* | *(future transport)* |
| `AUTOCLERK` | `pdf` | `transaction_summary`, `manager_report`, `rate_plan` | Header phrase signatures |
| `CHOICEADVANTAGE` | `pdf` | `hotel_journal`, `hotel_statistics` | Header phrase + banner anchor |
| `HOTELKEY` | `pdf`, `xlsx` | `hotel_statistics`, `settlement`, `all_payments`, `ar_aging` | Header phrase + run-date stamp |

`detect_xml_report(root: ET.Element) -> tuple[str, str] | None`:
- `<TRIAL_BALANCE>` → `("OPERA", "trial_balance")`
- `<MANAGER_REPORT>` → `("OPERA", "manager_flash")`
- `<STAT_DMY_SEG>` → `("OPERA", "market_stats")`
- Anything else → `None` (classified in Inbox as `unsupported`, never silently guessed).

### 3.3 Native OPERA XML Parsers

1. **`src/usali/adaptors/opera_trial_balance_xml.py`** (`<TRIAL_BALANCE>`):
   - **Business date:** Read `<TRX_DATE>` (`DD-MON-YY`, e.g. `23-DEC-26`) from the first `<G_TRX_CODE>` carrying a non-empty `<TRX_DATE>` (verify all rows agree; raise `ValueError` if missing).
   - **Transactions (`parse_trial_balance_xml`):** Walk `<LIST_G_TRX_TYPE>/<G_TRX_TYPE>` → map `TRX_TYPE` (`REVENUE`, `NON REVENUE`, `PAYMENT`, `INTERNAL`) to `section` (`Revenue`, `Non Revenue`, `Payment`, `Internal`). For each `<G_TRX_CODE>`, extract `TRX_CODE`, `DESCRIPTION`, and `TB_AMOUNT` (`Decimal`, exact — no float conversion!) into `StagedRecord(property_id=..., pms_source="OPERA", report_type="trial_balance", business_date=..., pms_trx_code=..., pms_trx_desc=..., raw_amount=..., section=...)`.
   - **Ledgers (`parse_trial_balance_ledgers_xml`):** Emit `LedgerRecord` rows using the exact labels expected by `mapping/ledgers.yaml`:
     - `CS_TB_AMOUNT_REP` → `"Grand Total"`
     - `CF_GUEST_LED_REP` → `"Guest Ledger / Balance Today"`
     - `CF_AR_LED_REP` → `"AR Ledger / Balance Today"`
     - `CF_DEPOSIT_LED_REP` → `"Deposit Ledger / Balance Today"`
     - `CF_PACKAGE_LED_REP` → `"Package Ledger / Balance Today"`
     - `CF_HOTEL_LEDGER_TODAY` → `"Hotel Balance"`
     - Plus A/R movement totals from `<TRIAL_BALANCE>` (`CS_AR_LED_DEBIT_REP` → `"AR Ledger / Charges and Transfers"`, `CS_AR_LED_CREDIT_REP` → `"AR Ledger / Payments"`) so `night_audit.py`'s `ar_rollforward` check validates cleanly on OPERA XMLs.

2. **`src/usali/adaptors/opera_manager_report_xml.py`** (`<MANAGER_REPORT>`):
   - **Resort code helper:** `extract_resort_code(root) -> str | None` reads `<RESORT>` (e.g. `SJCES`).
   - **Statistics (`parse_manager_report_xml`):** Walk `<G_LAST_YEAR_01>` (where `<LAST_YEAR_01>` = `"0"` → `is_prior_year=False`, `"1"` → `is_prior_year=True`) → `<G_MASTER_VALUE>` (`<DESCRIPTION>`, fallback `<SUB_GRP_1>`) → `<G_HEADING_1_ORDER>` (`<HEADING_2>` in `{"DAY", "MONTH", "YEAR"}`) → `<G_SUM_AMOUNT>/<FORMATTED_AMOUNT>` (falling back to `<SUM_AMOUNT>`, parsed as `Decimal`). Emits `StatisticRecord(property_id=..., pms_source="OPERA", report_type="manager_flash", business_date=..., metric_label=..., period_label=..., is_prior_year=..., value=...)`.
   - Note: preserves exact `metric_label` strings (e.g. `"% Rooms Occupied"`, `"ADR"`, `"Rooms Occupied"`, `"Total Revenue"`, `"Room Revenue"`, `"Total Rooms in Hotel"`, `"Available Rooms minus OOO Rooms"`, `"Revenue per Available Room minus OOO"`) so existing **`mapping/statistics.yaml`** metric mappings match without remapping!

3. **`src/usali/adaptors/opera_market_stats_xml.py`** (`<STAT_DMY_SEG>`):
   - **Segments (`parse_market_stats_xml`):** Walk `<G_GRP1>/<LIST_G_GRP2>/<G_GRP2>`. Derive `segment_code` from `<GRP2_CODE>` (if `{NULL}` or blank, fall back to `<PARENT_MARKET_CODE>`) and `segment_desc` from `<DESCRIPTION>` (fallback `<SUB_GRP_CODE_DESC>` / `<MARKET_GROUP_DESCRIPTION>`). Emit `SegmentRecord` for each `(measure, period)` combination:
     - `ROOMS`: `ROOMS_DAY` (`DAY`), `ROOMS_MTD` (`MONTH`), `ROOMS_YTD` (`YEAR`)
     - `ROOM_REVENUE`: `ROOM_REV_DAY`, `ROOM_REV_MTD`, `ROOM_REV_YTD`
     - `ADR`: `ADR_DAY`, `ADR_MTD`, `ADR_YTD`
     - `OCC_PCT`: `PER_OCC_DAY`, `PER_OCC_MTD`, `PER_OCC_YTD`
     - `PERSONS`: `GUEST_DAY`, `GUEST_MTD`, `GUEST_YTD`
   - Also emit grand total rows (`segment_code="TOTAL"`) from root summary elements (`S_DAY_ROOMS`, `S_MONTH_RMS`, `S_YEAR_RMS`, `S_DAY_CREV`, `S_MONTH_CREV`, `S_YEAR_CREV`, `S_DAY_ARR`, `S_MONTH_ARR`, `S_YEAR_ARR`, `S_DAY_PERSONS`, `S_MONTH_PRS`, `S_YEAR_PRS`).

### 3.4 Property Identity & Smart Business-Date Resolution
- **Property Identity:**
  - Because `<TRIAL_BALANCE>` and `<STAT_DMY_SEG>` XMLs contain no `<RESORT>` or property-name element, email intake (`<token>@intake.mandati.ai`) and manual upload (`/night-audit`) supply `target_property_id` authoritatively.
  - When an XML DOES contain `<RESORT>` (e.g. `<MANAGER_REPORT>` with `SJCES`), cross-check it: if the property's `property_id` or any `PropertyDetectionAlias` for the org matches a **different** property's alias/code, reject as `wrong_property`; otherwise accept for `target_property_id` (and optionally record the observed `<RESORT>` code in preview metadata).
- **Smart Business-Date Resolution (`resolve_xml_business_date`):**
  1. **Embedded report date (`date_source = "report_body"`):** `<TRIAL_BALANCE>` `<TRX_DATE>`.
  2. **Same-email sibling anchoring (`date_source = "paired_trial_balance"`):** When an email contains multiple attachments, sort `trial_balance` attachments FIRST so its `TRX_DATE` is immediately available to sibling XMLs in the same message.
  3. **Email Subject date (`date_source = "email_subject"`):** Parse explicit date patterns (`YYYY-MM-DD`, `MM/DD/YYYY`, `MM-DD-YY`, `DD-MON-YY`, `DD-MON-YYYY`) from the email's `Subject` header.
  4. **Same-run paired trial balance (`date_source = "paired_trial_balance"`):** Query the latest `inbox_item` for the same `(org_id, property_id)` with `report_type = "trial_balance"` and `received_at` within ±2 hours of the current message's `received_at` (covers OPERA sending 3 separate emails within 60–90 seconds, as observed at 7:00–7:01 AM!).
  5. **Fallback (`date_source = "email_date_inferred"`):** Convert the email's RFC-2822 `Date` header (or `received_at` UTC if missing) to the property's timezone (default `America/Los_Angeles` / property config) and subtract 1 calendar day (`night_audit_date = local_date - 1 day`).
  6. **Manual upload (`POST /api/properties/{id}/night-audit/upload`):** Keeps the existing strict check refusing any file whose resolved `business_date != NightAuditState.current_business_date`. For dateless OPERA XMLs (`manager_flash` / `market_stats`), the property's `current_business_date` is used directly (`date_source = "night_audit_state"`). `_DATE_FNS` in `night_audit_api.py` stays aligned with `REQUIRED_REPORTS`, dispatching XML vs PDF by magic bytes.
  - Every `inbox_item` stores both `business_date` and `date_source`, so the Admin Inbox clearly badges inferred dates and offers 1-click **Override Date & Reprocess** for un-ingested/needs-review items.

### 3.5 Pipeline & Retention Integration (`validation`, `ingestion`, `retention`)
- **`validate_for_property(session, data, *, property_id, pms_source)`:** Dispatches on `magic.sniff_format(data)`:
  - `pdf` / `xlsx`: unchanged existing word-based signature & alias check.
  - `xml`: safe-parses XML via `xml_safe.parse_xml_bytes(data)`, resolves `(pms_source, report_type)` via `registry.detect_xml_report(root)`, verifies `pms_source` matches the target property's PMS (else `not_a_night_audit_report`), and cross-checks `<RESORT>` if present against other org properties' aliases/codes (else `wrong_property`).
- **`process_document_bytes(session, data, filename, *, processed_dir, failed_dir, target_property_id=None, business_date_override=None)`:**
  - Dispatches `xml` through a parallel XML handler table keyed by `(pms_source, report_type)` that runs the exact same `IngestBatch` lifecycle, `stage_*` / `promote_*` / `transform` / `gl_posting` steps, and writes a PAN-redacted retained artifact (`RetainedSection` built from deterministic synthetic summary lines for the XML report) so `daily_reports` and `retention` invariants remain unbroken.
  - `POST /ingest` (`server.py`) also accepts XML magic bytes when `<RESORT>` or an explicit property parameter resolves the property (keeping PDF/XLSX behavior unchanged).

---

## 4. Data Model & 90-Day CMEK GCS Archive

### 4.1 `inbox_item` Table (FORCE-RLS)
New Alembic migration (`y1a0inbox_inbox_item.py`, down-revision `x1a0billing`), granting `SELECT, INSERT, UPDATE, DELETE` + sequence `USAGE, SELECT` to `APP_DB_ROLE` and updating CI migration pins (`tests/test_l1_org_wall_migration.py` index `"ix_inbox_item_org_id"` and `tests/test_l2_rls_wall.py` `_STACKED_ORG_WALL["y1a0inbox"]`):

- `item_id`: `BigInteger` PK (autoincrement)
- `org_id`: `Integer` NOT NULL (`OrgScoped`, FORCE-RLS policy matching `w1a0support`/`x1a0billing`)
- `property_id`: `String(50)` nullable FK → `property.property_id` (composite `(org_id, property_id)` FK matching `EmailIntakeEvent.property_id`)
- `email_event_id`: `BigInteger` nullable FK → `email_intake_event.event_id` (populated/linked right after `intake_api._record()` inserts the `EmailIntakeEvent` row)
- `channel`: `String(16)` NOT NULL — CHECK IN `('email', 'upload')`
- `filename`: `String(255)` NOT NULL (PAN-masked via `_safe_name`)
- `detected_format`: `String(16)` NOT NULL — CHECK IN `('pdf', 'xlsx', 'xml', 'text', 'unknown')`
- `declared_content_type`: `String(128)` nullable
- `byte_size`: `Integer` NOT NULL
- `sha256`: `String(64)` NOT NULL
- `gcs_object_key`: `String(512)` nullable (`inbox/org-{org_id}/{YYYY}/{MM}/{item_id}-{sha256[:12]}`)
- `sender`: `String(320)` nullable (PAN-masked, email channel only)
- `subject`: `String(500)` nullable (PAN-masked, email channel only)
- `status`: `String(32)` NOT NULL — CHECK IN `('processed', 'failed', 'unsupported', 'duplicate', 'wrong_property', 'needs_review')`
- `pms_source`: `String(32)` nullable
- `report_type`: `String(64)` nullable
- `business_date`: `Date` nullable
- `date_source`: `String(32)` nullable — CHECK IN `('report_body', 'email_subject', 'paired_trial_balance', 'email_date_inferred', 'night_audit_state', 'manual_override')`
- `batch_id`: `BigInteger` nullable FK → `ingest_batch.batch_id`
- `error_message`: `String(500)` nullable (PAN-masked)
- `received_at`: `DateTime(timezone=True)` NOT NULL (server default `now()`)
- `reprocessed_at`: `DateTime(timezone=True)` nullable
- `expires_at`: `DateTime(timezone=True)` NOT NULL (`received_at + 90 days`)
- Indexes: `ix_inbox_item_org_id` (`org_id`), `(org_id, received_at DESC)`, `(org_id, property_id, received_at DESC)`, `(org_id, status, received_at DESC)`, `(org_id, sha256)`.

### 4.2 `InboxStore` (90-Day CMEK GCS Archive)
New module `src/usali/inbox_store.py` mirroring `PhotoStore` (without reusing `photo_store.org_from_key()`):
- Protocol `InboxStore` with `put(key: str, data: bytes) -> None`, `get(key: str) -> bytes`, `delete(key: str) -> None`, plus domain exception `InboxBlobNotFound`.
- **Per-org key derivation:** Parse `org_id` strictly from `inbox/org-{org_id}/...` (refusing malformed keys — never falling back to org 1) and derive a per-org AES-GCM key via HKDF with a dedicated domain label `b"usali-inbox-blob-key-v1"` salted with `org_id`.
- Implementations:
  - `GCSInboxStore`: writes encrypted ciphertext to the existing CMEK-encrypted bucket (`USALI_PHOTO_STORE_GCS_BUCKET`) under `inbox/org-{org_id}/...` (double-layer CMEK + app-side AES-GCM) and translates `google.api_core.exceptions.NotFound` to `InboxBlobNotFound`.
  - `LocalInboxStore`: encrypted local directory fallback stored in a dedicated `settings.inbox_store_dir` (separate from `settings.inbox_dir` so ingestion boundary tests remain untouched).
  - `InMemoryInboxStore`: test double.
- **90-Day Lifecycle:** Configure a GCS bucket lifecycle rule (`Action: Delete`, `Age: 90 days`, `MatchesPrefix: ["inbox/"]`) on `mandati-prod-261221-usali-prod-photos` (and in `bootstrap.sh` for future PROD environments). If an admin previews an expired item (>90 days), `InboxStore.get` raises `InboxBlobNotFound` and the preview API returns a clean `"File expired past 90-day archive retention"` response while keeping the `inbox_item` metadata row intact.

### 4.3 Attachment Capture on Both Channels
- **Email Intake (`POST /api/intake/email`):**
  - Keep existing `intake.attachments_of()` scoped to supported report formats (`pdf`, `xlsx`, `xml`) and parser-free so existing `tests/test_intake.py` contracts stay intact.
  - Add a separate helper `intake.inbox_attachments_of(raw, *, limit)` for Admin Inbox capture that collects real MIME attachments of ANY format (up to `_MAX_ATTACHMENTS = 10` and `_MAX_ATTACHMENT_BYTES = 25 MB`), explicitly excluding:
    - Inline email body parts (`text/plain` / `text/html` without a filename and where `Content-Disposition != "attachment"`), preserving `no_attachment` behavior for plain emails; and
    - Small inline signature images (`image/*` with `Content-Disposition: inline` and `< 10 KB`).
  - Every captured attachment is archived to `InboxStore` and gets an `inbox_item` row (with `email_event_id` linked once `_record()` commits `EmailIntakeEvent`).
  - Supported formats (`pdf`, `xlsx`, `xml`) run through validation + ingestion and record their status on both `inbox_item` and `EmailIntakeEvent`.
  - Unsupported formats (`text`, `unknown`, or XML with an unrecognized root tag) are archived in `InboxStore` with `inbox_item.status = "unsupported"` and a clear `error_message`; on `EmailIntakeEvent` (whose 10-value closed CHECK constraint stays unchanged!), they map cleanly to `AttachmentOutcome = "not_a_night_audit_report"`.
  - Keep `POST /api/intake/email` returning HTTP `200` for all handled outcomes so Cloudflare Worker does NOT forward processed or safely-archived-as-unsupported mail to the fallback mailbox!
- **Manual Upload (`POST /api/properties/{id}/night-audit/upload`):**
  - Accept XML in addition to PDF/XLSX.
  - Record an `inbox_item` (`channel = "upload"`) + CMEK blob for both successful and failed uploads so manual uploads appear right alongside emailed files in `/inbox`.

---

## 5. Admin Inbox API & Conservative Safe Preview (`src/usali/inbox_api.py`)

All routes live under `/api/inbox`, gated by `require_grants(ORG_ADMIN)` + org RLS. Support access grants (`X-Support-Grant`) may read list/detail/preview; add `/api/inbox/` mutations (`POST`) to `_is_support_blocked_surface()` in `src/usali/auth.py` so support grants are permanently read-only on `/api/inbox`.

| Method & Path | Purpose |
| --- | --- |
| `GET /api/inbox` | Paginated list of `inbox_item` rows across the org (`property_id`, `status`, `channel`, `format`, `limit=50`, `offset=0`), plus status summary counts (`all`, `needs_attention`, `processed`, `duplicate`). |
| `GET /api/inbox/{item_id}` | Single item metadata + linked batch summary (staged/mapped/unmapped line counts if `batch_id` is set). |
| `GET /api/inbox/{item_id}/preview` | Conservative magic-byte safe preview (details below). |
| `POST /api/inbox/{item_id}/reprocess` | Re-run ingestion from archived CMEK bytes with optional `{ business_date?: YYYY-MM-DD, property_id?: str }`. Bypasses `file_hash` dedup for un-ingested items (`failed`, `unsupported`, `wrong_property`, `needs_review`, `duplicate`). Refuses (`409`) reprocessing an already-`processed` item with a different `business_date` or `property_id` so previously promoted facts/GL entries on the original date are never silently orphaned. Writes `AuditEvent(action="inbox_reprocess")`. |

### Conservative Safe Preview Rules (`GET /api/inbox/{item_id}/preview`)
1. Fetch raw bytes from `InboxStore` using the item's `gcs_object_key` (verify key prefix starts with `f"inbox/org-{org_id}/"` as defense-in-depth).
2. Re-run `magic.sniff_format(raw_bytes)` — **never trust `filename` or `declared_content_type`**.
3. Apply `mask_pans()` to **every single text output** before returning JSON.
4. Response schema:
   ```json
   {
     "item_id": 42,
     "detected_format": "xml | pdf | xlsx | text | unknown",
     "renderable": true,
     "truncated": false,
     "byte_size": 28412,
     "magic_hex": "3c3f786d6c2076657273696f6e3d22312e",
     "summary": {
       "root_tag": "TRIAL_BALANCE",
       "resort_code": null,
       "detected_pms": "OPERA",
       "detected_report_type": "trial_balance",
       "detected_date": "2026-12-23",
       "page_count": null,
       "sheet_names": null,
       "row_count": 17
     },
     "text_preview": "<?xml version=\"1.0\" ... (pretty-printed, <= 200 KB) ...>",
     "table_preview": null,
     "refusal_reason": null
   }
   ```
5. **Per-format safety rules:**
   - **`xml`**: Reject DTD/XXE (`UnsafeXmlError` → `renderable=false`, `refusal_reason="XML contains disallowed DOCTYPE/ENTITY declarations"`). Otherwise parse with `ET.fromstring`, indent safely (`ET.indent`), PAN-mask, cap at `200 KB`, and populate `summary` (`root_tag`, `resort_code`, `detected_pms`, `detected_report_type`, `detected_date`).
   - **`pdf`**: Extract words/text via existing `pdfminer` reader (never serve raw PDF bytes or embed PDF viewer), group lines cleanly, PAN-mask, cap at `200 KB`, include `page_count`.
   - **`text`**: Decode UTF-8 (`errors="replace"`), PAN-mask, cap at `200 KB`.
   - **`xlsx`**: Read sheet names + first 50 rows of first sheet via `openpyxl(read_only=True, data_only=True)`, PAN-mask every cell string, return in `table_preview`.
   - **`unknown`** (or missing/expired blob): `renderable=false`, `text_preview=null`, `refusal_reason="Preview disabled for unrecognized binary format (magic bytes do not match PDF, XML, XLSX, or plain text)"` (or `"File expired past 90-day archive retention"`).
6. **Frontend XSS guarantee:** Preview text is rendered strictly inside React text nodes (`<pre><code>{preview.text_preview}</code></pre>`) — zero `dangerouslySetInnerHTML`, zero `<iframe>`, zero `<embed>`, zero raw file execution.

---

## 6. Admin Night-Audit Inbox UI (`frontend/src/pages/InboxPage.tsx`)

- **Navigation:** New top-level sidebar link **Inbox** (`/inbox`) visible to `org_admin` (hidden for non-admins), showing a subtle amber/red count badge whenever `needs_attention > 0`.
- **Two-Pane Email-Inbox Layout:**
  - **Filter Header:**
    - Status tabs: **Needs attention** (`failed`, `unsupported`, `wrong_property`, `needs_review`), **All**, **Processed**, **Duplicates**.
    - Dropdown filters: **Property** (`All properties` + each hotel), **Format** (`All`, `XML`, `PDF`, `XLSX`, `Other`), **Channel** (`All`, `Email`, `Upload`).
  - **Left Pane (scrollable message/file list):**
    - Each row shows: channel icon (mail / upload), filename, property chip, format badge (`XML` / `PDF`), status pill, sender/subject line (when emailed), business date, and relative received timestamp.
    - Clicking a row selects it into the right pane and loads `/api/inbox/{id}` + `/api/inbox/{id}/preview`.
  - **Right Pane (detail + safe preview):**
    - **Metadata header:** filename, property, detected format (from magic bytes), byte size, SHA-256 prefix, channel + masked sender/subject, business date + date-source pill (e.g., `From report`, `Paired with Trial Balance`, `Inferred (-1d)` — amber tooltip encouraging quick check if inferred).
    - **Status / Error callout:** If `failed` / `unsupported` / `wrong_property`, prominent amber/red card explaining exactly why and what to do next. If `processed`, green card with staged/mapped/unmapped summary + deep links to **`/coverage`** (when unmapped codes > 0) and **`/night-audit`**.
    - **Action bar:**
      - **Reprocess** button (re-runs ingestion on stored bytes).
      - Inline **Business date** input + **Reprocess with date** button (for overriding inferred/missing dates).
      - **Property reassign** dropdown (useful when an admin wants to move a `wrong_property` item and reprocess).
    - **Safe Preview card:**
      - Summary chips (root tag, detected report type, `<RESORT>`, page/sheet/row count).
      - Read-only monospace `<pre>` (with copy-safe view + truncation notice if >200 KB), structured table for XLSX, or conservative lock card with magic hex prefix for unrecognized binaries.

---

## 7. Roadmap Follow-Ons (`.github/roadmap.yml`)

Add two planned items linked to the Night-Audit Inbox track (continuing after `OH-32`, never reusing IDs):
1. **`OH-33` — Searchable Night-Audit Inbox:** Full-text / metadata search across `inbox_item` (filename, sender, subject, report type, date, error text, and XML/PDF extracted summary).
2. **`OH-34` — Missing-File Alerts:** Per-property expected nightly report checklist + cutoff time (e.g., 8:00 AM local) + automated Postmark email alert to `org_admin` when an expected file has not landed.

---

## 8. Testing & Rollout Plan

1. **Backend tests (`pytest` against real Postgres + RLS):**
   - `tests/test_opera_xml.py`: unit + full pipeline (`stage → transform → GL → SOS`) tests for `<TRIAL_BALANCE>`, `<MANAGER_REPORT>`, `<STAT_DMY_SEG>` using anonymized fixtures matching Mehir's exact Oracle Reports 12.2 XML structure, plus XXE/DTD refusal tests.
   - `tests/test_inbox_api.py`: `inbox_item` creation on email & manual upload, smart date resolution (all 5 precedence levels, including same-email and ±2h sibling trial-balance pairing), conservative magic-byte preview across all 5 formats + spoofed-extension attacks + PAN masking, 1-click Reprocess & date override, `org_admin`-only RBAC, support-grant read-only enforcement, and FORCE-RLS cross-org isolation.
2. **Frontend tests (`vitest`):**
   - `frontend/src/pages/InboxPage.test.tsx`: split-pane rendering, property/status/format filtering, safe preview rendering (XML/PDF/XLSX/unknown refusal), date-override Reprocess mutation, and sidebar badge / `org_admin` route guard.
3. **PROD Deployment:**
   - Apply 90-day GCS lifecycle rule on `inbox/` prefix in `mandati-prod-261221-usali-prod-photos` (and update `scripts/cloud/bootstrap.sh`).
   - Deploy via `Deploy prod` (runs `alembic upgrade head` for `y1a0inbox` + deploys updated `usali-app`).
   - Verify by forwarding Mehir's 3 real OPERA XML emails to Holiday Inn's `@intake.mandati.ai` address and confirming all 3 land in `/inbox`, ingest cleanly, and populate `/coverage` + Dashboard!
