# Phase 1B Design Spec — Zero-License AP Bank Batch Exporters (CPA 005, BACS, ABA, SEPA `pain.001`) & DATEV EXTF Category 21 Exporter

> **Date:** 2026-12-30
> **Parent Strategy:** [international-expansion-research.md](../../strategy/international-expansion-research.md)
> **Status:** Reviewed & Ready for Implementation
> **Alembic Migration:** None required (stateless AP batch export honors `docs/reference/build-vs-integrate.md` zero vendor-bank-storage boundary; DATEV EXTF reads `GlAccount.statutory_account_code`/`tax_code` + `OrgIntegrationCredential(provider='datev_extf')` shipped in Phase 0C!)

---

## 1. Objective & Scope

Unlock zero-licensing Wave 1 & Wave 2 bank-file AP disbursements and DACH statutory accounting export without storing vendor bank secrets or requiring money-transmitter licensing:
1. **International AP Bank Batch File Exporters (`src/usali/ap_batch_export.py` + `POST /api/arap/ap/batch-export`):**
   - Generate bank-uploadable batch files from approved/partial `ApBill` records using transient originator & payee bank routing details passed in the export request (never stored in Postgres, zero PII logged):
     - **`uk_bacs`** — UK BACS Direct Credit CSV (6-digit Sort Code preserved as string with leading zeros, 8-digit Account Number preserved as string with leading zeros, Beneficiary Name, Amount GBP, Payment Reference, Value Date; CR/LF stripped and CSV formula prefixes `=`, `+`, `-`, `@` neutralized on name/reference).
     - **`au_aba`** — Australian Direct Entry **`.aba`** fixed-width **exact 120 ASCII bytes per line + `\r\n`** (Type `0` descriptive header with 3-char FI mnemonic + 6-digit APCA user ID, Type `1` detail rows with BSB `NNN-NNN`, account right-justified space-padded to 9 chars, 10-digit zero-padded cents, Type `7` file total control record `999-999` with net/credit/debit cents + 6-digit Type 1 count).
     - **`ca_cpa005`** — Canadian Payments Association **CPA Standard 005** EFT batch file with official **1464-byte ASCII records** (`A` header with 10-digit originator ID, 4-digit FCN, `0YYDDD` Julian date; `C` credit records with `0IIITTTTT` 9-digit institution+transit, 12-char left-justified account, 10-digit cents, up to 6×240-char segments padded to 1464 bytes; `Z` trailer with 14-digit totals & 8-digit counts).
     - **`sepa_pain001`** — Eurozone **ISO 20022 `pain.001.001.03`** XML (`urn:iso:std:iso:20022:tech:xsd:pain.001.001.03`, `CstmrCdtTrfInitn`) with `GrpHdr`, `PmtInf` (ISO 13616 Mod-97 IBAN validation, optional BIC or `<DbtrAgt><FinInstnId><Othr><Id>NOTPROVIDED</Id></Othr></FinInstnId></DbtrAgt>` when omitted, `ChrgBr=SLEV`), and per-bill `CdtTrfTxInf` (`InstdAmt Ccy="..."`, EndToEndId, remittance `Ustrd`).
   - Only allows exporting **open / partial (`status IN ('approved', 'partial')` with `balance_due > 0`)** bills belonging to the authorized property, rejecting duplicate `bill_id`s (`422`), enforcing `require_arap_writer` + `_require_readable_property`, and emitting one `AuditEvent(actor_subject=..., action="ap_batch_exported", resource_type="property", resource_id=property_id)` (no metadata column on `AuditEvent`; zero account numbers/IBANs persisted or logged).
2. **DATEV Buchungsstapel EXTF Category 21 CSV Exporter (`src/usali/datev_extf.py` + `GET /api/gl/export/datev-extf`):**
   - Exports posted `JournalEntry` lines for a property and fiscal period (`YYYY-Pnn`, e.g. `2026-P07`) or date range (`date_from` + `date_to`) in official **DATEV EXTF Format Version 700 / Category 21 (`Buchungsstapel`)**:
     - Semicolon-delimited (`;`), CRLF (`\r\n`) line endings, UTF-8 CSV with RFC-style `""` escaping for internal quotes and stripped CR/LF, German comma decimals (`1234,56`).
     - Line 1: Official 31-field EXTF metadata header (`"EXTF";700;21;"Buchungsstapel";...`) populated with `Beraternummer` / `Mandantennummer` from query params or the org's `datev_extf` integration credential (falling back to safe defaults), fiscal year start (`WJ-Beginn`), dynamic `Sachkontenlänge` (4..8), date range (`Datum von`/`Datum bis`), and ISO currency (`WKZ`).
     - Line 2: Official DATEV positional column headers preserving all positional empty columns between `WKZ Umsatz` (col 3) and `Konto` (col 7) (`Kurs`, `Basis-Umsatz`, `WKZ Basis-Umsatz`) and between `Belegfeld 1` (col 11) and `Buchungstext` (col 14) (`Belegfeld 2`, `Skonto`), up through `Festschreibung` (`1` if period closed, else `0`).
     - **No double-posting on 2-line entries:** For a 2-line balanced entry (1 Debit + 1 Credit), emit **1 row** (`Konto=debit`, `Gegenkonto=credit`, `S/H="S"`). Use clearing contra-account (`9999`) ONLY for multi-line (>2 line) entries so `9999` nets to `0,00`.
     - Maps each `JournalLine` using `GlAccount.statutory_account_code or GlAccount.account_code` (supporting SKR03/SKR04/SKR70 cross-walks), `GlAccount.tax_code` → `BU-Schlüssel`, 4-digit `DDMM` `Belegdatum`, `Belegfeld 1` ≤ 36 chars, `Buchungstext` ≤ 60 chars, and GoBD-safe ordering `(business_date, entry_id, line_id)` exporting both original and `reversal_of` entries.
3. **Frontend Export UI (`frontend/`):**
   - **`frontend/src/api/client.ts` & `frontend/src/api/gl.ts`:** Add `exportApBatch` to `client.ts` (where all AR/AP API functions live) and `exportDatevExtf` to `gl.ts`.
   - **`ArApPage.tsx`:** Add an **Export Bank Batch** button/modal on `PayablesPanel` allowing writers (`canWrite`) to select `approved`/`partial` bills, choose format (`UK BACS CSV`, `Australia ABA`, `Canada CPA 005`, `EU SEPA pain.001 XML`), enter transient originator + payee bank details for selected bills, and trigger an authenticated file download (`POST /api/arap/ap/batch-export`).
   - **`GlPage.tsx`:** Add a **DATEV EXTF CSV** download button when a period is selected, calling `GET /api/gl/export/datev-extf?property=...&period=...`.

---

## 2. Backend Contracts & Security Invariants

### 2.1 `src/usali/ap_batch_export.py` (Pure Generators)
- Dataclasses:
  - `BatchOriginator(name: str, bank_id: str, account_number: str, currency: str = "USD", bic: str | None = None, user_id: str | None = None, fi_code: str | None = None)`
  - `BatchPaymentItem(bill_id: int, invoice_number: str, vendor_name: str, amount: Decimal, reference: str, bank_id: str, account_number: str, bic: str | None = None)`
- Pure formatters (exact `Decimal` arithmetic — never floats; sanitize `property_id`/dates in filenames to `[A-Za-z0-9_-]`):
  - `render_uk_bacs_csv(originator, items, execution_date, *, property_id: str = "property") -> tuple[bytes, str, str]`
    - `media_type="text/csv; charset=utf-8"`, `.bacs.csv`.
    - Preserves leading zeros on 6-digit sort code and 8-digit account number; strips CR/LF; prefixes values starting with `=`, `+`, `-`, `@`, `\t`, `\r` with `'` on vendor name/reference to neutralize CSV formula injection.
  - `render_au_aba(originator, items, execution_date, *, property_id: str = "property") -> tuple[bytes, str, str]`
    - `media_type="text/plain; charset=ascii"`, `.aba`.
    - ASCII-only (transliterate/strip non-ASCII before fixed-width padding) guaranteeing **exact 120 ASCII bytes per line + `\r\n`**.
    - Type `0` record: 3-char FI mnemonic (`originator.fi_code` uppercased/validated or default `"BQL"`/`"ANZ"` 3 ASCII uppercase letters), 26-char user name, 6-digit zero-padded APCA user ID (`originator.user_id` digits or `"000000"`), 12-char description, `DDMMYY` date.
    - Type `1` detail records: payee BSB `NNN-NNN`, payee account right-justified space-padded to 9 chars (`rjust(9)`), txn code `50` (general credit), 10-digit zero-padded cents (guard `amount_cents < 10**10`), 32-char payee title, 18-char lodgement reference, trace BSB `NNN-NNN`, trace account `rjust(9)`, 16-char remitter name, 8-digit withholding tax `00000000`.
    - Type `7` control record: `999-999`, net total cents (10d), credit total cents (10d), debit total cents (`0000000000`), 6-digit zero-padded Type `1` record count.
  - `render_ca_cpa005(originator, items, execution_date, *, property_id: str = "property") -> tuple[bytes, str, str]`
    - `media_type="text/plain; charset=ascii"`, `.cpa005.txt`.
    - Official **1464-byte ASCII records** + `\r\n` (every record strictly `len(line) == 1464`, pure ASCII):
      - `A` header record (`record_count=000000001`): 10-char originator ID, 4-digit FCN (`0001`), `0YYDDD` Julian creation date, 5-digit data centre, `CAD` currency code, padded to 1464 bytes.
      - `C` credit detail records (`record_count` incrementing): up to 6 × 240-byte payment segments per `C` record after the 24-byte `C` prefix (`24 + 6*240 = 1464`); each 240-byte segment carries CPA transaction code `450` (Accounts Payable), 10-digit cents (guard `< 10**10`), `0YYDDD` due date, 9-digit `0IIITTTTT` institution+transit, 12-char left-justified account number, short/long originator name, payee name, cross-reference.
      - `Z` trailer record: 10-char originator ID, 4-digit FCN, 14-digit debit total (`0`×14), 8-digit debit count (`0`×8), 14-digit credit total cents, 8-digit credit item count, padded to 1464 bytes.
  - `render_sepa_pain001(originator, items, execution_date, *, property_id: str = "property") -> tuple[bytes, str, str]`
    - `media_type="application/xml; charset=utf-8"`, `.pain001.xml`.
    - XML declaration (`<?xml version="1.0" encoding="UTF-8"?>`) + namespace `urn:iso:std:iso:20022:tech:xsd:pain.001.001.03`.
    - ISO 13616 **Mod-97 IBAN checksum** validation for originator and every payee (`422` without echoing IBAN).
    - When originator BIC is omitted, emit `<DbtrAgt><FinInstnId><Othr><Id>NOTPROVIDED</Id></Othr></FinInstnId></DbtrAgt>` (optional `<CdtrAgt>` omitted when payee BIC absent).
    - Transliterate non-SEPA characters (`ä->ae`, `ö->oe`, `ü->ue`, `ß->ss`, accents normalized to ASCII); enforce SEPA field lengths (`MsgId`/`PmtInfId`/`EndToEndId` ≤ 35, `Nm` ≤ 70, `Ustrd` ≤ 140); matching `NbOfTxs` and 2dp `CtrlSum` in both `GrpHdr` and `PmtInf`; `ChrgBr=SLEV`.
- Input validation per rail (clear `ValueError` -> `422` **without echoing account numbers or IBANs**):
  - `uk_bacs`: 6-digit Sort Code (dashes/spaces stripped), 8-digit Account Number.
  - `au_aba`: 6-digit BSB (`NNN-NNN` or `NNNNNN`), 1–9 digit Account Number.
  - `ca_cpa005`: 3-digit Institution + 5-digit Transit (`III-TTTTT` or 8 digits in `bank_id`), 7–12 digit Account Number.
  - `sepa_pain001`: Valid ISO 13616 Mod-97 IBAN (15–34 alphanumeric chars starting with 2 letters + 2 check digits), optional BIC (8 or 11 alphanumeric chars).

### 2.2 `POST /api/arap/ap/batch-export` (`src/usali/arap_api.py`)
- Gated on `require_arap_writer` + `_require_readable_property`.
- Request body (`ApBatchExportBody`, `extra="forbid"`):
  - `property_id: str`
  - `format: Literal["uk_bacs", "au_aba", "ca_cpa005", "sepa_pain001"]`
  - `execution_date: date`
  - `originator: BatchOriginatorBody` (`name`, `bank_id`, `account_number`, `bic?`, `user_id?`, `fi_code?`)
  - `payments: list[BatchPaymentTargetBody]` (`bill_id`, `bank_id`, `account_number`, `bic?`, `reference?`) — `min_length=1, max_length=200`.
- Server verification:
  - Reject duplicate `bill_id` values in `payments` (`422`).
  - Load each `ApBill` for `property_id`; reject `404` if missing or belongs to another property; reject `409` if `bill.status not in ("approved", "partial")` or `balance_due <= 0`.
  - Compute exact `balance_due` from `Decimal(bill.total_amount) - sum(Decimal(p.amount) for p in payments)` (never trust a client-supplied amount!).
  - Currency by rail: `uk_bacs` -> `GBP`, `au_aba` -> `AUD`, `ca_cpa005` -> `CAD`, `sepa_pain001` -> `EUR`.
  - Emit one `AuditEvent(actor_subject=..., action="ap_batch_exported", resource_type="property", resource_id=property_id)` (no bank details stored or logged).
  - Return `Response(content=payload, media_type=media_type, headers={"Content-Disposition": f'attachment; filename="{safe_filename}"'})`.

### 2.3 `src/usali/datev_extf.py` & `GET /api/gl/export/datev-extf` (`src/usali/gl_api.py`)
- Pure renderer `render_datev_extf(...) -> tuple[bytes, str]` generating DATEV EXTF 700 Category 21 CSV:
  - Semicolon-delimited (`;`), CRLF (`\r\n`), RFC quote escaping (`"` -> `""`), CR/LF stripped from text fields, German decimal comma (`1234,56`).
  - 31-field Line 1 EXTF header (`"EXTF";700;21;"Buchungsstapel";12;...`), with dynamic `Sachkontenlänge` (`max(4, min(8, max_account_len))`), `WJ-Beginn` (`YYYYMMDD`), `Beraternummer`, `Mandantennummer`, `Datum von`/`Datum bis` (`YYYYMMDD`), `WKZ`.
  - Positional Line 2 column headers preserving empty positional columns (`Kurs`, `Basis-Umsatz`, `WKZ Basis-Umsatz` between col 3 and col 7; `Belegfeld 2`, `Skonto` between col 11 and col 14) through `Festschreibung`.
  - **2-line balanced entry optimization:** When an entry has exactly 2 non-zero lines (1 debit + 1 credit of equal amount), emit **1 DATEV row** with `Konto=debit_acct`, `Gegenkonto=credit_acct`, `S/H="S"`, avoiding double-posting. When an entry has >2 lines (split entry), emit 1 row per line against clearing contra-account (`9999`, configurable) with `S` for debits and `H` for credits so `9999` nets to `0,00`.
  - Maps `Konto` via `GlAccount.statutory_account_code or GlAccount.account_code` and `BU-Schlüssel` via `GlAccount.tax_code` (numeric DATEV key when digits, else empty).
  - `Belegdatum` = `DDMM` (4 digits), `Belegfeld 1` ≤ 36 chars, `Buchungstext` ≤ 60 chars, `Festschreibung` = `1` if closed else `0`.
  - Deterministic GoBD order `(business_date, entry_id, line_id)` including both original entries and `reversal_of` entries.
- Endpoint `GET /api/gl/export/datev-extf` in `src/usali/gl_api.py`:
  - Import `require_operator` from `usali.auth` and `_require_readable_property`, `resolve_scope` from `usali.workforce`.
  - Query params:
    - `property_id: str = Query(alias="property")` (matches all sibling `/api/gl/*` endpoints!)
    - `period: str | None = None` (`YYYY-Pnn`, e.g., `2026-P07`, resolved via `fiscal.resolve_period`)
    - `date_from: date | None = None`
    - `date_to: date | None = None`
    - `consultant_number: str | None = None`
    - `client_number: str | None = None`
  - Validation: require `period` OR both `date_from` and `date_to` (`422` if neither/partial or `date_from > date_to`).
  - Parse `Beraternummer/Mandantennummer` from the org's `datev_extf` `OrgIntegrationCredential.company_id` (e.g. `"12345/67890"`) when query params aren't passed.
  - Sanitize filename components and return `Response(content=csv_bytes, media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{safe_filename}"'})`.

---

## 3. Frontend UI (`frontend/`)
- **`frontend/src/api/types.ts`:** Add `ApBatchFormat`, `ApBatchOriginatorInput`, `ApBatchPaymentTargetInput`, `ApBatchExportRequest`.
- **`frontend/src/api/client.ts`:** Add `exportApBatch(body: ApBatchExportRequest): Promise<{ blob: Blob; filename: string }>` (`POST /api/arap/ap/batch-export`), parsing `Content-Disposition` filename cleanly.
- **`frontend/src/api/gl.ts`:** Add `exportDatevExtf(propertyId: string, params: { period?: string; dateFrom?: string; dateTo?: string }): Promise<{ blob: Blob; filename: string }>` (`GET /api/gl/export/datev-extf?property=...`).
- **`frontend/src/pages/ArApPage.tsx`:**
  - Add an **Export Bank Batch** button/modal on `PayablesPanel` (only shown/enabled when `canWrite` and at least one bill has `status === 'approved' || status === 'partial'` with positive `balance_due`) supporting `uk_bacs`, `au_aba`, `ca_cpa005`, and `sepa_pain001` with rail-specific transient bank inputs and browser download trigger.
  - Update `frontend/src/pages/ArApPage.test.tsx` (`vi.mock('../api/client', ...)`) to include `exportApBatch: vi.fn()` and add batch-export UI tests.
- **`frontend/src/pages/GlPage.tsx`:**
  - Add a **DATEV EXTF CSV** download button when a period is selected, calling `exportDatevExtf(propertyId, { period: selectedPeriod })` and triggering browser download.
  - Update `frontend/src/pages/GlPage.test.tsx` (`vi.mock('../api/gl', ...)`) to include `exportDatevExtf: vi.fn()` and add DATEV EXTF export UI tests.

---

## 4. Verification & Acceptance Criteria
1. **Backend:** Full pytest coverage (`tests/test_phase1b_exports.py`) verifying exact byte/record structure of UK BACS CSV (leading zeros + formula neutralization), AU ABA (exact 120 ASCII bytes/line + CRLF + control total checksum), CA CPA 005 (exact 1464 ASCII bytes/line + `A`/`C`/`Z` totals), SEPA `pain.001.001.03` XML (Mod-97 IBAN validation, `NOTPROVIDED` DbtrAgt, `CtrlSum`/`NbOfTxs` parity), `POST /api/arap/ap/batch-export` authz/duplicate-bill-422/409-unapproved/exact-balance/zero-PII-audit, and DATEV EXTF 700 Category 21 CSV (2-line single-row vs multi-line clearing, exact positional columns, `statutory_account_code`, `tax_code`, comma decimals, `datev_extf` credential parsing, GoBD reversals, `property` query alias, `YYYY-Pnn` period resolution). Plus Ruff & Mypy clean.
2. **Frontend:** Vitest tests in `ArApPage.test.tsx` & `GlPage.test.tsx`, `oxlint` 0 errors, and `tsc -b && vite build` clean.
