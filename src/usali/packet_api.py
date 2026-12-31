"""The /api/reports/packet endpoint (OH-14): configurable reporting packet export
in JSON, Excel (.xlsx), PDF (.pdf), and Word (.docx) formats.

Authorization: `require_operator` + `_require_readable_property`. Any operator
authorized to read a property's financial/operational reports may export a
reporting packet for it. Every export emits `AuditEvent(action="reporting_packet_exported")`.
"""

from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from usali import packet, packet_render, reconciliation_pack, reconciliation_render
from usali.auth import Principal, request_session_factory, require_operator
from usali.intake import safe_component
from usali.models import AuditEvent
from usali.workforce import _require_readable_property, resolve_scope

router = APIRouter(prefix="/api/reports")

_MEDIA_TYPES: dict[str, str] = {
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


def _session(request: Request) -> Session:
    return request_session_factory(request)()


@router.get("/packet")
def export_reporting_packet(
    request: Request,
    property_id: str = Query(min_length=1, max_length=50),
    from_date: date = Query(),
    to_date: date = Query(),
    format: str = Query(default="json", max_length=10),
    sections: str | None = Query(
        default=None,
        description="Comma-separated subset of: executive_summary,operating_statement,statistics,variance,ar_ap,open_items",
    ),
    principal: Principal = Depends(require_operator),
) -> Response:
    fmt = format.strip().lower()
    if fmt not in packet.PACKET_FORMATS:
        raise HTTPException(
            status_code=422,
            detail=f"unsupported format {format!r}; expected one of: {', '.join(packet.PACKET_FORMATS)}",
        )
    section_list = [s for s in sections.split(",") if s.strip()] if sections is not None else None
    try:
        chosen = packet.validate_sections(section_list)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if from_date > to_date:
        raise HTTPException(status_code=422, detail="from_date must be on or before to_date")

    with _session(request) as session:
        _require_readable_property(session, resolve_scope(principal, session), property_id)
        try:
            payload = packet.build_packet(
                session,
                property_id=property_id,
                from_date=from_date,
                to_date=to_date,
                sections=chosen,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        session.add(
            AuditEvent(
                actor_subject=principal.subject,
                action="reporting_packet_exported",
                resource_type="property",
                resource_id=property_id,
            )
        )
        session.commit()

    if fmt == "json":
        return JSONResponse(content=payload)

    if fmt == "xlsx":
        blob = packet_render.render_xlsx(payload)
    elif fmt == "pdf":
        blob = packet_render.render_pdf(payload)
    else:
        blob = packet_render.render_docx(payload)

    safe_prop = safe_component(property_id)
    filename = f"reporting-packet-{safe_prop}-{from_date.isoformat()}-{to_date.isoformat()}.{fmt}"
    return Response(
        content=blob,
        media_type=_MEDIA_TYPES[fmt],
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/reconciliation-pack")
def export_reconciliation_pack(
    request: Request,
    property_id: str = Query(min_length=1, max_length=50),
    from_date: date = Query(),
    to_date: date = Query(),
    format: Literal["json", "xlsx"] = Query(default="json"),
    stale_days: int = Query(default=5, ge=1, le=90),
    principal: Principal = Depends(require_operator),
) -> Response:
    if from_date > to_date:
        raise HTTPException(status_code=422, detail="from_date must be on or before to_date")
    if (to_date - from_date).days > 366:
        raise HTTPException(status_code=422, detail="date range cannot exceed 366 days")

    with _session(request) as session:
        _require_readable_property(session, resolve_scope(principal, session), property_id)
        try:
            payload = reconciliation_pack.build_reconciliation_pack(
                session,
                property_id=property_id,
                from_date=from_date,
                to_date=to_date,
                stale_days=stale_days,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        session.add(
            AuditEvent(
                actor_subject=principal.subject[:64],
                action="reconciliation_pack_exported",
                resource_type="property",
                resource_id=property_id[:64],
            )
        )
        session.commit()

    if format == "json":
        return JSONResponse(content=payload)

    xlsx_bytes = reconciliation_render.render_reconciliation_xlsx(payload)
    safe_prop = safe_component(property_id)
    filename = f"reconciliation_pack_{safe_prop}_{from_date.isoformat()}_{to_date.isoformat()}.xlsx"
    return Response(
        content=xlsx_bytes,
        media_type=_MEDIA_TYPES["xlsx"],
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
