"""Night-audit endpoints: checklist state, gated upload, and the date roll.

Auth mirrors property_config_api: reads gate on `_require_readable_property`;
upload and roll gate on `require_grants(ORG_ADMIN, PROPERTY_GM)` composed with
`_require_onboardable_property` (org_admin bypass; a GM confined to assigned
properties). The roll emits one AuditEvent; uploads are audited by their
IngestBatch rows, as every ingest already is.

The upload VALIDATES BEFORE it ingests: the file (PDF or XLSX, by magic bytes)
is parsed once up front to check it detects as this property, as one of the
night's required report types, and as the CURRENT business date — a mismatched
file is refused with nothing staged
(the generic /ingest stays unrestricted for backfills and corrections). The
property and report-type halves of that check are called out of
`usali.night_audit_validation` so a second caller can run them over the same
bytes; the business-date half is this endpoint's own. Only a
valid upload reaches `process_bytes`, which owns staging, transform, coverage,
and filing exactly as it does for every other ingest path. Like /ingest, the
payload is processed in memory and never written anywhere (design D1).

THE ACCESS RULE, stated once (the property_config_api convention): every
mutation here — upload, roll, and BOTH corrections (/adjust, /segments) — gates
on `require_grants(ORG_ADMIN, PROPERTY_GM)`. Corrections are deliberately NOT
narrowed to org_admin the way gl_api narrows its mutations through
`require_gl_admin`: the night audit is property work, done at the desk by the
night auditor under the GM, and a correction that must wait for an org admin is
a correction that doesn't happen at 3am. The control that makes the wider gate
safe is the trail, not the gate: every correction lands in
night_audit_adjustment, which is append-only by grant (n2a0nightadjust; pinned
by test_the_adjustment_log_is_append_only_by_grant in test_night_audit.py).
"""

from datetime import UTC, datetime, timedelta

from collections.abc import Callable
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from usali.adaptors import autoclerk_manager_report as mgr
from usali.adaptors import autoclerk_rate_plan as rate_plan
from usali.adaptors import autoclerk_transaction_summary as autoclerk
from usali.adaptors import hotelkey as hk
from usali.adaptors import hotelkey_adjustment_activity as hk_adj
from usali.adaptors import hotelkey_all_transactions as hk_all_trx
from usali.adaptors import opera_trial_balance as opera
from usali.adaptors import choiceadvantage_hotel_journal as ca_journal
from usali.adaptors import choiceadvantage_hotel_statistics as ca_stats
from usali.adaptors.magic import is_xml
from usali.adaptors.opera_trial_balance_xml import extract_business_date_xml
from usali.adaptors.pack import split_pack
from usali.adaptors.pdf import extract_pages_from_bytes
from usali.adaptors.reader import ACCEPTED_FORMATS, is_pdf, is_xlsx
from usali.adaptors.xml_safe import parse_xml_bytes
from usali.auth import (
    ORG_ADMIN,
    PROPERTY_GM,
    Principal,
    request_session_factory,
    require_grants,
    require_operator,
)
from usali.inbox_api import archive_inbox_item
from usali.inbox_store import InboxStore
from usali.ingestion import (
    ProcessingError,
    process_bytes,
    process_document_bytes,
    process_pack_bytes,
)
from usali.intake import safe_component
from usali.night_audit_validation import (
    ValidatedSection,
    validate_sections,
    validate_single,
)
from usali.segment_promote import (
    SegmentMappingError,
    SegmentReconciliationError,
    promote_segments,
)
from sqlalchemy import delete
from usali.models import (
    AuditEvent,
    IngestBatch,
    NightAuditAdjustment,
    NightAuditState,
    PmsDailySegmentStage,
    Property,
    UsaliLedgerBalanceFact,
    UsaliSegmentFact,
)
from usali.night_audit import (
    PACK_UPLOAD,
    get_or_init_state,
    ledger_checks,
    roll_window,
    segment_reconciliation,
    slot_status,
)
from usali.workforce import (
    _require_onboardable_property,
    _require_readable_property,
    resolve_scope,
)

require_auditor = require_grants(ORG_ADMIN, PROPERTY_GM)

router = APIRouter(prefix="/api/properties")

_MAX_UPLOAD_BYTES = 25 * 1024 * 1024


# (pms_source, report_type) -> the adaptor's own business-date extractor, for
# the pre-ingest date check. Mirrors ingestion._PIPELINES' date derivation.
_DATE_FNS = {
    ("OPERA", "trial_balance"): opera.extract_business_date,
    ("OPERA", "manager_flash"): opera.extract_business_date,
    ("OPERA", "market_stats"): opera.extract_business_date,
    ("AUTOCLERK", "transaction_summary"): autoclerk.extract_business_date,
    ("AUTOCLERK", "manager_report"): mgr.extract_business_date,
    ("AUTOCLERK", "rate_plan"): rate_plan.extract_business_date,
    ("CHOICEADVANTAGE", "hotel_journal"): ca_journal.extract_business_date,
    ("CHOICEADVANTAGE", "hotel_statistics"): ca_stats.extract_business_date,
    ("HOTELKEY", "hotel_statistics"): hk.extract_business_date,
    ("HOTELKEY", "settlement"): hk.extract_business_date,
    ("HOTELKEY", "all_payments"): hk.extract_business_date,
    ("HOTELKEY", "ar_aging"): hk.extract_business_date,
    ("HOTELKEY", "all_transactions"): hk_all_trx.extract_all_transactions_business_date,
    ("HOTELKEY", "adjustment_activity"): hk_adj.extract_adjustment_activity_business_date,
}


def _session(request: Request) -> Session:
    return request_session_factory(request)()


def _get_property(session: Session, property_id: str) -> Property:
    prop = session.get(Property, property_id)
    if prop is None:
        raise HTTPException(status_code=403, detail="property out of scope")
    return prop


def _state_payload(session: Session, prop: Property) -> dict[str, object]:
    state = get_or_init_state(session, prop)
    day = state.current_business_date
    slots = slot_status(session, prop.property_id, day, prop.pms_source)
    checks = ledger_checks(session, prop.property_id, day, prop.pms_source)
    window = roll_window(prop)
    segments = segment_reconciliation(session, prop.property_id, day, prop.pms_source)
    all_landed = bool(slots) and all(bool(s["landed"]) for s in slots)
    any_failed = any(c.status == "fail" for c in checks) or (
        segments is not None and segments["status"] == "fail"
    )
    pack_label = PACK_UPLOAD.get(prop.pms_source.upper())
    return {
        "property_id": prop.property_id,
        "pms_source": prop.pms_source,
        "upload_mode": "pack" if pack_label is not None else "reports",
        "pack_label": pack_label,
        "business_date": day.isoformat(),
        "closed_through": (day - timedelta(days=1)).isoformat(),
        "slots": slots,
        "verification": [
            {"name": c.name, "status": c.status, "detail": c.detail,
             "delta": c.delta, "adjust": c.adjust}
            for c in checks
        ],
        "segments": segments,
        "window": window,
        "all_reports_landed": all_landed,
        "can_roll": all_landed and not any_failed and bool(window["open"]),
        "last_rolled_at": (
            state.last_rolled_at.isoformat() if state.last_rolled_at else None
        ),
    }


@router.get("/{property_id}/night-audit")
def get_night_audit(
    property_id: str, request: Request,
    principal: Principal = Depends(require_operator),
) -> dict[str, object]:
    with _session(request) as session:
        _require_readable_property(session, resolve_scope(principal, session), property_id)
        prop = _get_property(session, property_id)
        payload = _state_payload(session, prop)
        session.commit()  # persists a lazily-created state row
        return payload


@router.post("/{property_id}/night-audit/upload", status_code=201)
async def upload_night_audit_report(
    property_id: str, request: Request, file: UploadFile,
    principal: Principal = Depends(require_auditor),
) -> dict[str, object]:
    upload_name = file.filename or "upload"
    # Multipart filenames are attacker-controlled (the /ingest rule): display
    # only, never a path component.
    if (
        upload_name in {".", ".."}
        or "/" in upload_name or "\\" in upload_name or "\x00" in upload_name
    ):
        raise HTTPException(status_code=422, detail="unsafe upload filename")
    payload = await file.read(_MAX_UPLOAD_BYTES + 1)
    if len(payload) > _MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="upload too large")
    if not (is_pdf(payload) or is_xlsx(payload) or is_xml(payload)):
        raise HTTPException(status_code=422, detail=f"upload must be a {ACCEPTED_FORMATS}")

    inbox, processed, failed = request.app.state.ingest_dirs
    inbox_store: InboxStore | None = getattr(request.app.state, "inbox_store", None)
    with _session(request) as session:
        _require_onboardable_property(session, principal, property_id)
        prop = _get_property(session, property_id)
        state = get_or_init_state(session, prop)

        name = (
            f"night-audit-{safe_component(property_id)}"
            f"-{safe_component(upload_name)}"
        )

        def _archive_upload(
            *,
            status: str,
            report_type: str | None = None,
            business_date: object = None,
            date_source: str | None = None,
            batch_id: int | None = None,
            error_message: str | None = None,
        ) -> None:
            from datetime import date as _date
            bdate = business_date if isinstance(business_date, _date) else None
            archive_inbox_item(
                session,
                inbox_store,
                property_id=property_id,
                channel="upload",
                filename=upload_name,
                data=payload,
                status=status,
                declared_content_type=file.content_type,
                pms_source=prop.pms_source,
                report_type=report_type,
                business_date=bdate,
                date_source=date_source,
                batch_id=batch_id,
                error_message=error_message,
            )
            session.commit()

        def _refuse(status: int, detail: str) -> HTTPException:
            return HTTPException(status_code=status, detail=detail)

        if PACK_UPLOAD.get(prop.pms_source.upper()) is not None:
            resp = _ingest_pack(session, request, prop, state, payload, name, _refuse)
            _archive_upload(
                status="processed",
                business_date=state.current_business_date,
                date_source="report_body",
            )
            return resp

        checked = validate_single(session, payload, property_id, prop.pms_source)
        if checked.outcome is not None:
            archive_status = (
                "wrong_property"
                if checked.outcome == "wrong_property"
                else ("unsupported" if checked.outcome == "not_a_night_audit_report" else "failed")
            )
            _archive_upload(status=archive_status, error_message=checked.detail)
            raise _refuse(422, checked.detail) from checked.cause
        words = checked.sections[0].words
        det = checked.sections[0].detection

        xml_upload = is_xml(payload)
        date_source = "report_body"
        if xml_upload:
            if det.report_type == "trial_balance":
                try:
                    report_date = extract_business_date_xml(parse_xml_bytes(payload))
                except Exception as exc:
                    _archive_upload(
                        status="failed",
                        report_type=det.report_type,
                        error_message=f"could not read the report's business date: {exc}",
                    )
                    raise _refuse(
                        422, f"could not read the report's business date: {exc}"
                    ) from exc
            else:
                # Dateless OPERA XMLs (<MANAGER_REPORT>, <STAT_DMY_SEG>) inherit
                # the property's current open night-audit business date.
                report_date = state.current_business_date
                date_source = "night_audit_state"
        else:
            date_fn = _DATE_FNS.get((det.pms_source, det.report_type))
            if date_fn is None:
                raise _refuse(
                    500,
                    f"no business-date extractor is registered for {det.pms_source}/"
                    f"{det.report_type}, so this upload cannot be checked against the "
                    "current business date — refusing rather than staging it unverified",
                )
            try:
                report_date = date_fn(words)
            except Exception as exc:
                _archive_upload(
                    status="failed",
                    report_type=det.report_type,
                    error_message=f"could not read the report's business date: {exc}",
                )
                raise _refuse(
                    422, f"could not read the report's business date: {exc}"
                ) from exc

        if report_date != state.current_business_date:
            msg = (
                f"report is for {report_date.isoformat()} but the current "
                f"business date is {state.current_business_date.isoformat()} — "
                "use the Upload page for backfills"
            )
            _archive_upload(
                status="failed",
                report_type=det.report_type,
                business_date=report_date,
                date_source=date_source,
                error_message=msg,
            )
            raise _refuse(422, msg)

        try:
            if xml_upload:
                results = process_document_bytes(
                    session, payload, name, processed_dir=processed, failed_dir=failed,
                    intake_channel="night_audit",
                    target_property_id=property_id,
                    business_date_override=report_date,
                )
                r = results[0]
            else:
                r = process_bytes(
                    session, payload, name, processed_dir=processed, failed_dir=failed,
                    intake_channel="night_audit",
                )
        except ProcessingError as exc:
            _archive_upload(
                status="failed",
                report_type=det.report_type,
                business_date=report_date,
                date_source=date_source,
                error_message=str(exc),
            )
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        import hashlib
        file_sha = hashlib.sha256(payload).hexdigest()
        batch_id = session.execute(
            select(IngestBatch.batch_id)
            .where(IngestBatch.file_hash == file_sha, IngestBatch.status == "transformed")
            .order_by(IngestBatch.batch_id.desc())
            .limit(1)
        ).scalar_one_or_none()
        _archive_upload(
            status="processed",
            report_type=r.report_type,
            business_date=r.business_date,
            date_source=date_source,
            batch_id=batch_id,
        )

        prop = _get_property(session, property_id)  # re-fetch post-commit
        return {
            "report_type": r.report_type,
            "business_date": r.business_date.isoformat(),
            "staged": r.staged,
            "mapped": r.mapped,
            "unmapped": r.unmapped,
            # One-element sections list: the pack and single-report responses
            # share a shape, so the page renders both with one component.
            "sections": [{"title": r.report_type.replace("_", " ").title(),
                          "report_type": r.report_type, "staged": r.staged,
                          "mapped": r.mapped, "skipped": False}],
            **_state_payload(session, prop),
        }


def _ingest_pack(
    session: Session, request: Request, prop: Property, state: NightAuditState,
    payload: bytes, name: str, _refuse: Callable[[int, str], HTTPException],
) -> dict[str, object]:
    """Split the pack, validate every RECOGNIZED section (right property, right
    report type, right business date) BEFORE anything stages, then hand the bytes to
    process_pack_bytes — which owns the shared transaction, per-section
    coverage, and filing the redacted artifact or the error record. The
    response names every section so the auditor sees exactly what the pack
    contained and what was skipped.

    Recognizing a section by its TITLE, and the property and report-type
    checks, live in usali.night_audit_validation.validate_sections, so a second
    caller can run them over the same sections. The split stays here because
    this endpoint answers a pack it cannot read with its own 422, and because
    tests/test_night_audit.py::
    test_pack_validation_recognizes_a_section_by_its_title patches `split_pack`
    at this module. The per-section BUSINESS-DATE check below stays here too,
    symmetric with the single-report path.
    """
    try:
        pages = extract_pages_from_bytes(payload)
        sections = split_pack(pages)
    except Exception as exc:
        raise _refuse(422, f"could not read the pack: {exc}") from exc
    checked = validate_sections(session, sections, prop.property_id, prop.pms_source)
    if checked.outcome is not None:
        raise _refuse(422, checked.detail) from checked.cause
    recognized: list[ValidatedSection] = list(checked.sections)
    skipped_titles: list[str] = list(checked.skipped_titles)
    for section in recognized:
        det = section.detection
        # The single-report path's refusal, symmetric: a recognized section
        # with no registered date extractor cannot be checked against the
        # current business date, so the PACK refuses loudly (nothing staged)
        # rather than silently skipping this section's date check.
        date_fn = _DATE_FNS.get((det.pms_source, det.report_type))
        if date_fn is None:
            raise _refuse(
                500,
                f"no business-date extractor is registered for "
                f"{det.pms_source}/{det.report_type} (pack section "
                f"{section.title!r}), so this pack cannot be checked against "
                "the current business date — refusing rather than staging it "
                "unverified",
            )
        try:
            report_date = date_fn(section.words)
        except Exception as exc:
            raise _refuse(
                422, f"could not read the business date of {section.title!r}: {exc}"
            ) from exc
        if report_date != state.current_business_date:
            raise _refuse(
                422,
                f"pack section {section.title!r} is for {report_date.isoformat()} "
                f"but the current business date is "
                f"{state.current_business_date.isoformat()} — use the Upload "
                "page for backfills",
            )

    _, processed, failed = request.app.state.ingest_dirs
    try:
        results = process_pack_bytes(
            session, payload, name, processed_dir=processed, failed_dir=failed,
            intake_channel="night_audit",
        )
    except ProcessingError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    by_type = {r.report_type: r for r in results}
    section_rows = []
    for section in recognized:
        det = section.detection
        r = by_type.get(det.report_type)
        section_rows.append({
            "title": section.title, "report_type": det.report_type,
            "staged": r.staged if r else 0, "mapped": r.mapped if r else 0,
            "skipped": r is None,
        })
    for title in skipped_titles:
        section_rows.append({"title": title, "report_type": None,
                             "staged": 0, "mapped": 0, "skipped": True})
    fresh = _get_property(session, prop.property_id)  # re-fetch post-commit
    return {"sections": section_rows, **_state_payload(session, fresh)}


class AdjustBody(BaseModel):
    corrected_amount: Decimal
    reason: str = Field(max_length=300)

    @field_validator("corrected_amount")
    @classmethod
    def _two_dp(cls, v: Decimal) -> Decimal:
        return v.quantize(Decimal("0.01"))

    @field_validator("reason")
    @classmethod
    def _stripped_reason(cls, v: str) -> str:
        # Strip FIRST, then enforce the floor: what gets stored is the
        # stripped value, so the floor must hold on that — a Field
        # min_length would pass three spaces and store an empty reason.
        v = v.strip()
        if len(v) < 3:
            raise ValueError("reason must be at least 3 characters")
        return v


@router.post("/{property_id}/night-audit/adjust")
def adjust_prior_close(
    property_id: str, body: AdjustBody, request: Request,
    principal: Principal = Depends(require_auditor),
) -> dict[str, object]:
    """Correct the PRIOR business date's AR close directly — the one hole a
    re-upload cannot fix, because the PMS export is what it is. The stored
    ledger-balance FACT is edited in place; the stage row keeps the PMS-said
    value, and every correction lands in night_audit_adjustment (old → new,
    mandatory reason, actor) plus an AuditEvent. Scope is deliberately narrow:
    only the cross-night check's input is editable here — an identity failure
    means tonight's own report contradicts itself and needs a corrected export.

    Plainly: this endpoint accepts ANY amount at ANY time the gate allows.
    The dashboard offering the edit only when the roll-forward FAILS is
    presentation, not enforcement — the control on this power is the
    append-only adjustment log above, not a precondition.
    """
    with _session(request) as session:
        _require_onboardable_property(session, principal, property_id)
        prop = _get_property(session, property_id)
        state = get_or_init_state(session, prop)
        prior_day = state.current_business_date - timedelta(days=1)

        # Keyed by pms_source like the fact table itself
        # (property_id, pms_source, business_date, ledger_code). Unfiltered,
        # a property holding rows from two sources -- a PMS migration, or a
        # backfill through the unrestricted /ingest path -- raises
        # MultipleResultsFound out of scalar_one_or_none() as an unhandled 500.
        fact = session.execute(
            select(UsaliLedgerBalanceFact).where(
                UsaliLedgerBalanceFact.property_id == property_id,
                UsaliLedgerBalanceFact.pms_source == prop.pms_source,
                UsaliLedgerBalanceFact.business_date == prior_day,
                UsaliLedgerBalanceFact.ledger_code == "AR_LEDGER",
                UsaliLedgerBalanceFact.kind == "balance",
            )
        ).scalar_one_or_none()
        if fact is None:
            raise HTTPException(
                status_code=409,
                detail=f"no AR close on file for {prior_day.isoformat()} — "
                "there is nothing to correct (the roll-forward check is skipped, "
                "not failing)",
            )
        old_amount = Decimal(str(fact.amount))
        fact.amount = body.corrected_amount  # type: ignore[assignment]  # Numeric column; Decimal adapts exactly
        session.add(NightAuditAdjustment(
            property_id=property_id, business_date=prior_day,
            ledger_code="AR_LEDGER", old_amount=old_amount,
            new_amount=body.corrected_amount,
            reason=body.reason,  # already stripped by AdjustBody._stripped_reason
            actor_subject=principal.subject,
        ))
        session.add(AuditEvent(
            actor_subject=principal.subject, action="night_audit_balance_adjusted",
            resource_type="property", resource_id=property_id,
        ))
        session.commit()
        return _state_payload(session, prop)


class SegmentRowBody(BaseModel):
    code: str
    rooms: Decimal
    room_revenue: Decimal

    @field_validator("rooms")
    @classmethod
    def _whole_rooms(cls, v: Decimal) -> Decimal:
        # Rooms are counts — refuse fractional entries at the boundary.
        if v != v.to_integral_value():
            raise ValueError("rooms must be a whole number")
        return v

    @field_validator("room_revenue")
    @classmethod
    def _two_dp(cls, v: Decimal) -> Decimal:
        return v.quantize(Decimal("0.01"))


class SegmentsBody(BaseModel):
    rows: list[SegmentRowBody] = Field(min_length=1)


@router.post("/{property_id}/night-audit/segments")
def save_segment_rows(
    property_id: str, body: SegmentsBody, request: Request,
    principal: Principal = Depends(require_auditor),
) -> dict[str, object]:
    """Direct-edit the CURRENT date's RAW market-code rows (the report's own
    lines) so the table ties to the Manager Flash / Trial Balance references.

    The corrected table IS the corrected report: the staged per-code values are
    updated, the report's own TOTAL row is moved to the new sums (promotion is
    strict about Σ codes == TOTAL), the old USALI rollup facts for the date are
    dropped, and `segment_promote` rebuilds them through its own strict path —
    the accounting view can never drift from the corrected report. Only
    existing codes may be edited; the table is not a place to invent segments.
    Every changed value lands in night_audit_adjustment (old -> new, auto-
    stamped reason, actor) plus one AuditEvent — no reason is asked, by design.
    """
    with _session(request) as session:
        _require_onboardable_property(session, principal, property_id)
        prop = _get_property(session, property_id)
        state = get_or_init_state(session, prop)
        day = state.current_business_date

        # Scoped to the property's own pms_source: the delete + promote below
        # are, so editing rows from another source would leave corrections the
        # rebuild never covers -- the exact drift this endpoint promises to
        # prevent.
        stage_rows = session.execute(
            select(PmsDailySegmentStage).where(
                PmsDailySegmentStage.property_id == property_id,
                PmsDailySegmentStage.pms_source == prop.pms_source,
                PmsDailySegmentStage.business_date == day,
                PmsDailySegmentStage.period_label == "DAY",
            )
        ).scalars().all()
        if not stage_rows:
            raise HTTPException(
                status_code=409,
                detail="no market-code rows on file for "
                f"{day.isoformat()} — upload Market Code Statistics first",
            )
        by_key = {(r.segment_code, r.measure): r for r in stage_rows}
        known_codes = {r.segment_code for r in stage_rows if r.segment_code != "TOTAL"}
        unknown = [r.code for r in body.rows if r.code not in known_codes]
        if unknown:
            raise HTTPException(
                status_code=422,
                detail=f"unknown market codes: {', '.join(sorted(unknown))}",
            )

        changed = 0

        def _set(code: str, measure: str, new_value: Decimal) -> None:
            nonlocal changed
            row = by_key.get((code, measure))
            if row is None:
                return
            old_value = Decimal(str(row.value))
            if old_value == new_value:
                return
            row.value = new_value  # type: ignore[assignment]  # Numeric column; Decimal adapts exactly
            session.add(NightAuditAdjustment(
                property_id=property_id, business_date=day,
                ledger_code=f"MKT:{code}:{measure}",
                old_amount=old_value, new_amount=new_value,
                reason="market-code reconciliation edit",
                actor_subject=principal.subject,
            ))
            changed += 1

        for row in body.rows:
            _set(row.code, "ROOMS", row.rooms)
            _set(row.code, "ROOM_REVENUE", row.room_revenue)

        # The TOTAL row follows the corrected sums — promotion refuses otherwise.
        session.flush()
        for measure in ("ROOMS", "ROOM_REVENUE"):
            total = sum(
                (Decimal(str(r.value)) for r in stage_rows
                 if r.segment_code != "TOTAL" and r.measure == measure),
                Decimal("0"),
            )
            _set("TOTAL", measure, total)

        if changed:
            # Rebuild the USALI rollup from the corrected stage through the
            # strict promote path (delete-then-repromote; promote skips when
            # facts exist).
            session.execute(
                delete(UsaliSegmentFact).where(
                    UsaliSegmentFact.property_id == property_id,
                    UsaliSegmentFact.business_date == day,
                    UsaliSegmentFact.pms_source == prop.pms_source,
                )
            )
            session.flush()
            # Scoped to THIS property: unscoped, the promote sweeps every
            # property staged for the (source, date), so a sibling property's
            # strict-invalid rows would fail this save (and its valid rows
            # would be promoted as a side effect). A strictness refusal is the
            # client's problem statement — the corrected table doesn't satisfy
            # promotion's rules — so it converts to a 422 carrying the
            # message, not a 500.
            try:
                promote_segments(
                    session, "mapping/segments.yaml",
                    source=prop.pms_source, business_date=day,
                    property_id=property_id,
                )
            except (SegmentMappingError, SegmentReconciliationError) as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            session.add(AuditEvent(
                actor_subject=principal.subject,
                action="night_audit_segments_adjusted",
                resource_type="property", resource_id=property_id,
            ))
        session.commit()
        return _state_payload(session, prop)


@router.post("/{property_id}/night-audit/roll")
def roll_night_audit(
    property_id: str, request: Request,
    principal: Principal = Depends(require_auditor),
) -> dict[str, object]:
    with _session(request) as session:
        _require_onboardable_property(session, principal, property_id)
        prop = _get_property(session, property_id)
        state = get_or_init_state(session, prop)
        day = state.current_business_date

        slots = slot_status(session, property_id, day, prop.pms_source)
        missing = [str(s["label"]) for s in slots if not s["landed"]]
        if not slots:
            raise HTTPException(
                status_code=409,
                detail=f"no night-audit report set is defined for {prop.pms_source}",
            )
        if missing:
            raise HTTPException(
                status_code=409,
                detail=f"cannot roll: still awaiting {', '.join(missing)} for {day.isoformat()}",
            )
        failed = [
            c for c in ledger_checks(session, property_id, day, prop.pms_source)
            if c.status == "fail"
        ]
        if failed:
            raise HTTPException(
                status_code=409,
                detail="cannot roll: ledger checks failed — "
                + "; ".join(
                    # A check can fail with no delta (ledger_block: the trial
                    # balance parsed to nothing) — name it without "(Δ None)".
                    f"{c.name} (Δ {c.delta})" if c.delta is not None else c.name
                    for c in failed
                ),
            )
        segments = segment_reconciliation(session, property_id, day, prop.pms_source)
        if segments is not None and segments["status"] == "fail":
            raise HTTPException(
                status_code=409,
                detail=(
                    "cannot roll: market-code reconciliation does not tie — "
                    f"rooms Δ {segments['rooms_delta']}, revenue Δ {segments['revenue_delta']}"
                ),
            )
        window = roll_window(prop)
        if not window["open"]:
            raise HTTPException(
                status_code=409,
                detail=f"the roll window is {window['hours']} {prop.timezone} "
                f"(it is {window['local_time']} at the property now)",
            )

        state.current_business_date = day + timedelta(days=1)
        state.last_rolled_at = datetime.now(UTC)
        session.add(AuditEvent(
            actor_subject=principal.subject, action="night_audit_rolled",
            resource_type="property", resource_id=property_id,
        ))
        session.commit()
        return _state_payload(session, prop)
