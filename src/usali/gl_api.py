"""The /api/gl surface (OH-27 design §5): chart of accounts, fiscal
periods, the trial balance, and posting.

Reads ride the router-level operator gates `create_app` mounts this
router with; mutations (chart edits, close/reopen, post) narrow to
org_admin through `require_gl_admin` — the `integrations_api` precedent:
editing the tenant's chart or closing its books is a standing commitment
about the TENANT, not any one property's operator concern.

Amounts serialize as `str(Decimal)` — the `journal_entry_body`
precedent: exact through JSON, no float round-trip.
"""

from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Callable, Literal, TypeVar, cast

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from usali import datev_extf, fiscal, gl_posting, reporting
from usali.auth import (
    ORG_ADMIN,
    Principal,
    request_session_factory,
    require_grants,
    require_operator,
)
from usali.models import (
    GlAccount,
    JournalEntry,
    JournalLine,
    OrgIntegrationCredential,
    Property,
)
from usali.tenancy import current_org_id
from usali.workforce import _require_readable_property, resolve_scope

router = APIRouter(prefix="/api/gl")

require_gl_admin = require_grants(ORG_ADMIN)

T = TypeVar("T")

# The six legal account types — ck_gl_account_type is the DB wall for the
# same set; checking here turns its IntegrityError 500 into a legible 422.
_ACCOUNT_TYPES = frozenset(
    {"asset", "contra_asset", "liability", "equity", "income", "expense"}
)


def _session(request: Request) -> Session:
    return request_session_factory(request)()


def _run(query: Callable[[], T]) -> T:
    """Run one GL query, mapping its typed refusals to HTTP errors —
    `portal_api._run`'s shape, plus the fiscal-config arm this module
    needs. `NoFactsError` ("nothing there") -> 404;
    `FiscalCalendarNotConfigured` (not a ValueError, so its own arm,
    message passed through whole) -> 422; any other ValueError (a bad
    request the query rejected, e.g. an empty reopen reason or a
    malformed period key) -> 422.
    """
    try:
        return query()
    except reporting.NoFactsError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except fiscal.FiscalCalendarNotConfigured as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


# --- Response/request models -------------------------------------------------


class AccountModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_code: str
    name: str
    account_type: str
    system_role: str | None
    usali_schedule_id: int | None
    is_active: bool
    statutory_account_code: str | None = None
    tax_code: str | None = None


class AccountPut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    account_type: str
    is_active: bool = True
    statutory_account_code: str | None = Field(default=None, max_length=32)
    tax_code: str | None = Field(default=None, max_length=32)


class PeriodModel(BaseModel):
    """One fiscal period with its derived state and both gap directions
    (`gl_posting.CloseGaps`): `unposted_dates` — financial-fact dates with
    no current posted `pms_daily` entry (pms_daily-only by design: "facts
    with no entry" means `usali_financial_fact` here; a labor day with no
    accrual is the ordinary no-chart/no-cost case, not a gap);
    `orphaned_dates` — dates with a current entry whose fact side is
    empty, covering BOTH sources (`usali_financial_fact` for `pms_daily`,
    `usali_labor_fact` for `payroll_accrual`). `date_from`/`date_to` are
    the period's inclusive calendar bounds — `get_periods` fills them from
    the same `fiscal.periods_in_year` tuple it iterates for the keys."""

    model_config = ConfigDict(extra="forbid")

    period_key: str
    state: str
    date_from: date
    date_to: date
    unposted_dates: list[date]
    orphaned_dates: list[date]


class CloseResponse(BaseModel):
    """The close's answer: the period's state after the event, and the
    gaps as they stand — same two directions and the same scoping as
    `PeriodModel` (see its docstring / `gl_posting.CloseGaps`), so
    closing over either kind of gap is a visible choice."""

    model_config = ConfigDict(extra="forbid")

    period_key: str
    state: str
    unposted_dates: list[date]
    orphaned_dates: list[date]


class ReopenBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str


class PostBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    property_id: str
    date_from: date
    date_to: date


class PostOutcomeModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    business_date: date
    source_type: str
    # Annotated with the engine's own Literal, so the admitted set can
    # never drift from `gl_posting.OutcomeStatus` — the authority.
    status: gl_posting.OutcomeStatus
    # `gl_posting.PostOutcome.entry_id`, copied through whole: the entry
    # the outcome names, or None when it names none.
    entry_id: int | None
    message: str | None


class TrialBalanceLineModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_code: str
    name: str
    account_type: str
    debits: str
    credits: str


class TrialBalanceModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    property_id: str
    period_key: str
    date_from: date
    date_to: date
    lines: list[TrialBalanceLineModel]
    total_debits: str
    total_credits: str


class JournalLineModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    line_id: int
    account_code: str
    account_name: str
    # Annotated with the engine's own Literal, so the admitted pair can
    # never drift from `gl_posting.Posting` — the authority (the
    # `PostOutcomeModel.status` shape); ck_journal_line_posting is the DB
    # wall for the same pair.
    posting: gl_posting.Posting
    amount: str
    memo: str | None
    fact_id: int | None
    pms_trx_code: str | None
    pms_trx_desc: str | None
    source_file: str | None


class JournalEntryModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entry_id: int
    business_date: date
    source_type: str
    memo: str | None
    reversal_of: int | None
    posted_by: str
    posted_at: datetime
    lines: list[JournalLineModel]


class JournalEntriesModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    property_id: str
    period_key: str
    account_code: str
    entries: list[JournalEntryModel]


# --- The chart ---------------------------------------------------------------


@router.get("/accounts")
def get_accounts(request: Request) -> list[AccountModel]:
    """The org's whole chart, inactive rows included — the management
    surface needs to show what a deactivation hid. Org scoping is the
    session's (GlAccount is OrgScoped; both L2 walls confine the read)."""
    with _session(request) as session:
        rows = session.scalars(
            select(GlAccount).order_by(GlAccount.account_code)
        ).all()
        return [
            AccountModel(
                account_code=row.account_code,
                name=row.name,
                account_type=row.account_type,
                system_role=row.system_role,
                usali_schedule_id=row.usali_schedule_id,
                is_active=row.is_active,
                statutory_account_code=row.statutory_account_code,
                tax_code=row.tax_code,
            )
            for row in rows
        ]


@router.put("/accounts/{account_code}", status_code=204)
def put_account(
    account_code: str,
    body: AccountPut,
    request: Request,
    principal: Principal = Depends(require_gl_admin),
) -> Response:
    """Upsert one chart row: a full replace of the editable fields, and
    the row is created when absent (an org extension beyond the seeded
    template). Deactivating a role-bearing account is refused HERE — the
    D-OH27.2 enforcement point GlAccount's docstring names: the posting
    engine resolves structural accounts by `system_role`, so hiding the
    role's carrier would break the next post, not this request."""
    del principal  # the gate is the point; GlAccount carries no actor column
    if body.account_type not in _ACCOUNT_TYPES:
        raise HTTPException(
            status_code=422,
            detail=f"account_type must be one of {sorted(_ACCOUNT_TYPES)}",
        )
    with _session(request) as session:
        row = session.scalar(
            select(GlAccount).where(GlAccount.account_code == account_code)
        )
        if row is not None and row.system_role is not None and not body.is_active:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"account {account_code} carries system role "
                    f"{row.system_role!r}; the posting engine resolves that "
                    "account by role, so it cannot be deactivated. Moving a "
                    "role is an operator action (no API assigns roles yet)"
                ),
            )
        statutory_code = (
            body.statutory_account_code.strip() or None
            if body.statutory_account_code is not None
            else None
        )
        tax_code = (
            body.tax_code.strip() or None
            if body.tax_code is not None
            else None
        )
        if row is None:
            # Read-then-add races a concurrent PUT of the same code (a PK
            # violation, 500) — accepted for this low-concurrency admin
            # surface; `integrations_api._store_credential`'s
            # on_conflict_do_update is the upgrade path if it ever matters.
            session.add(
                GlAccount(
                    org_id=current_org_id(session),
                    account_code=account_code,
                    name=body.name,
                    account_type=body.account_type,
                    is_active=body.is_active,
                    statutory_account_code=statutory_code,
                    tax_code=tax_code,
                )
            )
        else:
            row.name = body.name
            row.account_type = body.account_type
            row.is_active = body.is_active
            row.statutory_account_code = statutory_code
            row.tax_code = tax_code
        session.commit()
    return Response(status_code=204)


# --- Periods -----------------------------------------------------------------


@router.get("/periods")
def get_periods(
    request: Request,
    property_id: str = Query(alias="property"),
    fiscal_year: int | None = Query(default=None),
) -> list[PeriodModel]:
    """Every period of one fiscal year (default: the year containing
    today), each with its derived state and both gap directions —
    `period_state` and `period_gaps`, the same derivations close uses,
    so this listing and the close can never name different gaps."""
    with _session(request) as session:

        def _list() -> list[PeriodModel]:
            cfg = fiscal.require_config(fiscal.config_for(session, property_id))
            year = fiscal_year
            if year is None:
                today_key = fiscal.period_containing(cfg, date.today())
                year = int(today_key.split("-P")[0])
            out: list[PeriodModel] = []
            for key, start, end in fiscal.periods_in_year(cfg, year):
                gaps = gl_posting.period_gaps(
                    session, property_id=property_id, period_key=key
                )
                out.append(
                    PeriodModel(
                        period_key=key,
                        state=gl_posting.period_state(session, property_id, key),
                        date_from=start,
                        date_to=end,
                        unposted_dates=gaps.unposted,
                        orphaned_dates=gaps.orphaned,
                    )
                )
            return out

        return _run(_list)


@router.put("/periods/{period_key}/close")
def close_period(
    period_key: str,
    request: Request,
    property_id: str = Query(alias="property"),
    principal: Principal = Depends(require_gl_admin),
) -> CloseResponse:
    """Close one period (idempotent — `gl_posting.close_period`), and
    answer with the gaps so closing over either kind is a visible choice."""
    with _session(request) as session:
        gaps = _run(
            lambda: gl_posting.close_period(
                session,
                property_id=property_id,
                period_key=period_key,
                actor=principal.subject,
            )
        )
        state = gl_posting.period_state(session, property_id, period_key)
        session.commit()
    return CloseResponse(
        period_key=period_key,
        state=state,
        unposted_dates=gaps.unposted,
        orphaned_dates=gaps.orphaned,
    )


@router.put("/periods/{period_key}/reopen", status_code=204)
def reopen_period(
    period_key: str,
    body: ReopenBody,
    request: Request,
    property_id: str = Query(alias="property"),
    principal: Principal = Depends(require_gl_admin),
) -> Response:
    """Reopen one period (idempotent). An empty reason is refused —
    `gl_posting.reopen_period`'s ValueError, mapped to 422 by `_run`."""
    with _session(request) as session:
        _run(
            lambda: gl_posting.reopen_period(
                session,
                property_id=property_id,
                period_key=period_key,
                actor=principal.subject,
                reason=body.reason,
            )
        )
        session.commit()
    return Response(status_code=204)


# --- Posting -----------------------------------------------------------------


@router.post("/post")
def post_range(
    body: PostBody,
    request: Request,
    principal: Principal = Depends(require_gl_admin),
) -> list[PostOutcomeModel]:
    """Post (or re-post) every source for each date in the range — the
    CLI `gl-post` loop behind HTTP: dates x `POSTING_SOURCES` through
    `post_and_record`, one commit at the end. No chart is not an error
    here: `post_and_record` decides that per grain and answers "skipped",
    so the caller sees honest per-grain statuses either way."""
    if body.date_from > body.date_to:
        raise HTTPException(
            status_code=422,
            detail=f"{body.date_from.isoformat()} is after {body.date_to.isoformat()}",
        )
    if (body.date_to - body.date_from).days > 400:
        raise HTTPException(
            status_code=422,
            detail=(
                "date range exceeds 400 days; run larger backfills through "
                "the CLI (usali gl-post)"
            ),
        )
    outcomes: list[PostOutcomeModel] = []
    with _session(request) as session:
        # The property-existence AND calendar gate in one call: a property
        # with no FiscalCalendar row — which a nonexistent property can
        # never have — is a 422 here, the same refusal the GET endpoints
        # give. Without it, `post_and_record`'s failure ledger would try
        # to insert a row for the bogus property and die on
        # fk_gl_posting_ledger_property_org as a 500.
        _run(
            lambda: gl_posting.period_key_for(
                session, body.property_id, body.date_from
            )
        )
        day = body.date_from
        while day <= body.date_to:
            for source in gl_posting.POSTING_SOURCES:
                out = gl_posting.post_and_record(
                    session,
                    property_id=body.property_id,
                    business_date=day,
                    source_type=source.source_type,
                    actor=principal.subject,
                )
                outcomes.append(
                    PostOutcomeModel(
                        business_date=day,
                        source_type=source.source_type,
                        status=out.status,
                        entry_id=out.entry_id,
                        message=out.message,
                    )
                )
            day += timedelta(days=1)
        session.commit()
    return outcomes


# --- The trial balance -------------------------------------------------------


@router.get("/trial-balance")
def get_trial_balance(
    request: Request,
    property_id: str = Query(alias="property"),
    period: str = Query(),
) -> TrialBalanceModel:
    """`reporting.trial_balance`, field-for-field; Decimals as strings."""
    with _session(request) as session:
        report = _run(
            lambda: reporting.trial_balance(
                session, property_id=property_id, period_key=period
            )
        )
    return TrialBalanceModel(
        property_id=report.property_id,
        period_key=report.period_key,
        date_from=report.date_from,
        date_to=report.date_to,
        lines=[
            TrialBalanceLineModel(
                account_code=line.account_code,
                name=line.name,
                account_type=line.account_type,
                debits=str(line.debits),
                credits=str(line.credits),
            )
            for line in report.lines
        ],
        total_debits=str(report.total_debits),
        total_credits=str(report.total_credits),
    )


# --- Journal-entry drill-through ---------------------------------------------


@router.get("/entries")
def get_entries(
    request: Request,
    property_id: str = Query(alias="property"),
    period: str = Query(),
    account_code: str = Query(alias="account"),
) -> JournalEntriesModel:
    """`reporting.journal_entries`, field-for-field; Decimals as strings.
    An account with no lines in the period is an empty list, not an error
    (the query's own contract — see its docstring)."""
    with _session(request) as session:
        entries = _run(
            lambda: reporting.journal_entries(
                session,
                property_id=property_id,
                period_key=period,
                account_code=account_code,
            )
        )
    return JournalEntriesModel(
        property_id=property_id,
        period_key=period,
        account_code=account_code,
        entries=[
            JournalEntryModel(
                entry_id=entry.entry_id,
                business_date=entry.business_date,
                source_type=entry.source_type,
                memo=entry.memo,
                reversal_of=entry.reversal_of,
                posted_by=entry.posted_by,
                posted_at=entry.posted_at,
                lines=[
                    JournalLineModel(
                        line_id=line.line_id,
                        account_code=line.account_code,
                        account_name=line.account_name,
                        # Narrowing the column's str to the pair
                        # ck_journal_line_posting enforces on it.
                        posting=cast(gl_posting.Posting, line.posting),
                        amount=str(line.amount),
                        memo=line.memo,
                        fact_id=line.fact_id,
                        pms_trx_code=line.pms_trx_code,
                        pms_trx_desc=line.pms_trx_desc,
                        source_file=line.source_file,
                    )
                    for line in entry.lines
                ],
            )
            for entry in entries
        ],
    )


# --- DATEV EXTF Category 21 export -------------------------------------------


def _all_periods_closed(
    session: Session,
    cfg: fiscal.FiscalConfig,
    property_id: str,
    date_from: date,
    date_to: date,
) -> bool:
    """Return True iff every fiscal period intersecting `[date_from, date_to]` is closed."""
    start_key = fiscal.period_containing(cfg, date_from)
    end_key = fiscal.period_containing(cfg, date_to)
    if start_key == end_key:
        return gl_posting.period_state(session, property_id, start_key) == "closed"

    start_fy = int(start_key.split("-P")[0])
    end_fy = int(end_key.split("-P")[0])
    matched_any = False
    for fy in range(start_fy, end_fy + 1):
        for key, p_start, p_end in fiscal.periods_in_year(cfg, fy):
            if p_end < date_from or p_start > date_to:
                continue
            matched_any = True
            if gl_posting.period_state(session, property_id, key) != "closed":
                return False
    return matched_any


@router.get("/export/datev-extf")
def export_datev_extf(
    request: Request,
    property_id: str = Query(alias="property"),
    period: str | None = Query(default=None),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    consultant_number: str | None = Query(default=None),
    client_number: str | None = Query(default=None),
    principal: Principal = Depends(require_operator),
) -> Response:
    """Export posted GL journal entries as official DATEV EXTF 700 Category 21 CSV."""
    if period is not None and (date_from is not None or date_to is not None):
        raise HTTPException(
            status_code=422,
            detail="specify either 'period' or both 'date_from' and 'date_to', not both",
        )
    if period is None and (date_from is None or date_to is None):
        raise HTTPException(
            status_code=422,
            detail="provide either 'period' (YYYY-Pnn) or both 'date_from' and 'date_to'",
        )
    if date_from is not None and date_to is not None and date_from > date_to:
        raise HTTPException(
            status_code=422,
            detail=f"{date_from.isoformat()} is after {date_to.isoformat()}",
        )

    with _session(request) as session:
        _require_readable_property(session, resolve_scope(principal, session), property_id)

        if period is not None:
            def _resolve_period_bounds() -> tuple[date, date, date, bool]:
                cfg = fiscal.require_config(fiscal.config_for(session, property_id))
                p_start, p_end = fiscal.resolve_period(cfg, period)
                fy = int(period.split("-P")[0])
                fy_start, _ = fiscal.resolve_period(cfg, f"{fy}-P01")
                closed = gl_posting.period_state(session, property_id, period) == "closed"
                return p_start, p_end, fy_start, closed

            resolved_from, resolved_to, fy_start, is_closed = _run(_resolve_period_bounds)
        else:
            assert date_from is not None and date_to is not None
            resolved_from, resolved_to = date_from, date_to
            cfg = fiscal.config_for(session, property_id)
            if cfg is not None:
                start_pk = fiscal.period_containing(cfg, resolved_from)
                fy = int(start_pk.split("-P")[0])
                fy_start, _ = fiscal.resolve_period(cfg, f"{fy}-P01")
                is_closed = _all_periods_closed(
                    session, cfg, property_id, resolved_from, resolved_to
                )
            else:
                fy_start = date(resolved_from.year, 1, 1)
                is_closed = False

        prop = session.get(Property, property_id)
        currency = prop.currency if prop is not None else "EUR"

        cred = session.scalar(
            select(OrgIntegrationCredential).where(
                OrgIntegrationCredential.integration == "accounting",
                OrgIntegrationCredential.provider == "datev_extf",
            )
        )
        cred_consultant, cred_client = datev_extf.parse_datev_company_id(
            cred.company_id if cred is not None else None
        )
        resolved_consultant = (
            consultant_number.strip()
            if consultant_number is not None and consultant_number.strip()
            else cred_consultant
        )
        resolved_client = (
            client_number.strip()
            if client_number is not None and client_number.strip()
            else cred_client
        )

        je_rows = session.scalars(
            select(JournalEntry)
            .where(
                JournalEntry.property_id == property_id,
                JournalEntry.business_date >= resolved_from,
                JournalEntry.business_date <= resolved_to,
            )
            .order_by(JournalEntry.business_date.asc(), JournalEntry.entry_id.asc())
        ).all()

        entry_ids = [je.entry_id for je in je_rows]
        lines_by_entry: dict[int, list[JournalLine]] = defaultdict(list)
        if entry_ids:
            jl_rows = session.scalars(
                select(JournalLine)
                .where(JournalLine.entry_id.in_(entry_ids))
                .order_by(JournalLine.entry_id.asc(), JournalLine.line_id.asc())
            ).all()
            for jl in jl_rows:
                lines_by_entry[jl.entry_id].append(jl)

        accounts_by_code = {
            acct.account_code: acct
            for acct in session.scalars(select(GlAccount)).all()
        }

        export_entries: list[datev_extf.DatevJournalEntry] = []
        for je in je_rows:
            mapped_lines: list[datev_extf.DatevJournalLine] = []
            for jl in lines_by_entry.get(je.entry_id, []):
                acct = accounts_by_code.get(jl.account_code)
                mapped_lines.append(
                    datev_extf.DatevJournalLine(
                        line_id=jl.line_id,
                        account_code=jl.account_code,
                        statutory_account_code=(
                            acct.statutory_account_code if acct is not None else None
                        ),
                        tax_code=acct.tax_code if acct is not None else None,
                        posting=cast(Literal["Debit", "Credit"], jl.posting),
                        amount=Decimal(str(jl.amount)),
                        memo=jl.memo,
                    )
                )
            export_entries.append(
                datev_extf.DatevJournalEntry(
                    entry_id=je.entry_id,
                    business_date=je.business_date,
                    source_type=je.source_type,
                    memo=je.memo,
                    reversal_of=je.reversal_of,
                    lines=tuple(mapped_lines),
                )
            )

        csv_bytes, safe_filename = _run(
            lambda: datev_extf.render_datev_extf(
                export_entries,
                property_id=property_id,
                date_from=resolved_from,
                date_to=resolved_to,
                fiscal_year_start=fy_start,
                currency=currency,
                consultant_number=resolved_consultant,
                client_number=resolved_client,
                is_closed=is_closed,
                period_label=period,
            )
        )

    return Response(
        content=csv_bytes,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{safe_filename}"'},
    )
