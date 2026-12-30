"""Bank connection lifecycle, audited sync, deterministic matching, and
derived period reconciliation (OH-28 / ADR-012).

Security invariants:
- Access tokens live encrypted at rest (`BankConnection.access_token`) and are
  never returned or logged.
- Disconnecting calls `provider.remove_item(access_token)` BEFORE deleting the
  DB row so a failed revocation never leaves a live grant behind (ADR-012 §2).
- Every sync writes an `AuditEvent` (`bank_sync`, ADR-012 §3); connect,
  disconnect, account linking, and match/unmatch/exclude writes are audited.
- Payroll debit matching reads ONLY department-aggregated `UsaliActualLaborFact`
  totals — never per-employee `PayRunLine` PII.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from usali import fiscal, gl_posting
from usali.bank_provider import BankFeedProvider
from usali.models import (
    BANK_MATCH_KINDS,
    AuditEvent,
    BankAccount,
    BankConnection,
    BankMatch,
    BankTransaction,
    GlAccount,
    JournalEntry,
    JournalLine,
    PayRun,
    Property,
    UsaliActualLaborFact,
    UsaliFinancialFact,
)
from usali.reporting import SETTLEMENTS_MAJOR

_SETTLEMENT_LAG_DAYS = 4
_PAYROLL_WINDOW_DAYS = 3
_GL_WINDOW_DAYS = 4
_MAX_SYNC_PAGES = 20
_ZERO = Decimal("0")
_CENTS = Decimal("0.01")


class BankStateConflict(Exception):
    """Operational state conflict (HTTP 409) — e.g. already matched or unlinked."""


@dataclass(frozen=True)
class MatchCandidate:
    match_kind: str
    target_ref: str
    label: str
    business_date: date
    amount: Decimal


@dataclass(frozen=True)
class SyncResult:
    connection_id: int
    added: int
    modified: int
    removed: int
    auto_matched: int
    cursor: str


@dataclass(frozen=True)
class ReconciliationSummary:
    bank_account_id: int
    property_id: str
    gl_account_code: str
    period_key: str
    period_start: date
    period_end: date
    bank_balance: Decimal
    gl_book_balance: Decimal
    variance: Decimal
    matched_count: int
    matched_net: Decimal
    unmatched_count: int
    unmatched_net: Decimal
    excluded_count: int
    pending_count: int
    reconciled: bool


def _audit(
    session: Session, actor: str, action: str, resource_type: str, resource_id: str
) -> None:
    session.add(
        AuditEvent(
            actor_subject=actor,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id[:100],
        )
    )


def _q2(value: Decimal) -> Decimal:
    return value.quantize(_CENTS)


def _norm_currency(code: str | None) -> str:
    clean = (code or "USD").strip().upper()
    return clean if len(clean) == 3 and clean.isalpha() else "USD"


def connect_bank(
    session: Session,
    provider: BankFeedProvider,
    *,
    public_token: str,
    institution_name: str | None,
    actor: str,
) -> tuple[BankConnection, list[BankAccount]]:
    """Exchange a public token, store the encrypted access token, and fetch accounts.

    Does NOT commit; caller owns the transaction boundary.
    """
    token_clean = public_token.strip()
    if not token_clean:
        raise ValueError("public_token must not be blank")

    exchanged = provider.exchange_public_token(token_clean)
    provider_accounts = provider.get_accounts(exchanged.access_token)
    now = datetime.now(UTC)

    inst = (institution_name or "").strip() or exchanged.institution_name
    conn = BankConnection(
        provider=provider.provider_name,
        institution_name=inst[:120],
        external_item_id=exchanged.item_id[:120],
        access_token=exchanged.access_token,
        sync_cursor=None,
        connected_at=now,
        connected_by=actor,
        last_synced_at=None,
    )
    session.add(conn)
    session.flush()

    accounts: list[BankAccount] = []
    for pa in provider_accounts:
        acct = BankAccount(
            connection_id=conn.connection_id,
            external_account_id=pa.external_account_id[:120],
            name=pa.name[:120],
            mask=pa.mask[-4:] if pa.mask else None,
            subtype=pa.subtype[:40] if pa.subtype else None,
            currency=_norm_currency(pa.currency),
            current_balance=pa.current_balance,
            balance_as_of=now,
        )
        session.add(acct)
        accounts.append(acct)
    session.flush()

    _audit(session, actor, "bank_connected", "bank_connection", str(conn.connection_id))
    return conn, accounts


def disconnect_bank(
    session: Session,
    provider: BankFeedProvider,
    *,
    connection_id: int,
    actor: str,
) -> None:
    """Revoke the aggregator token at the provider BEFORE deleting the DB row
    (ADR-012 §2). A provider refusal leaves the row intact so no live grant is
    orphaned."""
    conn = session.get(BankConnection, connection_id)
    if conn is None:
        raise LookupError(f"bank connection {connection_id} not found")

    provider.remove_item(conn.access_token)
    _audit(session, actor, "bank_disconnected", "bank_connection", str(connection_id))
    session.delete(conn)
    session.flush()


def link_bank_account(
    session: Session,
    *,
    bank_account_id: int,
    property_id: str | None,
    gl_account_code: str | None,
    actor: str,
) -> BankAccount:
    acct = session.get(BankAccount, bank_account_id)
    if acct is None:
        raise LookupError(f"bank account {bank_account_id} not found")

    clean_prop = (property_id or "").strip() or None
    clean_gl = (gl_account_code or "").strip() or None

    if clean_prop is not None:
        prop = session.get(Property, clean_prop)
        if prop is None:
            raise ValueError(f"property {clean_prop!r} does not exist in this organization")

    if clean_gl is not None and gl_posting.has_active_chart(session):
        gl_acct = session.execute(
            select(GlAccount).where(
                GlAccount.account_code == clean_gl,
                GlAccount.is_active.is_(True),
            )
        ).scalar_one_or_none()
        if gl_acct is None:
            raise ValueError(
                f"gl_account_code {clean_gl!r} is not an active account in this "
                "organization's chart of accounts"
            )

    acct.property_id = clean_prop
    acct.gl_account_code = clean_gl
    _audit(session, actor, "bank_account_linked", "bank_account", str(bank_account_id))
    session.flush()
    return acct


def _used_target_refs(session: Session) -> set[str]:
    return set(session.scalars(select(BankMatch.target_ref)))


def suggest_candidates(
    session: Session,
    *,
    acct: BankAccount,
    txn: BankTransaction,
    used_refs: set[str] | None = None,
) -> list[MatchCandidate]:
    """Deterministic exact-amount candidates for one bank transaction.

    Requires `acct.property_id` (and optionally `acct.gl_account_code`) to be
    linked. Never guesses on approximate amounts — only exact cent-equal
    candidates within the bounded settlement/posting window are returned.
    """
    if acct.property_id is None:
        return []
    already_used = _used_target_refs(session) if used_refs is None else used_refs
    target_abs = _q2(abs(Decimal(str(txn.amount))))
    candidates: list[MatchCandidate] = []
    seen_refs: set[str] = set()

    def _add(c: MatchCandidate) -> None:
        if c.target_ref in already_used or c.target_ref in seen_refs:
            return
        seen_refs.add(c.target_ref)
        candidates.append(c)

    if Decimal(str(txn.amount)) > _ZERO:
        # 1. PMS settlements (stored negative in UsaliFinancialFact -> compare abs).
        lo = txn.posted_date - timedelta(days=_SETTLEMENT_LAG_DAYS)
        hi = txn.posted_date
        facts = (
            session.execute(
                select(UsaliFinancialFact).where(
                    UsaliFinancialFact.property_id == acct.property_id,
                    UsaliFinancialFact.usali_major_category == SETTLEMENTS_MAJOR,
                    UsaliFinancialFact.business_date >= lo,
                    UsaliFinancialFact.business_date <= hi,
                )
            )
            .scalars()
            .all()
        )
        # Single settlement line match + per-day Credit Card batch sum match.
        by_day_cc: dict[date, Decimal] = {}
        for f in facts:
            amt = _q2(abs(Decimal(str(f.amount))))
            if amt == target_abs:
                _add(
                    MatchCandidate(
                        match_kind="pms_settlement",
                        target_ref=f"settlement:{acct.property_id}:{f.business_date.isoformat()}:fact:{f.fact_id}",
                        label=f"PMS settlement · {f.usali_line_item} ({f.business_date.isoformat()})",
                        business_date=f.business_date,
                        amount=amt,
                    )
                )
            if f.usali_sub_category == "Credit Card":
                by_day_cc[f.business_date] = by_day_cc.get(f.business_date, _ZERO) + amt
        for bdate, cc_total in sorted(by_day_cc.items()):
            if _q2(cc_total) == target_abs:
                _add(
                    MatchCandidate(
                        match_kind="pms_settlement",
                        target_ref=f"settlement:{acct.property_id}:{bdate.isoformat()}:credit_card_batch",
                        label=f"PMS Credit Card batch ({bdate.isoformat()})",
                        business_date=bdate,
                        amount=_q2(cc_total),
                    )
                )
    else:
        # 2. Payroll debits from processed PayRuns (aggregate UsaliActualLaborFact only — no PII).
        lo = txn.posted_date - timedelta(days=_PAYROLL_WINDOW_DAYS)
        hi = txn.posted_date + timedelta(days=_PAYROLL_WINDOW_DAYS)
        runs = (
            session.execute(
                select(PayRun).where(
                    PayRun.property_id == acct.property_id,
                    PayRun.status == "processed",
                    PayRun.check_date >= lo,
                    PayRun.check_date <= hi,
                )
            )
            .scalars()
            .all()
        )
        for run in runs:
            totals = session.execute(
                select(
                    func.coalesce(func.sum(UsaliActualLaborFact.gross), _ZERO),
                    func.coalesce(func.sum(UsaliActualLaborFact.employer_burden), _ZERO),
                ).where(UsaliActualLaborFact.pay_run_id == run.pay_run_id)
            ).one()
            gross = Decimal(str(totals[0]))
            burden = Decimal(str(totals[1]))
            total_debit = _q2(gross + burden)
            if total_debit == target_abs or _q2(gross) == target_abs:
                _add(
                    MatchCandidate(
                        match_kind="payroll_debit",
                        target_ref=f"pay_run:{run.pay_run_id}",
                        label=(
                            f"Payroll run #{run.pay_run_id} "
                            f"({run.period_start.isoformat()}..{run.period_end.isoformat()})"
                        ),
                        business_date=run.check_date,
                        amount=target_abs,
                    )
                )

    # 3. Posted GL journal lines touching this bank account's linked GL code.
    if acct.gl_account_code is not None:
        lo_gl = txn.posted_date - timedelta(days=_GL_WINDOW_DAYS)
        hi_gl = txn.posted_date + timedelta(days=_GL_WINDOW_DAYS)
        want_posting = "Debit" if Decimal(str(txn.amount)) > _ZERO else "Credit"
        reversed_ids = set(
            session.scalars(
                select(JournalEntry.reversal_of).where(JournalEntry.reversal_of.is_not(None))
            )
        )
        rows = session.execute(
            select(JournalEntry, JournalLine)
            .join(JournalLine, JournalLine.entry_id == JournalEntry.entry_id)
            .where(
                JournalEntry.property_id == acct.property_id,
                JournalEntry.reversal_of.is_(None),
                JournalEntry.business_date >= lo_gl,
                JournalEntry.business_date <= hi_gl,
                JournalLine.account_code == acct.gl_account_code,
                JournalLine.posting == want_posting,
            )
        ).all()
        for entry, line in rows:
            if entry.entry_id in reversed_ids:
                continue
            amt = _q2(Decimal(str(line.amount)))
            if amt == target_abs:
                _add(
                    MatchCandidate(
                        match_kind="journal_entry",
                        target_ref=f"je:{entry.entry_id}",
                        label=f"GL entry #{entry.entry_id} ({entry.source_type}, {entry.business_date.isoformat()})",
                        business_date=entry.business_date,
                        amount=amt,
                    )
                )

    return candidates


def auto_match_account(
    session: Session, *, acct: BankAccount, actor: str
) -> int:
    """Auto-match unambiguous exact candidates for all posted, unmatched
    transactions on `acct`. Ambiguous (>1 candidate) transactions stay
    unmatched for human review."""
    if acct.property_id is None:
        return 0
    txns = (
        session.execute(
            select(BankTransaction)
            .where(
                BankTransaction.bank_account_id == acct.bank_account_id,
                BankTransaction.status == "unmatched",
                BankTransaction.pending.is_(False),
            )
            .order_by(BankTransaction.posted_date, BankTransaction.bank_txn_id)
        )
        .scalars()
        .all()
    )
    used_refs = _used_target_refs(session)
    matched = 0
    now = datetime.now(UTC)
    for txn in txns:
        cands = suggest_candidates(session, acct=acct, txn=txn, used_refs=used_refs)
        if len(cands) != 1:
            continue
        chosen = cands[0]
        session.add(
            BankMatch(
                bank_txn_id=txn.bank_txn_id,
                match_kind=chosen.match_kind,
                target_ref=chosen.target_ref,
                matched_amount=_q2(abs(Decimal(str(txn.amount)))),
                confidence="exact",
                matched_by=actor,
                matched_at=now,
                notes=chosen.label[:300],
            )
        )
        txn.status = "matched"
        used_refs.add(chosen.target_ref)
        matched += 1
    if matched:
        session.flush()
    return matched


def sync_connection(
    session: Session,
    provider: BankFeedProvider,
    *,
    connection_id: int,
    actor: str,
) -> SyncResult:
    """Pull balances and incremental transactions for one connection, writing
    an `AuditEvent` (ADR-012 §3) and running deterministic auto-matching."""
    conn = session.get(BankConnection, connection_id)
    if conn is None:
        raise LookupError(f"bank connection {connection_id} not found")

    now = datetime.now(UTC)
    provider_accounts = provider.get_accounts(conn.access_token)
    existing_accts = {
        a.external_account_id: a
        for a in session.execute(
            select(BankAccount).where(BankAccount.connection_id == conn.connection_id)
        ).scalars()
    }
    for pa in provider_accounts:
        acct = existing_accts.get(pa.external_account_id)
        if acct is None:
            acct = BankAccount(
                connection_id=conn.connection_id,
                external_account_id=pa.external_account_id[:120],
                name=pa.name[:120],
                mask=pa.mask[-4:] if pa.mask else None,
                subtype=pa.subtype[:40] if pa.subtype else None,
                currency=_norm_currency(pa.currency),
                current_balance=pa.current_balance,
                balance_as_of=now,
            )
            session.add(acct)
            session.flush()
            existing_accts[pa.external_account_id] = acct
        else:
            acct.name = pa.name[:120]
            acct.mask = pa.mask[-4:] if pa.mask else acct.mask
            acct.subtype = pa.subtype[:40] if pa.subtype else acct.subtype
            acct.currency = _norm_currency(pa.currency)
            acct.current_balance = pa.current_balance
            acct.balance_as_of = now

    cursor_before = conn.sync_cursor
    cursor = cursor_before
    added = modified = removed = 0
    for _ in range(_MAX_SYNC_PAGES):
        page = provider.sync_transactions(conn.access_token, cursor=cursor)
        for pt in page.added + page.modified:
            acct = existing_accts.get(pt.external_account_id)
            if acct is None:
                continue
            row = session.execute(
                select(BankTransaction).where(
                    BankTransaction.bank_account_id == acct.bank_account_id,
                    BankTransaction.external_txn_id == pt.external_txn_id,
                )
            ).scalar_one_or_none()
            if row is None:
                session.add(
                    BankTransaction(
                        bank_account_id=acct.bank_account_id,
                        external_txn_id=pt.external_txn_id[:120],
                        posted_date=pt.posted_date,
                        authorized_date=pt.authorized_date,
                        amount=pt.amount,
                        currency=_norm_currency(pt.currency),
                        name=pt.name[:200],
                        merchant_name=pt.merchant_name[:200] if pt.merchant_name else None,
                        category=pt.category[:100] if pt.category else None,
                        pending=pt.pending,
                        status="unmatched",
                    )
                )
                added += 1
            else:
                row.posted_date = pt.posted_date
                row.authorized_date = pt.authorized_date
                row.amount = pt.amount
                row.currency = _norm_currency(pt.currency)
                row.name = pt.name[:200]
                row.merchant_name = pt.merchant_name[:200] if pt.merchant_name else None
                row.category = pt.category[:100] if pt.category else None
                row.pending = pt.pending
                modified += 1
        if page.removed_ids:
            acct_ids = [a.bank_account_id for a in existing_accts.values()]
            if acct_ids:
                to_remove = (
                    session.execute(
                        select(BankTransaction).where(
                            BankTransaction.bank_account_id.in_(acct_ids),
                            BankTransaction.external_txn_id.in_(page.removed_ids),
                            BankTransaction.status == "unmatched",
                        )
                    )
                    .scalars()
                    .all()
                )
                for tr in to_remove:
                    session.delete(tr)
                    removed += 1
        cursor = page.next_cursor
        if not page.has_more:
            break

    conn.sync_cursor = cursor
    conn.last_synced_at = now
    session.flush()

    _audit(
        session,
        actor,
        "bank_sync",
        "bank_connection",
        f"{connection_id}:{cursor_before or 'initial'}->{cursor or ''}",
    )

    auto_matched = 0
    for acct in existing_accts.values():
        auto_matched += auto_match_account(session, acct=acct, actor=actor)

    return SyncResult(
        connection_id=connection_id,
        added=added,
        modified=modified,
        removed=removed,
        auto_matched=auto_matched,
        cursor=cursor or "",
    )


def match_transaction(
    session: Session,
    *,
    bank_txn_id: int,
    match_kind: str,
    target_ref: str,
    notes: str | None,
    actor: str,
) -> BankMatch:
    if match_kind not in BANK_MATCH_KINDS:
        raise ValueError(f"match_kind must be one of {list(BANK_MATCH_KINDS)}")
    ref = target_ref.strip()
    if not ref or len(ref) > 200:
        raise ValueError("target_ref must be 1..200 characters")
    clean_notes = (notes or "").strip()[:300] or None

    txn = session.get(BankTransaction, bank_txn_id)
    if txn is None:
        raise LookupError(f"bank transaction {bank_txn_id} not found")
    if txn.status != "unmatched":
        raise BankStateConflict(
            f"bank transaction {bank_txn_id} is {txn.status!r}; unmatch it first"
        )

    match = BankMatch(
        bank_txn_id=txn.bank_txn_id,
        match_kind=match_kind,
        target_ref=ref,
        matched_amount=_q2(abs(Decimal(str(txn.amount)))),
        confidence="manual",
        matched_by=actor,
        matched_at=datetime.now(UTC),
        notes=clean_notes,
    )
    session.add(match)
    txn.status = "matched"
    txn.excluded_reason = None
    _audit(session, actor, "bank_txn_matched", "bank_transaction", str(bank_txn_id))
    session.flush()
    return match


def unmatch_transaction(
    session: Session, *, bank_txn_id: int, actor: str
) -> BankTransaction:
    txn = session.get(BankTransaction, bank_txn_id)
    if txn is None:
        raise LookupError(f"bank transaction {bank_txn_id} not found")
    existing = session.execute(
        select(BankMatch).where(BankMatch.bank_txn_id == bank_txn_id)
    ).scalar_one_or_none()
    if existing is not None:
        session.delete(existing)
    txn.status = "unmatched"
    txn.excluded_reason = None
    _audit(session, actor, "bank_txn_unmatched", "bank_transaction", str(bank_txn_id))
    session.flush()
    return txn


def exclude_transaction(
    session: Session, *, bank_txn_id: int, reason: str, actor: str
) -> BankTransaction:
    clean_reason = reason.strip()
    if not clean_reason or len(clean_reason) > 300:
        raise ValueError("reason must be 1..300 characters")
    txn = session.get(BankTransaction, bank_txn_id)
    if txn is None:
        raise LookupError(f"bank transaction {bank_txn_id} not found")
    if txn.status == "matched":
        raise BankStateConflict(
            f"bank transaction {bank_txn_id} is matched; unmatch it before excluding"
        )
    txn.status = "excluded"
    txn.excluded_reason = clean_reason
    _audit(session, actor, "bank_txn_excluded", "bank_transaction", str(bank_txn_id))
    session.flush()
    return txn


def reconciliation_status(
    session: Session, *, bank_account_id: int, period_key: str
) -> ReconciliationSummary:
    """Derived reconciliation status for one linked bank account over one
    fiscal period."""
    acct = session.get(BankAccount, bank_account_id)
    if acct is None:
        raise LookupError(f"bank account {bank_account_id} not found")
    if acct.property_id is None or acct.gl_account_code is None:
        raise BankStateConflict(
            f"bank account {bank_account_id} must be linked to a property and GL account first"
        )

    cfg = fiscal.require_config(fiscal.config_for(session, acct.property_id))
    start, end = fiscal.resolve_period(cfg, period_key)

    # GL book balance (normal debit asset balance) through period end.
    gl_rows = session.execute(
        select(JournalLine.posting, func.coalesce(func.sum(JournalLine.amount), _ZERO))
        .join(JournalEntry, JournalEntry.entry_id == JournalLine.entry_id)
        .where(
            JournalEntry.property_id == acct.property_id,
            JournalEntry.business_date <= end,
            JournalLine.account_code == acct.gl_account_code,
        )
        .group_by(JournalLine.posting)
    ).all()
    debits = _ZERO
    credits = _ZERO
    for posting, total in gl_rows:
        if posting == "Debit":
            debits += Decimal(str(total))
        else:
            credits += Decimal(str(total))
    gl_balance = _q2(debits - credits)
    bank_balance = _q2(Decimal(str(acct.current_balance)))
    variance = _q2(bank_balance - gl_balance)

    txns = (
        session.execute(
            select(BankTransaction).where(
                BankTransaction.bank_account_id == acct.bank_account_id,
                BankTransaction.posted_date >= start,
                BankTransaction.posted_date <= end,
            )
        )
        .scalars()
        .all()
    )
    matched_count = unmatched_count = excluded_count = pending_count = 0
    matched_net = _ZERO
    unmatched_net = _ZERO
    for t in txns:
        amt = Decimal(str(t.amount))
        if t.pending:
            pending_count += 1
        if t.status == "matched":
            matched_count += 1
            matched_net += amt
        elif t.status == "excluded":
            excluded_count += 1
        else:
            unmatched_count += 1
            unmatched_net += amt

    reconciled = unmatched_count == 0 and pending_count == 0 and variance == _ZERO
    return ReconciliationSummary(
        bank_account_id=acct.bank_account_id,
        property_id=acct.property_id,
        gl_account_code=acct.gl_account_code,
        period_key=period_key,
        period_start=start,
        period_end=end,
        bank_balance=bank_balance,
        gl_book_balance=gl_balance,
        variance=variance,
        matched_count=matched_count,
        matched_net=_q2(matched_net),
        unmatched_count=unmatched_count,
        unmatched_net=_q2(unmatched_net),
        excluded_count=excluded_count,
        pending_count=pending_count,
        reconciled=reconciled,
    )
