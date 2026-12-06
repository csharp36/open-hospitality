"""Portfolio roll-up API (OH-11): `GET /api/portfolio/rollup`."""

from collections.abc import Iterator
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from usali import portfolio
from usali.auth import Principal, request_session_factory, require_operator
from usali.models import Property
from usali.workforce import resolve_scope

router = APIRouter(prefix="/api/portfolio", tags=["portfolio"])


def _get_session(request: Request) -> Iterator[Session]:
    with request_session_factory(request)() as session:
        yield session


SessionDep = Annotated[Session, Depends(_get_session)]


@router.get("/rollup")
def get_portfolio_rollup(
    session: SessionDep,
    principal: Principal = Depends(require_operator),
    from_: Annotated[date | None, Query(alias="from")] = None,
    to: Annotated[date | None, Query(alias="to")] = None,
    period: Annotated[str | None, Query()] = None,
    properties: Annotated[str | None, Query()] = None,
) -> dict[str, object]:
    """Consolidated USALI operating statement and rooms-weighted KPIs across
    in-scope properties, with explicit fiscal-calendar mismatch handling."""
    scope = resolve_scope(principal, session)
    all_props = session.scalars(select(Property.property_id)).all()
    allowed = [pid for pid in all_props if scope.allows_property(pid)]

    requested = (
        [p.strip() for p in properties.split(",") if p.strip()]
        if properties is not None and properties.strip()
        else None
    )

    try:
        return portfolio.portfolio_rollup(
            session,
            allowed_property_ids=allowed,
            requested_property_ids=requested,
            from_date=from_,
            to_date=to,
            period=period,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
