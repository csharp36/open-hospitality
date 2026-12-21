"""Consent-gated one-time support access API (Sprint 3).

Two routers, mounted differently in `server.py`:
- `router` (mounted under `operator_gates`): tenant owner (`org_admin`) manages
  grants (`/api/support/grants`, `/api/support/grants/{grant_id}/revoke`).
  Support sessions are permanently excluded from these paths by
  `auth._is_support_blocked_surface`.
- `redeem_router` (mounted WITHOUT `operator_gates`, gated strictly on
  `require_roles(PLATFORM_SUPPORT)`): platform support engineer redeems a
  one-time code (`/api/support/redeem`) or ends their active support session
  (`/api/support/end`). Both bind `ActiveOrgSessionFactory` from the token's
  `<org_alias>` prefix and execute strictly inside FORCE RLS.
"""

from datetime import UTC, datetime, timedelta
import secrets
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from usali.auth import (
    ORG_ADMIN,
    PLATFORM_SUPPORT,
    Principal,
    hash_support_secret,
    parse_support_token,
    request_session_factory,
    require_grants,
    require_roles,
    validate_support_session,
)
from usali.models import AuditEvent, Organization, SupportAccessGrant
from usali.tenancy import ActiveOrgSessionFactory, SessionFactory

router = APIRouter(prefix="/api/support")
redeem_router = APIRouter(prefix="/api/support")

require_support_admin = require_grants(ORG_ADMIN)
require_platform_support = require_roles(PLATFORM_SUPPORT)

SupportScope = Literal["read_only", "read_write"]
GrantStatus = Literal["pending", "active", "expired", "revoked"]


def _session(request: Request) -> Session:
    return request_session_factory(request)()


def _grant_status(grant: SupportAccessGrant, now: datetime) -> GrantStatus:
    if grant.revoked_at is not None:
        return "revoked"
    if grant.expires_at <= now:
        return "expired"
    if grant.redeemed_at is not None:
        return "active"
    return "pending"


class CreateSupportGrantBody(BaseModel):
    scope: SupportScope = "read_only"
    ttl_hours: int = Field(default=4, ge=1, le=24)
    reason: str = Field(min_length=3, max_length=500)

    @field_validator("reason")
    @classmethod
    def _clean_reason(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 3:
            raise ValueError("reason must be at least 3 non-whitespace characters")
        return cleaned


class CreateSupportGrantResponse(BaseModel):
    grant_id: int
    one_time_code: str
    org_alias: str
    scope: SupportScope
    reason: str
    expires_at: datetime
    created_at: datetime


class SupportGrantSummary(BaseModel):
    grant_id: int
    scope: str
    reason: str
    created_by_username: str
    created_at: datetime
    expires_at: datetime
    redeemed_at: datetime | None
    redeemed_by_username: str | None
    revoked_at: datetime | None
    status: GrantStatus


class SupportAuditEventModel(BaseModel):
    event_id: int
    occurred_at: datetime
    actor_subject: str
    action: str
    resource_type: str
    resource_id: str


class SupportGrantsListResponse(BaseModel):
    grants: list[SupportGrantSummary]
    audit_events: list[SupportAuditEventModel]


class RevokeSupportGrantResponse(BaseModel):
    grant_id: int
    revoked_at: datetime
    status: Literal["revoked"]


class RedeemSupportGrantBody(BaseModel):
    code: str = Field(min_length=3, max_length=300)


class RedeemSupportGrantResponse(BaseModel):
    support_session_token: str
    grant_id: int
    org_alias: str
    org_name: str
    scope: str
    reason: str
    expires_at: datetime


class EndSupportSessionResponse(BaseModel):
    ended: bool


@router.post("/grants", status_code=201)
def create_support_grant(
    body: CreateSupportGrantBody,
    request: Request,
    principal: Principal = Depends(require_support_admin),
) -> CreateSupportGrantResponse:
    """Create a single-use, time-bounded support access grant for this org."""
    with _session(request) as session:
        org = session.execute(select(Organization)).scalar_one_or_none()
        if org is None or not org.kc_org_alias:
            raise HTTPException(
                status_code=409,
                detail="organization alias is not configured",
            )
        secret = secrets.token_urlsafe(24)
        one_time_code = f"{org.kc_org_alias}.{secret}"
        now = datetime.now(UTC)
        expires_at = now + timedelta(hours=body.ttl_hours)

        grant = SupportAccessGrant(
            code_hash=hash_support_secret(secret),
            scope=body.scope,
            reason=body.reason,
            created_by_subject=principal.subject,
            created_by_username=principal.username,
            expires_at=expires_at,
        )
        session.add(grant)
        session.flush()

        session.add(
            AuditEvent(
                actor_subject=principal.subject[:64],
                action="support_grant_created",
                resource_type="support_grant",
                resource_id=str(grant.grant_id),
            )
        )
        session.commit()
        session.refresh(grant)
        return CreateSupportGrantResponse(
            grant_id=grant.grant_id,
            one_time_code=one_time_code,
            org_alias=org.kc_org_alias,
            scope=body.scope,
            reason=grant.reason,
            expires_at=grant.expires_at,
            created_at=grant.created_at,
        )


@router.get("/grants")
def list_support_grants(
    request: Request,
    principal: Principal = Depends(require_support_admin),
) -> SupportGrantsListResponse:
    """List this org's support grants and recent support audit events."""
    _ = principal
    now = datetime.now(UTC)
    with _session(request) as session:
        grants = (
            session.execute(
                select(SupportAccessGrant).order_by(
                    SupportAccessGrant.created_at.desc(),
                    SupportAccessGrant.grant_id.desc(),
                )
            )
            .scalars()
            .all()
        )
        events = (
            session.execute(
                select(AuditEvent)
                .where(AuditEvent.resource_type == "support_grant")
                .order_by(
                    AuditEvent.created_at.desc(),
                    AuditEvent.event_id.desc(),
                )
                .limit(100)
            )
            .scalars()
            .all()
        )
        return SupportGrantsListResponse(
            grants=[
                SupportGrantSummary(
                    grant_id=g.grant_id,
                    scope=g.scope,
                    reason=g.reason,
                    created_by_username=g.created_by_username,
                    created_at=g.created_at,
                    expires_at=g.expires_at,
                    redeemed_at=g.redeemed_at,
                    redeemed_by_username=g.redeemed_by_username,
                    revoked_at=g.revoked_at,
                    status=_grant_status(g, now),
                )
                for g in grants
            ],
            audit_events=[
                SupportAuditEventModel(
                    event_id=ev.event_id,
                    occurred_at=ev.created_at,
                    actor_subject=ev.actor_subject,
                    action=ev.action,
                    resource_type=ev.resource_type,
                    resource_id=ev.resource_id,
                )
                for ev in events
            ],
        )


@router.post("/grants/{grant_id}/revoke")
def revoke_support_grant(
    grant_id: int,
    request: Request,
    principal: Principal = Depends(require_support_admin),
) -> RevokeSupportGrantResponse:
    """Immediately revoke a pending or active support grant."""
    with _session(request) as session:
        grant = session.get(SupportAccessGrant, grant_id)
        if grant is None:
            raise HTTPException(status_code=404, detail="support grant not found")
        if grant.revoked_at is None:
            grant.revoked_at = datetime.now(UTC)
            grant.revoked_by_subject = principal.subject
            session.add(
                AuditEvent(
                    actor_subject=principal.subject[:64],
                    action="support_grant_revoked",
                    resource_type="support_grant",
                    resource_id=str(grant.grant_id),
                )
            )
            session.commit()
        revoked_at = grant.revoked_at
        assert revoked_at is not None
        return RevokeSupportGrantResponse(
            grant_id=grant.grant_id,
            revoked_at=revoked_at,
            status="revoked",
        )


def _invalid_redeem_403() -> HTTPException:
    return HTTPException(
        status_code=403,
        detail="invalid, expired, or already redeemed support code",
    )


@redeem_router.post("/redeem")
def redeem_support_grant(
    body: RedeemSupportGrantBody,
    request: Request,
    principal: Principal = Depends(require_platform_support),
) -> RedeemSupportGrantResponse:
    """Atomically redeem a tenant-issued one-time code for a support session token."""
    parsed = parse_support_token(body.code)
    if parsed is None:
        raise _invalid_redeem_403()
    org_alias, secret = parsed

    base_factory: SessionFactory = request.app.state.db_session_factory
    org_factory = ActiveOrgSessionFactory(
        base_factory,
        org_alias,
        unknown_alias_error=_invalid_redeem_403,
    )
    code_hash = hash_support_secret(secret)
    now = datetime.now(UTC)

    with org_factory() as session:
        grant = session.execute(
            select(SupportAccessGrant)
            .where(SupportAccessGrant.code_hash == code_hash)
            .with_for_update()
        ).scalar_one_or_none()
        if (
            grant is None
            or grant.redeemed_at is not None
            or grant.revoked_at is not None
            or grant.expires_at <= now
        ):
            raise _invalid_redeem_403()

        org = session.execute(select(Organization)).scalar_one()
        session_secret = secrets.token_urlsafe(32)
        grant.redeemed_at = now
        grant.redeemed_by_subject = principal.subject
        grant.redeemed_by_username = principal.username
        grant.session_token_hash = hash_support_secret(session_secret)

        session.add(
            AuditEvent(
                actor_subject=principal.subject[:64],
                action="support_grant_redeemed",
                resource_type="support_grant",
                resource_id=str(grant.grant_id),
            )
        )
        session.commit()
        return RedeemSupportGrantResponse(
            support_session_token=f"{org_alias}.{session_secret}",
            grant_id=grant.grant_id,
            org_alias=org_alias,
            org_name=org.name,
            scope=grant.scope,
            reason=grant.reason,
            expires_at=grant.expires_at,
        )


@redeem_router.post("/end")
def end_support_session(
    request: Request,
    principal: Principal = Depends(require_platform_support),
) -> EndSupportSessionResponse:
    """Immediately end/revoke the caller's active support session."""
    support = validate_support_session(request, principal)
    if support is None:
        raise HTTPException(
            status_code=403,
            detail="missing or invalid support session",
        )
    factory, ctx = support
    with factory() as session:
        grant = session.get(SupportAccessGrant, ctx.grant_id)
        if grant is None or grant.revoked_at is not None:
            raise HTTPException(
                status_code=403,
                detail="invalid, expired, or revoked support session",
            )
        grant.revoked_at = datetime.now(UTC)
        grant.revoked_by_subject = principal.subject
        session.add(
            AuditEvent(
                actor_subject=principal.subject[:64],
                action="support_session_ended",
                resource_type="support_grant",
                resource_id=str(grant.grant_id),
            )
        )
        session.commit()
    return EndSupportSessionResponse(ended=True)
