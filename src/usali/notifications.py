"""Notification seam (Track B/B1, D-B6) and OH-26 per-property notification
delivery (Email, Slack, SMS) with disclosure-guard parity (`reporting._discloses`)
and append-only delivery logging.

Preserves the Track B `Notifier` / `ConsoleNotifier` / `SmtpNotifier` /
`notifier_from_settings` contract used by signup & invite flows, and adds
OH-26 per-property/org-wide route management, `NotificationTransport`
(`LocalMockTransport` + `SlackWebhookTransport`), disclosure-safe daily digests,
and immutable delivery audit logs.
"""

import hashlib
import logging
import smtplib
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from email.message import EmailMessage
from typing import Protocol

import httpx
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from usali import inventory, performance
from usali.config import Settings
from usali.locale_fmt import fmt_money as _locale_fmt_money
from usali.models import (
    AuditEvent,
    NotificationDeliveryLog,
    NotificationRoute,
    Property,
    PropertyStatConfig,
)

logger = logging.getLogger("usali.notifications")


# =============================================================================
# TRACK B NOTIFIER SEAM (preserved verbatim for signup/invites)
# =============================================================================


class Notifier(Protocol):
    def send_email(self, *, to: str, subject: str, body: str) -> None: ...
    def send_sms(self, *, to: str, body: str) -> None: ...


class ConsoleNotifier:
    """Dev/test default: logs the message (link/code visible in the console) and
    sends nothing. No vendor, fully testable."""

    def send_email(self, *, to: str, subject: str, body: str) -> None:
        logger.info("EMAIL to=%s subject=%s body=%s", to, subject, body)

    def send_sms(self, *, to: str, body: str) -> None:
        logger.info("SMS to=%s body=%s", to, body)


class SmtpNotifier:
    """Vendor-neutral SMTP email (B2). Any relay that speaks submission works --
    SendGrid, Mailgun, Postmark, SES, a self-hosted MTA -- so choosing a vendor
    is a deploy-time credential change, not a code change.

    One connection PER MESSAGE. Volume here is a handful of invites and codes a
    day, and a long-lived connection across an idle Cloud Run instance is the
    thing that breaks (the relay hangs up and the next send fails); reconnecting
    is both simpler and more reliable at this scale.
    """

    def __init__(
        self,
        *,
        host: str,
        port: int,
        username: str,
        password: str,
        sender: str,
        starttls: bool = True,
        timeout: float = 15.0,
    ) -> None:
        self._host, self._port = host, port
        self._username, self._password = username, password
        self._sender = sender
        self._starttls = starttls
        self._timeout = timeout

    def send_email(self, *, to: str, subject: str, body: str) -> None:
        msg = EmailMessage()
        msg["From"] = self._sender
        msg["To"] = to
        msg["Subject"] = subject
        msg.set_content(body)
        # smtplib.SMTP is looked up on the module (not imported by name) so a
        # test can substitute it without reaching into this module's globals.
        with smtplib.SMTP(self._host, self._port, timeout=self._timeout) as conn:
            if self._starttls:
                conn.starttls()
            # An empty username means a network-authorised relay: connect and
            # send with no LOGIN, rather than offering blank credentials.
            if self._username:
                conn.login(self._username, self._password)
            conn.send_message(msg)
        logger.info("EMAIL sent to=%s subject=%s", to, subject)

    def send_sms(self, *, to: str, body: str) -> None:
        raise RuntimeError(
            "no SMS vendor is configured; SmtpNotifier delivers email only. "
            "Move this caller to send_email, or add an SMS adapter."
        )


def notifier_from_settings(settings: Settings) -> Notifier:
    """Config-selected notifier: 'console' (dev, logs only) or 'smtp' (B2 email).
    An unknown name -- or a half-configured 'smtp' -- fails fast at build time
    (the payroll-provider posture), so a deploy mistake surfaces at startup
    instead of on the first owner who asks for an invite."""
    if settings.notifier == "console":
        return ConsoleNotifier()
    if settings.notifier == "smtp":
        missing = [
            name for name, value in
            (("USALI_SMTP_HOST", settings.smtp_host), ("USALI_SMTP_FROM", settings.smtp_from))
            if not value
        ]
        if missing:
            raise RuntimeError(
                f"notifier='smtp' requires {' and '.join(missing)}; "
                "signup links and codes would go nowhere"
            )
        return SmtpNotifier(
            host=settings.smtp_host,
            port=settings.smtp_port,
            username=settings.smtp_username,
            password=settings.smtp_password,
            sender=settings.smtp_from,
            starttls=settings.smtp_starttls,
            timeout=settings.smtp_timeout_seconds,
        )
    raise RuntimeError(
        f"unknown notifier {settings.notifier!r} (expected console|smtp)"
    )


# =============================================================================
# OH-26 PER-PROPERTY NOTIFICATION ROUTES, TRANSPORTS & DISCLOSURE-SAFE DIGESTS
# =============================================================================

CHANNELS: tuple[str, ...] = ("email", "slack", "sms")
EVENT_TYPES: tuple[str, ...] = (
    "daily_digest",
    "night_audit_flagged",
    "ap_bill_approval",
    "dscr_breach",
    "mapping_exception",
)


class NotificationValidationError(ValueError):
    """Invalid route or dispatch parameters."""


@dataclass(frozen=True)
class DeliveryOutcome:
    provider: str
    status: str  # 'sent' | 'mock_sent' | 'failed'
    message_id: str | None = None
    error: str | None = None


class NotificationTransport(Protocol):
    def send(
        self, *, channel: str, recipient: str, subject: str, body: str
    ) -> DeliveryOutcome: ...


class LocalMockTransport:
    """Zero-network deterministic transport used in local dev, tests, and
    self-hosted installs without external email/Slack/SMS provider keys."""

    def send(
        self, *, channel: str, recipient: str, subject: str, body: str
    ) -> DeliveryOutcome:
        digest = hashlib.sha256(
            f"{channel}|{recipient}|{subject}|{body}".encode("utf-8")
        ).hexdigest()[:16]
        return DeliveryOutcome(
            provider="mock",
            status="mock_sent",
            message_id=f"mock-{channel}-{digest}",
            error=None,
        )


class SlackWebhookTransport:
    """Live Slack incoming-webhook adapter for `channel == 'slack'`."""

    def __init__(self, webhook_url: str, *, timeout: float = 5.0) -> None:
        self._webhook_url = webhook_url
        self._timeout = timeout

    def send(
        self, *, channel: str, recipient: str, subject: str, body: str
    ) -> DeliveryOutcome:
        if channel != "slack":
            return DeliveryOutcome(
                provider="slack_webhook",
                status="failed",
                error=f"SlackWebhookTransport does not support channel {channel!r}",
            )
        try:
            resp = httpx.post(
                self._webhook_url,
                json={"text": f"*{subject}* ({recipient})\n{body}"},
                timeout=self._timeout,
            )
            if 200 <= resp.status_code < 300:
                return DeliveryOutcome(
                    provider="slack_webhook",
                    status="sent",
                    message_id=resp.headers.get("x-slack-req-id"),
                )
            return DeliveryOutcome(
                provider="slack_webhook",
                status="failed",
                error=f"HTTP {resp.status_code}: {resp.text[:200]}",
            )
        except httpx.HTTPError as exc:
            return DeliveryOutcome(
                provider="slack_webhook",
                status="failed",
                error=str(exc)[:400],
            )


def _fmt_money(
    v: Decimal | None,
    *,
    currency: str = "USD",
    locale: str = "en-US",
) -> str:
    if v is None:
        return "—"
    return _locale_fmt_money(v, currency=currency, locale=locale, decimals=2)


def _fmt_pct(v: Decimal | None) -> str:
    if v is None:
        return "—"
    return f"{(v * Decimal('100')).quantize(Decimal('0.1'))}%"


def serialize_route(r: NotificationRoute) -> dict[str, object]:
    return {
        "route_id": r.route_id,
        "property_id": r.property_id,
        "channel": r.channel,
        "event_type": r.event_type,
        "recipient": r.recipient,
        "recipient_name": r.recipient_name,
        "is_active": r.is_active,
        "created_by": r.created_by,
        "created_at": r.created_at.isoformat(),
    }


def serialize_delivery(d: NotificationDeliveryLog) -> dict[str, object]:
    return {
        "delivery_id": d.delivery_id,
        "route_id": d.route_id,
        "property_id": d.property_id,
        "channel": d.channel,
        "event_type": d.event_type,
        "recipient": d.recipient,
        "subject": d.subject,
        "body_preview": d.body_preview,
        "disclosure_redacted": d.disclosure_redacted,
        "status": d.status,
        "provider": d.provider,
        "provider_message_id": d.provider_message_id,
        "error_message": d.error_message,
        "triggered_by": d.triggered_by,
        "created_at": d.created_at.isoformat(),
    }


def create_route(
    session: Session,
    *,
    property_id: str | None,
    channel: str,
    event_type: str,
    recipient: str,
    recipient_name: str | None,
    actor_subject: str,
    actor_username: str,
) -> NotificationRoute:
    clean_channel = channel.strip().lower()
    clean_event = event_type.strip().lower()
    clean_recipient = recipient.strip()
    if clean_channel not in CHANNELS:
        raise NotificationValidationError(f"channel must be one of {', '.join(CHANNELS)}")
    if clean_event not in EVENT_TYPES:
        raise NotificationValidationError(f"event_type must be one of {', '.join(EVENT_TYPES)}")
    if not clean_recipient or len(clean_recipient) > 255:
        raise NotificationValidationError("recipient is required (max 255 chars)")
    if property_id is not None and session.get(Property, property_id) is None:
        raise LookupError(f"property {property_id!r} not found")

    route = NotificationRoute(
        property_id=property_id,
        channel=clean_channel,
        event_type=clean_event,
        recipient=clean_recipient,
        recipient_name=recipient_name.strip()[:120] if recipient_name and recipient_name.strip() else None,
        is_active=True,
        created_by=(actor_username or actor_subject)[:120],
    )
    session.add(route)
    session.flush()
    session.add(
        AuditEvent(
            actor_subject=actor_subject,
            action="notification_route_created",
            resource_type="notification_route",
            resource_id=str(route.route_id),
        )
    )
    return route


def deactivate_route(
    session: Session,
    *,
    route: NotificationRoute,
    actor_subject: str,
) -> NotificationRoute:
    route.is_active = False
    session.flush()
    session.add(
        AuditEvent(
            actor_subject=actor_subject,
            action="notification_route_deactivated",
            resource_type="notification_route",
            resource_id=str(route.route_id),
        )
    )
    return route


def list_routes(
    session: Session,
    *,
    property_id: str | None = None,
    include_inactive: bool = False,
) -> list[NotificationRoute]:
    stmt = select(NotificationRoute)
    if not include_inactive:
        stmt = stmt.where(NotificationRoute.is_active.is_(True))
    if property_id is not None:
        stmt = stmt.where(
            or_(
                NotificationRoute.property_id == property_id,
                NotificationRoute.property_id.is_(None),
            )
        )
    stmt = stmt.order_by(NotificationRoute.route_id.desc())
    return list(session.scalars(stmt).all())


def list_deliveries(
    session: Session,
    *,
    property_id: str | None = None,
    limit: int = 50,
) -> list[NotificationDeliveryLog]:
    stmt = select(NotificationDeliveryLog)
    if property_id is not None:
        stmt = stmt.where(
            or_(
                NotificationDeliveryLog.property_id == property_id,
                NotificationDeliveryLog.property_id.is_(None),
            )
        )
    stmt = stmt.order_by(NotificationDeliveryLog.delivery_id.desc()).limit(max(1, min(limit, 200)))
    return list(session.scalars(stmt).all())


def build_daily_digest_message(
    session: Session,
    *,
    property_id: str,
    business_date: date,
) -> tuple[str, str, bool]:
    """Compose a disclosure-safe daily performance digest for `(property_id, business_date)`.

    Returns `(subject, body, disclosure_redacted)`. Strictly honors
    `reporting._discloses`: whenever `labor.cost_suppressed` or
    `prof.gop_suppressed` is True, labor cost / labor CPOR / GOP / GOPPAR are
    withheld and replaced with `"Withheld (disclosure guard)"` — never leaking
    an employee's name, pay rate, or solo-shift wage into outbound notifications.
    """
    prop = session.get(Property, property_id)
    if prop is None:
        raise LookupError(f"property {property_id!r} not found")

    stat_cfg = session.get(PropertyStatConfig, property_id)
    basis = stat_cfg.adr_room_basis if stat_cfg is not None else "as_reported"

    subject = f"[{prop.property_id}] Daily Operating Digest — {business_date.isoformat()}"
    lines: list[str] = [f"{prop.name} ({prop.property_id}) — {business_date.isoformat()}"]
    redacted = False

    try:
        m = performance.core_metrics(session, property_id, business_date, business_date, basis=basis)
        labor = performance.labor_productivity(session, property_id, business_date, business_date)
        prof = performance.operating_profitability(
            session, property_id, business_date, business_date, metrics=m, labor=labor
        )
    except (
        inventory.InventoryNotConfigured,
        inventory.InventoryInconsistent,
        performance.AdrBasisUnavailable,
        performance.SegmentInconsistent,
    ) as exc:
        lines.append(f"Operating KPIs unavailable: {exc}")
        return subject, "\n".join(lines), False

    prop_currency = prop.currency or "USD"
    prop_locale = prop.locale or "en-US"

    lines.append(
        f"Occ: {_fmt_pct(m.occupancy)} | ADR: {_fmt_money(m.adr, currency=prop_currency, locale=prop_locale)} | "
        f"RevPAR: {_fmt_money(m.revpar, currency=prop_currency, locale=prop_locale)} | "
        f"TRevPAR: {_fmt_money(m.trevpar, currency=prop_currency, locale=prop_locale)}"
    )
    lines.append(
        f"Rooms Sold: {m.rooms_sold.quantize(Decimal('1'))} / "
        f"{m.rooms_available.quantize(Decimal('1'))} | "
        f"Labor Hours/Occ Room: {labor.hours_per_occupied_room or '—'}"
    )
    if labor.cost_suppressed:
        redacted = True
        lines.append("Labor CPOR: Withheld (disclosure guard)")
    else:
        lines.append(
            f"Labor CPOR: {_fmt_money(labor.cost_per_occupied_room, currency=prop_currency, locale=prop_locale)}"
        )

    if prof.gop_suppressed:
        redacted = True
        lines.append("GOPPAR: Withheld (disclosure guard)")
    elif prof.has_operating_expenses:
        lines.append(
            f"GOPPAR: {_fmt_money(prof.goppar, currency=prop_currency, locale=prop_locale)} | "
            f"Non-Labor CPOR: {_fmt_money(prof.non_labor_cpor, currency=prop_currency, locale=prop_locale)}"
        )
    else:
        lines.append("GOPPAR: — (no operating expenses posted)")

    return subject, "\n".join(lines), redacted


def dispatch_event(
    session: Session,
    *,
    property_id: str | None,
    event_type: str,
    subject: str,
    body: str,
    disclosure_redacted: bool = False,
    triggered_by: str,
    actor_subject: str,
    transport: NotificationTransport | None = None,
) -> list[NotificationDeliveryLog]:
    """Deliver an event to every active matching route (property-specific +
    org-wide) and write an append-only `NotificationDeliveryLog` row per route."""
    if event_type not in EVENT_TYPES:
        raise NotificationValidationError(f"unknown event_type {event_type!r}")
    tx = transport or LocalMockTransport()
    stmt = select(NotificationRoute).where(
        NotificationRoute.is_active.is_(True),
        NotificationRoute.event_type == event_type,
    )
    if property_id is not None:
        stmt = stmt.where(
            or_(
                NotificationRoute.property_id == property_id,
                NotificationRoute.property_id.is_(None),
            )
        )
    else:
        stmt = stmt.where(NotificationRoute.property_id.is_(None))
    routes = list(session.scalars(stmt.order_by(NotificationRoute.route_id.asc())).all())

    logs: list[NotificationDeliveryLog] = []
    for route in routes:
        outcome = tx.send(
            channel=route.channel,
            recipient=route.recipient,
            subject=subject[:200],
            body=body[:1000],
        )
        log = NotificationDeliveryLog(
            route_id=route.route_id,
            property_id=property_id,
            channel=route.channel,
            event_type=event_type,
            recipient=route.recipient,
            subject=subject[:200],
            body_preview=body[:1000],
            disclosure_redacted=disclosure_redacted,
            status=outcome.status,
            provider=outcome.provider[:40],
            provider_message_id=outcome.message_id[:120] if outcome.message_id else None,
            error_message=outcome.error[:500] if outcome.error else None,
            triggered_by=triggered_by[:120],
        )
        session.add(log)
        session.flush()
        logs.append(log)

    session.add(
        AuditEvent(
            actor_subject=actor_subject,
            action="notification_dispatched",
            resource_type="notification_event",
            resource_id=f"{property_id or 'org'}:{event_type}:{len(logs)}",
        )
    )
    return logs


def send_daily_digest(
    session: Session,
    *,
    property_id: str,
    business_date: date,
    triggered_by: str,
    actor_subject: str,
    transport: NotificationTransport | None = None,
) -> list[NotificationDeliveryLog]:
    subject, body, redacted = build_daily_digest_message(
        session, property_id=property_id, business_date=business_date
    )
    return dispatch_event(
        session,
        property_id=property_id,
        event_type="daily_digest",
        subject=subject,
        body=body,
        disclosure_redacted=redacted,
        triggered_by=triggered_by,
        actor_subject=actor_subject,
        transport=transport,
    )
