# OH-14 — Reporting Packet Export (Word, PDF, Excel) (Design)

**Date:** 2026-12-06
**Branch:** `feat/oh14-reporting-packet`
**Roadmap ID:** `OH-14` (issue #16)

## 1. Goal

Export a configurable reporting packet — Executive Summary, Operating Statement, Operating Statistics, Budget Variance, AR & AP Aging, and Open Items — to Excel (`.xlsx`), PDF (`.pdf`), and Word (`.docx`) for lenders, accountants, and partners, with every exported figure matching the on-screen reports exactly.

## 2. Architecture

1. **Single Authoritative Packet Assembler (`src/usali/packet.py`):**
   - `build_packet(session, *, property_id, from_date, to_date, sections)` builds ONE immutable `ReportingPacket` exclusively by calling existing service engines — never re-implementing calculations:
     - `operating_statement`: `reporting.summary_operating_statement_from_journal(...)` (falling back honestly to `reporting.summary_operating_statement(...)` if GL has no posted entries for the window, recording `sos_basis: "journal" | "facts"`).
     - `statistics`: `performance.core_metrics(...)` (withholding ratios honestly when room inventory or denominators are absent).
     - `variance`: `budget.compute_variance_report(...)` for the matching fiscal year/periods when a fiscal calendar and active baseline budget exist (omitted with a clear note otherwise).
     - `ar_ap`: `arap.ar_aging_report(..., as_of=to_date)` + `arap.ap_aging_report(..., as_of=to_date)`.
     - `open_items`: deterministic operational register for the window: unreviewed/flagged daily reports (`OH-24`), unmatched bank transactions (`OH-28`), draft/unapproved AP bills (`OH-29`), and unmapped mapping exceptions (`OH-20`).
     - `executive_summary`: numbers-grounded bullet lines derived strictly from the packet's own computed figures — honoring the standing rule that prose never introduces a figure of its own.
   - Closed configurable section set (`PACKET_SECTIONS`); invalid names return `422`.

2. **Three Pure Renderers (`src/usali/packet_render.py`):**
   - All three take the exact `ReportingPacket` without recomputing a single figure:
     - `render_xlsx(packet) -> bytes` via `openpyxl` (multi-sheet workbook, one sheet per selected section).
     - `render_pdf(packet) -> bytes` via `reportlab.platypus` (Letter-size styled PDF tables + provenance footer).
     - `render_docx(packet) -> bytes` via stdlib `zipfile` + `xml.etree.ElementTree` OOXML (standards-compliant `.docx`, zero new dependencies).

3. **API, CLI, & Frontend:**
   - `GET /api/reports/packet?property_id=...&from_date=...&to_date=...&format=json|xlsx|pdf|docx&sections=...` (`src/usali/packet_api.py`, mounted under `operator_gates` with `require_operator` + `_require_readable_property`, emitting `AuditEvent(action="reporting_packet_exported")`).
   - CLI: `usali export-packet`.
   - Frontend: Configurable **Reporting Packet Export** card on `/reports` (`ReportsPage.tsx`) with date range, section checkboxes, **Export Excel / PDF / Word** buttons, and inline figure preview.
   - Marketing sync: mark `OH-14` `shipped` in `.github/roadmap.yml` and swap `OH-14` in `marketing/src/lib/roadmap.ts` `FEATURED` for `OH-10`.
