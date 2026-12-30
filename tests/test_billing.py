"""Self-serve Stripe billing tests (OH-19, Sprint 4).

Covers:
- `StripeBillingProvider` HMAC-SHA256 webhook verification (valid, bad sig,
  expired replay, missing header) and Stripe REST v1 calls over `httpx.MockTransport`
- `Settings` production HTTPS guard for `stripe_base_url`
- `/api/billing/status`, `/api/billing/checkout`, `/api/billing/portal`,
  `/api/billing/webhook` (full Stripe lifecycle + bad signature 400 + audit)
- `/api/signup/complete` card-on-file Checkout handoff (enabled, provider error
  fallback, disabled)
- `POST /api/properties` automatic subscription seat sync (and error resilience)
- `/api/checklist` `billing` probe (`open` -> `done` on trialing/active, plus dismissal)
- Cross-org FORCE-RLS isolation on `org_subscription`
"""

from datetime import UTC, datetime
import json
import re
import time
from urllib.parse import parse_qs

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import ProgrammingError

from tests.authkit import DEFAULT_ORG_ALIAS, make_authkit
from tests.conftest import prod_settings
from tests.grants import grant_role
from tests.notifiers import CapturingNotifier
from tests.orgwall import app_role_url, provisioner_role_url
from usali import invites
from usali.billing_provider import (
    BillingError,
    DisabledBillingProvider,
    LocalMockBillingProvider,
    StripeBillingProvider,
    sign_stripe_payload,
    verify_stripe_signature,
)
from usali.db import make_engine, make_session_factory
from usali.keycloak_admin import InMemoryKeycloakAdmin
from usali.mapping.property_registry import ensure_default_org
from usali.models import AuditEvent, Organization, OrgSubscription, Property
from usali.photo_store import InMemoryPhotoStore
from usali.server import create_app
from usali.tenancy import RLS_ORG_VAR


# ---------------------------------------------------------------------------
# 1. StripeBillingProvider unit tests (HMAC + httpx.MockTransport)
# ---------------------------------------------------------------------------


def test_stripe_webhook_hmac_valid_invalid_and_expired():
    secret = "whsec_test_secret_123"
    payload = json.dumps({"id": "evt_1", "type": "checkout.session.completed"}).encode()
    now = 1_700_000_000

    valid_sig = sign_stripe_payload(payload, secret, timestamp=now)
    parsed = verify_stripe_signature(payload, valid_sig, secret, now=now + 10)
    assert parsed["id"] == "evt_1"

    # Multiple v1 signatures (Stripe key rotation format) still verify.
    multi_sig = f"t={now},v1=deadbeef,{valid_sig.split(',', 1)[1]}"
    assert verify_stripe_signature(payload, multi_sig, secret, now=now)["id"] == "evt_1"

    # Tampered payload fails.
    with pytest.raises(BillingError, match="invalid webhook signature"):
        verify_stripe_signature(payload + b" ", valid_sig, secret, now=now)

    # Wrong secret fails.
    with pytest.raises(BillingError, match="invalid webhook signature"):
        verify_stripe_signature(payload, valid_sig, "whsec_wrong", now=now)

    # Stale timestamp (> 300s) fails replay check.
    with pytest.raises(BillingError, match="tolerance"):
        verify_stripe_signature(payload, valid_sig, secret, now=now + 301)

    # Missing header fails.
    with pytest.raises(BillingError, match="missing"):
        verify_stripe_signature(payload, "", secret, now=now)


def test_stripe_provider_rest_calls_over_mock_transport():
    recorded: list[tuple[str, str, str, dict[str, list[str]]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        form = parse_qs(request.content.decode("utf-8")) if request.content else {}
        recorded.append(
            (
                request.method,
                request.url.path,
                request.headers.get("Authorization", ""),
                form,
            )
        )
        if request.method == "POST" and request.url.path == "/v1/customers":
            return httpx.Response(200, json={"id": "cus_live_42"})
        if request.method == "POST" and request.url.path == "/v1/checkout/sessions":
            return httpx.Response(
                200,
                json={
                    "id": "cs_live_99",
                    "url": "https://checkout.stripe.com/c/pay/cs_live_99",
                },
            )
        if request.method == "POST" and request.url.path == "/v1/billing_portal/sessions":
            return httpx.Response(
                200,
                json={"url": "https://billing.stripe.com/p/session/bps_1"},
            )
        if request.method == "GET" and request.url.path == "/v1/subscriptions/sub_live_7":
            return httpx.Response(
                200,
                json={"id": "sub_live_7", "items": {"data": [{"id": "si_item_7"}]}},
            )
        if request.method == "POST" and request.url.path == "/v1/subscriptions/sub_live_7":
            return httpx.Response(200, json={"id": "sub_live_7"})
        return httpx.Response(404, json={"error": {"message": "not found"}})

    provider = StripeBillingProvider(
        secret_key="sk_test_key",
        webhook_secret="whsec_test",
        price_id="price_per_prop_39",
        base_url="https://api.stripe.com",
        transport=httpx.MockTransport(handler),
    )
    assert provider.provider_name == "stripe"
    assert provider.is_configured is True

    cust_id = provider.create_customer(
        org_id=7, org_name="Pacific Inn Group", email="owner@pacific.test"
    )
    assert cust_id == "cus_live_42"

    checkout = provider.create_checkout_session(
        customer_id=cust_id,
        org_id=7,
        quantity=3,
        trial_days=30,
        success_url="https://app.mandati.ai/billing?checkout=success",
        cancel_url="https://app.mandati.ai/billing?checkout=canceled",
    )
    assert checkout.session_id == "cs_live_99"
    assert checkout.url == "https://checkout.stripe.com/c/pay/cs_live_99"
    assert checkout.customer_id == "cus_live_42"

    portal = provider.create_portal_session(
        customer_id=cust_id, return_url="https://app.mandati.ai/billing"
    )
    assert portal.url == "https://billing.stripe.com/p/session/bps_1"

    provider.update_subscription_quantity(subscription_id="sub_live_7", quantity=4)

    # Verify Stripe request contracts.
    assert len(recorded) == 5
    for _method, _path, auth_hdr, _form in recorded:
        assert auth_hdr == "Bearer sk_test_key"

    # Checkout payload must enforce card-on-file 30-day trial + promo codes.
    _, _, _, checkout_form = recorded[1]
    assert checkout_form["mode"] == ["subscription"]
    assert checkout_form["customer"] == ["cus_live_42"]
    assert checkout_form["line_items[0][price]"] == ["price_per_prop_39"]
    assert checkout_form["line_items[0][quantity]"] == ["3"]
    assert checkout_form["payment_method_collection"] == ["always"]
    assert checkout_form["allow_promotion_codes"] == ["true"]
    assert checkout_form["subscription_data[trial_period_days]"] == ["30"]
    assert checkout_form["subscription_data[metadata][org_id]"] == ["7"]
    assert checkout_form["subscription_data[metadata][plan_code]"] == ["pro_per_property"]
    assert checkout_form["metadata[org_id]"] == ["7"]
    assert checkout_form["metadata[plan_code]"] == ["pro_per_property"]
    assert checkout_form["client_reference_id"] == ["7"]

    # Subscription quantity update must pass item id + new seat quantity.
    _, _, _, sub_update_form = recorded[4]
    assert sub_update_form["items[0][id]"] == ["si_item_7"]
    assert sub_update_form["items[0][quantity]"] == ["4"]
    assert sub_update_form["proration_behavior"] == ["create_prorations"]


def test_stripe_provider_resolve_price_id_core_vs_pro_and_fallbacks():
    recorded_forms: list[dict[str, list[str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        form = parse_qs(request.content.decode("utf-8")) if request.content else {}
        recorded_forms.append(form)
        return httpx.Response(
            200,
            json={
                "id": f"cs_tier_{len(recorded_forms)}",
                "url": f"https://checkout.stripe.com/c/pay/cs_tier_{len(recorded_forms)}",
            },
        )

    provider = StripeBillingProvider(
        secret_key="sk_test_key",
        webhook_secret="whsec_test",
        price_id="price_pro_usd",
        price_ids_by_currency={"EUR": "price_pro_eur", "GBP": "price_pro_gbp"},
        core_price_id="price_core_usd",
        core_price_ids_by_currency={"EUR": "price_core_eur"},
        transport=httpx.MockTransport(handler),
    )

    # Core tier resolves per-currency core price -> core default price
    assert provider.resolve_price_id("EUR", plan_code="core_per_property") == "price_core_eur"
    assert provider.resolve_price_id("eur", plan_code="core_per_property") == "price_core_eur"
    assert provider.resolve_price_id("GBP", plan_code="core_per_property") == "price_core_usd"
    assert provider.resolve_price_id("USD", plan_code="core_per_property") == "price_core_usd"

    # Pro & legacy standard_per_property resolve per-currency Pro price -> Pro default
    assert provider.resolve_price_id("EUR", plan_code="pro_per_property") == "price_pro_eur"
    assert provider.resolve_price_id("GBP", plan_code="pro_per_property") == "price_pro_gbp"
    assert provider.resolve_price_id("CAD", plan_code="pro_per_property") == "price_pro_usd"
    assert provider.resolve_price_id("EUR", plan_code="standard_per_property") == "price_pro_eur"

    # Backwards-compatible fallback: when no core prices are configured, Core falls back
    # to the per-currency Pro price and then the default Pro price.
    single_price_provider = StripeBillingProvider(
        secret_key="sk_test_key",
        webhook_secret="whsec_test",
        price_id="price_single_usd",
        price_ids_by_currency={"GBP": "price_single_gbp"},
        transport=httpx.MockTransport(handler),
    )
    assert (
        single_price_provider.resolve_price_id("GBP", plan_code="core_per_property")
        == "price_single_gbp"
    )
    assert (
        single_price_provider.resolve_price_id("USD", plan_code="core_per_property")
        == "price_single_usd"
    )

    # Checkout session passes resolved Core price + plan_code metadata
    provider.create_checkout_session(
        customer_id="cus_1",
        org_id=9,
        quantity=2,
        trial_days=30,
        success_url="https://app.mandati.ai/billing?checkout=success",
        cancel_url="https://app.mandati.ai/billing?checkout=canceled",
        currency="EUR",
        plan_code="core_per_property",
    )
    core_form = recorded_forms[-1]
    assert core_form["line_items[0][price]"] == ["price_core_eur"]
    assert core_form["metadata[plan_code]"] == ["core_per_property"]
    assert core_form["subscription_data[metadata][plan_code]"] == ["core_per_property"]


def test_stripe_provider_surfaces_api_errors():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"message": "No such price"}})

    provider = StripeBillingProvider(
        secret_key="sk_test_key",
        webhook_secret="whsec_test",
        price_id="price_missing",
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(BillingError, match="No such price"):
        provider.create_customer(org_id=1, org_name="Org", email="a@b.test")


def test_prod_settings_refuses_cleartext_remote_stripe_base_url():
    with pytest.raises(ValueError, match="stripe_base_url"):
        prod_settings(stripe_base_url="http://api.stripe.com")


# ---------------------------------------------------------------------------
# 2. HTTP API tests (/api/billing/*)
# ---------------------------------------------------------------------------


def _make_client(
    db_engine,
    tmp_path,
    verifier,
    *,
    billing_provider=None,
    public_base_url: str = "https://app.mandati.ai",
) -> TestClient:
    app = create_app(
        inbox_dir=tmp_path / "in",
        processed_dir=tmp_path / "p",
        failed_dir=tmp_path / "f",
        session_factory=make_session_factory(db_engine),
        token_verifier=verifier,
        keycloak_admin=InMemoryKeycloakAdmin(),
        photo_store=InMemoryPhotoStore(),
        billing_provider=billing_provider,
        public_base_url=public_base_url,
    )
    return TestClient(app)


def _setup_org(db_session, *, with_property: bool = True) -> None:
    db_session.merge(
        Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Coastal Hotels")
    )
    db_session.flush()
    if with_property:
        db_session.merge(
            Property(
                property_id="COAST1",
                org_id=1,
                name="Coastal Inn 1",
                pms_source="OPERA",
                wage_jurisdiction="US-CA",
            )
        )
    db_session.commit()


def _headers(mint, db_session, *, role: str = "org_admin", sub: str = "bill-admin"):
    grant_role(db_session, role, sub=sub, org_id=1)
    tok = mint(roles=[role], sub=sub)
    return {"Authorization": f"Bearer {tok}"}


def test_billing_status_disabled_vs_configured(db_engine, db_session, tmp_path):
    _setup_org(db_session)
    verifier, mint = make_authkit()
    headers = _headers(mint, db_session)

    disabled_client = _make_client(
        db_engine, tmp_path, verifier, billing_provider=DisabledBillingProvider()
    )
    r = disabled_client.get("/api/billing/status", headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert body["configured"] is False
    assert body["provider"] == "none"
    assert body["status"] == "not_started"
    assert body["plan_code"] == "pro_per_property"
    assert body["price_display"] == "$149 / property / month"
    assert body["property_count"] == 1
    assert body["property_seats"] == 1
    assert body["has_customer"] is False
    assert body["has_subscription"] is False
    plans = {p["plan_code"]: p for p in body["available_plans"]}
    assert set(plans) == {"core_per_property", "pro_per_property"}
    assert plans["core_per_property"]["name"] == "Core Reporting"
    assert plans["core_per_property"]["price_display"] == "$49 / property / month"
    assert plans["core_per_property"]["badge"] is None
    assert plans["pro_per_property"]["name"] == "Full Back-Office (Pro)"
    assert plans["pro_per_property"]["price_display"] == "$149 / property / month"
    assert plans["pro_per_property"]["badge"] == "Recommended"

    # Checkout / portal refuse 503 when disabled.
    assert disabled_client.post("/api/billing/checkout", headers=headers).status_code == 503
    assert disabled_client.post("/api/billing/portal", headers=headers).status_code == 503


def test_checkout_portal_rbac_and_webhook_lifecycle(db_engine, db_session, tmp_path):
    _setup_org(db_session)
    verifier, mint = make_authkit()
    provider = LocalMockBillingProvider(webhook_secret="whsec_cycle")
    client = _make_client(db_engine, tmp_path, verifier, billing_provider=provider)

    admin_hdrs = _headers(mint, db_session, role="org_admin", sub="owner-1")
    acct_hdrs = _headers(mint, db_session, role="accountant", sub="acct-1")

    # Accountant can read status, cannot launch checkout or portal.
    assert client.get("/api/billing/status", headers=acct_hdrs).status_code == 200
    assert client.post("/api/billing/checkout", headers=acct_hdrs).status_code == 403
    assert client.post("/api/billing/portal", headers=acct_hdrs).status_code == 403

    # Portal before checkout returns 409.
    assert client.post("/api/billing/portal", headers=admin_hdrs).status_code == 409

    # Start checkout creates customer + OrgSubscription + audit event.
    r = client.post("/api/billing/checkout", headers=admin_hdrs)
    assert r.status_code == 200, r.text
    checkout_body = r.json()
    assert checkout_body["checkout_url"].startswith("https://billing.mock.local/checkout/")
    assert checkout_body["session_id"].startswith("cs_mock_1_")
    assert len(provider.created_customers) == 1
    assert provider.checkout_sessions[0]["quantity"] == 1
    assert provider.checkout_sessions[0]["trial_days"] == 30

    # Second checkout reuses the persisted customer id.
    r2 = client.post("/api/billing/checkout", headers=admin_hdrs)
    assert r2.status_code == 200
    assert len(provider.created_customers) == 1

    # Portal now succeeds.
    portal_r = client.post("/api/billing/portal", headers=admin_hdrs)
    assert portal_r.status_code == 200
    assert portal_r.json()["portal_url"] == "https://billing.mock.local/portal/cus_mock_1"

    # Bad webhook signature returns 400.
    bad_wh = client.post(
        "/api/billing/webhook",
        content=b"{}",
        headers={"Stripe-Signature": "t=123,v1=invalid"},
    )
    assert bad_wh.status_code == 400

    def send_event(event: dict[str, object]) -> None:
        raw = json.dumps(event).encode("utf-8")
        sig = sign_stripe_payload(raw, provider.webhook_secret)
        resp = client.post(
            "/api/billing/webhook",
            content=raw,
            headers={"Stripe-Signature": sig, "Content-Type": "application/json"},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json() == {"received": True}

    # 1. checkout.session.completed -> trialing
    send_event(
        {
            "id": "evt_1",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "customer": "cus_mock_1",
                    "subscription": "sub_mock_1",
                    "client_reference_id": "1",
                    "payment_status": "no_payment_required",
                    "metadata": {"org_id": "1"},
                }
            },
        }
    )
    st = client.get("/api/billing/status", headers=admin_hdrs).json()
    assert st["status"] == "trialing"
    assert st["has_customer"] is True
    assert st["has_subscription"] is True

    # 2. customer.subscription.updated -> active with dates + seats + cancel flag
    trial_ts = int(time.time()) + 86400 * 30
    period_ts = int(time.time()) + 86400 * 60
    send_event(
        {
            "id": "evt_2",
            "type": "customer.subscription.updated",
            "data": {
                "object": {
                    "id": "sub_mock_1",
                    "customer": "cus_mock_1",
                    "status": "active",
                    "trial_end": trial_ts,
                    "current_period_end": period_ts,
                    "cancel_at_period_end": True,
                    "metadata": {"org_id": "1"},
                    "items": {"data": [{"id": "si_1", "quantity": 2}]},
                }
            },
        }
    )
    st = client.get("/api/billing/status", headers=admin_hdrs).json()
    assert st["status"] == "active"
    assert st["property_seats"] == 2
    assert st["cancel_at_period_end"] is True
    assert st["trial_ends_at"] == datetime.fromtimestamp(trial_ts, tz=UTC).isoformat()
    assert st["current_period_end"] == datetime.fromtimestamp(period_ts, tz=UTC).isoformat()

    # 3. invoice.payment_failed -> past_due
    send_event(
        {
            "id": "evt_3",
            "type": "invoice.payment_failed",
            "data": {
                "object": {
                    "customer": "cus_mock_1",
                    "subscription": "sub_mock_1",
                    "subscription_details": {"metadata": {"org_id": "1"}},
                }
            },
        }
    )
    assert client.get("/api/billing/status", headers=admin_hdrs).json()["status"] == "past_due"

    # 4. customer.subscription.deleted -> canceled
    send_event(
        {
            "id": "evt_4",
            "type": "customer.subscription.deleted",
            "data": {
                "object": {
                    "id": "sub_mock_1",
                    "customer": "cus_mock_1",
                    "metadata": {"org_id": "1"},
                }
            },
        }
    )
    st = client.get("/api/billing/status", headers=admin_hdrs).json()
    assert st["status"] == "canceled"
    assert st["cancel_at_period_end"] is False

    # Audit trail records checkout start + all 4 webhook transitions.
    db_session.expire_all()
    actions = list(
        db_session.execute(
            select(AuditEvent.action)
            .where(AuditEvent.resource_type == "billing")
            .order_by(AuditEvent.event_id)
        ).scalars()
    )
    assert actions == [
        "billing_checkout_started",
        "billing_checkout_started",
        "billing_webhook_checkout.session.completed",
        "billing_webhook_customer.subscription.updated",
        "billing_webhook_invoice.payment_failed",
        "billing_webhook_customer.subscription.deleted",
    ]


def test_two_tier_checkout_status_and_webhook_plan_persistence(
    db_engine, db_session, tmp_path
):
    _setup_org(db_session)
    verifier, mint = make_authkit()
    provider = LocalMockBillingProvider(webhook_secret="whsec_tiers")
    client = _make_client(db_engine, tmp_path, verifier, billing_provider=provider)
    admin_hdrs = _headers(mint, db_session, role="org_admin", sub="tier-admin")

    # 1. Pre-checkout status exposes both tiers and defaults to Pro ($149)
    st0 = client.get("/api/billing/status", headers=admin_hdrs).json()
    assert st0["plan_code"] == "pro_per_property"
    assert st0["price_display"] == "$149 / property / month"
    assert [p["plan_code"] for p in st0["available_plans"]] == [
        "core_per_property",
        "pro_per_property",
    ]
    assert st0["available_plans"][0]["price_display"] == "$49 / property / month"
    assert st0["available_plans"][1]["price_display"] == "$149 / property / month"

    # 2. Empty-body checkout defaults to pro_per_property
    r_empty = client.post("/api/billing/checkout", headers=admin_hdrs)
    assert r_empty.status_code == 200, r_empty.text
    assert provider.checkout_sessions[-1]["plan_code"] == "pro_per_property"
    st_pro = client.get("/api/billing/status", headers=admin_hdrs).json()
    assert st_pro["plan_code"] == "pro_per_property"
    assert st_pro["price_display"] == "$149 / property / month"

    # 3. Checkout with core_per_property persists Core and updates price_display
    r_core = client.post(
        "/api/billing/checkout",
        headers=admin_hdrs,
        json={"plan_code": "core_per_property"},
    )
    assert r_core.status_code == 200, r_core.text
    assert provider.checkout_sessions[-1]["plan_code"] == "core_per_property"
    st_core = client.get("/api/billing/status", headers=admin_hdrs).json()
    assert st_core["plan_code"] == "core_per_property"
    assert st_core["price_display"] == "$49 / property / month"

    # 4. Checkout with pro_per_property switches back to Pro
    r_pro = client.post(
        "/api/billing/checkout",
        headers=admin_hdrs,
        json={"plan_code": "pro_per_property"},
    )
    assert r_pro.status_code == 200, r_pro.text
    assert provider.checkout_sessions[-1]["plan_code"] == "pro_per_property"
    assert (
        client.get("/api/billing/status", headers=admin_hdrs).json()["price_display"]
        == "$149 / property / month"
    )

    # 5. Invalid plan_code or extra fields rejected with 422
    assert (
        client.post(
            "/api/billing/checkout",
            headers=admin_hdrs,
            json={"plan_code": "enterprise_custom"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/billing/checkout",
            headers=admin_hdrs,
            json={"plan_code": "core_per_property", "unexpected": True},
        ).status_code
        == 422
    )

    # 6. Webhook persists known plan_code from metadata and ignores unknown values
    def send_wh(event: dict[str, object]) -> None:
        raw = json.dumps(event).encode("utf-8")
        sig = sign_stripe_payload(raw, provider.webhook_secret)
        resp = client.post(
            "/api/billing/webhook",
            content=raw,
            headers={"Stripe-Signature": sig, "Content-Type": "application/json"},
        )
        assert resp.status_code == 200, resp.text

    send_wh(
        {
            "id": "evt_tier_1",
            "type": "customer.subscription.updated",
            "data": {
                "object": {
                    "id": "sub_tier_1",
                    "customer": "cus_mock_1",
                    "status": "active",
                    "metadata": {"org_id": "1", "plan_code": "core_per_property"},
                    "items": {"data": [{"quantity": 1}]},
                }
            },
        }
    )
    st_after = client.get("/api/billing/status", headers=admin_hdrs).json()
    assert st_after["plan_code"] == "core_per_property"
    assert st_after["price_display"] == "$49 / property / month"

    send_wh(
        {
            "id": "evt_tier_2",
            "type": "customer.subscription.updated",
            "data": {
                "object": {
                    "id": "sub_tier_1",
                    "customer": "cus_mock_1",
                    "status": "active",
                    "metadata": {"org_id": "1", "plan_code": "unknown_plan"},
                    "items": {"data": [{"quantity": 1}]},
                }
            },
        }
    )
    assert (
        client.get("/api/billing/status", headers=admin_hdrs).json()["plan_code"]
        == "core_per_property"
    )


# ---------------------------------------------------------------------------
# 3. Signup card-on-file Checkout handoff
# ---------------------------------------------------------------------------


def _signup_client(db_url, tmp_path, *, notifier, kc, billing_provider):
    verifier, _ = make_authkit()
    base = make_session_factory(make_engine(app_role_url(db_url)))
    prov = make_session_factory(make_engine(provisioner_role_url(db_url)))
    app = create_app(
        inbox_dir=tmp_path / "in",
        processed_dir=tmp_path / "p",
        failed_dir=tmp_path / "f",
        session_factory=base,
        provisioner_session_factory=prov,
        token_verifier=verifier,
        keycloak_admin=kc,
        photo_store=InMemoryPhotoStore(),
        notifier=notifier,
        public_base_url="https://app.mandati.ai",
        billing_provider=billing_provider,
    )
    return TestClient(app)


def _complete_signup(client: TestClient, db_url: str, notifier: CapturingNotifier, alias: str):
    factory = make_session_factory(make_engine(app_role_url(db_url)))
    with factory() as s:
        _, raw = invites.create_invite(s, f"{alias}@example.test")
        s.commit()
    assert client.post("/api/signup/otp", json={"token": raw, "cell": "+15551112222"}).status_code == 204
    match = re.search(r"\b(\d{6})\b", notifier.emails[-1]["body"])
    assert match is not None
    return client.post(
        "/api/signup/complete",
        json={
            "token": raw,
            "otp": match.group(1),
            "workspace_name": f"Workspace {alias}",
            "workspace_alias": alias,
            "property_name": f"Hotel {alias}",
            "pms_source": "opera",
            "wage_jurisdiction": "US-CA",
            "cell": "+15551112222",
            "password": "chosen-password-123",
        },
    )


def test_signup_complete_returns_checkout_url_when_billing_enabled(
    db_url, db_session, tmp_path
):
    ensure_default_org(db_session)
    db_session.commit()

    notifier = CapturingNotifier()
    provider = LocalMockBillingProvider()
    client = _signup_client(
        db_url, tmp_path, notifier=notifier, kc=InMemoryKeycloakAdmin(), billing_provider=provider
    )
    resp = _complete_signup(client, db_url, notifier, "billing-signup-org")
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["org_alias"] == "billing-signup-org"
    assert body["pms_supported"] is True
    assert body["checkout_url"].startswith("https://billing.mock.local/checkout/")
    assert len(provider.created_customers) == 1
    assert provider.checkout_sessions[0]["quantity"] == 1

    # Verify OrgSubscription row was persisted for the new org.
    su = make_session_factory(make_engine(db_url))
    with su() as s:
        org = s.execute(
            select(Organization).where(Organization.kc_org_alias == "billing-signup-org")
        ).scalar_one()
        sub = s.execute(
            select(OrgSubscription).where(OrgSubscription.org_id == org.org_id)
        ).scalar_one()
        assert sub.status == "incomplete"
        assert sub.stripe_customer_id == f"cus_mock_{org.org_id}"
        assert sub.property_seats == 1


def test_signup_complete_omits_checkout_url_when_billing_disabled(
    db_url, db_session, tmp_path
):
    ensure_default_org(db_session)
    db_session.commit()

    notifier = CapturingNotifier()
    client = _signup_client(
        db_url,
        tmp_path,
        notifier=notifier,
        kc=InMemoryKeycloakAdmin(),
        billing_provider=DisabledBillingProvider(),
    )
    resp = _complete_signup(client, db_url, notifier, "nobilling-signup-org")
    assert resp.status_code == 201, resp.text
    assert resp.json() == {"org_alias": "nobilling-signup-org", "pms_supported": True}


def test_signup_complete_degrades_gracefully_on_billing_error(
    db_url, db_session, tmp_path
):
    ensure_default_org(db_session)
    db_session.commit()

    class _FailingBilling(LocalMockBillingProvider):
        def create_checkout_session(self, **kwargs):
            raise BillingError("stripe temporarily unavailable")

    notifier = CapturingNotifier()
    client = _signup_client(
        db_url,
        tmp_path,
        notifier=notifier,
        kc=InMemoryKeycloakAdmin(),
        billing_provider=_FailingBilling(),
    )
    resp = _complete_signup(client, db_url, notifier, "degraded-billing-org")
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["org_alias"] == "degraded-billing-org"
    assert body["checkout_url"] is None


# ---------------------------------------------------------------------------
# 4. POST /api/properties automatic seat sync
# ---------------------------------------------------------------------------


def test_creating_a_property_syncs_active_subscription_seats(
    db_engine, db_session, tmp_path
):
    _setup_org(db_session, with_property=True)
    db_session.add(
        OrgSubscription(
            org_id=1,
            stripe_customer_id="cus_1",
            stripe_subscription_id="sub_active_1",
            status="trialing",
            property_seats=1,
        )
    )
    db_session.commit()

    verifier, mint = make_authkit()
    provider = LocalMockBillingProvider()
    client = _make_client(db_engine, tmp_path, verifier, billing_provider=provider)
    hdrs = _headers(mint, db_session, role="org_admin", sub="seat-admin")

    r = client.post(
        "/api/properties",
        headers=hdrs,
        json={
            "property_id": "COAST2",
            "name": "Coastal Inn 2",
            "pms_source": "OPERA",
            "wage_jurisdiction": "US-CA",
        },
    )
    assert r.status_code == 201, r.text
    assert provider.quantity_updates == [("sub_active_1", 2)]

    st = client.get("/api/billing/status", headers=hdrs).json()
    assert st["property_count"] == 2
    assert st["property_seats"] == 2


def test_property_creation_succeeds_even_if_stripe_seat_sync_fails(
    db_engine, db_session, tmp_path
):
    _setup_org(db_session, with_property=True)
    db_session.add(
        OrgSubscription(
            org_id=1,
            stripe_customer_id="cus_1",
            stripe_subscription_id="sub_active_1",
            status="active",
            property_seats=1,
        )
    )
    db_session.commit()

    class _BoomSeatSync(LocalMockBillingProvider):
        def update_subscription_quantity(self, *, subscription_id: str, quantity: int) -> None:
            raise BillingError("stripe timeout")

    verifier, mint = make_authkit()
    client = _make_client(db_engine, tmp_path, verifier, billing_provider=_BoomSeatSync())
    hdrs = _headers(mint, db_session, role="org_admin", sub="seat-admin-2")

    r = client.post(
        "/api/properties",
        headers=hdrs,
        json={
            "property_id": "COAST3",
            "name": "Coastal Inn 3",
            "pms_source": "OPERA",
            "wage_jurisdiction": "US-CA",
        },
    )
    assert r.status_code == 201, r.text
    db_session.expire_all()
    assert db_session.get(Property, "COAST3") is not None


# ---------------------------------------------------------------------------
# 5. Checklist `billing` item integration
# ---------------------------------------------------------------------------


def test_checklist_billing_flips_done_when_trialing_or_active(
    db_engine, db_session, tmp_path
):
    _setup_org(db_session)
    verifier, mint = make_authkit()
    client = _make_client(db_engine, tmp_path, verifier)
    hdrs = _headers(mint, db_session, role="org_admin", sub="cl-bill-admin")

    def billing_item():
        body = client.get("/api/checklist", headers=hdrs).json()
        return {i["key"]: i for i in body["items"]}["billing"]

    item = billing_item()
    assert item["status"] == "open"
    assert item["where"] == "/billing"
    assert item["unavailable_reason"] is None

    # Dismissing works (DB CHECK allows 'billing').
    assert client.put("/api/checklist/billing/dismissal", headers=hdrs).status_code == 204
    assert billing_item()["status"] == "dismissed"

    # Once subscription becomes trialing, done outranks dismissal (D-B4.4).
    sub = OrgSubscription(
        org_id=1,
        stripe_customer_id="cus_cl_1",
        stripe_subscription_id="sub_cl_1",
        status="trialing",
        property_seats=1,
    )
    db_session.add(sub)
    db_session.commit()
    assert billing_item()["status"] == "done"

    # Active stays done; past_due reverts to dismissed (override still exists).
    sub.status = "active"
    db_session.commit()
    assert billing_item()["status"] == "done"

    sub.status = "past_due"
    db_session.commit()
    assert billing_item()["status"] == "dismissed"


# ---------------------------------------------------------------------------
# 6. Cross-org FORCE-RLS isolation on org_subscription
# ---------------------------------------------------------------------------


def test_org_subscription_force_rls_isolates_tenants(db_url, db_session):
    ensure_default_org(db_session)
    db_session.add(Organization(org_id=2, name="Rival Group", kc_org_alias="rival-bill"))
    db_session.flush()
    db_session.add_all(
        [
            OrgSubscription(
                org_id=1,
                stripe_customer_id="cus_org1",
                stripe_subscription_id="sub_org1",
                status="active",
                property_seats=2,
            ),
            OrgSubscription(
                org_id=2,
                stripe_customer_id="cus_org2",
                stripe_subscription_id="sub_org2",
                status="trialing",
                property_seats=5,
            ),
        ]
    )
    db_session.commit()

    app_engine = make_engine(app_role_url(db_url))
    try:
        # Unset GUC -> fail-closed 0 rows.
        with app_engine.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM org_subscription")).scalar() == 0

        # Org 1 sees only org 1.
        with app_engine.begin() as conn:
            conn.execute(text("SELECT set_config(:v, '1', true)"), {"v": RLS_ORG_VAR})
            rows = conn.execute(
                text("SELECT org_id, stripe_customer_id FROM org_subscription")
            ).all()
            assert [(r.org_id, r.stripe_customer_id) for r in rows] == [(1, "cus_org1")]

        # Org 2 sees only org 2.
        with app_engine.begin() as conn:
            conn.execute(text("SELECT set_config(:v, '2', true)"), {"v": RLS_ORG_VAR})
            rows = conn.execute(
                text("SELECT org_id, stripe_customer_id FROM org_subscription")
            ).all()
            assert [(r.org_id, r.stripe_customer_id) for r in rows] == [(2, "cus_org2")]

        # Cross-org write is refused by RLS WITH CHECK.
        with pytest.raises(ProgrammingError, match="row-level security"):
            with app_engine.begin() as conn:
                conn.execute(text("SELECT set_config(:v, '1', true)"), {"v": RLS_ORG_VAR})
                conn.execute(
                    text(
                        "UPDATE org_subscription SET org_id = 2 "
                        "WHERE stripe_customer_id = 'cus_org1'"
                    )
                )
    finally:
        app_engine.dispose()
