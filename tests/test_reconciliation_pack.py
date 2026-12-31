"""Comprehensive unit + Postgres/FORCE-RLS FastAPI integration tests for the
1-Click CPA / Accountant Reconciliation Pack & Proactive Variance Detectors.

Covers:
1. Schedule 1 — Customer-wise AR Activity Roll-Forward (pre-period opening, mid-period
   charges/collections, post-cutoff receipts on `paid` invoices, void exclusion, GL `1200`
   control tie-out with reversals, PMS `AR_LEDGER` reference, no-chart graceful fallback).
2. Schedule 2 — Collections by Tender (negative settlement sign inversion, refund netting,
   all CPA tender buckets including `Master Card`/`Amex` aliases, monthly pivot, matched bank inflows).
3. Schedule 3 — Detailed Bank Account Ledger (`balance_as_of` derived vs. cumulative opening,
   pending transaction exclusion from running/opening balances, post-`to_date` back-out, match refs).
4. Schedule 4 — Uncleared & Stale Deposits (multi-tender `pms_daily` aggregated JE partial clearing
   via `fact:{id}` and `credit_card_batch`, reversed JEs, linked vs. unlinked AR receipts, bank-side
   unmatched inflow classification & aging buckets).
5. 5-Tab `openpyxl` Excel workbook rendering (exact sheet names, numeric floats with accounting
   format, dark slate headers, frozen panes, formula injection neutralization).
6. Proactive Anomaly Detectors 7a & 7b (`recon-ar-control-variance-*`, `recon-stale-deposits-*`),
   ADR-010 empty-property silence, `facts["reconciliation_pack"]`, `ai_tools` exposure, and
   `verify_grounding == True` on deterministic briefing & copilot output.
7. FastAPI `GET /api/reports/reconciliation-pack` under Postgres FORCE-RLS (`usali_app` role),
   JSON & XLSX responses, 422 validation guards, property-scope RBAC, 2-org isolation, and audit event.
"""

from __future__ import annotations

import io
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import select

from tests.authkit import DEFAULT_ORG_ALIAS, make_authkit
from tests.grants import grant_role
from tests.orgwall import app_role_url
from usali import (
    ai_tools,
    anomalies,
    arap,
    gl_chart,
    gl_posting,
    reconciliation_pack,
    reconciliation_render,
)
from usali.auth import ACTIVE_ORG_HEADER
from usali.db import make_engine, make_session_factory
from usali.keycloak_admin import InMemoryKeycloakAdmin
from usali.llm_provider import verify_grounding
from usali.mapping.property_registry import ensure_default_org
from usali.mapping.schedules import seed_schedules
from usali.models import (
    AuditEvent,
    BankAccount,
    BankConnection,
    BankMatch,
    BankTransaction,
    FiscalCalendar,
    IngestBatch,
    JournalEntry,
    JournalLine,
    Organization,
    PmsDailyFinancialStage,
    PmsLedgerBalanceStage,
    Property,
    UsaliFinancialFact,
    UsaliLedgerBalanceFact,
)
from usali.opener import SoftwareOpener
from usali.photo_store import InMemoryPhotoStore
from usali.server import create_app

RIVAL_ALIAS = "recon-rival-org"


@pytest.fixture(scope="module")
def recon_app_role_engine(db_url):
    engine = make_engine(app_role_url(db_url))
    yield engine
    engine.dispose()


def _make_client(engine, tmp_path: Path, verifier) -> TestClient:
    app = create_app(
        inbox_dir=tmp_path / "in",
        processed_dir=tmp_path / "done",
        failed_dir=tmp_path / "fail",
        session_factory=make_session_factory(engine),
        token_verifier=verifier,
        keycloak_admin=InMemoryKeycloakAdmin(),
        photo_store=InMemoryPhotoStore(),
        opener=SoftwareOpener.generate(key_id="recon"),
    )
    return TestClient(app)


def _headers(mint, *, roles: list[str], sub: str, alias: str = DEFAULT_ORG_ALIAS) -> dict[str, str]:
    tok = mint(roles=roles, sub=sub, organizations=[alias])
    return {"Authorization": f"Bearer {tok}", ACTIVE_ORG_HEADER: alias}


def _seed_base_org(db_session, *, seed_gl: bool = True) -> None:
    ensure_default_org(db_session)
    db_session.merge(Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Org One"))
    db_session.add(Organization(org_id=2, kc_org_alias=RIVAL_ALIAS, name="Rival Org"))
    db_session.flush()
    seed_schedules(db_session, "mapping/usali_schedules.yaml")
    if seed_gl:
        gl_chart.seed_chart(db_session, org_id=1)
    db_session.add_all(
        [
            Property(
                property_id="HISJ",
                org_id=1,
                name="Holiday Inn SJ",
                pms_source="OPERA",
                currency="USD",
                locale="en-US",
            ),
            Property(
                property_id="OTHER",
                org_id=1,
                name="Other Hotel",
                pms_source="OPERA",
                currency="USD",
                locale="en-US",
            ),
            Property(
                property_id="RIVAL",
                org_id=2,
                name="Rival Hotel",
                pms_source="OPERA",
                currency="USD",
                locale="en-US",
            ),
        ]
    )
    db_session.flush()
    db_session.add(
        FiscalCalendar(
            org_id=1,
            property_id="HISJ",
            calendar_type="calendar_month",
            fiscal_year_start_month=1,
        )
    )
    db_session.flush()


def _add_settlement_fact(
    db_session,
    *,
    batch: IngestBatch,
    property_id: str,
    bdate: date,
    sub_category: str,
    line_item: str,
    amount: Decimal,
    gl_account_code: str | None,
    row_hash: str,
) -> UsaliFinancialFact:
    stage = PmsDailyFinancialStage(
        org_id=1,
        property_id=property_id,
        pms_source="OPERA",
        report_type="trial_balance",
        business_date=bdate,
        pms_trx_code=row_hash[:12],
        pms_trx_desc=line_item,
        raw_amount=amount,
        source_file="tb.pdf",
        ingest_batch_id=batch.batch_id,
        row_hash=row_hash,
    )
    db_session.add(stage)
    db_session.flush()
    fact = UsaliFinancialFact(
        org_id=1,
        stage_id=stage.stage_id,
        ingest_batch_id=batch.batch_id,
        property_id=property_id,
        pms_source="OPERA",
        business_date=bdate,
        usali_edition=12,
        usali_schedule_id=None,
        usali_major_category="Settlements",
        usali_sub_category=sub_category,
        usali_line_item=line_item,
        amount=amount,
        gl_account_code=gl_account_code,
    )
    db_session.add(fact)
    db_session.flush()
    return fact


def _add_revenue_fact(
    db_session,
    *,
    batch: IngestBatch,
    property_id: str,
    bdate: date,
    amount: Decimal,
    row_hash: str,
) -> UsaliFinancialFact:
    stage = PmsDailyFinancialStage(
        org_id=1,
        property_id=property_id,
        pms_source="OPERA",
        report_type="trial_balance",
        business_date=bdate,
        pms_trx_code="REV",
        pms_trx_desc="Room Revenue",
        raw_amount=amount,
        source_file="tb.pdf",
        ingest_batch_id=batch.batch_id,
        row_hash=row_hash,
    )
    db_session.add(stage)
    db_session.flush()
    fact = UsaliFinancialFact(
        org_id=1,
        stage_id=stage.stage_id,
        ingest_batch_id=batch.batch_id,
        property_id=property_id,
        pms_source="OPERA",
        business_date=bdate,
        usali_edition=12,
        usali_schedule_id=1,
        usali_major_category="Operated Departments",
        usali_sub_category="Rooms",
        usali_line_item="Transient",
        amount=amount,
        gl_account_code="4000",
    )
    db_session.add(fact)
    db_session.flush()
    return fact


def _add_bank_conn(db_session, *, item_id: str = "item-1") -> BankConnection:
    conn = BankConnection(
        org_id=1,
        provider="plaid",
        institution_name="First Republic",
        external_item_id=item_id,
        access_token="access-sandbox-token",
        connected_at=datetime(2026, 1, 1, tzinfo=UTC),
        connected_by="admin-1",
    )
    db_session.add(conn)
    db_session.flush()
    return conn


# =============================================================================
# 1. SCHEDULE 1 — AR ROLL-FORWARD & GL CONTROL TIE-OUT
# =============================================================================


def test_ar_rollforward_point_in_time_gl_tieout_and_post_cutoff_paid_invoice(db_session):
    _seed_base_org(db_session)

    acme = arap.create_ar_account(
        db_session,
        property_id="HISJ",
        account_name="Acme Corp",
        account_code="ACME",
        payment_terms_days=30,
        notes=None,
        actor_subject="admin-1",
    )
    beta = arap.create_ar_account(
        db_session,
        property_id="HISJ",
        account_name="Beta Travel",
        account_code="BETA",
        payment_terms_days=30,
        notes=None,
        actor_subject="admin-1",
    )

    # Pre-period invoice ($1,500) + pre-period partial receipt ($500) => opening = $1,000
    inv_open = arap.create_ar_invoice(
        db_session,
        property_id="HISJ",
        ar_account_id=acme.ar_account_id,
        invoice_number="INV-PRE-1",
        invoice_date=date(2025, 12, 10),
        due_date=date(2026, 1, 9),
        amount=Decimal("1500.00"),
        actor_subject="admin-1",
        actor_username="alice",
    )
    arap.apply_ar_receipt(
        db_session,
        invoice=inv_open,
        receipt_date=date(2025, 12, 20),
        amount=Decimal("500.00"),
        actor_subject="admin-1",
        actor_username="alice",
    )

    # In-period invoice ($2,000 in Jan) paid AFTER cutoff (2026-03-05) -> status='paid',
    # MUST still count as open as of 2026-02-28!
    inv_paid_after = arap.create_ar_invoice(
        db_session,
        property_id="HISJ",
        ar_account_id=acme.ar_account_id,
        invoice_number="INV-JAN-1",
        invoice_date=date(2026, 1, 15),
        due_date=date(2026, 2, 14),
        amount=Decimal("2000.00"),
        actor_subject="admin-1",
        actor_username="alice",
    )
    arap.apply_ar_receipt(
        db_session,
        invoice=inv_paid_after,
        receipt_date=date(2026, 3, 5),
        amount=Decimal("2000.00"),
        actor_subject="admin-1",
        actor_username="alice",
    )
    assert inv_paid_after.status == "paid"

    # In-period receipt ($600 in Feb) against INV-PRE-1
    arap.apply_ar_receipt(
        db_session,
        invoice=inv_open,
        receipt_date=date(2026, 2, 10),
        amount=Decimal("600.00"),
        actor_subject="admin-1",
        actor_username="alice",
    )

    # Void invoice ($999) MUST be excluded
    inv_void = arap.create_ar_invoice(
        db_session,
        property_id="HISJ",
        ar_account_id=beta.ar_account_id,
        invoice_number="INV-VOID",
        invoice_date=date(2026, 1, 20),
        due_date=date(2026, 2, 19),
        amount=Decimal("999.00"),
        actor_subject="admin-1",
        actor_username="alice",
    )
    inv_void.status = "void"

    # Beta valid in-period invoice ($800 in Feb)
    arap.create_ar_invoice(
        db_session,
        property_id="HISJ",
        ar_account_id=beta.ar_account_id,
        invoice_number="INV-BETA-1",
        invoice_date=date(2026, 2, 5),
        due_date=date(2026, 3, 7),
        amount=Decimal("800.00"),
        actor_subject="admin-1",
        actor_username="alice",
    )

    # Seed GL 1200 debits totaling $4,000 + one reversed JE ($500 dr then $500 cr) -> net DR $4,000
    # Note: apply_ar_receipt already posted CR 1200 of $500 (Dec) + $600 (Feb) = $1,100 <= 2026-02-28
    # (the Mar 5 receipt of $2,000 is after 2026-02-28 so excluded from GL <= 2026-02-28).
    # Net GL 1200 as of 2026-02-28 = $4,000 - $1,100 = $2,900.00.
    # Subledger closing = Acme (1000 + 2000 - 600 = 2400) + Beta (800) = $3,200.00.
    # Expected variance = 3200 - 2900 = $300.00!
    je_ar = JournalEntry(
        org_id=1,
        property_id="HISJ",
        business_date=date(2026, 1, 15),
        source_type="pms_daily",
        source_hash="gl-ar-1",
        memo="Direct Bill charges",
        posted_by="test",
    )
    db_session.add(je_ar)
    db_session.flush()
    db_session.add_all(
        [
            JournalLine(org_id=1, entry_id=je_ar.entry_id, account_code="1200", posting="Debit", amount=Decimal("4000.00")),
            JournalLine(org_id=1, entry_id=je_ar.entry_id, account_code="4000", posting="Credit", amount=Decimal("4000.00")),
        ]
    )
    # Reversed JE should net to zero on GL 1200
    je_bad = JournalEntry(
        org_id=1,
        property_id="HISJ",
        business_date=date(2026, 2, 1),
        source_type="manual",
        source_hash="gl-ar-bad",
        memo="Error",
        posted_by="test",
    )
    db_session.add(je_bad)
    db_session.flush()
    db_session.add_all(
        [
            JournalLine(org_id=1, entry_id=je_bad.entry_id, account_code="1200", posting="Debit", amount=Decimal("500.00")),
            JournalLine(org_id=1, entry_id=je_bad.entry_id, account_code="4000", posting="Credit", amount=Decimal("500.00")),
        ]
    )
    je_rev = JournalEntry(
        org_id=1,
        property_id="HISJ",
        business_date=date(2026, 2, 2),
        source_type="manual",
        source_hash="gl-ar-rev",
        memo="Reversal",
        reversal_of=je_bad.entry_id,
        posted_by="test",
    )
    db_session.add(je_rev)
    db_session.flush()
    db_session.add_all(
        [
            JournalLine(org_id=1, entry_id=je_rev.entry_id, account_code="4000", posting="Debit", amount=Decimal("500.00")),
            JournalLine(org_id=1, entry_id=je_rev.entry_id, account_code="1200", posting="Credit", amount=Decimal("500.00")),
        ]
    )

    # PMS AR_LEDGER balance fact as of 2026-02-25
    batch = IngestBatch(
        org_id=1, pms_source="OPERA", report_type="trial_balance",
        source_file="tb.pdf", file_hash="ar-lb-1", status="transformed",
    )
    db_session.add(batch)
    db_session.flush()
    lb_stage = PmsLedgerBalanceStage(
        org_id=1, property_id="HISJ", pms_source="OPERA", report_type="trial_balance",
        business_date=date(2026, 2, 25), ledger_label="AR Ledger", amount=Decimal("3200.00"),
        kind="balance", source_file="tb.pdf", ingest_batch_id=batch.batch_id, row_hash="lb-ar-1",
    )
    db_session.add(lb_stage)
    db_session.flush()
    db_session.add(
        UsaliLedgerBalanceFact(
            org_id=1, property_id="HISJ", pms_source="OPERA", business_date=date(2026, 2, 25),
            ledger_code="AR_LEDGER", ledger_name="AR Ledger", kind="balance",
            amount=Decimal("3200.00"), ingest_batch_id=batch.batch_id,
            ledger_stage_id=lb_stage.ledger_stage_id,
        )
    )
    db_session.commit()

    res = reconciliation_pack.build_ar_rollforward(
        db_session, property_id="HISJ", from_date=date(2026, 1, 1), to_date=date(2026, 2, 28)
    )
    assert len(res["customers"]) == 2
    by_name = {c["account_name"]: c for c in res["customers"]}
    assert by_name["Acme Corp"]["opening_balance"] == "1000.00"
    assert by_name["Acme Corp"]["charges"] == "2000.00"
    assert by_name["Acme Corp"]["collections"] == "600.00"
    assert by_name["Acme Corp"]["adjustments"] == "0.00"
    assert by_name["Acme Corp"]["closing_balance"] == "2400.00"
    assert by_name["Acme Corp"]["monthly"] == [
        {"month": "2026-01", "charges": "2000.00", "collections": "0.00"},
        {"month": "2026-02", "charges": "0.00", "collections": "600.00"},
    ]

    assert by_name["Beta Travel"]["opening_balance"] == "0.00"
    assert by_name["Beta Travel"]["charges"] == "800.00"
    assert by_name["Beta Travel"]["closing_balance"] == "800.00"

    assert res["totals"] == {
        "opening_balance": "1000.00",
        "charges": "2800.00",
        "collections": "600.00",
        "adjustments": "0.00",
        "closing_balance": "3200.00",
    }
    assert res["gl_ar_account_code"] == "1200"
    assert res["gl_ar_closing_balance"] == "2900.00"
    assert res["ar_control_variance"] == "300.00"
    assert res["pms_ar_ledger_balance"] == "3200.00"


def test_ar_rollforward_without_active_chart_returns_none_gl_fields(db_session):
    _seed_base_org(db_session, seed_gl=False)
    res = reconciliation_pack.build_ar_rollforward(
        db_session, property_id="HISJ", from_date=date(2026, 1, 1), to_date=date(2026, 1, 31)
    )
    assert res["gl_ar_account_code"] is None
    assert res["gl_ar_closing_balance"] is None
    assert res["ar_control_variance"] is None
    assert res["pms_ar_ledger_balance"] is None


# =============================================================================
# 2. SCHEDULE 2 — COLLECTIONS BY TENDER
# =============================================================================


def test_collections_by_tender_sign_netting_aliases_and_matched_bank_inflows(db_session):
    _seed_base_org(db_session)
    batch = IngestBatch(
        org_id=1, pms_source="OPERA", report_type="trial_balance",
        source_file="tb.pdf", file_hash="tender-1", status="transformed",
    )
    db_session.add(batch)
    db_session.flush()

    # Settlements are NEGATIVE when collected; positive = refund/paid-out
    _add_settlement_fact(
        db_session, batch=batch, property_id="HISJ", bdate=date(2026, 1, 10),
        sub_category="Credit Card", line_item="Visa", amount=Decimal("-1000.00"),
        gl_account_code="1100", row_hash="t-visa-1",
    )
    _add_settlement_fact(
        db_session, batch=batch, property_id="HISJ", bdate=date(2026, 1, 12),
        sub_category="Credit Card", line_item="Visa", amount=Decimal("150.00"),  # refund!
        gl_account_code="1100", row_hash="t-visa-ref",
    )
    _add_settlement_fact(
        db_session, batch=batch, property_id="HISJ", bdate=date(2026, 1, 15),
        sub_category="Credit Card", line_item="Master Card", amount=Decimal("-500.00"),
        gl_account_code="1100", row_hash="t-mc-1",
    )
    _add_settlement_fact(
        db_session, batch=batch, property_id="HISJ", bdate=date(2026, 2, 1),
        sub_category="Credit Card", line_item="Amex", amount=Decimal("-300.00"),
        gl_account_code="1100", row_hash="t-amex-1",
    )
    _add_settlement_fact(
        db_session, batch=batch, property_id="HISJ", bdate=date(2026, 2, 2),
        sub_category="Cash", line_item="Cash", amount=Decimal("-250.00"),
        gl_account_code="1000", row_hash="t-cash-1",
    )
    _add_settlement_fact(
        db_session, batch=batch, property_id="HISJ", bdate=date(2026, 2, 3),
        sub_category="Cash", line_item="Guest Check", amount=Decimal("-100.00"),
        gl_account_code="1000", row_hash="t-chk-1",
    )
    _add_settlement_fact(
        db_session, batch=batch, property_id="HISJ", bdate=date(2026, 2, 4),
        sub_category="Cash", line_item="Bank Transfer", amount=Decimal("-400.00"),
        gl_account_code="1000", row_hash="t-eft-1",
    )
    _add_settlement_fact(
        db_session, batch=batch, property_id="HISJ", bdate=date(2026, 2, 5),
        sub_category="Direct Bill", line_item="City Ledger", amount=Decimal("-700.00"),
        gl_account_code="1200", row_hash="t-db-1",
    )

    # Matched bank inflow for HISJ ($1,350) vs OTHER ($999) and unmatched ($200)
    conn = _add_bank_conn(db_session)
    hisj_acct = BankAccount(
        org_id=1, connection_id=conn.connection_id, external_account_id="ext-1",
        name="HISJ Checking", mask="1111", currency="USD", property_id="HISJ",
        gl_account_code="1000", current_balance=Decimal("5000.00"),
        balance_as_of=datetime(2026, 2, 28, tzinfo=UTC),
    )
    other_acct = BankAccount(
        org_id=1, connection_id=conn.connection_id, external_account_id="ext-2",
        name="OTHER Checking", mask="2222", currency="USD", property_id="OTHER",
        gl_account_code="1000", current_balance=Decimal("5000.00"),
        balance_as_of=datetime(2026, 2, 28, tzinfo=UTC),
    )
    db_session.add_all([hisj_acct, other_acct])
    db_session.flush()
    db_session.add_all(
        [
            BankTransaction(
                org_id=1, bank_account_id=hisj_acct.bank_account_id, external_txn_id="tx-m1",
                posted_date=date(2026, 1, 16), amount=Decimal("1350.00"), name="Stripe Batch",
                status="matched", pending=False,
            ),
            BankTransaction(
                org_id=1, bank_account_id=hisj_acct.bank_account_id, external_txn_id="tx-u1",
                posted_date=date(2026, 1, 18), amount=Decimal("200.00"), name="Unmatched",
                status="unmatched", pending=False,
            ),
            BankTransaction(
                org_id=1, bank_account_id=other_acct.bank_account_id, external_txn_id="tx-o1",
                posted_date=date(2026, 1, 16), amount=Decimal("999.00"), name="Other Prop",
                status="matched", pending=False,
            ),
        ]
    )
    db_session.commit()

    res = reconciliation_pack.build_collections_by_tender(
        db_session, property_id="HISJ", from_date=date(2026, 1, 1), to_date=date(2026, 2, 28)
    )
    by_tender = {r["tender"]: r for r in res["rows"]}
    assert by_tender["Visa"]["total"] == "850.00"
    assert by_tender["Visa"]["monthly"] == {"2026-01": "850.00", "2026-02": "0.00"}
    assert by_tender["MasterCard"]["total"] == "500.00"
    assert by_tender["American Express"]["total"] == "300.00"
    assert by_tender["Cash"]["total"] == "250.00"
    assert by_tender["Check"]["total"] == "100.00"
    assert by_tender["Bank Transfer / EFT"]["total"] == "400.00"
    assert by_tender["Direct Bill / City Ledger"]["total"] == "700.00"

    assert res["total_collections"] == "3100.00"
    assert res["direct_bill_total"] == "700.00"
    assert res["cash_and_card_total"] == "2400.00"
    assert res["matched_bank_inflows"] == "1350.00"


# =============================================================================
# 3. SCHEDULE 3 — DETAILED BANK ACCOUNT LEDGER
# =============================================================================


def test_bank_ledger_opening_basis_pending_exclusion_and_running_balance(db_session):
    _seed_base_org(db_session)
    conn = _add_bank_conn(db_session)

    # Account A: balance_as_of IS set -> bank_balance_derived
    # current_balance = 13,500.00
    # Posted txns >= 2026-01-01: +5000 (Jan 10), -2000 (Jan 20), +500 (Feb 5 after to_date) -> sum = +3500
    # Pending txn in window: +999 (Jan 25, pending=True) -> MUST be excluded from opening & running balance!
    # => opening_balance = 13,500 - 3,500 = 10,000.00
    # => closing_balance as of 2026-01-31 = 10,000 + 5,000 - 2,000 = 13,000.00
    acct_a = BankAccount(
        org_id=1, connection_id=conn.connection_id, external_account_id="ext-a",
        name="Alpha Operating", mask="4242", currency="USD", property_id="HISJ",
        gl_account_code="1000", current_balance=Decimal("13500.00"),
        balance_as_of=datetime(2026, 2, 10, tzinfo=UTC),
    )
    # Account B: balance_as_of is None (current_balance defaults to 0!) -> transaction_cumulative
    # Prior posted txn (Dec 2025): +2500.00; prior pending txn: +777.00 (excluded)
    # Window posted txn (Jan 12): -400.00
    # => opening_balance = 2500.00, closing_balance = 2100.00
    acct_b = BankAccount(
        org_id=1, connection_id=conn.connection_id, external_account_id="ext-b",
        name="Beta Reserve", mask="9898", currency="USD", property_id="HISJ",
        gl_account_code="1000", current_balance=Decimal("0.00"),
        balance_as_of=None,
    )
    db_session.add_all([acct_a, acct_b])
    db_session.flush()

    t1 = BankTransaction(
        org_id=1, bank_account_id=acct_a.bank_account_id, external_txn_id="a1",
        posted_date=date(2026, 1, 10), amount=Decimal("5000.00"), name="Stripe Payout",
        merchant_name="Stripe", status="matched", pending=False,
    )
    t2 = BankTransaction(
        org_id=1, bank_account_id=acct_a.bank_account_id, external_txn_id="a2",
        posted_date=date(2026, 1, 20), amount=Decimal("-2000.00"), name="Payroll ACH",
        merchant_name="Gusto", status="unmatched", pending=False,
    )
    t3 = BankTransaction(
        org_id=1, bank_account_id=acct_a.bank_account_id, external_txn_id="a3",
        posted_date=date(2026, 1, 25), amount=Decimal("999.00"), name="Pending Auth",
        status="unmatched", pending=True,
    )
    t4 = BankTransaction(
        org_id=1, bank_account_id=acct_a.bank_account_id, external_txn_id="a4",
        posted_date=date(2026, 2, 5), amount=Decimal("500.00"), name="Feb Deposit",
        status="unmatched", pending=False,
    )
    b0 = BankTransaction(
        org_id=1, bank_account_id=acct_b.bank_account_id, external_txn_id="b0",
        posted_date=date(2025, 12, 15), amount=Decimal("2500.00"), name="Initial Funding",
        status="excluded", pending=False,
    )
    b0_pend = BankTransaction(
        org_id=1, bank_account_id=acct_b.bank_account_id, external_txn_id="b0p",
        posted_date=date(2025, 12, 20), amount=Decimal("777.00"), name="Old Pending",
        status="unmatched", pending=True,
    )
    b1 = BankTransaction(
        org_id=1, bank_account_id=acct_b.bank_account_id, external_txn_id="b1",
        posted_date=date(2026, 1, 12), amount=Decimal("-400.00"), name="Wire Out",
        status="excluded", pending=False,
    )
    db_session.add_all([t1, t2, t3, t4, b0, b0_pend, b1])
    db_session.flush()
    db_session.add(
        BankMatch(
            org_id=1,
            bank_txn_id=t1.bank_txn_id,
            match_kind="pms_settlement",
            target_ref="settlement:HISJ:2026-01-09:credit_card_batch",
            matched_amount=Decimal("5000.00"),
            confidence="exact",
            matched_by="admin-1",
            notes="Auto-matched CC batch",
        )
    )
    db_session.commit()

    res = reconciliation_pack.build_bank_ledger(
        db_session, property_id="HISJ", from_date=date(2026, 1, 1), to_date=date(2026, 1, 31)
    )
    assert len(res["accounts"]) == 2
    a_out = res["accounts"][0]
    assert a_out["name"] == "Alpha Operating"
    assert a_out["opening_basis"] == "bank_balance_derived"
    assert a_out["opening_balance"] == "10000.00"
    assert a_out["closing_balance"] == "13000.00"
    assert a_out["total_deposits"] == "5000.00"
    assert a_out["total_withdrawals"] == "2000.00"
    assert a_out["net_change"] == "3000.00"
    assert a_out["matched_count"] == 1
    assert a_out["unmatched_count"] == 2
    assert a_out["pending_count"] == 1
    assert len(a_out["transactions"]) == 3
    assert a_out["transactions"][0]["running_balance"] == "15000.00"
    assert a_out["transactions"][0]["target_ref"] == "settlement:HISJ:2026-01-09:credit_card_batch"
    assert a_out["transactions"][1]["running_balance"] == "13000.00"
    # Pending transaction leaves posted running balance unchanged!
    assert a_out["transactions"][2]["pending"] is True
    assert a_out["transactions"][2]["running_balance"] == "13000.00"

    b_out = res["accounts"][1]
    assert b_out["name"] == "Beta Reserve"
    assert b_out["opening_basis"] == "transaction_cumulative"
    assert b_out["opening_balance"] == "2500.00"
    assert b_out["closing_balance"] == "2100.00"
    assert b_out["excluded_count"] == 1

    assert res["total_deposits"] == "5000.00"
    assert res["total_withdrawals"] == "2400.00"
    assert res["net_change"] == "2600.00"


# =============================================================================
# 4. SCHEDULE 4 — UNCLEARED & STALE DEPOSITS (MULTI-TENDER PARTIAL CLEARING)
# =============================================================================


def test_uncleared_deposits_multi_tender_partial_clearing_and_aging_buckets(db_session):
    _seed_base_org(db_session)
    batch = IngestBatch(
        org_id=1, pms_source="OPERA", report_type="trial_balance",
        source_file="tb.pdf", file_hash="uncl-1", status="transformed",
    )
    db_session.add(batch)
    db_session.flush()

    # Day 1 (2026-11-10 -> 20 days old as of 2026-11-30, bucket 16_30_days, STALE):
    # Revenue $1,650; Settlements: Visa -$600 (1100), MasterCard -$400 (1100), Cash -$450 (1000), Direct Bill -$200 (1200)
    _add_revenue_fact(
        db_session, batch=batch, property_id="HISJ", bdate=date(2026, 11, 10),
        amount=Decimal("1650.00"), row_hash="u-rev-1",
    )
    f_visa_d1 = _add_settlement_fact(
        db_session, batch=batch, property_id="HISJ", bdate=date(2026, 11, 10),
        sub_category="Credit Card", line_item="Visa", amount=Decimal("-600.00"),
        gl_account_code="1100", row_hash="u-visa-1",
    )
    _add_settlement_fact(
        db_session, batch=batch, property_id="HISJ", bdate=date(2026, 11, 10),
        sub_category="Credit Card", line_item="MasterCard", amount=Decimal("-400.00"),
        gl_account_code="1100", row_hash="u-mc-1",
    )
    _add_settlement_fact(
        db_session, batch=batch, property_id="HISJ", bdate=date(2026, 11, 10),
        sub_category="Cash", line_item="Cash", amount=Decimal("-450.00"),
        gl_account_code="1000", row_hash="u-cash-1",
    )
    _add_settlement_fact(
        db_session, batch=batch, property_id="HISJ", bdate=date(2026, 11, 10),
        sub_category="Direct Bill", line_item="City Ledger", amount=Decimal("-200.00"),
        gl_account_code="1200", row_hash="u-db-1",
    )
    # Post real pms_daily JE via gl_posting -> aggregates Visa + MasterCard into ONE 1100 line with fact_id=None!
    gl_posting.post_and_record(
        db_session, property_id="HISJ", business_date=date(2026, 11, 10),
        source_type="pms_daily", actor="test",
    )

    # Day 2 (2026-11-28 -> 2 days old as of 2026-11-30, bucket 0_5_days, NOT stale):
    # Visa -$300 + Amex -$200 on 1100 -> matched as credit_card_batch -> 0 uncleared!
    _add_revenue_fact(
        db_session, batch=batch, property_id="HISJ", bdate=date(2026, 11, 28),
        amount=Decimal("500.00"), row_hash="u-rev-2",
    )
    _add_settlement_fact(
        db_session, batch=batch, property_id="HISJ", bdate=date(2026, 11, 28),
        sub_category="Credit Card", line_item="Visa", amount=Decimal("-300.00"),
        gl_account_code="1100", row_hash="u-visa-2",
    )
    _add_settlement_fact(
        db_session, batch=batch, property_id="HISJ", bdate=date(2026, 11, 28),
        sub_category="Credit Card", line_item="American Express", amount=Decimal("-200.00"),
        gl_account_code="1100", row_hash="u-amex-2",
    )
    gl_posting.post_and_record(
        db_session, property_id="HISJ", business_date=date(2026, 11, 28),
        source_type="pms_daily", actor="test",
    )

    # Connect bank account & match ONLY Day 1 Visa (by fact_id) and Day 2 CC batch
    conn = _add_bank_conn(db_session)
    acct = BankAccount(
        org_id=1, connection_id=conn.connection_id, external_account_id="ext-u",
        name="Main Checking", mask="1234", currency="USD", property_id="HISJ",
        gl_account_code="1000", current_balance=Decimal("2000.00"),
        balance_as_of=datetime(2026, 11, 30, tzinfo=UTC),
    )
    db_session.add(acct)
    db_session.flush()

    tx_visa_d1 = BankTransaction(
        org_id=1, bank_account_id=acct.bank_account_id, external_txn_id="tx-v1",
        posted_date=date(2026, 11, 12), amount=Decimal("600.00"), name="Visa Settlement",
        status="matched", pending=False,
    )
    tx_cc_d2 = BankTransaction(
        org_id=1, bank_account_id=acct.bank_account_id, external_txn_id="tx-cc2",
        posted_date=date(2026, 11, 29), amount=Decimal("500.00"), name="Card Batch",
        status="matched", pending=False,
    )
    # Bank-side unmatched deposits:
    # 1. Stripe settlement 8 days old (2026-11-22 -> bucket 6_15_days, STALE, card_ota_settlement_timing)
    tx_bank_card = BankTransaction(
        org_id=1, bank_account_id=acct.bank_account_id, external_txn_id="tx-bcard",
        posted_date=date(2026, 11, 22), amount=Decimal("320.00"), name="Stripe Merchant Payout",
        merchant_name="Stripe", status="unmatched", pending=False,
    )
    # 2. Unclassified wire 35 days old (2026-10-26 -> bucket 31_plus_days, STALE, unclassified_bank_deposit)
    tx_bank_uncl = BankTransaction(
        org_id=1, bank_account_id=acct.bank_account_id, external_txn_id="tx-buncl",
        posted_date=date(2026, 10, 26), amount=Decimal("150.00"), name="Incoming Wire #8812",
        status="unmatched", pending=False,
    )
    db_session.add_all([tx_visa_d1, tx_cc_d2, tx_bank_card, tx_bank_uncl])
    db_session.flush()

    db_session.add_all(
        [
            BankMatch(
                org_id=1,
                bank_txn_id=tx_visa_d1.bank_txn_id,
                match_kind="pms_settlement",
                target_ref=f"settlement:HISJ:2026-11-10:fact:{f_visa_d1.fact_id}",
                matched_amount=Decimal("600.00"),
                confidence="exact",
                matched_by="admin-1",
            ),
            BankMatch(
                org_id=1,
                bank_txn_id=tx_cc_d2.bank_txn_id,
                match_kind="pms_settlement",
                target_ref="settlement:HISJ:2026-11-28:credit_card_batch",
                matched_amount=Decimal("500.00"),
                confidence="exact",
                matched_by="admin-1",
            ),
        ]
    )

    # AR receipt linked to a bank txn (MUST be cleared) vs. unlinked AR receipt (2 days old -> uncleared, 0_5_days)
    ar_acct = arap.create_ar_account(
        db_session, property_id="HISJ", account_name="Corp A", account_code="CORPA",
        payment_terms_days=30, notes=None, actor_subject="admin-1",
    )
    ar_inv = arap.create_ar_invoice(
        db_session, property_id="HISJ", ar_account_id=ar_acct.ar_account_id,
        invoice_number="INV-100", invoice_date=date(2026, 11, 1), due_date=date(2026, 12, 1),
        amount=Decimal("300.00"), actor_subject="admin-1", actor_username="alice",
    )
    arap.apply_ar_receipt(
        db_session, invoice=ar_inv, receipt_date=date(2026, 11, 15), amount=Decimal("100.00"),
        bank_txn_id=tx_visa_d1.bank_txn_id, actor_subject="admin-1", actor_username="alice",
    )
    arap.apply_ar_receipt(
        db_session, invoice=ar_inv, receipt_date=date(2026, 11, 28), amount=Decimal("200.00"),
        bank_txn_id=None, actor_subject="admin-1", actor_username="alice",
    )
    db_session.commit()

    res = reconciliation_pack.build_uncleared_deposits(
        db_session, property_id="HISJ", to_date=date(2026, 11, 30), stale_days=5
    )

    # Expected uncleared items:
    # 1. Book: Day 1 MasterCard $400 (20d, stale, card_ota_settlement_timing) — Visa $600 was cleared!
    # 2. Book: Day 1 Cash $450 (20d, stale, cash_pending_deposit)
    # 3. Book: Unlinked AR receipt $200 (2d, NOT stale, cash_pending_deposit) — linked $100 cleared!
    # 4. Bank: Stripe $320 (8d, stale, card_ota_settlement_timing)
    # 5. Bank: Incoming Wire $150 (35d, stale, unclassified_bank_deposit)
    # (Direct Bill $200 on 1200 excluded; Day 2 CC batch cleared!)
    assert len(res["items"]) == 5
    assert res["total_uncleared_book"] == "1050.00"  # 400 + 450 + 200
    assert res["total_uncleared_bank"] == "470.00"   # 320 + 150
    assert res["stale_count"] == 4
    assert res["stale_total"] == "1320.00"           # 400 + 450 + 320 + 150
    assert res["cash_pending_total"] == "650.00"     # 450 + 200
    assert res["card_ota_timing_total"] == "720.00"  # 400 + 320
    assert res["unclassified_bank_total"] == "150.00"
    assert res["aging_buckets"] == {
        "0_5_days": "200.00",
        "6_15_days": "320.00",
        "16_30_days": "850.00",
        "31_plus_days": "150.00",
    }


# =============================================================================
# 5. 5-TAB EXCEL RENDERER & FORMULA INJECTION NEUTRALIZATION
# =============================================================================


def test_reconciliation_xlsx_renderer_five_tabs_numeric_and_formula_neutralization():
    pack: dict[str, object] = {
        "property_id": "HISJ",
        "property_name": "Holiday Inn SJ",
        "currency": "USD",
        "locale": "en-US",
        "from_date": "2026-01-01",
        "to_date": "2026-02-28",
        "stale_days_threshold": 5,
        "months": ["2026-01", "2026-02"],
        "ar_rollforward": {
            "customers": [
                {
                    "ar_account_id": 1,
                    "account_name": "=HYPERLINK(\"http://evil\",\"Acme\")",
                    "account_code": "+ACME",
                    "opening_balance": "1000.25",
                    "charges": "500.00",
                    "collections": "200.00",
                    "adjustments": "0.00",
                    "closing_balance": "1300.25",
                    "monthly": [
                        {"month": "2026-01", "charges": "500.00", "collections": "0.00"},
                        {"month": "2026-02", "charges": "0.00", "collections": "200.00"},
                    ],
                }
            ],
            "totals": {
                "opening_balance": "1000.00",
                "charges": "500.00",
                "collections": "200.00",
                "adjustments": "0.00",
                "closing_balance": "1300.00",
            },
            "gl_ar_account_code": "1200",
            "gl_ar_closing_balance": "1250.00",
            "ar_control_variance": "50.00",
            "pms_ar_ledger_balance": "1300.00",
        },
        "collections_by_tender": {
            "rows": [
                {
                    "tender": "Visa",
                    "sub_category": "Credit Card",
                    "gl_account_code": "1100",
                    "monthly": {"2026-01": "1200.00", "2026-02": "800.00"},
                    "total": "2000.00",
                }
            ],
            "total_collections": "2000.00",
            "cash_and_card_total": "2000.00",
            "direct_bill_total": "0.00",
            "matched_bank_inflows": "1900.00",
        },
        "bank_ledger": {
            "accounts": [
                {
                    "bank_account_id": 1,
                    "name": "@Operating",
                    "mask": "4242",
                    "currency": "USD",
                    "gl_account_code": "1000",
                    "opening_balance": "5000.00",
                    "opening_basis": "bank_balance_derived",
                    "closing_balance": "6900.00",
                    "total_deposits": "1900.00",
                    "total_withdrawals": "0.00",
                    "net_change": "1900.00",
                    "matched_count": 1,
                    "unmatched_count": 0,
                    "excluded_count": 0,
                    "pending_count": 0,
                    "transactions": [
                        {
                            "bank_txn_id": 10,
                            "posted_date": "2026-01-15",
                            "name": "-1+1 Card Batch",
                            "merchant_name": "Stripe",
                            "deposit": "1900.00",
                            "withdrawal": "0.00",
                            "net_amount": "1900.00",
                            "running_balance": "6900.00",
                            "pending": False,
                            "status": "matched",
                            "match_kind": "pms_settlement",
                            "target_ref": "settlement:HISJ:2026-01-14:credit_card_batch",
                            "notes": None,
                        }
                    ],
                }
            ],
            "total_deposits": "1900.00",
            "total_withdrawals": "0.00",
            "net_change": "1900.00",
        },
        "uncleared_deposits": {
            "items": [
                {
                    "side": "book_deposit_in_transit",
                    "date": "2026-02-10",
                    "days_outstanding": 18,
                    "is_stale": True,
                    "classification": "cash_pending_deposit",
                    "amount": "100.00",
                    "account_code": "1000",
                    "source_type": "pms_daily",
                    "reference": "JE #42 / Cash",
                    "memo": "=CMD|'/C calc'!A0",
                    "pending": False,
                }
            ],
            "total_uncleared_book": "100.00",
            "total_uncleared_bank": "0.00",
            "stale_count": 1,
            "stale_total": "100.00",
            "cash_pending_total": "100.00",
            "card_ota_timing_total": "0.00",
            "unclassified_bank_total": "0.00",
            "aging_buckets": {
                "0_5_days": "0.00",
                "6_15_days": "0.00",
                "16_30_days": "100.00",
                "31_plus_days": "0.00",
            },
        },
    }

    blob = reconciliation_render.render_reconciliation_xlsx(pack)
    wb = load_workbook(io.BytesIO(blob))
    assert wb.sheetnames == [
        "Executive Summary",
        "AR Activity Roll-Forward",
        "Collections by Tender",
        "Bank Account Ledger",
        "Uncleared Deposits",
    ]

    # Verify frozen panes & dark slate header styling
    for name in wb.sheetnames:
        ws = wb[name]
        assert ws.freeze_panes == "A2"
        assert ws["A1"].fill.start_color.rgb.endswith("1E293B")

    # Verify numeric float values + accounting number format + formula neutralization
    ws_ar = wb["AR Activity Roll-Forward"]
    assert ws_ar["A2"].value == '\'=HYPERLINK("http://evil","Acme")'
    assert ws_ar["B2"].value == "'+ACME"
    assert isinstance(ws_ar["C2"].value, (int, float))
    assert ws_ar["C2"].value == 1000.25
    assert ws_ar["C2"].number_format == '#,##0.00;(#,##0.00);"-"'

    ws_bank = wb["Bank Account Ledger"]
    assert str(ws_bank["A2"].value).startswith("'@Operating")
    assert ws_bank["C3"].value == "'-1+1 Card Batch"
    assert ws_bank["E3"].value == 1900.0

    ws_uncl = wb["Uncleared Deposits"]
    assert ws_uncl["I2"].value == "'=CMD|'/C calc'!A0"
    assert ws_uncl["K2"].value == 100.0


# =============================================================================
# 6. PROACTIVE ANOMALY DETECTORS 7a & 7b + GROUNDING VERIFICATION
# =============================================================================


def test_detector_7_silent_on_empty_property_and_grounded_when_triggered(db_session):
    _seed_base_org(db_session)
    as_of = date(2026, 11, 30)

    # Empty property -> zero false positives (ADR-010)
    empty_radar = anomalies.build_anomaly_radar(db_session, "HISJ", as_of)
    empty_ids = {a.id for a in empty_radar.alerts}
    assert f"recon-ar-control-variance-{as_of.isoformat()}" not in empty_ids
    assert f"recon-stale-deposits-{as_of.isoformat()}" not in empty_ids
    assert "reconciliation_pack" in empty_radar.facts

    # Trigger AR Control Variance ($1,500 critical) AND Stale Deposit ($450 cash 20d old -> critical due to >15d)
    ar_acct = arap.create_ar_account(
        db_session, property_id="HISJ", account_name="Big Group", account_code="BIG",
        payment_terms_days=30, notes=None, actor_subject="admin-1",
    )
    arap.create_ar_invoice(
        db_session, property_id="HISJ", ar_account_id=ar_acct.ar_account_id,
        invoice_number="INV-VAR-1", invoice_date=date(2026, 11, 10), due_date=date(2026, 12, 10),
        amount=Decimal("2500.00"), actor_subject="admin-1", actor_username="alice",
    )
    # Only $1,000 posted to GL 1200 -> $1,500 variance!
    je_ar = JournalEntry(
        org_id=1, property_id="HISJ", business_date=date(2026, 11, 10),
        source_type="manual", source_hash="det7-ar", memo="Partial AR GL", posted_by="test",
    )
    db_session.add(je_ar)
    db_session.flush()
    db_session.add_all(
        [
            JournalLine(org_id=1, entry_id=je_ar.entry_id, account_code="1200", posting="Debit", amount=Decimal("1000.00")),
            JournalLine(org_id=1, entry_id=je_ar.entry_id, account_code="4000", posting="Credit", amount=Decimal("1000.00")),
        ]
    )

    # Unmatched book cash debit on 1000 from 2026-11-10 (20 days old -> stale critical!)
    je_cash = JournalEntry(
        org_id=1, property_id="HISJ", business_date=date(2026, 11, 10),
        source_type="manual", source_hash="det7-cash", memo="Cash Deposit", posted_by="test",
    )
    db_session.add(je_cash)
    db_session.flush()
    db_session.add_all(
        [
            JournalLine(org_id=1, entry_id=je_cash.entry_id, account_code="1000", posting="Debit", amount=Decimal("450.00"), memo="Cash"),
            JournalLine(org_id=1, entry_id=je_cash.entry_id, account_code="4000", posting="Credit", amount=Decimal("450.00")),
        ]
    )
    db_session.commit()

    radar = anomalies.build_anomaly_radar(db_session, "HISJ", as_of)
    by_id = {a.id: a for a in radar.alerts}

    ar_alert_id = f"recon-ar-control-variance-{as_of.isoformat()}"
    stale_alert_id = f"recon-stale-deposits-{as_of.isoformat()}"
    assert ar_alert_id in by_id
    assert stale_alert_id in by_id

    assert by_id[ar_alert_id].severity == "critical"
    assert by_id[ar_alert_id].category == "Reconciliation"
    assert by_id[ar_alert_id].deep_link == "/reports"
    assert "$1,500.00" in by_id[ar_alert_id].detail

    assert by_id[stale_alert_id].severity == "critical"
    assert by_id[stale_alert_id].category == "Reconciliation"
    assert by_id[stale_alert_id].deep_link == "/reports"
    assert "$450.00" in by_id[stale_alert_id].detail

    # Grounding invariant on deterministic briefing
    headline, narrative = ai_tools.compose_deterministic_briefing(radar)
    ok_b, warnings_b = verify_grounding(f"{headline} {narrative}", radar.facts)
    assert ok_b is True, f"briefing grounding failed: {warnings_b}"

    # Grounding invariant on ai_tools.tool_anomalies_and_open_items & deterministic copilot answer
    tool_payload, _, _ = ai_tools.tool_anomalies_and_open_items(
        db_session, property_id="HISJ", as_of_date=as_of
    )
    assert tool_payload["reconciliation_pack"] is not None
    bundle = ai_tools.select_and_run_tools(
        db_session,
        question="Why does our AR reconciliation have a variance and stale deposits?",
        property_id="HISJ",
        as_of_date=as_of,
        allowed_properties=["HISJ"],
    )
    assert "anomalies_and_open_items" in bundle.tools_used
    answer = ai_tools.compose_deterministic_answer("AR reconciliation", bundle)
    ok_a, warnings_a = verify_grounding(answer, bundle.facts)
    assert ok_a is True, f"copilot grounding failed: {warnings_a}"


# =============================================================================
# 7. FASTAPI + POSTGRES FORCE-RLS INTEGRATION TEST
# =============================================================================


def test_reconciliation_pack_endpoint_json_xlsx_validation_rbac_and_force_rls(
    db_session, recon_app_role_engine, tmp_path
):
    _seed_base_org(db_session)
    grant_role(db_session, "org_admin", sub="admin-1", org_id=1)
    grant_role(db_session, "property_gm", sub="gm-hisj", org_id=1, property_id="HISJ")
    grant_role(db_session, "org_admin", sub="rival-admin", org_id=2)

    ar_acct = arap.create_ar_account(
        db_session, property_id="HISJ", account_name="Acme Corp", account_code="ACME",
        payment_terms_days=30, notes=None, actor_subject="admin-1",
    )
    arap.create_ar_invoice(
        db_session, property_id="HISJ", ar_account_id=ar_acct.ar_account_id,
        invoice_number="INV-API-1", invoice_date=date(2026, 7, 10), due_date=date(2026, 8, 9),
        amount=Decimal("1250.00"), actor_subject="admin-1", actor_username="alice",
    )
    db_session.commit()

    verifier, mint = make_authkit()
    client = _make_client(recon_app_role_engine, tmp_path, verifier)
    admin_h = _headers(mint, roles=["org_admin"], sub="admin-1")
    gm_h = _headers(mint, roles=["property_gm"], sub="gm-hisj")
    rival_h = _headers(mint, roles=["org_admin"], sub="rival-admin", alias=RIVAL_ALIAS)

    base_q = "/api/reports/reconciliation-pack?property_id=HISJ&from_date=2026-07-01&to_date=2026-07-31"

    # 1. JSON format under FORCE-RLS
    r_json = client.get(f"{base_q}&format=json&stale_days=7", headers=admin_h)
    assert r_json.status_code == 200, r_json.text
    body = r_json.json()
    assert body["property_id"] == "HISJ"
    assert body["property_name"] == "Holiday Inn SJ"
    assert body["currency"] == "USD"
    assert body["locale"] == "en-US"
    assert body["stale_days_threshold"] == 7
    assert body["months"] == ["2026-07"]
    assert body["ar_rollforward"]["totals"]["closing_balance"] == "1250.00"
    assert body["ar_rollforward"]["gl_ar_account_code"] == "1200"
    assert body["ar_rollforward"]["ar_control_variance"] == "1250.00"
    assert "collections_by_tender" in body
    assert "bank_ledger" in body
    assert "uncleared_deposits" in body

    # 2. XLSX format + Content-Disposition filename + valid 5-tab workbook
    r_xlsx = client.get(f"{base_q}&format=xlsx", headers=gm_h)
    assert r_xlsx.status_code == 200, r_xlsx.text
    assert "spreadsheetml.sheet" in r_xlsx.headers["content-type"]
    assert (
        'filename="reconciliation_pack_HISJ_2026-07-01_2026-07-31.xlsx"'
        in r_xlsx.headers["content-disposition"]
    )
    wb = load_workbook(io.BytesIO(r_xlsx.content))
    assert wb.sheetnames == [
        "Executive Summary",
        "AR Activity Roll-Forward",
        "Collections by Tender",
        "Bank Account Ledger",
        "Uncleared Deposits",
    ]
    assert wb["AR Activity Roll-Forward"]["G2"].value == 1250.0

    # 3. Validation 422 checks
    assert client.get(f"{base_q}&format=pdf", headers=admin_h).status_code == 422
    assert client.get(f"{base_q}&stale_days=0", headers=admin_h).status_code == 422
    assert client.get(f"{base_q}&stale_days=91", headers=admin_h).status_code == 422
    assert (
        client.get(
            "/api/reports/reconciliation-pack?property_id=HISJ&from_date=2026-07-31&to_date=2026-07-01",
            headers=admin_h,
        ).status_code
        == 422
    )
    assert (
        client.get(
            "/api/reports/reconciliation-pack?property_id=HISJ&from_date=2025-01-01&to_date=2026-07-31",
            headers=admin_h,
        ).status_code
        == 422
    )

    # 4. RBAC & 2-org FORCE-RLS isolation
    assert (
        client.get(
            "/api/reports/reconciliation-pack?property_id=OTHER&from_date=2026-07-01&to_date=2026-07-31",
            headers=gm_h,
        ).status_code
        == 403
    )
    assert client.get(base_q, headers=rival_h).status_code == 403

    # 5. AuditEvent recorded
    actions = {a for (a,) in db_session.execute(select(AuditEvent.action)).all()}
    assert "reconciliation_pack_exported" in actions
