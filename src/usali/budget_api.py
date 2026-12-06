"""The /api/budgets surface (OH-8): CSV/XLSX budget import, versioned baseline
lifecycle, draft cell editing, and Actual vs. Budget variance reporting.

Authorization:
- Reads (`GET /`, `GET /template`, `GET /variance`, `GET /{version_id}`):
  `require_operator` + `_require_readable_property`.
- Writes (`POST /import`, `PUT /{version_id}/lines`, `POST /{version_id}/clone`,
  `POST /{version_id}/activate`, `POST /{version_id}/archive`):
  `org_admin | accountant | property_gm` + `_require_readable_property`
  (GMs confined to assigned properties; department_manager / payroll_admin
  stay read-only).
"""

from decimal import Decimal

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from usali import budget, fiscal
from usali.auth import (
    ACCOUNTANT,
    ORG_ADMIN,
    PROPERTY_GM,
    Principal,
    request_session_factory,
    require_grants,
    require_operator,
)
from usali.intake import safe_component
from usali.models import BudgetVersion
from usali.workforce import _require_readable_property, resolve_scope

router = APIRouter(prefix="/api/budgets")

require_budget_writer = require_grants(ORG_ADMIN, ACCOUNTANT, PROPERTY_GM)

_MAX_BUDGET_BYTES = 5 * 1024 * 1024


def _session(request: Request) -> Session:
    return request_session_factory(request)()


class BudgetCellBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    line_kind: str = Field(min_length=1, max_length=20)
    line_code: str = Field(min_length=1, max_length=80)
    period_num: int = Field(ge=1, le=12)
    amount: Decimal


class UpdateDraftLinesBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cells: list[BudgetCellBody] = Field(min_length=1, max_length=5000)


class CloneVersionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)
    notes: str | None = Field(default=None, max_length=500)


@router.get("/template")
def download_budget_template(
    request: Request,
    property_id: str = Query(min_length=1, max_length=50),
    principal: Principal = Depends(require_operator),
) -> Response:
    with _session(request) as session:
        _require_readable_property(session, resolve_scope(principal, session), property_id)
        csv_body = budget.generate_template_csv(session, property_id=property_id)
        safe_prop = safe_component(property_id)
        return Response(
            content=csv_body,
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="budget-template-{safe_prop}.csv"'
            },
        )


@router.get("/variance")
def get_budget_variance(
    request: Request,
    property_id: str = Query(min_length=1, max_length=50),
    fiscal_year: int = Query(ge=2000, le=2100),
    from_period: int = Query(default=1, ge=1, le=12),
    to_period: int = Query(default=12, ge=1, le=12),
    budget_version_id: int | None = Query(default=None),
    principal: Principal = Depends(require_operator),
) -> dict[str, object]:
    with _session(request) as session:
        _require_readable_property(session, resolve_scope(principal, session), property_id)
        try:
            return budget.compute_variance_report(
                session,
                property_id=property_id,
                fiscal_year=fiscal_year,
                from_period=from_period,
                to_period=to_period,
                budget_version_id=budget_version_id,
            )
        except fiscal.FiscalCalendarNotConfigured as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except budget.BudgetValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("")
def list_budgets(
    request: Request,
    property_id: str = Query(min_length=1, max_length=50),
    fiscal_year: int | None = Query(default=None, ge=2000, le=2100),
    principal: Principal = Depends(require_operator),
) -> dict[str, object]:
    with _session(request) as session:
        _require_readable_property(session, resolve_scope(principal, session), property_id)
        versions = budget.list_budget_versions(
            session, property_id=property_id, fiscal_year=fiscal_year
        )
        return {"property_id": property_id, "versions": versions}


@router.post("/import", status_code=201)
async def import_budget_file(
    request: Request,
    file: UploadFile,
    property_id: str = Form(min_length=1, max_length=50),
    fiscal_year: int = Form(ge=2000, le=2100),
    name: str = Form(min_length=1, max_length=120),
    notes: str | None = Form(default=None),
    set_as_baseline: bool = Form(default=False),
    principal: Principal = Depends(require_budget_writer),
) -> dict[str, object]:
    filename = file.filename or "budget.csv"
    if filename in {".", ".."} or "/" in filename or "\\" in filename or "\x00" in filename:
        raise HTTPException(status_code=422, detail="unsafe upload filename")
    payload = await file.read(_MAX_BUDGET_BYTES + 1)
    if len(payload) > _MAX_BUDGET_BYTES:
        raise HTTPException(status_code=413, detail="budget file exceeds 5 MB limit")

    with _session(request) as session:
        _require_readable_property(session, resolve_scope(principal, session), property_id)
        try:
            version = budget.import_budget(
                session,
                property_id=property_id,
                fiscal_year=fiscal_year,
                name=name,
                data=payload,
                filename=filename,
                notes=notes,
                set_as_baseline=set_as_baseline,
                actor_subject=principal.subject,
                actor_username=principal.username,
            )
        except budget.BudgetValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except budget.BudgetConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        session.commit()
        return budget.get_version_detail(session, version=version)


@router.get("/{version_id}")
def get_budget_version(
    version_id: int,
    request: Request,
    principal: Principal = Depends(require_operator),
) -> dict[str, object]:
    with _session(request) as session:
        version = session.get(BudgetVersion, version_id)
        if version is None:
            raise HTTPException(status_code=404, detail="budget version not found")
        _require_readable_property(session, resolve_scope(principal, session), version.property_id)
        return budget.get_version_detail(session, version=version)


@router.put("/{version_id}/lines")
def update_draft_lines(
    version_id: int,
    body: UpdateDraftLinesBody,
    request: Request,
    principal: Principal = Depends(require_budget_writer),
) -> dict[str, object]:
    with _session(request) as session:
        version = session.get(BudgetVersion, version_id)
        if version is None:
            raise HTTPException(status_code=404, detail="budget version not found")
        _require_readable_property(session, resolve_scope(principal, session), version.property_id)
        try:
            budget.upsert_draft_lines(
                session,
                version=version,
                cells=[
                    budget.ParsedBudgetCell(
                        line_kind=c.line_kind,
                        line_code=c.line_code,
                        period_num=c.period_num,
                        amount=c.amount,
                    )
                    for c in body.cells
                ],
                actor_subject=principal.subject,
            )
        except budget.BudgetConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except budget.BudgetValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        session.commit()
        return budget.get_version_detail(session, version=version)


@router.post("/{version_id}/clone", status_code=201)
def clone_budget(
    version_id: int,
    body: CloneVersionBody,
    request: Request,
    principal: Principal = Depends(require_budget_writer),
) -> dict[str, object]:
    with _session(request) as session:
        version = session.get(BudgetVersion, version_id)
        if version is None:
            raise HTTPException(status_code=404, detail="budget version not found")
        _require_readable_property(session, resolve_scope(principal, session), version.property_id)
        try:
            cloned = budget.clone_budget_version(
                session,
                source=version,
                new_name=body.name,
                notes=body.notes,
                actor_subject=principal.subject,
                actor_username=principal.username,
            )
        except budget.BudgetValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except budget.BudgetConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        session.commit()
        return budget.get_version_detail(session, version=cloned)


@router.post("/{version_id}/activate")
def activate_budget(
    version_id: int,
    request: Request,
    principal: Principal = Depends(require_budget_writer),
) -> dict[str, object]:
    with _session(request) as session:
        version = session.get(BudgetVersion, version_id)
        if version is None:
            raise HTTPException(status_code=404, detail="budget version not found")
        _require_readable_property(session, resolve_scope(principal, session), version.property_id)
        try:
            budget.activate_budget_version(
                session, version=version, actor_subject=principal.subject
            )
        except budget.BudgetConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        session.commit()
        return budget.get_version_detail(session, version=version)


@router.post("/{version_id}/archive")
def archive_budget(
    version_id: int,
    request: Request,
    principal: Principal = Depends(require_budget_writer),
) -> dict[str, object]:
    with _session(request) as session:
        version = session.get(BudgetVersion, version_id)
        if version is None:
            raise HTTPException(status_code=404, detail="budget version not found")
        _require_readable_property(session, resolve_scope(principal, session), version.property_id)
        try:
            budget.archive_budget_version(
                session, version=version, actor_subject=principal.subject
            )
        except budget.BudgetConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        session.commit()
        return budget.get_version_detail(session, version=version)
