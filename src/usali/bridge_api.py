"""GOP-to-net-income bridge & debt schedule API (OH-10)."""

from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from usali import bridge
from usali.auth import Principal, request_session_factory, require_grants, require_operator
from usali.models import PropertyDebtTranche
from usali.workforce import resolve_scope

router = APIRouter(prefix="/api/bridge", tags=["bridge"])


def _get_session(request: Request) -> Iterator[Session]:
    with request_session_factory(request)() as session:
        yield session


SessionDep = Annotated[Session, Depends(_get_session)]
_require_bridge_editor = require_grants("org_admin", "property_gm", "accountant")
_require_debt_editor = require_grants("org_admin", "accountant")


def _check_scope(principal: Principal, session: Session, property_id: str) -> None:
    if not resolve_scope(principal, session).allows_property(property_id):
        raise HTTPException(status_code=403, detail="property out of scope")


class BridgeConfigBody(BaseModel):
    property_id: str
    base_mgmt_fee_pct: Decimal = Decimal("0")
    incentive_mgmt_fee_pct: Decimal = Decimal("0")
    ffe_reserve_pct: Decimal = Decimal("0.04")
    monthly_property_tax: Decimal = Decimal("0")
    monthly_insurance: Decimal = Decimal("0")
    monthly_rent_fixed: Decimal = Decimal("0")
    monthly_depreciation: Decimal = Decimal("0")
    min_dscr_covenant: Decimal | None = None


class DebtTrancheCreateBody(BaseModel):
    property_id: str
    lender_name: str
    tranche_name: str
    original_principal: Decimal
    current_balance: Decimal
    annual_interest_rate: Decimal
    monthly_principal: Decimal
    monthly_interest: Decimal
    start_date: date
    maturity_date: date
    notes: str | None = None


@router.get("")
def get_bridge(
    session: SessionDep,
    property_id: Annotated[str, Query()],
    from_date: Annotated[date, Query()],
    to_date: Annotated[date, Query()],
    principal: Principal = Depends(require_operator),
) -> dict[str, object]:
    _check_scope(principal, session, property_id)
    try:
        return bridge.compute_gop_bridge(
            session, property_id=property_id, from_date=from_date, to_date=to_date
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except bridge.BridgeValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


@router.put("/config")
def put_bridge_config(
    session: SessionDep,
    body: BridgeConfigBody,
    principal: Principal = Depends(_require_bridge_editor),
) -> dict[str, object]:
    _check_scope(principal, session, body.property_id)
    try:
        cfg = bridge.upsert_bridge_config(
            session,
            property_id=body.property_id,
            base_mgmt_fee_pct=body.base_mgmt_fee_pct,
            incentive_mgmt_fee_pct=body.incentive_mgmt_fee_pct,
            ffe_reserve_pct=body.ffe_reserve_pct,
            monthly_property_tax=body.monthly_property_tax,
            monthly_insurance=body.monthly_insurance,
            monthly_rent_fixed=body.monthly_rent_fixed,
            monthly_depreciation=body.monthly_depreciation,
            min_dscr_covenant=body.min_dscr_covenant,
            actor_subject=principal.subject,
            actor_username=principal.username or principal.subject,
        )
        session.commit()
        return bridge.serialize_config(cfg, body.property_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except bridge.BridgeValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


@router.post("/debt", status_code=201)
def post_debt_tranche(
    session: SessionDep,
    body: DebtTrancheCreateBody,
    principal: Principal = Depends(_require_debt_editor),
) -> dict[str, object]:
    _check_scope(principal, session, body.property_id)
    try:
        tranche = bridge.create_debt_tranche(
            session,
            property_id=body.property_id,
            lender_name=body.lender_name,
            tranche_name=body.tranche_name,
            original_principal=body.original_principal,
            current_balance=body.current_balance,
            annual_interest_rate=body.annual_interest_rate,
            monthly_principal=body.monthly_principal,
            monthly_interest=body.monthly_interest,
            start_date=body.start_date,
            maturity_date=body.maturity_date,
            notes=body.notes,
            actor_subject=principal.subject,
            actor_username=principal.username or principal.subject,
        )
        session.commit()
        return bridge.serialize_tranche(tranche)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except bridge.BridgeValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


@router.delete("/debt/{tranche_id}")
def delete_debt_tranche(
    session: SessionDep,
    tranche_id: int,
    principal: Principal = Depends(_require_debt_editor),
) -> dict[str, object]:
    tranche = session.get(PropertyDebtTranche, tranche_id)
    if tranche is None:
        raise HTTPException(status_code=404, detail="debt tranche not found")
    _check_scope(principal, session, tranche.property_id)
    updated = bridge.deactivate_debt_tranche(
        session, tranche=tranche, actor_subject=principal.subject
    )
    session.commit()
    return bridge.serialize_tranche(updated)
