"""Night-audit report repository service (OH-24).

Persists durable, OH-32-redacted report extracts in PostgreSQL and manages the
append-only compliance sign-off / flag workflow.

Invariants:
- `record_retained_report` accepts ONLY an already-redacted `RetainedSection`
  from `retention.retain_section(...)` and masks PANs on metadata strings
  (`title`, `source_file`, `sections_dropped`) before persisting.
- Identical re-uploads (`org_id, property_id, business_date, pms_source,
  report_type, file_sha256`) are idempotent; revised uploads append a new
  revision without mutating history.
- Reviews are strictly append-only (`NightAuditReportReview` has UPDATE and
  DELETE revoked from `usali_app`); current review status is derived from the
  latest review row.
"""

from collections import defaultdict
from collections.abc import Sequence
from datetime import date, datetime

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from usali.models import (
    REPORT_INTAKE_CHANNELS,
    REPORT_KINDS,
    REPORT_REVIEW_STATUSES,
    AuditEvent,
    NightAuditReport,
    NightAuditReportReview,
)
from usali.night_audit import REQUIRED_REPORTS
from usali.redaction import RedactionStats, mask_pans
from usali.retention import RetainedSection, render_words_text

VALID_REVIEW_FILTERS: frozenset[str] = frozenset({"unreviewed", "approved", "flagged"})


def report_label(pms_source: str, report_type: str) -> str:
    """Human-readable label for a `(pms_source, report_type)` pair."""
    for rt, label in REQUIRED_REPORTS.get(pms_source.upper(), ()):
        if rt == report_type:
            return label
    return report_type.replace("_", " ").title()


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def record_retained_report(
    session: Session,
    *,
    ingest_batch_id: int,
    section: RetainedSection,
    stats: RedactionStats,
    source_file: str,
    file_sha256: str,
    file_bytes: int,
    kind: str,
    intake_channel: str = "upload",
    sections_dropped: Sequence[str] = (),
) -> NightAuditReport:
    """Persist one already-redacted report section into `night_audit_report`.

    Idempotent on `(property_id, business_date, pms_source, report_type,
    file_sha256)` within the session's active org. Caller owns `session.commit()`.
    """
    if kind not in REPORT_KINDS:
        raise ValueError(f"unsupported report kind: {kind!r}")
    if intake_channel not in REPORT_INTAKE_CHANNELS:
        raise ValueError(f"unsupported intake channel: {intake_channel!r}")

    existing = session.execute(
        select(NightAuditReport).where(
            NightAuditReport.property_id == section.property_id,
            NightAuditReport.business_date == section.business_date,
            NightAuditReport.pms_source == section.pms_source,
            NightAuditReport.report_type == section.report_type,
            NightAuditReport.file_sha256 == file_sha256,
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing

    clean_title = mask_pans(section.title or report_label(section.pms_source, section.report_type))[:255]
    clean_source = mask_pans(source_file)[:255]
    clean_dropped = [mask_pans(t)[:200] for t in sections_dropped]
    word_dicts: list[dict[str, object]] = [
        {"text": w.text, "x0": w.x0, "top": w.top} for w in section.words
    ]
    rendered = render_words_text(section.words)
    row = NightAuditReport(
        property_id=section.property_id,
        ingest_batch_id=ingest_batch_id,
        pms_source=section.pms_source,
        report_type=section.report_type,
        business_date=section.business_date,
        title=clean_title,
        source_file=clean_source,
        file_sha256=file_sha256,
        file_bytes=file_bytes,
        kind=kind,
        intake_channel=intake_channel,
        sections_dropped=clean_dropped,
        redaction_stats={
            "pans_masked": stats.pans_masked,
            "cells_dropped": stats.cells_dropped,
            "header_cells_dropped": stats.header_cells_dropped,
        },
        words=word_dicts,
        rendered_text=rendered,
    )
    session.add(row)
    session.flush()
    return row


def _latest_reviews_by_report(
    session: Session, report_ids: Sequence[int]
) -> dict[int, NightAuditReportReview]:
    if not report_ids:
        return {}
    rows = session.execute(
        select(NightAuditReportReview)
        .where(NightAuditReportReview.report_id.in_(report_ids))
        .order_by(
            NightAuditReportReview.created_at.desc(),
            NightAuditReportReview.review_id.desc(),
        )
    ).scalars().all()
    latest: dict[int, NightAuditReportReview] = {}
    for rev in rows:
        latest.setdefault(rev.report_id, rev)
    return latest


def _slot_key(r: NightAuditReport) -> tuple[date, str, str]:
    return (r.business_date, r.pms_source, r.report_type)


def _summarize_report(
    report: NightAuditReport,
    *,
    latest_review: NightAuditReportReview | None,
    revision_count: int,
    is_latest: bool,
) -> dict[str, object]:
    return {
        "report_id": report.report_id,
        "property_id": report.property_id,
        "ingest_batch_id": report.ingest_batch_id,
        "pms_source": report.pms_source,
        "report_type": report.report_type,
        "report_label": report_label(report.pms_source, report.report_type),
        "business_date": report.business_date.isoformat(),
        "title": report.title,
        "source_file": report.source_file,
        "file_sha256": report.file_sha256,
        "file_bytes": report.file_bytes,
        "kind": report.kind,
        "intake_channel": report.intake_channel,
        "sections_dropped": list(report.sections_dropped or []),
        "redaction_stats": dict(report.redaction_stats or {}),
        "created_at": report.created_at.isoformat(),
        "revision_count": revision_count,
        "is_latest": is_latest,
        "review_status": latest_review.status if latest_review is not None else "unreviewed",
        "reviewed_by": latest_review.reviewer_username if latest_review is not None else None,
        "reviewed_at": latest_review.created_at.isoformat() if latest_review is not None else None,
        "review_note": latest_review.note if latest_review is not None else None,
    }


def _slot_stats_for_property(
    session: Session,
    *,
    property_id: str,
    from_date: date | None = None,
    to_date: date | None = None,
) -> tuple[dict[tuple[date, str, str], int], dict[tuple[date, str, str], int]]:
    """Return `(latest_id_by_slot, count_by_slot)` across all revisions for a property."""
    stmt = select(
        NightAuditReport.report_id,
        NightAuditReport.business_date,
        NightAuditReport.pms_source,
        NightAuditReport.report_type,
    ).where(NightAuditReport.property_id == property_id)
    if from_date is not None:
        stmt = stmt.where(NightAuditReport.business_date >= from_date)
    if to_date is not None:
        stmt = stmt.where(NightAuditReport.business_date <= to_date)
    latest_id: dict[tuple[date, str, str], int] = {}
    counts: dict[tuple[date, str, str], int] = defaultdict(int)
    for rid, bdate, src, rtype in session.execute(stmt).all():
        key = (bdate, src, rtype)
        counts[key] += 1
        if key not in latest_id or rid > latest_id[key]:
            latest_id[key] = rid
    return latest_id, dict(counts)


def list_reports(
    session: Session,
    *,
    property_id: str,
    from_date: date | None = None,
    to_date: date | None = None,
    report_type: str | None = None,
    review_status: str | None = None,
    q: str | None = None,
    include_superseded: bool = False,
) -> list[dict[str, object]]:
    """Search archived reports for one property."""
    if review_status is not None and review_status not in VALID_REVIEW_FILTERS:
        raise ValueError(f"invalid review_status filter: {review_status!r}")

    latest_id_by_slot, counts_by_slot = _slot_stats_for_property(
        session, property_id=property_id, from_date=from_date, to_date=to_date
    )

    stmt = select(NightAuditReport).where(NightAuditReport.property_id == property_id)
    if from_date is not None:
        stmt = stmt.where(NightAuditReport.business_date >= from_date)
    if to_date is not None:
        stmt = stmt.where(NightAuditReport.business_date <= to_date)
    if report_type:
        stmt = stmt.where(NightAuditReport.report_type == report_type)
    if q and q.strip():
        pat = f"%{_escape_like(q.strip())}%"
        stmt = stmt.where(
            or_(
                NightAuditReport.title.ilike(pat, escape="\\"),
                NightAuditReport.source_file.ilike(pat, escape="\\"),
                NightAuditReport.rendered_text.ilike(pat, escape="\\"),
            )
        )
    stmt = stmt.order_by(
        NightAuditReport.business_date.desc(),
        NightAuditReport.created_at.desc(),
        NightAuditReport.report_id.desc(),
    )
    rows = session.execute(stmt).scalars().all()
    if not include_superseded:
        rows = [r for r in rows if latest_id_by_slot.get(_slot_key(r)) == r.report_id]

    reviews = _latest_reviews_by_report(session, [r.report_id for r in rows])
    out: list[dict[str, object]] = []
    for r in rows:
        key = _slot_key(r)
        latest_rev = reviews.get(r.report_id)
        summary = _summarize_report(
            r,
            latest_review=latest_rev,
            revision_count=counts_by_slot.get(key, 1),
            is_latest=(latest_id_by_slot.get(key) == r.report_id),
        )
        if review_status is not None and summary["review_status"] != review_status:
            continue
        out.append(summary)
    return out


def list_report_days(
    session: Session,
    *,
    property_id: str,
    pms_source: str,
    from_date: date | None = None,
    to_date: date | None = None,
) -> list[dict[str, object]]:
    """Day-by-day repository rollup for one property (newest business date first)."""
    latest_id_by_slot, counts_by_slot = _slot_stats_for_property(
        session, property_id=property_id, from_date=from_date, to_date=to_date
    )
    latest_ids = list(latest_id_by_slot.values())
    if not latest_ids:
        return []

    rows = session.execute(
        select(NightAuditReport)
        .where(NightAuditReport.report_id.in_(latest_ids))
        .order_by(
            NightAuditReport.business_date.desc(),
            NightAuditReport.report_type.asc(),
        )
    ).scalars().all()
    reviews = _latest_reviews_by_report(session, latest_ids)

    by_day: dict[date, list[NightAuditReport]] = defaultdict(list)
    for r in rows:
        by_day[r.business_date].append(r)

    required = REQUIRED_REPORTS.get(pms_source.upper(), ())
    required_types = [rt for rt, _ in required]
    required_labels = dict(required)

    days_out: list[dict[str, object]] = []
    for bdate in sorted(by_day.keys(), reverse=True):
        day_rows = by_day[bdate]
        received_types = {r.report_type for r in day_rows}
        missing = [
            {"report_type": rt, "label": required_labels[rt]}
            for rt in required_types
            if rt not in received_types
        ]
        approved = 0
        flagged = 0
        unreviewed = 0
        last_rev: NightAuditReportReview | None = None
        report_summaries: list[dict[str, object]] = []

        for r in day_rows:
            rev = reviews.get(r.report_id)
            if rev is None:
                unreviewed += 1
            elif rev.status == "approved":
                approved += 1
            else:
                flagged += 1
            if rev is not None and (
                last_rev is None
                or (rev.created_at, rev.review_id) > (last_rev.created_at, last_rev.review_id)
            ):
                last_rev = rev
            key = _slot_key(r)
            report_summaries.append(
                _summarize_report(
                    r,
                    latest_review=rev,
                    revision_count=counts_by_slot.get(key, 1),
                    is_latest=True,
                )
            )

        if flagged > 0:
            day_status = "flagged"
        elif missing:
            day_status = "incomplete"
        elif unreviewed > 0:
            day_status = "pending_review"
        else:
            day_status = "complete_approved"

        days_out.append(
            {
                "property_id": property_id,
                "business_date": bdate.isoformat(),
                "expected_count": len(required_types),
                "received_count": len(day_rows),
                "approved_count": approved,
                "flagged_count": flagged,
                "unreviewed_count": unreviewed,
                "missing_reports": missing,
                "day_status": day_status,
                "last_reviewed_by": last_rev.reviewer_username if last_rev is not None else None,
                "last_reviewed_at": (
                    last_rev.created_at.isoformat() if last_rev is not None else None
                ),
                "reports": report_summaries,
            }
        )
    return days_out


def _serialize_review(rev: NightAuditReportReview) -> dict[str, object]:
    return {
        "review_id": rev.review_id,
        "report_id": rev.report_id,
        "status": rev.status,
        "note": rev.note,
        "reviewer_subject": rev.reviewer_subject,
        "reviewer_username": rev.reviewer_username,
        "created_at": rev.created_at.isoformat(),
    }


def get_report_detail(session: Session, *, report_id: int) -> dict[str, object] | None:
    """Return full redacted extract, revision history, and append-only review timeline."""
    report = session.get(NightAuditReport, report_id)
    if report is None:
        return None

    reviews = session.execute(
        select(NightAuditReportReview)
        .where(NightAuditReportReview.report_id == report.report_id)
        .order_by(
            NightAuditReportReview.created_at.desc(),
            NightAuditReportReview.review_id.desc(),
        )
    ).scalars().all()

    siblings = session.execute(
        select(NightAuditReport)
        .where(
            NightAuditReport.property_id == report.property_id,
            NightAuditReport.business_date == report.business_date,
            NightAuditReport.pms_source == report.pms_source,
            NightAuditReport.report_type == report.report_type,
        )
        .order_by(NightAuditReport.report_id.desc())
    ).scalars().all()

    latest_id = siblings[0].report_id if siblings else report.report_id
    summary = _summarize_report(
        report,
        latest_review=reviews[0] if reviews else None,
        revision_count=len(siblings),
        is_latest=(report.report_id == latest_id),
    )
    return {
        **summary,
        "rendered_text": report.rendered_text,
        "words": list(report.words or []),
        "reviews": [_serialize_review(rev) for rev in reviews],
        "revisions": [
            {
                "report_id": s.report_id,
                "source_file": s.source_file,
                "file_sha256": s.file_sha256,
                "intake_channel": s.intake_channel,
                "created_at": s.created_at.isoformat(),
                "is_latest": s.report_id == latest_id,
            }
            for s in siblings
        ],
    }


def review_report(
    session: Session,
    *,
    report: NightAuditReport,
    status: str,
    note: str | None,
    actor_subject: str,
    actor_username: str,
) -> NightAuditReportReview:
    """Append an immutable compliance review (`approved` or `flagged`) + `AuditEvent`."""
    if status not in REPORT_REVIEW_STATUSES:
        raise ValueError(f"unsupported review status: {status!r}")
    cleaned = note.strip() if note is not None else None
    if cleaned == "":
        cleaned = None
    if status == "flagged" and (cleaned is None or len(cleaned) < 3):
        raise ValueError("a note of at least 3 characters is required when flagging a report")
    if cleaned is not None and len(cleaned) > 500:
        raise ValueError("note must be at most 500 characters")

    rev = NightAuditReportReview(
        report_id=report.report_id,
        property_id=report.property_id,
        status=status,
        note=cleaned,
        reviewer_subject=actor_subject[:64],
        reviewer_username=(actor_username or actor_subject)[:120],
    )
    session.add(rev)
    session.add(
        AuditEvent(
            actor_subject=actor_subject,
            action="night_audit_report_reviewed",
            resource_type="night_audit_report",
            resource_id=str(report.report_id),
        )
    )
    session.flush()
    return rev


def sign_off_day(
    session: Session,
    *,
    property_id: str,
    business_date: date,
    note: str | None,
    actor_subject: str,
    actor_username: str,
) -> dict[str, object]:
    """Approve every latest-revision report for `(property_id, business_date)`
    that is not already approved."""
    cleaned = note.strip() if note is not None else None
    if cleaned == "":
        cleaned = None
    if cleaned is not None and len(cleaned) > 500:
        raise ValueError("note must be at most 500 characters")

    latest_id_by_slot, _ = _slot_stats_for_property(
        session,
        property_id=property_id,
        from_date=business_date,
        to_date=business_date,
    )
    latest_ids = sorted(latest_id_by_slot.values())
    if not latest_ids:
        raise LookupError(
            f"no reports archived for {property_id} on {business_date.isoformat()}"
        )

    reports = session.execute(
        select(NightAuditReport)
        .where(NightAuditReport.report_id.in_(latest_ids))
        .order_by(NightAuditReport.report_id.asc())
    ).scalars().all()
    reviews = _latest_reviews_by_report(session, latest_ids)

    signed_off = 0
    already_approved = 0
    now_actor = (actor_username or actor_subject)[:120]
    for r in reports:
        latest = reviews.get(r.report_id)
        if latest is not None and latest.status == "approved":
            already_approved += 1
            continue
        session.add(
            NightAuditReportReview(
                report_id=r.report_id,
                property_id=r.property_id,
                status="approved",
                note=cleaned,
                reviewer_subject=actor_subject[:64],
                reviewer_username=now_actor,
            )
        )
        signed_off += 1

    if signed_off > 0:
        session.add(
            AuditEvent(
                actor_subject=actor_subject,
                action="night_audit_day_signed_off",
                resource_type="property",
                resource_id=property_id,
            )
        )
    session.flush()
    return {
        "property_id": property_id,
        "business_date": business_date.isoformat(),
        "signed_off_count": signed_off,
        "already_approved_count": already_approved,
    }


def _format_dt(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt is not None else None
