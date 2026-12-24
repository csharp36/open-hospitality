"""Format detection by magic bytes, and nothing else.

A LEAF module on purpose: it imports only `typing.Literal`, so a caller that
only needs to ask "is this a PDF, XLSX, or XML?" — the webhook deciding whether
a MIME part is worth keeping — gets the answer without dragging pdfminer,
openpyxl, numpy, Pillow, or xml parsers into the process. `usali.adaptors.reader`
re-exports the PDF/XLSX names, so callers that parse keep importing from there.

Magic bytes, never the suffix: a renamed file must not change how it is
parsed. tests/test_intake.py::test_intake_imports_no_parser is what keeps this
module free of parser imports.
"""

from typing import Literal

DetectedFormat = Literal["pdf", "xlsx", "xml", "text", "unknown"]

_PDF_MAGIC = b"%PDF-"
_ZIP_MAGIC = b"PK\x03\x04"
_UTF8_BOM = b"\xef\xbb\xbf"
_NON_UTF8_BOMS = (
    b"\x00\x00\xfe\xff",  # UTF-32 BE
    b"\xff\xfe\x00\x00",  # UTF-32 LE
    b"\xff\xfe",          # UTF-16 LE
    b"\xfe\xff",          # UTF-16 BE
)
_DISALLOWED_XML_PREFIXES = (
    b"<!doctype html",
    b"<html",
    b"<script",
    b"<svg",
)
_XML_PREFIX_LIMIT = 4096
_TEXT_SAMPLE_LIMIT = 8192
_ASCII_WHITESPACE = b" \t\r\n"

ACCEPTED_FORMATS = "PDF, XLSX, or XML"


def _has_non_utf8_bom(data: bytes) -> bool:
    return any(data.startswith(bom) for bom in _NON_UTF8_BOMS)


def _is_disallowed_markup(stripped_lower: bytes) -> bool:
    return any(stripped_lower.startswith(prefix) for prefix in _DISALLOWED_XML_PREFIXES)


def is_pdf(data: bytes) -> bool:
    return data.startswith(_PDF_MAGIC)


def is_xlsx(data: bytes) -> bool:
    return data.startswith(_ZIP_MAGIC)


def is_xml(data: bytes) -> bool:
    """Conservative XML magic-byte sniffer.

    Strips an optional UTF-8 BOM and leading ASCII whitespace within the first
    4 KB. Rejects UTF-16/UTF-32 BOMs and HTML/SVG/script prefixes (never
    classifying executable web markup as XML). Requires either `<?xml` or an
    opening `<[A-Za-z]` tag start.
    """
    if not data or _has_non_utf8_bom(data):
        return False

    head = data[:_XML_PREFIX_LIMIT]
    if head.startswith(_UTF8_BOM):
        head = head[len(_UTF8_BOM):]
    stripped = head.lstrip(_ASCII_WHITESPACE)
    if not stripped or not stripped.startswith(b"<"):
        return False

    lower = stripped.lower()
    if _is_disallowed_markup(lower):
        return False

    if stripped.startswith(b"<?xml"):
        # If the XML declaration closes inside the prefix window, also verify
        # that the document root isn't HTML/SVG/script (e.g. `<?xml ...?><svg>`).
        decl_end = stripped.find(b"?>")
        if decl_end != -1:
            after = stripped[decl_end + 2 :].lstrip(_ASCII_WHITESPACE).lower()
            if after and _is_disallowed_markup(after):
                return False
        return True

    if len(stripped) >= 2:
        second = stripped[1]
        if (65 <= second <= 90) or (97 <= second <= 122):  # ASCII A-Z / a-z
            return True
    return False


def _is_plain_text(data: bytes) -> bool:
    if not data:
        return False
    sample = data[:_TEXT_SAMPLE_LIMIT]
    if b"\x00" in sample:
        return False
    try:
        decoded = sample.decode("utf-8")
    except UnicodeDecodeError as exc:
        # If a multi-byte UTF-8 sequence was sliced right at the 8 KB boundary,
        # retry decoding up to the boundary cut.
        if len(data) > _TEXT_SAMPLE_LIMIT and exc.start >= len(sample) - 3:
            try:
                decoded = sample[: exc.start].decode("utf-8")
            except UnicodeDecodeError:
                return False
        else:
            return False
    if not decoded:
        return False
    printable = sum(1 for ch in decoded if ch.isprintable() or ch in "\t\r\n")
    return (printable / len(decoded)) >= 0.95


def sniff_format(data: bytes) -> DetectedFormat:
    """Classify raw bytes conservatively by magic bytes alone."""
    if is_pdf(data):
        return "pdf"
    if is_xlsx(data):
        return "xlsx"
    if _has_non_utf8_bom(data):
        return "unknown"
    if is_xml(data):
        return "xml"
    if _is_plain_text(data):
        return "text"
    return "unknown"
