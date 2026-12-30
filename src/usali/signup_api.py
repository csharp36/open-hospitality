"""Public, UNGATED signup surface (Track B/B1). Mounted like kiosk_router — no
operator_gates: these endpoints are reached by an unauthenticated owner holding
an invite token. Every refusal is fail-closed and names nothing (no existence
oracle). The one elevated credential — the usali_provisioner session — is opened
ONLY by /complete, which runs exactly provision_tenant. Invite validate/consume
stay on the APP-role session so the provisioner holds NO grant on `invite`."""

import logging
import re
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, field_validator, model_validator

from usali import invites, pms_interest
from usali.billing_provider import BillingError
from usali.config import get_settings
from usali.detect import supported_pms_sources
from usali.mapping.property_registry import create_first_property
from usali.models import Invite as _Invite
from usali.models import OrgSubscription
from usali.otp import OtpService
from usali.provisioning import provision_tenant
from usali.tenancy import bind_org_context

logger = logging.getLogger("usali.signup")

router = APIRouter(prefix="/api/signup")

# The OTP is delivered to the INVITED EMAIL, never to the cell the caller typed.
# Two independent reasons: there is no SMS vendor (SmtpNotifier.send_sms raises),
# and the cell is caller-supplied -- keying delivery on it would let anyone
# holding a leaked invite link redirect the code to a number they control. The
# invited address is the one channel already proven to belong to the invitee:
# they got here by clicking a link sent to it. The cell is still collected, as
# workspace contact data; it is simply not a verification channel.
_OTP_PURPOSE = "signup_email"
# Derived from the detection registry, never hand-listed: signup offers exactly
# what this repo can detect and parse. Everything else routes to pms_interest.
# `test_signup_literal_tracks_the_detection_registry` pins the Literal above to
# this set, so registering an adapter without offering it (or the reverse) fails
# a test rather than shipping silently.
_SUPPORTED_PMS = supported_pms_sources()
_ALIAS_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")


class InviteRequest(BaseModel):
    # A shape check, not an RFC parser: refuse the obvious typo BEFORE an invite
    # row is minted, so a malformed address never leaves an unreachable
    # credential behind. Whether the address is REAL is settled by the send
    # itself, which is the only test that means anything; pulling in
    # pydantic[email] to be stricter here would buy nothing that matters.
    # 254 is the RFC 5321 address ceiling.
    email: str = Field(min_length=3, max_length=254, pattern=r"^[^@\s]+@[^@\s.]+(\.[^@\s.]+)+$")


class OtpRequest(BaseModel):
    token: str = Field(min_length=1, max_length=200)
    cell: str = Field(min_length=3, max_length=32)


class CompleteRequest(BaseModel):
    token: str = Field(min_length=1, max_length=200)
    otp: str = Field(min_length=1, max_length=12)
    workspace_name: str = Field(min_length=1, max_length=200)
    # Alias FORMAT is enforced by _ALIAS_RE in the handler AFTER the invite +
    # OTP checks so a bad alias never preempts their 404/403 (the tests pin
    # that precedence). The Field bound is only a coarse length ceiling.
    workspace_alias: str = Field(min_length=1, max_length=63)
    property_name: str = Field(min_length=1, max_length=200)
    # choiceADVANTAGE was deliberately absent while its Hotel Statistics adapter was
    # un-registered: advertising a source whose night-audit pack would quarantine
    # on ingest is worse than not offering it. Both choiceADVANTAGE reports parse now,
    # so it is offered. HotelKey is offered because all four of its exports
    # parse and detection resolves each of them; it is a statistics-and-balances
    # source, and `usali.detect.SOURCE_NOTICES` carries what the statement says
    # about that. Keep this set and `_SUPPORTED_PMS` in step -- a member that is
    # not supported silently takes the pms_interest branch instead.
    pms_source: Literal[
        "opera",
        "autoclerk",
        "choiceadvantage",
        "hotelkey",
        "mews",
        "cloudbeds",
        "apaleo",
        "other",
    ]
    pms_other_name: str | None = Field(default=None, min_length=1, max_length=60)
    wage_jurisdiction: str = Field(min_length=1, max_length=20)
    timezone: str | None = Field(default=None, min_length=1, max_length=50)
    cell: str = Field(min_length=3, max_length=32)
    # An 8-char floor is the D-B5 baseline for the self-service credential in
    # password mode. In passwordless mode (USALI_AUTH_MODE=passwordless), the
    # field is omitted and no password credential is ever stored. When provided,
    # the 8-char floor still applies as a field-shape refusal; missing password
    # in password mode is refused with 422 at the top of `complete`.
    password: str | None = Field(default=None, min_length=8, max_length=200)

    @field_validator("property_name")
    @classmethod
    def _stripped_property_name(cls, v: str) -> str:
        # Strip FIRST, then enforce the floor (the AdjustBody._stripped_reason
        # idiom): the stored name becomes the property's detection alias, and
        # a blank match phrase is a substring of every report header. Field's
        # min_length=1 alone passes three spaces.
        v = v.strip()
        if not v:
            raise ValueError("property_name must not be blank")
        return v

    @model_validator(mode="after")
    def _other_requires_name(self) -> "CompleteRequest":
        if self.pms_source == "other" and not self.pms_other_name:
            raise ValueError("pms_other_name is required when pms_source is 'other'")
        return self


def _refuse() -> HTTPException:
    return HTTPException(status_code=404, detail="not found")


def _auth_mode(request: Request) -> str:
    return str(getattr(request.app.state, "auth_mode", "password"))


@router.post("/request", status_code=202)
def request_invite(payload: InviteRequest, request: Request) -> dict[str, str]:
    """Self-serve: mint an invite for `email` and send the signup link.

    This is what makes the /try front door honest. Before it, invites existed
    only where an operator ran the CLI, so a stranger who asked to save their
    preview had nowhere to go.

    NO EXISTENCE ORACLE: an address that already has an invite, or already owns
    a workspace, gets the identical 202. Distinguishing them would turn this
    into a "who has signed up?" lookup for anyone on the internet. Abuse is
    bounded by the rate limiter, not by a distinguishable refusal.

    A second ask mints a SECOND invite rather than resending the first: the raw
    token is stored only as a SHA-256, so the original link is unrecoverable by
    construction. Both remain valid until one is claimed -- signup is one invite,
    one tenant (`invites.claim`), so the extra pending row cannot become a
    second workspace.
    """
    email = payload.email.strip()
    limiter = request.app.state.signup_rate_limiter
    if not limiter.allow(f"request:{email.lower()}"):
        raise HTTPException(status_code=429, detail="too many requests")
    factory = request.app.state.db_session_factory
    notifier = request.app.state.notifier
    base = str(request.app.state.public_base_url).rstrip("/")

    with factory() as session:
        invite, raw_token = invites.create_invite(session, email)
        invite_id = invite.invite_id
        session.commit()
    link = f"{base}/signup?token={quote(raw_token, safe='')}"
    try:
        notifier.send_email(
            to=email,
            subject="Set up your Open Hospitality workspace",
            body=(
                "You asked to save your night-audit preview and automate it.\n\n"
                f"Open this link to finish setting up your workspace:\n{link}\n\n"
                "The link works once and expires in 7 days. If this wasn't you, "
                "ignore this email -- nothing was created."
            ),
        )
    except Exception:
        # The token existed ONLY inside the message that failed to send, so a
        # pending row for it is an unreachable credential. Revoke it and tell the
        # caller the send failed -- a 202 here would strand them waiting for an
        # email that is never coming.
        with factory() as session:
            row = session.get(_Invite, invite_id)
            if row is not None:
                invites.revoke(session, row)
            session.commit()
        raise HTTPException(
            status_code=502, detail="could not send the email; please try again"
        ) from None
    return {"status": "sent"}


@router.get("/invite/{token}")
def get_invite(token: str, request: Request) -> dict[str, str]:
    factory = request.app.state.db_session_factory
    with factory() as session:
        invite = invites.validate(session, token)
        if invite is None:
            raise _refuse()
        return {"email": invite.email, "auth_mode": _auth_mode(request)}


@router.post("/otp", status_code=204)
def send_otp(payload: OtpRequest, request: Request) -> None:
    # Counted against the INVITE, not the typed cell. Keying the ceiling on
    # caller-supplied input meant rotating one digit bought a fresh budget --
    # unlimited codes for one invite, and unlimited mail to one address.
    limiter = request.app.state.signup_rate_limiter
    if not limiter.allow(f"otp:{payload.token}"):
        raise HTTPException(status_code=429, detail="too many requests")
    factory = request.app.state.db_session_factory
    otp: OtpService = request.app.state.otp_service
    notifier = request.app.state.notifier
    with factory() as session:
        invite = invites.validate(session, payload.token)
        if invite is None:
            raise _refuse()
        target = invite.email
        code = otp.issue(session, purpose=_OTP_PURPOSE, target=target)
        session.commit()
    # Send AFTER commit so a delivered code always has a stored challenge.
    notifier.send_email(
        to=target,
        subject="Your Open Hospitality verification code",
        body=f"Your verification code is {code}\n\nIt expires in 10 minutes.",
    )


@router.post("/complete", status_code=201)
def complete(payload: CompleteRequest, request: Request) -> dict[str, str | bool | None]:
    mode = _auth_mode(request)
    if mode != "passwordless" and payload.password is None:
        raise HTTPException(status_code=422, detail="password is required")

    limiter = request.app.state.signup_rate_limiter
    if not limiter.allow(f"complete:{payload.token}"):
        raise HTTPException(status_code=429, detail="too many requests")

    factory = request.app.state.db_session_factory
    otp: OtpService = request.app.state.otp_service
    kc = request.app.state.keycloak_admin
    prov_factory = request.app.state.provisioner_session_factory

    # STEP 1 (APP role): validate invite + verify OTP, then ATOMICALLY CLAIM the
    # invite (pending->consumed) so concurrent /complete calls for the same
    # invite serialize and only ONE wins. Capture invite.email before the
    # session closes. A wrong/expired OTP returns 403 WITHOUT claiming (invite
    # stays pending).
    with factory() as session:
        invite = invites.validate(session, payload.token)
        if invite is None:
            raise _refuse()
        invite_email = invite.email
        # Verified against the INVITED EMAIL — the same target send_otp issued
        # for. Verifying against payload.cell would let a caller who never
        # received the code choose the target it is checked against.
        verified = otp.verify(
            session, purpose=_OTP_PURPOSE, target=invite_email, code=payload.otp
        )
        if not verified:
            session.commit()  # persist the OTP attempt increment
            raise HTTPException(status_code=403, detail="verification failed")
        # Alias FORMAT check runs AFTER invite+OTP (so it never preempts their
        # 404/403) but BEFORE the claim, so a malformed alias (a client typo)
        # returns 422 without burning the one-time invite. Not yet committed, so
        # the raise rolls the transaction back and leaves the invite pending.
        if not _ALIAS_RE.match(payload.workspace_alias):
            raise HTTPException(status_code=422, detail="invalid workspace alias")
        won = invites.claim(session, payload.token)
        session.commit()
    if not won:
        # A concurrent caller already claimed this invite — one invite, one
        # tenant. No oracle: same 404 as any other invite miss.
        raise _refuse()

    # STEP 2 (PROVISIONER role — the ONLY place this session is opened): run
    # exactly provision_tenant. On failure, revert the claim so the invite is
    # retryable, then re-raise. The provisioner holds NO grant on `invite`, so
    # it never touches it; the revert uses the APP factory.
    is_passwordless = mode == "passwordless"
    try:
        with prov_factory() as session:
            result = provision_tenant(
                session, kc,
                org_name=payload.workspace_name,
                org_alias=payload.workspace_alias,
                admin_username=payload.workspace_alias,
                admin_email=invite_email,
                admin_full_name=invite_email,
                password=None if is_passwordless else payload.password,
                passwordless=is_passwordless,
            )
            session.commit()
    except Exception:
        with factory() as session:
            invites.revert_claim(session, payload.token)
            session.commit()
        raise

    # STEP 2b (APP role, bound to the NEW org): create the first property. The
    # provisioner role cannot write `property` (D-B7), so this is a fresh
    # app-role session bound to result.org_id. Supported PMS only; "other" is
    # handled separately (Task 6).
    pms_supported = payload.pms_source in _SUPPORTED_PMS
    if pms_supported:
        with factory() as session:
            bind_org_context(session, result.org_id)
            create_first_property(
                session, result.org_id,
                name=payload.property_name,
                pms_source=payload.pms_source,
                wage_jurisdiction=payload.wage_jurisdiction,
                timezone=payload.timezone,
            )
            session.commit()
    else:
        # Unsupported PMS: no property; capture de-duped demand + route to admin.
        # pms_interest_request is not-OrgScoped (keyed by org_alias), so no org
        # binding is needed.
        with factory() as session:
            _, is_new = pms_interest.record_request(
                session, org_alias=payload.workspace_alias, email=invite_email,
                raw_pms=payload.pms_other_name or "",
            )
            session.commit()
        admin_email = request.app.state.admin_notify_email
        if is_new and admin_email:
            request.app.state.notifier.send_email(
                to=admin_email,
                subject="New PMS request from a signup",
                body=(f"Org {payload.workspace_alias} ({invite_email}) requested "
                      f"PMS: {payload.pms_other_name}"),
            )

    # STEP 3 (APP role): record which tenant the invite became (audit).
    with factory() as session:
        invites.mark_consumed_org(session, payload.token, result.org_id)
        session.commit()

    # STEP 4 (optional billing card-on-file handoff, OH-19): when billing is
    # configured, create the Stripe customer + incomplete OrgSubscription and
    # mint a 30-day free-trial Checkout Session so new owners can add their
    # card immediately. Any provider error is logged and degraded to
    # checkout_url=None so workspace signup never strands a new tenant.
    billing_provider = getattr(request.app.state, "billing_provider", None)
    if billing_provider is not None and billing_provider.is_configured:
        settings = get_settings()
        base = str(request.app.state.public_base_url).rstrip("/")
        checkout_url: str | None = None
        try:
            customer_id = billing_provider.create_customer(
                org_id=result.org_id,
                org_name=payload.workspace_name,
                email=invite_email,
            )
            with factory() as session:
                bind_org_context(session, result.org_id)
                session.add(
                    OrgSubscription(
                        stripe_customer_id=customer_id,
                        plan_code="standard_per_property",
                        status="incomplete",
                        property_seats=1,
                    )
                )
                session.commit()
            checkout = billing_provider.create_checkout_session(
                customer_id=customer_id,
                org_id=result.org_id,
                quantity=1,
                trial_days=settings.billing_trial_days,
                success_url=f"{base}/billing?checkout=success",
                cancel_url=f"{base}/billing?checkout=canceled",
            )
            checkout_url = checkout.url
        except BillingError:
            logger.warning(
                "Billing checkout handoff failed during signup for org_id=%s; "
                "continuing with checkout_url=None",
                result.org_id,
                exc_info=True,
            )
        return {
            "org_alias": payload.workspace_alias,
            "pms_supported": pms_supported,
            "checkout_url": checkout_url,
        }

    return {"org_alias": payload.workspace_alias, "pms_supported": pms_supported}
