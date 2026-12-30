"""Direct Cloud PMS API night-audit sync orchestrator (Phase 1C).

Zero-duplication design: feeds normalized `PmsSyncPayload` records directly into
the exact existing ingestion, USALI transform, KPI promotion, coverage, GL
posting, and immutable `NightAuditReport` retention pipeline.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from usali import daily_reports, gl_posting
from usali.ingestion import _lines_to_words, record_coverage
from usali.ledger_promote import promote_ledgers
from usali.ledger_stage import stage_ledgers
from usali.models import (
    AuditEvent,
    IngestBatch,
    MappingException,
    NightAuditReport,
    PmsConnection,
    UsaliFinancialFact,
)
from usali.pms_provider import PmsError, PmsProvider, PmsSyncPayload, scrub_error_text
from usali.retention import RetainedSection, retain_section
from usali.segment_promote import promote_segments
from usali.segment_stage import stage_segments
from usali.stage import stage_records
from usali.stats_promote import promote_statistics
from usali.stats_stage import stage_statistics
from usali.transform import transform

_REPO_ROOT = Path(__file__).resolve().parents[2]
_STATISTICS_MAPPING_PATH = _REPO_ROOT / "mapping" / "statistics.yaml"
_LEDGERS_MAPPING_PATH = _REPO_ROOT / "mapping" / "ledgers.yaml"
_SEGMENTS_MAPPING_PATH = _REPO_ROOT / "mapping" / "segments.yaml"


@dataclass(frozen=True)
class PmsSyncResult:
    property_id: str
    provider: str
    business_date: date
    batch_id: int
    financial_rows: int
    statistic_rows: int
    promoted_facts: int
    mapping_exceptions: int
    journal_entry_id: int | None
    retained_report_id: int
    idempotent_replay: bool


def _summary_lines(payload: PmsSyncPayload) -> list[tuple[str, ...]]:
    """Build deterministic tabular summary rows for PAN-redacted report retention."""
    lines: list[tuple[str, ...]] = [
        (
            payload.pms_source,
            "PMS API NIGHT AUDIT",
            payload.property_id,
            payload.business_date.isoformat(),
        ),
    ]
    for rec in payload.financials:
        lines.append(
            (
                rec.section or "",
                rec.pms_trx_code,
                rec.pms_trx_desc or "",
                str(rec.raw_amount),
            )
        )
    for stat in payload.statistics:
        lines.append((stat.metric_label, stat.period_label, str(stat.value)))
    for led in payload.ledgers:
        lines.append((led.ledger_label, led.kind, str(led.amount)))
    return lines


def ingest_pms_sync_payload(
    session: Session,
    connection: PmsConnection,
    payload: PmsSyncPayload,
    *,
    actor_subject: str,
    edition: int = 12,
) -> PmsSyncResult:
    """Persist a fetched `PmsSyncPayload` through the existing USALI pipeline.

    Caller owns `session.commit()`. Idempotent on identical canonical snapshot
    bytes (`sha256` of `payload.raw_snapshot_json`).
    """
    now = datetime.now(UTC)

    # Persist rotated OAuth tokens immediately when present.
    if payload.token_update is not None:
        connection.access_token = payload.token_update.access_token
        if payload.token_update.refresh_token is not None:
            connection.refresh_token = payload.token_update.refresh_token
        if payload.token_update.token_expires_at is not None:
            connection.token_expires_at = payload.token_update.token_expires_at

    snapshot_bytes = payload.raw_snapshot_json.encode("utf-8")
    file_hash = hashlib.sha256(snapshot_bytes).hexdigest()
    source_file = (
        f"{connection.provider}_{connection.property_id}_{payload.business_date.isoformat()}.json"
    )

    existing_report = session.execute(
        select(NightAuditReport).where(
            NightAuditReport.property_id == connection.property_id,
            NightAuditReport.business_date == payload.business_date,
            NightAuditReport.pms_source == payload.pms_source,
            NightAuditReport.report_type == "pms_api_sync",
            NightAuditReport.file_sha256 == file_hash,
        )
    ).scalar_one_or_none()
    idempotent_replay = existing_report is not None

    batch: IngestBatch | None = None
    if existing_report is not None:
        batch = session.get(IngestBatch, existing_report.ingest_batch_id)

    if batch is None:
        batch = IngestBatch(
            pms_source=payload.pms_source,
            report_type="pms_api_sync",
            source_file=source_file,
            file_hash=file_hash,
            status="staged",
            row_count=len(payload.financials),
        )
        session.add(batch)
        session.flush()

    if payload.financials:
        stage_records(
            session,
            payload.financials,
            source_file=source_file,
            file_hash=file_hash,
            batch=batch,
        )
    if payload.statistics:
        stage_statistics(
            session,
            payload.statistics,
            source_file=source_file,
            file_hash=file_hash,
            batch=batch,
        )
    if payload.ledgers:
        stage_ledgers(
            session,
            payload.ledgers,
            batch=batch,
            source_file=source_file,
            file_hash=file_hash,
        )
    if payload.segments:
        stage_segments(
            session,
            payload.segments,
            source_file=source_file,
            file_hash=file_hash,
        )

    if payload.financials:
        transform(
            session,
            source=payload.pms_source,
            business_date=payload.business_date,
            edition=edition,
            report_type="pms_api_sync",
        )
    if payload.statistics:
        promote_statistics(
            session,
            _STATISTICS_MAPPING_PATH,
            source=payload.pms_source,
            business_date=payload.business_date,
        )
    if payload.ledgers:
        promote_ledgers(
            session,
            _LEDGERS_MAPPING_PATH,
            source=payload.pms_source,
            business_date=payload.business_date,
        )
    if payload.segments:
        promote_segments(
            session,
            _SEGMENTS_MAPPING_PATH,
            source=payload.pms_source,
            business_date=payload.business_date,
            property_id=connection.property_id,
        )

    record_coverage(session, connection.property_id, payload.business_date, "pms_api_sync")

    batch.status = "completed"
    batch.finished_at = now
    session.flush()

    post_outcome = gl_posting.post_and_record(
        session,
        property_id=connection.property_id,
        business_date=payload.business_date,
        source_type="pms_daily",
        actor="pms_api",
    )

    words = _lines_to_words(_summary_lines(payload))
    retained_section, redaction_stats = retain_section(
        RetainedSection(
            title=f"{payload.pms_source} Night Audit API Sync ({payload.business_date.isoformat()})",
            pms_source=payload.pms_source,
            report_type="pms_api_sync",
            property_id=connection.property_id,
            business_date=payload.business_date,
            words=words,
        )
    )
    report = daily_reports.record_retained_report(
        session,
        ingest_batch_id=batch.batch_id,
        section=retained_section,
        stats=redaction_stats,
        source_file=source_file,
        file_sha256=file_hash,
        file_bytes=len(snapshot_bytes),
        kind="single",
        intake_channel="pms_api",
    )

    promoted_facts = int(
        session.scalar(
            select(func.count(UsaliFinancialFact.fact_id)).where(
                UsaliFinancialFact.ingest_batch_id == batch.batch_id,
                UsaliFinancialFact.property_id == connection.property_id,
            )
        )
        or 0
    )
    mapping_exceptions = int(
        session.scalar(
            select(func.count(MappingException.exception_id)).where(
                MappingException.ingest_batch_id == batch.batch_id,
            )
        )
        or 0
    )

    connection.last_synced_at = now
    connection.last_sync_business_date = payload.business_date
    connection.last_sync_status = "ok"
    connection.last_sync_error = None

    session.add(
        AuditEvent(
            actor_subject=actor_subject,
            action="pms_api_synced",
            resource_type="property",
            resource_id=connection.property_id,
        )
    )
    session.flush()

    return PmsSyncResult(
        property_id=connection.property_id,
        provider=connection.provider,
        business_date=payload.business_date,
        batch_id=batch.batch_id,
        financial_rows=len(payload.financials),
        statistic_rows=len(payload.statistics),
        promoted_facts=promoted_facts,
        mapping_exceptions=mapping_exceptions,
        journal_entry_id=post_outcome.entry_id,
        retained_report_id=report.report_id,
        idempotent_replay=idempotent_replay,
    )


def sync_property_pms(
    session: Session,
    connection: PmsConnection,
    provider: PmsProvider,
    business_date: date,
    *,
    actor_subject: str,
    edition: int = 12,
) -> PmsSyncResult:
    """Fetch from `provider` and ingest into `session`, recording scrubbed errors
    on `PmsConnection` if the upstream PMS call fails."""
    try:
        payload = provider.fetch_night_audit(connection.property_id, business_date)
    except PmsError as exc:
        connection.last_synced_at = datetime.now(UTC)
        connection.last_sync_business_date = business_date
        connection.last_sync_status = "error"
        connection.last_sync_error = scrub_error_text(
            str(exc), connection.access_token, connection.refresh_token
        )
        session.flush()
        raise

    return ingest_pms_sync_payload(
        session,
        connection,
        payload,
        actor_subject=actor_subject,
        edition=edition,
    )
