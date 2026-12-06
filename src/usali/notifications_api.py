"""Notification delivery API (OH-26)."""

from collections.abc import Iterator
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from usali import notifications
from usali.auth import Principal, request_session_factory, require_grants, require_operator
from usali.models import NotificationRoute
from usali.workforce import resolve_scope

router = APIRouter(prefix="/api/notifications", tags=["notifications"])


def _get_session(request: Request) -> Iterator[Session]:
    with request_session_factory(request)() as session:
        yield session


SessionDep = Annotated[Session, Depends(_get_session)]
_require_notifier = require_grants("org_admin", "property_gm")


def _check_scope(principal: Principal, session: Session, property_id: str | None) -> None:
    if property_id is not None and not resolve_scope(principal, session).allows_property(property_id):
        raise HTTPException(status_code=403, detail="property out of scope")


class RouteCreateBody(BaseModel):
    property_id: str | None = None
    channel: str
    event_type: str
    recipient: str
    recipient_name: str | None = None


class DigestDispatchBody(BaseModel):
    property_id: str
    business_date: date


class TestDispatchBody(BaseModel):
    property_id: str | None = None
    event_type: str = "daily_digest"
    subject: str = "Open Hospitality — Test Notification"
    body: str = "Notification route verification test."


@router.get("/routes")
def get_routes(
    session: SessionDep,
    property_id: Annotated[str | None, Query()] = None,
    include_inactive: Annotated[bool, Query()] = False,
    principal: Principal = Depends(require_operator),
) -> list[dict[str, object]]:
    _check_scope(principal, session, property_id)
    scope = resolve_scope(principal, session)
    rows = notifications.list_routes(
        session, property_id=property_id, include_inactive=include_inactive
    )
    return [
        notifications.serialize_route(r)
        for r in rows
        if r.property_id is None or scope.allows_property(r.property_id)
    ]


@router.post("/routes", status_code=201)
def post_route(
    session: SessionDep,
    body: RouteCreateBody,
    principal: Principal = Depends(_require_notifier),
) -> dict[str, object]:
    _check_scope(principal, session, body.property_id)
    try:
        route = notifications.create_route(
            session,
            property_id=body.property_id,
            channel=body.channel,
            event_type=body.event_type,
            recipient=body.recipient,
            recipient_name=body.recipient_name,
            actor_subject=principal.subject,
            actor_username=principal.username or principal.subject,
        )
        session.commit()
        return notifications.serialize_route(route)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except notifications.NotificationValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


@router.delete("/routes/{route_id}")
def delete_route(
    session: SessionDep,
    route_id: int,
    principal: Principal = Depends(_require_notifier),
) -> dict[str, object]:
    route = session.get(NotificationRoute, route_id)
    if route is None:
        raise HTTPException(status_code=404, detail="notification route not found")
    _check_scope(principal, session, route.property_id)
    updated = notifications.deactivate_route(
        session, route=route, actor_subject=principal.subject
    )
    session.commit()
    return notifications.serialize_route(updated)


@router.get("/deliveries")
def get_deliveries(
    session: SessionDep,
    property_id: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    principal: Principal = Depends(require_operator),
) -> list[dict[str, object]]:
    _check_scope(principal, session, property_id)
    scope = resolve_scope(principal, session)
    rows = notifications.list_deliveries(session, property_id=property_id, limit=limit)
    return [
        notifications.serialize_delivery(d)
        for d in rows
        if d.property_id is None or scope.allows_property(d.property_id)
    ]


@router.post("/dispatch/digest")
def post_dispatch_digest(
    session: SessionDep,
    body: DigestDispatchBody,
    principal: Principal = Depends(_require_notifier),
) -> dict[str, object]:
    _check_scope(principal, session, body.property_id)
    try:
        logs = notifications.send_daily_digest(
            session,
            property_id=body.property_id,
            business_date=body.business_date,
            triggered_by=principal.username or principal.subject,
            actor_subject=principal.subject,
        )
        session.commit()
        return {
            "dispatched_count": len(logs),
            "deliveries": [notifications.serialize_delivery(d) for d in logs],
        }
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None


@router.post("/dispatch/test")
def post_dispatch_test(
    session: SessionDep,
    body: TestDispatchBody,
    principal: Principal = Depends(_require_notifier),
) -> dict[str, object]:
    _check_scope(principal, session, body.property_id)
    try:
        logs = notifications.dispatch_event(
            session,
            property_id=body.property_id,
            event_type=body.event_type,
            subject=body.subject,
            body=body.body,
            disclosure_redacted=False,
            triggered_by=principal.username or principal.subject,
            actor_subject=principal.subject,
        )
        session.commit()
        return {
            "dispatched_count": len(logs),
            "deliveries": [notifications.serialize_delivery(d) for d in logs],
        }
    except notifications.NotificationValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
