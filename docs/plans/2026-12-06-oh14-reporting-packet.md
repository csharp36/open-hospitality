# OH-14 Implementation Plan — Reporting Packet Export

1. **Dependencies & Assembler:**
   - Promote `reportlab>=5.1.0` from dev group to runtime dependencies in `pyproject.toml`.
   - Implement `src/usali/packet.py` assembling `ReportingPacket` strictly from `reporting`, `performance`, `budget`, `arap`, `daily_reports`, `bank_reconciliation`, and `MappingException`.

2. **Format Renderers (`src/usali/packet_render.py`):**
   - Implement `render_xlsx` (`openpyxl`), `render_pdf` (`reportlab`), and `render_docx` (stdlib OOXML ZIP).

3. **API, CLI, & Parity Tests:**
   - Implement `src/usali/packet_api.py` mounted in `src/usali/server.py`, plus `usali export-packet` in `src/usali/cli.py`.
   - Write `tests/test_packet.py` proving byte-for-byte figure parity across JSON, `.xlsx` (parsed back with `openpyxl`), `.pdf` (parsed back with `pdfplumber`), and `.docx` (parsed back with `zipfile` + `defusedxml`), plus section selection, RBAC, audit logging, and 2-org isolation.

4. **Frontend UI & Marketing Sync:**
   - Add packet types & download helpers in `frontend/src/api/types.ts` and `frontend/src/api/client.ts`.
   - Add the Reporting Packet Export card to `frontend/src/pages/ReportsPage.tsx` and test it in `frontend/src/pages/ReportsPage.test.tsx`.
   - Sync `.github/roadmap.yml`, `docs/ROADMAP.md`, and `marketing/src/lib/roadmap.ts` (swap `OH-14` for `OH-10` in `FEATURED`).

5. **Verification & Commit:**
   - Run `ruff check`, `mypy --strict`, `pytest`, frontend `tsc -b --force`, `oxlint`, `npm test`, and marketing `npm run build && npm test`.
   - Commit cleanly on `feat/oh14-reporting-packet`.
