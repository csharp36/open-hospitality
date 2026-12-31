"""CPA / Accountant Reconciliation Pack service (pure + DB read-only engine).

Produces the 4 accountant-ready reconciliation schedules over `[from_date, to_date]`
for a single property:
1. Customer-wise AR Activity Roll-Forward (`Opening + Charges - Collections +/- Adjustments = Closing`)
   tied out to the GL AR Control (`ar_clearing` / `1200`) balance and PMS AR Ledger fact.
2. Collections Breakdown by Tender (Cash, Check, Bank Transfer / EFT, Visa, MasterCard,
   American Express, Discover, Other Credit Card, Direct Bill / City Ledger, Other) by month
   and period total, alongside matched bank inflows.
3. Detailed Bank Account Ledger (chronological deposits, withdrawals, running balance,
   cleared/matched status, and linked GL/PMS reference per bank account).
4. Uncleared & Stale Deposits Aging (book-side deposits in transit on cash/card clearing
   accounts AND bank-side unmatched inflows, aged as of `to_date`, classified into
   `cash_pending_deposit`, `card_ota_settlement_timing`, or `unclassified_bank_deposit`).

All monetary arithmetic uses exact `Decimal` (2dp formatted via `_fmt` on JSON wire).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from usali import gl_posting, reporting
from usali.models import (
    ArAccount,
    ArInvoice,
    ArReceipt,
    BankAccount,
    BankMatch,
    BankTransaction,
    JournalEntry,
    JournalLine,
    Property,
    UsaliFinancialFact,
    UsaliLedgerBalanceFact,
)

_ZERO = Decimal("0")
_Q2 = Decimal("0.01")

_TENDER_ORDER: dict[str, int] = {
    "Cash": 0,
    "Check": 1,
    "Bank Transfer / EFT": 2,
    "Visa": 3,
    "MasterCard": 4,
    "American Express": 5,
    "Discover": 6,
    "Other Credit Card": 7,
    "Direct Bill / City Ledger": 8,
    "Other / Adjustments": 9,
}

_CARD_OTA_KEYWORDS: tuple[str, ...] = (
    "visa",
    "mastercard",
    "master card",
    "amex",
    "american express",
    "discover",
    "credit card",
    "stripe",
    "adyen",
    "shift4",
    "elavon",
    "worldpay",
    "booking",
    "expedia",
    "airbnb",
    "merchant",
    "ota",
    "card",
)

_CASH_BANK_KEYWORDS: tuple[str, ...] = (
    "cash",
    "branch",
    "atm",
    "deposit",
)


def _q2(val: Decimal) -> Decimal:
    return val.quantize(_Q2, rounding=ROUND_HALF_UP)


def _fmt(val: Decimal) -> str:
    return str(_q2(val))


def _month_key(d: date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


def _months_in_range(from_date: date, to_date: date) -> list[str]:
    months: list[str] = []
    y, m = from_date.year, from_date.month
    end_y, end_m = to_date.year, to_date.month
    while (y, m) <= (end_y, end_m):
        months.append(f"{y:04d}-{m:02d}")
        if m == 12:
            y += 1
            m = 1
        else:
            m += 1
    return months


def _resolve_role_code(session: Session, role: str) -> str | None:
    try:
        return gl_posting.role_account(session, role).account_code
    except gl_posting.SystemRoleMissingError:
        return None


def _classify_tender(sub_category: str, line_item: str) -> str:
    sub = (sub_category or "").strip()
    line_low = (line_item or "").strip().lower()
    if sub == "Direct Bill":
        return "Direct Bill / City Ledger"
    if "check" in line_low:
        return "Check"
    if sub in ("Credit Card", "Payment Processor"):
        if "visa" in line_low:
            return "Visa"
        if "mastercard" in line_low or "master card" in line_low:
            return "MasterCard"
        if "american express" in line_low or "amex" in line_low:
            return "American Express"
        if "discover" in line_low:
            return "Discover"
        return "Other Credit Card"
    if "bank" in line_low or "eft" in line_low or sub == "Electronic":
        return "Bank Transfer / EFT"
    if sub == "Cash":
        return "Cash"
    return "Other / Adjustments"


def _classify_book_deposit(account_code: str, text: str) -> str:
    low = (text or "").lower()
    if any(kw in low for kw in _CARD_OTA_KEYWORDS):
        return "card_ota_settlement_timing"
    if account_code == "1100":
        return "card_ota_settlement_timing"
    return "cash_pending_deposit"


def _classify_bank_deposit(name: str, merchant_name: str | None) -> str:
    desc = f"{name or ''} {merchant_name or ''}".lower()
    has_card = any(kw in desc for kw in _CARD_OTA_KEYWORDS)
    has_cash = any(kw in desc for kw in _CASH_BANK_KEYWORDS)
    if has_cash and not has_card:
        return "cash_pending_deposit"
    if has_card:
        return "card_ota_settlement_timing"
    return "unclassified_bank_deposit"


# =============================================================================
# SCHEDULE 1: CUSTOMER-WISE AR ACTIVITY ROLL-FORWARD & GL CONTROL TIE-OUT
# =============================================================================


def build_ar_rollforward(
    session: Session,
    *,
    property_id: str,
    from_date: date,
    to_date: date,
) -> dict[str, object]:
    """Compute point-in-time AR roll-forward by customer across `[from_date, to_date]`
    and tie out closing sub-ledger total to GL AR Control (`ar_clearing`) & PMS AR ledger."""
    months = _months_in_range(from_date, to_date)

    ar_accounts = session.scalars(
        select(ArAccount)
        .where(ArAccount.property_id == property_id)
        .order_by(ArAccount.account_name.asc(), ArAccount.ar_account_id.asc())
    ).all()

    # Include open, partial, AND paid invoices (exclude only void) so invoices paid
    # after `to_date` remain accurately open as of `to_date`.
    inv_rows = session.scalars(
        select(ArInvoice).where(
            ArInvoice.property_id == property_id,
            ArInvoice.status != "void",
            ArInvoice.invoice_date <= to_date,
        )
    ).all()

    opening_inv: dict[int, Decimal] = defaultdict(lambda: _ZERO)
    period_charges: dict[int, Decimal] = defaultdict(lambda: _ZERO)
    monthly_charges: dict[int, dict[str, Decimal]] = defaultdict(lambda: defaultdict(lambda: _ZERO))

    for inv in inv_rows:
        amt = Decimal(str(inv.amount))
        if inv.invoice_date < from_date:
            opening_inv[inv.ar_account_id] += amt
        else:
            period_charges[inv.ar_account_id] += amt
            monthly_charges[inv.ar_account_id][_month_key(inv.invoice_date)] += amt

    # Receipts joined to non-void invoices for this property, bounded by `receipt_date <= to_date`.
    rcpt_rows = session.execute(
        select(ArReceipt, ArInvoice.ar_account_id)
        .join(ArInvoice, ArReceipt.ar_invoice_id == ArInvoice.ar_invoice_id)
        .where(
            ArReceipt.property_id == property_id,
            ArInvoice.property_id == property_id,
            ArInvoice.status != "void",
            ArReceipt.receipt_date <= to_date,
        )
    ).all()

    opening_rcpt: dict[int, Decimal] = defaultdict(lambda: _ZERO)
    period_collections: dict[int, Decimal] = defaultdict(lambda: _ZERO)
    monthly_collections: dict[int, dict[str, Decimal]] = defaultdict(
        lambda: defaultdict(lambda: _ZERO)
    )

    for rcpt, acct_id in rcpt_rows:
        amt = Decimal(str(rcpt.amount))
        if rcpt.receipt_date < from_date:
            opening_rcpt[acct_id] += amt
        else:
            period_collections[acct_id] += amt
            monthly_collections[acct_id][_month_key(rcpt.receipt_date)] += amt

    customers: list[dict[str, object]] = []
    tot_opening = _ZERO
    tot_charges = _ZERO
    tot_collections = _ZERO
    tot_adjustments = _ZERO
    tot_closing = _ZERO

    for acct in ar_accounts:
        aid = acct.ar_account_id
        opening = opening_inv[aid] - opening_rcpt[aid]
        charges = period_charges[aid]
        collections = period_collections[aid]
        adjustments = _ZERO
        closing = opening + charges - collections + adjustments

        tot_opening += opening
        tot_charges += charges
        tot_collections += collections
        tot_adjustments += adjustments
        tot_closing += closing

        m_list: list[dict[str, str]] = [
            {
                "month": m,
                "charges": _fmt(monthly_charges[aid][m]),
                "collections": _fmt(monthly_collections[aid][m]),
            }
            for m in months
        ]

        customers.append(
            {
                "ar_account_id": aid,
                "account_name": acct.account_name,
                "account_code": acct.account_code,
                "opening_balance": _fmt(opening),
                "charges": _fmt(charges),
                "collections": _fmt(collections),
                "adjustments": _fmt(adjustments),
                "closing_balance": _fmt(closing),
                "monthly": m_list,
            }
        )

    # GL AR Control tie-out as of `to_date`
    gl_ar_code = _resolve_role_code(session, "ar_clearing")
    gl_ar_closing: Decimal | None = None
    ar_control_variance: Decimal | None = None
    if gl_ar_code is not None:
        gl_rows = session.execute(
            select(
                JournalLine.posting,
                func.coalesce(func.sum(JournalLine.amount), _ZERO),
            )
            .join(JournalEntry, JournalLine.entry_id == JournalEntry.entry_id)
            .where(
                JournalEntry.property_id == property_id,
                JournalEntry.business_date <= to_date,
                JournalLine.account_code == gl_ar_code,
            )
            .group_by(JournalLine.posting)
        ).all()
        dr_total = _ZERO
        cr_total = _ZERO
        for posting, raw_sum in gl_rows:
            val = Decimal(str(raw_sum))
            if posting == "Debit":
                dr_total += val
            elif posting == "Credit":
                cr_total += val
        gl_ar_closing = dr_total - cr_total
        ar_control_variance = tot_closing - gl_ar_closing

    # Latest PMS AR Ledger closing balance as of `to_date`
    pms_ar_row = session.scalar(
        select(UsaliLedgerBalanceFact)
        .where(
            UsaliLedgerBalanceFact.property_id == property_id,
            UsaliLedgerBalanceFact.ledger_code == "AR_LEDGER",
            UsaliLedgerBalanceFact.kind == "balance",
            UsaliLedgerBalanceFact.business_date <= to_date,
        )
        .order_by(
            UsaliLedgerBalanceFact.business_date.desc(),
            UsaliLedgerBalanceFact.ledger_fact_id.desc(),
        )
        .limit(1)
    )
    pms_ar_balance: Decimal | None = (
        Decimal(str(pms_ar_row.amount)) if pms_ar_row is not None else None
    )

    return {
        "customers": customers,
        "totals": {
            "opening_balance": _fmt(tot_opening),
            "charges": _fmt(tot_charges),
            "collections": _fmt(tot_collections),
            "adjustments": _fmt(tot_adjustments),
            "closing_balance": _fmt(tot_closing),
        },
        "gl_ar_account_code": gl_ar_code,
        "gl_ar_closing_balance": _fmt(gl_ar_closing) if gl_ar_closing is not None else None,
        "ar_control_variance": (
            _fmt(ar_control_variance) if ar_control_variance is not None else None
        ),
        "pms_ar_ledger_balance": _fmt(pms_ar_balance) if pms_ar_balance is not None else None,
    }


# =============================================================================
# SCHEDULE 2: COLLECTIONS BY TENDER (MONTHLY + PERIOD TOTAL)
# =============================================================================


def build_collections_by_tender(
    session: Session,
    *,
    property_id: str,
    from_date: date,
    to_date: date,
) -> dict[str, object]:
    """Aggregate PMS Settlement facts by CPA tender bucket across `[from_date, to_date]`
    (inverting the negative settlement sign convention) alongside matched bank inflows."""
    months = _months_in_range(from_date, to_date)

    facts = session.scalars(
        select(UsaliFinancialFact)
        .where(
            UsaliFinancialFact.property_id == property_id,
            UsaliFinancialFact.business_date >= from_date,
            UsaliFinancialFact.business_date <= to_date,
            UsaliFinancialFact.usali_major_category == reporting.SETTLEMENTS_MAJOR,
        )
        .order_by(UsaliFinancialFact.business_date.asc(), UsaliFinancialFact.fact_id.asc())
    ).all()

    tender_monthly: dict[str, dict[str, Decimal]] = defaultdict(lambda: defaultdict(lambda: _ZERO))
    tender_totals: dict[str, Decimal] = defaultdict(lambda: _ZERO)
    tender_meta: dict[str, tuple[str, str | None]] = {}

    total_collections = _ZERO
    direct_bill_total = _ZERO

    for f in facts:
        # Settlements are stored NEGATIVE in UsaliFinancialFact.amount -> negate to get collected
        collected = -Decimal(str(f.amount))
        tender = _classify_tender(f.usali_sub_category, f.usali_line_item)
        mk = _month_key(f.business_date)

        tender_monthly[tender][mk] += collected
        tender_totals[tender] += collected
        if tender not in tender_meta:
            tender_meta[tender] = (f.usali_sub_category, f.gl_account_code)
        elif tender_meta[tender][1] is None and f.gl_account_code is not None:
            tender_meta[tender] = (tender_meta[tender][0], f.gl_account_code)

        total_collections += collected
        if tender == "Direct Bill / City Ledger" or f.usali_sub_category == "Direct Bill":
            direct_bill_total += collected

    cash_and_card_total = total_collections - direct_bill_total

    sorted_tenders = sorted(
        tender_totals.keys(),
        key=lambda t: (_TENDER_ORDER.get(t, 99), t),
    )

    rows: list[dict[str, object]] = []
    for tender in sorted_tenders:
        sub_cat, gl_code = tender_meta[tender]
        rows.append(
            {
                "tender": tender,
                "sub_category": sub_cat,
                "gl_account_code": gl_code,
                "monthly": {m: _fmt(tender_monthly[tender][m]) for m in months},
                "total": _fmt(tender_totals[tender]),
            }
        )

    matched_inflows_raw = session.scalar(
        select(func.coalesce(func.sum(BankTransaction.amount), _ZERO))
        .join(BankAccount, BankTransaction.bank_account_id == BankAccount.bank_account_id)
        .where(
            BankAccount.property_id == property_id,
            BankTransaction.amount > _ZERO,
            BankTransaction.status == "matched",
            BankTransaction.posted_date >= from_date,
            BankTransaction.posted_date <= to_date,
        )
    )
    matched_bank_inflows = Decimal(str(matched_inflows_raw or _ZERO))

    return {
        "rows": rows,
        "total_collections": _fmt(total_collections),
        "cash_and_card_total": _fmt(cash_and_card_total),
        "direct_bill_total": _fmt(direct_bill_total),
        "matched_bank_inflows": _fmt(matched_bank_inflows),
    }


# =============================================================================
# SCHEDULE 3: DETAILED BANK ACCOUNT LEDGER
# =============================================================================


def build_bank_ledger(
    session: Session,
    *,
    property_id: str,
    from_date: date,
    to_date: date,
) -> dict[str, object]:
    """Build chronological bank account ledgers with opening balance, running balance,
    and match provenance for all bank accounts linked to `property_id`."""
    accounts = session.scalars(
        select(BankAccount)
        .where(BankAccount.property_id == property_id)
        .order_by(BankAccount.name.asc(), BankAccount.bank_account_id.asc())
    ).all()

    account_payloads: list[dict[str, object]] = []
    grand_deposits = _ZERO
    grand_withdrawals = _ZERO
    grand_net = _ZERO

    for acct in accounts:
        # Branch strictly on `balance_as_of is not None` (NOT `current_balance is not None`,
        # since `current_balance` is NOT NULL default 0). Exclude pending txns from balance math.
        if acct.balance_as_of is not None:
            opening_basis = "bank_balance_derived"
            post_sum_raw = session.scalar(
                select(func.coalesce(func.sum(BankTransaction.amount), _ZERO)).where(
                    BankTransaction.bank_account_id == acct.bank_account_id,
                    BankTransaction.pending.is_(False),
                    BankTransaction.posted_date >= from_date,
                )
            )
            post_sum = Decimal(str(post_sum_raw or _ZERO))
            opening_balance = Decimal(str(acct.current_balance)) - post_sum
        else:
            opening_basis = "transaction_cumulative"
            prior_sum_raw = session.scalar(
                select(func.coalesce(func.sum(BankTransaction.amount), _ZERO)).where(
                    BankTransaction.bank_account_id == acct.bank_account_id,
                    BankTransaction.pending.is_(False),
                    BankTransaction.posted_date < from_date,
                )
            )
            opening_balance = Decimal(str(prior_sum_raw or _ZERO))

        txn_rows = session.execute(
            select(BankTransaction, BankMatch)
            .outerjoin(BankMatch, BankMatch.bank_txn_id == BankTransaction.bank_txn_id)
            .where(
                BankTransaction.bank_account_id == acct.bank_account_id,
                BankTransaction.posted_date >= from_date,
                BankTransaction.posted_date <= to_date,
            )
            .order_by(BankTransaction.posted_date.asc(), BankTransaction.bank_txn_id.asc())
        ).all()

        running = opening_balance
        acct_deposits = _ZERO
        acct_withdrawals = _ZERO
        acct_net = _ZERO
        matched_count = 0
        unmatched_count = 0
        excluded_count = 0
        pending_count = 0
        txns_out: list[dict[str, object]] = []

        for txn, match in txn_rows:
            amt = Decimal(str(txn.amount))
            deposit = amt if amt > _ZERO else _ZERO
            withdrawal = abs(amt) if amt < _ZERO else _ZERO

            if txn.status == "matched":
                matched_count += 1
            elif txn.status == "excluded":
                excluded_count += 1
            else:
                unmatched_count += 1

            if txn.pending:
                pending_count += 1
            else:
                running += amt
                acct_deposits += deposit
                acct_withdrawals += withdrawal
                acct_net += amt

            txns_out.append(
                {
                    "bank_txn_id": txn.bank_txn_id,
                    "posted_date": txn.posted_date.isoformat(),
                    "name": txn.name,
                    "merchant_name": txn.merchant_name,
                    "deposit": _fmt(deposit),
                    "withdrawal": _fmt(withdrawal),
                    "net_amount": _fmt(amt),
                    "running_balance": _fmt(running),
                    "pending": bool(txn.pending),
                    "status": txn.status,
                    "match_kind": match.match_kind if match is not None else None,
                    "target_ref": match.target_ref if match is not None else None,
                    "notes": match.notes if match is not None else None,
                }
            )

        closing_balance = running
        grand_deposits += acct_deposits
        grand_withdrawals += acct_withdrawals
        grand_net += acct_net

        account_payloads.append(
            {
                "bank_account_id": acct.bank_account_id,
                "name": acct.name,
                "mask": acct.mask,
                "currency": acct.currency,
                "gl_account_code": acct.gl_account_code,
                "opening_balance": _fmt(opening_balance),
                "opening_basis": opening_basis,
                "closing_balance": _fmt(closing_balance),
                "total_deposits": _fmt(acct_deposits),
                "total_withdrawals": _fmt(acct_withdrawals),
                "net_change": _fmt(acct_net),
                "matched_count": matched_count,
                "unmatched_count": unmatched_count,
                "excluded_count": excluded_count,
                "pending_count": pending_count,
                "transactions": txns_out,
            }
        )

    return {
        "accounts": account_payloads,
        "total_deposits": _fmt(grand_deposits),
        "total_withdrawals": _fmt(grand_withdrawals),
        "net_change": _fmt(grand_net),
    }


# =============================================================================
# SCHEDULE 4: UNCLEARED & STALE DEPOSITS AGING
# =============================================================================


def build_uncleared_deposits(
    session: Session,
    *,
    property_id: str,
    to_date: date,
    stale_days: int = 5,
) -> dict[str, object]:
    """Identify book-side deposits in transit and bank-side unmatched inflows as of
    `to_date`, aged in days and classified into cash pending deposit vs. card/OTA timing."""
    ar_code = _resolve_role_code(session, "ar_clearing")
    guest_code = _resolve_role_code(session, "guest_ledger_clearing")
    excluded_codes = {ar_code or "1200", guest_code or "1210"}

    linked_gl_codes = {
        code
        for code in session.scalars(
            select(BankAccount.gl_account_code).where(
                BankAccount.property_id == property_id,
                BankAccount.gl_account_code.is_not(None),
            )
        ).all()
        if code
    }
    clearing_codes = (linked_gl_codes | {"1000", "1100"}) - excluded_codes

    # Property-scoped reversed JEs
    reversed_ids = set(
        session.scalars(
            select(JournalEntry.reversal_of).where(
                JournalEntry.property_id == property_id,
                JournalEntry.reversal_of.is_not(None),
            )
        ).all()
    )

    matched_refs = set(session.scalars(select(BankMatch.target_ref)).all())

    # Property-scoped AR receipts already linked to a bank transaction
    linked_ar_receipt_je_ids = set(
        session.scalars(
            select(ArReceipt.journal_entry_id).where(
                ArReceipt.property_id == property_id,
                ArReceipt.bank_txn_id.is_not(None),
                ArReceipt.journal_entry_id.is_not(None),
            )
        ).all()
    )

    items_raw: list[tuple[int, str, str, str, Decimal, dict[str, object]]] = []

    def _add_item(
        *,
        side: str,
        item_date: date,
        classification: str,
        amount: Decimal,
        account_code: str | None,
        source_type: str,
        reference: str,
        memo: str | None,
        pending: bool,
    ) -> None:
        days_out = max(0, (to_date - item_date).days)
        is_stale = days_out > stale_days
        entry: dict[str, object] = {
            "side": side,
            "date": item_date.isoformat(),
            "days_outstanding": days_out,
            "is_stale": is_stale,
            "classification": classification,
            "amount": _fmt(amount),
            "account_code": account_code,
            "source_type": source_type,
            "reference": reference,
            "memo": memo,
            "pending": pending,
        }
        items_raw.append((days_out, item_date.isoformat(), side, reference, amount, entry))

    # --- Source A: Book-side Deposits in Transit ---
    if clearing_codes:
        je_rows = session.execute(
            select(JournalEntry, JournalLine)
            .join(JournalLine, JournalLine.entry_id == JournalEntry.entry_id)
            .where(
                JournalEntry.property_id == property_id,
                JournalEntry.reversal_of.is_(None),
                JournalEntry.business_date <= to_date,
                JournalLine.posting == "Debit",
                JournalLine.account_code.in_(clearing_codes),
            )
            .order_by(
                JournalEntry.business_date.asc(),
                JournalEntry.entry_id.asc(),
                JournalLine.line_id.asc(),
            )
        ).all()

        # Batch-load underlying PMS settlement facts for multi-tender pms_daily JEs
        settlement_facts = session.scalars(
            select(UsaliFinancialFact)
            .where(
                UsaliFinancialFact.property_id == property_id,
                UsaliFinancialFact.business_date <= to_date,
                UsaliFinancialFact.usali_major_category == reporting.SETTLEMENTS_MAJOR,
                UsaliFinancialFact.gl_account_code.in_(clearing_codes),
            )
            .order_by(UsaliFinancialFact.business_date.asc(), UsaliFinancialFact.fact_id.asc())
        ).all()
        facts_by_day_gl: dict[tuple[date, str], list[UsaliFinancialFact]] = defaultdict(list)
        for f in settlement_facts:
            if f.gl_account_code is not None:
                facts_by_day_gl[(f.business_date, f.gl_account_code)].append(f)

        seen_pms_day_gl: set[tuple[date, str]] = set()
        for entry, line in je_rows:
            if entry.entry_id in reversed_ids:
                continue
            je_ref = f"je:{entry.entry_id}"
            if je_ref in matched_refs:
                continue

            if entry.source_type == "ar_receipt":
                if entry.entry_id in linked_ar_receipt_je_ids:
                    continue
                amt = Decimal(str(line.amount))
                memo_txt = line.memo or entry.memo or "AR Receipt"
                _add_item(
                    side="book_deposit_in_transit",
                    item_date=entry.business_date,
                    classification=_classify_book_deposit(line.account_code, memo_txt),
                    amount=amt,
                    account_code=line.account_code,
                    source_type=entry.source_type,
                    reference=f"JE #{entry.entry_id} / {memo_txt}",
                    memo=memo_txt,
                    pending=False,
                )
            elif entry.source_type == "pms_daily":
                day_gl_key = (entry.business_date, line.account_code)
                day_facts = facts_by_day_gl.get(day_gl_key, [])
                if day_facts:
                    if day_gl_key in seen_pms_day_gl:
                        continue
                    seen_pms_day_gl.add(day_gl_key)
                    bdate_iso = entry.business_date.isoformat()
                    cc_batch_ref = f"settlement:{property_id}:{bdate_iso}:credit_card_batch"
                    cc_batch_matched = cc_batch_ref in matched_refs
                    for f in day_facts:
                        collected = -Decimal(str(f.amount))
                        if collected <= _ZERO:
                            continue
                        fact_ref = f"settlement:{property_id}:{bdate_iso}:fact:{f.fact_id}"
                        if fact_ref in matched_refs:
                            continue
                        if f.usali_sub_category == "Credit Card" and cc_batch_matched:
                            continue
                        line_low = (f.usali_line_item or "").strip().lower()
                        is_cash_pending = (
                            f.usali_sub_category == "Cash"
                            or "cash" in line_low
                            or "check" in line_low
                        ) and "bank transfer" not in line_low
                        classification = (
                            "cash_pending_deposit"
                            if is_cash_pending
                            else "card_ota_settlement_timing"
                        )
                        _add_item(
                            side="book_deposit_in_transit",
                            item_date=entry.business_date,
                            classification=classification,
                            amount=collected,
                            account_code=line.account_code,
                            source_type=entry.source_type,
                            reference=f"JE #{entry.entry_id} / {f.usali_line_item}",
                            memo=f.usali_line_item,
                            pending=False,
                        )
                else:
                    amt = Decimal(str(line.amount))
                    memo_txt = line.memo or entry.memo or "PMS Daily Deposit"
                    _add_item(
                        side="book_deposit_in_transit",
                        item_date=entry.business_date,
                        classification=_classify_book_deposit(line.account_code, memo_txt),
                        amount=amt,
                        account_code=line.account_code,
                        source_type=entry.source_type,
                        reference=f"JE #{entry.entry_id} / {memo_txt}",
                        memo=memo_txt,
                        pending=False,
                    )
            else:
                amt = Decimal(str(line.amount))
                memo_txt = line.memo or entry.memo or entry.source_type
                _add_item(
                    side="book_deposit_in_transit",
                    item_date=entry.business_date,
                    classification=_classify_book_deposit(line.account_code, memo_txt),
                    amount=amt,
                    account_code=line.account_code,
                    source_type=entry.source_type,
                    reference=f"JE #{entry.entry_id} / {memo_txt}",
                    memo=memo_txt,
                    pending=False,
                )

    # --- Source B: Bank-side Unmatched Deposits ---
    bank_rows = session.execute(
        select(BankTransaction, BankAccount)
        .join(BankAccount, BankTransaction.bank_account_id == BankAccount.bank_account_id)
        .where(
            BankAccount.property_id == property_id,
            BankTransaction.amount > _ZERO,
            BankTransaction.status == "unmatched",
            BankTransaction.posted_date <= to_date,
        )
        .order_by(BankTransaction.posted_date.asc(), BankTransaction.bank_txn_id.asc())
    ).all()

    for txn, acct in bank_rows:
        amt = Decimal(str(txn.amount))
        classification = _classify_bank_deposit(txn.name, txn.merchant_name)
        ref = f"Bank Txn #{txn.bank_txn_id}" + (f" ({acct.name})" if acct.name else "")
        _add_item(
            side="bank_unmatched_deposit",
            item_date=txn.posted_date,
            classification=classification,
            amount=amt,
            account_code=acct.gl_account_code,
            source_type="bank_feed",
            reference=ref,
            memo=txn.merchant_name or txn.name,
            pending=bool(txn.pending),
        )

    # Sort oldest (highest days_outstanding) first, then date, side, reference
    items_raw.sort(key=lambda r: (-r[0], r[1], r[2], r[3]))

    total_book = _ZERO
    total_bank = _ZERO
    stale_count = 0
    stale_total = _ZERO
    cash_pending_total = _ZERO
    card_ota_timing_total = _ZERO
    unclassified_bank_total = _ZERO
    bucket_0_5 = _ZERO
    bucket_6_15 = _ZERO
    bucket_16_30 = _ZERO
    bucket_31_plus = _ZERO

    items_out: list[dict[str, object]] = []
    for days_out, _d, side, _ref, amt, item in items_raw:
        items_out.append(item)
        if side == "book_deposit_in_transit":
            total_book += amt
        else:
            total_bank += amt

        if item["is_stale"] is True:
            stale_count += 1
            stale_total += amt

        cls = item["classification"]
        if cls == "cash_pending_deposit":
            cash_pending_total += amt
        elif cls == "card_ota_settlement_timing":
            card_ota_timing_total += amt
        else:
            unclassified_bank_total += amt

        if days_out <= 5:
            bucket_0_5 += amt
        elif days_out <= 15:
            bucket_6_15 += amt
        elif days_out <= 30:
            bucket_16_30 += amt
        else:
            bucket_31_plus += amt

    return {
        "items": items_out,
        "total_uncleared_book": _fmt(total_book),
        "total_uncleared_bank": _fmt(total_bank),
        "stale_count": stale_count,
        "stale_total": _fmt(stale_total),
        "cash_pending_total": _fmt(cash_pending_total),
        "card_ota_timing_total": _fmt(card_ota_timing_total),
        "unclassified_bank_total": _fmt(unclassified_bank_total),
        "aging_buckets": {
            "0_5_days": _fmt(bucket_0_5),
            "6_15_days": _fmt(bucket_6_15),
            "16_30_days": _fmt(bucket_16_30),
            "31_plus_days": _fmt(bucket_31_plus),
        },
    }


# =============================================================================
# TOP-LEVEL PACK BUILDER
# =============================================================================


def build_reconciliation_pack(
    session: Session,
    *,
    property_id: str,
    from_date: date,
    to_date: date,
    stale_days: int = 5,
) -> dict[str, object]:
    """Assemble the complete 4-schedule CPA Reconciliation Pack for a property."""
    if from_date > to_date:
        raise ValueError("from_date must be on or before to_date")
    if (to_date - from_date).days > 366:
        raise ValueError("date range cannot exceed 366 days")
    if stale_days < 1 or stale_days > 90:
        raise ValueError("stale_days must be between 1 and 90")

    prop = session.get(Property, property_id)
    if prop is None:
        raise LookupError(f"property {property_id!r} not found")

    months = _months_in_range(from_date, to_date)
    return {
        "property_id": prop.property_id,
        "property_name": prop.name,
        "currency": prop.currency or "USD",
        "locale": prop.locale or "en-US",
        "from_date": from_date.isoformat(),
        "to_date": to_date.isoformat(),
        "stale_days_threshold": stale_days,
        "months": months,
        "ar_rollforward": build_ar_rollforward(
            session, property_id=property_id, from_date=from_date, to_date=to_date
        ),
        "collections_by_tender": build_collections_by_tender(
            session, property_id=property_id, from_date=from_date, to_date=to_date
        ),
        "bank_ledger": build_bank_ledger(
            session, property_id=property_id, from_date=from_date, to_date=to_date
        ),
        "uncleared_deposits": build_uncleared_deposits(
            session, property_id=property_id, to_date=to_date, stale_days=stale_days
        ),
    }
