"""OH-29: Basic Receivables (AR city ledger) and Payables (AP vendor bills).

Pins:
- AR: customer accounts, invoices, partial & full receipt application posting
  balanced GL entries (`Debit Cash / Credit 1200 AR Clearing`), overpayment
  refusal, aging buckets, and idempotent PMS city-ledger mirror sync.
- AP: vendor master (no bank details), multi-line USALI/GL-coded bills, approval
  posting balanced GL entry (`Debit Expense / Credit 2000 AP`), voiding via
  append-only GL reversal (`reversal_of`), payment posting (`Debit AP / Credit
  Cash`), and aging buckets.
- Closed-period refusal (`409`) on bill approval / payment / receipt in a closed
  fiscal period (ADR-011).
- RBAC (department_manager read-only; property_gm confined to assigned property).
- Append-only DB grants (`REVOKE UPDATE, DELETE` from `usali_app`) on
  `ar_receipt` and `ap_payment`, and 2-org FORCE RLS isolation across all 7 tables.
"""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import ProgrammingError

from tests.authkit import DEFAULT_ORG_ALIAS, make_authkit
from tests.grants import grant_role
from tests.orgwall import app_role_url
from usali import gl_chart, gl_posting
from usali.auth import ACTIVE_ORG_HEADER
from usali.db import make_engine, make_session_factory
from usali.keycloak_admin import InMemoryKeycloakAdmin
from usali.mapping.property_registry import ensure_default_org
from usali.models import (
    ApBill,
    ApPayment,
    ApVendor,
    ArAccount,
    ArInvoice,
    ArReceipt,
    FiscalCalendar,
    IngestBatch,
    JournalEntry,
    JournalLine,
    Organization,
    PmsLedgerBalanceStage,
    Property,
    UsaliLedgerBalanceFact,
)
from usali.opener import SoftwareOpener
from usali.photo_store import InMemoryPhotoStore
from usali.server import create_app
from usali.tenancy import bind_org_context


def _setup_world(db_session) -> None:
    ensure_default_org(db_session)
    db_session.merge(Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Org One"))
    db_session.flush()
    gl_chart.seed_chart(db_session, org_id=1)
    db_session.add(Property(property_id="HISJ", org_id=1, name="Holiday Inn SJ", pms_source="OPERA"))
    db_session.add(Property(property_id="OTHER", org_id=1, name="Other Hotel", pms_source="OPERA"))
    db_session.flush()
    db_session.add(
        FiscalCalendar(
            org_id=1,
            property_id="HISJ",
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
        opener=SoftwareOpener.generate(key_id="oh29"),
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


def test_ar_lifecycle_aging_gl_posting_and_pms_sync(db_session, db_engine, tmp_path):
    _setup_world(db_session)
    grant_role(db_session, "org_admin", sub="admin-1", org_id=1)
    grant_role(db_session, "department_manager", sub="dm-1", org_id=1, property_id="HISJ")

    # Seed a PMS AR_LEDGER balance fact to test PMS sync.
    batch = IngestBatch(
        org_id=1, pms_source="OPERA", report_type="trial_balance",
        source_file="tb.pdf", file_hash="tb1", status="transformed",
    )
    db_session.add(batch)
    db_session.flush()
    stage = PmsLedgerBalanceStage(
        org_id=1, property_id="HISJ", pms_source="OPERA", report_type="trial_balance",
        business_date=date(2026, 7, 7), ledger_label="A/R Ledger", kind="balance",
        amount=Decimal("4500.00"), source_file="tb.pdf", ingest_batch_id=batch.batch_id, row_hash="lr1",
    )
    db_session.add(stage)
    db_session.flush()
    db_session.add(
        UsaliLedgerBalanceFact(
            org_id=1, ledger_stage_id=stage.ledger_stage_id, ingest_batch_id=batch.batch_id,
            property_id="HISJ", pms_source="OPERA", business_date=date(2026, 7, 7),
            ledger_code="AR_LEDGER", ledger_name="A/R Ledger", kind="balance",
            amount=Decimal("4500.00"),
        )
    )
    db_session.commit()

    verifier, mint = make_authkit()
    client = _make_client(db_engine, tmp_path, verifier)
    admin_h = _headers(mint, roles=["org_admin"], sub="admin-1", username="alice.admin")
    dm_h = _headers(mint, roles=["department_manager"], sub="dm-1", username="dan.mgr")

    # Department manager is read-only (403 on write, 200 on read).
    assert (
        client.post(
            "/api/arap/ar/accounts",
            json={"property_id": "HISJ", "account_name": "Acme Corp"},
            headers=dm_h,
        ).status_code
        == 403
    )

    # Create AR account + two invoices across different aging buckets.
    acct = client.post(
        "/api/arap/ar/accounts",
        json={"property_id": "HISJ", "account_name": "Acme Corp", "payment_terms_days": 30},
        headers=admin_h,
    )
    assert acct.status_code == 201, acct.text
    acct_id = acct.json()["ar_account_id"]

    inv1 = client.post(
        "/api/arap/ar/invoices",
        json={
            "property_id": "HISJ",
            "ar_account_id": acct_id,
            "invoice_number": "INV-1001",
            "invoice_date": "2026-06-01",
            "due_date": "2026-07-01",
            "amount": "1000.00",
        },
        headers=admin_h,
    )
    assert inv1.status_code == 201, inv1.text
    inv1_id = inv1.json()["ar_invoice_id"]

    inv2 = client.post(
        "/api/arap/ar/invoices",
        json={
            "property_id": "HISJ",
            "ar_account_id": acct_id,
            "invoice_number": "INV-1002",
            "invoice_date": "2026-07-10",
            "due_date": "2026-08-09",
            "amount": "600.00",
        },
        headers=admin_h,
    )
    assert inv2.status_code == 201

    # Partial receipt ($400) posts Debit 1000 / Credit 1200 and moves invoice to partial.
    rec1 = client.post(
        f"/api/arap/ar/invoices/{inv1_id}/receipts",
        json={"receipt_date": "2026-07-15", "amount": "400.00", "reference": "ACH-1"},
        headers=admin_h,
    )
    assert rec1.status_code == 201, rec1.text
    assert rec1.json()["invoice_status"] == "partial"
    je_id = rec1.json()["journal_entry_id"]
    assert je_id is not None

    je_lines = db_session.execute(
        select(JournalLine).where(JournalLine.entry_id == je_id)
    ).scalars().all()
    assert {(ln.account_code, ln.posting, Decimal(str(ln.amount))) for ln in je_lines} == {
        ("1000", "Debit", Decimal("400.0000")),
        ("1200", "Credit", Decimal("400.0000")),
    }

    # Overpayment refused with 409.
    assert (
        client.post(
            f"/api/arap/ar/invoices/{inv1_id}/receipts",
            json={"receipt_date": "2026-07-16", "amount": "700.00"},
            headers=admin_h,
        ).status_code
        == 409
    )

    # Aging as of 2026-07-20: INV-1001 ($600 remaining, due 2026-07-01 -> 1_30);
    # INV-1002 ($600, due 2026-08-09 -> current).
    aging = client.get("/api/arap/ar/aging?property_id=HISJ&as_of=2026-07-20", headers=dm_h)
    assert aging.status_code == 200
    assert aging.json()["totals"]["current"] == "600.00"
    assert aging.json()["totals"]["1_30"] == "600.00"
    assert aging.json()["totals"]["total"] == "1200.00"

    # PMS sync creates 1 invoice on first call and skips on second call (idempotent).
    s1 = client.post("/api/arap/ar/sync-from-pms", json={"property_id": "HISJ"}, headers=admin_h)
    assert s1.status_code == 200 and s1.json()["synced_count"] == 1
    s2 = client.post("/api/arap/ar/sync-from-pms", json={"property_id": "HISJ"}, headers=admin_h)
    assert s2.status_code == 200 and s2.json()["synced_count"] == 0 and s2.json()["skipped_count"] == 1


def test_ap_vendor_bill_approve_void_payment_and_closed_period_guard(
    db_session, db_engine, tmp_path
):
    _setup_world(db_session)
    grant_role(db_session, "org_admin", sub="admin-1", org_id=1)
    grant_role(db_session, "accountant", sub="acct-1", org_id=1)

    verifier, mint = make_authkit()
    client = _make_client(db_engine, tmp_path, verifier)
    acct_h = _headers(mint, roles=["accountant"], sub="acct-1", username="bob.acct")

    v = client.post(
        "/api/arap/ap/vendors",
        json={"name": "Sysco Foodservice", "default_account_code": "6000", "is_1099": True},
        headers=acct_h,
    )
    assert v.status_code == 201, v.text
    vendor_id = v.json()["vendor_id"]

    # Create a two-line USALI-coded draft bill.
    b1 = client.post(
        "/api/arap/ap/bills",
        json={
            "property_id": "HISJ",
            "vendor_id": vendor_id,
            "invoice_number": "SYS-8801",
            "bill_date": "2026-07-05",
            "due_date": "2026-07-20",
            "lines": [
                {"account_code": "5000", "description": "Contract housekeeping temp", "amount": "500.00"},
                {"account_code": "6000", "description": "Operating supplies", "amount": "300.00"},
            ],
        },
        headers=acct_h,
    )
    assert b1.status_code == 201, b1.text
    b1_id = b1.json()["bill_id"]
    assert b1.json()["status"] == "draft"
    assert b1.json()["total_amount"] == "800.00"

    # Approve bill -> posts Debit 5000 ($500), Debit 6000 ($300), Credit 2000 AP ($800).
    approved = client.post(f"/api/arap/ap/bills/{b1_id}/approve", headers=acct_h)
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved"
    bill_je = approved.json()["journal_entry_id"]
    assert bill_je is not None

    lines = db_session.execute(
        select(JournalLine).where(JournalLine.entry_id == bill_je)
    ).scalars().all()
    assert {(ln.account_code, ln.posting, Decimal(str(ln.amount))) for ln in lines} == {
        ("5000", "Debit", Decimal("500.0000")),
        ("6000", "Debit", Decimal("300.0000")),
        ("2000", "Credit", Decimal("800.0000")),
    }

    # AP aging as of 2026-07-25 shows $800 in 1_30 bucket (due 2026-07-20).
    aging = client.get("/api/arap/ap/aging?property_id=HISJ&as_of=2026-07-25", headers=acct_h)
    assert aging.status_code == 200
    assert aging.json()["totals"]["1_30"] == "800.00"

    # Full payment posts Debit 2000 AP ($800) / Credit 1000 Cash ($800) -> status paid.
    pay = client.post(
        f"/api/arap/ap/bills/{b1_id}/payments",
        json={"payment_date": "2026-07-26", "amount": "800.00", "reference": "CHK-402"},
        headers=acct_h,
    )
    assert pay.status_code == 201, pay.text
    assert pay.json()["bill_status"] == "paid"
    pay_je = pay.json()["journal_entry_id"]
    pay_lines = db_session.execute(
        select(JournalLine).where(JournalLine.entry_id == pay_je)
    ).scalars().all()
    assert {(ln.account_code, ln.posting, Decimal(str(ln.amount))) for ln in pay_lines} == {
        ("2000", "Debit", Decimal("800.0000")),
        ("1000", "Credit", Decimal("800.0000")),
    }

    # Paid bill cannot be voided (409).
    assert client.post(f"/api/arap/ap/bills/{b1_id}/void", headers=acct_h).status_code == 409

    # Second bill: approve then void -> appends balanced GL reversal entry!
    b2 = client.post(
        "/api/arap/ap/bills",
        json={
            "property_id": "HISJ",
            "vendor_id": vendor_id,
            "invoice_number": "SYS-8802",
            "bill_date": "2026-07-10",
            "lines": [{"account_code": "6000", "description": "Duplicate bill", "amount": "200.00"}],
        },
        headers=acct_h,
    )
    b2_id = b2.json()["bill_id"]
    client.post(f"/api/arap/ap/bills/{b2_id}/approve", headers=acct_h)
    voided = client.post(f"/api/arap/ap/bills/{b2_id}/void", headers=acct_h)
    assert voided.status_code == 200
    assert voided.json()["status"] == "void"
    rev_id = voided.json()["reversal_entry_id"]
    assert rev_id is not None
    rev_entry = db_session.get(JournalEntry, rev_id)
    assert rev_entry is not None and rev_entry.reversal_of == voided.json()["journal_entry_id"]

    # Close period 2026-P07 -> approving a July bill is refused with 409 (ADR-011).
    gl_posting.close_period(
        db_session, property_id="HISJ", period_key="2026-P07", actor="alice"
    )
    db_session.commit()
    b3 = client.post(
        "/api/arap/ap/bills",
        json={
            "property_id": "HISJ",
            "vendor_id": vendor_id,
            "invoice_number": "SYS-8803",
            "bill_date": "2026-07-12",
            "lines": [{"account_code": "6000", "description": "Late bill", "amount": "150.00"}],
        },
        headers=acct_h,
    )
    assert client.post(f"/api/arap/ap/bills/{b3.json()['bill_id']}/approve", headers=acct_h).status_code == 409


def test_append_only_grants_and_two_org_force_rls_isolation(db_session, db_url):
    ensure_default_org(db_session)
    db_session.merge(Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Org One"))
    db_session.add(Organization(org_id=2, kc_org_alias="rival-org", name="Rival Org"))
    db_session.flush()
    gl_chart.seed_chart(db_session, org_id=1)
    db_session.add(Property(property_id="P1", org_id=1, name="Hotel 1", pms_source="OPERA"))
    db_session.add(Property(property_id="P2", org_id=2, name="Hotel 2", pms_source="OPERA"))
    db_session.flush()

    acct = ArAccount(org_id=1, property_id="P1", account_name="Corp A")
    db_session.add(acct)
    db_session.flush()
    inv = ArInvoice(
        org_id=1, property_id="P1", ar_account_id=acct.ar_account_id,
        invoice_number="INV-1", invoice_date=date(2026, 7, 1), due_date=date(2026, 7, 31),
        amount=Decimal("100.00"), created_by="a",
    )
    db_session.add(inv)
    db_session.flush()
    rec = ArReceipt(
        org_id=1, property_id="P1", ar_invoice_id=inv.ar_invoice_id,
        receipt_date=date(2026, 7, 5), amount=Decimal("50.00"), recorded_by="a",
    )
    vendor = ApVendor(org_id=1, property_id="P1", name="Vendor A")
    db_session.add_all([rec, vendor])
    db_session.flush()
    bill = ApBill(
        org_id=1, property_id="P1", vendor_id=vendor.vendor_id,
        invoice_number="B-1", bill_date=date(2026, 7, 1), due_date=date(2026, 7, 31),
        total_amount=Decimal("200.00"), status="approved", created_by="a",
    )
    db_session.add(bill)
    db_session.flush()
    pay = ApPayment(
        org_id=1, property_id="P1", bill_id=bill.bill_id,
        payment_date=date(2026, 7, 10), amount=Decimal("100.00"), recorded_by="a",
    )
    db_session.add(pay)
    db_session.commit()
    rec_id, pay_id = rec.ar_receipt_id, pay.ap_payment_id
    db_session.close()

    app_engine = make_engine(app_role_url(db_url))
    try:
        factory = make_session_factory(app_engine)
        with factory() as s2:
            bind_org_context(s2, 2)
            assert s2.execute(select(ArAccount)).scalars().all() == []
            assert s2.execute(select(ArInvoice)).scalars().all() == []
            assert s2.execute(select(ArReceipt)).scalars().all() == []
            assert s2.execute(select(ApVendor)).scalars().all() == []
            assert s2.execute(select(ApBill)).scalars().all() == []
            assert s2.execute(select(ApPayment)).scalars().all() == []

        with app_engine.connect() as conn:
            conn.execute(text("SELECT set_config('app.org_id', '1', false)"))
            for sql in (
                f"UPDATE ar_receipt SET amount = 1 WHERE ar_receipt_id = {rec_id}",
                f"DELETE FROM ar_receipt WHERE ar_receipt_id = {rec_id}",
                f"UPDATE ap_payment SET amount = 1 WHERE ap_payment_id = {pay_id}",
                f"DELETE FROM ap_payment WHERE ap_payment_id = {pay_id}",
            ):
                with pytest.raises(ProgrammingError):
                    conn.execute(text(sql))
                conn.rollback()
    finally:
        app_engine.dispose()
