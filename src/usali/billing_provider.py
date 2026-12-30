"""Self-serve subscription billing provider port and adapters (OH-19, ADR-009).

Zero new runtime pip dependencies: `StripeBillingProvider` talks directly to
Stripe's REST v1 API over the existing `httpx` dependency and verifies webhook
HMAC-SHA256 signatures with Python's standard `hmac`/`hashlib`/`time` modules.
`LocalMockBillingProvider` gives dev and CI a deterministic, zero-network
adapter; `DisabledBillingProvider` keeps self-hosted installs free of any
billing requirement.
"""

from dataclasses import dataclass
import hashlib
import hmac
import json
import logging
import time
from typing import Any, Literal, Protocol

import httpx

from usali.config import Settings

logger = logging.getLogger("usali.billing")

BillingProviderName = Literal["none", "mock", "stripe"]
BillingPlanCode = Literal["core_per_property", "pro_per_property"]
DEFAULT_PLAN_CODE: BillingPlanCode = "pro_per_property"
_WEBHOOK_TOLERANCE_SECONDS = 300

REGIONAL_PAYMENT_METHOD_TYPES: dict[str, tuple[str, ...]] = {
    "USD": ("card", "us_bank_account"),
    "CAD": ("card", "acss_debit"),
    "GBP": ("card", "bacs_debit"),
    "AUD": ("card", "au_becs_debit"),
    "EUR": ("card", "sepa_debit"),
}


def payment_method_types_for_currency(currency: str) -> tuple[str, ...]:
    """Return Stripe Checkout payment_method_types for an ISO-4217 currency."""
    return REGIONAL_PAYMENT_METHOD_TYPES.get((currency or "USD").strip().upper(), ("card",))


class BillingError(RuntimeError):
    """Raised when a billing provider request or webhook verification fails."""


@dataclass(frozen=True)
class CheckoutSessionResult:
    url: str
    session_id: str
    customer_id: str


@dataclass(frozen=True)
class PortalSessionResult:
    url: str


class BillingProvider(Protocol):
    """Port for tenant subscription lifecycle operations (ADR-009)."""

    @property
    def provider_name(self) -> BillingProviderName: ...

    @property
    def is_configured(self) -> bool: ...

    def create_customer(self, *, org_id: int, org_name: str, email: str) -> str: ...

    def create_checkout_session(
        self,
        *,
        customer_id: str,
        org_id: int,
        quantity: int,
        trial_days: int,
        success_url: str,
        cancel_url: str,
        currency: str = "USD",
        plan_code: str = DEFAULT_PLAN_CODE,
    ) -> CheckoutSessionResult: ...

    def create_portal_session(
        self, *, customer_id: str, return_url: str
    ) -> PortalSessionResult: ...

    def update_subscription_quantity(
        self, *, subscription_id: str, quantity: int
    ) -> None: ...

    def verify_webhook(self, payload: bytes, sig_header: str) -> dict[str, Any]: ...


def sign_stripe_payload(
    payload: bytes, webhook_secret: str, *, timestamp: int | None = None
) -> str:
    """Compute a valid Stripe `Stripe-Signature` header (`t=<ts>,v1=<hex>`)."""
    ts = int(time.time()) if timestamp is None else int(timestamp)
    signed = f"{ts}.".encode() + payload
    digest = hmac.new(
        webhook_secret.encode("utf-8"), signed, hashlib.sha256
    ).hexdigest()
    return f"t={ts},v1={digest}"


def verify_stripe_signature(
    payload: bytes,
    sig_header: str,
    webhook_secret: str,
    *,
    tolerance_seconds: int = _WEBHOOK_TOLERANCE_SECONDS,
    now: float | None = None,
) -> dict[str, Any]:
    """Verify Stripe's `Stripe-Signature` HMAC-SHA256 header and parse JSON."""
    if not webhook_secret:
        raise BillingError("webhook secret is not configured")
    if not sig_header or not sig_header.strip():
        raise BillingError("missing Stripe-Signature header")

    timestamp: int | None = None
    v1_signatures: list[str] = []
    for raw_part in sig_header.split(","):
        part = raw_part.strip()
        if not part or "=" not in part:
            continue
        key, _, value = part.partition("=")
        key = key.strip()
        value = value.strip()
        if key == "t":
            try:
                timestamp = int(value)
            except ValueError as exc:
                raise BillingError("invalid webhook timestamp") from exc
        elif key == "v1" and value:
            v1_signatures.append(value)

    if timestamp is None or not v1_signatures:
        raise BillingError("malformed Stripe-Signature header")

    current_time = time.time() if now is None else now
    if abs(current_time - timestamp) > tolerance_seconds:
        raise BillingError("webhook timestamp outside tolerance")

    signed = f"{timestamp}.".encode() + payload
    expected = hmac.new(
        webhook_secret.encode("utf-8"), signed, hashlib.sha256
    ).hexdigest()

    if not any(hmac.compare_digest(expected, candidate) for candidate in v1_signatures):
        raise BillingError("invalid webhook signature")

    try:
        parsed = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BillingError("invalid webhook JSON payload") from exc
    if not isinstance(parsed, dict):
        raise BillingError("webhook payload must be a JSON object")
    return parsed


class StripeBillingProvider:
    """Stripe REST API v1 adapter over `httpx` with HMAC-SHA256 webhooks."""

    def __init__(
        self,
        *,
        secret_key: str,
        webhook_secret: str,
        price_id: str,
        base_url: str = "https://api.stripe.com",
        transport: httpx.BaseTransport | None = None,
        timeout: float = 15.0,
        price_ids_by_currency: dict[str, str] | None = None,
        core_price_id: str = "",
        core_price_ids_by_currency: dict[str, str] | None = None,
        automatic_tax_enabled: bool = False,
        tax_id_collection_enabled: bool = False,
        local_payment_methods_enabled: bool = False,
    ) -> None:
        self._secret_key = secret_key.strip()
        self._webhook_secret = webhook_secret.strip()
        self._price_id = price_id.strip()
        self._core_price_id = core_price_id.strip()
        self._base_url = base_url.rstrip("/")
        self._transport = transport
        self._timeout = timeout
        self._price_ids_by_currency: dict[str, str] = {
            k.strip().upper(): v.strip()
            for k, v in (price_ids_by_currency or {}).items()
            if k.strip() and v.strip()
        }
        self._core_price_ids_by_currency: dict[str, str] = {
            k.strip().upper(): v.strip()
            for k, v in (core_price_ids_by_currency or {}).items()
            if k.strip() and v.strip()
        }
        self._automatic_tax_enabled = automatic_tax_enabled
        self._tax_id_collection_enabled = tax_id_collection_enabled
        self._local_payment_methods_enabled = local_payment_methods_enabled

    @property
    def provider_name(self) -> BillingProviderName:
        return "stripe"

    @property
    def is_configured(self) -> bool:
        return bool(
            self._secret_key
            and (
                self._price_id
                or self._price_ids_by_currency
                or self._core_price_id
                or self._core_price_ids_by_currency
            )
        )

    def resolve_price_id(
        self, currency: str, *, plan_code: str = DEFAULT_PLAN_CODE
    ) -> str:
        cur = (currency or "USD").strip().upper()
        norm_plan = (plan_code or DEFAULT_PLAN_CODE).strip()
        if norm_plan == "core_per_property":
            return (
                self._core_price_ids_by_currency.get(cur)
                or self._core_price_id
                or self._price_ids_by_currency.get(cur)
                or self._price_id
            )
        return self._price_ids_by_currency.get(cur) or self._price_id

    def _request(
        self, method: str, path: str, *, data: dict[str, str] | None = None
    ) -> dict[str, Any]:
        if not self._secret_key:
            raise BillingError("Stripe secret key is not configured")
        try:
            with httpx.Client(
                base_url=self._base_url,
                headers={"Authorization": f"Bearer {self._secret_key}"},
                timeout=self._timeout,
                transport=self._transport,
            ) as client:
                response = client.request(method, path, data=data)
        except httpx.HTTPError as exc:
            raise BillingError(f"Stripe request failed: {exc}") from exc

        try:
            body: Any = response.json()
        except ValueError as exc:
            if response.status_code >= 400:
                raise BillingError(
                    f"Stripe API error (HTTP {response.status_code})"
                ) from exc
            raise BillingError("Stripe returned non-JSON response") from exc

        if response.status_code >= 400:
            err_msg = f"HTTP {response.status_code}"
            if isinstance(body, dict):
                err = body.get("error")
                if isinstance(err, dict) and err.get("message"):
                    err_msg = str(err["message"])
            raise BillingError(f"Stripe API error: {err_msg}")

        if not isinstance(body, dict):
            raise BillingError("Stripe returned unexpected JSON shape")
        return body

    def create_customer(self, *, org_id: int, org_name: str, email: str) -> str:
        form: dict[str, str] = {
            "name": org_name,
            "metadata[org_id]": str(org_id),
        }
        if email.strip():
            form["email"] = email.strip()
        body = self._request("POST", "/v1/customers", data=form)
        customer_id = body.get("id")
        if not isinstance(customer_id, str) or not customer_id:
            raise BillingError("Stripe customer response missing id")
        return customer_id

    def create_checkout_session(
        self,
        *,
        customer_id: str,
        org_id: int,
        quantity: int,
        trial_days: int,
        success_url: str,
        cancel_url: str,
        currency: str = "USD",
        plan_code: str = DEFAULT_PLAN_CODE,
    ) -> CheckoutSessionResult:
        norm_currency = (currency or "USD").strip().upper()
        effective_plan_code = (plan_code or DEFAULT_PLAN_CODE).strip() or DEFAULT_PLAN_CODE
        resolved_price_id = self.resolve_price_id(
            norm_currency, plan_code=effective_plan_code
        )
        if not resolved_price_id:
            raise BillingError("Stripe price_id is not configured")
        seats = max(1, quantity)
        form: dict[str, str] = {
            "mode": "subscription",
            "customer": customer_id,
            "line_items[0][price]": resolved_price_id,
            "line_items[0][quantity]": str(seats),
            "payment_method_collection": "always",
            "allow_promotion_codes": "true",
            "subscription_data[metadata][org_id]": str(org_id),
            "subscription_data[metadata][plan_code]": effective_plan_code,
            "metadata[org_id]": str(org_id),
            "metadata[plan_code]": effective_plan_code,
            "client_reference_id": str(org_id),
            "success_url": success_url,
            "cancel_url": cancel_url,
        }
        if trial_days > 0:
            form["subscription_data[trial_period_days]"] = str(trial_days)
        if self._automatic_tax_enabled:
            form["automatic_tax[enabled]"] = "true"
            form["customer_update[address]"] = "auto"
        if self._tax_id_collection_enabled:
            form["tax_id_collection[enabled]"] = "true"
            form["customer_update[name]"] = "auto"
        if self._local_payment_methods_enabled:
            for idx, pm_type in enumerate(
                payment_method_types_for_currency(norm_currency)
            ):
                form[f"payment_method_types[{idx}]"] = pm_type

        body = self._request("POST", "/v1/checkout/sessions", data=form)
        url = body.get("url")
        session_id = body.get("id")
        if not isinstance(url, str) or not url or not isinstance(session_id, str):
            raise BillingError("Stripe checkout session response missing url or id")
        return CheckoutSessionResult(
            url=url, session_id=session_id, customer_id=customer_id
        )

    def create_portal_session(
        self, *, customer_id: str, return_url: str
    ) -> PortalSessionResult:
        body = self._request(
            "POST",
            "/v1/billing_portal/sessions",
            data={"customer": customer_id, "return_url": return_url},
        )
        url = body.get("url")
        if not isinstance(url, str) or not url:
            raise BillingError("Stripe portal session response missing url")
        return PortalSessionResult(url=url)

    def update_subscription_quantity(
        self, *, subscription_id: str, quantity: int
    ) -> None:
        seats = max(1, quantity)
        current = self._request("GET", f"/v1/subscriptions/{subscription_id}")
        items = current.get("items")
        data = items.get("data") if isinstance(items, dict) else None
        if not isinstance(data, list) or not data or not isinstance(data[0], dict):
            raise BillingError(
                f"Stripe subscription {subscription_id} has no subscription items"
            )
        item_id = data[0].get("id")
        if not isinstance(item_id, str) or not item_id:
            raise BillingError(
                f"Stripe subscription {subscription_id} item missing id"
            )
        self._request(
            "POST",
            f"/v1/subscriptions/{subscription_id}",
            data={
                "items[0][id]": item_id,
                "items[0][quantity]": str(seats),
                "proration_behavior": "create_prorations",
            },
        )

    def verify_webhook(self, payload: bytes, sig_header: str) -> dict[str, Any]:
        return verify_stripe_signature(payload, sig_header, self._webhook_secret)


class LocalMockBillingProvider:
    """Deterministic zero-network billing adapter for local development & tests."""

    def __init__(
        self,
        *,
        webhook_secret: str = "whsec_local_mock",
        base_url: str = "https://billing.mock.local",
    ) -> None:
        self.webhook_secret = webhook_secret
        self._base_url = base_url.rstrip("/")
        self._checkout_counter = 0
        self.created_customers: list[dict[str, Any]] = []
        self.checkout_sessions: list[dict[str, Any]] = []
        self.portal_sessions: list[dict[str, Any]] = []
        self.quantity_updates: list[tuple[str, int]] = []

    @property
    def provider_name(self) -> BillingProviderName:
        return "mock"

    @property
    def is_configured(self) -> bool:
        return True

    def create_customer(self, *, org_id: int, org_name: str, email: str) -> str:
        customer_id = f"cus_mock_{org_id}"
        self.created_customers.append(
            {
                "customer_id": customer_id,
                "org_id": org_id,
                "org_name": org_name,
                "email": email,
            }
        )
        return customer_id

    def create_checkout_session(
        self,
        *,
        customer_id: str,
        org_id: int,
        quantity: int,
        trial_days: int,
        success_url: str,
        cancel_url: str,
        currency: str = "USD",
        plan_code: str = DEFAULT_PLAN_CODE,
    ) -> CheckoutSessionResult:
        self._checkout_counter += 1
        session_id = f"cs_mock_{org_id}_{self._checkout_counter}"
        url = f"{self._base_url}/checkout/{session_id}"
        self.checkout_sessions.append(
            {
                "session_id": session_id,
                "customer_id": customer_id,
                "org_id": org_id,
                "quantity": max(1, quantity),
                "trial_days": trial_days,
                "success_url": success_url,
                "cancel_url": cancel_url,
                "currency": (currency or "USD").strip().upper(),
                "plan_code": (plan_code or DEFAULT_PLAN_CODE).strip()
                or DEFAULT_PLAN_CODE,
            }
        )
        return CheckoutSessionResult(
            url=url, session_id=session_id, customer_id=customer_id
        )

    def create_portal_session(
        self, *, customer_id: str, return_url: str
    ) -> PortalSessionResult:
        url = f"{self._base_url}/portal/{customer_id}"
        self.portal_sessions.append(
            {"customer_id": customer_id, "return_url": return_url, "url": url}
        )
        return PortalSessionResult(url=url)

    def update_subscription_quantity(
        self, *, subscription_id: str, quantity: int
    ) -> None:
        self.quantity_updates.append((subscription_id, max(1, quantity)))

    def verify_webhook(self, payload: bytes, sig_header: str) -> dict[str, Any]:
        return verify_stripe_signature(payload, sig_header, self.webhook_secret)


class DisabledBillingProvider:
    """No-op provider used when billing is unconfigured (`USALI_BILLING_PROVIDER=none`)."""

    @property
    def provider_name(self) -> BillingProviderName:
        return "none"

    @property
    def is_configured(self) -> bool:
        return False

    def create_customer(self, *, org_id: int, org_name: str, email: str) -> str:
        raise BillingError("billing is not configured")

    def create_checkout_session(
        self,
        *,
        customer_id: str,
        org_id: int,
        quantity: int,
        trial_days: int,
        success_url: str,
        cancel_url: str,
        currency: str = "USD",
        plan_code: str = DEFAULT_PLAN_CODE,
    ) -> CheckoutSessionResult:
        raise BillingError("billing is not configured")

    def create_portal_session(
        self, *, customer_id: str, return_url: str
    ) -> PortalSessionResult:
        raise BillingError("billing is not configured")

    def update_subscription_quantity(
        self, *, subscription_id: str, quantity: int
    ) -> None:
        raise BillingError("billing is not configured")

    def verify_webhook(self, payload: bytes, sig_header: str) -> dict[str, Any]:
        raise BillingError("billing is not configured")


def _parse_price_ids_by_currency(
    raw: str, *, setting_name: str = "USALI_STRIPE_PRICE_IDS_BY_CURRENCY"
) -> dict[str, str]:
    text_val = (raw or "").strip()
    if not text_val:
        return {}
    try:
        parsed = json.loads(text_val)
    except json.JSONDecodeError:
        logger.warning("Ignoring malformed %s JSON", setting_name)
        return {}
    if not isinstance(parsed, dict):
        logger.warning("Ignoring non-object %s JSON", setting_name)
        return {}
    out: dict[str, str] = {}
    for k, v in parsed.items():
        if isinstance(k, str) and isinstance(v, str) and k.strip() and v.strip():
            out[k.strip().upper()] = v.strip()
    return out


def billing_provider_from_settings(settings: Settings) -> BillingProvider:
    if settings.billing_provider == "stripe":
        return StripeBillingProvider(
            secret_key=settings.stripe_secret_key,
            webhook_secret=settings.stripe_webhook_secret,
            price_id=settings.stripe_price_id,
            base_url=settings.stripe_base_url,
            price_ids_by_currency=_parse_price_ids_by_currency(
                settings.stripe_price_ids_by_currency,
                setting_name="USALI_STRIPE_PRICE_IDS_BY_CURRENCY",
            ),
            core_price_id=settings.stripe_core_price_id,
            core_price_ids_by_currency=_parse_price_ids_by_currency(
                settings.stripe_core_price_ids_by_currency,
                setting_name="USALI_STRIPE_CORE_PRICE_IDS_BY_CURRENCY",
            ),
            automatic_tax_enabled=settings.stripe_automatic_tax_enabled,
            tax_id_collection_enabled=settings.stripe_tax_id_collection_enabled,
            local_payment_methods_enabled=settings.stripe_local_payment_methods_enabled,
        )
    if settings.billing_provider == "mock":
        return LocalMockBillingProvider(
            webhook_secret=settings.stripe_webhook_secret or "whsec_local_mock"
        )
    return DisabledBillingProvider()
