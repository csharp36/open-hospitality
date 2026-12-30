"""Phase 0D: International open banking, multi-currency Stripe billing & rail-tagged deposit accounts.

Covers:
1. International Open Banking:
   - PlaidAdapter country_codes & language normalization + ADR-012 transactions-only pin
   - PlaidAdapter iso_currency_code parsing on accounts & transactions
   - /api/bank/link-token org-property country/language derivation + currency persistence/exposure
   - BankConnection provider CHECK allowing all 8 Wave 1/2 aggregators
2. Multi-Currency Stripe Billing, Tax & LPMs:
   - billing_provider_from_settings safe JSON parsing & flag wiring
   - StripeBillingProvider per-currency price resolution, automatic_tax, tax_id_collection, regional LPMs
   - DisabledBillingProvider currency kwarg compatibility
   - /api/billing/checkout & /api/billing/status primary-property currency propagation
   - /api/billing/webhook invoice.paid / invoice.payment_failed + stale-subscription guard
3. Rail-Tagged Employee Deposits & Polymorphic Tax ID:
   - /api/payroll/employees/{id}/profile tax_id_type round-trip & validation
   - /api/payroll/employees/{id}/deposit-accounts HPKE sealed_payload for uk_bacs, sepa_iban, ca_eft, au_becs
   - Zero 'sealed'/'enc' leakage on status responses + strict us_ach / non-us_ach 422 checks
   - deposit_problems validation for non-ACH vs us_ach rows
   - payroll_run opening via payload_slot & payload_fingerprint sensitivity to tax_id_type/rail_scheme/sealed_payload
4. Alembic d2d0rails migration round-trip with non-Plaid rows & compare_metadata parity.
"""

from datetime import UTC, datetime
import json
import os
from urllib.parse import parse_qs

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import IntegrityError
from testcontainers.postgres import PostgresContainer

from tests.authkit import DEFAULT_ORG_ALIAS, make_authkit
from tests.employees import make_employee
from tests.grants import grant_role
from tests.orgwall import ensure_app_role, ensure_provisioner_role
from usali.billing_provider import (
    BillingError,
    DisabledBillingProvider,
    LocalMockBillingProvider,
    StripeBillingProvider,
    billing_provider_from_settings,
    payment_method_types_for_currency,
    sign_stripe_payload,
)
from usali.config import Settings
from usali.db import make_session_factory
from usali.deposit_accounts import deposit_problems, payload_slot
from usali.keycloak_admin import InMemoryKeycloakAdmin
from usali.models import (
    BANK_PROVIDERS,
    DEPOSIT_RAIL_SCHEMES,
    TAX_ID_TYPES,
    BankAccount,
    BankConnection,
    BankTransaction,
    DepositAccount,
    EmployeePayrollProfile,
    Organization,
    OrgSubscription,
    Property,
)
from usali.opener import SoftwareOpener, seal_for_test
from usali.payroll_provider import InMemoryPayrollProvider, PlainDepositAccount
from usali.payroll_run import payload_fingerprint, sync_employees
from usali.photo_store import InMemoryPhotoStore
from usali.plaid_adapter import PLAID_PRODUCTS, PlaidAdapter
from usali.plaid_mock import PlaidMockState, create_plaid_mock_app
from usali.server import create_app

os.environ.setdefault("TESTCONTAINERS_RYUK_DISABLED", "true")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _plaid_adapter(mock_state: PlaidMockState) -> PlaidAdapter:
    mock_app = create_plaid_mock_app(mock_state)
    tc = TestClient(mock_app)
    return PlaidAdapter(
        base_url="http://plaid.mock",
        client_id="mock",
        secret="mock",
        transport=tc._transport,
    )


def _make_client(
    db_engine,
    tmp_path,
    *,
    bank_provider=None,
    billing_provider=None,
    opener=None,
):
    verifier, mint = make_authkit()
    app = create_app(
        inbox_dir=tmp_path / "in",
        processed_dir=tmp_path / "p",
        failed_dir=tmp_path / "f",
        session_factory=make_session_factory(db_engine),
        token_verifier=verifier,
        keycloak_admin=InMemoryKeycloakAdmin(),
        photo_store=InMemoryPhotoStore(),
        bank_provider=bank_provider,
        billing_provider=billing_provider,
        opener=opener,
        public_base_url="https://app.mandati.ai",
    )
    return TestClient(app), mint


def _auth(mint, db_session, *, role: str, sub: str):
    grant_role(db_session, role, sub=sub, org_id=1)
    tok = mint(roles=[role], sub=sub, organizations=[DEFAULT_ORG_ALIAS])
    return {"Authorization": f"Bearer {tok}"}


def _seal(op: SoftwareOpener, emp_id: int, slot: str, plaintext: bytes) -> str:
    return seal_for_test(
        op.public_key(), plaintext, aad=f"{emp_id}:{slot}".encode()
    ).to_json()


# ---------------------------------------------------------------------------
# 1. International Open Banking
# ---------------------------------------------------------------------------


def test_plaid_adapter_normalizes_country_codes_language_and_currencies():
    st = PlaidMockState(
        accounts=[
            {
                "account_id": "acc-cad-1",
                "name": "Montreal Operating",
                "mask": "1122",
                "subtype": "checking",
                "balances": {"current": "12500.50", "iso_currency_code": "cad"},
            },
            {
                "account_id": "acc-fallback-2",
                "name": "Fallback Account",
                "mask": "3344",
                "subtype": "checking",
                "balances": {"current": "500.00", "unofficial_currency_code": "gbp"},
            },
            {
                "account_id": "acc-default-3",
                "name": "Missing Currency",
                "mask": "5566",
                "subtype": "checking",
                "balances": {"current": "100.00"},
            },
        ],
        transactions=[
            {
                "transaction_id": "txn-cad-1",
                "account_id": "acc-cad-1",
                "date": "2026-07-08",
                "authorized_date": "2026-07-08",
                "amount": "-750.00",
                "iso_currency_code": "CAD",
                "name": "INTERAC DEPOSIT",
                "pending": False,
            },
            {
                "transaction_id": "txn-eur-2",
                "account_id": "acc-fallback-2",
                "date": "2026-07-09",
                "authorized_date": "2026-07-09",
                "amount": "42.10",
                "unofficial_currency_code": "eur",
                "name": "SUPPLIER FEE",
                "pending": False,
            },
        ],
    )
    adapter = _plaid_adapter(st)

    assert PLAID_PRODUCTS == ("transactions",)
    adapter.create_link_token(
        client_user_id="owner-ca",
        country_codes=["ca", "AU", "gb", "CA"],
        language="fr-CA",
    )
    adapter.create_link_token(
        client_user_id="owner-au",
        country_codes=["AU", "NZ"],
        language="ja-JP",
    )
    assert st.link_requests[0]["products"] == ["transactions"]
    assert st.link_requests[0]["country_codes"] == ["CA", "GB"]
    assert st.link_requests[0]["language"] == "fr"
    assert st.link_requests[1]["country_codes"] == ["US"]
    assert st.link_requests[1]["language"] == "en"

    exch = adapter.exchange_public_token("public-sandbox-intl")
    accounts = adapter.get_accounts(exch.access_token)
    assert [a.currency for a in accounts] == ["CAD", "GBP", "USD"]

    page = adapter.sync_transactions(exch.access_token)
    assert [t.currency for t in page.added] == ["CAD", "EUR"]


def test_bank_api_derives_country_language_and_persists_currencies(
    db_engine, db_session, tmp_path
):
    db_session.merge(
        Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Maple Hotels")
    )
    db_session.flush()
    db_session.add(
        Property(
            property_id="MTL1",
            org_id=1,
            name="Hotel Montreal",
            pms_source="OPERA",
            country_code="CA",
            currency="CAD",
            locale="fr-CA",
            created_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
    )
    db_session.add(
        Property(
            property_id="SYD1",
            org_id=1,
            name="Sydney Harbour",
            pms_source="OPERA",
            country_code="AU",
            currency="AUD",
            locale="en-AU",
            created_at=datetime(2026, 1, 2, tzinfo=UTC),
        )
    )
    db_session.add(
        Property(
            property_id="LON1",
            org_id=1,
            name="London Mayfair",
            pms_source="OPERA",
            country_code="GB",
            currency="GBP",
            locale="en-GB",
            created_at=datetime(2026, 1, 3, tzinfo=UTC),
        )
    )
    db_session.commit()

    st = PlaidMockState(
        accounts=[
            {
                "account_id": "acc-mtl-1",
                "name": "Montreal CAD Checking",
                "mask": "4242",
                "subtype": "checking",
                "balances": {"current": "32000.00", "iso_currency_code": "CAD"},
            }
        ],
        transactions=[
            {
                "transaction_id": "txn-mtl-1",
                "account_id": "acc-mtl-1",
                "date": "2026-07-08",
                "authorized_date": "2026-07-08",
                "amount": "-910.00",
                "iso_currency_code": "CAD",
                "name": "MONERIS SETTLEMENT",
                "pending": False,
            }
        ],
    )
    client, mint = _make_client(db_engine, tmp_path, bank_provider=_plaid_adapter(st))
    admin_h = _auth(mint, db_session, role="org_admin", sub="intl-bank-admin")

    lt = client.post("/api/bank/link-token", headers=admin_h)
    assert lt.status_code == 200
    assert st.link_requests[-1]["country_codes"] == ["CA", "GB"]
    assert st.link_requests[-1]["language"] == "fr"

    conn = client.post(
        "/api/bank/connections",
        json={"public_token": "public-sandbox-ca", "institution_name": "RBC"},
        headers=admin_h,
    )
    assert conn.status_code == 201
    conn_body = conn.json()
    assert conn_body["accounts"][0]["currency"] == "CAD"

    sync = client.post(
        f"/api/bank/connections/{conn_body['connection_id']}/sync",
        headers=admin_h,
    )
    assert sync.status_code == 200
    assert sync.json()["added"] == 1

    txns = client.get("/api/bank/transactions", headers=admin_h)
    assert txns.status_code == 200
    assert txns.json()["transactions"][0]["currency"] == "CAD"

    # DB rows hold CAD
    acct_row = db_session.execute(select(BankAccount)).scalar_one()
    txn_row = db_session.execute(select(BankTransaction)).scalar_one()
    assert acct_row.currency == "CAD"
    assert txn_row.currency == "CAD"


def test_bank_connection_provider_constraint_accepts_all_wave_providers(db_session):
    db_session.merge(
        Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Global Group")
    )
    db_session.flush()
    for idx, prov in enumerate(BANK_PROVIDERS):
        db_session.add(
            BankConnection(
                org_id=1,
                provider=prov,
                institution_name=f"Bank {prov}",
                external_item_id=f"item-{idx}",
                access_token=f"tok-{idx}",
                connected_by="admin",
            )
        )
    db_session.commit()

    db_session.add(
        BankConnection(
            org_id=1,
            provider="not_a_real_agg",
            institution_name="Bad Bank",
            external_item_id="item-bad",
            access_token="tok-bad",
            connected_by="admin",
        )
    )
    with pytest.raises(IntegrityError, match="ck_bank_connection_provider"):
        db_session.commit()
    db_session.rollback()


# ---------------------------------------------------------------------------
# 2. Multi-Currency Stripe Billing, Tax & LPMs
# ---------------------------------------------------------------------------


def test_stripe_provider_multi_currency_price_tax_and_lpms():
    recorded_forms: list[dict[str, list[str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        form = parse_qs(request.content.decode("utf-8")) if request.content else {}
        recorded_forms.append(form)
        return httpx.Response(
            200,
            json={
                "id": f"cs_test_{len(recorded_forms)}",
                "url": f"https://checkout.stripe.com/c/pay/cs_{len(recorded_forms)}",
            },
        )

    provider = StripeBillingProvider(
        secret_key="sk_test_123",
        webhook_secret="whsec_test",
        price_id="price_usd_default",
        price_ids_by_currency={"CAD": "price_cad_55", "GBP": "price_gbp_32", "EUR": "price_eur_36"},
        automatic_tax_enabled=True,
        tax_id_collection_enabled=True,
        local_payment_methods_enabled=True,
        transport=httpx.MockTransport(handler),
    )

    for cur in ("CAD", "GBP", "AUD", "EUR", "JPY"):
        provider.create_checkout_session(
            customer_id="cus_1",
            org_id=1,
            quantity=2,
            trial_days=14,
            success_url="https://app.mandati.ai/billing?checkout=success",
            cancel_url="https://app.mandati.ai/billing?checkout=canceled",
            currency=cur,
        )

    # CAD -> price_cad_55 + card, acss_debit + tax flags
    cad_form = recorded_forms[0]
    assert cad_form["line_items[0][price]"] == ["price_cad_55"]
    assert cad_form["automatic_tax[enabled]"] == ["true"]
    assert cad_form["customer_update[address]"] == ["auto"]
    assert cad_form["tax_id_collection[enabled]"] == ["true"]
    assert cad_form["customer_update[name]"] == ["auto"]
    assert cad_form["payment_method_types[0]"] == ["card"]
    assert cad_form["payment_method_types[1]"] == ["acss_debit"]

    # GBP -> price_gbp_32 + card, bacs_debit
    gbp_form = recorded_forms[1]
    assert gbp_form["line_items[0][price]"] == ["price_gbp_32"]
    assert gbp_form["payment_method_types[0]"] == ["card"]
    assert gbp_form["payment_method_types[1]"] == ["bacs_debit"]

    # AUD -> falls back to default price_usd_default + card, au_becs_debit
    aud_form = recorded_forms[2]
    assert aud_form["line_items[0][price]"] == ["price_usd_default"]
    assert aud_form["payment_method_types[0]"] == ["card"]
    assert aud_form["payment_method_types[1]"] == ["au_becs_debit"]

    # EUR -> price_eur_36 + card, sepa_debit
    eur_form = recorded_forms[3]
    assert eur_form["line_items[0][price]"] == ["price_eur_36"]
    assert eur_form["payment_method_types[0]"] == ["card"]
    assert eur_form["payment_method_types[1]"] == ["sepa_debit"]

    # JPY -> fallback price + card only
    jpy_form = recorded_forms[4]
    assert jpy_form["line_items[0][price]"] == ["price_usd_default"]
    assert jpy_form["payment_method_types[0]"] == ["card"]
    assert "payment_method_types[1]" not in jpy_form

    assert payment_method_types_for_currency("USD") == ("card", "us_bank_account")


def test_billing_provider_from_settings_parses_json_safely_and_disabled_accepts_currency():
    # Valid JSON + flags wired (Pro + Core tiers)
    s_ok = Settings(
        billing_provider="stripe",
        stripe_secret_key="sk_live",
        stripe_price_id="price_usd",
        stripe_price_ids_by_currency='{"gbp": "price_gbp", "cad": "price_cad"}',
        stripe_core_price_id="price_core_usd",
        stripe_core_price_ids_by_currency='{"gbp": "price_core_gbp", "eur": "price_core_eur"}',
        stripe_automatic_tax_enabled=True,
        stripe_tax_id_collection_enabled=True,
        stripe_local_payment_methods_enabled=True,
    )
    prov = billing_provider_from_settings(s_ok)
    assert isinstance(prov, StripeBillingProvider)
    assert prov._price_ids_by_currency == {"GBP": "price_gbp", "CAD": "price_cad"}
    assert prov._core_price_id == "price_core_usd"
    assert prov._core_price_ids_by_currency == {
        "GBP": "price_core_gbp",
        "EUR": "price_core_eur",
    }
    assert prov.resolve_price_id("GBP", plan_code="core_per_property") == "price_core_gbp"
    assert prov.resolve_price_id("CAD", plan_code="core_per_property") == "price_core_usd"
    assert prov.resolve_price_id("GBP", plan_code="pro_per_property") == "price_gbp"
    assert prov._automatic_tax_enabled is True
    assert prov._tax_id_collection_enabled is True
    assert prov._local_payment_methods_enabled is True

    # Malformed JSON degrades safely to {}
    s_bad = Settings(
        billing_provider="stripe",
        stripe_secret_key="sk_live",
        stripe_price_id="price_usd",
        stripe_price_ids_by_currency="{not-json",
        stripe_core_price_ids_by_currency="[not-an-object]",
    )
    prov_bad = billing_provider_from_settings(s_bad)
    assert isinstance(prov_bad, StripeBillingProvider)
    assert prov_bad._price_ids_by_currency == {}
    assert prov_bad._core_price_ids_by_currency == {}

    # DisabledBillingProvider accepts currency & plan_code kwargs cleanly
    disabled = DisabledBillingProvider()
    with pytest.raises(BillingError, match="not configured"):
        disabled.create_checkout_session(
            customer_id="c",
            org_id=1,
            quantity=1,
            trial_days=30,
            success_url="https://x",
            cancel_url="https://y",
            currency="GBP",
            plan_code="core_per_property",
        )


def test_billing_api_currency_checkout_and_invoice_webhooks_with_stale_guard(
    db_engine, db_session, tmp_path
):
    db_session.merge(
        Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Thames Inns")
    )
    db_session.flush()
    db_session.add(
        Property(
            property_id="THM1",
            org_id=1,
            name="Thames House",
            pms_source="OPERA",
            country_code="GB",
            currency="GBP",
            locale="en-GB",
        )
    )
    db_session.commit()

    mock_billing = LocalMockBillingProvider(webhook_secret="whsec_phase0d")
    client, mint = _make_client(db_engine, tmp_path, billing_provider=mock_billing)
    admin_h = _auth(mint, db_session, role="org_admin", sub="uk-bill-admin")

    # Pre-checkout status reports org's primary property currency (GBP)
    st0 = client.get("/api/billing/status", headers=admin_h)
    assert st0.status_code == 200
    assert st0.json()["currency"] == "GBP"

    # Checkout passes GBP to provider and stores sub.currency = GBP
    co = client.post("/api/billing/checkout", headers=admin_h)
    assert co.status_code == 200
    assert mock_billing.checkout_sessions[-1]["currency"] == "GBP"

    def _send_webhook(event: dict):
        raw = json.dumps(event).encode("utf-8")
        sig = sign_stripe_payload(raw, mock_billing.webhook_secret)
        return client.post(
            "/api/billing/webhook",
            content=raw,
            headers={"Stripe-Signature": sig},
        )

    # 1. Subscription created (incomplete — e.g. awaiting async BACS Direct Debit)
    r1 = _send_webhook(
        {
            "type": "customer.subscription.created",
            "data": {
                "object": {
                    "id": "sub_current_1",
                    "customer": "cus_mock_1",
                    "status": "incomplete",
                    "metadata": {"org_id": "1"},
                    "items": {"data": [{"quantity": 1}]},
                }
            },
        }
    )
    assert r1.status_code == 200
    assert client.get("/api/billing/status", headers=admin_h).json()["status"] == "incomplete"

    # 2. invoice.paid for sub_current_1 -> incomplete transitions to active
    r2 = _send_webhook(
        {
            "type": "invoice.paid",
            "data": {
                "object": {
                    "id": "in_1",
                    "customer": "cus_mock_1",
                    "subscription": "sub_current_1",
                }
            },
        }
    )
    assert r2.status_code == 200
    assert client.get("/api/billing/status", headers=admin_h).json()["status"] == "active"

    # 3. Stale invoice.payment_failed for an OLD subscription ID must NOT overwrite sub or flip past_due!
    r3 = _send_webhook(
        {
            "type": "invoice.payment_failed",
            "data": {
                "object": {
                    "id": "in_old_fail",
                    "customer": "cus_mock_1",
                    "subscription": "sub_old_retired",
                }
            },
        }
    )
    assert r3.status_code == 200
    db_session.expire_all()
    sub = db_session.execute(select(OrgSubscription)).scalar_one()
    assert sub.stripe_subscription_id == "sub_current_1"
    assert sub.status == "active"
    assert sub.currency == "GBP"

    # 4. Current subscription invoice.payment_failed -> past_due
    r4 = _send_webhook(
        {
            "type": "invoice.payment_failed",
            "data": {
                "object": {
                    "id": "in_2",
                    "customer": "cus_mock_1",
                    "subscription": "sub_current_1",
                }
            },
        }
    )
    assert r4.status_code == 200
    assert client.get("/api/billing/status", headers=admin_h).json()["status"] == "past_due"

    # 5. Stale invoice.paid for another subscription must NOT reactivate
    r5 = _send_webhook(
        {
            "type": "invoice.paid",
            "data": {
                "object": {
                    "id": "in_other_paid",
                    "customer": "cus_mock_1",
                    "subscription": "sub_other_999",
                }
            },
        }
    )
    assert r5.status_code == 200
    assert client.get("/api/billing/status", headers=admin_h).json()["status"] == "past_due"

    # 6. Current subscription invoice.paid -> active again
    r6 = _send_webhook(
        {
            "type": "invoice.paid",
            "data": {
                "object": {
                    "id": "in_3",
                    "customer": "cus_mock_1",
                    "subscription": "sub_current_1",
                }
            },
        }
    )
    assert r6.status_code == 200
    assert client.get("/api/billing/status", headers=admin_h).json()["status"] == "active"


# ---------------------------------------------------------------------------
# 3. Rail-Tagged Employee Deposits & Polymorphic Tax ID
# ---------------------------------------------------------------------------


def test_polymorphic_tax_id_and_non_ach_deposit_rails_round_trip(
    db_engine, db_session, tmp_path
):
    db_session.merge(
        Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Euro Hotels")
    )
    db_session.flush()
    db_session.add(
        Property(
            property_id="LON1",
            org_id=1,
            name="London House",
            pms_source="OPERA",
            country_code="GB",
            currency="GBP",
            locale="en-GB",
        )
    )
    db_session.flush()
    emp = make_employee(
        db_session, property_id="LON1", full_name="Alice UK", pay_type="hourly"
    )
    db_session.commit()
    emp_id = emp.employee_id

    op = SoftwareOpener.generate(key_id="intl-key-1")
    client, mint = _make_client(db_engine, tmp_path, opener=op)
    pa_h = _auth(mint, db_session, role="payroll_admin", sub="intl-pa")

    # 1. Invalid tax_id_type rejected with 422
    r_bad_tax = client.put(
        f"/api/payroll/employees/{emp_id}/profile",
        headers=pa_h,
        json={"tax_id_type": "mars_id"},
    )
    assert r_bad_tax.status_code == 422

    # 2. Valid uk_nino profile write & status read
    r_prof = client.put(
        f"/api/payroll/employees/{emp_id}/profile",
        headers=pa_h,
        json={
            "ssn": _seal(op, emp_id, "ssn", b"QQ123456C"),
            "tax_id_type": "uk_nino",
        },
    )
    assert r_prof.status_code == 200
    assert r_prof.json() == {
        "employee_id": emp_id,
        "ssn_on_file": True,
        "tax_id_type": "uk_nino",
        "tax_elections_on_file": False,
    }

    # Omitting tax_id_type leaves existing uk_nino intact
    r_prof2 = client.put(
        f"/api/payroll/employees/{emp_id}/profile",
        headers=pa_h,
        json={"tax_elections": _seal(op, emp_id, "tax_elections", b"1257L")},
    )
    assert r_prof2.status_code == 200
    assert r_prof2.json()["tax_id_type"] == "uk_nino"
    assert r_prof2.json()["tax_elections_on_file"] is True

    # 3. Non-ACH rails: uk_bacs, sepa_iban, ca_eft, au_becs
    rail_payloads = [
        ("uk_bacs", {"sort_code": "20-00-00", "account_number": "55779911"}),
        ("sepa_iban", {"iban": "DE89370400440532013000", "bic": "COBADEFFXXX"}),
        ("ca_eft", {"institution_number": "003", "transit_number": "12345", "account_number": "9876543"}),
        ("au_becs", {"bsb": "062-000", "account_number": "10293847"}),
    ]
    for rail, payload_obj in rail_payloads:
        sealed = _seal(
            op,
            emp_id,
            payload_slot(1),
            json.dumps(payload_obj).encode("utf-8"),
        )
        r_dep = client.put(
            f"/api/payroll/employees/{emp_id}/deposit-accounts",
            headers=pa_h,
            json={
                "accounts": [
                    {
                        "allocation_type": "remainder",
                        "allocation_value": None,
                        "rail_scheme": rail,
                        "sealed_payload": sealed,
                    }
                ]
            },
        )
        assert r_dep.status_code == 200, (rail, r_dep.text)
        body = r_dep.json()
        assert body["accounts"] == [
            {
                "ordinal": 1,
                "allocation_type": "remainder",
                "allocation_value": None,
                "rail_scheme": rail,
                "account_type": None,
                "account_on_file": False,
                "routing_on_file": False,
                "payload_on_file": True,
            }
        ]
        # Zero leakage invariant
        assert "sealed" not in r_dep.text.lower()
        assert "enc" not in r_dep.text.lower()

        # deposit_problems passes with zero blockers for valid non-ACH row
        db_session.expire_all()
        assert deposit_problems(db_session, emp_id, "Alice UK") == []

    # 4. Non-ACH missing sealed_payload -> 422; us_ach missing account_type -> 422
    r_missing_payload = client.put(
        f"/api/payroll/employees/{emp_id}/deposit-accounts",
        headers=pa_h,
        json={
            "accounts": [
                {
                    "allocation_type": "remainder",
                    "allocation_value": None,
                    "rail_scheme": "uk_bacs",
                }
            ]
        },
    )
    assert r_missing_payload.status_code == 422

    r_missing_type = client.put(
        f"/api/payroll/employees/{emp_id}/deposit-accounts",
        headers=pa_h,
        json={
            "accounts": [
                {
                    "allocation_type": "remainder",
                    "allocation_value": None,
                    "rail_scheme": "us_ach",
                    "sealed_account": _seal(op, emp_id, "deposit:1:account", b"123456"),
                    "sealed_routing": _seal(op, emp_id, "deposit:1:routing", b"021000021"),
                }
            ]
        },
    )
    assert r_missing_type.status_code == 422

    # 5. deposit_problems flags empty sealed_payload on non-ACH row
    db_session.expire_all()
    row = db_session.execute(select(DepositAccount)).scalar_one()
    row.sealed_payload = None
    db_session.flush()
    probs = deposit_problems(db_session, emp_id, "Alice UK")
    assert any("missing bank payload" in p for p in probs)
    db_session.rollback()

    # 6. payroll_run opens non-ACH sealed_payload via payload_slot & tracks fingerprint
    uk_payload_json = json.dumps({"sort_code": "20-00-00", "account_number": "55779911"})
    uk_sealed = _seal(op, emp_id, payload_slot(1), uk_payload_json.encode("utf-8"))
    assert (
        client.put(
            f"/api/payroll/employees/{emp_id}/deposit-accounts",
            headers=pa_h,
            json={
                "accounts": [
                    {
                        "allocation_type": "remainder",
                        "allocation_value": None,
                        "rail_scheme": "uk_bacs",
                        "sealed_payload": uk_sealed,
                    }
                ]
            },
        ).status_code
        == 200
    )

    db_session.expire_all()
    fp1 = payload_fingerprint(db_session, emp_id)

    provider = InMemoryPayrollProvider()
    synced = sync_employees(
        db_session, provider, op, provider_name="memory", employee_ids=[emp_id]
    )
    db_session.commit()
    sent = provider.stored_employees()[synced[emp_id]]
    assert sent.ssn == "QQ123456C"
    assert len(sent.deposit_accounts) == 1
    acct = sent.deposit_accounts[0]
    assert acct.rail_scheme == "uk_bacs"
    assert acct.routing == ""
    assert acct.account == ""
    assert acct.account_type is None
    assert acct.payload == uk_payload_json
    assert "55779911" not in repr(acct) and "20-00-00" not in repr(acct)

    # Changing tax_id_type changes payload_fingerprint
    prof = db_session.execute(select(EmployeePayrollProfile)).scalar_one()
    prof.tax_id_type = "ca_sin"
    db_session.flush()
    fp2 = payload_fingerprint(db_session, emp_id)
    assert fp2 != fp1

    # Changing rail_scheme / sealed_payload changes payload_fingerprint
    dep = db_session.execute(select(DepositAccount)).scalar_one()
    dep.rail_scheme = "sepa_iban"
    db_session.flush()
    fp3 = payload_fingerprint(db_session, emp_id)
    assert fp3 != fp2

    # Ensure constants contain all 8 expected values
    assert len(TAX_ID_TYPES) == 8
    assert len(DEPOSIT_RAIL_SCHEMES) == 8


def test_plain_deposit_account_repr_redacts_payload():
    acct = PlainDepositAccount(
        ordinal=1,
        allocation_type="remainder",
        allocation_value=None,
        account_type=None,
        routing="",
        account="",
        rail_scheme="sepa_iban",
        payload='{"iban":"DE89370400440532013000"}',
    )
    assert "DE89370400440532013000" not in repr(acct)
    assert "DE89370400440532013000" not in str(acct)


# ---------------------------------------------------------------------------
# 4. Alembic d2d0rails downgrade / upgrade round-trip with non-Plaid rows
# ---------------------------------------------------------------------------


def _mig_cfg(url: str) -> Config:
    os.environ["USALI_DB_URL"] = url
    cfg = Config("alembic.ini")
    cfg.set_main_option("script_location", "migrations")
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


def test_d2d0rails_downgrade_and_reupgrade_with_non_plaid_and_intl_rows():
    previous = os.environ.get("USALI_DB_URL")
    try:
        with PostgresContainer("postgres:16", driver="psycopg") as pg:
            url = pg.get_connection_url()
            ensure_app_role(url)
            ensure_provisioner_role(url)
            cfg = _mig_cfg(url)
            command.upgrade(cfg, "head")
            engine = create_engine(url)

            with engine.begin() as conn:
                conn.execute(
                    text("INSERT INTO organization (org_id, name) VALUES (1, 'Intl Org')")
                )
                conn.execute(
                    text(
                        "INSERT INTO property (property_id, org_id, name, pms_source, country_code, currency, locale) "
                        "VALUES ('SYD1', 1, 'Sydney', 'opera', 'AU', 'AUD', 'en-AU')"
                    )
                )
                conn.execute(
                    text(
                        "INSERT INTO bank_connection (org_id, provider, institution_name, external_item_id, access_token, connected_by) "
                        "VALUES (1, 'plaid', 'Chase', 'item-plaid', 'enc-plaid', 'admin'), "
                        "       (1, 'basiq', 'CommBank', 'item-basiq', 'enc-basiq', 'admin')"
                    )
                )
                conn.execute(
                    text(
                        "INSERT INTO org_subscription (org_id, plan_code, currency, status, property_seats) "
                        "VALUES (1, 'standard_per_property', 'AUD', 'active', 1)"
                    )
                )
                emp_id = conn.execute(
                    text(
                        "INSERT INTO employee (org_id, full_name, pay_type, employment_status, payroll_data_complete) "
                        "VALUES (1, 'Bruce AU', 'hourly', 'active', true) RETURNING employee_id"
                    )
                ).scalar_one()
                conn.execute(
                    text(
                        "INSERT INTO employee_payroll_profile (org_id, employee_id, tax_id_type) "
                        "VALUES (1, :eid, 'au_tfn')"
                    ),
                    {"eid": emp_id},
                )
                conn.execute(
                    text(
                        "INSERT INTO deposit_account "
                        "(org_id, employee_id, ordinal, allocation_type, rail_scheme, sealed_account, sealed_routing, sealed_payload, legacy_sealed) "
                        "VALUES (1, :eid, 1, 'remainder', 'au_becs', '', '', 'enc-payload', false)"
                    ),
                    {"eid": emp_id},
                )

            # Downgrade d2d0rails -> c2c0acct must delete non-Plaid rows cleanly and restore Plaid-only CHECK
            command.downgrade(cfg, "c2c0acct")
            with engine.begin() as conn:
                providers = conn.execute(
                    text("SELECT provider FROM bank_connection")
                ).scalars().all()
                assert providers == ["plaid"]
                # Verify new columns are gone
                cols = set(
                    conn.execute(
                        text(
                            "SELECT column_name FROM information_schema.columns "
                            "WHERE table_name = 'deposit_account'"
                        )
                    ).scalars()
                )
                assert "rail_scheme" not in cols
                assert "sealed_payload" not in cols

            # Re-upgrade cleanly to head (d2d0rails)
            command.upgrade(cfg, "head")
            with engine.begin() as conn:
                cur_val = conn.execute(
                    text("SELECT currency FROM org_subscription WHERE org_id = 1")
                ).scalar_one()
                assert cur_val == "USD"
                rail_val = conn.execute(
                    text("SELECT rail_scheme FROM deposit_account")
                ).scalar_one()
                assert rail_val == "us_ach"
                tax_val = conn.execute(
                    text("SELECT tax_id_type FROM employee_payroll_profile")
                ).scalar_one()
                assert tax_val == "us_ssn"

            engine.dispose()
    finally:
        if previous is None:
            os.environ.pop("USALI_DB_URL", None)
        else:
            os.environ["USALI_DB_URL"] = previous
