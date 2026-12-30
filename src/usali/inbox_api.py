"""Admin Night-Audit Inbox API (`/api/inbox`) & archival helpers.

All routes are gated by `require_grants(ORG_ADMIN)` and execute inside the
request's org-bound FORCE-RLS session. Support sessions (`X-Support-Grant`) may
read list/detail/preview, while non-read-only `/api/inbox` routes are
permanently blocked in `auth._is_support_blocked_surface`.
"""

import hashlib
from datetime import UTC, date, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.orm import Session

from usali.adaptors.magic import sniff_format
from usali.adaptors.str_weekly_star import StrParseError, is_weekly_star_xlsx
from usali.auth import ORG_ADMIN, Principal, request_session_factory, require_grants
from usali.inbox_preview import build_expired_preview, build_safe_preview
from usali.inbox_store import InboxBlobNotFound, InboxStore, inbox_key
from usali.ingestion import ProcessingError, process_document_bytes
from usali.intake import safe_component
from usali.str_service import ingest_weekly_star_bytes
from usali.models import (
    INBOX_CHANNELS,
    INBOX_FORMATS,
    INBOX_STATUSES,
    AuditEvent,
    InboxItem,
    IngestBatch,
    IngestionCoverage,
    MappingException,
    PmsDailyFinancialStage,
    PmsDailySegmentStage,
    PmsDailyStatisticStage,
    PmsLedgerBalanceStage,
    Property,
    UsaliFinancialFact,
    UsaliLedgerBalanceFact,
    UsaliSegmentFact,
    UsaliStatisticFact,
)
from usali.night_audit_validation import validate_for_property
from usali.redaction import mask_pans
from usali.tenancy import current_org_id, is_org_instrumented

router = APIRouter(prefix="/api/inbox")

require_inbox_admin = require_grants(ORG_ADMIN)

NEEDS_ATTENTION_STATUSES: tuple[str, ...] = (
    "failed",
    "unsupported",
    "wrong_property",
    "needs_review",
)
_ARCHIVE_RETENTION_DAYS = 90
_PAIRED_TB_WINDOW = timedelta(hours=2)
_OTHER_FORMATS: tuple[str, ...] = ("text", "unknown")


def _session(request: Request) -> Session:
    return request_session_factory(request)()


def _mask_and_clip(value: str | None, max_len: int) -> str | None:
    if value is None:
        return None
    cleaned = mask_pans(value[:max_len])[:max_len]
    return cleaned or None


def resolve_paired_trial_balance_date(
    session: Session,
    property_id: str,
    received_at: datetime,
) -> date | None:
    """Find the latest `trial_balance` `inbox_item` for the same property within ±2h.

    Covers PMS schedulers (e.g. legacy Oracle OPERA) that send Trial Balance,
    Manager Report, and Market Stats as separate emails 60–90 seconds apart.
    """
    window_start = received_at - _PAIRED_TB_WINDOW
    window_end = received_at + _PAIRED_TB_WINDOW
    return session.execute(
        select(InboxItem.business_date)
        .where(
            InboxItem.property_id == property_id,
            InboxItem.report_type == "trial_balance",
            InboxItem.business_date.is_not(None),
            InboxItem.received_at >= window_start,
            InboxItem.received_at <= window_end,
        )
        .order_by(InboxItem.received_at.desc(), InboxItem.item_id.desc())
        .limit(1)
    ).scalar_one_or_none()


def archive_inbox_item(
    session: Session,
    inbox_store: InboxStore | None,
    *,
    property_id: str | None,
    channel: str,
    filename: str,
    data: bytes,
    status: str,
    detected_format: str | None = None,
    declared_content_type: str | None = None,
    email_event_id: int | None = None,
    sender: str | None = None,
    subject: str | None = None,
    pms_source: str | None = None,
    report_type: str | None = None,
    business_date: date | None = None,
    date_source: str | None = None,
    batch_id: int | None = None,
    error_message: str | None = None,
    received_at: datetime | None = None,
) -> InboxItem:
    """Persist an `inbox_item` row and archive its raw bytes into `inbox_store`.

    Masks PANs on all free-text metadata (`filename`, `sender`, `subject`,
    `error_message`), flushes to obtain `item_id`, writes encrypted bytes under
    `inbox/org-{org_id}/{YYYY}/{MM}/{item_id}-{sha256[:12]}`, and stamps
    `gcs_object_key`. Does NOT commit — the caller owns the transaction.
    """
    now = received_at or datetime.now(UTC)
    expires_at = now + timedelta(days=_ARCHIVE_RETENTION_DAYS)
    sha256 = hashlib.sha256(data).hexdigest()
    fmt = detected_format if detected_format is not None else sniff_format(data)
    safe_filename = safe_component(mask_pans(filename))[:255] or "attachment"

    item = InboxItem(
        property_id=property_id,
        email_event_id=email_event_id,
        channel=channel,
        filename=safe_filename,
        detected_format=fmt,
        declared_content_type=(declared_content_type[:128] if declared_content_type else None),
        byte_size=len(data),
        sha256=sha256,
        sender=_mask_and_clip(sender, 320),
        subject=_mask_and_clip(subject, 500),
        status=status,
        pms_source=pms_source[:32] if pms_source else None,
        report_type=report_type[:64] if report_type else None,
        business_date=business_date,
        date_source=date_source,
        batch_id=batch_id,
        error_message=_mask_and_clip(error_message, 500),
        received_at=now,
        expires_at=expires_at,
    )
    session.add(item)
    session.flush()

    if inbox_store is not None:
        org_id = current_org_id(session) if is_org_instrumented(session) else item.org_id
        key = inbox_key(org_id, item.item_id, sha256, now)
        inbox_store.put(key, data)
        item.gcs_object_key = key
        session.flush()

    return item


def _serialize_item(
    item: InboxItem, property_name: str | None = None
) -> dict[str, object]:
    return {
        "item_id": item.item_id,
        "property_id": item.property_id,
        "property_name": property_name,
        "email_event_id": item.email_event_id,
        "channel": item.channel,
        "filename": item.filename,
        "detected_format": item.detected_format,
        "declared_content_type": item.declared_content_type,
        "byte_size": item.byte_size,
        "sha256": item.sha256,
        "sender": item.sender,
        "subject": item.subject,
        "status": item.status,
        "pms_source": item.pms_source,
        "report_type": item.report_type,
        "business_date": item.business_date.isoformat() if item.business_date else None,
        "date_source": item.date_source,
        "batch_id": item.batch_id,
        "error_message": item.error_message,
        "received_at": item.received_at.isoformat(),
        "reprocessed_at": (
            item.reprocessed_at.isoformat() if item.reprocessed_at else None
        ),
        "expires_at": item.expires_at.isoformat(),
        "has_archived_blob": item.gcs_object_key is not None,
    }


def _batch_summary(session: Session, item: InboxItem) -> dict[str, object] | None:
    if item.batch_id is None:
        return None
    batch = session.get(IngestBatch, item.batch_id)
    if batch is None:
        return None

    staged = (
        int(
            session.execute(
                select(func.count())
                .select_from(PmsDailyFinancialStage)
                .where(PmsDailyFinancialStage.ingest_batch_id == batch.batch_id)
            ).scalar_one()
        )
        + int(
            session.execute(
                select(func.count())
                .select_from(PmsDailyStatisticStage)
                .where(PmsDailyStatisticStage.ingest_batch_id == batch.batch_id)
            ).scalar_one()
        )
        + int(
            session.execute(
                select(func.count())
                .select_from(PmsDailySegmentStage)
                .where(PmsDailySegmentStage.ingest_batch_id == batch.batch_id)
            ).scalar_one()
        )
        + int(
            session.execute(
                select(func.count())
                .select_from(PmsLedgerBalanceStage)
                .where(PmsLedgerBalanceStage.ingest_batch_id == batch.batch_id)
            ).scalar_one()
        )
    )
    if staged == 0:
        staged = batch.row_count

    mapped = (
        int(
            session.execute(
                select(func.count())
                .select_from(UsaliFinancialFact)
                .where(UsaliFinancialFact.ingest_batch_id == batch.batch_id)
            ).scalar_one()
        )
        + int(
            session.execute(
                select(func.count())
                .select_from(UsaliStatisticFact)
                .where(UsaliStatisticFact.ingest_batch_id == batch.batch_id)
            ).scalar_one()
        )
        + int(
            session.execute(
                select(func.count())
                .select_from(UsaliSegmentFact)
                .where(UsaliSegmentFact.ingest_batch_id == batch.batch_id)
            ).scalar_one()
        )
        + int(
            session.execute(
                select(func.count())
                .select_from(UsaliLedgerBalanceFact)
                .where(UsaliLedgerBalanceFact.ingest_batch_id == batch.batch_id)
            ).scalar_one()
        )
    )
    unmapped = int(
        session.execute(
            select(func.count())
            .select_from(MappingException)
            .where(MappingException.ingest_batch_id == batch.batch_id)
        ).scalar_one()
    )

    coverage_recorded = False
    if item.property_id and item.business_date and item.report_type:
        coverage_recorded = (
            session.execute(
                select(IngestionCoverage.coverage_id).where(
                    IngestionCoverage.property_id == item.property_id,
                    IngestionCoverage.business_date == item.business_date,
                    IngestionCoverage.report_type == item.report_type,
                )
            ).scalar_one_or_none()
            is not None
        )

    return {
        "batch_id": batch.batch_id,
        "pms_source": batch.pms_source,
        "report_type": batch.report_type,
        "status": batch.status,
        "row_count": batch.row_count,
        "staged": staged,
        "mapped": mapped,
        "unmapped": unmapped,
        "coverage_recorded": coverage_recorded,
        "message": batch.message,
        "started_at": batch.started_at.isoformat(),
        "finished_at": batch.finished_at.isoformat() if batch.finished_at else None,
    }


def _property_name(session: Session, property_id: str | None) -> str | None:
    if not property_id:
        return None
    prop = session.get(Property, property_id)
    return prop.name if prop is not None else None


def _item_detail_payload(session: Session, item: InboxItem) -> dict[str, object]:
    return {
        "item": _serialize_item(item, _property_name(session, item.property_id)),
        "batch": _batch_summary(session, item),
    }


class ReprocessInboxItemBody(BaseModel):
    business_date: date | None = None
    property_id: str | None = None


def _escape_like(term: str) -> str:
    """Escape SQL LIKE wildcard characters (`\\`, `%`, `_`)."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@router.get("")
def list_inbox_items(
    request: Request,
    property_id: str | None = Query(default=None),
    status: str | None = Query(default=None),
    channel: str | None = Query(default=None),
    format: str | None = Query(default=None),
    q: str | None = Query(default=None, max_length=200),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    principal: Principal = Depends(require_inbox_admin),
) -> dict[str, object]:
    """Paginated list of org-scoped inbox items with filters and status counts."""
    _ = principal
    if status is not None and status not in (*INBOX_STATUSES, "needs_attention", "all"):
        raise HTTPException(status_code=422, detail=f"invalid status filter: {status}")
    if channel is not None and channel not in INBOX_CHANNELS:
        raise HTTPException(status_code=422, detail=f"invalid channel filter: {channel}")
    if format is not None and format not in (*INBOX_FORMATS, "other"):
        raise HTTPException(status_code=422, detail=f"invalid format filter: {format}")
    if date_from is not None and date_to is not None and date_from > date_to:
        raise HTTPException(
            status_code=422,
            detail="date_from must not be after date_to",
        )

    with _session(request) as session:
        base_filters = []
        if property_id:
            base_filters.append(InboxItem.property_id == property_id)
        if channel:
            base_filters.append(InboxItem.channel == channel)
        if format == "other":
            base_filters.append(InboxItem.detected_format.in_(_OTHER_FORMATS))
        elif format:
            base_filters.append(InboxItem.detected_format == format)
        if date_from is not None:
            base_filters.append(InboxItem.business_date >= date_from)
        if date_to is not None:
            base_filters.append(InboxItem.business_date <= date_to)
        if q is not None and q.strip():
            pattern = f"%{_escape_like(q.strip())}%"
            base_filters.append(
                or_(
                    InboxItem.filename.ilike(pattern, escape="\\"),
                    InboxItem.sender.ilike(pattern, escape="\\"),
                    InboxItem.subject.ilike(pattern, escape="\\"),
                    InboxItem.report_type.ilike(pattern, escape="\\"),
                    InboxItem.pms_source.ilike(pattern, escape="\\"),
                    InboxItem.error_message.ilike(pattern, escape="\\"),
                    InboxItem.property_id.ilike(pattern, escape="\\"),
                    cast(InboxItem.business_date, String).ilike(pattern, escape="\\"),
                )
            )

        # Status tab counts scoped to the active property/channel/format/search/date filters.
        grouped = session.execute(
            select(InboxItem.status, func.count())
            .where(*base_filters)
            .group_by(InboxItem.status)
        ).all()
        by_status: dict[str, int] = {str(st): int(cnt) for st, cnt in grouped}
        counts = {
            "all": sum(by_status.values()),
            "needs_attention": sum(by_status.get(s, 0) for s in NEEDS_ATTENTION_STATUSES),
            "processed": by_status.get("processed", 0),
            "duplicate": by_status.get("duplicate", 0),
        }

        query_filters = list(base_filters)
        if status == "needs_attention":
            query_filters.append(InboxItem.status.in_(NEEDS_ATTENTION_STATUSES))
        elif status and status != "all":
            query_filters.append(InboxItem.status == status)

        total = int(
            session.execute(
                select(func.count()).select_from(InboxItem).where(*query_filters)
            ).scalar_one()
        )
        rows = (
            session.execute(
                select(InboxItem)
                .where(*query_filters)
                .order_by(InboxItem.received_at.desc(), InboxItem.item_id.desc())
                .limit(limit)
                .offset(offset)
            )
            .scalars()
            .all()
        )

        prop_ids = {r.property_id for r in rows if r.property_id}
        prop_names: dict[str, str] = {}
        if prop_ids:
            prop_rows = session.execute(
                select(Property.property_id, Property.name).where(
                    Property.property_id.in_(prop_ids)
                )
            ).all()
            prop_names = {str(pid): str(name) for pid, name in prop_rows}

        return {
            "items": [
                _serialize_item(
                    row, prop_names.get(row.property_id) if row.property_id else None
                )
                for row in rows
            ],
            "total": total,
            "limit": limit,
            "offset": offset,
            "counts": counts,
        }


@router.get("/{item_id}")
def get_inbox_item(
    item_id: int,
    request: Request,
    principal: Principal = Depends(require_inbox_admin),
) -> dict[str, object]:
    """Single inbox item metadata plus linked ingest batch summary."""
    _ = principal
    with _session(request) as session:
        item = session.get(InboxItem, item_id)
        if item is None:
            raise HTTPException(status_code=404, detail="inbox item not found")
        return _item_detail_payload(session, item)


@router.get("/{item_id}/preview")
def preview_inbox_item(
    item_id: int,
    request: Request,
    principal: Principal = Depends(require_inbox_admin),
) -> dict[str, object]:
    """Conservative, PAN-masked safe preview of an archived inbox file."""
    _ = principal
    with _session(request) as session:
        item = session.get(InboxItem, item_id)
        if item is None:
            raise HTTPException(status_code=404, detail="inbox item not found")
        org_id = current_org_id(session)
        key = item.gcs_object_key
        detected_format = item.detected_format
        byte_size = item.byte_size

    if not key:
        return build_expired_preview(item_id, detected_format, byte_size)
    if not key.startswith(f"inbox/org-{org_id}/"):
        raise HTTPException(status_code=403, detail="archive key org mismatch")

    inbox_store: InboxStore = request.app.state.inbox_store
    try:
        raw_bytes = inbox_store.get(key)
    except InboxBlobNotFound:
        return build_expired_preview(item_id, detected_format, byte_size)

    return build_safe_preview(item_id, raw_bytes)


@router.get("/{item_id}/download")
def download_inbox_item(
    item_id: int,
    request: Request,
    principal: Principal = Depends(require_inbox_admin),
) -> Response:
    """Download the archived file bytes as an attachment (`org_admin` only;
    permanently excluded from support-access sessions). Writes an AuditEvent."""
    with _session(request) as session:
        item = session.get(InboxItem, item_id)
        if item is None:
            raise HTTPException(status_code=404, detail="inbox item not found")
        org_id = current_org_id(session)
        key = item.gcs_object_key
        safe_name = safe_component(item.filename) or f"inbox-item-{item_id}"

        if not key:
            raise HTTPException(
                status_code=410,
                detail="File expired past 90-day archive retention",
            )
        if not key.startswith(f"inbox/org-{org_id}/"):
            raise HTTPException(status_code=403, detail="archive key org mismatch")

        inbox_store: InboxStore = request.app.state.inbox_store
        try:
            raw_bytes = inbox_store.get(key)
        except InboxBlobNotFound as exc:
            raise HTTPException(
                status_code=410,
                detail="File expired past 90-day archive retention",
            ) from exc

        session.add(
            AuditEvent(
                actor_subject=principal.subject[:64],
                action="inbox_download",
                resource_type="inbox_item",
                resource_id=str(item.item_id),
            )
        )
        session.commit()

    return Response(
        content=raw_bytes,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f'attachment; filename="{safe_name}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


@router.post("/{item_id}/reprocess")
def reprocess_inbox_item(
    item_id: int,
    body: ReprocessInboxItemBody,
    request: Request,
    principal: Principal = Depends(require_inbox_admin),
) -> dict[str, object]:
    """Re-run validation and ingestion from archived CMEK bytes.

    Refuses (`409`) changing `business_date` or `property_id` on an
    already-processed item so previously promoted facts and GL entries are
    never silently orphaned. Writes `AuditEvent(action="inbox_reprocess")`.
    """
    _inbox, processed_dir, failed_dir = request.app.state.ingest_dirs
    inbox_store: InboxStore = request.app.state.inbox_store

    with _session(request) as session:
        item = session.get(InboxItem, item_id)
        if item is None:
            raise HTTPException(status_code=404, detail="inbox item not found")
        org_id = current_org_id(session)

        if item.status == "processed":
            date_changed = (
                body.business_date is not None
                and body.business_date != item.business_date
            )
            prop_changed = (
                body.property_id is not None and body.property_id != item.property_id
            )
            if date_changed or prop_changed:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "cannot change business_date or property_id on an "
                        "already-processed item; existing promoted facts and GL "
                        "entries on the original date would be orphaned"
                    ),
                )

        target_property_id = body.property_id or item.property_id
        if not target_property_id:
            raise HTTPException(
                status_code=422,
                detail="property_id is required to reprocess this item",
            )
        prop = session.get(Property, target_property_id)
        if prop is None:
            raise HTTPException(status_code=404, detail="property not found")

        key = item.gcs_object_key
        if not key:
            raise HTTPException(
                status_code=410,
                detail="File expired past 90-day archive retention",
            )
        if not key.startswith(f"inbox/org-{org_id}/"):
            raise HTTPException(status_code=403, detail="archive key org mismatch")

        try:
            raw_bytes = inbox_store.get(key)
        except InboxBlobNotFound as exc:
            raise HTTPException(
                status_code=410,
                detail="File expired past 90-day archive retention",
            ) from exc

        filename = item.filename
        channel = item.channel
        sha256 = item.sha256
        existing_date = item.business_date
        existing_date_source = item.date_source
        detected_fmt = sniff_format(raw_bytes)
        pms_source = prop.pms_source
        prop_id = prop.property_id
        now = datetime.now(UTC)

        # Cross-PMS Weekly STAR (.xlsx) benchmark reports (OH-13): check before
        # PMS-specific validation so already-archived STAR files in /inbox flip
        # cleanly from unsupported -> processed on 1-click Reprocess.
        if detected_fmt == "xlsx" and is_weekly_star_xlsx(raw_bytes):
            was_processed = item.status == "processed"
            try:
                str_res = ingest_weekly_star_bytes(
                    session, raw_bytes, property_id=prop_id, source_file=filename
                )
            except StrParseError as exc:
                session.rollback()
                reloaded = session.get(InboxItem, item_id)
                assert reloaded is not None
                item = reloaded
                item.property_id = prop_id
                item.detected_format = detected_fmt
                item.status = "failed"
                item.pms_source = "STR"
                item.report_type = "weekly_star"
                item.error_message = _mask_and_clip(str(exc), 500)
                item.reprocessed_at = now
            else:
                item.property_id = prop_id
                item.detected_format = detected_fmt
                item.status = (
                    "processed"
                    if (not str_res.duplicate or was_processed)
                    else "duplicate"
                )
                item.pms_source = "STR"
                item.report_type = "weekly_star"
                item.business_date = str_res.week_end
                item.date_source = "report_body"
                item.error_message = None
                item.reprocessed_at = now
        else:
            verdict = validate_for_property(session, raw_bytes, prop_id, pms_source)

            if verdict == "wrong_property":
                item.property_id = prop_id
                item.detected_format = detected_fmt
                item.status = "wrong_property"
                item.error_message = "Report belongs to a different property"
                item.reprocessed_at = now
            elif verdict == "not_a_night_audit_report":
                item.property_id = prop_id
                item.detected_format = detected_fmt
                item.status = "unsupported"
                item.error_message = (
                    f"Not a recognized night-audit report for {pms_source}"
                )
                item.reprocessed_at = now
            else:
                date_override = (
                    body.business_date
                    if body.business_date is not None
                    else (existing_date if detected_fmt == "xml" else None)
                )
                try:
                    results = process_document_bytes(
                        session,
                        raw_bytes,
                        filename,
                        processed_dir=processed_dir,
                        failed_dir=failed_dir,
                        intake_channel=channel,
                        target_property_id=prop_id,
                        business_date_override=date_override,
                    )
                except ProcessingError as exc:
                    # process_document_bytes rolls back the session before recording
                    # a failed IngestBatch, so re-fetch the InboxItem in a fresh unit.
                    reloaded = session.get(InboxItem, item_id)
                    assert reloaded is not None
                    item = reloaded
                    item.property_id = prop_id
                    item.detected_format = detected_fmt
                    item.status = "failed"
                    item.error_message = _mask_and_clip(str(exc), 500)
                    item.reprocessed_at = now
                else:
                    reloaded = session.get(InboxItem, item_id)
                    assert reloaded is not None
                    item = reloaded
                    first = results[0]
                    latest_batch_id = session.execute(
                        select(IngestBatch.batch_id)
                        .where(
                            IngestBatch.file_hash == sha256,
                            IngestBatch.status == "transformed",
                        )
                        .order_by(IngestBatch.batch_id.desc())
                        .limit(1)
                    ).scalar_one_or_none()
                    item.property_id = first.property_id
                    item.detected_format = detected_fmt
                    item.status = "processed"
                    item.pms_source = first.pms_source
                    item.report_type = first.report_type
                    item.business_date = first.business_date
                    if body.business_date is not None:
                        item.date_source = "manual_override"
                    elif existing_date_source is None:
                        item.date_source = "report_body"
                    item.batch_id = latest_batch_id
                    item.error_message = None
                    item.reprocessed_at = now

        session.add(
            AuditEvent(
                actor_subject=principal.subject[:64],
                action="inbox_reprocess",
                resource_type="inbox_item",
                resource_id=str(item.item_id),
            )
        )
        session.commit()
        session.refresh(item)
        return _item_detail_payload(session, item)
