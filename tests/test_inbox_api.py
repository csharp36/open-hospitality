"""Tests for CMEK Inbox Archive (`InboxStore`), intake attachment capture,
conservative Safe Preview, and `/api/inbox` Admin API with FORCE-RLS.

Every HTTP test connects through `app_role_engine` (`usali_app` — no BYPASSRLS,
not the table owner) so FORCE ROW LEVEL SECURITY genuinely applies to
`inbox_item`, `ingest_batch`, `audit_event`, and all tenant tables.
"""

import io
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from email.message import EmailMessage
from pathlib import Path

import openpyxl
import pytest
from cryptography.exceptions import InvalidTag
from fastapi import Depends
from fastapi.testclient import TestClient
from google.api_core.exceptions import NotFound
from reportlab.pdfgen import canvas
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from tests.authkit import DEFAULT_ORG_ALIAS, make_authkit
from tests.grants import grant_role
from usali import intake
from usali.auth import (
    PLATFORM_SUPPORT,
    SUPPORT_GRANT_HEADER,
    _is_support_blocked_surface,
    require_active_org,
    require_operator,
)
from usali.config import Settings
from usali.db import make_session_factory
from usali.inbox_store import (
    GCSInboxStore,
    InboxBlobNotFound,
    InMemoryInboxStore,
    LocalInboxStore,
    decrypt_inbox_blob,
    encrypt_inbox_blob,
    inbox_key,
    inbox_store_from_settings,
    parse_org_from_inbox_key,
)
from usali.keycloak_admin import InMemoryKeycloakAdmin
from usali.mapping.loader import load_mappings
from usali.mapping.property_registry import ensure_default_org
from usali.mapping.schedules import seed_schedules
from usali.models import (
    AuditEvent,
    InboxItem,
    IngestBatch,
    IngestionCoverage,
    MappingException,
    Organization,
    PmsDailyFinancialStage,
    Property,
    PropertyDetectionAlias,
    UsaliFinancialFact,
)
from usali.opener import SoftwareOpener
from usali.photo_store import InMemoryPhotoStore
from usali.server import create_app

RIVAL_ALIAS = "rival-hotel-group"
ADMIN_A_SUB = "inbox-admin-a"
ADMIN_B_SUB = "inbox-admin-b"
ACCT_A_SUB = "inbox-acct-a"
GM_A_SUB = "inbox-gm-a"
SUPPORT_SUB = "inbox-support-1"

_PAN_VISA = "4111 1111 1111 1111"
_PAN_PLAIN = "4111111111111111"

_SAMPLE_TRIAL_BALANCE_XML = f"""<?xml version="1.0" encoding="UTF-8"?>
<TRIAL_BALANCE>
  <LIST_G_TRX_TYPE>
    <G_TRX_TYPE>
      <TRX_TYPE>REVENUE</TRX_TYPE>
      <LIST_G_TRX_CODE>
        <G_TRX_CODE>
          <TRX_DATE>23-DEC-26</TRX_DATE>
          <TRX_CODE>1000</TRX_CODE>
          <DESCRIPTION>Room Revenue card {_PAN_VISA}</DESCRIPTION>
          <TB_AMOUNT>1250.50</TB_AMOUNT>
        </G_TRX_CODE>
      </LIST_G_TRX_CODE>
    </G_TRX_TYPE>
  </LIST_G_TRX_TYPE>
</TRIAL_BALANCE>
""".encode()

_SAMPLE_MANAGER_XML = f"""<?xml version="1.0" encoding="UTF-8"?>
<MANAGER_REPORT>
  <RESORT>SJCES</RESORT>
  <LIST_G_LAST_YEAR_01>
    <G_LAST_YEAR_01>
      <LAST_YEAR_01>0</LAST_YEAR_01>
      <DESCRIPTION>Rooms Occupied {_PAN_PLAIN}</DESCRIPTION>
    </G_LAST_YEAR_01>
  </LIST_G_LAST_YEAR_01>
</MANAGER_REPORT>
""".encode()


def _make_pdf_bytes(lines: list[str]) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    y = 760
    for line in lines:
        c.drawString(40, y, line)
        y -= 18
    c.showPage()
    c.save()
    return buf.getvalue()


def _make_xlsx_bytes(rows: int = 60, sheet_name: str = "Report") -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = sheet_name
    ws.append(["Code", "Description", "Amount"])
    for idx in range(1, rows + 1):
        desc = f"Card {_PAN_VISA}" if idx == 1 else f"Line {idx}"
        ws.append([f"C{idx:03d}", desc, idx * 10.5])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _auth(token: str, **extra: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", **extra}


# =============================================================================
# 1. InboxStore tests (encryption, per-org isolation, strict key parsing)
# =============================================================================


def test_inbox_key_and_strict_org_parsing() -> None:
    ts = datetime(2026, 12, 24, 7, 1, 0, tzinfo=UTC)
    key = inbox_key(42, 7, "abcdef0123456789" * 4, ts)
    assert key == "inbox/org-42/2026/12/7-abcdef012345"
    assert parse_org_from_inbox_key(key) == 42


@pytest.mark.parametrize(
    "bad_key",
    [
        "",
        "org/1/file.xml",
        "inbox/org-0/2026/12/1-abcdef012345",
        "inbox/org--1/2026/12/1-abcdef012345",
        "inbox/org-abc/2026/12/1-abcdef012345",
        "inbox/org-1/",
        "inbox/org-1/../org-2/1-abcdef012345",
        "inbox/org-1/2026\\12/1-abcdef012345",
        "inbox/1/2026/12/1-abcdef012345",
        "unprefixed-key.xml",
    ],
)
def test_parse_org_from_inbox_key_refuses_malformed_and_never_falls_back(bad_key: str) -> None:
    with pytest.raises(ValueError):
        parse_org_from_inbox_key(bad_key)


def test_inbox_store_per_org_encryption_and_isolation(tmp_path: Path) -> None:
    ts = datetime(2026, 12, 24, 7, 0, 0, tzinfo=UTC)
    payload = b"<TRIAL_BALANCE>secret-revenue-12345</TRIAL_BALANCE>"
    key_org1 = inbox_key(1, 10, "a" * 64, ts)
    key_org2 = inbox_key(2, 10, "a" * 64, ts)

    mem = InMemoryInboxStore()
    mem.put(key_org1, payload)
    assert mem.get(key_org1) == payload
    raw_ct = mem.raw_ciphertext(key_org1)
    assert b"secret-revenue" not in raw_ct
    # Cross-org decryption with org 2's derived key MUST fail GCM tag check!
    with pytest.raises(InvalidTag):
        decrypt_inbox_blob(raw_ct, 2)
    assert decrypt_inbox_blob(raw_ct, 1) == payload

    # Local store round-trip + missing -> InboxBlobNotFound + delete
    local = LocalInboxStore(tmp_path / "archive")
    local.put(key_org2, payload)
    assert local.get(key_org2) == payload
    on_disk = (tmp_path / "archive" / key_org2).read_bytes()
    assert b"secret-revenue" not in on_disk
    with pytest.raises(InvalidTag):
        decrypt_inbox_blob(on_disk, 1)
    local.delete(key_org2)
    with pytest.raises(InboxBlobNotFound):
        local.get(key_org2)

    # Distinct keys for org 1 vs org 2 (never raw master for org 1)
    ct1 = encrypt_inbox_blob(payload, 1)
    ct2 = encrypt_inbox_blob(payload, 2)
    with pytest.raises(InvalidTag):
        decrypt_inbox_blob(ct1, 2)
    with pytest.raises(InvalidTag):
        decrypt_inbox_blob(ct2, 1)


def test_gcs_inbox_store_round_trip_and_not_found() -> None:
    storage_map: dict[str, bytes] = {}

    class _FakeBlob:
        def __init__(self, key: str) -> None:
            self._key = key

        def upload_from_string(self, data: bytes, content_type: str = "") -> None:
            _ = content_type
            storage_map[self._key] = data

        def download_as_bytes(self) -> bytes:
            if self._key not in storage_map:
                raise NotFound("missing")
            return storage_map[self._key]

        def delete(self) -> None:
            if self._key not in storage_map:
                raise NotFound("missing")
            del storage_map[self._key]

    class _FakeBucket:
        def blob(self, key: str) -> _FakeBlob:
            return _FakeBlob(key)

    class _FakeClient:
        def bucket(self, name: str) -> _FakeBucket:
            assert name == "test-cmek-bucket"
            return _FakeBucket()

    store = GCSInboxStore("test-cmek-bucket", client=_FakeClient())
    ts = datetime(2026, 12, 24, 7, 0, 0, tzinfo=UTC)
    key = inbox_key(5, 99, "b" * 64, ts)
    store.put(key, b"hello-opera-xml")
    assert b"hello-opera-xml" not in storage_map[key]
    assert store.get(key) == b"hello-opera-xml"
    store.delete(key)
    with pytest.raises(InboxBlobNotFound):
        store.get(key)
    # Idempotent delete
    store.delete(key)


def test_inbox_store_from_settings_selection(tmp_path: Path) -> None:
    local_cfg = Settings(photo_store_gcs_bucket="", inbox_store_dir=tmp_path / "arc")
    assert isinstance(inbox_store_from_settings(local_cfg), LocalInboxStore)
    gcs_cfg = Settings(photo_store_gcs_bucket="prod-bucket")
    assert isinstance(inbox_store_from_settings(gcs_cfg), GCSInboxStore)


# =============================================================================
# 2. intake.inbox_attachments_of & extract_subject_date tests
# =============================================================================


def test_inbox_attachments_of_captures_all_formats_and_excludes_inline_noise() -> None:
    msg = EmailMessage()
    msg["From"] = "opera@hotel.test"
    msg["To"] = "na-abc@intake.example.test"
    msg["Subject"] = "Night Audit 2026-12-23"
    msg.set_content("Plain body text.")
    msg.add_alternative("<html><body><p>HTML body</p></body></html>", subtype="html")

    # Small inline signature image (< 10 KB) -> MUST be excluded
    html_part = msg.get_body(preferencelist=("html",))
    assert html_part is not None
    html_part.add_related(
        b"\x89PNG\r\n\x1a\n" + b"\x00" * 500,
        maintype="image",
        subtype="png",
        cid="sig1",
        filename="logo.png",
    )

    # Real attachments across multiple formats -> ALL kept
    msg.add_attachment(
        b"<?xml version='1.0'?><TRIAL_BALANCE/>",
        maintype="application",
        subtype="xml",
        filename="trial_balance.xml",
    )
    msg.add_attachment(
        b"%PDF-1.4\nbody",
        maintype="application",
        subtype="pdf",
        filename="report.pdf",
    )
    msg.add_attachment(
        b"col1,col2\n1,2\n",
        maintype="text",
        subtype="csv",
        filename="notes.csv",
    )
    msg.add_attachment(
        b"\xde\xad\xbe\xef" * 10,
        maintype="application",
        subtype="octet-stream",
        filename="mystery.bin",
    )

    attachments, truncated = intake.inbox_attachments_of(msg.as_bytes(), limit=10)
    assert truncated is False
    assert [a.name for a in attachments] == [
        "trial_balance.xml",
        "report.pdf",
        "notes.csv",
        "mystery.bin",
    ]
    assert attachments[0].content_type == "application/xml"

    # Plain email without attachments yields empty list
    plain = EmailMessage()
    plain["From"] = "gm@hotel.test"
    plain["Subject"] = "Hello"
    plain.set_content("Just text.")
    assert intake.inbox_attachments_of(plain.as_bytes(), limit=10) == ([], False)

    # Limit enforcement sets truncated=True
    capped, is_trunc = intake.inbox_attachments_of(msg.as_bytes(), limit=2)
    assert len(capped) == 2
    assert is_trunc is True


@pytest.mark.parametrize(
    ("subject", "expected"),
    [
        ("Night Audit 2026-12-23 - OPERA", date(2026, 12, 23)),
        ("Trial Balance 12/23/2026", date(2026, 12, 23)),
        ("Manager Report 12-23-26", date(2026, 12, 23)),
        ("OPERA Export 23-DEC-26", date(2026, 12, 23)),
        ("OPERA Export 23-dec-2026", date(2026, 12, 23)),
        ("Reports for 1/5/2026", date(2026, 1, 5)),
        ("No date here at all", None),
        ("Bad calendar date 2026-02-30", None),
        ("Bad calendar date 99/99/2026", None),
        ("", None),
    ],
)
def test_extract_subject_date(subject: str, expected: date | None) -> None:
    assert intake.extract_subject_date(subject) == expected


# =============================================================================
# 3. Safe Preview tests (XML, PDF, XLSX, text, unknown, spoofed HTML, XXE, PAN)
# =============================================================================


def test_safe_preview_xml_pdf_xlsx_text_unknown_xxe_and_pan_masking() -> None:
    from usali.inbox_preview import build_safe_preview

    # 1. Valid OPERA Trial Balance XML (PAN masked + summary populated)
    p_tb = build_safe_preview(1, _SAMPLE_TRIAL_BALANCE_XML)
    assert p_tb["detected_format"] == "xml"
    assert p_tb["renderable"] is True
    assert p_tb["summary"]["root_tag"] == "TRIAL_BALANCE"  # type: ignore[index]
    assert p_tb["summary"]["detected_pms"] == "OPERA"  # type: ignore[index]
    assert p_tb["summary"]["detected_report_type"] == "trial_balance"  # type: ignore[index]
    assert p_tb["summary"]["detected_date"] == "2026-12-23"  # type: ignore[index]
    assert _PAN_VISA not in str(p_tb["text_preview"])
    assert "•••• 1111" in str(p_tb["text_preview"])

    # 2. Valid OPERA Manager Report XML (resort_code extracted + PAN masked)
    p_mgr = build_safe_preview(2, _SAMPLE_MANAGER_XML)
    assert p_mgr["detected_format"] == "xml"
    assert p_mgr["renderable"] is True
    assert p_mgr["summary"]["resort_code"] == "SJCES"  # type: ignore[index]
    assert p_mgr["summary"]["detected_report_type"] == "manager_flash"  # type: ignore[index]
    assert _PAN_PLAIN not in str(p_mgr["text_preview"])

    # 3. XXE / DOCTYPE XML refused
    xxe = b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><foo>&xxe;</foo>'
    p_xxe = build_safe_preview(3, xxe)
    assert p_xxe["detected_format"] == "xml"
    assert p_xxe["renderable"] is False
    assert p_xxe["text_preview"] is None
    assert "DOCTYPE" in str(p_xxe["refusal_reason"])

    # 4. Spoofed `.xml` carrying HTML/JS is NEVER treated as XML
    html_spoof = f"<html><body><script>alert('{_PAN_VISA}')</script></body></html>".encode()
    p_html = build_safe_preview(4, html_spoof)
    assert p_html["detected_format"] != "xml"
    assert _PAN_VISA not in str(p_html["text_preview"] or "")

    # 5. Unknown binary refused with magic_hex
    raw_bin = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\xff\xfe\x00\x01"
    p_bin = build_safe_preview(5, raw_bin)
    assert p_bin["detected_format"] == "unknown"
    assert p_bin["renderable"] is False
    assert p_bin["text_preview"] is None
    assert p_bin["magic_hex"] == raw_bin[:16].hex()
    assert p_bin["refusal_reason"]

    # 6. PDF preview extracts text, counts pages, masks PANs
    pdf_bytes = _make_pdf_bytes([f"Night Audit Guest Card {_PAN_VISA}", "Total Revenue 500.00"])
    p_pdf = build_safe_preview(6, pdf_bytes)
    assert p_pdf["detected_format"] == "pdf"
    assert p_pdf["renderable"] is True
    assert p_pdf["summary"]["page_count"] == 1  # type: ignore[index]
    assert "Total Revenue" in str(p_pdf["text_preview"])
    assert _PAN_VISA not in str(p_pdf["text_preview"])
    assert "•••• 1111" in str(p_pdf["text_preview"])

    # 7. XLSX preview caps at 50 rows and masks PANs in cells and sheet names
    xlsx_bytes = _make_xlsx_bytes(rows=60, sheet_name="AuditSheet")
    p_xlsx = build_safe_preview(7, xlsx_bytes)
    assert p_xlsx["detected_format"] == "xlsx"
    assert p_xlsx["renderable"] is True
    assert p_xlsx["truncated"] is True
    assert p_xlsx["text_preview"] is None
    table = p_xlsx["table_preview"]
    assert isinstance(table, dict)
    assert table["sheet_name"] == "AuditSheet"
    assert isinstance(table["rows"], list) and len(table["rows"]) == 50
    assert _PAN_VISA not in str(table)
    assert "•••• 1111" in str(table)
    assert p_xlsx["summary"]["sheet_names"] == ["AuditSheet"]  # type: ignore[index]

    # 8. Plain text preview masks PANs
    p_txt = build_safe_preview(8, f"hello {_PAN_VISA}\nline2".encode())
    assert p_txt["detected_format"] == "text"
    assert p_txt["renderable"] is True
    assert _PAN_VISA not in str(p_txt["text_preview"])
    assert "•••• 1111" in str(p_txt["text_preview"])


# =============================================================================
# 4. Admin Inbox API, RBAC, Support-Grant Read-Only, & FORCE-RLS tests
# =============================================================================


@pytest.fixture
def inbox_world(db_session: Session) -> dict[str, object]:
    """Two orgs, properties, aliases, mappings, and sample inbox items."""
    ensure_default_org(db_session)  # org 1 = pilot-hotel-group
    seed_schedules(db_session, "mapping/usali_schedules.yaml")
    load_mappings(db_session, "mapping/opera.yaml")

    db_session.add(
        Organization(org_id=2, name="Rival Hotel Group", kc_org_alias=RIVAL_ALIAS)
    )
    db_session.flush()
    db_session.add(
        Property(property_id="HIE_SV", org_id=1, name="Holiday Inn Express SV", pms_source="OPERA")
    )
    db_session.add(
        Property(property_id="BW_SV", org_id=1, name="Best Western SV", pms_source="AUTOCLERK")
    )
    db_session.add(
        Property(property_id="RIVAL1", org_id=2, name="Rival Hotel", pms_source="OPERA")
    )
    db_session.flush()
    db_session.add(
        PropertyDetectionAlias(
            org_id=1,
            property_id="HIE_SV",
            pms_source="OPERA",
            match_phrase="HOLIDAY INN & SUITES SAN JOSE",
        )
    )
    db_session.commit()

    grant_role(db_session, "org_admin", sub=ADMIN_A_SUB, org_id=1)
    grant_role(db_session, "org_admin", sub=ADMIN_B_SUB, org_id=2)
    grant_role(db_session, "accountant", sub=ACCT_A_SUB, org_id=1)
    grant_role(db_session, "property_gm", sub=GM_A_SUB, property_id="HIE_SV", org_id=1)
    return {}


def _make_client(
    app_role_engine: Engine,
    tmp_path: Path,
    verifier: object,
    inbox_store: InMemoryInboxStore,
) -> TestClient:
    from usali.inbox_api import router as inbox_router

    app = create_app(
        inbox_dir=tmp_path / "in",
        processed_dir=tmp_path / "p",
        failed_dir=tmp_path / "f",
        dist_dir=tmp_path / "no-dist",
        session_factory=make_session_factory(app_role_engine),
        token_verifier=verifier,  # type: ignore[arg-type]
        keycloak_admin=InMemoryKeycloakAdmin(),
        photo_store=InMemoryPhotoStore(),
        opener=SoftwareOpener.generate(key_id="inbox"),
    )
    app.state.inbox_store = inbox_store
    if not any(getattr(r, "path", "").startswith("/api/inbox") for r in app.routes):
        app.include_router(
            inbox_router,
            dependencies=[Depends(require_operator), Depends(require_active_org)],
        )
    return TestClient(app)


def test_paired_trial_balance_date_helper(
    db_session: Session, inbox_world: dict[str, object]
) -> None:
    from usali.inbox_api import archive_inbox_item, resolve_paired_trial_balance_date

    _ = inbox_world
    t0 = datetime(2026, 12, 24, 7, 0, 0, tzinfo=UTC)
    store = InMemoryInboxStore()

    archive_inbox_item(
        db_session,
        store,
        property_id="HIE_SV",
        channel="email",
        filename="tb.xml",
        data=_SAMPLE_TRIAL_BALANCE_XML,
        status="processed",
        detected_format="xml",
        pms_source="OPERA",
        report_type="trial_balance",
        business_date=date(2026, 12, 23),
        date_source="report_body",
        received_at=t0,
    )
    db_session.commit()

    # Within ±2 hours -> resolves paired date
    assert (
        resolve_paired_trial_balance_date(
            db_session, "HIE_SV", t0 + timedelta(minutes=2)
        )
        == date(2026, 12, 23)
    )
    # Outside ±2 hours -> None
    assert (
        resolve_paired_trial_balance_date(
            db_session, "HIE_SV", t0 + timedelta(hours=3)
        )
        is None
    )
    # Different property -> None
    assert (
        resolve_paired_trial_balance_date(
            db_session, "BW_SV", t0 + timedelta(minutes=2)
        )
        is None
    )


def test_inbox_api_list_detail_preview_reprocess_rbac_support_and_rls(
    app_role_engine: Engine,
    db_session: Session,
    tmp_path: Path,
    inbox_world: dict[str, object],
) -> None:
    from usali.inbox_api import archive_inbox_item

    _ = inbox_world
    store = InMemoryInboxStore()
    now = datetime(2026, 12, 24, 7, 0, 0, tzinfo=UTC)

    # Seed a processed batch with 1 mapped + 1 unmapped line for detail summary
    batch = IngestBatch(
        org_id=1,
        pms_source="OPERA",
        report_type="trial_balance",
        source_file="tb.xml",
        file_hash="1" * 64,
        status="transformed",
        row_count=2,
    )
    db_session.add(batch)
    db_session.flush()
    stage1 = PmsDailyFinancialStage(
        org_id=1,
        property_id="HIE_SV",
        pms_source="OPERA",
        report_type="trial_balance",
        business_date=date(2026, 12, 23),
        pms_trx_code="1000",
        pms_trx_desc="Room Revenue",
        raw_amount=Decimal("100.00"),
        source_file="tb.xml",
        ingest_batch_id=batch.batch_id,
        row_hash="r1",
    )
    stage2 = PmsDailyFinancialStage(
        org_id=1,
        property_id="HIE_SV",
        pms_source="OPERA",
        report_type="trial_balance",
        business_date=date(2026, 12, 23),
        pms_trx_code="9999",
        pms_trx_desc="Mystery Code",
        raw_amount=Decimal("25.00"),
        source_file="tb.xml",
        ingest_batch_id=batch.batch_id,
        row_hash="r2",
    )
    db_session.add_all([stage1, stage2])
    db_session.flush()
    db_session.add(
        UsaliFinancialFact(
            org_id=1,
            property_id="HIE_SV",
            pms_source="OPERA",
            business_date=date(2026, 12, 23),
            usali_edition=12,
            usali_schedule_id=1,
            usali_major_category="Operated Departments",
            usali_sub_category="Rooms",
            usali_line_item="Transient Rooms Revenue",
            amount=Decimal("100.00"),
            ingest_batch_id=batch.batch_id,
            stage_id=stage1.stage_id,
        )
    )
    db_session.add(
        MappingException(
            org_id=1,
            pms_source="OPERA",
            pms_trx_code="9999",
            pms_trx_desc="Mystery Code",
            stage_id=stage2.stage_id,
            raw_amount=Decimal("25.00"),
            business_date=date(2026, 12, 23),
            ingest_batch_id=batch.batch_id,
        )
    )
    db_session.add(
        IngestionCoverage(
            org_id=1,
            property_id="HIE_SV",
            business_date=date(2026, 12, 23),
            report_type="trial_balance",
        )
    )

    processed_item = archive_inbox_item(
        db_session,
        store,
        property_id="HIE_SV",
        channel="email",
        filename=f"tb-{_PAN_PLAIN}.xml",
        data=_SAMPLE_TRIAL_BALANCE_XML,
        status="processed",
        detected_format="xml",
        sender="opera@hie.test",
        subject=f"Night Audit {_PAN_VISA}",
        pms_source="OPERA",
        report_type="trial_balance",
        business_date=date(2026, 12, 23),
        date_source="report_body",
        batch_id=batch.batch_id,
        received_at=now,
    )
    # A failed item whose blob is an actual valid sample PDF so reprocess succeeds!
    sample_pdf_bytes = Path(
        "docs/reference/samples/Trial Balance 07.07.2026 - Opera.pdf"
    ).read_bytes()
    # Ensure property alias matches the sample Opera PDF ("Opera Property" / "Test Hotel" - check properties.yaml)
    failed_item = archive_inbox_item(
        db_session,
        store,
        property_id="HIE_SV",
        channel="upload",
        filename="failed_tb.pdf",
        data=sample_pdf_bytes,
        status="failed",
        detected_format="pdf",
        error_message="Temporary parse error",
        received_at=now + timedelta(minutes=1),
    )
    unsupported_item = archive_inbox_item(
        db_session,
        store,
        property_id="BW_SV",
        channel="email",
        filename="mystery.bin",
        data=b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR",
        status="unsupported",
        detected_format="unknown",
        error_message="Unrecognized binary format",
        received_at=now + timedelta(minutes=2),
    )
    # Org 2 item (for cross-org FORCE-RLS isolation test)
    rival_item = InboxItem(
        org_id=2,
        property_id="RIVAL1",
        channel="email",
        filename="rival.xml",
        detected_format="xml",
        byte_size=len(_SAMPLE_MANAGER_XML),
        sha256="f" * 64,
        status="processed",
        received_at=now,
        expires_at=now + timedelta(days=90),
    )
    db_session.add(rival_item)
    db_session.flush()
    rival_key = inbox_key(2, rival_item.item_id, rival_item.sha256, now)
    store.put(rival_key, _SAMPLE_MANAGER_XML)
    rival_item.gcs_object_key = rival_key
    db_session.commit()

    # PAN masking on stored metadata
    assert _PAN_PLAIN not in processed_item.filename
    assert _PAN_VISA not in (processed_item.subject or "")

    verifier, mint = make_authkit()
    client = _make_client(app_role_engine, tmp_path, verifier, store)

    admin_a = mint(roles=["org_admin"], sub=ADMIN_A_SUB, organizations=[DEFAULT_ORG_ALIAS])
    admin_b = mint(roles=["org_admin"], sub=ADMIN_B_SUB, organizations=[RIVAL_ALIAS])
    acct_a = mint(roles=["accountant"], sub=ACCT_A_SUB, organizations=[DEFAULT_ORG_ALIAS])
    gm_a = mint(roles=["property_gm"], sub=GM_A_SUB, organizations=[DEFAULT_ORG_ALIAS])
    support_tok = mint(roles=[PLATFORM_SUPPORT], sub=SUPPORT_SUB, organizations=None)

    # --- RBAC: non-org_admin refused on every endpoint ---
    for tok in (acct_a, gm_a):
        assert client.get("/api/inbox", headers=_auth(tok)).status_code == 403
        assert client.get(f"/api/inbox/{processed_item.item_id}", headers=_auth(tok)).status_code == 403
        assert client.get(f"/api/inbox/{processed_item.item_id}/preview", headers=_auth(tok)).status_code == 403
        assert (
            client.post(
                f"/api/inbox/{failed_item.item_id}/reprocess",
                json={},
                headers=_auth(tok),
            ).status_code
            == 403
        )

    # --- List, Filters, and Counts ---
    r_all = client.get("/api/inbox", headers=_auth(admin_a))
    assert r_all.status_code == 200, r_all.text
    body_all = r_all.json()
    assert body_all["total"] == 3
    assert body_all["counts"] == {
        "all": 3,
        "needs_attention": 2,
        "processed": 1,
        "duplicate": 0,
    }

    r_attn = client.get("/api/inbox?status=needs_attention", headers=_auth(admin_a))
    assert r_attn.status_code == 200
    assert r_attn.json()["total"] == 2
    assert {i["status"] for i in r_attn.json()["items"]} == {"failed", "unsupported"}

    r_prop = client.get("/api/inbox?property_id=BW_SV&format=other", headers=_auth(admin_a))
    assert r_prop.status_code == 200
    assert r_prop.json()["total"] == 1
    assert r_prop.json()["items"][0]["item_id"] == unsupported_item.item_id

    # --- Detail + linked batch summary ---
    r_det = client.get(f"/api/inbox/{processed_item.item_id}", headers=_auth(admin_a))
    assert r_det.status_code == 200, r_det.text
    det = r_det.json()
    assert det["item"]["property_name"] == "Holiday Inn Express SV"
    assert det["batch"]["batch_id"] == batch.batch_id
    assert det["batch"]["staged"] == 2
    assert det["batch"]["mapped"] == 1
    assert det["batch"]["unmapped"] == 1
    assert det["batch"]["coverage_recorded"] is True

    # --- Safe Preview (live + expired blob) ---
    r_prev = client.get(f"/api/inbox/{processed_item.item_id}/preview", headers=_auth(admin_a))
    assert r_prev.status_code == 200, r_prev.text
    prev = r_prev.json()
    assert prev["detected_format"] == "xml"
    assert prev["renderable"] is True
    assert _PAN_VISA not in str(prev["text_preview"])

    # Delete blob -> preview gracefully returns non-renderable expired response
    assert unsupported_item.gcs_object_key is not None
    store.delete(unsupported_item.gcs_object_key)
    r_exp = client.get(f"/api/inbox/{unsupported_item.item_id}/preview", headers=_auth(admin_a))
    assert r_exp.status_code == 200
    assert r_exp.json()["renderable"] is False
    assert "90-day" in r_exp.json()["refusal_reason"]

    # Expired blob cannot be reprocessed -> 410
    r_exp_re = client.post(
        f"/api/inbox/{unsupported_item.item_id}/reprocess",
        json={},
        headers=_auth(admin_a),
    )
    assert r_exp_re.status_code == 410

    # --- Reprocess 409 guard on already-processed item with changed date or property ---
    r_409_date = client.post(
        f"/api/inbox/{processed_item.item_id}/reprocess",
        json={"business_date": "2026-12-22"},
        headers=_auth(admin_a),
    )
    assert r_409_date.status_code == 409
    r_409_prop = client.post(
        f"/api/inbox/{processed_item.item_id}/reprocess",
        json={"property_id": "BW_SV"},
        headers=_auth(admin_a),
    )
    assert r_409_prop.status_code == 409

    # --- Reprocess failed item succeeds and writes AuditEvent(action="inbox_reprocess") ---
    r_re = client.post(
        f"/api/inbox/{failed_item.item_id}/reprocess",
        json={},
        headers=_auth(admin_a),
    )
    assert r_re.status_code == 200, r_re.text
    re_body = r_re.json()
    assert re_body["item"]["status"] == "processed"
    assert re_body["item"]["report_type"] == "trial_balance"
    assert re_body["item"]["business_date"] == "2026-07-07"
    assert re_body["item"]["batch_id"] is not None
    assert re_body["item"]["error_message"] is None
    assert re_body["item"]["reprocessed_at"] is not None
    audit_actions = db_session.execute(
        select(AuditEvent.action).where(
            AuditEvent.resource_type == "inbox_item",
            AuditEvent.resource_id == str(failed_item.item_id),
        )
    ).scalars().all()
    assert "inbox_reprocess" in audit_actions

    # --- Download (org_admin succeeds with safe headers + audit; expired -> 410) ---
    r_dl = client.get(f"/api/inbox/{processed_item.item_id}/download", headers=_auth(admin_a))
    assert r_dl.status_code == 200
    assert r_dl.headers["content-type"] == "application/octet-stream"
    assert "attachment; filename=" in r_dl.headers["content-disposition"]
    assert r_dl.headers["x-content-type-options"] == "nosniff"
    assert r_dl.headers["cache-control"] == "no-store"
    assert len(r_dl.content) > 0
    dl_actions = db_session.execute(
        select(AuditEvent.action).where(
            AuditEvent.resource_type == "inbox_item",
            AuditEvent.resource_id == str(processed_item.item_id),
        )
    ).scalars().all()
    assert "inbox_download" in dl_actions

    r_dl_exp = client.get(f"/api/inbox/{unsupported_item.item_id}/download", headers=_auth(admin_a))
    assert r_dl_exp.status_code == 410

    # --- Support Grant: read_write grant can READ /api/inbox, BLOCKED on POST & /download ---
    assert _is_support_blocked_surface("POST", "/api/inbox/1/reprocess")
    assert _is_support_blocked_surface("GET", "/api/inbox/1/download")
    assert not _is_support_blocked_surface("GET", "/api/inbox")
    assert not _is_support_blocked_surface("GET", "/api/inbox/1/preview")

    code = client.post(
        "/api/support/grants",
        json={"scope": "read_write", "ttl_hours": 1, "reason": "Inspect inbox failure"},
        headers=_auth(admin_a),
    ).json()["one_time_code"]
    sup_session_tok = client.post(
        "/api/support/redeem", json={"code": code}, headers=_auth(support_tok)
    ).json()["support_session_token"]
    sup_headers = _auth(support_tok, **{SUPPORT_GRANT_HEADER: sup_session_tok})

    assert client.get("/api/inbox", headers=sup_headers).status_code == 200
    assert client.get(f"/api/inbox/{processed_item.item_id}", headers=sup_headers).status_code == 200
    assert (
        client.get(
            f"/api/inbox/{processed_item.item_id}/preview", headers=sup_headers
        ).status_code
        == 200
    )
    assert (
        client.get(
            f"/api/inbox/{processed_item.item_id}/download", headers=sup_headers
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/inbox/{failed_item.item_id}/reprocess",
            json={},
            headers=sup_headers,
        ).status_code
        == 403
    )

    # --- FORCE-RLS cross-org isolation ---
    r_b_list = client.get("/api/inbox", headers=_auth(admin_b))
    assert r_b_list.status_code == 200
    assert [i["item_id"] for i in r_b_list.json()["items"]] == [rival_item.item_id]

    assert (
        client.get(f"/api/inbox/{processed_item.item_id}", headers=_auth(admin_b)).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/inbox/{processed_item.item_id}/preview", headers=_auth(admin_b)
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/inbox/{processed_item.item_id}/download", headers=_auth(admin_b)
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/inbox/{failed_item.item_id}/reprocess",
            json={},
            headers=_auth(admin_b),
        ).status_code
        == 404
    )
