"""Stateless international AP bank batch file exporters (Phase 1B).

Generates bank-uploadable AP disbursement batch files from approved/partial
vendor bills using transient originator and payee bank details supplied at
export time. No bank account numbers, sort codes, BSBs, or IBANs are ever
persisted or echoed in error messages.

Supported rails:
- `uk_bacs`: UK BACS Direct Credit CSV (leading zeros preserved, formula-safe)
- `au_aba`: Australian Direct Entry `.aba` (exact 120 ASCII bytes/line + CRLF)
- `ca_cpa005`: Canadian Payments Association CPA Standard 005 (exact 1464 ASCII bytes/line + CRLF)
- `sepa_pain001`: Eurozone ISO 20022 `pain.001.001.03` XML (ISO 13616 Mod-97 IBAN validation)
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, ROUND_HALF_UP
import csv
import hashlib
import io
import re
from typing import Literal
import unicodedata
from xml.etree import ElementTree as ET

ApBatchFormat = Literal["uk_bacs", "au_aba", "ca_cpa005", "sepa_pain001"]

RAIL_CURRENCY: dict[ApBatchFormat, str] = {
    "uk_bacs": "GBP",
    "au_aba": "AUD",
    "ca_cpa005": "CAD",
    "sepa_pain001": "EUR",
}

_ZERO = Decimal("0")
_Q2 = Decimal("0.01")
_HUNDRED = Decimal("100")
_MAX_10_DIGIT_CENTS = 10**10
_MAX_14_DIGIT_CENTS = 10**14
_MAX_6_DIGIT_COUNT = 10**6
_MAX_8_DIGIT_COUNT = 10**8

_PAIN001_NS = "urn:iso:std:iso:20022:tech:xsd:pain.001.001.03"

_TRANSLITERATION_MAP = str.maketrans(
    {
        "ä": "ae",
        "ö": "oe",
        "ü": "ue",
        "Ä": "Ae",
        "Ö": "Oe",
        "Ü": "Ue",
        "ß": "ss",
        "æ": "ae",
        "Æ": "Ae",
        "ø": "oe",
        "Ø": "Oe",
        "œ": "oe",
        "Œ": "Oe",
    }
)

_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_SEPA_ALLOWED_RE = re.compile(r"[^A-Za-z0-9/\-?:().,'+ ]+")
_FILENAME_UNSAFE_RE = re.compile(r"[^A-Za-z0-9_-]+")
_BIC_RE = re.compile(r"^[A-Z0-9]{8}([A-Z0-9]{3})?$")
_IBAN_SHAPE_RE = re.compile(r"^[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}$")


@dataclass(frozen=True)
class BatchOriginator:
    name: str
    bank_id: str
    account_number: str
    currency: str = "USD"
    bic: str | None = None
    user_id: str | None = None
    fi_code: str | None = None


@dataclass(frozen=True)
class BatchPaymentItem:
    bill_id: int
    invoice_number: str
    vendor_name: str
    amount: Decimal
    reference: str
    bank_id: str
    account_number: str
    bic: str | None = None


def sanitize_filename_token(value: str, *, fallback: str = "property", max_len: int = 40) -> str:
    """Restrict a filename component strictly to `[A-Za-z0-9_-]`."""
    cleaned = _FILENAME_UNSAFE_RE.sub("_", value.strip()).strip("_-")
    if not cleaned:
        return fallback
    return cleaned[:max_len]


def _quantize_positive(amount: Decimal, *, label: str) -> Decimal:
    if not isinstance(amount, Decimal):
        raise ValueError(f"{label} amount must be a Decimal")
    if amount <= _ZERO:
        raise ValueError(f"{label} amount must be positive")
    q = amount.quantize(_Q2, rounding=ROUND_HALF_UP)
    if q <= _ZERO:
        raise ValueError(f"{label} amount must be at least 0.01")
    return q


def _to_cents(amount: Decimal, *, label: str) -> int:
    q = _quantize_positive(amount, label=label)
    return int((q * _HUNDRED).to_integral_exact())


def _strip_sep(value: str) -> str:
    return re.sub(r"[\s-]+", "", value)


def _to_ascii_clean(text: str) -> str:
    """Transliterate European characters, normalize accents, and strip non-ASCII/control bytes."""
    mapped = text.translate(_TRANSLITERATION_MAP)
    decomposed = unicodedata.normalize("NFKD", mapped)
    ascii_only = decomposed.encode("ascii", "ignore").decode("ascii")
    no_ctl = re.sub(r"[\r\n\t]+", " ", ascii_only)
    printable = "".join(ch for ch in no_ctl if 0x20 <= ord(ch) <= 0x7E)
    return re.sub(r" {2,}", " ", printable).strip()


def _fixed_ascii_left(text: str, width: int) -> str:
    return _to_ascii_clean(text)[:width].ljust(width)


def _csv_safe_text(value: str, *, max_len: int = 140) -> str:
    """Strip CR/LF and neutralize spreadsheet formula prefixes on CSV text cells."""
    no_crlf = re.sub(r"[\r\n]+", " ", value).strip(" ")
    if no_crlf and no_crlf[0] in _CSV_FORMULA_PREFIXES:
        no_crlf = f"'{no_crlf}"
    return no_crlf[:max_len]


def _sepa_text(value: str, *, max_len: int, fallback: str = "PAYMENT") -> str:
    translit = _to_ascii_clean(value)
    cleaned = _SEPA_ALLOWED_RE.sub(" ", translit)
    collapsed = re.sub(r" {2,}", " ", cleaned).strip()
    if not collapsed:
        return fallback[:max_len]
    return collapsed[:max_len]


def _require_nonempty_items_and_originator(
    originator: BatchOriginator, items: Sequence[BatchPaymentItem]
) -> None:
    if not items:
        raise ValueError("at least one payment item is required")
    if not originator.name or not originator.name.strip():
        raise ValueError("originator name is required")


def _validate_uk_sort_code(raw: str, *, label: str) -> str:
    digits = _strip_sep(raw)
    if not re.fullmatch(r"[0-9]{6}", digits):
        raise ValueError(f"{label} sort code must be exactly 6 digits")
    return digits


def _validate_uk_account(raw: str, *, label: str) -> str:
    digits = _strip_sep(raw)
    if not re.fullmatch(r"[0-9]{8}", digits):
        raise ValueError(f"{label} account number must be exactly 8 digits")
    return digits


def _validate_au_bsb(raw: str, *, label: str) -> str:
    digits = _strip_sep(raw)
    if not re.fullmatch(r"[0-9]{6}", digits):
        raise ValueError(f"{label} BSB must be exactly 6 digits")
    return f"{digits[:3]}-{digits[3:]}"


def _validate_au_account(raw: str, *, label: str) -> str:
    digits = _strip_sep(raw)
    if not re.fullmatch(r"[0-9]{1,9}", digits):
        raise ValueError(f"{label} account number must be 1 to 9 digits")
    return digits.rjust(9)


def _validate_ca_bank_id(raw: str, *, label: str) -> str:
    digits = _strip_sep(raw)
    if not re.fullmatch(r"[0-9]{8}", digits):
        raise ValueError(
            f"{label} bank routing must be 3-digit institution + 5-digit transit (8 digits)"
        )
    return f"0{digits}"


def _validate_ca_account(raw: str, *, label: str) -> str:
    digits = _strip_sep(raw)
    if not re.fullmatch(r"[0-9]{7,12}", digits):
        raise ValueError(f"{label} account number must be 7 to 12 digits")
    return digits.ljust(12)


def validate_iban(raw: str, *, label: str = "IBAN") -> str:
    """Validate and normalize an IBAN per ISO 13616 Mod-97 without echoing the value."""
    normalized = re.sub(r"\s+", "", raw).upper()
    if not _IBAN_SHAPE_RE.fullmatch(normalized):
        raise ValueError(f"{label} must be a valid ISO 13616 IBAN (15 to 34 alphanumeric chars)")
    rearranged = normalized[4:] + normalized[:4]
    expanded = "".join(
        str(ord(ch) - 55) if "A" <= ch <= "Z" else ch for ch in rearranged
    )
    if int(expanded) % 97 != 1:
        raise ValueError(f"{label} failed ISO 13616 Mod-97 checksum validation")
    return normalized


def _validate_optional_bic(raw: str | None, *, label: str) -> str | None:
    if raw is None or not raw.strip():
        return None
    cleaned = re.sub(r"\s+", "", raw).upper()
    if not _BIC_RE.fullmatch(cleaned):
        raise ValueError(f"{label} BIC must be 8 or 11 alphanumeric characters")
    return cleaned


# --- UK BACS Direct Credit CSV -----------------------------------------------


def render_uk_bacs_csv(
    originator: BatchOriginator,
    items: Sequence[BatchPaymentItem],
    execution_date: date,
    *,
    property_id: str = "property",
) -> tuple[bytes, str, str]:
    """Render a UK BACS Direct Credit CSV batch file.

    Returns `(payload_bytes, safe_filename, media_type)`.
    """
    _require_nonempty_items_and_originator(originator, items)
    _validate_uk_sort_code(originator.bank_id, label="originator")
    _validate_uk_account(originator.account_number, label="originator")

    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=",", lineterminator="\r\n", quoting=csv.QUOTE_ALL)
    writer.writerow(
        [
            "Sort Code",
            "Account Number",
            "Beneficiary Name",
            "Amount GBP",
            "Payment Reference",
            "Value Date",
        ]
    )
    value_date = execution_date.strftime("%Y-%m-%d")
    for item in items:
        label = f"payee for bill #{item.bill_id}"
        sort_code = _validate_uk_sort_code(item.bank_id, label=label)
        acct_num = _validate_uk_account(item.account_number, label=label)
        amt = _quantize_positive(item.amount, label=label)
        beneficiary = _csv_safe_text(item.vendor_name, max_len=140)
        if not beneficiary:
            raise ValueError(f"{label} beneficiary name is required")
        ref = _csv_safe_text(item.reference or item.invoice_number, max_len=18)
        writer.writerow([sort_code, acct_num, beneficiary, f"{amt:.2f}", ref, value_date])

    safe_prop = sanitize_filename_token(property_id)
    filename = f"ap-batch-{safe_prop}-{execution_date.strftime('%Y%m%d')}.bacs.csv"
    return buf.getvalue().encode("utf-8"), filename, "text/csv; charset=utf-8"


# --- Australian Direct Entry (.aba) ------------------------------------------


def render_au_aba(
    originator: BatchOriginator,
    items: Sequence[BatchPaymentItem],
    execution_date: date,
    *,
    property_id: str = "property",
) -> tuple[bytes, str, str]:
    """Render an Australian Direct Entry `.aba` file (exact 120 ASCII bytes/line + CRLF).

    Returns `(payload_bytes, safe_filename, media_type)`.
    """
    _require_nonempty_items_and_originator(originator, items)
    trace_bsb = _validate_au_bsb(originator.bank_id, label="originator")
    trace_acct = _validate_au_account(originator.account_number, label="originator")

    if originator.fi_code and originator.fi_code.strip():
        fi_code = originator.fi_code.strip().upper()
        if not re.fullmatch(r"[A-Z]{3}", fi_code):
            raise ValueError("originator FI code must be 3 ASCII letters")
    else:
        fi_code = "ANZ"

    if originator.user_id and originator.user_id.strip():
        apca_id = _strip_sep(originator.user_id)
        if not re.fullmatch(r"[0-9]{1,6}", apca_id):
            raise ValueError("originator APCA user ID must be 1 to 6 digits")
        apca_id = apca_id.zfill(6)
    else:
        apca_id = "000000"

    if len(items) >= _MAX_6_DIGIT_COUNT:
        raise ValueError("ABA batch exceeds maximum 999,999 detail records")

    # Record Type 0 (120 ASCII bytes)
    rec0 = (
        "0"
        + (" " * 17)
        + "01"
        + fi_code
        + (" " * 7)
        + _fixed_ascii_left(originator.name, 26)
        + apca_id
        + _fixed_ascii_left("AP PAYMENTS", 12)
        + execution_date.strftime("%d%m%y")
        + (" " * 40)
    )
    assert len(rec0) == 120

    lines: list[str] = [rec0]
    remitter_name = _fixed_ascii_left(originator.name, 16)
    total_credit_cents = 0

    for item in items:
        label = f"payee for bill #{item.bill_id}"
        payee_bsb = _validate_au_bsb(item.bank_id, label=label)
        payee_acct = _validate_au_account(item.account_number, label=label)
        cents = _to_cents(item.amount, label=label)
        if cents >= _MAX_10_DIGIT_CENTS:
            raise ValueError(f"{label} amount exceeds ABA 10-digit cent maximum")
        total_credit_cents += cents

        payee_title = _fixed_ascii_left(item.vendor_name, 32)
        lodgement_ref = _fixed_ascii_left(item.reference or item.invoice_number, 18)

        # Record Type 1 (120 ASCII bytes)
        rec1 = (
            "1"
            + payee_bsb
            + payee_acct
            + " "
            + "50"
            + f"{cents:010d}"
            + payee_title
            + lodgement_ref
            + trace_bsb
            + trace_acct
            + remitter_name
            + "00000000"
        )
        assert len(rec1) == 120
        lines.append(rec1)

    if total_credit_cents >= _MAX_10_DIGIT_CENTS:
        raise ValueError("ABA batch total exceeds 10-digit cent maximum")

    # Record Type 7 (120 ASCII bytes)
    rec7 = (
        "7"
        + "999-999"
        + (" " * 12)
        + f"{total_credit_cents:010d}"
        + f"{total_credit_cents:010d}"
        + "0000000000"
        + (" " * 24)
        + f"{len(items):06d}"
        + (" " * 40)
    )
    assert len(rec7) == 120
    lines.append(rec7)

    encoded_lines = [line.encode("ascii") for line in lines]
    assert all(len(b) == 120 for b in encoded_lines)
    payload = b"\r\n".join(encoded_lines) + b"\r\n"

    safe_prop = sanitize_filename_token(property_id)
    filename = f"ap-batch-{safe_prop}-{execution_date.strftime('%Y%m%d')}.aba"
    return payload, filename, "text/plain; charset=ascii"


# --- Canadian CPA Standard 005 (1464-byte records) ---------------------------


def render_ca_cpa005(
    originator: BatchOriginator,
    items: Sequence[BatchPaymentItem],
    execution_date: date,
    *,
    property_id: str = "property",
) -> tuple[bytes, str, str]:
    """Render a Canadian Payments Association CPA Standard 005 EFT file.

    Every logical record (`A`, `C`, `Z`) is strictly 1464 ASCII bytes + CRLF.
    Returns `(payload_bytes, safe_filename, media_type)`.
    """
    _require_nonempty_items_and_originator(originator, items)
    orig_inst_transit = _validate_ca_bank_id(originator.bank_id, label="originator")
    orig_acct = _validate_ca_account(originator.account_number, label="originator")

    if originator.user_id and originator.user_id.strip():
        raw_oid = _to_ascii_clean(originator.user_id)
        if not raw_oid or len(raw_oid) > 10:
            raise ValueError("originator CPA 005 ID must be 1 to 10 ASCII characters")
        originator_id = raw_oid.zfill(10) if raw_oid.isdigit() else raw_oid.ljust(10)
    else:
        originator_id = "0000000001"

    if len(items) >= _MAX_8_DIGIT_COUNT:
        raise ValueError("CPA 005 batch exceeds maximum item count")

    fcn = "0001"
    julian_date = execution_date.strftime("0%y%j")
    data_centre = "00000"

    # Logical Record A (Header, 1464 ASCII bytes)
    rec_a = (
        "A"
        + "000000001"
        + originator_id
        + fcn
        + julian_date
        + data_centre
        + (" " * 20)
        + "CAD"
        + (" " * 1406)
    )
    assert len(rec_a) == 1464

    lines: list[str] = [rec_a]
    orig_short_name = _fixed_ascii_left(originator.name, 15)
    orig_long_name = _fixed_ascii_left(originator.name, 30)

    segments: list[str] = []
    total_credit_cents = 0

    for item in items:
        label = f"payee for bill #{item.bill_id}"
        payee_inst_transit = _validate_ca_bank_id(item.bank_id, label=label)
        payee_acct = _validate_ca_account(item.account_number, label=label)
        cents = _to_cents(item.amount, label=label)
        if cents >= _MAX_10_DIGIT_CENTS:
            raise ValueError(f"{label} amount exceeds CPA 005 10-digit cent maximum")
        total_credit_cents += cents

        payee_name = _fixed_ascii_left(item.vendor_name, 30)
        cross_ref = _fixed_ascii_left(item.reference or item.invoice_number, 19)
        sundry = _fixed_ascii_left(item.invoice_number, 15)

        # 240-byte payment segment
        seg = (
            "450"  # CPA transaction code: Accounts Payable
            + f"{cents:010d}"
            + julian_date
            + payee_inst_transit
            + payee_acct
            + ("0" * 22)  # Item trace number
            + "000"  # Stored transaction type
            + orig_short_name
            + payee_name
            + orig_long_name
            + originator_id
            + cross_ref
            + orig_inst_transit
            + orig_acct
            + sundry
            + (" " * 22)  # Filler
            + "  "  # Settlement code
            + ("0" * 11)  # Invalid data element ID
        )
        assert len(seg) == 240
        segments.append(seg)

    if total_credit_cents >= _MAX_14_DIGIT_CENTS:
        raise ValueError("CPA 005 batch total exceeds 14-digit cent maximum")

    # Pack up to 6 × 240-byte segments per Logical Record C (24 + 6*240 = 1464)
    record_seq = 2
    blank_seg = " " * 240
    for idx in range(0, len(segments), 6):
        chunk = segments[idx : idx + 6]
        padded_chunk = chunk + [blank_seg] * (6 - len(chunk))
        rec_c = "C" + f"{record_seq:09d}" + originator_id + fcn + "".join(padded_chunk)
        assert len(rec_c) == 1464
        lines.append(rec_c)
        record_seq += 1

    # Logical Record Z (Trailer, 1464 ASCII bytes)
    rec_z = (
        "Z"
        + f"{record_seq:09d}"
        + originator_id
        + fcn
        + ("0" * 14)  # Debit total cents
        + ("0" * 8)  # Debit count
        + f"{total_credit_cents:014d}"
        + f"{len(items):08d}"
        + (" " * 1396)
    )
    assert len(rec_z) == 1464
    lines.append(rec_z)

    encoded_lines = [line.encode("ascii") for line in lines]
    assert all(len(b) == 1464 for b in encoded_lines)
    payload = b"\r\n".join(encoded_lines) + b"\r\n"

    safe_prop = sanitize_filename_token(property_id)
    filename = f"ap-batch-{safe_prop}-{execution_date.strftime('%Y%m%d')}.cpa005.txt"
    return payload, filename, "text/plain; charset=ascii"


# --- Eurozone SEPA ISO 20022 pain.001.001.03 XML -----------------------------


def render_sepa_pain001(
    originator: BatchOriginator,
    items: Sequence[BatchPaymentItem],
    execution_date: date,
    *,
    property_id: str = "property",
    created_at: datetime | None = None,
) -> tuple[bytes, str, str]:
    """Render an ISO 20022 SEPA Credit Transfer `pain.001.001.03` XML document.

    Returns `(payload_bytes, safe_filename, media_type)`.
    """
    _require_nonempty_items_and_originator(originator, items)
    debtor_iban = validate_iban(originator.account_number, label="originator IBAN")
    debtor_bic = _validate_optional_bic(originator.bic, label="originator")
    debtor_name = _sepa_text(originator.name, max_len=70, fallback="ORIGINATOR")

    # SEPA SCT defaults to EUR (BatchOriginator dataclass defaults to USD).
    raw_ccy = (originator.currency or "EUR").strip().upper()
    currency = "EUR" if raw_ccy == "USD" else raw_ccy
    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValueError("originator currency must be a 3-letter ISO code")

    validated_rows: list[tuple[BatchPaymentItem, str, str | None, Decimal, str, str]] = []
    ctrl_sum = _ZERO
    hash_seed_parts = [property_id, execution_date.isoformat()]

    for item in items:
        label = f"payee for bill #{item.bill_id}"
        creditor_iban = validate_iban(item.account_number, label=f"{label} IBAN")
        creditor_bic = _validate_optional_bic(item.bic, label=label)
        amt = _quantize_positive(item.amount, label=label)
        ctrl_sum += amt
        creditor_name = _sepa_text(item.vendor_name, max_len=70, fallback=f"VENDOR {item.bill_id}")
        remittance = _sepa_text(
            item.reference or item.invoice_number,
            max_len=140,
            fallback=f"BILL {item.bill_id}",
        )
        validated_rows.append(
            (item, creditor_iban, creditor_bic, amt, creditor_name, remittance)
        )
        hash_seed_parts.append(f"{item.bill_id}:{amt:.2f}")

    safe_prop = sanitize_filename_token(property_id)
    digest = hashlib.sha256("|".join(hash_seed_parts).encode("utf-8")).hexdigest()[:8].upper()
    date_compact = execution_date.strftime("%Y%m%d")
    msg_id = _sepa_text(f"OH-{safe_prop[:12]}-{date_compact}-{digest}", max_len=35)
    pmt_inf_id = _sepa_text(f"PMT-{safe_prop[:12]}-{date_compact}-{digest[:6]}", max_len=35)
    now_utc = (created_at or datetime.now(UTC)).astimezone(UTC)
    nb_of_txs = str(len(validated_rows))
    ctrl_sum_str = f"{ctrl_sum:.2f}"

    def _sub(parent: ET.Element, tag: str, text: str | None = None) -> ET.Element:
        elem = ET.SubElement(parent, f"{{{_PAIN001_NS}}}{tag}")
        if text is not None:
            elem.text = text
        return elem

    ET.register_namespace("", _PAIN001_NS)
    doc = ET.Element(f"{{{_PAIN001_NS}}}Document")
    initn = _sub(doc, "CstmrCdtTrfInitn")

    # GrpHdr
    grp_hdr = _sub(initn, "GrpHdr")
    _sub(grp_hdr, "MsgId", msg_id)
    _sub(grp_hdr, "CreDtTm", now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"))
    _sub(grp_hdr, "NbOfTxs", nb_of_txs)
    _sub(grp_hdr, "CtrlSum", ctrl_sum_str)
    initg_pty = _sub(grp_hdr, "InitgPty")
    _sub(initg_pty, "Nm", debtor_name)

    # PmtInf
    pmt_inf = _sub(initn, "PmtInf")
    _sub(pmt_inf, "PmtInfId", pmt_inf_id)
    _sub(pmt_inf, "PmtMtd", "TRF")
    _sub(pmt_inf, "BtchBookg", "true")
    _sub(pmt_inf, "NbOfTxs", nb_of_txs)
    _sub(pmt_inf, "CtrlSum", ctrl_sum_str)

    pmt_tp_inf = _sub(pmt_inf, "PmtTpInf")
    svc_lvl = _sub(pmt_tp_inf, "SvcLvl")
    _sub(svc_lvl, "Cd", "SEPA")

    _sub(pmt_inf, "ReqdExctnDt", execution_date.isoformat())

    dbtr = _sub(pmt_inf, "Dbtr")
    _sub(dbtr, "Nm", debtor_name)

    dbtr_acct = _sub(pmt_inf, "DbtrAcct")
    dbtr_acct_id = _sub(dbtr_acct, "Id")
    _sub(dbtr_acct_id, "IBAN", debtor_iban)
    _sub(dbtr_acct, "Ccy", currency)

    dbtr_agt = _sub(pmt_inf, "DbtrAgt")
    dbtr_fin_inst = _sub(dbtr_agt, "FinInstnId")
    if debtor_bic is not None:
        _sub(dbtr_fin_inst, "BIC", debtor_bic)
    else:
        othr = _sub(dbtr_fin_inst, "Othr")
        _sub(othr, "Id", "NOTPROVIDED")

    _sub(pmt_inf, "ChrgBr", "SLEV")

    # CdtTrfTxInf entries
    for item, creditor_iban, creditor_bic, amt, creditor_name, remittance in validated_rows:
        tx = _sub(pmt_inf, "CdtTrfTxInf")
        pmt_id = _sub(tx, "PmtId")
        e2e = _sepa_text(f"BILL-{item.bill_id}-{item.invoice_number}", max_len=35)
        _sub(pmt_id, "EndToEndId", e2e)

        amt_el = _sub(tx, "Amt")
        instd_amt = _sub(amt_el, "InstdAmt", f"{amt:.2f}")
        instd_amt.set("Ccy", currency)

        if creditor_bic is not None:
            cdtr_agt = _sub(tx, "CdtrAgt")
            cdtr_fin_inst = _sub(cdtr_agt, "FinInstnId")
            _sub(cdtr_fin_inst, "BIC", creditor_bic)

        cdtr = _sub(tx, "Cdtr")
        _sub(cdtr, "Nm", creditor_name)

        cdtr_acct = _sub(tx, "CdtrAcct")
        cdtr_acct_id = _sub(cdtr_acct, "Id")
        _sub(cdtr_acct_id, "IBAN", creditor_iban)

        rmt_inf = _sub(tx, "RmtInf")
        _sub(rmt_inf, "Ustrd", remittance)

    ET.indent(doc, space="  ")
    xml_body = ET.tostring(doc, encoding="utf-8", xml_declaration=False)
    payload = b'<?xml version="1.0" encoding="UTF-8"?>\n' + xml_body + b"\n"

    filename = f"ap-batch-{safe_prop}-{date_compact}.pain001.xml"
    return payload, filename, "application/xml; charset=utf-8"


def render_ap_batch(
    fmt: ApBatchFormat,
    originator: BatchOriginator,
    items: Sequence[BatchPaymentItem],
    execution_date: date,
    *,
    property_id: str = "property",
) -> tuple[bytes, str, str]:
    """Dispatch AP batch file generation by rail format."""
    if fmt == "uk_bacs":
        return render_uk_bacs_csv(originator, items, execution_date, property_id=property_id)
    if fmt == "au_aba":
        return render_au_aba(originator, items, execution_date, property_id=property_id)
    if fmt == "ca_cpa005":
        return render_ca_cpa005(originator, items, execution_date, property_id=property_id)
    if fmt == "sepa_pain001":
        return render_sepa_pain001(originator, items, execution_date, property_id=property_id)
    raise ValueError(f"unsupported AP batch format: {fmt!r}")
