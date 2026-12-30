"""Direct Cloud PMS API connector endpoints (Phase 1C — Mews & Cloudbeds).

Authenticated routes live on `router` (mounted under `operator_gates` in
`server.py`). The Cloudbeds OAuth2 callback lives on `pms_callback_router`
(mounted WITHOUT auth gates alongside `integrations_callback_router`), gated
strictly by a domain-tagged HMAC-SHA256 `state` (`pms_cloudbeds:...`) that
`integrations_api._parse_verified_payload` rejects immediately.

NO SECRET IS EVER RETURNED: responses serialize `PmsConnectionStatus` with only
`has_access_token: bool` / `has_refresh_token: bool`, never decrypted tokens.
"""

from __future__ import annotations

import hashlib
import hmac
import time
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from usali.apaleo_adapter import ApaleoAdapter, exchange_apaleo_code
from usali.auth import (
    ORG_ADMIN,
    PROPERTY_GM,
    Principal,
    request_session_factory,
    require_grants,
    require_operator,
)
from usali.cloudbeds_adapter import CloudbedsAdapter, exchange_cloudbeds_code
from usali.config import Settings, get_settings
from usali.crypto import oauth_state_key
from usali.mews_adapter import MewsAdapter
from usali.models import AuditEvent, PmsConnection, Property
from usali.pms_provider import (
    PmsAuthError,
    PmsError,
    PmsProvider,
    PmsTokenUpdate,
    PmsUnreachable,
    scrub_error_text,
    validate_api_base_url,
)
from usali.pms_sync import ingest_pms_sync_payload
from usali.tenancy import OrgBoundSessionFactory, current_org_id
from usali.workforce import (
    _require_onboardable_property,
    _require_readable_property,
    resolve_scope,
)

router = APIRouter(prefix="/api")
pms_callback_router = APIRouter(prefix="/api")

require_pms_admin = require_grants(ORG_ADMIN)
require_pms_syncer = require_grants(ORG_ADMIN, PROPERTY_GM)

_CLOUDBEDS_STATE_PREFIX = "pms_cloudbeds"
_APALEO_STATE_PREFIX = "pms_apaleo"
_STATE_TTL_SECONDS = 600
_BAD_STATE_DETAIL = "invalid authorization state"
_MAX_ERROR_DETAIL = 200

PmsProviderName = Literal["mews", "cloudbeds", "apaleo"]


def _as_provider_literal(value: str) -> PmsProviderName:
    if value == "mews":
        return "mews"
    if value == "cloudbeds":
        return "cloudbeds"
    if value == "apaleo":
        return "apaleo"
    raise ValueError(f"unsupported PMS API provider: {value!r}")


def _session(request: Request) -> Session:
    return request_session_factory(request)()


# ------------------------------------------------------------------ Schemas


class PmsConnectionStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")

    property_id: str
    provider: PmsProviderName
    external_property_id: str | None
    api_base_url: str | None
    has_access_token: bool
    has_refresh_token: bool
    token_expires_at: str | None
    last_synced_at: str | None
    last_sync_business_date: str | None
    last_sync_status: str | None
    last_sync_error: str | None
    connected_at: str
    connected_by: str


class PmsConnectionsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connections: list[PmsConnectionStatus]


class PropertyPmsConnectionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connection: PmsConnectionStatus | None


class SavePmsConnectionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: PmsProviderName
    access_token: str = Field(min_length=1, max_length=2000)
    external_property_id: str | None = Field(default=None, max_length=128)
    api_base_url: str | None = Field(default=None, max_length=255)


class AuthorizeUrlResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str


class DisconnectPmsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    disconnected: bool
    property_id: str


class SyncPmsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    business_date: date | None = None


class PmsSyncResultModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    property_id: str
    provider: PmsProviderName
    business_date: str
    batch_id: int
    financial_rows: int
    statistic_rows: int
    promoted_facts: int
    mapping_exceptions: int
    journal_entry_id: int | None
    retained_report_id: int
    idempotent_replay: bool


def _to_status(row: PmsConnection) -> PmsConnectionStatus:
    provider = _as_provider_literal(row.provider)
    return PmsConnectionStatus(
        property_id=row.property_id,
        provider=provider,
        external_property_id=row.external_property_id,
        api_base_url=row.api_base_url,
        has_access_token=bool(row.access_token),
        has_refresh_token=bool(row.refresh_token),
        token_expires_at=(
            row.token_expires_at.isoformat() if row.token_expires_at else None
        ),
        last_synced_at=row.last_synced_at.isoformat() if row.last_synced_at else None,
        last_sync_business_date=(
            row.last_sync_business_date.isoformat()
            if row.last_sync_business_date
            else None
        ),
        last_sync_status=row.last_sync_status,
        last_sync_error=row.last_sync_error,
        connected_at=row.connected_at.isoformat(),
        connected_by=row.connected_by,
    )


# ---------------------------------------------------------- Provider factories


def build_pms_provider_from_settings(
    *,
    provider: str,
    access_token: str,
    refresh_token: str | None = None,
    token_expires_at: datetime | None = None,
    external_property_id: str | None = None,
    api_base_url: str | None = None,
) -> PmsProvider:
    settings = get_settings()
    if provider == "mews":
        return MewsAdapter(
            access_token=access_token,
            client_token=settings.mews_client_token,
            base_url=api_base_url or settings.mews_base_url,
            external_property_id=external_property_id,
        )
    if provider == "cloudbeds":
        return CloudbedsAdapter(
            access_token=access_token,
            refresh_token=refresh_token,
            token_expires_at=token_expires_at,
            external_property_id=external_property_id,
            base_url=api_base_url or settings.cloudbeds_base_url,
            token_url=settings.cloudbeds_token_url,
            client_id=settings.cloudbeds_client_id,
            client_secret=settings.cloudbeds_client_secret,
        )
    if provider == "apaleo":
        return ApaleoAdapter(
            access_token=access_token,
            refresh_token=refresh_token,
            token_expires_at=token_expires_at,
            external_property_id=external_property_id,
            base_url=api_base_url or settings.apaleo_base_url,
            token_url=settings.apaleo_token_url,
            client_id=settings.apaleo_client_id,
            client_secret=settings.apaleo_client_secret,
        )
    raise ValueError(f"unsupported PMS API provider: {provider!r}")


def cloudbeds_redirect_uri(settings: Settings, public_base_url: str | None = None) -> str:
    base = (public_base_url if public_base_url is not None else settings.public_base_url).rstrip("/")
    return f"{base}/api/pms/cloudbeds/callback"


def apaleo_redirect_uri(settings: Settings, public_base_url: str | None = None) -> str:
    base = (public_base_url if public_base_url is not None else settings.public_base_url).rstrip("/")
    return f"{base}/api/pms/apaleo/callback"


def exchange_cloudbeds_code_from_settings(
    code: str, *, public_base_url: str | None = None
) -> PmsTokenUpdate:
    settings = get_settings()
    return exchange_cloudbeds_code(
        code,
        token_url=settings.cloudbeds_token_url,
        client_id=settings.cloudbeds_client_id,
        client_secret=settings.cloudbeds_client_secret,
        redirect_uri=cloudbeds_redirect_uri(settings, public_base_url=public_base_url),
    )


def exchange_apaleo_code_from_settings(
    code: str, *, public_base_url: str | None = None
) -> PmsTokenUpdate:
    settings = get_settings()
    return exchange_apaleo_code(
        code,
        token_url=settings.apaleo_token_url,
        client_id=settings.apaleo_client_id,
        client_secret=settings.apaleo_client_secret,
        redirect_uri=apaleo_redirect_uri(settings, public_base_url=public_base_url),
    )


# ---------------------------------------------- Domain-tagged OAuth2 HMAC state


def _sign_pms_state(
    prefix: str,
    *,
    org_id: int,
    property_id: str,
    subject: str,
    now: float | None = None,
) -> str:
    expiry = int((now if now is not None else time.time()) + _STATE_TTL_SECONDS)
    payload = f"{prefix}:{org_id}:{property_id}:{subject}:{expiry}"
    mac = hmac.new(oauth_state_key(), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}:{mac}"


def _verify_pms_state(state: str, *, expected_prefix: str) -> tuple[int, str, str] | None:
    payload, separator, mac = state.rpartition(":")
    if not separator:
        return None
    expected = hmac.new(
        oauth_state_key(), payload.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(mac.encode("utf-8"), expected.encode("utf-8")):
        return None
    prefix, sep0, rest = payload.partition(":")
    if not sep0 or prefix != expected_prefix:
        return None
    org_raw, sep1, rest = rest.partition(":")
    if not sep1:
        return None
    property_id, sep2, rest = rest.partition(":")
    if not sep2 or not property_id:
        return None
    subject, sep3, expiry_raw = rest.rpartition(":")
    if not sep3 or not subject:
        return None
    try:
        org_id = int(org_raw)
        expiry = int(expiry_raw)
    except ValueError:
        return None
    if expiry < time.time():
        return None
    return org_id, property_id, subject


def sign_cloudbeds_state(
    *,
    org_id: int,
    property_id: str,
    subject: str,
    now: float | None = None,
) -> str:
    """Sign `pms_cloudbeds:{org_id}:{property_id}:{subject}:{expiry}:{mac}`.

    The explicit `pms_cloudbeds:` domain prefix ensures `integrations_api`'s
    accounting OAuth callback and Apaleo's callback reject this state immediately.
    """
    return _sign_pms_state(
        _CLOUDBEDS_STATE_PREFIX,
        org_id=org_id,
        property_id=property_id,
        subject=subject,
        now=now,
    )


def verify_cloudbeds_state(state: str) -> tuple[int, str, str] | None:
    """Verify domain-tagged Cloudbeds state and return `(org_id, property_id, subject)`."""
    return _verify_pms_state(state, expected_prefix=_CLOUDBEDS_STATE_PREFIX)


def sign_apaleo_state(
    *,
    org_id: int,
    property_id: str,
    subject: str,
    now: float | None = None,
) -> str:
    """Sign `pms_apaleo:{org_id}:{property_id}:{subject}:{expiry}:{mac}`.

    The explicit `pms_apaleo:` domain prefix ensures Cloudbeds and accounting
    OAuth callbacks reject this state immediately (and vice versa).
    """
    return _sign_pms_state(
        _APALEO_STATE_PREFIX,
        org_id=org_id,
        property_id=property_id,
        subject=subject,
        now=now,
    )


def verify_apaleo_state(state: str) -> tuple[int, str, str] | None:
    """Verify domain-tagged Apaleo state and return `(org_id, property_id, subject)`."""
    return _verify_pms_state(state, expected_prefix=_APALEO_STATE_PREFIX)


# --------------------------------------------------------------- Authenticated routes


@router.get("/pms/connections")
def list_pms_connections(
    request: Request,
    principal: Principal = Depends(require_operator),
) -> PmsConnectionsResponse:
    with _session(request) as session:
        scope = resolve_scope(principal, session)
        rows = session.scalars(
            select(PmsConnection).order_by(PmsConnection.property_id)
        ).all()
        visible = [_to_status(row) for row in rows if scope.allows_property(row.property_id)]
    return PmsConnectionsResponse(connections=visible)


@router.get("/properties/{property_id}/pms-connection")
def get_property_pms_connection(
    property_id: str,
    request: Request,
    principal: Principal = Depends(require_operator),
) -> PropertyPmsConnectionResponse:
    with _session(request) as session:
        scope = resolve_scope(principal, session)
        _require_readable_property(session, scope, property_id)
        row = session.scalar(
            select(PmsConnection).where(PmsConnection.property_id == property_id)
        )
        status = _to_status(row) if row is not None else None
    return PropertyPmsConnectionResponse(connection=status)


@router.put("/properties/{property_id}/pms-connection")
def save_property_pms_connection(
    property_id: str,
    body: SavePmsConnectionBody,
    request: Request,
    principal: Principal = Depends(require_pms_admin),
) -> PropertyPmsConnectionResponse:
    with _session(request) as session:
        scope = resolve_scope(principal, session)
        _require_readable_property(session, scope, property_id)

    settings = get_settings()
    api_base_url: str | None = None
    if body.api_base_url is not None and body.api_base_url.strip():
        try:
            api_base_url = validate_api_base_url(
                body.api_base_url, is_production=settings.is_production
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    access_token = body.access_token.strip()
    if not access_token:
        raise HTTPException(status_code=422, detail="access_token must not be blank")
    ext_prop_input = (
        body.external_property_id.strip()
        if body.external_property_id and body.external_property_id.strip()
        else None
    )

    provider = request.app.state.build_pms_provider(
        provider=body.provider,
        access_token=access_token,
        refresh_token=None,
        token_expires_at=None,
        external_property_id=ext_prop_input,
        api_base_url=api_base_url,
    )
    try:
        info = provider.verify()
    except PmsUnreachable as exc:
        raise HTTPException(
            status_code=502,
            detail=scrub_error_text(str(exc), access_token),
        ) from exc
    except PmsError as exc:
        raise HTTPException(
            status_code=422,
            detail=scrub_error_text(str(exc), access_token),
        ) from exc

    resolved_ext_id = ext_prop_input or info.external_property_id
    now = datetime.now(UTC)

    with _session(request) as session:
        scope = resolve_scope(principal, session)
        _require_readable_property(session, scope, property_id)
        conn = session.scalar(
            select(PmsConnection).where(PmsConnection.property_id == property_id)
        )
        if conn is None:
            conn = PmsConnection(
                property_id=property_id,
                provider=body.provider,
                external_property_id=resolved_ext_id,
                access_token=access_token,
                refresh_token=None,
                token_expires_at=None,
                api_base_url=api_base_url,
                connected_at=now,
                connected_by=principal.subject[:64],
            )
            session.add(conn)
        else:
            conn.provider = body.provider
            conn.external_property_id = resolved_ext_id
            conn.access_token = access_token
            conn.refresh_token = None
            conn.token_expires_at = None
            conn.api_base_url = api_base_url
            conn.last_sync_error = None
            conn.connected_at = now
            conn.connected_by = principal.subject[:64]
        session.add(
            AuditEvent(
                actor_subject=principal.subject,
                action="pms_connection_saved",
                resource_type="property",
                resource_id=property_id,
            )
        )
        session.commit()
        status = _to_status(conn)
    return PropertyPmsConnectionResponse(connection=status)


@router.get("/properties/{property_id}/pms-connection/authorize")
def authorize_pms_oauth(
    property_id: str,
    request: Request,
    provider: Literal["cloudbeds", "apaleo"] = Query(default="cloudbeds"),
    principal: Principal = Depends(require_pms_admin),
) -> AuthorizeUrlResponse:
    with _session(request) as session:
        scope = resolve_scope(principal, session)
        _require_readable_property(session, scope, property_id)
        org_id = current_org_id(session)
        session.add(
            AuditEvent(
                actor_subject=principal.subject,
                action="pms_oauth_authorize_started",
                resource_type="property",
                resource_id=property_id,
            )
        )
        session.commit()

    settings = get_settings()
    public_base = str(request.app.state.public_base_url).rstrip("/")
    if provider == "apaleo":
        state = sign_apaleo_state(
            org_id=org_id,
            property_id=property_id,
            subject=principal.subject,
        )
        params = urlencode(
            {
                "client_id": settings.apaleo_client_id,
                "redirect_uri": apaleo_redirect_uri(settings, public_base_url=public_base),
                "response_type": "code",
                "scope": "offline_access openid profile accounting.read reservations.read setup.read",
                "state": state,
            }
        )
        return AuthorizeUrlResponse(url=f"{settings.apaleo_authorize_url}?{params}")

    state = sign_cloudbeds_state(
        org_id=org_id,
        property_id=property_id,
        subject=principal.subject,
    )
    params = urlencode(
        {
            "client_id": settings.cloudbeds_client_id,
            "redirect_uri": cloudbeds_redirect_uri(settings, public_base_url=public_base),
            "response_type": "code",
            "state": state,
        }
    )
    return AuthorizeUrlResponse(url=f"{settings.cloudbeds_authorize_url}?{params}")


@router.delete("/properties/{property_id}/pms-connection")
def delete_property_pms_connection(
    property_id: str,
    request: Request,
    principal: Principal = Depends(require_pms_admin),
) -> DisconnectPmsResponse:
    with _session(request) as session:
        scope = resolve_scope(principal, session)
        _require_readable_property(session, scope, property_id)
        session.execute(
            delete(PmsConnection).where(PmsConnection.property_id == property_id)
        )
        session.add(
            AuditEvent(
                actor_subject=principal.subject,
                action="pms_connection_deleted",
                resource_type="property",
                resource_id=property_id,
            )
        )
        session.commit()
    return DisconnectPmsResponse(disconnected=True, property_id=property_id)


@router.post("/properties/{property_id}/pms-connection/sync")
def sync_property_pms_connection(
    property_id: str,
    request: Request,
    body: SyncPmsBody | None = None,
    principal: Principal = Depends(require_pms_syncer),
) -> PmsSyncResultModel:
    with _session(request) as session:
        scope = resolve_scope(principal, session)
        _require_readable_property(session, scope, property_id)
        _require_onboardable_property(session, principal, property_id)
        prop = session.get(Property, property_id)
        if prop is None:
            raise HTTPException(status_code=404, detail="property not found")
        conn = session.scalar(
            select(PmsConnection).where(PmsConnection.property_id == property_id)
        )
        if conn is None or not conn.access_token:
            raise HTTPException(
                status_code=404,
                detail="no PMS API connection configured for this property",
            )
        prop_tz = prop.timezone or "America/Los_Angeles"
        provider_name = conn.provider
        access_token = conn.access_token
        refresh_token = conn.refresh_token
        token_expires_at = conn.token_expires_at
        external_property_id = conn.external_property_id
        api_base_url = conn.api_base_url

    if body is not None and body.business_date is not None:
        target_date = body.business_date
    else:
        target_date = datetime.now(ZoneInfo(prop_tz)).date() - timedelta(days=1)

    provider = request.app.state.build_pms_provider(
        provider=provider_name,
        access_token=access_token,
        refresh_token=refresh_token,
        token_expires_at=token_expires_at,
        external_property_id=external_property_id,
        api_base_url=api_base_url,
    )

    # Perform outbound HTTP outside any DB transaction.
    try:
        payload = provider.fetch_night_audit(property_id, target_date)
    except PmsError as exc:
        scrubbed = scrub_error_text(str(exc), access_token, refresh_token)
        with _session(request) as session:
            conn_err = session.scalar(
                select(PmsConnection).where(PmsConnection.property_id == property_id)
            )
            if conn_err is not None:
                conn_err.last_synced_at = datetime.now(UTC)
                conn_err.last_sync_business_date = target_date
                conn_err.last_sync_status = "error"
                conn_err.last_sync_error = scrubbed
                session.commit()
        status_code = 422 if isinstance(exc, PmsAuthError) else 502
        raise HTTPException(status_code=status_code, detail=scrubbed) from exc

    with _session(request) as session:
        conn_live = session.scalar(
            select(PmsConnection).where(PmsConnection.property_id == property_id)
        )
        if conn_live is None:
            raise HTTPException(
                status_code=404,
                detail="PMS API connection was removed during sync",
            )
        result = ingest_pms_sync_payload(
            session,
            conn_live,
            payload,
            actor_subject=principal.subject,
        )
        session.commit()

    res_provider = _as_provider_literal(result.provider)
    return PmsSyncResultModel(
        property_id=result.property_id,
        provider=res_provider,
        business_date=result.business_date.isoformat(),
        batch_id=result.batch_id,
        financial_rows=result.financial_rows,
        statistic_rows=result.statistic_rows,
        promoted_facts=result.promoted_facts,
        mapping_exceptions=result.mapping_exceptions,
        journal_entry_id=result.journal_entry_id,
        retained_report_id=result.retained_report_id,
        idempotent_replay=result.idempotent_replay,
    )


# --------------------------------------------------- Public OAuth2 Callback


def _callback_error_redirect(public_base: str, detail: str) -> RedirectResponse:
    base = public_base.rstrip("/")
    qs = urlencode({"pms_error": detail[:_MAX_ERROR_DETAIL]})
    return RedirectResponse(url=f"{base}/property-config?{qs}", status_code=302)


@pms_callback_router.get("/pms/cloudbeds/callback")
def cloudbeds_oauth_callback(
    request: Request,
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
) -> RedirectResponse:
    """Complete the Cloudbeds OAuth2 grant and persist encrypted tokens.

    Mounted WITHOUT `operator_gates` in `server.py`; authorization comes
    exclusively from the domain-tagged `pms_cloudbeds:...` HMAC `state`.
    """
    public_base = str(request.app.state.public_base_url).rstrip("/")
    verified = verify_cloudbeds_state(state or "")
    if verified is None:
        return _callback_error_redirect(public_base, _BAD_STATE_DETAIL)
    org_id, property_id, subject = verified

    if error:
        return _callback_error_redirect(
            public_base,
            scrub_error_text(f"Cloudbeds declined authorization: {error}"),
        )
    if not code:
        return _callback_error_redirect(
            public_base, "Cloudbeds returned no authorization code"
        )

    try:
        tokens: PmsTokenUpdate = request.app.state.exchange_cloudbeds_code(code)
    except PmsError as exc:
        return _callback_error_redirect(
            public_base, scrub_error_text(f"Cloudbeds token exchange failed: {exc}")
        )

    provider = request.app.state.build_pms_provider(
        provider="cloudbeds",
        access_token=tokens.access_token,
        refresh_token=tokens.refresh_token,
        token_expires_at=tokens.token_expires_at,
        external_property_id=None,
        api_base_url=None,
    )
    try:
        info = provider.verify()
    except PmsError as exc:
        return _callback_error_redirect(
            public_base,
            scrub_error_text(
                f"Cloudbeds verification failed: {exc}",
                tokens.access_token,
                tokens.refresh_token,
            ),
        )

    now = datetime.now(UTC)
    org_factory = OrgBoundSessionFactory(request.app.state.db_session_factory, org_id)
    with org_factory() as session:
        prop = session.get(Property, property_id)
        if prop is None:
            return _callback_error_redirect(public_base, "property not found")
        conn = session.scalar(
            select(PmsConnection).where(PmsConnection.property_id == property_id)
        )
        if conn is None:
            conn = PmsConnection(
                property_id=property_id,
                provider="cloudbeds",
                external_property_id=info.external_property_id,
                access_token=tokens.access_token,
                refresh_token=tokens.refresh_token,
                token_expires_at=tokens.token_expires_at,
                api_base_url=None,
                connected_at=now,
                connected_by=subject[:64],
            )
            session.add(conn)
        else:
            conn.provider = "cloudbeds"
            conn.external_property_id = info.external_property_id
            conn.access_token = tokens.access_token
            conn.refresh_token = tokens.refresh_token
            conn.token_expires_at = tokens.token_expires_at
            conn.api_base_url = None
            conn.last_sync_error = None
            conn.connected_at = now
            conn.connected_by = subject[:64]
        session.add(
            AuditEvent(
                actor_subject=subject,
                action="pms_connection_saved",
                resource_type="property",
                resource_id=property_id,
            )
        )
        session.commit()

    qs = urlencode({"pms_connected": "cloudbeds", "property": property_id})
    return RedirectResponse(url=f"{public_base}/property-config?{qs}", status_code=302)


@pms_callback_router.get("/pms/apaleo/callback")
def apaleo_oauth_callback(
    request: Request,
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
) -> RedirectResponse:
    """Complete the Apaleo OAuth2 grant and persist encrypted tokens.

    Mounted WITHOUT `operator_gates` in `server.py`; authorization comes
    exclusively from the domain-tagged `pms_apaleo:...` HMAC `state`.
    """
    public_base = str(request.app.state.public_base_url).rstrip("/")
    verified = verify_apaleo_state(state or "")
    if verified is None:
        return _callback_error_redirect(public_base, _BAD_STATE_DETAIL)
    org_id, property_id, subject = verified

    if error:
        return _callback_error_redirect(
            public_base,
            scrub_error_text(f"Apaleo declined authorization: {error}"),
        )
    if not code:
        return _callback_error_redirect(
            public_base, "Apaleo returned no authorization code"
        )

    try:
        tokens: PmsTokenUpdate = request.app.state.exchange_apaleo_code(code)
    except PmsError as exc:
        return _callback_error_redirect(
            public_base, scrub_error_text(f"Apaleo token exchange failed: {exc}")
        )

    provider = request.app.state.build_pms_provider(
        provider="apaleo",
        access_token=tokens.access_token,
        refresh_token=tokens.refresh_token,
        token_expires_at=tokens.token_expires_at,
        external_property_id=None,
        api_base_url=None,
    )
    try:
        info = provider.verify()
    except PmsError as exc:
        return _callback_error_redirect(
            public_base,
            scrub_error_text(
                f"Apaleo verification failed: {exc}",
                tokens.access_token,
                tokens.refresh_token,
            ),
        )

    now = datetime.now(UTC)
    org_factory = OrgBoundSessionFactory(request.app.state.db_session_factory, org_id)
    with org_factory() as session:
        prop = session.get(Property, property_id)
        if prop is None:
            return _callback_error_redirect(public_base, "property not found")
        conn = session.scalar(
            select(PmsConnection).where(PmsConnection.property_id == property_id)
        )
        if conn is None:
            conn = PmsConnection(
                property_id=property_id,
                provider="apaleo",
                external_property_id=info.external_property_id,
                access_token=tokens.access_token,
                refresh_token=tokens.refresh_token,
                token_expires_at=tokens.token_expires_at,
                api_base_url=None,
                connected_at=now,
                connected_by=subject[:64],
            )
            session.add(conn)
        else:
            conn.provider = "apaleo"
            conn.external_property_id = info.external_property_id
            conn.access_token = tokens.access_token
            conn.refresh_token = tokens.refresh_token
            conn.token_expires_at = tokens.token_expires_at
            conn.api_base_url = None
            conn.last_sync_error = None
            conn.connected_at = now
            conn.connected_by = subject[:64]
        session.add(
            AuditEvent(
                actor_subject=subject,
                action="pms_connection_saved",
                resource_type="property",
                resource_id=property_id,
            )
        )
        session.commit()

    qs = urlencode({"pms_connected": "apaleo", "property": property_id})
    return RedirectResponse(url=f"{public_base}/property-config?{qs}", status_code=302)
