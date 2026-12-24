"""OPERA Oracle Reports 12.2 XML parser for `<TRIAL_BALANCE>`.

Emits the exact same `StagedRecord` and `LedgerRecord` dataclasses (and exact
ledger labels from `mapping/ledgers.yaml`) as the PDF sibling
`usali.adaptors.opera_trial_balance`.
"""

import re
import xml.etree.ElementTree as ET
from datetime import date
from decimal import Decimal, InvalidOperation

from usali.schemas import LedgerRecord, StagedRecord

_MONTHS: dict[str, int] = {
    "JAN": 1,
    "FEB": 2,
    "MAR": 3,
    "APR": 4,
    "MAY": 5,
    "JUN": 6,
    "JUL": 7,
    "AUG": 8,
    "SEP": 9,
    "OCT": 10,
    "NOV": 11,
    "DEC": 12,
}
_TRX_DATE_RE = re.compile(r"^(\d{1,2})-([A-Za-z]{3})-(\d{2}|\d{4})$")

_SECTION_MAP: dict[str, str] = {
    "REVENUE": "Revenue",
    "NON REVENUE": "Non Revenue",
    "PAYMENT": "Payment",
    "INTERNAL": "Internal",
}

# (xml_tag, canonical_ledger_label, kind) matching mapping/ledgers.yaml &
# opera_trial_balance.py conventions (including signed AR credit/payment values).
_LEDGER_TAG_MAP: tuple[tuple[str, str, str], ...] = (
    ("CS_TB_AMOUNT_REP", "Grand Total", "activity"),
    ("CF_GUEST_LED_REP", "Guest Ledger / Balance Today", "balance"),
    ("CF_AR_LED_REP", "AR Ledger / Balance Today", "balance"),
    ("CF_DEPOSIT_LED_REP", "Deposit Ledger / Balance Today", "balance"),
    ("CF_PACKAGE_LED_REP", "Package Ledger / Balance Today", "balance"),
    ("CF_HOTEL_LEDGER_TODAY", "Hotel Balance", "balance"),
    ("CS_AR_LED_DEBIT_REP", "AR Ledger / Charges and Transfers", "activity"),
    ("CS_AR_LED_CREDIT_REP", "AR Ledger / Payments", "activity"),
)


def _parse_trx_date(raw: str) -> date:
    """Parse an Oracle Reports `DD-MON-YY` (or `DD-MON-YYYY`) date string
    without depending on OS locale."""
    cleaned = raw.strip()
    m = _TRX_DATE_RE.match(cleaned)
    if m is None:
        raise ValueError(f"unparseable OPERA XML TRX_DATE: {raw!r}")
    day = int(m.group(1))
    month = _MONTHS.get(m.group(2).upper())
    if month is None:
        raise ValueError(f"unrecognized month in OPERA XML TRX_DATE: {raw!r}")
    year_str = m.group(3)
    year = 2000 + int(year_str) if len(year_str) == 2 else int(year_str)
    return date(year, month, day)


def _parse_decimal(raw: str, *, field_name: str) -> Decimal:
    cleaned = raw.strip().replace(",", "").replace("$", "")
    if not cleaned:
        return Decimal("0")
    try:
        return Decimal(cleaned)
    except InvalidOperation as exc:
        raise ValueError(f"unparseable decimal in {field_name}: {raw!r}") from exc


def extract_business_date_xml(root: ET.Element) -> date:
    """Extract and verify a single consistent business date from `<TRX_DATE>` rows."""
    seen: set[date] = set()
    nodes = root.findall(".//G_TRX_CODE/TRX_DATE")
    if not nodes:
        nodes = root.findall(".//TRX_DATE")
    for el in nodes:
        text = (el.text or "").strip()
        if not text:
            continue
        seen.add(_parse_trx_date(text))
    if not seen:
        raise ValueError("no TRX_DATE found in OPERA trial balance XML")
    if len(seen) > 1:
        ordered = ", ".join(d.isoformat() for d in sorted(seen))
        raise ValueError(f"inconsistent TRX_DATE values in OPERA trial balance XML: {ordered}")
    return next(iter(seen))


def parse_trial_balance_xml(
    root: ET.Element, *, property_id: str, business_date: date
) -> list[StagedRecord]:
    """Parse `<LIST_G_TRX_TYPE>/<G_TRX_TYPE>/<LIST_G_TRX_CODE>/<G_TRX_CODE>` rows."""
    records: list[StagedRecord] = []
    for g_type in root.findall(".//G_TRX_TYPE"):
        raw_type = (g_type.findtext("TRX_TYPE") or "").strip().upper()
        section = _SECTION_MAP.get(raw_type, raw_type.title() if raw_type else None)
        for g_code in g_type.findall(".//G_TRX_CODE"):
            code = (g_code.findtext("TRX_CODE") or "").strip()
            if not code:
                continue
            desc = (g_code.findtext("DESCRIPTION") or "").strip() or None
            amount = _parse_decimal(
                g_code.findtext("TB_AMOUNT") or "", field_name=f"TB_AMOUNT[{code}]"
            )
            records.append(
                StagedRecord(
                    property_id=property_id,
                    pms_source="OPERA",
                    report_type="trial_balance",
                    business_date=business_date,
                    pms_trx_code=code,
                    pms_trx_desc=desc,
                    raw_amount=amount,
                    section=section,
                )
            )
    return records


def parse_trial_balance_ledgers_xml(
    root: ET.Element, *, property_id: str, business_date: date
) -> list[LedgerRecord]:
    """Parse report-level ledger balance & AR movement totals from `<TRIAL_BALANCE>`."""
    records: list[LedgerRecord] = []
    for tag, label, kind in _LEDGER_TAG_MAP:
        el = root.find(tag)
        if el is None:
            continue
        text = (el.text or "").strip()
        if not text:
            continue
        amount = _parse_decimal(text, field_name=tag)
        records.append(
            LedgerRecord(
                property_id=property_id,
                pms_source="OPERA",
                report_type="trial_balance",
                business_date=business_date,
                ledger_label=label,
                kind=kind,
                amount=amount,
            )
        )
    return records
