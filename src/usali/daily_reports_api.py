"""The /api/daily-reports surface (OH-24): searchable redacted report repository
and append-only compliance sign-off / flag workflow.

Authorization:
- Reads (`GET /days`, `GET /`, `GET /{report_id}`): any operator with read
  scope to the property (`require_operator` + `_require_readable_property`).
- Sign-off / flag (`POST /{report_id}/review`, `POST /sign-off-day`):
  `org_admin | property_gm | accountant` + `_require_readable_property`
  (so a property GM is confined to assigned properties, while department
  managers and payroll admins stay read-only).
"""

from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from usali import daily_reports
from usali.auth import (
    ACCOUNTANT,
    ORG_ADMIN,
    PROPERTY_GM,
    Principal,
    request_session_factory,
    require_grants,
    require_operator,
)
from usali.models import NightAuditReport, Property
from usali.workforce import _require_readable_property, resolve_scope

router = APIRouter(prefix="/api/daily-reports")

require_reviewer = require_grants(ORG_ADMIN, PROPERTY_GM, ACCOUNTANT)


def _session(request: Request) -> Session:
    return request_session_factory(request)()


def _get_property(session: Session, property_id: str) -> Property:
    prop = session.get(Property, property_id)
    if prop is None:
        raise HTTPException(status_code=403, detail="property out of scope")
    return prop


class ReviewBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["approved", "flagged"]
    note: str | None = Field(default=None, max_length=500)


class SignOffDayBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    property_id: str = Field(min_length=1, max_length=50)
    business_date: date
    note: str | None = Field(default=None, max_length=500)


@router.get("/days")
def get_report_days(
    request: Request,
    property_id: str = Query(min_length=1, max_length=50),
    from_date: date | None = Query(default=None),
    to_date: date | None = Query(default=None),
    principal: Principal = Depends(require_operator),
) -> dict[str, object]:
    if from_date is not None and to_date is not None and from_date > to_date:
        raise HTTPException(status_code=422, detail="from_date must be on or before to_date")
    with _session(request) as session:
        _require_readable_property(session, resolve_scope(principal, session), property_id)
        prop = _get_property(session, property_id)
        days = daily_reports.list_report_days(
            session,
            property_id=prop.property_id,
            pms_source=prop.pms_source,
            from_date=from_date,
            to_date=to_date,
        )
        return {
            "property_id": prop.property_id,
            "pms_source": prop.pms_source,
            "days": days,
        }


@router.get("")
def list_daily_reports(
    request: Request,
    property_id: str = Query(min_length=1, max_length=50),
    from_date: date | None = Query(default=None),
    to_date: date | None = Query(default=None),
    report_type: str | None = Query(default=None, max_length=40),
    review_status: str | None = Query(default=None, max_length=20),
    q: str | None = Query(default=None, max_length=200),
    include_superseded: bool = Query(default=False),
    principal: Principal = Depends(require_operator),
) -> dict[str, object]:
    if from_date is not None and to_date is not None and from_date > to_date:
        raise HTTPException(status_code=422, detail="from_date must be on or before to_date")
    if review_status is not None and review_status not in daily_reports.VALID_REVIEW_FILTERS:
        raise HTTPException(
            status_code=422,
            detail="review_status must be one of: unreviewed, approved, flagged",
        )
    with _session(request) as session:
        _require_readable_property(session, resolve_scope(principal, session), property_id)
        reports = daily_reports.list_reports(
            session,
            property_id=property_id,
            from_date=from_date,
            to_date=to_date,
            report_type=report_type,
            review_status=review_status,
            q=q,
            include_superseded=include_superseded,
        )
        return {
            "property_id": property_id,
            "reports": reports,
        }


@router.get("/{report_id}")
def get_daily_report(
    report_id: int,
    request: Request,
    principal: Principal = Depends(require_operator),
) -> dict[str, object]:
    with _session(request) as session:
        report = session.get(NightAuditReport, report_id)
        if report is None:
            raise HTTPException(status_code=404, detail="report not found")
        _require_readable_property(session, resolve_scope(principal, session), report.property_id)
        detail = daily_reports.get_report_detail(session, report_id=report.report_id)
        if detail is None:
            raise HTTPException(status_code=404, detail="report not found")
        return detail


@router.post("/{report_id}/review", status_code=201)
def post_report_review(
    report_id: int,
    body: ReviewBody,
    request: Request,
    principal: Principal = Depends(require_reviewer),
) -> dict[str, object]:
    with _session(request) as session:
        report = session.get(NightAuditReport, report_id)
        if report is None:
            raise HTTPException(status_code=404, detail="report not found")
        _require_readable_property(session, resolve_scope(principal, session), report.property_id)
        try:
            daily_reports.review_report(
                session,
                report=report,
                status=body.status,
                note=body.note,
                actor_subject=principal.subject,
                actor_username=principal.username,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        session.commit()
        detail = daily_reports.get_report_detail(session, report_id=report.report_id)
        if detail is None:
            raise HTTPException(status_code=404, detail="report not found")
        return detail


@router.post("/sign-off-day", status_code=201)
def post_sign_off_day(
    body: SignOffDayBody,
    request: Request,
    principal: Principal = Depends(require_reviewer),
) -> dict[str, object]:
    with _session(request) as session:
        _require_readable_property(session, resolve_scope(principal, session), body.property_id)
        try:
            result = daily_reports.sign_off_day(
                session,
                property_id=body.property_id,
                business_date=body.business_date,
                note=body.note,
                actor_subject=principal.subject,
                actor_username=principal.username,
            )
        except LookupError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        session.commit()
        return result
