"""Self-serve Stripe billing HTTP endpoints (OH-19, Sprint 4).

Two routers, mounted differently in `server.py`:
- `router` (mounted under `operator_gates`):
  - `GET /api/billing/status` (any authenticated operator in active org)
  - `POST /api/billing/checkout` (`org_admin` only)
  - `POST /api/billing/portal` (`org_admin` only)
- `webhook_router` (mounted WITHOUT `operator_gates`):
  - `POST /api/billing/webhook` (HMAC-SHA256 verified via `Stripe-Signature`;
    binds `OrgBoundSessionFactory` for the event's org before writing).
"""

from datetime import UTC, datetime
import logging
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from usali.auth import (
    ORG_ADMIN,
    Principal,
    request_session_factory,
    require_grants,
)
from usali.billing_provider import (
    DEFAULT_PLAN_CODE,
    BillingError,
    BillingPlanCode,
    BillingProvider,
    BillingProviderName,
)
from usali.config import Settings, get_settings
from usali.models import AuditEvent, Organization, OrgSubscription, Property
from usali.tenancy import OrgBoundSessionFactory, SessionFactory

logger = logging.getLogger("usali.billing")

router = APIRouter(prefix="/api/billing")
webhook_router = APIRouter(prefix="/api/billing")

require_billing_admin = require_grants(ORG_ADMIN)

BillingStatusName = Literal[
    "incomplete",
    "trialing",
    "active",
    "past_due",
    "canceled",
    "not_started",
]

_HANDLED_EVENTS = frozenset(
    {
        "checkout.session.completed",
        "customer.subscription.created",
        "customer.subscription.updated",
        "customer.subscription.deleted",
        "invoice.paid",
        "invoice.payment_failed",
    }
)


def _session(request: Request) -> Session:
    return request_session_factory(request)()


def _provider(request: Request) -> BillingProvider:
    provider: BillingProvider = request.app.state.billing_provider
    return provider


class BillingPlanInfo(BaseModel):
    plan_code: str
    name: str
    price_display: str
    badge: str | None = None
    summary: str
    features: list[str]


class BillingStatusResponse(BaseModel):
    configured: bool
    provider: BillingProviderName
    status: BillingStatusName
    plan_code: str
    currency: str = "USD"
    price_display: str
    trial_days: int
    property_count: int
    property_seats: int
    trial_ends_at: str | None
    current_period_end: str | None
    cancel_at_period_end: bool
    has_customer: bool
    has_subscription: bool
    available_plans: list[BillingPlanInfo]


class CheckoutRequestBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan_code: BillingPlanCode = DEFAULT_PLAN_CODE


class CheckoutResponse(BaseModel):
    checkout_url: str
    session_id: str


class PortalResponse(BaseModel):
    portal_url: str


def _available_plans(settings: Settings) -> list[BillingPlanInfo]:
    return [
        BillingPlanInfo(
            plan_code="core_per_property",
            name="Core Reporting",
            price_display=settings.billing_core_price_display,
            badge=None,
            summary=(
                "Automated night-audit intake, USALI-12 operating statements, "
                "STR comp-set benchmarking, and lender-ready packets."
            ),
            features=[
                "Emailed night-audit intake & archive",
                "USALI-12 operating statements & KPIs",
                "STR comp-set benchmarking",
                "Missing-file alerts & lender packets",
            ],
        ),
        BillingPlanInfo(
            plan_code="pro_per_property",
            name="Full Back-Office (Pro)",
            price_display=settings.billing_price_display,
            badge="Recommended",
            summary=(
                "Direct cloud PMS APIs, double-entry USALI GL, open banking "
                "reconciliation, AP/AR, kiosk payroll, and AI Copilot."
            ),
            features=[
                "Everything in Core Reporting",
                "Direct Mews, Cloudbeds & Apaleo PMS APIs",
                "Double-entry USALI GL + QuickBooks, Xero & DATEV EXTF",
                "Open Banking reconciliation (Plaid, Enable Banking, TrueLayer)",
                "AP/AR, international bank batches & multilingual PIN/biometric kiosk",
                "Ask AI Copilot & multi-property portfolio roll-up",
            ],
        ),
    ]


def _price_display_for_plan(settings: Settings, plan_code: str) -> str:
    if plan_code == "core_per_property":
        return settings.billing_core_price_display
    return settings.billing_price_display


def _as_billing_status(raw: str | None) -> BillingStatusName:
    if raw == "incomplete":
        return "incomplete"
    if raw == "trialing":
        return "trialing"
    if raw == "active":
        return "active"
    if raw == "past_due":
        return "past_due"
    if raw == "canceled":
        return "canceled"
    return "not_started"


def _primary_org_currency(session: Session) -> str:
    raw = session.execute(
        select(Property.currency)
        .order_by(Property.created_at, Property.property_id)
        .limit(1)
    ).scalar_one_or_none()
    if raw:
        clean = raw.strip().upper()
        if len(clean) == 3 and clean.isalpha():
            return clean
    return "USD"


@router.get("/status")
def get_billing_status(request: Request) -> BillingStatusResponse:
    provider = _provider(request)
    settings = get_settings()
    with _session(request) as session:
        sub = session.execute(select(OrgSubscription)).scalar_one_or_none()
        property_count = int(
            session.execute(select(func.count(Property.property_id))).scalar_one()
        )
        status_val = _as_billing_status(sub.status if sub is not None else None)
        currency = sub.currency if sub is not None else _primary_org_currency(session)
        plan_code = sub.plan_code if sub is not None else DEFAULT_PLAN_CODE
        return BillingStatusResponse(
            configured=provider.is_configured,
            provider=provider.provider_name,
            status=status_val,
            plan_code=plan_code,
            currency=currency,
            price_display=_price_display_for_plan(settings, plan_code),
            trial_days=settings.billing_trial_days,
            property_count=property_count,
            property_seats=(
                sub.property_seats if sub is not None else max(1, property_count)
            ),
            trial_ends_at=(
                sub.trial_ends_at.isoformat()
                if sub is not None and sub.trial_ends_at is not None
                else None
            ),
            current_period_end=(
                sub.current_period_end.isoformat()
                if sub is not None and sub.current_period_end is not None
                else None
            ),
            cancel_at_period_end=(
                sub.cancel_at_period_end if sub is not None else False
            ),
            has_customer=bool(sub is not None and sub.stripe_customer_id),
            has_subscription=bool(sub is not None and sub.stripe_subscription_id),
            available_plans=_available_plans(settings),
        )


@router.post("/checkout")
def start_checkout(
    request: Request,
    body: CheckoutRequestBody | None = None,
    principal: Principal = Depends(require_billing_admin),
) -> CheckoutResponse:
    provider = _provider(request)
    if not provider.is_configured:
        raise HTTPException(status_code=503, detail="billing is not configured")

    settings = get_settings()
    base = str(request.app.state.public_base_url).rstrip("/")
    selected_plan: BillingPlanCode = (
        body.plan_code if body is not None else DEFAULT_PLAN_CODE
    )

    with _session(request) as session:
        org = session.execute(select(Organization)).scalar_one()
        property_count = int(
            session.execute(select(func.count(Property.property_id))).scalar_one()
        )
        seats = max(1, property_count)
        currency = _primary_org_currency(session)
        sub = session.execute(select(OrgSubscription)).scalar_one_or_none()
        if sub is None:
            sub = OrgSubscription(
                plan_code=selected_plan,
                currency=currency,
                status="incomplete",
                property_seats=seats,
            )
            session.add(sub)
            session.flush()

        customer_id = sub.stripe_customer_id
        if not customer_id:
            email = principal.username if "@" in principal.username else ""
            try:
                customer_id = provider.create_customer(
                    org_id=org.org_id, org_name=org.name, email=email
                )
            except BillingError as exc:
                raise HTTPException(status_code=502, detail=str(exc)) from None
            sub.stripe_customer_id = customer_id

        try:
            checkout = provider.create_checkout_session(
                customer_id=customer_id,
                org_id=org.org_id,
                quantity=seats,
                trial_days=settings.billing_trial_days,
                success_url=f"{base}/billing?checkout=success",
                cancel_url=f"{base}/billing?checkout=canceled",
                currency=currency,
                plan_code=selected_plan,
            )
        except BillingError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from None

        sub.plan_code = selected_plan
        sub.currency = currency
        sub.property_seats = seats
        sub.updated_at = datetime.now(UTC)
        session.add(
            AuditEvent(
                actor_subject=principal.subject[:64],
                action="billing_checkout_started",
                resource_type="billing",
                resource_id=str(org.org_id),
            )
        )
        session.commit()
        return CheckoutResponse(
            checkout_url=checkout.url,
            session_id=checkout.session_id,
        )


@router.post("/portal")
def open_billing_portal(
    request: Request,
    principal: Principal = Depends(require_billing_admin),
) -> PortalResponse:
    _ = principal
    provider = _provider(request)
    if not provider.is_configured:
        raise HTTPException(status_code=503, detail="billing is not configured")

    base = str(request.app.state.public_base_url).rstrip("/")
    with _session(request) as session:
        sub = session.execute(select(OrgSubscription)).scalar_one_or_none()
        if sub is None or not sub.stripe_customer_id:
            raise HTTPException(
                status_code=409,
                detail="no billing customer on file; start checkout first",
            )
        try:
            portal = provider.create_portal_session(
                customer_id=sub.stripe_customer_id,
                return_url=f"{base}/billing",
            )
        except BillingError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from None
        return PortalResponse(portal_url=portal.url)


def _parse_positive_int(raw: Any) -> int | None:
    if isinstance(raw, bool) or raw is None:
        return None
    try:
        val = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return val if val > 0 else None


def _extract_org_id_from_object(obj: dict[str, Any]) -> int | None:
    metadata = obj.get("metadata")
    if isinstance(metadata, dict):
        parsed = _parse_positive_int(metadata.get("org_id"))
        if parsed is not None:
            return parsed

    parsed = _parse_positive_int(obj.get("client_reference_id"))
    if parsed is not None:
        return parsed

    sub_details = obj.get("subscription_details")
    if isinstance(sub_details, dict):
        sub_meta = sub_details.get("metadata")
        if isinstance(sub_meta, dict):
            parsed = _parse_positive_int(sub_meta.get("org_id"))
            if parsed is not None:
                return parsed

    parent = obj.get("parent")
    if isinstance(parent, dict):
        parent_sub = parent.get("subscription_details")
        if isinstance(parent_sub, dict):
            parent_meta = parent_sub.get("metadata")
            if isinstance(parent_meta, dict):
                parsed = _parse_positive_int(parent_meta.get("org_id"))
                if parsed is not None:
                    return parsed

    lines = obj.get("lines")
    if isinstance(lines, dict):
        line_data = lines.get("data")
        if isinstance(line_data, list):
            for item in line_data:
                if isinstance(item, dict):
                    item_meta = item.get("metadata")
                    if isinstance(item_meta, dict):
                        parsed = _parse_positive_int(item_meta.get("org_id"))
                        if parsed is not None:
                            return parsed
    return None


def _lookup_org_id_in_db(
    base_factory: SessionFactory,
    *,
    subscription_id: str | None,
    customer_id: str | None,
) -> int | None:
    if not subscription_id and not customer_id:
        return None
    with base_factory() as session:
        if subscription_id:
            row = session.execute(
                select(OrgSubscription.org_id).where(
                    OrgSubscription.stripe_subscription_id == subscription_id
                )
            ).scalar_one_or_none()
            if row is not None:
                return int(row)
        if customer_id:
            row = session.execute(
                select(OrgSubscription.org_id).where(
                    OrgSubscription.stripe_customer_id == customer_id
                )
            ).scalar_one_or_none()
            if row is not None:
                return int(row)
    return None


def _ts_to_dt(raw: Any) -> datetime | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return datetime.fromtimestamp(raw, tz=UTC)
    return None


def _normalize_status(raw: Any) -> str:
    val = str(raw or "").strip().lower()
    if val in ("trialing", "active", "incomplete"):
        return val
    if val in ("past_due", "unpaid"):
        return "past_due"
    if val in ("canceled", "incomplete_expired"):
        return "canceled"
    return "incomplete"


def _parse_plan_code(raw: Any) -> BillingPlanCode | None:
    if not isinstance(raw, str):
        return None
    val = raw.strip()
    if val == "core_per_property":
        return "core_per_property"
    if val == "pro_per_property":
        return "pro_per_property"
    return None


def _extract_plan_code_from_object(obj: dict[str, Any]) -> BillingPlanCode | None:
    metadata = obj.get("metadata")
    if isinstance(metadata, dict):
        parsed = _parse_plan_code(metadata.get("plan_code"))
        if parsed is not None:
            return parsed

    sub_details = obj.get("subscription_details")
    if isinstance(sub_details, dict):
        sub_meta = sub_details.get("metadata")
        if isinstance(sub_meta, dict):
            parsed = _parse_plan_code(sub_meta.get("plan_code"))
            if parsed is not None:
                return parsed

    parent = obj.get("parent")
    if isinstance(parent, dict):
        parent_sub = parent.get("subscription_details")
        if isinstance(parent_sub, dict):
            parent_meta = parent_sub.get("metadata")
            if isinstance(parent_meta, dict):
                parsed = _parse_plan_code(parent_meta.get("plan_code"))
                if parsed is not None:
                    return parsed

    lines = obj.get("lines")
    if isinstance(lines, dict):
        line_data = lines.get("data")
        if isinstance(line_data, list):
            for item in line_data:
                if isinstance(item, dict):
                    item_meta = item.get("metadata")
                    if isinstance(item_meta, dict):
                        parsed = _parse_plan_code(item_meta.get("plan_code"))
                        if parsed is not None:
                            return parsed
    return None


def _extract_quantity(obj: dict[str, Any]) -> int | None:
    items = obj.get("items")
    if isinstance(items, dict):
        data = items.get("data")
        if isinstance(data, list) and data and isinstance(data[0], dict):
            qty = _parse_positive_int(data[0].get("quantity"))
            if qty is not None:
                return qty
    return _parse_positive_int(obj.get("quantity"))


@webhook_router.post("/webhook")
async def stripe_webhook(request: Request) -> dict[str, bool]:
    provider = _provider(request)
    if not provider.is_configured:
        raise HTTPException(status_code=503, detail="billing is not configured")

    payload = await request.body()
    sig_header = request.headers.get("Stripe-Signature", "")
    try:
        event = provider.verify_webhook(payload, sig_header)
    except BillingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None

    event_type = str(event.get("type", "")).strip()
    if event_type not in _HANDLED_EVENTS:
        return {"received": True}

    data_block = event.get("data")
    data_obj = data_block.get("object") if isinstance(data_block, dict) else None
    if not isinstance(data_obj, dict):
        return {"received": True}

    base_factory: SessionFactory = request.app.state.db_session_factory
    customer_id = (
        str(data_obj["customer"])
        if isinstance(data_obj.get("customer"), str) and data_obj.get("customer")
        else None
    )
    if event_type.startswith("customer.subscription."):
        subscription_id = (
            str(data_obj["id"])
            if isinstance(data_obj.get("id"), str) and data_obj.get("id")
            else None
        )
    else:
        subscription_id = (
            str(data_obj["subscription"])
            if isinstance(data_obj.get("subscription"), str)
            and data_obj.get("subscription")
            else None
        )

    org_id = _extract_org_id_from_object(data_obj)
    if org_id is None:
        org_id = _lookup_org_id_in_db(
            base_factory,
            subscription_id=subscription_id,
            customer_id=customer_id,
        )
    if org_id is None:
        logger.warning(
            "Ignoring Stripe webhook %s: unable to resolve org_id", event_type
        )
        return {"received": True}

    webhook_plan_code = _extract_plan_code_from_object(data_obj)

    org_factory = OrgBoundSessionFactory(base_factory, org_id)
    now = datetime.now(UTC)
    with org_factory() as session:
        sub = session.execute(select(OrgSubscription)).scalar_one_or_none()
        if sub is None:
            sub = OrgSubscription(
                org_id=org_id,
                plan_code=webhook_plan_code or DEFAULT_PLAN_CODE,
                status="incomplete",
                property_seats=1,
            )
            session.add(sub)

        existing_sub_id = sub.stripe_subscription_id
        if (
            event_type.startswith("invoice.")
            and existing_sub_id
            and subscription_id
            and subscription_id != existing_sub_id
        ):
            logger.warning(
                "Ignoring stale Stripe %s for subscription %s (active=%s, org_id=%s)",
                event_type,
                subscription_id,
                existing_sub_id,
                org_id,
            )
            return {"received": True}

        if webhook_plan_code is not None:
            sub.plan_code = webhook_plan_code
        if customer_id:
            sub.stripe_customer_id = customer_id
        if subscription_id:
            sub.stripe_subscription_id = subscription_id

        if event_type == "checkout.session.completed":
            if sub.status == "incomplete":
                payment_status = str(data_obj.get("payment_status", "")).lower()
                if (
                    payment_status == "no_payment_required"
                    or get_settings().billing_trial_days > 0
                ):
                    sub.status = "trialing"
                else:
                    sub.status = "active"
        elif event_type in (
            "customer.subscription.created",
            "customer.subscription.updated",
        ):
            if "status" in data_obj:
                sub.status = _normalize_status(data_obj.get("status"))
            if "trial_end" in data_obj:
                sub.trial_ends_at = _ts_to_dt(data_obj.get("trial_end"))
            if "current_period_end" in data_obj:
                sub.current_period_end = _ts_to_dt(data_obj.get("current_period_end"))
            if "cancel_at_period_end" in data_obj:
                sub.cancel_at_period_end = bool(data_obj.get("cancel_at_period_end"))
            qty = _extract_quantity(data_obj)
            if qty is not None:
                sub.property_seats = qty
        elif event_type == "customer.subscription.deleted":
            sub.status = "canceled"
            sub.cancel_at_period_end = False
        elif event_type == "invoice.paid":
            if sub.status in ("incomplete", "past_due"):
                sub.status = "active"
        elif event_type == "invoice.payment_failed":
            sub.status = "past_due"

        sub.updated_at = now
        session.add(
            AuditEvent(
                actor_subject="stripe_webhook",
                action=f"billing_webhook_{event_type}"[:50],
                resource_type="billing",
                resource_id=str(org_id),
            )
        )
        session.commit()

    return {"received": True}
