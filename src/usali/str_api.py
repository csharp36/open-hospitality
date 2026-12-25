"""STR / Weekly STAR Benchmarking API (`/api/benchmarks/str`, OH-13).

Mounted under `operator_gates` (`require_operator` + `require_active_org`).
- `GET /api/benchmarks/str?property=...&week_end=...` requires property view scope.
- `POST /api/benchmarks/str/upload?property=...` requires `ORG_ADMIN` or
  `PROPERTY_GM` with write authority on the target property, archives raw bytes
  into `InboxStore` + `InboxItem`, and records an `AuditEvent(action="str_upload")`.
  Support sessions are permanently blocked from mutations on `/api/benchmarks/*`
  by `auth._is_support_blocked_surface`.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile

from usali.adaptors.str_weekly_star import StrParseError, is_weekly_star_xlsx
from usali.auth import (
    ORG_ADMIN,
    PROPERTY_GM,
    Principal,
    request_session_factory,
    require_grants,
)
from usali.inbox_api import archive_inbox_item
from usali.inbox_store import InboxStore
from usali.intake import safe_component
from usali.models import AuditEvent
from usali.redaction import mask_pans
from usali.str_service import get_str_benchmarks_payload, ingest_weekly_star_bytes
from usali.workforce import _require_onboardable_property, require_property_access

router = APIRouter(prefix="/api/benchmarks/str", tags=["benchmarks"])

_MAX_UPLOAD_BYTES = 25 * 1024 * 1024
require_str_uploader = require_grants(ORG_ADMIN, PROPERTY_GM)


@router.get("")
def get_str_benchmarks(
    request: Request,
    property_id: Annotated[str, Query(alias="property")],
    week_end: date | None = Query(default=None),
    principal: Principal = Depends(require_property_access),
) -> dict[str, object]:
    """Return latest or selected Weekly STAR comp-set benchmarks (zero floats)."""
    _ = principal
    factory = request_session_factory(request)
    with factory() as session:
        return get_str_benchmarks_payload(
            session, property_id=property_id, week_end=week_end
        )


@router.post("/upload")
async def upload_str_weekly_star(
    request: Request,
    property_id: Annotated[str, Query(alias="property")],
    file: UploadFile = File(...),
    principal: Principal = Depends(require_str_uploader),
) -> dict[str, object]:
    """Upload a Weekly STAR `.xlsx` workbook for a property and archive to `/inbox`."""
    payload = await file.read(_MAX_UPLOAD_BYTES + 1)
    if len(payload) > _MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail="Uploaded file exceeds the 25 MB limit",
        )
    if not payload or not is_weekly_star_xlsx(payload):
        raise HTTPException(
            status_code=422,
            detail="File is not a valid STR Weekly STAR .xlsx workbook",
        )

    raw_name = file.filename or "weekly_star.xlsx"
    safe_name = safe_component(mask_pans(raw_name))[:255] or "weekly_star.xlsx"
    inbox_store: InboxStore | None = getattr(request.app.state, "inbox_store", None)

    factory = request_session_factory(request)
    with factory() as session:
        _require_onboardable_property(session, principal, property_id)
        try:
            result = ingest_weekly_star_bytes(
                session,
                payload,
                property_id=property_id,
                source_file=safe_name,
            )
        except StrParseError as exc:
            session.rollback()
            raise HTTPException(
                status_code=422,
                detail=f"Failed to parse STR Weekly STAR workbook: {exc}",
            ) from exc

        inbox_item = archive_inbox_item(
            session,
            inbox_store,
            property_id=property_id,
            channel="upload",
            filename=safe_name,
            data=payload,
            status="duplicate" if result.duplicate else "processed",
            detected_format="xlsx",
            declared_content_type=file.content_type,
            pms_source="STR",
            report_type="weekly_star",
            business_date=result.week_end,
            date_source="report_body",
        )
        session.add(
            AuditEvent(
                actor_subject=principal.subject[:64],
                action="str_upload",
                resource_type="str_report_run",
                resource_id=str(result.run_id),
            )
        )
        session.commit()
        return {
            "run_id": result.run_id,
            "property_id": result.property_id,
            "week_start": result.week_start.isoformat(),
            "week_end": result.week_end.isoformat(),
            "row_count": result.row_count,
            "duplicate": result.duplicate,
            "inbox_item_id": inbox_item.item_id,
        }
