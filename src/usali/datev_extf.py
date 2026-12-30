"""Pure DATEV EXTF Format Version 700 / Category 21 (`Buchungsstapel`) exporter (Phase 1B).

Generates semicolon-delimited UTF-8 CSV with CRLF line endings conforming to
the official DATEV Buchungsstapel EXTF 700 specification:
- Line 1: 31-field EXTF metadata header (`"EXTF";700;21;"Buchungsstapel";12;...`)
- Line 2: Official positional column headers preserving all positional slots
  through column 114 (`Festschreibung`)
- Lines 3+: Posting rows in deterministic GoBD order `(business_date, entry_id, line_id)`
  including both original and `reversal_of` entries.
- 2-line balanced entries emit a single row (`Konto=debit`, `Gegenkonto=credit`, `S/H="S"`)
  to prevent double-posting; multi-line (>2 line) split entries emit one row per
  line against the clearing contra-account (`9999`) so the clearing account nets to `0,00`.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, ROUND_HALF_UP
import re
from typing import Literal

from usali.ap_batch_export import sanitize_filename_token

_ZERO = Decimal("0")
_Q2 = Decimal("0.01")
_DEFAULT_CONSULTANT = "1001"
_DEFAULT_CLIENT = "1"
_DEFAULT_CLEARING_ACCOUNT = "9999"

# Official DATEV EXTF Format 700 Category 21 (Version 12) positional column headers
# from column 1 through column 114 (`Festschreibung`). DATEV imports bind strictly
# by 1-based column index, so all empty positional slots (e.g. cols 4-6 between
# WKZ Umsatz and Konto, cols 12-13 between Belegfeld 1 and Buchungstext, and
# cols 15-113 before Festschreibung) are preserved in exact order.
DATEV_CATEGORY_21_COLUMNS: tuple[str, ...] = (
    "Umsatz (ohne Soll/Haben-Kz)",  # 1
    "Soll/Haben-Kennzeichen",  # 2
    "WKZ Umsatz",  # 3
    "Kurs",  # 4
    "Basis-Umsatz",  # 5
    "WKZ Basis-Umsatz",  # 6
    "Konto",  # 7
    "Gegenkonto (ohne BU-Schlüssel)",  # 8
    "BU-Schlüssel",  # 9
    "Belegdatum",  # 10
    "Belegfeld 1",  # 11
    "Belegfeld 2",  # 12
    "Skonto",  # 13
    "Buchungstext",  # 14
    "Postensperre",  # 15
    "Diverse Adressnummer",  # 16
    "Geschäftspartnerbank",  # 17
    "Sachverhalt",  # 18
    "Zinssperre",  # 19
    "Beleglink",  # 20
    "Beleginfo - Art 1",  # 21
    "Beleginfo - Inhalt 1",  # 22
    "Beleginfo - Art 2",  # 23
    "Beleginfo - Inhalt 2",  # 24
    "Beleginfo - Art 3",  # 25
    "Beleginfo - Inhalt 3",  # 26
    "Beleginfo - Art 4",  # 27
    "Beleginfo - Inhalt 4",  # 28
    "Beleginfo - Art 5",  # 29
    "Beleginfo - Inhalt 5",  # 30
    "Beleginfo - Art 6",  # 31
    "Beleginfo - Inhalt 6",  # 32
    "Beleginfo - Art 7",  # 33
    "Beleginfo - Inhalt 7",  # 34
    "Beleginfo - Art 8",  # 35
    "Beleginfo - Inhalt 8",  # 36
    "KOST1 - Kostenstelle",  # 37
    "KOST2 - Kostenstelle",  # 38
    "Kost-Menge",  # 39
    "EU-Land u. UStID",  # 40
    "EU-Steuersatz",  # 41
    "Abw. Versteuerungsart",  # 42
    "Sachverhalt L+L",  # 43
    "Funktionsergänzung L+L",  # 44
    "BU 49 Hauptfunktionstyp",  # 45
    "BU 49 Hauptfunktionsnummer",  # 46
    "BU 49 Funktionsergänzung",  # 47
    "Zusatzinformation - Art 1",  # 48
    "Zusatzinformation - Inhalt 1",  # 49
    "Zusatzinformation - Art 2",  # 50
    "Zusatzinformation - Inhalt 2",  # 51
    "Zusatzinformation - Art 3",  # 52
    "Zusatzinformation - Inhalt 3",  # 53
    "Zusatzinformation - Art 4",  # 54
    "Zusatzinformation - Inhalt 4",  # 55
    "Zusatzinformation - Art 5",  # 56
    "Zusatzinformation - Inhalt 5",  # 57
    "Zusatzinformation - Art 6",  # 58
    "Zusatzinformation - Inhalt 6",  # 59
    "Zusatzinformation - Art 7",  # 60
    "Zusatzinformation - Inhalt 7",  # 61
    "Zusatzinformation - Art 8",  # 62
    "Zusatzinformation - Inhalt 8",  # 63
    "Zusatzinformation - Art 9",  # 64
    "Zusatzinformation - Inhalt 9",  # 65
    "Zusatzinformation - Art 10",  # 66
    "Zusatzinformation - Inhalt 10",  # 67
    "Zusatzinformation - Art 11",  # 68
    "Zusatzinformation - Inhalt 11",  # 69
    "Zusatzinformation - Art 12",  # 70
    "Zusatzinformation - Inhalt 12",  # 71
    "Zusatzinformation - Art 13",  # 72
    "Zusatzinformation - Inhalt 13",  # 73
    "Zusatzinformation - Art 14",  # 74
    "Zusatzinformation - Inhalt 14",  # 75
    "Zusatzinformation - Art 15",  # 76
    "Zusatzinformation - Inhalt 15",  # 77
    "Zusatzinformation - Art 16",  # 78
    "Zusatzinformation - Inhalt 16",  # 79
    "Zusatzinformation - Art 17",  # 80
    "Zusatzinformation - Inhalt 17",  # 81
    "Zusatzinformation - Art 18",  # 82
    "Zusatzinformation - Inhalt 18",  # 83
    "Zusatzinformation - Art 19",  # 84
    "Zusatzinformation - Inhalt 19",  # 85
    "Zusatzinformation - Art 20",  # 86
    "Zusatzinformation - Inhalt 20",  # 87
    "Stück",  # 88
    "Gewicht",  # 89
    "Zahlweise",  # 90
    "Forderungsart",  # 91
    "Veranlagungsjahr",  # 92
    "Zugeordnete Fälligkeit",  # 93
    "Skontotyp",  # 94
    "Auftragsnummer",  # 95
    "Buchungstyp",  # 96
    "USt-Schlüssel (Anzahlungen)",  # 97
    "EU-Land (Anzahlungen)",  # 98
    "Sachverhalt L+L (Anzahlungen)",  # 99
    "EU-Steuersatz (Anzahlungen)",  # 100
    "Erlöskonto (Anzahlungen)",  # 101
    "Herkunft-Kz",  # 102
    "Buchungs GUID",  # 103
    "KOST-Datum",  # 104
    "SEPA-Mandatsreferenz",  # 105
    "Skontosperre",  # 106
    "Gesellschaftername",  # 107
    "Beteiligtennummer",  # 108
    "Identifikationsnummer",  # 109
    "Zeichnernummer",  # 110
    "Postensperre bis",  # 111
    "Bezeichnung SoBil-Sachverhalt",  # 112
    "Kennzeichen SoBil-Buchung",  # 113
    "Festschreibung",  # 114
)

assert len(DATEV_CATEGORY_21_COLUMNS) == 114
assert DATEV_CATEGORY_21_COLUMNS[2] == "WKZ Umsatz"
assert DATEV_CATEGORY_21_COLUMNS[6] == "Konto"
assert DATEV_CATEGORY_21_COLUMNS[10] == "Belegfeld 1"
assert DATEV_CATEGORY_21_COLUMNS[13] == "Buchungstext"
assert DATEV_CATEGORY_21_COLUMNS[113] == "Festschreibung"


@dataclass(frozen=True)
class DatevJournalLine:
    line_id: int
    account_code: str
    statutory_account_code: str | None
    tax_code: str | None
    posting: Literal["Debit", "Credit"]
    amount: Decimal
    memo: str | None = None


@dataclass(frozen=True)
class DatevJournalEntry:
    entry_id: int
    business_date: date
    source_type: str
    memo: str | None
    reversal_of: int | None
    lines: tuple[DatevJournalLine, ...]


def parse_datev_company_id(company_id: str | None) -> tuple[str | None, str | None]:
    """Parse `Beraternummer/Mandantennummer` from a DATEV `OrgIntegrationCredential.company_id`.

    Accepts delimiters `/`, `-`, `:`, or whitespace (e.g. `"12345/67890"`).
    Returns `(consultant_number, client_number)` where each component is `None` if absent/non-numeric.
    """
    if not company_id or not company_id.strip():
        return None, None
    parts = [p for p in re.split(r"[/:\-\s]+", company_id.strip()) if p]
    if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
        return parts[0], parts[1]
    if len(parts) == 1 and parts[0].isdigit():
        return parts[0], None
    return None, None


def _q2(amount: Decimal) -> Decimal:
    return amount.quantize(_Q2, rounding=ROUND_HALF_UP)


def _format_german_decimal(amount: Decimal) -> str:
    return f"{_q2(amount):.2f}".replace(".", ",")


def _clean_text(value: str, *, max_len: int) -> str:
    no_crlf = re.sub(r"[\r\n]+", " ", value)
    collapsed = re.sub(r" {2,}", " ", no_crlf).strip()
    return collapsed[:max_len]


def _quote(value: str) -> str:
    escaped = value.replace('"', '""')
    return f'"{escaped}"'


def _effective_account(line: DatevJournalLine) -> str:
    raw = (line.statutory_account_code or line.account_code).strip()
    return re.sub(r"[\r\n;]+", "", raw)


def _bu_schluessel(tax_code: str | None) -> str:
    if not tax_code:
        return ""
    cleaned = tax_code.strip()
    if cleaned.isdigit() and len(cleaned) <= 4:
        return cleaned
    return ""


def _validate_consultant(value: str | None) -> str:
    if value is None or not value.strip():
        return _DEFAULT_CONSULTANT
    cleaned = value.strip()
    if not re.fullmatch(r"[0-9]{4,7}", cleaned):
        raise ValueError("consultant_number (Beraternummer) must be 4 to 7 digits")
    return cleaned


def _validate_client(value: str | None) -> str:
    if value is None or not value.strip():
        return _DEFAULT_CLIENT
    cleaned = value.strip()
    if not re.fullmatch(r"[0-9]{1,5}", cleaned):
        raise ValueError("client_number (Mandantennummer) must be 1 to 5 digits")
    return cleaned


def _build_data_row(
    *,
    amount: Decimal,
    sh: Literal["S", "H"],
    currency: str,
    konto: str,
    gegenkonto: str,
    bu_key: str,
    belegdatum: str,
    belegfeld1: str,
    buchungstext: str,
    festschreibung: str,
) -> str:
    cells = [""] * len(DATEV_CATEGORY_21_COLUMNS)
    cells[0] = _format_german_decimal(amount)
    cells[1] = _quote(sh)
    cells[2] = _quote(currency)
    # cols 3, 4, 5 (0-based): Kurs, Basis-Umsatz, WKZ Basis-Umsatz -> empty positional slots
    cells[6] = konto
    cells[7] = gegenkonto
    cells[8] = bu_key
    cells[9] = belegdatum
    cells[10] = _quote(belegfeld1)
    # cols 11, 12 (0-based): Belegfeld 2, Skonto -> empty positional slots
    cells[13] = _quote(buchungstext)
    cells[113] = festschreibung
    return ";".join(cells)


def render_datev_extf(
    entries: Sequence[DatevJournalEntry],
    *,
    property_id: str,
    date_from: date,
    date_to: date,
    fiscal_year_start: date,
    currency: str = "EUR",
    consultant_number: str | None = None,
    client_number: str | None = None,
    is_closed: bool = False,
    period_label: str | None = None,
    clearing_account: str = _DEFAULT_CLEARING_ACCOUNT,
    created_at: datetime | None = None,
) -> tuple[bytes, str]:
    """Render posted GL journal entries as a DATEV EXTF 700 Category 21 CSV file.

    Returns `(csv_bytes, safe_filename)`.
    """
    if date_from > date_to:
        raise ValueError("date_from must be on or before date_to")

    berater = _validate_consultant(consultant_number)
    mandant = _validate_client(client_number)
    wkz = currency.strip().upper()
    if not re.fullmatch(r"[A-Z]{3}", wkz):
        raise ValueError("currency (WKZ) must be a 3-letter ISO code")

    clearing = clearing_account.strip()
    if not clearing or not clearing.isdigit():
        raise ValueError("clearing_account must be numeric")

    # Deterministic GoBD ordering: (business_date, entry_id, line_id)
    sorted_entries = sorted(entries, key=lambda e: (e.business_date, e.entry_id))

    festschreibung = "1" if is_closed else "0"
    used_accounts: list[str] = []
    data_rows: list[str] = []

    for entry in sorted_entries:
        sorted_lines = sorted(entry.lines, key=lambda ln: ln.line_id)
        non_zero = [ln for ln in sorted_lines if _q2(ln.amount) > _ZERO]
        if not non_zero:
            continue

        belegdatum = entry.business_date.strftime("%d%m")
        raw_doc_ref = (
            f"REV-{entry.reversal_of}-JE-{entry.entry_id}"
            if entry.reversal_of is not None
            else f"JE-{entry.entry_id}"
        )
        belegfeld1 = _clean_text(raw_doc_ref, max_len=36)

        # 2-line balanced entry -> 1 DATEV row (no double-posting)
        if len(non_zero) == 2:
            debits = [ln for ln in non_zero if ln.posting == "Debit"]
            credits = [ln for ln in non_zero if ln.posting == "Credit"]
            if (
                len(debits) == 1
                and len(credits) == 1
                and _q2(debits[0].amount) == _q2(credits[0].amount)
            ):
                dr_line = debits[0]
                cr_line = credits[0]
                konto = _effective_account(dr_line)
                gegenkonto = _effective_account(cr_line)
                used_accounts.extend((konto, gegenkonto))
                bu_key = _bu_schluessel(dr_line.tax_code) or _bu_schluessel(cr_line.tax_code)
                text_src = (
                    entry.memo or dr_line.memo or cr_line.memo or entry.source_type
                )
                buchungstext = _clean_text(text_src, max_len=60)
                data_rows.append(
                    _build_data_row(
                        amount=dr_line.amount,
                        sh="S",
                        currency=wkz,
                        konto=konto,
                        gegenkonto=gegenkonto,
                        bu_key=bu_key,
                        belegdatum=belegdatum,
                        belegfeld1=belegfeld1,
                        buchungstext=buchungstext,
                        festschreibung=festschreibung,
                    )
                )
                continue

        # Multi-line (>2 lines) split entry -> 1 row per line against clearing account
        used_accounts.append(clearing)
        for ln in non_zero:
            konto = _effective_account(ln)
            used_accounts.append(konto)
            sh: Literal["S", "H"] = "S" if ln.posting == "Debit" else "H"
            bu_key = _bu_schluessel(ln.tax_code)
            text_src = ln.memo or entry.memo or entry.source_type
            buchungstext = _clean_text(text_src, max_len=60)
            data_rows.append(
                _build_data_row(
                    amount=ln.amount,
                    sh=sh,
                    currency=wkz,
                    konto=konto,
                    gegenkonto=clearing,
                    bu_key=bu_key,
                    belegdatum=belegdatum,
                    belegfeld1=belegfeld1,
                    buchungstext=buchungstext,
                    festschreibung=festschreibung,
                )
            )

    # Dynamic Sachkontenlänge (4..8)
    max_acct_len = max((len(a) for a in used_accounts if a.isdigit()), default=4)
    sachkontenlaenge = max(4, min(8, max_acct_len))

    now_utc = (created_at or datetime.now(UTC)).astimezone(UTC)
    created_ts = now_utc.strftime("%Y%m%d%H%M%S") + f"{now_utc.microsecond // 1000:03d}"
    label_raw = (
        f"USALI GL {period_label}"
        if period_label
        else f"USALI GL {date_from.strftime('%Y%m%d')}-{date_to.strftime('%Y%m%d')}"
    )
    bezeichnung = _clean_text(label_raw, max_len=30)

    # Line 1: Official 31-field DATEV EXTF metadata header
    header_fields: list[str] = [
        _quote("EXTF"),  # 1: Format identifier
        "700",  # 2: Format version
        "21",  # 3: Data category (21 = Buchungsstapel)
        _quote("Buchungsstapel"),  # 4: Format name
        "12",  # 5: Category format version
        created_ts,  # 6: Erzeugt am (YYYYMMDDHHMMSSfff)
        "",  # 7: Importiert
        _quote("OH"),  # 8: Herkunft
        _quote("Open Hospitality"),  # 9: Exportiert von
        "",  # 10: Importiert von
        berater,  # 11: Beraternummer
        mandant,  # 12: Mandantennummer
        fiscal_year_start.strftime("%Y%m%d"),  # 13: WJ-Beginn
        str(sachkontenlaenge),  # 14: Sachkontenlänge
        date_from.strftime("%Y%m%d"),  # 15: Datum von
        date_to.strftime("%Y%m%d"),  # 16: Datum bis
        _quote(bezeichnung),  # 17: Bezeichnung
        "",  # 18: Diktatkürzel
        "1",  # 19: Buchungstyp (1 = Finanzbuchführung)
        "0",  # 20: Rechnungslegungszweck
        festschreibung,  # 21: Festschreibung
        _quote(wkz),  # 22: WKZ
        "",  # 23: Reserviert
        "",  # 24: Derivatskennzeichen
        "",  # 25: Reserviert
        "",  # 26: Reserviert
        "",  # 27: SKR
        "",  # 28: Branchen-Lösungs-Id
        "",  # 29: Reserviert
        "",  # 30: Reserviert
        "",  # 31: Anwendungsinformation
    ]
    assert len(header_fields) == 31

    line1 = ";".join(header_fields)
    line2 = ";".join(DATEV_CATEGORY_21_COLUMNS)

    all_lines = [line1, line2, *data_rows]
    csv_bytes = ("\r\n".join(all_lines) + "\r\n").encode("utf-8")

    safe_prop = sanitize_filename_token(property_id)
    period_token = sanitize_filename_token(
        period_label or f"{date_from.strftime('%Y%m%d')}_{date_to.strftime('%Y%m%d')}",
        fallback="export",
    )
    filename = f"EXTF_Buchungsstapel_{safe_prop}_{period_token}.csv"
    return csv_bytes, filename
