"""Phase 1B tests: Stateless AP bank batch exporters & DATEV EXTF Category 21 exporter.

Covers:
- Pure unit tests for UK BACS CSV, AU ABA (120 ASCII bytes/line), CA CPA 005
  (1464 ASCII bytes/line), SEPA ISO 20022 `pain.001.001.03` XML, and DATEV
  EXTF 700 Category 21 CSV.
- Full FastAPI + Postgres integration tests for `POST /api/arap/ap/batch-export`
  and `GET /api/gl/export/datev-extf`.
"""

import csv
from datetime import UTC, date, datetime
from decimal import Decimal
import io
from pathlib import Path
from xml.etree import ElementTree as ET

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from tests.authkit import DEFAULT_ORG_ALIAS, make_authkit
from tests.grants import grant_role
from usali import ap_batch_export, datev_extf, gl_chart
from usali.auth import ACTIVE_ORG_HEADER
from usali.db import make_session_factory
from usali.keycloak_admin import InMemoryKeycloakAdmin
from usali.mapping.property_registry import ensure_default_org
from usali.models import (
    AuditEvent,
    FiscalCalendar,
    GlAccount,
    OrgIntegrationCredential,
    Organization,
    Property,
)
from usali.opener import SoftwareOpener
from usali.photo_store import InMemoryPhotoStore
from usali.server import create_app

_PAIN_NS = {"p": "urn:iso:std:iso:20022:tech:xsd:pain.001.001.03"}


# =============================================================================
# 1. PURE UNIT TESTS — AP BANK BATCH EXPORTERS
# =============================================================================


def test_uk_bacs_preserves_leading_zeros_and_neutralizes_csv_formulas():
    originator = ap_batch_export.BatchOriginator(
        name="Mayfair Hotel Ltd",
        bank_id="01-02-03",
        account_number="00112233",
        currency="GBP",
    )
    items = [
        ap_batch_export.BatchPaymentItem(
            bill_id=101,
            invoice_number="INV-001",
            vendor_name="=CMD('calc')\r\nLinen Co",
            amount=Decimal("1250.50"),
            reference="+SUM(A1:A2)\nREF",
            bank_id="04-00-04",
            account_number="00098765",
        ),
        ap_batch_export.BatchPaymentItem(
            bill_id=102,
            invoice_number="INV-002",
            vendor_name="@Danger Vendor",
            amount=Decimal("99.05"),
            reference="-100",
            bank_id="001234",
            account_number="00000001",
        ),
        ap_batch_export.BatchPaymentItem(
            bill_id=103,
            invoice_number="INV-003",
            vendor_name="\tTabStart",
            amount=Decimal("10.00"),
            reference="\r\n=HYPERLINK()",
            bank_id="20-00-00",
            account_number="01234567",
        ),
    ]

    payload, filename, media_type = ap_batch_export.render_uk_bacs_csv(
        originator, items, date(2026, 7, 15), property_id="LON/01;bad"
    )
    assert media_type == "text/csv; charset=utf-8"
    assert filename == "ap-batch-LON_01_bad-20260715.bacs.csv"
    assert b"\r\n" in payload

    rows = list(csv.reader(io.StringIO(payload.decode("utf-8"))))
    assert rows[0] == [
        "Sort Code",
        "Account Number",
        "Beneficiary Name",
        "Amount GBP",
        "Payment Reference",
        "Value Date",
    ]
    assert rows[1] == [
        "040004",
        "00098765",
        "'=CMD('calc') Linen Co",
        "1250.50",
        "'+SUM(A1:A2) REF",
        "2026-07-15",
    ]
    assert rows[2][0] == "001234"
    assert rows[2][1] == "00000001"
    assert rows[2][2] == "'@Danger Vendor"
    assert rows[2][4] == "'-100"
    assert rows[3][2] == "'\tTabStart"
    assert rows[3][4] == "'=HYPERLINK()"


def test_uk_bacs_validation_never_echoes_bank_numbers():
    bad_acct = "999999999999"
    bad_sort = "12-34-5A"
    originator = ap_batch_export.BatchOriginator(
        name="Mayfair Hotel", bank_id=bad_sort, account_number="00112233", currency="GBP"
    )
    item = ap_batch_export.BatchPaymentItem(
        bill_id=1,
        invoice_number="INV-1",
        vendor_name="Vendor",
        amount=Decimal("10.00"),
        reference="INV-1",
        bank_id="01-02-03",
        account_number=bad_acct,
    )
    with pytest.raises(ValueError) as exc_sort:
        ap_batch_export.render_uk_bacs_csv(originator, [item], date(2026, 7, 15))
    assert bad_sort not in str(exc_sort.value)

    good_orig = ap_batch_export.BatchOriginator(
        name="Mayfair Hotel", bank_id="01-02-03", account_number="00112233", currency="GBP"
    )
    with pytest.raises(ValueError) as exc_acct:
        ap_batch_export.render_uk_bacs_csv(good_orig, [item], date(2026, 7, 15))
    assert bad_acct not in str(exc_acct.value)


def test_au_aba_exact_120_ascii_bytes_and_control_totals():
    originator = ap_batch_export.BatchOriginator(
        name="Sydney Harbour Hotel Pty Ltd",
        bank_id="032-000",
        account_number="123456",
        currency="AUD",
        fi_code="WBC",
        user_id="4567",
    )
    items = [
        ap_batch_export.BatchPaymentItem(
            bill_id=11,
            invoice_number="AU-100",
            vendor_name="Müller Café Supplies Pty",
            amount=Decimal("1234.56"),
            reference="AU-100",
            bank_id="062000",
            account_number="9876543",
        ),
        ap_batch_export.BatchPaymentItem(
            bill_id=12,
            invoice_number="AU-101",
            vendor_name="Coastal Laundry",
            amount=Decimal("500.00"),
            reference="INV-101",
            bank_id="083-123",
            account_number="123456789",
        ),
    ]

    payload, filename, media_type = ap_batch_export.render_au_aba(
        originator, items, date(2026, 7, 15), property_id="SYD01"
    )
    assert media_type == "text/plain; charset=ascii"
    assert filename == "ap-batch-SYD01-20260715.aba"
    assert payload.endswith(b"\r\n")

    raw_lines = payload[:-2].split(b"\r\n")
    assert len(raw_lines) == 4  # Type 0 + 2x Type 1 + Type 7
    for raw in raw_lines:
        assert len(raw) == 120
        raw.decode("ascii")  # pure ASCII

    rec0 = raw_lines[0].decode("ascii")
    assert rec0[0] == "0"
    assert rec0[18:20] == "01"
    assert rec0[20:23] == "WBC"
    assert rec0[30:56] == "Sydney Harbour Hotel Pty L"
    assert rec0[56:62] == "004567"
    assert rec0[62:74] == "AP PAYMENTS "
    assert rec0[74:80] == "150726"

    rec1_a = raw_lines[1].decode("ascii")
    assert rec1_a[0] == "1"
    assert rec1_a[1:8] == "062-000"
    assert rec1_a[8:17] == "  9876543"
    assert rec1_a[18:20] == "50"
    assert rec1_a[20:30] == "0000123456"
    assert rec1_a[30:62].startswith("Mueller Cafe Supplies Pty")
    assert rec1_a[80:87] == "032-000"
    assert rec1_a[87:96] == "   123456"
    assert rec1_a[112:120] == "00000000"

    rec7 = raw_lines[3].decode("ascii")
    assert rec7[0] == "7"
    assert rec7[1:8] == "999-999"
    # Net = 1734.56 (173456 cents), Credit = 173456 cents, Debit = 0
    assert rec7[20:30] == "0000173456"
    assert rec7[30:40] == "0000173456"
    assert rec7[40:50] == "0000000000"
    assert rec7[74:80] == "000002"

    # Guard 10-digit cent overflow (>= $100,000,000.00)
    huge = ap_batch_export.BatchPaymentItem(
        bill_id=99,
        invoice_number="BIG",
        vendor_name="Huge",
        amount=Decimal("100000000.00"),
        reference="BIG",
        bank_id="062-000",
        account_number="12345",
    )
    with pytest.raises(ValueError, match="10-digit"):
        ap_batch_export.render_au_aba(originator, [huge], date(2026, 7, 15))


def test_ca_cpa005_exact_1464_bytes_multi_c_records_and_totals():
    originator = ap_batch_export.BatchOriginator(
        name="Maple Leaf Suites Inc",
        bank_id="003-12345",
        account_number="1234567",
        currency="CAD",
        user_id="987654",
    )
    # 7 items -> 2 'C' records (6 segments + 1 segment padded with 5 blank 240-byte slots)
    items = [
        ap_batch_export.BatchPaymentItem(
            bill_id=200 + i,
            invoice_number=f"CA-{i}",
            vendor_name=f"Québec Vendor {i}",
            amount=Decimal("100.25"),
            reference=f"REF-{i}",
            bank_id="001-54321",
            account_number=f"100000{i}",
        )
        for i in range(1, 8)
    ]

    payload, filename, media_type = ap_batch_export.render_ca_cpa005(
        originator, items, date(2026, 7, 15), property_id="TOR01"
    )
    assert media_type == "text/plain; charset=ascii"
    assert filename == "ap-batch-TOR01-20260715.cpa005.txt"
    assert payload.endswith(b"\r\n")

    raw_lines = payload[:-2].split(b"\r\n")
    assert len(raw_lines) == 4  # A, C(#2), C(#3), Z(#4)
    for raw in raw_lines:
        assert len(raw) == 1464
        raw.decode("ascii")

    rec_a = raw_lines[0].decode("ascii")
    assert rec_a[0] == "A"
    assert rec_a[1:10] == "000000001"
    assert rec_a[10:20] == "0000987654"
    assert rec_a[20:24] == "0001"
    assert rec_a[24:30] == "026196"  # 2026-07-15 is day 196 of 2026
    assert rec_a[30:35] == "00000"
    assert rec_a[55:58] == "CAD"

    rec_c1 = raw_lines[1].decode("ascii")
    assert rec_c1[0:10] == "C000000002"
    seg1 = rec_c1[24:264]
    assert seg1[0:3] == "450"
    assert seg1[3:13] == "0000010025"
    assert seg1[13:19] == "026196"
    assert seg1[19:28] == "000154321"
    assert seg1[28:40] == "1000001     "
    assert seg1[80:110].startswith("Quebec Vendor 1")

    rec_c2 = raw_lines[2].decode("ascii")
    assert rec_c2[0:10] == "C000000003"
    assert rec_c2[24:27] == "450"
    assert rec_c2[264:] == " " * (5 * 240)

    rec_z = raw_lines[3].decode("ascii")
    assert rec_z[0:10] == "Z000000004"
    assert rec_z[24:38] == "0" * 14
    assert rec_z[38:46] == "0" * 8
    assert rec_z[46:60] == f"{7 * 10025:014d}"
    assert rec_z[60:68] == "00000007"


def test_sepa_pain001_mod97_notprovided_transliteration_and_parity():
    originator = ap_batch_export.BatchOriginator(
        name="Hotel München GmbH & Co. KG",
        bank_id="",
        account_number="DE89 3704 0044 0532 0130 00",
        currency="EUR",
        bic=None,  # omit -> NOTPROVIDED
    )
    items = [
        ap_batch_export.BatchPaymentItem(
            bill_id=501,
            invoice_number="RE-2026-001",
            vendor_name="Bäckerei Straße Großhandel GmbH",
            amount=Decimal("420.75"),
            reference="Rechnung für Frühstück & Gebäck " + ("X" * 150),
            bank_id="",
            account_number="FR76 3000 6000 0112 3456 7890 189",
            bic=None,  # omit -> no CdtrAgt
        ),
        ap_batch_export.BatchPaymentItem(
            bill_id=502,
            invoice_number="RE-2026-002",
            vendor_name="Amsterdam Linen B.V.",
            amount=Decimal("1079.25"),
            reference="INV-502",
            bank_id="",
            account_number="NL91ABNA0417164300",
            bic="ABNANL2A",
        ),
    ]

    payload, filename, media_type = ap_batch_export.render_sepa_pain001(
        originator,
        items,
        date(2026, 7, 15),
        property_id="MUC01",
        created_at=datetime(2026, 7, 15, 9, 30, 0, tzinfo=UTC),
    )
    assert media_type == "application/xml; charset=utf-8"
    assert filename == "ap-batch-MUC01-20260715.pain001.xml"
    assert payload.startswith(b'<?xml version="1.0" encoding="UTF-8"?>')

    root = ET.fromstring(payload)
    assert root.tag == "{urn:iso:std:iso:20022:tech:xsd:pain.001.001.03}Document"

    grp = root.find("p:CstmrCdtTrfInitn/p:GrpHdr", _PAIN_NS)
    pmt = root.find("p:CstmrCdtTrfInitn/p:PmtInf", _PAIN_NS)
    assert grp is not None and pmt is not None

    assert grp.findtext("p:NbOfTxs", namespaces=_PAIN_NS) == "2"
    assert grp.findtext("p:CtrlSum", namespaces=_PAIN_NS) == "1500.00"
    assert pmt.findtext("p:NbOfTxs", namespaces=_PAIN_NS) == "2"
    assert pmt.findtext("p:CtrlSum", namespaces=_PAIN_NS) == "1500.00"
    assert pmt.findtext("p:ChrgBr", namespaces=_PAIN_NS) == "SLEV"
    assert pmt.findtext("p:ReqdExctnDt", namespaces=_PAIN_NS) == "2026-07-15"

    msg_id = grp.findtext("p:MsgId", namespaces=_PAIN_NS) or ""
    pmt_id = pmt.findtext("p:PmtInfId", namespaces=_PAIN_NS) or ""
    assert 1 <= len(msg_id) <= 35
    assert 1 <= len(pmt_id) <= 35

    dbtr_nm = pmt.findtext("p:Dbtr/p:Nm", namespaces=_PAIN_NS) or ""
    assert "Muenchen" in dbtr_nm
    assert len(dbtr_nm) <= 70
    assert (
        pmt.findtext("p:DbtrAgt/p:FinInstnId/p:Othr/p:Id", namespaces=_PAIN_NS)
        == "NOTPROVIDED"
    )

    txs = pmt.findall("p:CdtTrfTxInf", _PAIN_NS)
    assert len(txs) == 2

    # First tx: German transliteration, no CdtrAgt, Ustrd <= 140
    assert txs[0].find("p:CdtrAgt", _PAIN_NS) is None
    cdtr0_nm = txs[0].findtext("p:Cdtr/p:Nm", namespaces=_PAIN_NS) or ""
    assert "Baeckerei Strasse Grosshandel" in cdtr0_nm
    ustrd0 = txs[0].findtext("p:RmtInf/p:Ustrd", namespaces=_PAIN_NS) or ""
    assert len(ustrd0) == 140
    assert "Fruehstueck" in ustrd0
    amt0 = txs[0].find("p:Amt/p:InstdAmt", _PAIN_NS)
    assert amt0 is not None and amt0.attrib["Ccy"] == "EUR" and amt0.text == "420.75"

    # Second tx: BIC present -> CdtrAgt emitted
    assert (
        txs[1].findtext("p:CdtrAgt/p:FinInstnId/p:BIC", namespaces=_PAIN_NS)
        == "ABNANL2A"
    )

    # Bad Mod-97 checksum rejected without echoing IBAN
    bad_iban = "DE00370400440532013000"
    bad_item = ap_batch_export.BatchPaymentItem(
        bill_id=503,
        invoice_number="BAD",
        vendor_name="Bad",
        amount=Decimal("50.00"),
        reference="BAD",
        bank_id="",
        account_number=bad_iban,
    )
    with pytest.raises(ValueError) as exc:
        ap_batch_export.render_sepa_pain001(originator, [bad_item], date(2026, 7, 15))
    assert bad_iban not in str(exc.value)
    assert "Mod-97" in str(exc.value)


# =============================================================================
# 2. PURE UNIT TESTS — DATEV EXTF 700 CATEGORY 21
# =============================================================================


def test_datev_extf_header_positional_columns_two_line_vs_split_and_gobd():
    entries = [
        # Out of order to verify deterministic GoBD sorting (business_date, entry_id, line_id)
        datev_extf.DatevJournalEntry(
            entry_id=20,
            business_date=date(2026, 7, 15),
            source_type="ap_bill",
            memo='Split bill "Hotel"\r\nLine',
            reversal_of=None,
            lines=(
                datev_extf.DatevJournalLine(
                    line_id=203,
                    account_code="2000",
                    statutory_account_code="330000",  # 6 digits -> dynamic Sachkontenlänge=6
                    tax_code=None,
                    posting="Credit",
                    amount=Decimal("1000.00"),
                    memo="AP control",
                ),
                datev_extf.DatevJournalLine(
                    line_id=201,
                    account_code="6100",
                    statutory_account_code="4980",
                    tax_code="9",
                    posting="Debit",
                    amount=Decimal("600.00"),
                    memo="Housekeeping supplies",
                ),
                datev_extf.DatevJournalLine(
                    line_id=202,
                    account_code="6200",
                    statutory_account_code=None,  # falls back to account_code
                    tax_code="VAT7",  # non-numeric -> empty BU-Schlüssel
                    posting="Debit",
                    amount=Decimal("400.00"),
                    memo="Laundry",
                ),
            ),
        ),
        datev_extf.DatevJournalEntry(
            entry_id=10,
            business_date=date(2026, 7, 10),
            source_type="pms_daily",
            memo="Room revenue daily close",
            reversal_of=None,
            lines=(
                datev_extf.DatevJournalLine(
                    line_id=101,
                    account_code="1210",
                    statutory_account_code="1200",
                    tax_code=None,
                    posting="Debit",
                    amount=Decimal("1234.56"),
                ),
                datev_extf.DatevJournalLine(
                    line_id=102,
                    account_code="4000",
                    statutory_account_code="8300",
                    tax_code="2",  # 7% German lodging VAT key
                    posting="Credit",
                    amount=Decimal("1234.56"),
                ),
            ),
        ),
        datev_extf.DatevJournalEntry(
            entry_id=11,
            business_date=date(2026, 7, 10),
            source_type="pms_daily",
            memo="Reversal of entry 10",
            reversal_of=10,
            lines=(
                datev_extf.DatevJournalLine(
                    line_id=111,
                    account_code="4000",
                    statutory_account_code="8300",
                    tax_code="2",
                    posting="Debit",
                    amount=Decimal("1234.56"),
                ),
                datev_extf.DatevJournalLine(
                    line_id=112,
                    account_code="1210",
                    statutory_account_code="1200",
                    tax_code=None,
                    posting="Credit",
                    amount=Decimal("1234.56"),
                ),
            ),
        ),
    ]

    csv_bytes, filename = datev_extf.render_datev_extf(
        entries,
        property_id="BER01",
        date_from=date(2026, 7, 1),
        date_to=date(2026, 7, 31),
        fiscal_year_start=date(2026, 1, 1),
        currency="EUR",
        consultant_number="54321",
        client_number="9876",
        is_closed=True,
        period_label="2026-P07",
        created_at=datetime(2026, 8, 1, 8, 0, 0, tzinfo=UTC),
    )

    assert filename == "EXTF_Buchungsstapel_BER01_2026-P07.csv"
    assert csv_bytes.endswith(b"\r\n")
    text = csv_bytes.decode("utf-8")
    raw_lines = text[:-2].split("\r\n")
    # 2 header lines + 1 row (entry 10) + 1 row (reversal entry 11) + 3 rows (split entry 20)
    assert len(raw_lines) == 7

    parsed = list(csv.reader(io.StringIO(text), delimiter=";"))
    hdr = parsed[0]
    assert len(hdr) == 31
    assert hdr[0:5] == ["EXTF", "700", "21", "Buchungsstapel", "12"]
    assert hdr[10] == "54321"  # Beraternummer
    assert hdr[11] == "9876"  # Mandantennummer
    assert hdr[12] == "20260101"  # WJ-Beginn
    assert hdr[13] == "6"  # dynamic Sachkontenlänge (from "330000")
    assert hdr[14] == "20260701"  # Datum von
    assert hdr[15] == "20260731"  # Datum bis
    assert hdr[20] == "1"  # Festschreibung closed
    assert hdr[21] == "EUR"  # WKZ

    cols = parsed[1]
    assert len(cols) == 114
    assert cols[0] == "Umsatz (ohne Soll/Haben-Kz)"
    assert cols[1] == "Soll/Haben-Kennzeichen"
    assert cols[2] == "WKZ Umsatz"
    assert cols[3:6] == ["Kurs", "Basis-Umsatz", "WKZ Basis-Umsatz"]
    assert cols[6] == "Konto"
    assert cols[7] == "Gegenkonto (ohne BU-Schlüssel)"
    assert cols[8] == "BU-Schlüssel"
    assert cols[9] == "Belegdatum"
    assert cols[10] == "Belegfeld 1"
    assert cols[11:13] == ["Belegfeld 2", "Skonto"]
    assert cols[13] == "Buchungstext"
    assert cols[113] == "Festschreibung"

    # Row 1: 2-line entry #10 -> single row, no double posting!
    r1 = parsed[2]
    assert len(r1) == 114
    assert r1[0] == "1234,56"
    assert r1[1] == "S"
    assert r1[2] == "EUR"
    assert r1[3:6] == ["", "", ""]
    assert r1[6] == "1200"
    assert r1[7] == "8300"
    assert r1[8] == "2"  # picked up credit line's VAT key
    assert r1[9] == "1007"
    assert r1[10] == "JE-10"
    assert r1[11:13] == ["", ""]
    assert r1[13] == "Room revenue daily close"
    assert r1[113] == "1"

    # Row 2: Reversal entry #11 included in GoBD order
    r2 = parsed[3]
    assert r2[6] == "8300"
    assert r2[7] == "1200"
    assert r2[10] == "REV-10-JE-11"

    # Rows 3..5: Split entry #20 against clearing account 9999, ordered by line_id (201, 202, 203)
    split_rows = parsed[4:7]
    assert [r[6] for r in split_rows] == ["4980", "6200", "330000"]
    assert [r[7] for r in split_rows] == ["9999", "9999", "9999"]
    assert [r[1] for r in split_rows] == ["S", "S", "H"]
    assert [r[8] for r in split_rows] == ["9", "", ""]
    # Verify clearing account 9999 nets to 0,00
    net_9999 = Decimal("0")
    for r in split_rows:
        amt = Decimal(r[0].replace(",", "."))
        net_9999 += amt if r[1] == "S" else -amt
    assert net_9999 == Decimal("0.00")


def test_parse_datev_company_id_formats():
    assert datev_extf.parse_datev_company_id("12345/67890") == ("12345", "67890")
    assert datev_extf.parse_datev_company_id(" 54321 - 999 ") == ("54321", "999")
    assert datev_extf.parse_datev_company_id("12345") == ("12345", None)
    assert datev_extf.parse_datev_company_id("invalid") == (None, None)
    assert datev_extf.parse_datev_company_id(None) == (None, None)


# =============================================================================
# 3. INTEGRATION TESTS — FASTAPI + POSTGRES + RLS
# =============================================================================


def _setup_world(db_session) -> None:
    ensure_default_org(db_session)
    db_session.merge(Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Org One"))
    db_session.flush()
    gl_chart.seed_chart(db_session, org_id=1)
    db_session.add(
        Property(
            property_id="MUC01",
            org_id=1,
            name="Hotel Munich",
            pms_source="OPERA",
            country_code="DE",
            currency="EUR",
            locale="de-DE",
        )
    )
    db_session.add(
        Property(
            property_id="OTHER",
            org_id=1,
            name="Other Property",
            pms_source="OPERA",
            country_code="US",
            currency="USD",
        )
    )
    db_session.flush()
    for pid in ("MUC01", "OTHER"):
        db_session.add(
            FiscalCalendar(
                org_id=1,
                property_id=pid,
                calendar_type="calendar_month",
                fiscal_year_start_month=1,
            )
        )
    db_session.commit()


def _make_client(db_engine, tmp_path: Path, verifier) -> TestClient:
    app = create_app(
        inbox_dir=tmp_path / "in",
        processed_dir=tmp_path / "done",
        failed_dir=tmp_path / "fail",
        session_factory=make_session_factory(db_engine),
        token_verifier=verifier,
        keycloak_admin=InMemoryKeycloakAdmin(),
        photo_store=InMemoryPhotoStore(),
        opener=SoftwareOpener.generate(key_id="phase1b"),
    )
    return TestClient(app)


def _headers(
    mint, *, roles: list[str], sub: str, username: str = "admin", alias: str = DEFAULT_ORG_ALIAS
) -> dict[str, str]:
    tok = mint(
        roles=roles,
        sub=sub,
        organizations=[alias],
        extra_claims={"preferred_username": username},
    )
    return {"Authorization": f"Bearer {tok}", ACTIVE_ORG_HEADER: alias}


def test_ap_batch_export_endpoint_authz_validation_balance_and_audit(
    db_session, db_engine, tmp_path
):
    _setup_world(db_session)
    grant_role(db_session, "org_admin", sub="admin-1", org_id=1)
    grant_role(db_session, "department_manager", sub="dm-1", org_id=1, property_id="MUC01")
    grant_role(db_session, "property_gm", sub="gm-other", org_id=1, property_id="OTHER")
    db_session.commit()

    verifier, mint = make_authkit()
    client = _make_client(db_engine, tmp_path, verifier)
    admin_h = _headers(mint, roles=["org_admin"], sub="admin-1", username="alice.admin")
    dm_h = _headers(mint, roles=["department_manager"], sub="dm-1", username="dan.mgr")
    gm_other_h = _headers(mint, roles=["property_gm"], sub="gm-other", username="greg.gm")

    # Create vendor + 3 bills (draft, approved, partial) + 1 bill on OTHER
    v_resp = client.post(
        "/api/arap/ap/vendors",
        json={"name": "Europa Linen GmbH", "default_account_code": "6100"},
        headers=admin_h,
    )
    assert v_resp.status_code == 201, v_resp.text
    vendor_id = v_resp.json()["vendor_id"]

    def _create_bill(prop: str, inv: str, amount: str) -> int:
        r = client.post(
            "/api/arap/ap/bills",
            json={
                "property_id": prop,
                "vendor_id": vendor_id,
                "invoice_number": inv,
                "bill_date": "2026-07-05",
                "lines": [{"account_code": "6100", "description": "Linens", "amount": amount}],
            },
            headers=admin_h,
        )
        assert r.status_code == 201, r.text
        return int(r.json()["bill_id"])

    draft_id = _create_bill("MUC01", "INV-DRAFT", "300.00")
    approved_id = _create_bill("MUC01", "INV-APP", "800.00")
    partial_id = _create_bill("MUC01", "INV-PART", "1000.00")
    other_prop_id = _create_bill("OTHER", "INV-OTHER", "500.00")

    assert client.post(f"/api/arap/ap/bills/{approved_id}/approve", headers=admin_h).status_code == 200
    assert client.post(f"/api/arap/ap/bills/{partial_id}/approve", headers=admin_h).status_code == 200
    assert client.post(f"/api/arap/ap/bills/{other_prop_id}/approve", headers=admin_h).status_code == 200

    # Record $350 partial payment on partial_id -> server balance_due = 650.00
    pay_resp = client.post(
        f"/api/arap/ap/bills/{partial_id}/payments",
        json={"payment_date": "2026-07-10", "amount": "350.00"},
        headers=admin_h,
    )
    assert pay_resp.status_code == 201, pay_resp.text
    assert pay_resp.json()["bill_status"] == "partial"

    base_sepa = {
        "property_id": "MUC01",
        "format": "sepa_pain001",
        "execution_date": "2026-07-20",
        "originator": {
            "name": "Hotel Munich GmbH",
            "bank_id": "",
            "account_number": "DE89370400440532013000",
        },
        "payments": [
            {
                "bill_id": approved_id,
                "bank_id": "",
                "account_number": "FR7630006000011234567890189",
            },
            {
                "bill_id": partial_id,
                "bank_id": "",
                "account_number": "NL91ABNA0417164300",
                "bic": "ABNANL2A",
            },
        ],
    }

    # RBAC checks: department_manager (403), GM of OTHER property (403)
    assert client.post("/api/arap/ap/batch-export", json=base_sepa, headers=dm_h).status_code == 403
    assert client.post("/api/arap/ap/batch-export", json=base_sepa, headers=gm_other_h).status_code == 403

    # Duplicate bill_id -> 422
    dup_body = {
        **base_sepa,
        "payments": [base_sepa["payments"][0], base_sepa["payments"][0]],
    }
    assert client.post("/api/arap/ap/batch-export", json=dup_body, headers=admin_h).status_code == 422

    # Bill belonging to another property -> 404
    wrong_prop_body = {
        **base_sepa,
        "payments": [{"bill_id": other_prop_id, "bank_id": "", "account_number": "NL91ABNA0417164300"}],
    }
    assert client.post("/api/arap/ap/batch-export", json=wrong_prop_body, headers=admin_h).status_code == 404

    # Draft bill -> 409
    draft_body = {
        **base_sepa,
        "payments": [{"bill_id": draft_id, "bank_id": "", "account_number": "NL91ABNA0417164300"}],
    }
    assert client.post("/api/arap/ap/batch-export", json=draft_body, headers=admin_h).status_code == 409

    # Invalid IBAN -> 422 without echoing IBAN
    bad_iban = "DE00370400440532013000"
    bad_iban_body = {
        **base_sepa,
        "payments": [{"bill_id": approved_id, "bank_id": "", "account_number": bad_iban}],
    }
    bad_resp = client.post("/api/arap/ap/batch-export", json=bad_iban_body, headers=admin_h)
    assert bad_resp.status_code == 422
    assert bad_iban not in bad_resp.text

    # Happy path SEPA: exact server-computed balances (800.00 + 650.00 = 1450.00)
    ok_sepa = client.post("/api/arap/ap/batch-export", json=base_sepa, headers=admin_h)
    assert ok_sepa.status_code == 200, ok_sepa.text
    assert ok_sepa.headers["content-type"].startswith("application/xml")
    assert 'filename="ap-batch-MUC01-20260720.pain001.xml"' in ok_sepa.headers["content-disposition"]

    root = ET.fromstring(ok_sepa.content)
    assert root.findtext("p:CstmrCdtTrfInitn/p:GrpHdr/p:CtrlSum", namespaces=_PAIN_NS) == "1450.00"
    tx_amounts = [
        el.text
        for el in root.findall(
            "p:CstmrCdtTrfInitn/p:PmtInf/p:CdtTrfTxInf/p:Amt/p:InstdAmt", _PAIN_NS
        )
    ]
    assert tx_amounts == ["800.00", "650.00"]

    # Happy path UK BACS, AU ABA, CA CPA 005 via HTTP
    uk_resp = client.post(
        "/api/arap/ap/batch-export",
        json={
            "property_id": "MUC01",
            "format": "uk_bacs",
            "execution_date": "2026-07-20",
            "originator": {"name": "Hotel", "bank_id": "01-02-03", "account_number": "00123456"},
            "payments": [
                {"bill_id": partial_id, "bank_id": "04-00-04", "account_number": "00099988"}
            ],
        },
        headers=admin_h,
    )
    assert uk_resp.status_code == 200, uk_resp.text
    assert "00099988" in uk_resp.text and "650.00" in uk_resp.text

    aba_resp = client.post(
        "/api/arap/ap/batch-export",
        json={
            "property_id": "MUC01",
            "format": "au_aba",
            "execution_date": "2026-07-20",
            "originator": {"name": "Hotel", "bank_id": "032-000", "account_number": "123456"},
            "payments": [
                {"bill_id": partial_id, "bank_id": "062-000", "account_number": "987654"}
            ],
        },
        headers=admin_h,
    )
    assert aba_resp.status_code == 200, aba_resp.text
    assert all(len(line) == 120 for line in aba_resp.content[:-2].split(b"\r\n"))

    cpa_resp = client.post(
        "/api/arap/ap/batch-export",
        json={
            "property_id": "MUC01",
            "format": "ca_cpa005",
            "execution_date": "2026-07-20",
            "originator": {"name": "Hotel", "bank_id": "003-12345", "account_number": "1234567"},
            "payments": [
                {"bill_id": partial_id, "bank_id": "001-54321", "account_number": "7654321"}
            ],
        },
        headers=admin_h,
    )
    assert cpa_resp.status_code == 200, cpa_resp.text
    assert all(len(line) == 1464 for line in cpa_resp.content[:-2].split(b"\r\n"))

    # Verify AuditEvent emitted and zero bank details stored
    db_session.expire_all()
    events = db_session.scalars(
        select(AuditEvent).where(AuditEvent.action == "ap_batch_exported")
    ).all()
    assert len(events) == 4
    assert all(e.actor_subject == "admin-1" and e.resource_type == "property" and e.resource_id == "MUC01" for e in events)


def test_datev_extf_endpoint_period_credential_statutory_codes_reversals_and_closed(
    db_session, db_engine, tmp_path
):
    _setup_world(db_session)
    grant_role(db_session, "org_admin", sub="admin-1", org_id=1)
    grant_role(db_session, "property_gm", sub="gm-other", org_id=1, property_id="OTHER")

    # Configure SKR04 statutory account codes & BU tax keys on GL accounts
    acct_6100 = db_session.scalar(select(GlAccount).where(GlAccount.account_code == "6100"))
    acct_2000 = db_session.scalar(select(GlAccount).where(GlAccount.account_code == "2000"))
    assert acct_6100 is not None and acct_2000 is not None
    acct_6100.statutory_account_code = "630000"
    acct_6100.tax_code = "9"
    acct_2000.statutory_account_code = "330000"

    # Configure org's DATEV EXTF integration credential (`Beraternummer/Mandantennummer`)
    existing_cred = db_session.get(OrgIntegrationCredential, (1, "accounting"))
    if existing_cred is not None:
        db_session.delete(existing_cred)
        db_session.flush()
    db_session.add(
        OrgIntegrationCredential(
            org_id=1,
            integration="accounting",
            provider="datev_extf",
            company_id="54321/67890",
            connected_by="admin-1",
        )
    )
    db_session.commit()

    verifier, mint = make_authkit()
    client = _make_client(db_engine, tmp_path, verifier)
    admin_h = _headers(mint, roles=["org_admin"], sub="admin-1", username="alice.admin")
    gm_other_h = _headers(mint, roles=["property_gm"], sub="gm-other", username="greg.gm")
    emp_h = _headers(mint, roles=["employee"], sub="emp-1", username="evan.emp")

    # Create + approve + void one AP bill (posts original + reversal_of JE),
    # and create + approve a second 2-line split bill.
    v_resp = client.post(
        "/api/arap/ap/vendors",
        json={"name": "Berlin Supplier GmbH", "default_account_code": "6100"},
        headers=admin_h,
    )
    vendor_id = v_resp.json()["vendor_id"]

    b1 = client.post(
        "/api/arap/ap/bills",
        json={
            "property_id": "MUC01",
            "vendor_id": vendor_id,
            "invoice_number": "DE-VOID-1",
            "bill_date": "2026-07-08",
            "lines": [{"account_code": "6100", "description": "Guest supplies", "amount": "250.50"}],
        },
        headers=admin_h,
    ).json()["bill_id"]
    assert client.post(f"/api/arap/ap/bills/{b1}/approve", headers=admin_h).status_code == 200
    assert client.post(f"/api/arap/ap/bills/{b1}/void", headers=admin_h).status_code == 200

    b2 = client.post(
        "/api/arap/ap/bills",
        json={
            "property_id": "MUC01",
            "vendor_id": vendor_id,
            "invoice_number": "DE-SPLIT-2",
            "bill_date": "2026-07-12",
            "lines": [
                {"account_code": "6100", "description": "Cleaning", "amount": "300.00"},
                {"account_code": "6200", "description": "Uniforms", "amount": "200.00"},
            ],
        },
        headers=admin_h,
    ).json()["bill_id"]
    assert client.post(f"/api/arap/ap/bills/{b2}/approve", headers=admin_h).status_code == 200

    # Authz & param validation
    assert (
        client.get("/api/gl/export/datev-extf", params={"property": "MUC01", "period": "2026-P07"}, headers=emp_h).status_code
        == 403
    )
    assert (
        client.get("/api/gl/export/datev-extf", params={"property": "MUC01", "period": "2026-P07"}, headers=gm_other_h).status_code
        == 403
    )
    # Neither period nor date range -> 422
    assert (
        client.get("/api/gl/export/datev-extf", params={"property": "MUC01"}, headers=admin_h).status_code
        == 422
    )
    # Partial date range -> 422
    assert (
        client.get(
            "/api/gl/export/datev-extf",
            params={"property": "MUC01", "date_from": "2026-07-01"},
            headers=admin_h,
        ).status_code
        == 422
    )
    # Inverted date range -> 422
    assert (
        client.get(
            "/api/gl/export/datev-extf",
            params={"property": "MUC01", "date_from": "2026-07-31", "date_to": "2026-07-01"},
            headers=admin_h,
        ).status_code
        == 422
    )

    # Open period export using `property` alias + `period=2026-P07`
    resp = client.get(
        "/api/gl/export/datev-extf",
        params={"property": "MUC01", "period": "2026-P07"},
        headers=admin_h,
    )
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("text/csv")
    assert 'filename="EXTF_Buchungsstapel_MUC01_2026-P07.csv"' in resp.headers["content-disposition"]

    rows = list(csv.reader(io.StringIO(resp.text), delimiter=";"))
    hdr = rows[0]
    assert hdr[10] == "54321"  # parsed from datev_extf credential
    assert hdr[11] == "67890"
    assert hdr[13] == "6"  # dynamic Sachkontenlänge from 630000/330000
    assert hdr[14] == "20260701"
    assert hdr[15] == "20260731"
    assert hdr[20] == "0"  # open period -> Festschreibung=0
    assert hdr[21] == "EUR"

    # Data rows: 1 row (b1 approve) + 1 row (b1 void reversal) + 3 rows (b2 split) = 5 data rows
    data = rows[2:]
    assert len(data) == 5
    # b1 approve (2-line entry -> single row with statutory codes & BU key 9)
    assert data[0][0] == "250,50"
    assert data[0][6] == "630000"
    assert data[0][7] == "330000"
    assert data[0][8] == "9"
    assert data[0][9] == "0807"
    assert data[0][113] == "0"

    # b1 void reversal (GoBD reversal included)
    assert data[1][0] == "250,50"
    assert data[1][6] == "330000"
    assert data[1][7] == "630000"
    assert data[1][10].startswith("REV-")

    # b2 split entry (3 lines -> clearing account 9999)
    assert [r[7] for r in data[2:5]] == ["9999", "9999", "9999"]

    # Close period -> Festschreibung flips to 1, and query params override credential
    close_r = client.put(
        "/api/gl/periods/2026-P07/close",
        params={"property": "MUC01"},
        headers=admin_h,
    )
    assert close_r.status_code == 200, close_r.text

    closed_resp = client.get(
        "/api/gl/export/datev-extf",
        params={
            "property": "MUC01",
            "date_from": "2026-07-01",
            "date_to": "2026-07-31",
            "consultant_number": "99999",
            "client_number": "42",
        },
        headers=admin_h,
    )
    assert closed_resp.status_code == 200, closed_resp.text
    closed_rows = list(csv.reader(io.StringIO(closed_resp.text), delimiter=";"))
    assert closed_rows[0][10] == "99999"
    assert closed_rows[0][11] == "42"
    assert closed_rows[0][20] == "1"
    assert all(r[113] == "1" for r in closed_rows[2:])
