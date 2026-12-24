"""Hardened stdlib XML parser refusing XXE, DTDs, entities, and resource bombs.

Uses `xml.parsers.expat` directly with an `xml.etree.ElementTree.TreeBuilder` so
all four entity/DOCTYPE callbacks (`StartDoctypeDeclHandler`,
`EntityDeclHandler`, `UnparsedEntityDeclHandler`, `ExternalEntityRefHandler`)
abort immediately with `UnsafeXmlError` across every Python 3.12+ runtime
without relying on private `_elementtree` attributes or third-party parsers.
"""

import copy
import xml.etree.ElementTree as ET
from xml.parsers import expat

DEFAULT_MAX_BYTES = 25 * 1024 * 1024
DEFAULT_MAX_ELEMENTS = 500_000
DEFAULT_MAX_PREVIEW_CHARS = 200_000

_NON_UTF8_BOMS = (
    b"\x00\x00\xfe\xff",  # UTF-32 BE
    b"\xff\xfe\x00\x00",  # UTF-32 LE
    b"\xff\xfe",          # UTF-16 LE
    b"\xfe\xff",          # UTF-16 BE
)


class UnsafeXmlError(ValueError):
    """Raised when XML bytes violate security or resource-cap constraints."""


def parse_xml_bytes(
    data: bytes,
    *,
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_elements: int = DEFAULT_MAX_ELEMENTS,
) -> ET.Element:
    """Safely parse raw XML bytes into an `ET.Element`.

    Enforces:
    - Hard raw byte size cap (`max_bytes`).
    - Rejection of UTF-16/UTF-32 BOMs, NUL bytes, and UTF-16/UTF-32 XML
      declarations.
    - Immediate refusal of DOCTYPE, ENTITY, unparsed ENTITY, and external
      entity references via Expat handlers.
    - Hard element count cap (`max_elements`) enforced live during parsing.
    """
    if len(data) > max_bytes:
        raise UnsafeXmlError(f"XML payload exceeds maximum size of {max_bytes} bytes")
    if any(data.startswith(bom) for bom in _NON_UTF8_BOMS):
        raise UnsafeXmlError("UTF-16/UTF-32 BOM is disallowed in XML")
    if b"\x00" in data:
        raise UnsafeXmlError("NUL bytes are disallowed in XML")

    builder = ET.TreeBuilder()
    element_count = 0

    def _forbid_doctype(*_args: object) -> None:
        raise UnsafeXmlError("DOCTYPE declarations are disallowed in XML")

    def _forbid_entity(*_args: object) -> None:
        raise UnsafeXmlError("ENTITY declarations are disallowed in XML")

    def _forbid_unparsed_entity(*_args: object) -> None:
        raise UnsafeXmlError("unparsed ENTITY declarations are disallowed in XML")

    def _forbid_external_entity(*_args: object) -> int:
        raise UnsafeXmlError("external entity references are disallowed in XML")

    def _check_xml_decl(
        _version: str, encoding: str | None, _standalone: int
    ) -> None:
        if encoding is not None:
            norm = encoding.strip().lower().replace("_", "-")
            if norm.startswith(("utf-16", "utf-32", "ucs-")):
                raise UnsafeXmlError(f"disallowed XML encoding: {encoding!r}")

    def _start(tag: str, attrs: dict[str, str]) -> None:
        nonlocal element_count
        element_count += 1
        if element_count > max_elements:
            raise UnsafeXmlError(
                f"XML payload exceeds maximum element count of {max_elements}"
            )
        builder.start(tag, attrs)

    def _end(tag: str) -> None:
        builder.end(tag)

    def _data(text: str) -> None:
        builder.data(text)

    parser = expat.ParserCreate()
    parser.buffer_text = True
    parser.StartDoctypeDeclHandler = _forbid_doctype
    parser.EntityDeclHandler = _forbid_entity
    parser.UnparsedEntityDeclHandler = _forbid_unparsed_entity
    parser.ExternalEntityRefHandler = _forbid_external_entity
    parser.XmlDeclHandler = _check_xml_decl
    parser.StartElementHandler = _start
    parser.EndElementHandler = _end
    parser.CharacterDataHandler = _data

    try:
        parser.Parse(data, True)
    except UnsafeXmlError:
        raise
    except expat.ExpatError as exc:
        raise ET.ParseError(str(exc)) from exc

    root = builder.close()
    if root is None:
        raise ET.ParseError("XML document has no root element")
    return root


def pretty_print_xml(
    root: ET.Element, *, max_chars: int = DEFAULT_MAX_PREVIEW_CHARS
) -> tuple[str, bool]:
    """Return `(indented_xml_text[:max_chars], was_truncated)` without mutating `root`."""
    cloned = copy.deepcopy(root)
    ET.indent(cloned, space="  ")
    xml_text = ET.tostring(cloned, encoding="unicode", xml_declaration=True)
    truncated = len(xml_text) > max_chars
    return xml_text[:max_chars], truncated
