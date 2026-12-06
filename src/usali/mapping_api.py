"""The /api/mappings surface (OH-20, ADR-013): effective USALI mappings,
per-org overrides, and explicit open-period re-apply.

Reads ride the router-level operator gates `create_app` mounts this router
with; mutations (PUT/DELETE override, POST reapply) narrow to `org_admin`
through `require_mapping_admin` — the `gl_api` precedent: changing transaction
code mappings changes the tenant's books.
"""

from datetime import date, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from usali import mapping_service
from usali.auth import ORG_ADMIN, Principal, request_session_factory, require_grants
from usali.models import AuditEvent

router = APIRouter(prefix="/api/mappings")

require_mapping_admin = require_grants(ORG_ADMIN)


def _session(request: Request) -> Session:
    return request_session_factory(request)()


def _audit(
    session: Session, principal: Principal, action: str, resource_id: str
) -> None:
    session.add(
        AuditEvent(
            actor_subject=principal.subject,
            action=action,
            resource_type="mapping_override",
            resource_id=resource_id[:100],
        )
    )


class BaseMappingModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    usali_schedule_id: int | None
    usali_major_category: str
    usali_sub_category: str
    usali_line_item: str
    gl_account_code: str | None
    confidence: str
    review_status: str
    notes: str | None


class EffectiveMappingModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pms_source: str
    pms_trx_code: str
    usali_edition: int
    usali_schedule_id: int | None
    usali_major_category: str
    usali_sub_category: str
    usali_line_item: str
    gl_account_code: str | None
    confidence: str
    review_status: str
    notes: str | None
    origin: mapping_service.MappingOrigin
    base: BaseMappingModel | None
    updated_at: datetime | None
    updated_by: str | None


class MappingListItemModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mapping: EffectiveMappingModel
    exception_count: int
    staged_count: int


class UnmappedCodeModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pms_trx_code: str
    sample_description: str | None
    exception_count: int
    staged_count: int
    staged_dates: list[date]
    total_raw_amount: str


class ScheduleOptionModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schedule_id: int
    name: str


class GlAccountOptionModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_code: str
    name: str
    account_type: str


class MappingEditorResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pms_source: str
    usali_edition: int
    entries: list[MappingListItemModel]
    unmapped: list[UnmappedCodeModel]
    schedules: list[ScheduleOptionModel]
    gl_accounts: list[GlAccountOptionModel]
    can_reapply: bool


class OverridePutBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    usali_schedule_id: int | None = None
    usali_major_category: str = Field(min_length=1, max_length=100)
    usali_sub_category: str = Field(min_length=1, max_length=100)
    usali_line_item: str = Field(min_length=1, max_length=100)
    gl_account_code: str | None = Field(default=None, max_length=50)
    review_status: str = "reviewed"
    notes: str | None = Field(default=None, max_length=500)


class DeleteOverrideResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reverted_to: EffectiveMappingModel | None


class ReapplyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pms_trx_code: str = Field(min_length=1, max_length=50)


class ReapplyResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pms_source: str
    pms_trx_code: str
    usali_edition: int
    reapplied_dates: list[date]
    skipped_closed_dates: list[date]
    facts_written: int
    exceptions_resolved: int
    gl_reposted: int


def _to_effective_model(m: mapping_service.EffectiveMapping) -> EffectiveMappingModel:
    return EffectiveMappingModel(
        pms_source=m.pms_source,
        pms_trx_code=m.pms_trx_code,
        usali_edition=m.usali_edition,
        usali_schedule_id=m.usali_schedule_id,
        usali_major_category=m.usali_major_category,
        usali_sub_category=m.usali_sub_category,
        usali_line_item=m.usali_line_item,
        gl_account_code=m.gl_account_code,
        confidence=m.confidence,
        review_status=m.review_status,
        notes=m.notes,
        origin=m.origin,
        base=(
            None
            if m.base is None
            else BaseMappingModel(
                usali_schedule_id=m.base.usali_schedule_id,
                usali_major_category=m.base.usali_major_category,
                usali_sub_category=m.base.usali_sub_category,
                usali_line_item=m.base.usali_line_item,
                gl_account_code=m.base.gl_account_code,
                confidence=m.base.confidence,
                review_status=m.base.review_status,
                notes=m.base.notes,
            )
        ),
        updated_at=m.updated_at,
        updated_by=m.updated_by,
    )


@router.get("")
def get_mappings(
    request: Request,
    source: str = Query(..., min_length=1),
    edition: int = Query(12),
) -> MappingEditorResponse:
    with _session(request) as session:
        try:
            payload = mapping_service.list_mappings_for_editor(
                session, source=source, edition=edition
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        return MappingEditorResponse(
            pms_source=payload.pms_source,
            usali_edition=payload.usali_edition,
            entries=[
                MappingListItemModel(
                    mapping=_to_effective_model(item.mapping),
                    exception_count=item.exception_count,
                    staged_count=item.staged_count,
                )
                for item in payload.entries
            ],
            unmapped=[
                UnmappedCodeModel(
                    pms_trx_code=u.pms_trx_code,
                    sample_description=u.sample_description,
                    exception_count=u.exception_count,
                    staged_count=u.staged_count,
                    staged_dates=u.staged_dates,
                    total_raw_amount=str(u.total_raw_amount),
                )
                for u in payload.unmapped
            ],
            schedules=[
                ScheduleOptionModel(schedule_id=s.schedule_id, name=s.name)
                for s in payload.schedules
            ],
            gl_accounts=[
                GlAccountOptionModel(
                    account_code=a.account_code,
                    name=a.name,
                    account_type=a.account_type,
                )
                for a in payload.gl_accounts
            ],
            can_reapply=payload.can_reapply,
        )


@router.put("/{source}/{edition}/overrides/{trx_code:path}")
def put_override(
    source: str,
    edition: int,
    trx_code: str,
    body: OverridePutBody,
    request: Request,
    principal: Principal = Depends(require_mapping_admin),
) -> EffectiveMappingModel:
    with _session(request) as session:
        try:
            eff = mapping_service.upsert_override(
                session,
                source=source,
                edition=edition,
                trx_code=trx_code,
                usali_schedule_id=body.usali_schedule_id,
                usali_major_category=body.usali_major_category,
                usali_sub_category=body.usali_sub_category,
                usali_line_item=body.usali_line_item,
                gl_account_code=body.gl_account_code,
                review_status=body.review_status,
                notes=body.notes,
                actor_subject=principal.subject,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        _audit(
            session,
            principal,
            "mapping_override_set",
            f"{eff.pms_source}:{eff.usali_edition}:{eff.pms_trx_code}",
        )
        session.commit()
        return _to_effective_model(eff)


@router.delete("/{source}/{edition}/overrides/{trx_code:path}")
def remove_override(
    source: str,
    edition: int,
    trx_code: str,
    request: Request,
    principal: Principal = Depends(require_mapping_admin),
) -> DeleteOverrideResponse:
    with _session(request) as session:
        try:
            reverted = mapping_service.delete_override(
                session, source=source, edition=edition, trx_code=trx_code
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        _audit(
            session,
            principal,
            "mapping_override_reset",
            f"{source.strip().upper()}:{edition}:{trx_code.strip()}",
        )
        session.commit()
        return DeleteOverrideResponse(
            reverted_to=None if reverted is None else _to_effective_model(reverted)
        )


@router.post("/{source}/{edition}/reapply")
def reapply_code(
    source: str,
    edition: int,
    body: ReapplyBody,
    request: Request,
    principal: Principal = Depends(require_mapping_admin),
) -> ReapplyResponse:
    with _session(request) as session:
        try:
            res = mapping_service.reapply_mapping(
                session,
                source=source,
                edition=edition,
                trx_code=body.pms_trx_code,
                actor=principal.subject,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        _audit(
            session,
            principal,
            "mapping_reapplied",
            f"{res.pms_source}:{res.usali_edition}:{res.pms_trx_code}",
        )
        session.commit()
        return ReapplyResponse(
            pms_source=res.pms_source,
            pms_trx_code=res.pms_trx_code,
            usali_edition=res.usali_edition,
            reapplied_dates=res.reapplied_dates,
            skipped_closed_dates=res.skipped_closed_dates,
            facts_written=res.facts_written,
            exceptions_resolved=res.exceptions_resolved,
            gl_reposted=res.gl_reposted,
        )
