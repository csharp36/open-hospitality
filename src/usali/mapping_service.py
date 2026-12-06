"""Mapping dictionary resolution, per-org override CRUD, and open-period re-apply (OH-20).

Implements ADR-013's two-layer dictionary model:
- Global base (`usali_mapping_dictionary`): platform-curated defaults, read-only
  to `usali_app` (`l2a0rlswall`).
- Per-org overlay (`org_mapping_override`): `OrgScoped` behind FORCE RLS.

`effective_mappings(session, source, edition)` is the SINGLE resolution seam
shared by `transform.py`, `reporting._financial_coverage`, and `mapping_api.py`.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Literal

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from usali import fiscal, gl_posting
from usali.detect import SOURCE_NOTICES, supported_pms_sources
from usali.mapping.loader import SUPPORTED_USALI_EDITIONS
from usali.models import (
    MAPPING_REVIEW_STATUSES,
    GlAccount,
    MappingException,
    OrgMappingOverride,
    PmsDailyFinancialStage,
    UsaliFinancialFact,
    UsaliMappingDictionary,
    UsaliSchedule,
)

MappingOrigin = Literal["base", "override", "custom"]

_MAX_CODE_LEN = 50
_MAX_TEXT_LEN = 100
_MAX_GL_LEN = 50
_MAX_NOTES_LEN = 500


@dataclass(frozen=True)
class BaseMapping:
    usali_schedule_id: int | None
    usali_major_category: str
    usali_sub_category: str
    usali_line_item: str
    gl_account_code: str | None
    confidence: str
    review_status: str
    notes: str | None


@dataclass(frozen=True)
class EffectiveMapping:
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
    origin: MappingOrigin
    base: BaseMapping | None
    updated_at: datetime | None
    updated_by: str | None


@dataclass(frozen=True)
class MappingListItem:
    mapping: EffectiveMapping
    exception_count: int
    staged_count: int


@dataclass(frozen=True)
class UnmappedCodeItem:
    pms_trx_code: str
    sample_description: str | None
    exception_count: int
    staged_count: int
    staged_dates: list[date]
    total_raw_amount: Decimal


@dataclass(frozen=True)
class ScheduleOption:
    schedule_id: int
    name: str


@dataclass(frozen=True)
class GlAccountOption:
    account_code: str
    name: str
    account_type: str


@dataclass(frozen=True)
class MappingEditorPayload:
    pms_source: str
    usali_edition: int
    entries: list[MappingListItem]
    unmapped: list[UnmappedCodeItem]
    schedules: list[ScheduleOption]
    gl_accounts: list[GlAccountOption]
    can_reapply: bool


@dataclass(frozen=True)
class ReapplyResult:
    pms_source: str
    pms_trx_code: str
    usali_edition: int
    reapplied_dates: list[date]
    skipped_closed_dates: list[date]
    facts_written: int
    exceptions_resolved: int
    gl_reposted: int


def _normalize_source(source: str) -> str:
    upper = source.strip().upper()
    allowed = {s.upper() for s in supported_pms_sources()}
    if upper not in allowed:
        raise ValueError(f"unknown pms_source {source!r}; expected one of {sorted(allowed)}")
    return upper


def _validate_edition(edition: int) -> int:
    if edition not in SUPPORTED_USALI_EDITIONS:
        raise ValueError(
            f"unsupported usali_edition {edition}; expected one of {sorted(SUPPORTED_USALI_EDITIONS)}"
        )
    return edition


def _override_confidence(review_status: str) -> str:
    if review_status == "reviewed":
        return "HIGH"
    if review_status == "unreviewed":
        return "MEDIUM"
    return "LOW"


def _to_base(row: UsaliMappingDictionary) -> BaseMapping:
    return BaseMapping(
        usali_schedule_id=row.usali_schedule_id,
        usali_major_category=row.usali_major_category,
        usali_sub_category=row.usali_sub_category,
        usali_line_item=row.usali_line_item,
        gl_account_code=row.gl_account_code,
        confidence=row.confidence,
        review_status=row.review_status,
        notes=row.notes,
    )


def effective_mappings(
    session: Session, *, source: str, edition: int
) -> dict[str, EffectiveMapping]:
    """Return the active org's effective mapping dictionary keyed by `pms_trx_code`.

    Merges global `usali_mapping_dictionary` rows with the active org's
    RLS-scoped `org_mapping_override` rows (override wins per code).
    """
    base_rows = (
        session.execute(
            select(UsaliMappingDictionary).where(
                UsaliMappingDictionary.pms_source == source,
                UsaliMappingDictionary.usali_edition == edition,
            )
        )
        .scalars()
        .all()
    )
    override_rows = (
        session.execute(
            select(OrgMappingOverride).where(
                OrgMappingOverride.pms_source == source,
                OrgMappingOverride.usali_edition == edition,
            )
        )
        .scalars()
        .all()
    )

    base_by_code = {b.pms_trx_code: _to_base(b) for b in base_rows}
    overrides_by_code = {o.pms_trx_code: o for o in override_rows}

    merged: dict[str, EffectiveMapping] = {}
    for code, base in base_by_code.items():
        ovr = overrides_by_code.get(code)
        if ovr is None:
            merged[code] = EffectiveMapping(
                pms_source=source,
                pms_trx_code=code,
                usali_edition=edition,
                usali_schedule_id=base.usali_schedule_id,
                usali_major_category=base.usali_major_category,
                usali_sub_category=base.usali_sub_category,
                usali_line_item=base.usali_line_item,
                gl_account_code=base.gl_account_code,
                confidence=base.confidence,
                review_status=base.review_status,
                notes=base.notes,
                origin="base",
                base=base,
                updated_at=None,
                updated_by=None,
            )
        else:
            merged[code] = EffectiveMapping(
                pms_source=source,
                pms_trx_code=code,
                usali_edition=edition,
                usali_schedule_id=ovr.usali_schedule_id,
                usali_major_category=ovr.usali_major_category,
                usali_sub_category=ovr.usali_sub_category,
                usali_line_item=ovr.usali_line_item,
                gl_account_code=ovr.gl_account_code,
                confidence=_override_confidence(ovr.review_status),
                review_status=ovr.review_status,
                notes=ovr.notes,
                origin="override",
                base=base,
                updated_at=ovr.updated_at,
                updated_by=ovr.updated_by,
            )

    for code, ovr in overrides_by_code.items():
        if code in merged:
            continue
        merged[code] = EffectiveMapping(
            pms_source=source,
            pms_trx_code=code,
            usali_edition=edition,
            usali_schedule_id=ovr.usali_schedule_id,
            usali_major_category=ovr.usali_major_category,
            usali_sub_category=ovr.usali_sub_category,
            usali_line_item=ovr.usali_line_item,
            gl_account_code=ovr.gl_account_code,
            confidence=_override_confidence(ovr.review_status),
            review_status=ovr.review_status,
            notes=ovr.notes,
            origin="custom",
            base=None,
            updated_at=ovr.updated_at,
            updated_by=ovr.updated_by,
        )

    return merged


def list_mappings_for_editor(
    session: Session, *, source: str, edition: int
) -> MappingEditorPayload:
    """Build the full mapping-editor payload for one (source, edition) under the active org."""
    src = _normalize_source(source)
    ed = _validate_edition(edition)

    merged = effective_mappings(session, source=src, edition=ed)

    exc_counts: dict[str, int] = {
        code: int(cnt)
        for code, cnt in session.execute(
            select(MappingException.pms_trx_code, func.count())
            .where(MappingException.pms_source == src)
            .group_by(MappingException.pms_trx_code)
        ).all()
    }
    staged_counts: dict[str, int] = {
        code: int(cnt)
        for code, cnt in session.execute(
            select(PmsDailyFinancialStage.pms_trx_code, func.count())
            .where(PmsDailyFinancialStage.pms_source == src)
            .group_by(PmsDailyFinancialStage.pms_trx_code)
        ).all()
    }

    entries = [
        MappingListItem(
            mapping=merged[code],
            exception_count=exc_counts.get(code, 0),
            staged_count=staged_counts.get(code, 0),
        )
        for code in sorted(merged)
    ]

    # Unmapped worklist: any code with unresolved MappingException rows OR
    # staged financial rows that currently has no effective mapping.
    unmapped_codes = sorted((set(exc_counts) | set(staged_counts)) - set(merged))
    unmapped: list[UnmappedCodeItem] = []
    if unmapped_codes:
        stage_rows = (
            session.execute(
                select(PmsDailyFinancialStage)
                .where(
                    PmsDailyFinancialStage.pms_source == src,
                    PmsDailyFinancialStage.pms_trx_code.in_(unmapped_codes),
                )
                .order_by(
                    PmsDailyFinancialStage.pms_trx_code,
                    PmsDailyFinancialStage.business_date,
                    PmsDailyFinancialStage.stage_id,
                )
            )
            .scalars()
            .all()
        )
        by_code: dict[str, list[PmsDailyFinancialStage]] = {}
        for sr in stage_rows:
            by_code.setdefault(sr.pms_trx_code, []).append(sr)
        for code in unmapped_codes:
            rows = by_code.get(code, [])
            sample_desc = next((r.pms_trx_desc for r in rows if r.pms_trx_desc), None)
            dates = sorted({r.business_date for r in rows})
            total = sum((Decimal(str(r.raw_amount)) for r in rows), Decimal("0"))
            unmapped.append(
                UnmappedCodeItem(
                    pms_trx_code=code,
                    sample_description=sample_desc,
                    exception_count=exc_counts.get(code, 0),
                    staged_count=staged_counts.get(code, 0),
                    staged_dates=dates,
                    total_raw_amount=total,
                )
            )

    schedules = [
        ScheduleOption(schedule_id=s.schedule_id, name=s.name)
        for s in session.execute(
            select(UsaliSchedule)
            .where(UsaliSchedule.usali_edition == ed)
            .order_by(UsaliSchedule.schedule_id)
        ).scalars()
    ]
    gl_accounts = [
        GlAccountOption(
            account_code=a.account_code,
            name=a.name,
            account_type=a.account_type,
        )
        for a in session.execute(
            select(GlAccount)
            .where(GlAccount.is_active.is_(True))
            .order_by(GlAccount.account_code)
        ).scalars()
    ]

    return MappingEditorPayload(
        pms_source=src,
        usali_edition=ed,
        entries=entries,
        unmapped=unmapped,
        schedules=schedules,
        gl_accounts=gl_accounts,
        can_reapply=src not in SOURCE_NOTICES,
    )


def _clean_required(name: str, value: str, max_len: int) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{name} must not be blank")
    if len(stripped) > max_len:
        raise ValueError(f"{name} must be at most {max_len} characters")
    return stripped


def _clean_optional(name: str, value: str | None, max_len: int) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    if not stripped:
        return None
    if len(stripped) > max_len:
        raise ValueError(f"{name} must be at most {max_len} characters")
    return stripped


def upsert_override(
    session: Session,
    *,
    source: str,
    edition: int,
    trx_code: str,
    usali_schedule_id: int | None,
    usali_major_category: str,
    usali_sub_category: str,
    usali_line_item: str,
    gl_account_code: str | None,
    review_status: str,
    notes: str | None,
    actor_subject: str,
) -> EffectiveMapping:
    """Create or update the active org's mapping override for one code.

    Does NOT commit; the caller owns the transaction boundary (and AuditEvent).
    """
    src = _normalize_source(source)
    ed = _validate_edition(edition)
    code = _clean_required("pms_trx_code", trx_code, _MAX_CODE_LEN)
    major = _clean_required("usali_major_category", usali_major_category, _MAX_TEXT_LEN)
    sub = _clean_required("usali_sub_category", usali_sub_category, _MAX_TEXT_LEN)
    line_item = _clean_required("usali_line_item", usali_line_item, _MAX_TEXT_LEN)
    gl_code = _clean_optional("gl_account_code", gl_account_code, _MAX_GL_LEN)
    clean_notes = _clean_optional("notes", notes, _MAX_NOTES_LEN)

    if review_status not in MAPPING_REVIEW_STATUSES:
        raise ValueError(
            f"review_status must be one of {list(MAPPING_REVIEW_STATUSES)}"
        )

    if usali_schedule_id is not None:
        seeded_ids = set(
            session.scalars(
                select(UsaliSchedule.schedule_id).where(UsaliSchedule.usali_edition == ed)
            )
        )
        if seeded_ids and usali_schedule_id not in seeded_ids:
            raise ValueError(
                f"usali_schedule_id {usali_schedule_id} does not exist for edition {ed}"
            )

    if gl_code is not None and gl_posting.has_active_chart(session):
        acct = session.execute(
            select(GlAccount).where(
                GlAccount.account_code == gl_code,
                GlAccount.is_active.is_(True),
            )
        ).scalar_one_or_none()
        if acct is None:
            raise ValueError(
                f"gl_account_code {gl_code!r} is not an active account in this "
                "organization's chart of accounts"
            )

    # ORM get-or-update so `tenancy._stamp_wall` stamps `org_id` on INSERT.
    row = session.execute(
        select(OrgMappingOverride).where(
            OrgMappingOverride.pms_source == src,
            OrgMappingOverride.pms_trx_code == code,
            OrgMappingOverride.usali_edition == ed,
        )
    ).scalar_one_or_none()

    now = datetime.now(UTC)
    if row is None:
        row = OrgMappingOverride(
            pms_source=src,
            pms_trx_code=code,
            usali_edition=ed,
            usali_schedule_id=usali_schedule_id,
            usali_major_category=major,
            usali_sub_category=sub,
            usali_line_item=line_item,
            gl_account_code=gl_code,
            review_status=review_status,
            notes=clean_notes,
            updated_at=now,
            updated_by=actor_subject,
        )
        session.add(row)
    else:
        row.usali_schedule_id = usali_schedule_id
        row.usali_major_category = major
        row.usali_sub_category = sub
        row.usali_line_item = line_item
        row.gl_account_code = gl_code
        row.review_status = review_status
        row.notes = clean_notes
        row.updated_at = now
        row.updated_by = actor_subject

    session.flush()
    return effective_mappings(session, source=src, edition=ed)[code]


def delete_override(
    session: Session,
    *,
    source: str,
    edition: int,
    trx_code: str,
) -> EffectiveMapping | None:
    """Remove the active org's override, reverting to the global base (or unmapped).

    Raises `LookupError` when the org has no override for this key.
    Does NOT commit; the caller owns the transaction boundary.
    """
    src = _normalize_source(source)
    ed = _validate_edition(edition)
    code = _clean_required("pms_trx_code", trx_code, _MAX_CODE_LEN)

    row = session.execute(
        select(OrgMappingOverride).where(
            OrgMappingOverride.pms_source == src,
            OrgMappingOverride.pms_trx_code == code,
            OrgMappingOverride.usali_edition == ed,
        )
    ).scalar_one_or_none()
    if row is None:
        raise LookupError(f"no override for {src}/{code} (edition {ed})")
    session.delete(row)
    session.flush()
    return effective_mappings(session, source=src, edition=ed).get(code)


def _is_period_closed(session: Session, property_id: str, business_date: date) -> bool:
    cfg = fiscal.config_for(session, property_id)
    if cfg is None:
        return False
    period_key = fiscal.period_containing(cfg, business_date)
    return gl_posting.period_state(session, property_id, period_key) == "closed"


def reapply_mapping(
    session: Session,
    *,
    source: str,
    edition: int,
    trx_code: str,
    actor: str,
) -> ReapplyResult:
    """Re-transform staged rows for `(source, trx_code)` on OPEN fiscal periods,
    re-posting open GL entries while leaving CLOSED periods untouched (ADR-011).

    Does NOT commit; the caller owns the transaction boundary.
    """
    from usali.transform import transform

    src = _normalize_source(source)
    ed = _validate_edition(edition)
    code = _clean_required("pms_trx_code", trx_code, _MAX_CODE_LEN)

    if src in SOURCE_NOTICES:
        raise ValueError(
            f"{src} is a statistics-and-balances source (design D-OH22.6): "
            "its financial rows stay staged and are never transformed"
        )

    grains = sorted(
        {
            (pid, d)
            for pid, d in session.execute(
                select(
                    PmsDailyFinancialStage.property_id,
                    PmsDailyFinancialStage.business_date,
                )
                .where(
                    PmsDailyFinancialStage.pms_source == src,
                    PmsDailyFinancialStage.pms_trx_code == code,
                )
                .distinct()
            ).all()
        }
    )

    open_grains: list[tuple[str, date]] = []
    closed_dates: set[date] = set()
    for pid, d in grains:
        if _is_period_closed(session, pid, d):
            closed_dates.add(d)
        else:
            open_grains.append((pid, d))

    reapplied_dates: set[date] = set()
    facts_written = 0
    exceptions_resolved = 0
    gl_reposted = 0
    has_chart = gl_posting.has_active_chart(session)

    for pid, d in open_grains:
        stage_ids = list(
            session.scalars(
                select(PmsDailyFinancialStage.stage_id).where(
                    PmsDailyFinancialStage.property_id == pid,
                    PmsDailyFinancialStage.pms_source == src,
                    PmsDailyFinancialStage.business_date == d,
                    PmsDailyFinancialStage.pms_trx_code == code,
                )
            )
        )
        if not stage_ids:
            continue

        prior_excs = session.scalar(
            select(func.count())
            .select_from(MappingException)
            .where(MappingException.stage_id.in_(stage_ids))
        ) or 0

        session.execute(
            delete(UsaliFinancialFact).where(UsaliFinancialFact.stage_id.in_(stage_ids))
        )
        session.execute(
            delete(MappingException).where(MappingException.stage_id.in_(stage_ids))
        )
        session.flush()

        result = transform(session, source=src, business_date=d, edition=ed)
        reapplied_dates.add(d)
        facts_written += result.mapped

        remaining_excs = session.scalar(
            select(func.count())
            .select_from(MappingException)
            .where(MappingException.stage_id.in_(stage_ids))
        ) or 0
        if prior_excs > remaining_excs:
            exceptions_resolved += int(prior_excs - remaining_excs)

        if has_chart:
            outcome = gl_posting.post_and_record(
                session,
                property_id=pid,
                business_date=d,
                source_type="pms_daily",
                actor=actor,
            )
            if outcome.status in ("posted", "reposted", "reversed"):
                gl_reposted += 1

    return ReapplyResult(
        pms_source=src,
        pms_trx_code=code,
        usali_edition=ed,
        reapplied_dates=sorted(reapplied_dates),
        skipped_closed_dates=sorted(closed_dates),
        facts_written=facts_written,
        exceptions_resolved=exceptions_resolved,
        gl_reposted=gl_reposted,
    )
