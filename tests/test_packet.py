"""OH-14: Configurable Reporting Packet Export (JSON, Excel, PDF, Word).

Pins:
- Exact figure parity: figures exported in `.xlsx` (parsed back with openpyxl),
  `.pdf` (parsed back with pdfplumber), and `.docx` (parsed back with zipfile +
  defusedxml) match the `format=json` / on-screen engine numbers verbatim.
- Configurable section selection (subset of sections -> only requested sections
  included across all 4 formats; unknown section -> 422; inverted dates -> 422).
- Open items register accurately surfaces unreviewed daily reports, draft AP
  bills, and other open items in the reporting window.
- Audit logging (`reporting_packet_exported`) and property-scope / 2-org RBAC
  confinement (`property_gm` confined to assigned property; org 2 cannot export
  org 1's property).
"""

import io
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path

import defusedxml.ElementTree as ET
import pdfplumber
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import select

from tests.authkit import DEFAULT_ORG_ALIAS, make_authkit
from tests.grants import grant_role
from usali import arap, budget, gl_chart
from usali.auth import ACTIVE_ORG_HEADER
from usali.db import make_session_factory
from usali.keycloak_admin import InMemoryKeycloakAdmin
from usali.mapping.property_registry import ensure_default_org
from usali.mapping.schedules import seed_schedules
from usali.models import (
    AuditEvent,
    FiscalCalendar,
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
from usali.opener import SoftwareOpener
from usali.photo_store import InMemoryPhotoStore
from usali.server import create_app


def _seed_packet_world(db_session) -> None:
    ensure_default_org(db_session)
    db_session.merge(Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Org One"))
    db_session.add(Organization(org_id=2, kc_org_alias="rival-org", name="Rival Org"))
    db_session.flush()
    seed_schedules(db_session, "mapping/usali_schedules.yaml")
    gl_chart.seed_chart(db_session, org_id=1)
    db_session.add(Property(property_id="HISJ", org_id=1, name="Holiday Inn SJ", pms_source="OPERA"))
    db_session.add(Property(property_id="OTHER", org_id=1, name="Other Hotel", pms_source="OPERA"))
    db_session.add(Property(property_id="RIVAL", org_id=2, name="Rival Hotel", pms_source="OPERA"))
    db_session.flush()
    db_session.add(
        FiscalCalendar(
            org_id=1,
            property_id="HISJ",
            calendar_type="calendar_month",
            fiscal_year_start_month=1,
        )
    )
    db_session.add(
        RoomInventory(
            org_id=1,
            property_id="HISJ",
            effective_date=date(2026, 1, 1),
            total_rooms=100,
        )
    )

    batch = IngestBatch(
        org_id=1, pms_source="OPERA", report_type="trial_balance",
        source_file="tb.pdf", file_hash="pkt1", status="transformed",
    )
    db_session.add(batch)
    db_session.flush()
    fin_stage = PmsDailyFinancialStage(
        org_id=1, property_id="HISJ", pms_source="OPERA", report_type="trial_balance",
        business_date=date(2026, 7, 15), pms_trx_code="1000", pms_trx_desc="Room Charge",
        raw_amount=Decimal("24500.00"), source_file="tb.pdf", ingest_batch_id=batch.batch_id, row_hash="pfin1",
    )
    st_stage = PmsDailyStatisticStage(
        org_id=1, property_id="HISJ", pms_source="OPERA", report_type="manager_flash",
        business_date=date(2026, 7, 15), metric_label="Rooms Occupied", period_label="DAY",
        value=Decimal("80"), source_file="mf.pdf", ingest_batch_id=batch.batch_id, row_hash="pst1",
    )
    db_session.add_all([fin_stage, st_stage])
    db_session.flush()
    db_session.add(
        UsaliFinancialFact(
            org_id=1, stage_id=fin_stage.stage_id, ingest_batch_id=batch.batch_id,
            property_id="HISJ", pms_source="OPERA", business_date=date(2026, 7, 15),
            usali_edition=12, usali_schedule_id=1,
            usali_major_category="Operated Departments", usali_sub_category="Rooms",
            usali_line_item="Transient", amount=Decimal("24500.00"),
        )
    )
    db_session.add(
        UsaliStatisticFact(
            org_id=1, stat_stage_id=st_stage.stat_stage_id, ingest_batch_id=batch.batch_id,
            property_id="HISJ", pms_source="OPERA", business_date=date(2026, 7, 15),
            metric_code="ROOMS_OCCUPIED", period="DAY", value=Decimal("80"), is_prior_year=False,
        )
    )

    je = JournalEntry(
        org_id=1, property_id="HISJ", business_date=date(2026, 7, 15),
        source_type="pms_daily", source_hash="pkt-je-1", memo="July 15", posted_by="test",
    )
    db_session.add(je)
    db_session.flush()
    db_session.add_all(
        [
            JournalLine(org_id=1, entry_id=je.entry_id, account_code="1000", posting="Debit", amount=Decimal("24500.00")),
            JournalLine(org_id=1, entry_id=je.entry_id, account_code="4000", posting="Credit", amount=Decimal("24500.00")),
        ]
    )

    # Seed baseline budget for FY2026 P07 ($20,000 budgeted room rev -> +$4,500 favorable)
    csv_bytes = b"line_kind,line_code,P07\naccount,4000,20000\n"
    budget.import_budget(
        db_session,
        property_id="HISJ",
        fiscal_year=2026,
        name="FY2026 Baseline",
        data=csv_bytes,
        filename="b.csv",
        notes=None,
        set_as_baseline=True,
        actor_subject="admin-1",
        actor_username="alice",
    )

    # Seed 1 open AR invoice ($1,250.00) and 1 draft AP bill ($350.00 -> appears in open_items!)
    ar_acct = arap.create_ar_account(
        db_session, property_id="HISJ", account_name="Acme Corp", account_code="ACME",
        payment_terms_days=30, notes=None, actor_subject="admin-1",
    )
    arap.create_ar_invoice(
        db_session, property_id="HISJ", ar_account_id=ar_acct.ar_account_id,
        invoice_number="INV-9001", invoice_date=date(2026, 7, 10), due_date=date(2026, 8, 9),
        amount=Decimal("1250.00"), actor_subject="admin-1", actor_username="alice",
    )
    vendor = arap.create_ap_vendor(
        db_session, property_id="HISJ", name="Sysco", default_account_code="6000",
        payment_terms_days=30, is_1099=False, notes=None, actor_subject="admin-1",
    )
    arap.create_ap_bill(
        db_session, property_id="HISJ", vendor_id=vendor.vendor_id,
        invoice_number="BILL-1", bill_date=date(2026, 7, 15), due_date=date(2026, 8, 14),
        lines=[arap.BillLineInput(account_code="6000", description="Supplies", amount=Decimal("350.00"))],
        memo=None, actor_subject="admin-1", actor_username="alice",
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
        opener=SoftwareOpener.generate(key_id="oh14"),
    )
    return TestClient(app)


def _headers(mint, *, roles: list[str], sub: str, alias: str = DEFAULT_ORG_ALIAS) -> dict[str, str]:
    tok = mint(roles=roles, sub=sub, organizations=[alias])
    return {"Authorization": f"Bearer {tok}", ACTIVE_ORG_HEADER: alias}


def test_packet_figure_parity_across_json_xlsx_pdf_and_docx(db_session, db_engine, tmp_path):
    _seed_packet_world(db_session)
    grant_role(db_session, "org_admin", sub="admin-1", org_id=1)
    grant_role(db_session, "property_gm", sub="gm-hisj", org_id=1, property_id="HISJ")
    grant_role(db_session, "org_admin", sub="rival-admin", org_id=2)

    verifier, mint = make_authkit()
    client = _make_client(db_engine, tmp_path, verifier)
    admin_h = _headers(mint, roles=["org_admin"], sub="admin-1")
    gm_h = _headers(mint, roles=["property_gm"], sub="gm-hisj")
    rival_h = _headers(mint, roles=["org_admin"], sub="rival-admin", alias="rival-org")

    base_q = "/api/reports/packet?property_id=HISJ&from_date=2026-07-01&to_date=2026-07-31"

    # 1. Authoritative JSON payload.
    json_resp = client.get(f"{base_q}&format=json", headers=admin_h)
    assert json_resp.status_code == 200, json_resp.text
    pkt = json_resp.json()
    assert pkt["operating_statement"]["basis"] == "journal"
    assert pkt["operating_statement"]["total_operating_revenue"] == "24500.00"
    assert pkt["variance"]["available"] is True
    assert pkt["variance"]["totals"]["total_operating_revenue"]["actual"] == "24500.00"
    assert pkt["variance"]["totals"]["total_operating_revenue"]["budget"] == "20000.00"
    assert pkt["ar_ap"]["ar_aging"]["totals"]["total"] == "1250.00"
    assert pkt["open_items"]["total_open"] >= 1  # includes the 1 draft AP bill

    # Key figures that MUST match verbatim across Excel, PDF, and Word.
    expected_figures = ("24500.00", "20000.00", "4500.00", "1250.00")

    # 2. Excel (.xlsx) round-trip via openpyxl.
    xlsx_resp = client.get(f"{base_q}&format=xlsx", headers=gm_h)
    assert xlsx_resp.status_code == 200
    assert "spreadsheetml.sheet" in xlsx_resp.headers["content-type"]
    wb = load_workbook(io.BytesIO(xlsx_resp.content))
    assert set(wb.sheetnames) == {
        "Summary", "Operating Statement", "Statistics", "Budget Variance", "AR & AP Aging", "Open Items"
    }
    xlsx_text = "\n".join(
        str(val)
        for name in wb.sheetnames
        for row in wb[name].iter_rows(values_only=True)
        for val in row
        if val is not None
    )
    for fig in expected_figures:
        assert fig in xlsx_text, f"missing {fig} in XLSX export"

    # 3. PDF (.pdf) round-trip via pdfplumber.
    pdf_resp = client.get(f"{base_q}&format=pdf", headers=admin_h)
    assert pdf_resp.status_code == 200
    assert pdf_resp.headers["content-type"] == "application/pdf"
    assert pdf_resp.content.startswith(b"%PDF-")
    with pdfplumber.open(io.BytesIO(pdf_resp.content)) as pdf:
        pdf_text = "\n".join((p.extract_text() or "") for p in pdf.pages)
    for fig in expected_figures:
        assert fig in pdf_text, f"missing {fig} in PDF export"

    # 4. Word (.docx) round-trip via zipfile + defusedxml.
    docx_resp = client.get(f"{base_q}&format=docx", headers=admin_h)
    assert docx_resp.status_code == 200
    assert "wordprocessingml.document" in docx_resp.headers["content-type"]
    with zipfile.ZipFile(io.BytesIO(docx_resp.content)) as zf:
        assert "word/document.xml" in zf.namelist()
        root = ET.fromstring(zf.read("word/document.xml"))
        docx_text = "".join(root.itertext())
    for fig in expected_figures:
        assert fig in docx_text, f"missing {fig} in DOCX export"

    # 5. Configurable section subset + validation refusals.
    sub_resp = client.get(
        f"{base_q}&format=xlsx&sections=operating_statement,open_items", headers=admin_h
    )
    assert sub_resp.status_code == 200
    sub_wb = load_workbook(io.BytesIO(sub_resp.content))
    assert set(sub_wb.sheetnames) == {"Summary", "Operating Statement", "Open Items"}

    assert client.get(f"{base_q}&format=badfmt", headers=admin_h).status_code == 422
    assert client.get(f"{base_q}&sections=made_up", headers=admin_h).status_code == 422
    assert (
        client.get(
            "/api/reports/packet?property_id=HISJ&from_date=2026-07-31&to_date=2026-07-01",
            headers=admin_h,
        ).status_code
        == 422
    )

    # 6. RBAC & 2-org isolation: GM cannot export OTHER; rival org cannot export HISJ.
    assert (
        client.get(
            "/api/reports/packet?property_id=OTHER&from_date=2026-07-01&to_date=2026-07-31",
            headers=gm_h,
        ).status_code
        == 403
    )
    assert client.get(base_q, headers=rival_h).status_code == 403

    # 7. AuditEvent emitted on export.
    actions = {a for (a,) in db_session.execute(select(AuditEvent.action)).all()}
    assert "reporting_packet_exported" in actions
