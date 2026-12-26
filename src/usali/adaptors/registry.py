"""Multi-format vendor capability registry and XML root-tag detector.

Single source of truth mapping `(pms_source, format)` to supported report types
across PDF, XLSX, XML, and reserved API transport slots (e.g. OPERA Cloud OHIP).
"""

import xml.etree.ElementTree as ET

# (pms_source, format) -> tuple of supported canonical report_type values.
# Empty tuple denotes a reserved transport slot not yet active.
VENDOR_FORMAT_REGISTRY: dict[tuple[str, str], tuple[str, ...]] = {
    ("OPERA", "pdf"): ("trial_balance", "manager_flash", "market_stats"),
    ("OPERA", "xml"): ("trial_balance", "manager_flash", "market_stats"),
    ("OPERA", "api"): (),  # Reserved for OPERA Cloud OHIP REST transport
    ("AUTOCLERK", "pdf"): ("transaction_summary", "manager_report", "rate_plan"),
    ("CHOICEADVANTAGE", "pdf"): ("hotel_journal", "hotel_statistics"),
    ("HOTELKEY", "pdf"): ("hotel_statistics",),
    ("HOTELKEY", "xlsx"): (
        "settlement",
        "all_payments",
        "ar_aging",
        "all_transactions",
        "adjustment_activity",
    ),
    ("STR", "xlsx"): ("weekly_star",),
}

_XML_ROOT_MAP: dict[str, tuple[str, str]] = {
    "TRIAL_BALANCE": ("OPERA", "trial_balance"),
    "MANAGER_REPORT": ("OPERA", "manager_flash"),
    "STAT_DMY_SEG": ("OPERA", "market_stats"),
}


def detect_xml_report(root: ET.Element) -> tuple[str, str] | None:
    """Identify `(pms_source, report_type)` from an XML document's root tag.

    Returns `None` for any unrecognized root element (never silently guesses).
    """
    return _XML_ROOT_MAP.get(root.tag)


def supported_formats_for(pms_source: str) -> frozenset[str]:
    """Active formats supported for `pms_source` (excludes reserved empty slots)."""
    src = pms_source.strip().upper()
    return frozenset(
        fmt
        for (registered_src, fmt), reports in VENDOR_FORMAT_REGISTRY.items()
        if registered_src == src and reports
    )


def is_format_supported(pms_source: str, fmt: str) -> bool:
    """Whether `fmt` is an actively supported ingestion format for `pms_source`."""
    return fmt.strip().lower() in supported_formats_for(pms_source)


def supported_reports_for(pms_source: str, fmt: str) -> tuple[str, ...]:
    """Tuple of supported report types for `(pms_source, fmt)` (empty if none)."""
    return VENDOR_FORMAT_REGISTRY.get((pms_source.strip().upper(), fmt.strip().lower()), ())
