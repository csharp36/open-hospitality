"""Phase 0A unit & integration tests: locale/currency formatting, parsing,
multi-currency AI grounding, packet rendering headers, property config API
create/patch/currency-lock, and portfolio mixed-currency alignment."""

from __future__ import annotations

import io
import zipfile
from datetime import date
from decimal import Decimal

import defusedxml.ElementTree as ET
import pdfplumber
import pytest
from openpyxl import load_workbook

from tests.authkit import DEFAULT_ORG_ALIAS, make_authkit
from tests.test_property_config_api import _admin_headers, _client
from usali import gl_chart, locale_fmt, normalize, notifications, packet, packet_render, portfolio
from usali.llm_provider import verify_grounding
from usali.models import (
    IngestBatch,
    JournalEntry,
    JournalLine,
    Organization,
    PmsDailyFinancialStage,
    PmsDailyStatisticStage,
    Property,
    RoomInventory,
    UsaliFinancialFact,
    UsaliStatisticFact,
)


# =============================================================================
# 1. locale_fmt.py
# =============================================================================


def test_currency_symbol_and_header_unit():
    assert locale_fmt.currency_symbol("USD") == "$"
    assert locale_fmt.currency_symbol("cad") == "CA$"
    assert locale_fmt.currency_symbol("GBP") == "£"
    assert locale_fmt.currency_symbol("EUR") == "€"
    assert locale_fmt.currency_symbol("AUD") == "A$"
    assert locale_fmt.currency_symbol("NZD") == "NZ$"
    assert locale_fmt.currency_symbol("CHF") == "CHF "
    assert locale_fmt.currency_symbol("INR") == "₹"
    assert locale_fmt.currency_symbol("AED") == "AED "
    assert locale_fmt.currency_symbol("JPY") == "JPY "

    assert locale_fmt.currency_header_unit("USD") == "$"
    assert locale_fmt.currency_header_unit("GBP") == "£"
    assert locale_fmt.currency_header_unit("EUR") == "€"
    assert locale_fmt.currency_header_unit("CAD") == "CAD"
    assert locale_fmt.currency_header_unit("AUD") == "AUD"
    assert locale_fmt.currency_header_unit("CHF") == "CHF"
    assert locale_fmt.currency_header_unit("AED") == "AED"


def test_fmt_money_international_locales():
    # US / UK / CA / AU / NZ / AE prefix formats
    assert locale_fmt.fmt_money(Decimal("1234.56"), currency="USD", locale="en-US") == "$1,234.56"
    assert locale_fmt.fmt_money(Decimal("-1234.56"), currency="USD", locale="en-US") == "-$1,234.56"
    assert locale_fmt.fmt_money(Decimal("1234.56"), currency="USD", locale="en-US", decimals=0) == "$1,235"
    assert locale_fmt.fmt_money(Decimal("9876.54"), currency="GBP", locale="en-GB") == "£9,876.54"
    assert locale_fmt.fmt_money(Decimal("-1234.56"), currency="GBP", locale="en-GB") == "-£1,234.56"
    assert locale_fmt.fmt_money(Decimal("1234.56"), currency="CAD", locale="en-CA") == "CA$1,234.56"
    assert locale_fmt.fmt_money(Decimal("-1234.56"), currency="CAD", locale="en-CA") == "-CA$1,234.56"
    assert locale_fmt.fmt_money(Decimal("1234.56"), currency="AUD", locale="en-AU") == "A$1,234.56"
    assert locale_fmt.fmt_money(Decimal("1234.56"), currency="NZD", locale="en-NZ") == "NZ$1,234.56"
    assert locale_fmt.fmt_money(Decimal("4500.00"), currency="AED", locale="en-AE") == "AED 4,500.00"

    # Swiss (de-CH / fr-CH / it-CH)
    assert locale_fmt.fmt_money(Decimal("1234.56"), currency="CHF", locale="de-CH") == "CHF 1'234.56"
    assert locale_fmt.fmt_money(Decimal("-1234.56"), currency="CHF", locale="fr-CH") == "-CHF 1'234.56"

    # Continental Europe (de-DE / fr-FR / es-ES / it-IT)
    assert locale_fmt.fmt_money(Decimal("1234.56"), currency="EUR", locale="de-DE") == "1.234,56 €"
    assert locale_fmt.fmt_money(Decimal("-1234.56"), currency="EUR", locale="de-DE") == "-1.234,56 €"
    assert locale_fmt.fmt_money(Decimal("1234.56"), currency="EUR", locale="de-DE", decimals=0) == "1.235 €"
    assert locale_fmt.fmt_money(Decimal("1234.56"), currency="EUR", locale="fr-FR") == "1 234,56 €"
    assert locale_fmt.fmt_money(Decimal("1234.56"), currency="EUR", locale="es-ES") == "1.234,56 €"

    # French Canada (fr-CA)
    assert locale_fmt.fmt_money(Decimal("1234.56"), currency="CAD", locale="fr-CA") == "1 234,56 $"
    assert locale_fmt.fmt_money(Decimal("-1234.56"), currency="CAD", locale="fr-CA") == "-1 234,56 $"

    # Indian lakh/crore grouping (en-IN)
    assert locale_fmt.fmt_money(Decimal("1234567.89"), currency="INR", locale="en-IN") == "₹12,34,567.89"
    assert locale_fmt.fmt_money(Decimal("-1234567.89"), currency="INR", locale="en-IN") == "-₹12,34,567.89"
    assert locale_fmt.fmt_money(Decimal("1234.50"), currency="INR", locale="en-IN") == "₹1,234.50"
    assert locale_fmt.fmt_money(Decimal("999.00"), currency="INR", locale="en-IN") == "₹999.00"


# =============================================================================
# 2. normalize.py (international amounts, paren amounts, dates)
# =============================================================================


def test_parse_amount_international_currencies_and_separators():
    # US defaults preserved
    assert normalize.parse_amount("$1,234.56") == Decimal("1234.56")
    assert normalize.parse_amount(" - ") == Decimal("0.00")
    assert normalize.parse_amount("") == Decimal("0.00")

    # Multi-char & international currency symbols
    assert normalize.parse_amount("CA$1,234.56") == Decimal("1234.56")
    assert normalize.parse_amount("A$987.65") == Decimal("987.65")
    assert normalize.parse_amount("NZ$543.21") == Decimal("543.21")
    assert normalize.parse_amount("£9,876.54") == Decimal("9876.54")
    assert normalize.parse_amount("AED 4,500.00") == Decimal("4500.00")
    assert normalize.parse_amount("₹12,34,567.89") == Decimal("1234567.89")

    # European dot-thousands, comma-decimal
    assert normalize.parse_amount("1.234,56 €", decimal_sep=",", thousands_sep=".") == Decimal("1234.56")
    assert normalize.parse_amount("-1.234,56 €", decimal_sep=",", thousands_sep=".") == Decimal("-1234.56")

    # French / Quebec space & NBSP thousands, comma-decimal
    assert normalize.parse_amount("1 234,56 $", decimal_sep=",", thousands_sep=" ") == Decimal("1234.56")
    assert normalize.parse_amount("1\u202f234,56\u00a0$", decimal_sep=",", thousands_sep=" ") == Decimal("1234.56")

    # Swiss apostrophe & curly apostrophe thousands
    assert normalize.parse_amount("CHF 1'234.56", decimal_sep=".", thousands_sep="'") == Decimal("1234.56")
    assert normalize.parse_amount("CHF 1’234.56", decimal_sep=".", thousands_sep="'") == Decimal("1234.56")


def test_parse_paren_amount_international_and_strict():
    # US strict path
    assert normalize.parse_paren_amount("(1,234.56)") == Decimal("-1234.56")
    assert normalize.parse_paren_amount("-1,234.56") == Decimal("-1234.56")
    with pytest.raises(ValueError):
        normalize.parse_paren_amount("(-1,234.56)")

    # European (dot thousands, comma decimal)
    assert normalize.parse_paren_amount("(1.234,56)", decimal_sep=",", thousands_sep=".") == Decimal("-1234.56")
    assert normalize.parse_paren_amount("-1.234,56", decimal_sep=",", thousands_sep=".") == Decimal("-1234.56")
    assert normalize.parse_paren_amount("1.234,56", decimal_sep=",", thousands_sep=".") == Decimal("1234.56")
    with pytest.raises(ValueError):
        normalize.parse_paren_amount("(-1.234,56)", decimal_sep=",", thousands_sep=".")

    # French (space / NBSP thousands, comma decimal)
    assert normalize.parse_paren_amount("(1 234,56)", decimal_sep=",", thousands_sep=" ") == Decimal("-1234.56")
    assert normalize.parse_paren_amount("(1\u00a0234,56)", decimal_sep=",", thousands_sep=" ") == Decimal("-1234.56")

    # Swiss (apostrophe thousands, dot decimal)
    assert normalize.parse_paren_amount("(1'234.56)", decimal_sep=".", thousands_sep="'") == Decimal("-1234.56")
    assert normalize.parse_paren_amount("(1’234.56)", decimal_sep=".", thousands_sep="'") == Decimal("-1234.56")


def test_parse_localized_date():
    # ISO accepted regardless of date_order
    for order in ("MDY", "DMY", "YMD"):
        assert normalize.parse_localized_date("2026-07-15", date_order=order) == date(2026, 7, 15)

    assert normalize.parse_localized_date("07/15/2026", date_order="MDY") == date(2026, 7, 15)
    assert normalize.parse_localized_date("07-15-26", date_order="MDY") == date(2026, 7, 15)
    assert normalize.parse_localized_date("15/07/2026", date_order="DMY") == date(2026, 7, 15)
    assert normalize.parse_localized_date("15.07.2026", date_order="DMY") == date(2026, 7, 15)
    assert normalize.parse_localized_date("15-07-26", date_order="DMY") == date(2026, 7, 15)
    assert normalize.parse_localized_date("2026/07/15", date_order="YMD") == date(2026, 7, 15)
    assert normalize.parse_localized_date("2026.07.15", date_order="YMD") == date(2026, 7, 15)

    with pytest.raises(ValueError):
        normalize.parse_localized_date("31/13/2026", date_order="DMY")


# =============================================================================
# 3. llm_provider.py multi-currency & locale grounding
# =============================================================================


def test_verify_grounding_accepts_international_currencies_and_locales():
    facts = {
        "swiss_rev": "1234.56",
        "uk_rev": "9876.54",
        "indian_rev": "1234567.89",
        "de_whole": "12345.00",
        "aed_rev": "4500.00",
        "cad_rev": "5432.10",
        "aud_rev": "123500.00",
        "occupancy": "0.8642",
        "dscr": "1.58",
    }
    prose = (
        "In 2026, Swiss revenue was CHF 1'234.56 (also CHF 1’234.56), "
        "German revenue was 1.234,56 € (MTD 12.345 €), "
        "Quebec revenue was 1 234,56 $ (or 1\u202f234,56 $), "
        "UK revenue was £9,876.54, Indian revenue was ₹12,34,567.89, "
        "UAE revenue was AED 4,500.00, Canadian revenue was CA$5,432.10, "
        "and Australian revenue reached A$123.5k. "
        "Occupancy hit 86,4% with DSCR of 1,58x."
    )
    ok, warnings = verify_grounding(prose, facts)
    assert ok is True, warnings
    assert warnings == []


def test_verify_grounding_rejects_unverified_international_tokens():
    facts = {"revenue": "1234.56", "occupancy": "0.80"}
    prose = (
        "Revenue was £5,555.55, German figure 1.999,99 €, Swiss CHF 9'999.00, "
        "Quebec 8 888,88 $, Indian ₹99,99,999.00, and occupancy 42,5%."
    )
    ok, warnings = verify_grounding(prose, facts)
    assert ok is False
    joined = "\n".join(warnings)
    for token in ("£5,555.55", "1.999,99 €", "CHF 9'999.00", "8 888,88 $", "₹99,99,999.00", "42,5%"):
        assert token in joined, f"expected warning for {token}, got {warnings}"


def test_verify_grounding_does_not_misparse_year_before_prefix_currency():
    facts = {"revenue": "100.00"}
    ok, warnings = verify_grounding("In 2026 $100.00 was posted.", facts)
    assert ok is True, warnings


# =============================================================================
# 4. packet_render.py GBP / EUR / CAD headers & executive summary
# =============================================================================


@pytest.mark.parametrize(
    ("currency", "locale", "expected_unit", "expected_summary_token"),
    [
        ("GBP", "en-GB", "£", "£24,500.00"),
        ("EUR", "de-DE", "€", "24.500,00 €"),
        ("CAD", "en-CA", "CAD", "CA$24,500.00"),
    ],
)
def test_packet_render_uses_property_currency_headers_and_keeps_raw_cells(
    currency: str, locale: str, expected_unit: str, expected_summary_token: str
):
    sos_sec: dict[str, object] = {
        "available": True,
        "basis": "journal",
        "total_operating_revenue": "24500.00",
        "misc_income_total": "0.00",
        "taxes_total": "1500.00",
        "settlements_total": "26000.00",
        "payroll_expense_total": "5000.00",
        "operated_departments": [
            {
                "sub_category": "Rooms",
                "total": "24500.00",
                "lines": [{"line_item": "Transient", "amount": "24500.00"}],
            }
        ],
        "misc_income": [],
        "taxes": [],
        "settlements": [],
    }
    stats_sec: dict[str, object] = {
        "available": True,
        "rooms_available": "100",
        "rooms_sold": "80",
        "occupancy_pct": "80.00",
        "adr": "306.25",
        "revpar": "245.00",
        "trevpar": "245.00",
        "room_revenue": "24500.00",
        "total_revenue": "24500.00",
        "goppar": "110.00",
        "gop_margin_pct": "44.90",
        "non_labor_cpor": "40.00",
        "total_cpor": "102.50",
    }
    summary = packet._build_executive_summary(
        property_name="International Hotel",
        from_date=date(2026, 7, 1),
        to_date=date(2026, 7, 31),
        sos=sos_sec,
        stats=stats_sec,
        variance=None,
        ar_ap=None,
        open_items=None,
        currency=currency,
        locale=locale,
    )
    assert any(expected_summary_token in b for b in summary), summary

    pkt: dict[str, object] = {
        "property_id": "INTL1",
        "property_name": "International Hotel",
        "pms_source": "OPERA",
        "currency": currency,
        "locale": locale,
        "from_date": "2026-07-01",
        "to_date": "2026-07-31",
        "generated_at": "2026-07-31T12:00:00Z",
        "sections": ["executive_summary", "operating_statement", "statistics"],
        "executive_summary": summary,
        "operating_statement": sos_sec,
        "statistics": stats_sec,
    }

    # XLSX
    wb = load_workbook(io.BytesIO(packet_render.render_xlsx(pkt)))
    sos_sheet = wb["Operating Statement"]
    assert sos_sheet.cell(row=1, column=2).value == f"Amount ({expected_unit})"
    assert sos_sheet.cell(row=2, column=2).value == "24500.00"
    stats_labels = [row[0] for row in wb["Statistics"].iter_rows(values_only=True)]
    assert f"ADR ({expected_unit})" in stats_labels
    assert f"RevPAR ({expected_unit})" in stats_labels
    assert f"GOPPAR ({expected_unit})" in stats_labels

    # PDF
    with pdfplumber.open(io.BytesIO(packet_render.render_pdf(pkt))) as pdf:
        pdf_text = "\n".join((p.extract_text() or "") for p in pdf.pages)
    assert f"Amount ({expected_unit})" in pdf_text
    assert f"ADR ({expected_unit})" in pdf_text
    assert "24500.00" in pdf_text

    # DOCX
    with zipfile.ZipFile(io.BytesIO(packet_render.render_docx(pkt))) as zf:
        docx_text = "".join(ET.fromstring(zf.read("word/document.xml")).itertext())
    assert f"Amount ({expected_unit})" in docx_text
    assert f"ADR ({expected_unit})" in docx_text
    assert "24500.00" in docx_text


# =============================================================================
# 5. Property Config API: create, patch, validation, 409 currency lock, & portfolio
# =============================================================================


def test_property_create_patch_validation_and_currency_lock(db_engine, db_session, tmp_path):
    db_session.merge(Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Global Org"))
    db_session.commit()
    gl_chart.seed_chart(db_session, org_id=1)
    db_session.commit()

    verifier, mint = make_authkit()
    c = _client(db_engine, tmp_path, verifier)
    h = _admin_headers(mint, db_session)

    # 1. Create UK property with international fields & >10 char wage_jurisdiction (20-char width)
    r_create = c.post(
        "/api/properties",
        json={
            "property_id": "LON1",
            "name": "Mayfair Grand Hotel",
            "pms_source": "opera",
            "wage_jurisdiction": "GB-ENGLAND-2026",
            "country_code": "gb",
            "currency": "gbp",
            "locale": "en-GB",
            "timezone": "Europe/London",
        },
        headers=h,
    )
    assert r_create.status_code == 201, r_create.text
    assert r_create.json() == {
        "property_id": "LON1",
        "name": "Mayfair Grand Hotel",
        "pms_source": "OPERA",
        "wage_jurisdiction": "GB-ENGLAND-2026",
        "country_code": "GB",
        "currency": "GBP",
        "locale": "en-GB",
        "timezone": "Europe/London",
        "total_rooms": None,
        "calendar_type": None,
        "fiscal_year_start_month": None,
        "kiosk_auth_mode": "pin",
        "biometric_enabled": False,
        "biometric_notice_version": None,
        "punch_photo_retention_days": 0,
        "biometric_cai_declaration_date": None,
    }

    # Verify GET /api/properties and GET /api/properties/LON1/config return the fields
    r_list = c.get("/api/properties", headers=h)
    assert r_list.status_code == 200
    lon_info = next(p for p in r_list.json() if p["property_id"] == "LON1")
    assert lon_info["country_code"] == "GB"
    assert lon_info["currency"] == "GBP"
    assert lon_info["locale"] == "en-GB"
    assert lon_info["timezone"] == "Europe/London"

    r_cfg = c.get("/api/properties/LON1/config", headers=h)
    assert r_cfg.status_code == 200
    assert r_cfg.json()["country_code"] == "GB"
    assert r_cfg.json()["currency"] == "GBP"
    assert r_cfg.json()["locale"] == "en-GB"
    assert r_cfg.json()["timezone"] == "Europe/London"

    # 2. Validation rejections on create / patch
    assert c.post(
        "/api/properties",
        json={"property_id": "BAD1", "name": "Bad", "pms_source": "OPERA", "country_code": "GBR"},
        headers=h,
    ).status_code == 422
    assert c.post(
        "/api/properties",
        json={"property_id": "BAD2", "name": "Bad", "pms_source": "OPERA", "currency": "US"},
        headers=h,
    ).status_code == 422
    assert c.post(
        "/api/properties",
        json={"property_id": "BAD3", "name": "Bad", "pms_source": "OPERA", "locale": "not a locale!"},
        headers=h,
    ).status_code == 422
    assert c.post(
        "/api/properties",
        json={"property_id": "BAD4", "name": "Bad", "pms_source": "OPERA", "timezone": "Mars/Olympus"},
        headers=h,
    ).status_code == 422

    # 3. PATCH currency succeeds when NO financial history exists
    r_patch_ok = c.patch(
        "/api/properties/LON1",
        json={
            "country_code": "IE",
            "currency": "EUR",
            "locale": "en-IE",
            "timezone": "Europe/Dublin",
        },
        headers=h,
    )
    assert r_patch_ok.status_code == 200, r_patch_ok.text
    assert r_patch_ok.json()["currency"] == "EUR"
    assert r_patch_ok.json()["country_code"] == "IE"
    assert r_patch_ok.json()["locale"] == "en-IE"
    assert r_patch_ok.json()["timezone"] == "Europe/Dublin"

    # 4. Seed a UsaliFinancialFact -> currency change MUST return 409 Conflict
    batch = IngestBatch(
        pms_source="OPERA",
        report_type="trial_balance",
        source_file="tb.pdf",
        file_hash="c" * 64,
        status="transformed",
        row_count=1,
    )
    db_session.add(batch)
    db_session.flush()
    stage = PmsDailyFinancialStage(
        property_id="LON1",
        pms_source="OPERA",
        report_type="trial_balance",
        business_date=date(2026, 7, 7),
        pms_trx_code="1000",
        pms_trx_desc="Room",
        raw_amount=100,
        room_count=1,
        source_file="tb.pdf",
        ingest_batch_id=batch.batch_id,
        row_hash="d" * 64,
    )
    db_session.add(stage)
    db_session.flush()
    db_session.add(
        UsaliFinancialFact(
            property_id="LON1",
            pms_source="OPERA",
            business_date=date(2026, 7, 7),
            usali_edition=12,
            usali_schedule_id=1,
            usali_major_category="Operated Departments",
            usali_sub_category="Rooms",
            usali_line_item="Room Revenue",
            amount=100,
            room_count=1,
            gl_account_code="4000",
            ingest_batch_id=batch.batch_id,
            stage_id=stage.stage_id,
        )
    )
    db_session.commit()

    r_lock = c.patch("/api/properties/LON1", json={"currency": "GBP"}, headers=h)
    assert r_lock.status_code == 409
    assert "EUR" in r_lock.json()["detail"]
    assert "GBP" in r_lock.json()["detail"]

    # Same currency + locale change still allowed when facts exist
    r_same = c.patch(
        "/api/properties/LON1",
        json={"currency": "EUR", "locale": "de-DE"},
        headers=h,
    )
    assert r_same.status_code == 200
    assert r_same.json()["locale"] == "de-DE"

    # 5. Also verify JournalEntry alone triggers 409 currency lock
    c.post(
        "/api/properties",
        json={
            "property_id": "TOR1",
            "name": "Toronto Harbour",
            "pms_source": "OPERA",
            "country_code": "CA",
            "currency": "CAD",
            "locale": "en-CA",
            "timezone": "America/Toronto",
        },
        headers=h,
    )
    je = JournalEntry(
        org_id=1,
        property_id="TOR1",
        business_date=date(2026, 7, 7),
        source_type="pms_daily",
        source_hash="je-lock-1",
        memo="Lock test",
        posted_by="test",
    )
    db_session.add(je)
    db_session.flush()
    db_session.add_all(
        [
            JournalLine(org_id=1, entry_id=je.entry_id, account_code="1000", posting="Debit", amount=Decimal("100.00")),
            JournalLine(org_id=1, entry_id=je.entry_id, account_code="4000", posting="Credit", amount=Decimal("100.00")),
        ]
    )
    db_session.commit()

    r_je_lock = c.patch("/api/properties/TOR1", json={"currency": "USD"}, headers=h)
    assert r_je_lock.status_code == 409
    assert "CAD" in r_je_lock.json()["detail"]


def test_portfolio_rollup_currencies_aligned_and_mixed(db_session):
    db_session.merge(Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Multi-Cur Org"))
    db_session.add_all(
        [
            Property(
                property_id="US1",
                org_id=1,
                name="US Hotel",
                pms_source="OPERA",
                country_code="US",
                currency="USD",
                locale="en-US",
            ),
            Property(
                property_id="US2",
                org_id=1,
                name="US Hotel Two",
                pms_source="OPERA",
                country_code="US",
                currency="USD",
                locale="en-US",
            ),
            Property(
                property_id="UK1",
                org_id=1,
                name="London Hotel",
                pms_source="OPERA",
                country_code="GB",
                currency="GBP",
                locale="en-GB",
            ),
        ]
    )
    db_session.commit()

    aligned = portfolio.portfolio_rollup(
        db_session,
        allowed_property_ids=["US1", "US2", "UK1"],
        requested_property_ids=["US1", "US2"],
        from_date=date(2026, 7, 1),
        to_date=date(2026, 7, 7),
    )
    assert aligned["currencies_aligned"] is True
    assert aligned["currency"] == "USD"
    for row in aligned["properties"]:  # type: ignore[union-attr]
        assert row["currency"] == "USD"
        assert row["locale"] == "en-US"

    mixed = portfolio.portfolio_rollup(
        db_session,
        allowed_property_ids=["US1", "US2", "UK1"],
        requested_property_ids=["US1", "UK1"],
        from_date=date(2026, 7, 1),
        to_date=date(2026, 7, 7),
    )
    assert mixed["currencies_aligned"] is False
    assert mixed["currency"] is None
    by_id = {r["property_id"]: r for r in mixed["properties"]}  # type: ignore[union-attr]
    assert by_id["US1"]["currency"] == "USD" and by_id["US1"]["locale"] == "en-US"
    assert by_id["UK1"]["currency"] == "GBP" and by_id["UK1"]["locale"] == "en-GB"


def test_daily_digest_formats_in_property_currency(db_session):
    db_session.merge(Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="UK Org"))
    db_session.add(
        Property(
            property_id="UKD1",
            org_id=1,
            name="Edinburgh Suites",
            pms_source="OPERA",
            country_code="GB",
            currency="GBP",
            locale="en-GB",
        )
    )
    db_session.flush()
    db_session.add(RoomInventory(property_id="UKD1", effective_date=date(2025, 1, 1), total_rooms=100))
    batch = IngestBatch(
        pms_source="OPERA",
        report_type="manager_flash",
        source_file="mf.pdf",
        file_hash="ukd1-fh",
        status="staged",
        row_count=2,
        error_count=0,
    )
    db_session.add(batch)
    db_session.flush()
    for code, val in (("ROOMS_OCCUPIED", Decimal("50")), ("ROOM_REVENUE", Decimal("10000.00"))):
        st = PmsDailyStatisticStage(
            property_id="UKD1",
            pms_source="OPERA",
            report_type="manager_flash",
            business_date=date(2026, 7, 7),
            metric_label=code,
            period_label="DAY",
            is_prior_year=False,
            value=val,
            source_file="mf.pdf",
            ingest_batch_id=batch.batch_id,
            row_hash=f"ukd1-{code}",
        )
        db_session.add(st)
        db_session.flush()
        db_session.add(
            UsaliStatisticFact(
                property_id="UKD1",
                pms_source="OPERA",
                business_date=date(2026, 7, 7),
                metric_code=code,
                period="DAY",
                is_prior_year=False,
                value=val,
                ingest_batch_id=batch.batch_id,
                stat_stage_id=st.stat_stage_id,
            )
        )
    db_session.commit()

    _subj, body, _redacted = notifications.build_daily_digest_message(
        db_session, property_id="UKD1", business_date=date(2026, 7, 7)
    )
    assert "ADR: £200.00" in body
    assert "RevPAR: £100.00" in body
