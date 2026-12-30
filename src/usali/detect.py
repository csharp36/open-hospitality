from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from usali.adaptors.pdf import Word
from usali.models import PropertyDetectionAlias

# Every HotelKey export read 2026-09-20, the statistics PDF and the three
# spreadsheets alike, carries its run date and time in the header. Both are
# required so a "Report Run Date:" printed by some other vendor does not claim
# the row; the title phrase alone is generic for three of the four ("HOTEL
# STATISTICS" is choiceADVANTAGE's too, "ALL PAYMENTS" could be anyone's). Pinned in
# tests/test_detect_signature.py by
# test_a_generic_all_payments_title_without_the_stamp_is_nobody and
# test_the_hotel_statistics_pair_is_decided_by_banner_not_table_order.
_HOTELKEY_STAMP = ("REPORT RUN DATE:", "REPORT RUN TIME:")


# Report signatures: an UPPERCASED phrase that appears in the report's own text.
@dataclass(frozen=True)
class _Signature:
    phrase: str  # uppercased; matched against the title, else the header window
    pms_source: str
    report_type: str
    # Uppercased; ALL must appear in the header window, whichever text the
    # phrase matched. Empty for every row whose phrase is evidence enough alone.
    anchors: tuple[str, ...] = ()


_REPORT_SIGNATURES: list[_Signature] = [
    _Signature("TRIAL BALANCE", "OPERA", "trial_balance"),
    _Signature("TRANSACTION SUMMARY", "AUTOCLERK", "transaction_summary"),
    _Signature("MANAGER FLASH", "OPERA", "manager_flash"),
    _Signature("MANAGER'S REPORT", "AUTOCLERK", "manager_report"),
    _Signature("MARKET CODE STATISTICS", "OPERA", "market_stats"),
    _Signature("RATE PLAN", "AUTOCLERK", "rate_plan"),
    _Signature("HOTEL JOURNAL SUMMARY", "CHOICEADVANTAGE", "hotel_journal"),
    # Registered once the statistics adapter was recalibrated against a real
    # Standard Audit Pack. It previously matched five synthetic single-word
    # anchors emitted by the mock generator and raised on any real header, so
    # registering it would have quarantined the whole pack -- including the
    # financial section that parsed correctly. It now locates columns by SHAPE
    # (one business date, two PTD, two YTD), which holds for both header
    # variants a real export uses.
    _Signature(
        "HOTEL STATISTICS",
        "CHOICEADVANTAGE",
        "hotel_statistics",
        # `PROPERTY NAME:` is the choiceADVANTAGE page banner; HotelKey titles its
        # statistics report identically and does not print it. Pinned both ways
        # in tests/test_detect_signature.py by
        # test_hotelkey_statistics_resolves_to_hotelkey_not_choiceadvantage and
        # test_choiceadvantage_statistics_still_matches_with_its_banner.
        anchors=("PROPERTY NAME:",),
    ),
    _Signature("HOTEL STATISTICS", "HOTELKEY", "hotel_statistics", anchors=_HOTELKEY_STAMP),
    _Signature("SETTLEMENT BY PAYMENT TYPE", "HOTELKEY", "settlement", anchors=_HOTELKEY_STAMP),
    _Signature("ALL PAYMENTS", "HOTELKEY", "all_payments", anchors=_HOTELKEY_STAMP),
    _Signature("AR INVOICE AGING", "HOTELKEY", "ar_aging", anchors=_HOTELKEY_STAMP),
    _Signature("ALL TRANSACTIONS", "HOTELKEY", "all_transactions", anchors=_HOTELKEY_STAMP),
    _Signature(
        "ADJUSTMENTS AND REFUNDS ACTIVITY",
        "HOTELKEY",
        "adjustment_activity",
        anchors=_HOTELKEY_STAMP,
    ),
]
# Only the header area is needed; scanning a bounded prefix keeps false positives out
# of table bodies further down the page.
_HEADER_WORD_LIMIT = 120

# Direct Cloud PMS API sources (Phase 1C / 2A): ingested via native API
# connectors (`pms_sync`) rather than PDF/XLSX file signatures.
_API_PMS_SOURCES: frozenset[str] = frozenset({"mews", "cloudbeds", "apaleo"})


def supported_pms_sources() -> frozenset[str]:
    """The PMS sources with a registered ingestion pipeline, lowercased.

    Derived from `_REPORT_SIGNATURES` unioned with `_API_PMS_SOURCES` so there
    is ONE source of truth: signup offers exactly the sources this repo can
    actually detect/parse or sync via direct API. A hand-maintained parallel
    list drifts the moment an adapter is registered (or un-registered), and the
    failure is silent -- either a source is advertised whose pack quarantines
    on ingest, or a working one is never offered.
    """
    return frozenset(sig.pms_source.lower() for sig in _REPORT_SIGNATURES) | _API_PMS_SOURCES


# Sources that ingest statistics and ledger balances but do not back the
# operating statement (design D-OH22.6). The value is the notice the statement
# shows in place of its revenue sections; a source absent here backs the
# statement. Every key is a registered source, pinned in
# tests/test_detect_signature.py by test_every_notice_source_is_a_supported_source;
# tests/test_hotelkey_end_to_end.py::test_hotelkey_never_produces_financial_facts_or_journal_entries
# holds HotelKey to it from the ingestion side.
SOURCE_NOTICES: dict[str, str] = {
    "HOTELKEY": (
        "HotelKey is ingested as a statistics-and-balances source. The operating "
        "statement is built from transaction-grain postings, which need HotelKey's "
        "night audit pack; that pack has not been provided for this property, so no "
        "revenue, tax or settlement section is shown."
    ),
}


@dataclass(frozen=True)
class Detection:
    pms_source: str
    report_type: str
    property_id: str


def load_registry(session: Session) -> list[dict[str, str]]:
    """Read the property detection registry from the DB (replaces properties.yaml).

    Returns rows in the legacy YAML shape — keys `match`, `property_id`,
    `pms_source` — so `detect` is unchanged apart from taking rows, not a path.
    """
    aliases = (
        session.execute(
            select(PropertyDetectionAlias).order_by(PropertyDetectionAlias.alias_id)
        )
        .scalars()
        .all()
    )
    return [
        {
            "match": a.match_phrase,
            "property_id": a.property_id,
            "pms_source": a.pms_source,
        }
        for a in aliases
    ]


def detect_report_signature(
    words: list[Word], title: str | None = None
) -> tuple[str, str] | None:
    """Match only the (pms_source, report_type) report signature, WITHOUT
    resolving a property. Returns None if no supported signature matches.

    The anonymous preview uses this: it has no property registry, so it cannot
    call detect() (which raises unless a registered property resolves).

    `title` is a pack section's title row, which `pack.split_pack` already
    derives and groups pages by. When it is present, signatures are matched
    against the TITLE ALONE -- never the header window.

    That distinction is the whole point. A signature is a substring match, and
    the header window spans 120 words, so it reaches well past any title and
    into the table's COLUMN HEADINGS. Four unrelated choiceADVANTAGE reports print a
    `Rate Plan` column (Cancellation List, Credit Check List, No Show Report,
    Rate Discrepancy Report), so every one of them matched the bare AutoClerk
    `RATE PLAN` signature and was routed to that adapter -- either raising, or
    silently reading values out of columns that mean something else and filing
    them under the wrong PMS. A column heading is evidence about a report's
    COLUMNS; only its title is evidence about its IDENTITY.

    The trade is recall: a section whose top row is NOT its report title (a
    property banner, say) now goes unrecognised where the header window might
    have guessed it. That fails safely -- `process_pack` skips the section, and
    a pack with no recognised section is quarantined loudly -- whereas the
    behaviour it replaces attributed real figures to the wrong report type.

    A standalone single-report file is not a pack section and has no title, so
    it keeps the header-window behaviour unchanged.

    A signature's ANCHORS are checked against the header window on BOTH paths.
    An anchor is a vendor's page banner, not a column heading, and it is what
    tells two vendors' identically titled reports apart. On the title path the
    window is the section's own words, cut by `pack.split_pack`; that the
    banner lands inside it for a whole pack is pinned in
    tests/test_choiceadvantage_end_to_end.py by
    test_pack_section_title_decides_the_signature_not_a_body_column, and that
    the check is not skipped when a title is given, in
    tests/test_detect_signature.py by test_anchor_is_checked_on_the_title_path_too.
    """
    header_text = " ".join(w.text for w in words[:_HEADER_WORD_LIMIT]).upper()
    haystack = title.upper() if title is not None and title.strip() else header_text
    for sig in _REPORT_SIGNATURES:
        if sig.phrase in haystack and all(anchor in header_text for anchor in sig.anchors):
            return (sig.pms_source, sig.report_type)
    return None


def detect(
    words: list[Word], registry: Sequence[Mapping[str, str]], title: str | None = None
) -> Detection:
    # The PROPERTY is resolved from the header window either way: a registry
    # alias is a property name or code, which prints in the page header, not in
    # the report title. Only the report SIGNATURE moves to the title.
    header_text = " ".join(w.text for w in words[:_HEADER_WORD_LIMIT]).upper()

    match = detect_report_signature(words, title)
    if match is None:
        raise ValueError("could not detect report type from PDF header")
    pms_source, report_type = match

    for row in registry:
        if row["match"].upper() in header_text:
            if row["pms_source"] != pms_source:
                raise ValueError(
                    f"property {row['property_id']} is registered for {row['pms_source']}, "
                    f"but the report looks like {pms_source}"
                )
            return Detection(
                pms_source=pms_source, report_type=report_type, property_id=row["property_id"]
            )
    raise ValueError(
        "could not resolve property from PDF header; register it with `usali seed-properties`"
    )
