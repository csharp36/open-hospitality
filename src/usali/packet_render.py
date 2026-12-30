"""Pure format renderers for OH-14 Reporting Packets: Excel (.xlsx), PDF (.pdf), Word (.docx).

Every renderer reads exclusively from the already-computed `ReportingPacket`
dictionary returned by `usali.packet.build_packet` — zero queries, zero
recomputation — guaranteeing exported figures match on-screen reports verbatim.
"""

import io
import zipfile
from typing import Any, cast
from xml.sax.saxutils import escape as xml_escape

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from reportlab.lib import colors  # type: ignore[import-untyped]
from reportlab.lib.pagesizes import letter  # type: ignore[import-untyped]
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet  # type: ignore[import-untyped]
from reportlab.platypus import (  # type: ignore[import-untyped]
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from usali.locale_fmt import currency_header_unit


def _as_dict(value: object) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _as_list(value: object) -> list[Any]:
    return value if isinstance(value, list) else []


def _sos_rows(sos: dict[str, Any], *, unit: str = "$") -> list[list[str]]:
    if not sos.get("available"):
        return [["Status", str(sos.get("reason", "No operating statement data"))]]
    rows: list[list[str]] = [["Section / Line Item", f"Amount ({unit})"]]
    for dept in _as_list(sos.get("operated_departments")):
        d = _as_dict(dept)
        rows.append([f"{d.get('sub_category', '')} (Department Total)", str(d.get("total", "0.00"))])
        for ln in _as_list(d.get("lines")):
            lnd = _as_dict(ln)
            rows.append([f"  {lnd.get('line_item', '')}", str(lnd.get("amount", "0.00"))])
    for ln in _as_list(sos.get("misc_income")):
        lnd = _as_dict(ln)
        rows.append([f"Misc Income: {lnd.get('line_item', '')}", str(lnd.get("amount", "0.00"))])
    rows.append(["Total Operating Revenue", str(sos.get("total_operating_revenue", "0.00"))])
    rows.append(["Total Taxes (Pass-Through)", str(sos.get("taxes_total", "0.00"))])
    rows.append(["Total Settlements", str(sos.get("settlements_total", "0.00"))])
    rows.append(["Estimated Payroll Expense", str(sos.get("payroll_expense_total", "0.00"))])
    return rows


def _stats_rows(stats: dict[str, Any], *, unit: str = "$") -> list[list[str]]:
    if not stats.get("available"):
        return [["Metric", "Value"], ["Status", str(stats.get("reason", "Unavailable"))]]
    rows = [
        ["Metric", "Value"],
        ["Rooms Available", str(stats.get("rooms_available") or "—")],
        ["Rooms Sold", str(stats.get("rooms_sold") or "—")],
        ["Occupancy %", f"{stats['occupancy_pct']}%" if stats.get("occupancy_pct") is not None else "—"],
        [f"ADR ({unit})", str(stats.get("adr") or "—")],
        [f"RevPAR ({unit})", str(stats.get("revpar") or "—")],
        [f"TRevPAR ({unit})", str(stats.get("trevpar") or "—")],
        [f"Room Revenue ({unit})", str(stats.get("room_revenue") or "0.00")],
        [f"Total Revenue ({unit})", str(stats.get("total_revenue") or "0.00")],
    ]
    if stats.get("goppar") is not None:
        rows.append([f"GOPPAR ({unit})", str(stats["goppar"])])
    if stats.get("gop_margin_pct") is not None:
        rows.append(["GOP Margin %", f"{stats['gop_margin_pct']}%"])
    if stats.get("non_labor_cpor") is not None:
        rows.append([f"Non-Labor CPOR ({unit})", str(stats["non_labor_cpor"])])
    if stats.get("total_cpor") is not None:
        rows.append([f"Total CPOR ({unit})", str(stats["total_cpor"])])
    return rows


def _variance_rows(var: dict[str, Any]) -> list[list[str]]:
    if not var.get("available"):
        return [["Line", "Status"], ["Budget Variance", str(var.get("reason", "Unavailable"))]]
    rows: list[list[str]] = [["Line", "Actual", "Budget", "Variance", "Var %"]]
    for item in _as_list(var.get("money")):
        r = _as_dict(item)
        rows.append(
            [
                str(r.get("label", "")),
                str(r.get("actual") or "—"),
                str(r.get("budget") or "—"),
                str(r.get("variance") or "—"),
                f"{r['variance_pct']}%" if r.get("variance_pct") is not None else "—",
            ]
        )
    totals = _as_dict(var.get("totals"))
    for key in (
        "total_operating_revenue",
        "total_operating_expenses",
        "net_operating_contribution",
    ):
        r = _as_dict(totals.get(key))
        if r:
            rows.append(
                [
                    str(r.get("label", key)),
                    str(r.get("actual") or "—"),
                    str(r.get("budget") or "—"),
                    str(r.get("variance") or "—"),
                    f"{r['variance_pct']}%" if r.get("variance_pct") is not None else "—",
                ]
            )
    for item in _as_list(var.get("labor_hours")):
        r = _as_dict(item)
        rows.append(
            [
                str(r.get("label", "")),
                str(r.get("actual") or "—"),
                str(r.get("budget") or "—"),
                str(r.get("variance") or "—"),
                f"{r['variance_pct']}%" if r.get("variance_pct") is not None else "—",
            ]
        )
    return rows


def _arap_rows(ar_ap: dict[str, Any]) -> list[list[str]]:
    ar_t = _as_dict(_as_dict(ar_ap.get("ar_aging")).get("totals"))
    ap_t = _as_dict(_as_dict(ar_ap.get("ap_aging")).get("totals"))
    return [
        ["Sub-Ledger", "Current", "1-30", "31-60", "61-90", "90+", "Total"],
        [
            "Accounts Receivable (AR)",
            str(ar_t.get("current", "0.00")),
            str(ar_t.get("1_30", "0.00")),
            str(ar_t.get("31_60", "0.00")),
            str(ar_t.get("61_90", "0.00")),
            str(ar_t.get("90_plus", "0.00")),
            str(ar_t.get("total", "0.00")),
        ],
        [
            "Accounts Payable (AP)",
            str(ap_t.get("current", "0.00")),
            str(ap_t.get("1_30", "0.00")),
            str(ap_t.get("31_60", "0.00")),
            str(ap_t.get("61_90", "0.00")),
            str(ap_t.get("90_plus", "0.00")),
            str(ap_t.get("total", "0.00")),
        ],
    ]


def _open_items_rows(open_items: dict[str, Any]) -> list[list[str]]:
    rows: list[list[str]] = [["Category", "Open Item", "Count", "Status"]]
    for item in _as_list(open_items.get("items")):
        d = _as_dict(item)
        rows.append(
            [
                str(d.get("category", "")),
                str(d.get("item", "")),
                str(d.get("count", 0)),
                str(d.get("severity", "ok")),
            ]
        )
    rows.append(["Total", "All open operational items", str(open_items.get("total_open", 0)), ""])
    return rows


# =============================================================================
# EXCEL (.xlsx)
# =============================================================================


def _write_sheet(wb: Workbook, title: str, rows: list[list[str]]) -> None:
    ws = wb.create_sheet(title=title[:31])
    header_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)
    for r_idx, row in enumerate(rows, start=1):
        ws.append(row)
        if r_idx == 1:
            for c_idx in range(1, len(row) + 1):
                cell = ws.cell(row=1, column=c_idx)
                cell.fill = header_fill
                cell.font = header_font
    for col in ws.columns:
        col_letter = col[0].column_letter
        width = max(len(str(c.value or "")) for c in col) + 4
        ws.column_dimensions[col_letter].width = min(max(width, 12), 54)


def render_xlsx(packet: dict[str, object]) -> bytes:
    """Render a multi-sheet Excel workbook matching `packet` verbatim."""
    wb = Workbook()
    # Remove default blank sheet once we add real sheets.
    default_ws = wb.active

    sections = _as_list(packet.get("sections"))
    cover_rows: list[list[str]] = [
        ["Open Hospitality — Reporting Packet", ""],
        ["Property", f"{packet.get('property_name')} ({packet.get('property_id')})"],
        ["PMS Source", str(packet.get("pms_source", ""))],
        ["Reporting Window", f"{packet.get('from_date')} to {packet.get('to_date')}"],
        ["Generated At", str(packet.get("generated_at", ""))],
    ]
    if "executive_summary" in sections:
        cover_rows.append(["", ""])
        cover_rows.append(["Executive Summary", ""])
        for bullet in _as_list(packet.get("executive_summary")):
            cover_rows.append(["•", str(bullet)])
    _write_sheet(wb, "Summary", cover_rows)

    unit = currency_header_unit(str(packet.get("currency") or "USD"))
    if "operating_statement" in sections:
        _write_sheet(wb, "Operating Statement", _sos_rows(_as_dict(packet.get("operating_statement")), unit=unit))
    if "statistics" in sections:
        _write_sheet(wb, "Statistics", _stats_rows(_as_dict(packet.get("statistics")), unit=unit))
    if "variance" in sections:
        _write_sheet(wb, "Budget Variance", _variance_rows(_as_dict(packet.get("variance"))))
    if "ar_ap" in sections:
        _write_sheet(wb, "AR & AP Aging", _arap_rows(_as_dict(packet.get("ar_ap"))))
    if "open_items" in sections:
        _write_sheet(wb, "Open Items", _open_items_rows(_as_dict(packet.get("open_items"))))

    if default_ws is not None:
        wb.remove(default_ws)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# =============================================================================
# PDF (.pdf via reportlab)
# =============================================================================


def _pdf_table(rows: list[list[str]]) -> Table:
    tbl = Table(rows, repeatRows=1)
    tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e293b")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8.5),
                ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
                ("ALIGN", (0, 0), (0, -1), "LEFT"),
                ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#cbd5e1")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    return tbl


def render_pdf(packet: dict[str, object]) -> bytes:
    """Render a styled Letter-size PDF matching `packet` verbatim."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=letter,
        leftMargin=40,
        rightMargin=40,
        topMargin=42,
        bottomMargin=42,
        title=f"Reporting Packet - {packet.get('property_id')}",
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle("PacketTitle", parent=styles["Title"], fontSize=16, leading=20)
    h2_style = ParagraphStyle(
        "PacketH2", parent=styles["Heading2"], fontSize=11.5, spaceBefore=12, spaceAfter=6
    )
    body_style = ParagraphStyle("PacketBody", parent=styles["BodyText"], fontSize=9, leading=13)

    story: list[Any] = [
        Paragraph(
            xml_escape(f"Open Hospitality — Reporting Packet: {packet.get('property_name')}"),
            title_style,
        ),
        Paragraph(
            xml_escape(
                f"Property: {packet.get('property_id')} · PMS: {packet.get('pms_source')} · "
                f"Window: {packet.get('from_date')} to {packet.get('to_date')} · "
                f"Generated: {packet.get('generated_at')}"
            ),
            body_style,
        ),
        Spacer(1, 10),
    ]

    sections = _as_list(packet.get("sections"))
    if "executive_summary" in sections:
        story.append(Paragraph("Executive Summary", h2_style))
        for bullet in _as_list(packet.get("executive_summary")):
            story.append(Paragraph(f"• {xml_escape(str(bullet))}", body_style))
        story.append(Spacer(1, 6))

    unit = currency_header_unit(str(packet.get("currency") or "USD"))
    if "operating_statement" in sections:
        story.append(Paragraph("Operating Statement", h2_style))
        story.append(_pdf_table(_sos_rows(_as_dict(packet.get("operating_statement")), unit=unit)))
        story.append(Spacer(1, 8))

    if "statistics" in sections:
        story.append(Paragraph("Operating Statistics", h2_style))
        story.append(_pdf_table(_stats_rows(_as_dict(packet.get("statistics")), unit=unit)))
        story.append(Spacer(1, 8))

    if "variance" in sections:
        story.append(Paragraph("Budget Variance", h2_style))
        story.append(_pdf_table(_variance_rows(_as_dict(packet.get("variance")))))
        story.append(Spacer(1, 8))

    if "ar_ap" in sections:
        story.append(Paragraph("AR & AP Aging", h2_style))
        story.append(_pdf_table(_arap_rows(_as_dict(packet.get("ar_ap")))))
        story.append(Spacer(1, 8))

    if "open_items" in sections:
        story.append(Paragraph("Open Items Register", h2_style))
        story.append(_pdf_table(_open_items_rows(_as_dict(packet.get("open_items")))))

    doc.build(story)
    return buf.getvalue()


# =============================================================================
# WORD (.docx via stdlib OOXML ZIP — zero external dependencies)
# =============================================================================

_CONTENT_TYPES_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>"""

_RELS_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""


def _docx_p(text: str, *, bold: bool = False, size_half_pt: int = 20) -> str:
    rpr = f'<w:rPr>{"<w:b/>" if bold else ""}<w:sz w:val="{size_half_pt}"/></w:rPr>'
    return f"<w:p><w:r>{rpr}<w:t xml:space=\"preserve\">{xml_escape(text)}</w:t></w:r></w:p>"


def _docx_table(rows: list[list[str]]) -> str:
    tr_parts: list[str] = []
    for r_idx, row in enumerate(rows):
        is_hdr = r_idx == 0
        cells = []
        for val in row:
            shd = '<w:shd w:val="clear" w:fill="1E293B"/>' if is_hdr else ""
            rpr = (
                '<w:rPr><w:b/><w:color w:val="FFFFFF"/><w:sz w:val="18"/></w:rPr>'
                if is_hdr
                else '<w:rPr><w:sz w:val="18"/></w:rPr>'
            )
            cells.append(
                f"<w:tc><w:tcPr>{shd}</w:tcPr>"
                f"<w:p><w:r>{rpr}<w:t xml:space=\"preserve\">{xml_escape(val)}</w:t></w:r></w:p>"
                "</w:tc>"
            )
        tr_parts.append(f"<w:tr>{''.join(cells)}</w:tr>")
    borders = (
        '<w:tblBorders>'
        '<w:top w:val="single" w:sz="4" w:color="CBD5E1"/>'
        '<w:bottom w:val="single" w:sz="4" w:color="CBD5E1"/>'
        '<w:insideH w:val="single" w:sz="4" w:color="E2E8F0"/>'
        '<w:left w:val="none"/><w:right w:val="none"/><w:insideV w:val="none"/>'
        '</w:tblBorders>'
    )
    return f"<w:tbl><w:tblPr>{borders}</w:tblPr>{''.join(tr_parts)}</w:tbl>"


def render_docx(packet: dict[str, object]) -> bytes:
    """Render a standards-compliant Word `.docx` document matching `packet` verbatim."""
    blocks: list[str] = [
        _docx_p(
            f"Open Hospitality — Reporting Packet: {packet.get('property_name')}",
            bold=True,
            size_half_pt=32,
        ),
        _docx_p(
            f"Property: {packet.get('property_id')} | PMS: {packet.get('pms_source')} | "
            f"Window: {packet.get('from_date')} to {packet.get('to_date')} | "
            f"Generated: {packet.get('generated_at')}",
            size_half_pt=18,
        ),
    ]
    sections = _as_list(packet.get("sections"))
    if "executive_summary" in sections:
        blocks.append(_docx_p("Executive Summary", bold=True, size_half_pt=24))
        for bullet in _as_list(packet.get("executive_summary")):
            blocks.append(_docx_p(f"• {bullet}", size_half_pt=20))
    unit = currency_header_unit(str(packet.get("currency") or "USD"))
    if "operating_statement" in sections:
        blocks.append(_docx_p("Operating Statement", bold=True, size_half_pt=24))
        blocks.append(_docx_table(_sos_rows(_as_dict(packet.get("operating_statement")), unit=unit)))
    if "statistics" in sections:
        blocks.append(_docx_p("Operating Statistics", bold=True, size_half_pt=24))
        blocks.append(_docx_table(_stats_rows(_as_dict(packet.get("statistics")), unit=unit)))
    if "variance" in sections:
        blocks.append(_docx_p("Budget Variance", bold=True, size_half_pt=24))
        blocks.append(_docx_table(_variance_rows(_as_dict(packet.get("variance")))))
    if "ar_ap" in sections:
        blocks.append(_docx_p("AR & AP Aging", bold=True, size_half_pt=24))
        blocks.append(_docx_table(_arap_rows(_as_dict(packet.get("ar_ap")))))
    if "open_items" in sections:
        blocks.append(_docx_p("Open Items Register", bold=True, size_half_pt=24))
        blocks.append(_docx_table(_open_items_rows(_as_dict(packet.get("open_items")))))

    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{''.join(blocks)}<w:sectPr/></w:body></w:document>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", _CONTENT_TYPES_XML)
        zf.writestr("_rels/.rels", _RELS_XML)
        zf.writestr("word/document.xml", doc_xml)
    return buf.getvalue()
