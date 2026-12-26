"""Conservative magic-byte Safe Preview builder for Admin Night-Audit Inbox.

Security guarantees (Spec §5):
- Re-sniffs format strictly from raw magic bytes (`sniff_format`); NEVER trusts
  `filename` or `declared_content_type`.
- Rejects XML DTD/XXE via `xml_safe.parse_xml_bytes` (`UnsafeXmlError`).
- Never returns raw PDF bytes, HTML embeds, or unrecognized binary payloads.
- Applies `mask_pans()` to EVERY text string, cell value, sheet name, and
  summary field returned in JSON.
- Caps text previews at 200,000 characters and XLSX previews at 50 rows of the
  first sheet.
"""

import io
import xml.etree.ElementTree as ET
import zipfile

import openpyxl

from usali.adaptors import hotelkey as hk
from usali.adaptors.hotelkey_adjustment_activity import (
    extract_adjustment_activity_business_date,
)
from usali.adaptors.hotelkey_all_transactions import (
    extract_all_transactions_business_date,
)
from usali.adaptors.magic import DetectedFormat, sniff_format
from usali.adaptors.opera_manager_report_xml import extract_resort_code
from usali.adaptors.opera_trial_balance_xml import extract_business_date_xml
from usali.adaptors.pdf import cluster_rows, extract_pages_from_bytes
from usali.adaptors.registry import detect_xml_report
from usali.adaptors.str_weekly_star import (
    StrParseError,
    is_weekly_star_xlsx,
    parse_weekly_star_xlsx,
)
from usali.adaptors.xlsx import extract_words_from_xlsx_bytes
from usali.adaptors.xml_safe import UnsafeXmlError, parse_xml_bytes, pretty_print_xml
from usali.detect import detect_report_signature
from usali.redaction import mask_pans

_MAX_PREVIEW_CHARS = 200_000
_MAX_XLSX_ROWS = 50
_MAX_XLSX_COLS = 50
_MAX_PDF_PAGES = 80
_MAGIC_HEX_BYTES = 16


def _empty_summary() -> dict[str, object]:
    return {
        "root_tag": None,
        "resort_code": None,
        "detected_pms": None,
        "detected_report_type": None,
        "detected_date": None,
        "page_count": None,
        "sheet_names": None,
        "row_count": None,
    }


def _response(
    *,
    item_id: int,
    detected_format: str,
    renderable: bool,
    truncated: bool,
    byte_size: int,
    magic_hex: str,
    summary: dict[str, object] | None = None,
    text_preview: str | None = None,
    table_preview: dict[str, object] | None = None,
    refusal_reason: str | None = None,
) -> dict[str, object]:
    return {
        "item_id": item_id,
        "detected_format": detected_format,
        "renderable": renderable,
        "truncated": truncated,
        "byte_size": byte_size,
        "magic_hex": magic_hex,
        "summary": summary if summary is not None else _empty_summary(),
        "text_preview": text_preview,
        "table_preview": table_preview,
        "refusal_reason": refusal_reason,
    }


def build_expired_preview(
    item_id: int,
    detected_format: str,
    byte_size: int,
    *,
    reason: str = "File expired past 90-day archive retention",
) -> dict[str, object]:
    """Return a clean non-renderable preview payload when archived bytes are gone."""
    return _response(
        item_id=item_id,
        detected_format=detected_format,
        renderable=False,
        truncated=False,
        byte_size=byte_size,
        magic_hex="",
        refusal_reason=reason,
    )


def _strip_ns(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _preview_xml(item_id: int, data: bytes, magic_hex: str) -> dict[str, object]:
    try:
        root = parse_xml_bytes(data)
    except UnsafeXmlError:
        return _response(
            item_id=item_id,
            detected_format="xml",
            renderable=False,
            truncated=False,
            byte_size=len(data),
            magic_hex=magic_hex,
            refusal_reason="XML contains disallowed DOCTYPE/ENTITY declarations",
        )
    except (ET.ParseError, ValueError) as exc:
        return _response(
            item_id=item_id,
            detected_format="xml",
            renderable=False,
            truncated=False,
            byte_size=len(data),
            magic_hex=magic_hex,
            refusal_reason=f"XML could not be parsed safely: {mask_pans(str(exc))[:200]}",
        )

    summary = _empty_summary()
    root_tag = mask_pans(_strip_ns(root.tag))
    summary["root_tag"] = root_tag

    detected = detect_xml_report(root)
    detected_pms: str | None = None
    detected_report_type: str | None = None
    if detected is not None:
        detected_pms, detected_report_type = detected
    summary["detected_pms"] = detected_pms
    summary["detected_report_type"] = detected_report_type

    resort = extract_resort_code(root)
    summary["resort_code"] = mask_pans(resort) if resort else None

    if detected_pms == "OPERA" and detected_report_type == "trial_balance":
        try:
            summary["detected_date"] = extract_business_date_xml(root).isoformat()
        except ValueError:
            summary["detected_date"] = None
        trx_nodes = root.findall(".//G_TRX_CODE")
        summary["row_count"] = len(trx_nodes) if trx_nodes else len(root)
    else:
        summary["row_count"] = len(root)

    pretty, truncated = pretty_print_xml(root, max_chars=_MAX_PREVIEW_CHARS)
    masked = mask_pans(pretty)
    if len(masked) > _MAX_PREVIEW_CHARS:
        masked = masked[:_MAX_PREVIEW_CHARS]
        truncated = True

    return _response(
        item_id=item_id,
        detected_format="xml",
        renderable=True,
        truncated=truncated,
        byte_size=len(data),
        magic_hex=magic_hex,
        summary=summary,
        text_preview=masked,
    )


def _preview_pdf(item_id: int, data: bytes, magic_hex: str) -> dict[str, object]:
    try:
        pages = extract_pages_from_bytes(data)
    except Exception as exc:
        return _response(
            item_id=item_id,
            detected_format="pdf",
            renderable=False,
            truncated=False,
            byte_size=len(data),
            magic_hex=magic_hex,
            refusal_reason=f"PDF could not be parsed safely: {mask_pans(str(exc))[:200]}",
        )

    page_count = len(pages)
    truncated = page_count > _MAX_PDF_PAGES
    lines: list[str] = []
    for idx, page_words in enumerate(pages[:_MAX_PDF_PAGES], start=1):
        if page_count > 1:
            lines.append(f"--- Page {idx} ---")
        for row in cluster_rows(page_words):
            ordered = sorted(row, key=lambda w: w.x0)
            line = " ".join(w.text for w in ordered).strip()
            if line:
                lines.append(line)

    text = mask_pans("\n".join(lines))
    if len(text) > _MAX_PREVIEW_CHARS:
        text = text[:_MAX_PREVIEW_CHARS]
        truncated = True

    summary = _empty_summary()
    summary["page_count"] = page_count
    summary["row_count"] = len(lines)

    return _response(
        item_id=item_id,
        detected_format="pdf",
        renderable=True,
        truncated=truncated,
        byte_size=len(data),
        magic_hex=magic_hex,
        summary=summary,
        text_preview=text,
    )


def _preview_text(item_id: int, data: bytes, magic_hex: str) -> dict[str, object]:
    decoded = data.decode("utf-8", errors="replace")
    masked = mask_pans(decoded)
    truncated = len(masked) > _MAX_PREVIEW_CHARS
    if truncated:
        masked = masked[:_MAX_PREVIEW_CHARS]

    summary = _empty_summary()
    summary["row_count"] = masked.count("\n") + (1 if masked else 0)

    return _response(
        item_id=item_id,
        detected_format="text",
        renderable=True,
        truncated=truncated,
        byte_size=len(data),
        magic_hex=magic_hex,
        summary=summary,
        text_preview=masked,
    )


def _preview_xlsx(item_id: int, data: bytes, magic_hex: str) -> dict[str, object]:
    try:
        workbook = openpyxl.load_workbook(
            io.BytesIO(data), read_only=True, data_only=True
        )
    except (zipfile.BadZipFile, KeyError, ValueError, OSError, SyntaxError) as exc:
        return _response(
            item_id=item_id,
            detected_format="xlsx",
            renderable=False,
            truncated=False,
            byte_size=len(data),
            magic_hex=magic_hex,
            refusal_reason=f"Spreadsheet could not be parsed safely: {mask_pans(str(exc))[:200]}",
        )

    try:
        sheet_names = [mask_pans(name) for name in workbook.sheetnames]
        table_rows: list[list[str]] = []
        truncated = False
        if workbook.worksheets:
            sheet = workbook.worksheets[0]
            for idx, row in enumerate(sheet.iter_rows(values_only=True)):
                if idx >= _MAX_XLSX_ROWS:
                    truncated = True
                    break
                cells = [
                    "" if val is None else mask_pans(str(val))
                    for val in row[:_MAX_XLSX_COLS]
                ]
                table_rows.append(cells)
    finally:
        workbook.close()

    summary = _empty_summary()
    summary["sheet_names"] = sheet_names
    summary["row_count"] = len(table_rows)

    if is_weekly_star_xlsx(data):
        summary["detected_pms"] = "STR"
        summary["detected_report_type"] = "weekly_star"
        try:
            parsed = parse_weekly_star_xlsx(data)
            summary["detected_date"] = parsed.metadata.week_end.isoformat()
        except StrParseError:
            summary["detected_date"] = None
    else:
        try:
            words = extract_words_from_xlsx_bytes(data)
            sig = detect_report_signature(words)
        except Exception:
            words = []
            sig = None
        if sig is not None:
            detected_pms, detected_report_type = sig
            summary["detected_pms"] = detected_pms
            summary["detected_report_type"] = detected_report_type
            if detected_pms == "HOTELKEY":
                try:
                    if detected_report_type == "all_transactions":
                        summary["detected_date"] = (
                            extract_all_transactions_business_date(words).isoformat()
                        )
                    elif detected_report_type == "adjustment_activity":
                        summary["detected_date"] = (
                            extract_adjustment_activity_business_date(words).isoformat()
                        )
                    else:
                        summary["detected_date"] = hk.extract_business_date(
                            words
                        ).isoformat()
                except Exception:
                    summary["detected_date"] = None

    return _response(
        item_id=item_id,
        detected_format="xlsx",
        renderable=True,
        truncated=truncated,
        byte_size=len(data),
        magic_hex=magic_hex,
        summary=summary,
        table_preview=(
            {"sheet_name": sheet_names[0], "rows": table_rows}
            if sheet_names
            else None
        ),
    )


def build_safe_preview(item_id: int, data: bytes) -> dict[str, object]:
    """Build a conservative, PAN-masked preview payload from raw archived bytes."""
    detected: DetectedFormat = sniff_format(data)
    magic_hex = data[:_MAGIC_HEX_BYTES].hex()

    if detected == "xml":
        return _preview_xml(item_id, data, magic_hex)
    if detected == "pdf":
        return _preview_pdf(item_id, data, magic_hex)
    if detected == "text":
        return _preview_text(item_id, data, magic_hex)
    if detected == "xlsx":
        return _preview_xlsx(item_id, data, magic_hex)

    return _response(
        item_id=item_id,
        detected_format="unknown",
        renderable=False,
        truncated=False,
        byte_size=len(data),
        magic_hex=magic_hex,
        refusal_reason=(
            "Preview disabled for unrecognized binary format "
            "(magic bytes do not match PDF, XML, XLSX, or plain text)"
        ),
    )
