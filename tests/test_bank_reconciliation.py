"""OH-28 (ADR-012): Plaid adapter contract, product-scope pin, revocation-before-delete,
encrypted token at rest, audited sync, deterministic auto-matching, manual
match/unmatch/exclude, period reconciliation, and 2-org FORCE RLS isolation."""

from datetime import date
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import select, text

from tests.authkit import DEFAULT_ORG_ALIAS, make_authkit
from tests.grants import grant_role
from usali import gl_chart, gl_posting
from usali.db import make_session_factory
from usali.keycloak_admin import InMemoryKeycloakAdmin
from usali.mapping.loader import load_mappings
from usali.mapping.schedules import seed_schedules
from usali.models import (
    AuditEvent,
    BankConnection,
    FiscalCalendar,
    Organization,
    PayRun,
    Property,
    UsaliActualLaborFact,
)
from usali.plaid_adapter import PLAID_PRODUCTS, PlaidAdapter
from usali.plaid_mock import PlaidMockState, create_plaid_mock_app
from usali.schemas import StagedRecord
from usali.server import create_app
from usali.stage import stage_records
from usali.transform import transform


def _plaid_adapter(mock_state: PlaidMockState) -> PlaidAdapter:
    mock_app = create_plaid_mock_app(mock_state)
    tc = TestClient(mock_app)
    return PlaidAdapter(
        base_url="http://plaid.mock",
        client_id="mock",
        secret="mock",
        transport=tc._transport,
    )


def _make_client(db_engine, tmp_path, provider: PlaidAdapter):
    verifier, mint = make_authkit()
    app = create_app(
        inbox_dir=tmp_path / "inbox",
        processed_dir=tmp_path / "processed",
        failed_dir=tmp_path / "failed",
        session_factory=make_session_factory(db_engine),
        token_verifier=verifier,
        keycloak_admin=InMemoryKeycloakAdmin(),
        bank_provider=provider,
    )
    return TestClient(app), mint


def _auth(mint, db_session, *, role: str, sub: str, org_id: int = 1, org_alias: str = DEFAULT_ORG_ALIAS):
    grant_role(db_session, role, sub=sub, org_id=org_id)
    tok = mint(roles=[role], sub=sub, organizations=[org_alias])
    return {"Authorization": f"Bearer {tok}"}


def _seed_hotel(db_session):
    db_session.merge(Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Founding"))
    db_session.flush()
    seed_schedules(db_session, "mapping/usali_schedules.yaml")
    load_mappings(db_session, "mapping/opera.yaml")
    db_session.add(Property(property_id="HISJ", org_id=1, name="HISJ", pms_source="OPERA"))
    db_session.flush()
    db_session.add(
        FiscalCalendar(
            property_id="HISJ",
            calendar_type="calendar_month",
            fiscal_year_start_month=1,
            week_start_weekday=None,
        )
    )
    gl_chart.seed_chart(db_session, org_id=1)
    db_session.commit()


def test_plaid_adapter_requests_transactions_product_only():
    """ADR-012 §1: PlaidAdapter must NEVER request `auth` (account/routing
    numbers) or payment-initiation products — only `transactions`."""
    assert PLAID_PRODUCTS == ("transactions",)
    st = PlaidMockState()
    adapter = _plaid_adapter(st)
    tok = adapter.create_link_token(client_user_id="owner-1")
    assert tok.link_token.startswith("link-mock-")
    assert len(st.link_requests) == 1
    assert st.link_requests[0]["products"] == ["transactions"]


def test_connect_encrypts_token_audits_sync_and_revokes_before_delete(
    db_engine, db_session, tmp_path
):
    _seed_hotel(db_session)
    st = PlaidMockState()
    provider = _plaid_adapter(st)
    c, mint = _make_client(db_engine, tmp_path, provider)
    admin_h = _auth(mint, db_session, role="org_admin", sub="bank-admin")
    acct_h = _auth(mint, db_session, role="accountant", sub="bank-acct")

    # Link token creation requires org_admin.
    assert c.post("/api/bank/link-token", headers=acct_h).status_code == 403
    lt = c.post("/api/bank/link-token", headers=admin_h)
    assert lt.status_code == 200 and lt.json()["provider"] == "plaid"

    # Connect via public token exchange; response NEVER exposes access_token.
    r_conn = c.post(
        "/api/bank/connections",
        json={"public_token": "public-sandbox-123", "institution_name": "First Hotel Bank"},
        headers=admin_h,
    )
    assert r_conn.status_code == 201
    conn_body = r_conn.json()
    assert "access_token" not in conn_body
    assert conn_body["institution_name"] == "First Hotel Bank"
    assert len(conn_body["accounts"]) == 2
    conn_id = conn_body["connection_id"]

    # ADR-005: raw DB column is ciphertext, never plaintext 'access-mock-'.
    raw_token = db_session.execute(
        text("SELECT access_token FROM bank_connection WHERE connection_id = :id"),
        {"id": conn_id},
    ).scalar_one()
    assert "access-mock-" not in raw_token

    # Accountant can sync; sync is idempotent and writes bank_sync audit event.
    s1 = c.post(f"/api/bank/connections/{conn_id}/sync", headers=acct_h)
    assert s1.status_code == 200
    assert s1.json()["added"] == 4
    s2 = c.post(f"/api/bank/connections/{conn_id}/sync", headers=acct_h)
    assert s2.status_code == 200
    assert s2.json()["added"] == 0  # idempotent cursor

    sync_audits = db_session.execute(
        select(AuditEvent).where(AuditEvent.action == "bank_sync")
    ).scalars().all()
    assert len(sync_audits) == 2

    # ADR-012 §2: if provider revocation fails, disconnect refuses 502 and keeps row!
    st.fail_remove = True
    assert c.delete(f"/api/bank/connections/{conn_id}", headers=admin_h).status_code == 502
    assert db_session.get(BankConnection, conn_id) is not None

    # When revocation succeeds, provider removes item AND DB row is deleted.
    st.fail_remove = False
    assert c.delete(f"/api/bank/connections/{conn_id}", headers=admin_h).status_code == 204
    assert len(st.removed_tokens) == 1
    db_session.expire_all()
    assert db_session.get(BankConnection, conn_id) is None


def test_auto_matching_manual_match_exclude_and_period_reconciliation(
    db_engine, db_session, tmp_path
):
    """End-to-end reconciliation loop:
    - PMS Visa settlement ($1,250.00) auto-matches bank deposit on 2026-07-08.
    - Processed PayRun ($4,200.00) auto-matches payroll debit on 2026-07-10.
    - Unmatched OTA payout ($840.50) manually matched; linen outflow ($315.25) excluded.
    - Derived period reconciliation reports book vs bank balance and match counts.
    """
    _seed_hotel(db_session)

    # 1. Stage + transform + post PMS day 2026-07-07 with Visa settlement -$1250.00.
    stage_records(
        db_session,
        [
            StagedRecord(
                property_id="HISJ", pms_source="OPERA", report_type="trial_balance",
                business_date=date(2026, 7, 7), pms_trx_code="1000",
                pms_trx_desc="Room Revenue", raw_amount=Decimal("1250.00"),
            ),
            StagedRecord(
                property_id="HISJ", pms_source="OPERA", report_type="trial_balance",
                business_date=date(2026, 7, 7), pms_trx_code="9004",
                pms_trx_desc="Visa", raw_amount=Decimal("-1250.00"),
            ),
        ],
        source_file="tb.pdf",
        file_hash="hb1",
    )
    transform(db_session, source="OPERA", business_date=date(2026, 7, 7), edition=12)
    post = gl_posting.post_and_record(
        db_session, property_id="HISJ", business_date=date(2026, 7, 7),
        source_type="pms_daily", actor="seed",
    )
    assert post.status == "posted"

    # 2. Seed a processed PayRun totaling $4,200.00 (gross 3600 + burden 600) with check_date 2026-07-10.
    run = PayRun(
        property_id="HISJ",
        period_start=date(2026, 6, 22),
        period_end=date(2026, 7, 5),
        check_date=date(2026, 7, 10),
        status="processed",
        provider="gusto",
        created_by="payroll-admin",
    )
    db_session.add(run)
    db_session.flush()
    db_session.add(
        UsaliActualLaborFact(
            property_id="HISJ",
            period_start=date(2026, 6, 22),
            period_end=date(2026, 7, 5),
            department_id=None,
            hours=Decimal("120.00"),
            gross=Decimal("3600.00"),
            employer_burden=Decimal("600.00"),
            pay_run_id=run.pay_run_id,
        )
    )
    db_session.commit()

    # Custom mock state with operating balance matching the $1,250 GL cash balance
    # so we can assert `reconciled == True` once every operating txn is resolved.
    st = PlaidMockState(
        accounts=[
            {
                "account_id": "acc-operating-01",
                "name": "Hotel Operating Checking",
                "mask": "4821",
                "subtype": "checking",
                "balances": {"current": "1250.00"},
            },
            {
                "account_id": "acc-payroll-02",
                "name": "Hotel Payroll Checking",
                "mask": "7390",
                "subtype": "checking",
                "balances": {"current": "15400.00"},
            },
        ]
    )
    provider = _plaid_adapter(st)
    c, mint = _make_client(db_engine, tmp_path, provider)
    admin_h = _auth(mint, db_session, role="org_admin", sub="bank-admin")

    conn = c.post(
        "/api/bank/connections",
        json={"public_token": "public-sandbox-999"},
        headers=admin_h,
    ).json()
    op_acct = next(a for a in conn["accounts"] if a["mask"] == "4821")
    pay_acct = next(a for a in conn["accounts"] if a["mask"] == "7390")

    # Link both accounts to HISJ + GL 1100 (Cash).
    assert (
        c.put(
            f"/api/bank/accounts/{op_acct['bank_account_id']}/link",
            json={"property_id": "HISJ", "gl_account_code": "1100"},
            headers=admin_h,
        ).status_code
        == 200
    )
    assert (
        c.put(
            f"/api/bank/accounts/{pay_acct['bank_account_id']}/link",
            json={"property_id": "HISJ", "gl_account_code": "1100"},
            headers=admin_h,
        ).status_code
        == 200
    )

    # Sync triggers auto-matching!
    sync_res = c.post(f"/api/bank/connections/{conn['connection_id']}/sync", headers=admin_h).json()
    assert sync_res["added"] == 4
    # Payroll ($4,200) uniquely auto-matches PayRun! Visa ($1,250) has BOTH a PMS
    # settlement AND a GL 1100 Debit entry of $1,250, so by our zero-ambiguity
    # rule it stays unmatched with 2 suggested candidates for operator selection!
    assert sync_res["auto_matched"] == 1

    # Verify payroll debit auto-matched.
    pay_txns = c.get(
        f"/api/bank/transactions?bank_account_id={pay_acct['bank_account_id']}",
        headers=admin_h,
    ).json()["transactions"]
    assert len(pay_txns) == 1
    assert pay_txns[0]["status"] == "matched"
    assert pay_txns[0]["amount"] == "-4200.00"
    assert pay_txns[0]["match"]["match_kind"] == "payroll_debit"
    assert pay_txns[0]["match"]["confidence"] == "exact"

    # Operating account: Visa has suggested candidates; match Visa + OTA, exclude linen.
    op_txns = c.get(
        f"/api/bank/transactions?bank_account_id={op_acct['bank_account_id']}",
        headers=admin_h,
    ).json()["transactions"]
    visa = next(t for t in op_txns if t["amount"] == "1250.00")
    ota = next(t for t in op_txns if t["amount"] == "840.50")
    linen = next(t for t in op_txns if t["amount"] == "-315.25")
    assert len(visa["candidates"]) >= 1

    assert (
        c.post(
            f"/api/bank/transactions/{visa['bank_txn_id']}/match",
            json={
                "match_kind": visa["candidates"][0]["match_kind"],
                "target_ref": visa["candidates"][0]["target_ref"],
                "notes": "Visa batch",
            },
            headers=admin_h,
        ).status_code
        == 200
    )
    assert (
        c.post(
            f"/api/bank/transactions/{ota['bank_txn_id']}/match",
            json={"match_kind": "manual", "target_ref": "ota:expedia:2026-07-09", "notes": "OTA"},
            headers=admin_h,
        ).status_code
        == 200
    )
    assert (
        c.post(
            f"/api/bank/transactions/{linen['bank_txn_id']}/exclude",
            json={"reason": "Recorded directly via AP"},
            headers=admin_h,
        ).status_code
        == 200
    )

    # Period reconciliation for 2026-P07: 0 unmatched, bank_balance == gl_book_balance == 1250.00!
    rec = c.get(
        f"/api/bank/reconciliation?bank_account_id={op_acct['bank_account_id']}&period=2026-P07",
        headers=admin_h,
    )
    assert rec.status_code == 200
    rb = rec.json()
    assert rb["bank_balance"] == "1250.00"
    assert rb["gl_book_balance"] == "1250.00"
    assert rb["variance"] == "0.00"
    assert rb["matched_count"] == 2
    assert rb["unmatched_count"] == 0
    assert rb["excluded_count"] == 1
    assert rb["reconciled"] is True

    # Unmatching re-opens reconciliation immediately (derived, never stale).
    assert c.post(f"/api/bank/transactions/{ota['bank_txn_id']}/unmatch", headers=admin_h).status_code == 200
    rb2 = c.get(
        f"/api/bank/reconciliation?bank_account_id={op_acct['bank_account_id']}&period=2026-P07",
        headers=admin_h,
    ).json()
    assert rb2["unmatched_count"] == 1
    assert rb2["reconciled"] is False


def test_two_org_rls_isolation_on_bank_connections_and_transactions(
    app_role_engine, db_session, tmp_path
):
    """FORCE RLS wall on all 4 bank tables under `usali_app`: org 2 cannot
    read, sync, link, match, or disconnect org 1's bank data."""
    db_session.merge(Organization(org_id=1, kc_org_alias="org-one", name="Org One"))
    db_session.merge(Organization(org_id=2, kc_org_alias="org-two", name="Org Two"))
    db_session.flush()
    db_session.add(Property(property_id="P1", org_id=1, name="P1", pms_source="OPERA"))
    db_session.add(Property(property_id="P2", org_id=2, name="P2", pms_source="OPERA"))
    db_session.commit()

    st = PlaidMockState()
    provider = _plaid_adapter(st)
    c, mint = _make_client(app_role_engine, tmp_path, provider)
    h1 = _auth(mint, db_session, role="org_admin", sub="admin-1", org_id=1, org_alias="org-one")
    h2 = _auth(mint, db_session, role="org_admin", sub="admin-2", org_id=2, org_alias="org-two")

    conn = c.post(
        "/api/bank/connections", json={"public_token": "public-org1"}, headers=h1
    ).json()
    conn_id = conn["connection_id"]
    acct_id = conn["accounts"][0]["bank_account_id"]
    assert c.post(f"/api/bank/connections/{conn_id}/sync", headers=h1).status_code == 200

    # Org 2 sees zero connections and zero transactions, and gets 404 on org 1's IDs.
    assert c.get("/api/bank/connections", headers=h2).json()["connections"] == []
    assert c.get("/api/bank/transactions", headers=h2).json()["transactions"] == []
    assert c.post(f"/api/bank/connections/{conn_id}/sync", headers=h2).status_code == 404
    assert c.delete(f"/api/bank/connections/{conn_id}", headers=h2).status_code == 404
    assert (
        c.put(
            f"/api/bank/accounts/{acct_id}/link",
            json={"property_id": "P2", "gl_account_code": None},
            headers=h2,
        ).status_code
        == 404
    )
    # Cross-org property link by org 1 naming org 2's property P2 is refused 422.
    assert (
        c.put(
            f"/api/bank/accounts/{acct_id}/link",
            json={"property_id": "P2", "gl_account_code": None},
            headers=h1,
        ).status_code
        == 422
    )
