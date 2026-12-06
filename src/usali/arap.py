"""Basic Receivables (AR city ledger) and Payables (AP vendor bills) service (OH-29).

Design invariants:
- Exact `Decimal` arithmetic end-to-end (2dp formatted on wire, 4dp stored).
- Build-vs-integrate boundary (`docs/reference/build-vs-integrate.md`): OH owns
  USALI/GL coding, sub-ledger aging, approval workflow, and balanced double-entry
  GL journal entries. No OCR capture, no ACH/wire execution rails, no vendor bank
  account storage.
- Closed-period safety (ADR-011): every GL-posting action (AR receipt, AP bill
  approval, AP bill void reversal, AP bill payment) verifies the fiscal period
  is open via `fiscal.require_config` + `gl_posting.period_state` and raises
  `PeriodClosedError` if closed.
- Append-only cash/payment history: `ar_receipt` and `ap_payment` have UPDATE
  and DELETE revoked from `usali_app`.
"""

import hashlib
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from usali import fiscal, gl_posting
from usali.models import (
    ApBill,
    ApBillLine,
    ApPayment,
    ApVendor,
    ArAccount,
    ArInvoice,
    ArReceipt,
    AuditEvent,
    BankTransaction,
    JournalEntry,
    JournalLine,
    UsaliLedgerBalanceFact,
)

_ZERO = Decimal("0")
_Q2 = Decimal("0.01")
_Q4 = Decimal("0.0001")


class ArApValidationError(ValueError):
    """Raised on malformed input or invalid GL account references."""


class ArApConflictError(RuntimeError):
    """Raised on illegal state transitions, duplicate keys, or overpayment."""


@dataclass(frozen=True)
class BillLineInput:
    account_code: str
    description: str
    amount: Decimal


def _q2(v: Decimal) -> Decimal:
    return v.quantize(_Q2, rounding=ROUND_HALF_UP)


def _q4(v: Decimal) -> Decimal:
    return v.quantize(_Q4, rounding=ROUND_HALF_UP)


def _fmt(v: Decimal) -> str:
    return str(_q2(v))


def _aging_bucket(due_date: date, as_of: date) -> str:
    days_past = (as_of - due_date).days
    if days_past <= 0:
        return "current"
    if days_past <= 30:
        return "1_30"
    if days_past <= 60:
        return "31_60"
    if days_past <= 90:
        return "61_90"
    return "90_plus"


def _empty_buckets() -> dict[str, Decimal]:
    return {
        "current": _ZERO,
        "1_30": _ZERO,
        "31_60": _ZERO,
        "61_90": _ZERO,
        "90_plus": _ZERO,
    }


def _check_open_period(session: Session, property_id: str, entry_date: date) -> None:
    cfg = fiscal.require_config(fiscal.config_for(session, property_id))
    period_key = fiscal.period_containing(cfg, entry_date)
    if gl_posting.period_state(session, property_id, period_key) == "closed":
        raise gl_posting.PeriodClosedError(property_id, period_key)


def _post_balanced_entry(
    session: Session,
    *,
    property_id: str,
    entry_date: date,
    source_type: str,
    memo: str,
    actor: str,
    lines: list[tuple[str, str, Decimal, str]],  # (account_code, posting, amount, memo)
    reversal_of: int | None = None,
) -> JournalEntry | None:
    """Write a balanced GL journal entry if an active chart exists for this org."""
    if not gl_posting.has_active_chart(session):
        return None
    _check_open_period(session, property_id, entry_date)

    active_chart = gl_posting.chart(session)
    total_dr = _ZERO
    total_cr = _ZERO
    hash_parts: list[str] = [property_id, entry_date.isoformat(), source_type]
    for code, posting, amt, line_memo in lines:
        if code not in active_chart:
            raise ArApValidationError(f"unknown or inactive GL account_code {code!r}")
        if amt <= _ZERO:
            raise ArApValidationError("journal line amounts must be positive")
        if posting == "Debit":
            total_dr += amt
        elif posting == "Credit":
            total_cr += amt
        else:
            raise ArApValidationError(f"invalid posting side {posting!r}")
        hash_parts.append(f"{code}:{posting}:{_q4(amt)}:{line_memo}")

    if _q4(total_dr) != _q4(total_cr):
        raise ValueError(f"out-of-balance AR/AP entry: debits={total_dr} credits={total_cr}")

    source_hash = hashlib.sha256("|".join(hash_parts).encode("utf-8")).hexdigest()
    entry = JournalEntry(
        property_id=property_id,
        business_date=entry_date,
        source_type=source_type,
        source_hash=source_hash,
        memo=memo[:255],
        reversal_of=reversal_of,
        posted_by=actor[:64],
    )
    session.add(entry)
    session.flush()
    for code, posting, amt, line_memo in lines:
        session.add(
            JournalLine(
                entry_id=entry.entry_id,
                account_code=code,
                posting=posting,
                amount=_q4(amt),
                memo=line_memo[:255],
            )
        )
    session.flush()
    return entry


# =============================================================================
# ACCOUNTS RECEIVABLE (CITY LEDGER)
# =============================================================================


def create_ar_account(
    session: Session,
    *,
    property_id: str,
    account_name: str,
    account_code: str | None,
    payment_terms_days: int,
    notes: str | None,
    actor_subject: str,
) -> ArAccount:
    clean_name = account_name.strip()
    if not clean_name or len(clean_name) > 150:
        raise ArApValidationError("account_name must be 1..150 characters")
    if payment_terms_days < 0:
        raise ArApValidationError("payment_terms_days must be non-negative")

    exists = session.execute(
        select(ArAccount.ar_account_id).where(
            ArAccount.property_id == property_id,
            ArAccount.account_name == clean_name,
        )
    ).scalar_one_or_none()
    if exists is not None:
        raise ArApConflictError(
            f"AR account {clean_name!r} already exists for property {property_id}"
        )

    acct = ArAccount(
        property_id=property_id,
        account_name=clean_name,
        account_code=account_code.strip()[:40] if account_code and account_code.strip() else None,
        payment_terms_days=payment_terms_days,
        notes=notes.strip()[:500] if notes and notes.strip() else None,
    )
    session.add(acct)
    session.flush()
    session.add(
        AuditEvent(
            actor_subject=actor_subject,
            action="ar_account_created",
            resource_type="ar_account",
            resource_id=str(acct.ar_account_id),
        )
    )
    return acct


def list_ar_accounts(session: Session, *, property_id: str) -> list[dict[str, object]]:
    accts = session.execute(
        select(ArAccount)
        .where(ArAccount.property_id == property_id)
        .order_by(ArAccount.account_name.asc())
    ).scalars().all()
    return [
        {
            "ar_account_id": a.ar_account_id,
            "property_id": a.property_id,
            "account_name": a.account_name,
            "account_code": a.account_code,
            "payment_terms_days": a.payment_terms_days,
            "is_active": a.is_active,
            "notes": a.notes,
            "created_at": a.created_at.isoformat(),
        }
        for a in accts
    ]


def _receipt_totals_by_invoice(
    session: Session, invoice_ids: Sequence[int]
) -> dict[int, Decimal]:
    if not invoice_ids:
        return {}
    rows = session.execute(
        select(ArReceipt.ar_invoice_id, func.coalesce(func.sum(ArReceipt.amount), _ZERO))
        .where(ArReceipt.ar_invoice_id.in_(invoice_ids))
        .group_by(ArReceipt.ar_invoice_id)
    ).all()
    return {inv_id: Decimal(str(total)) for inv_id, total in rows}


def create_ar_invoice(
    session: Session,
    *,
    property_id: str,
    ar_account_id: int,
    invoice_number: str,
    invoice_date: date,
    due_date: date | None,
    amount: Decimal,
    source: str = "manual",
    memo: str | None = None,
    actor_subject: str,
    actor_username: str,
) -> ArInvoice:
    acct = session.get(ArAccount, ar_account_id)
    if acct is None or acct.property_id != property_id:
        raise LookupError("AR account not found for this property")
    clean_num = invoice_number.strip()
    if not clean_num or len(clean_num) > 60:
        raise ArApValidationError("invoice_number must be 1..60 characters")
    if amount <= _ZERO:
        raise ArApValidationError("invoice amount must be positive")
    resolved_due = due_date or (invoice_date + timedelta(days=acct.payment_terms_days))

    dup = session.execute(
        select(ArInvoice.ar_invoice_id).where(
            ArInvoice.property_id == property_id,
            ArInvoice.ar_account_id == ar_account_id,
            ArInvoice.invoice_number == clean_num,
        )
    ).scalar_one_or_none()
    if dup is not None:
        raise ArApConflictError(
            f"AR invoice {clean_num!r} already exists for account {acct.account_name!r}"
        )

    inv = ArInvoice(
        property_id=property_id,
        ar_account_id=ar_account_id,
        invoice_number=clean_num,
        invoice_date=invoice_date,
        due_date=resolved_due,
        amount=_q4(amount),
        status="open",
        source=source,
        memo=memo.strip()[:300] if memo and memo.strip() else None,
        created_by=(actor_username or actor_subject)[:120],
    )
    session.add(inv)
    session.flush()
    session.add(
        AuditEvent(
            actor_subject=actor_subject,
            action="ar_invoice_created",
            resource_type="ar_invoice",
            resource_id=str(inv.ar_invoice_id),
        )
    )
    return inv


def list_ar_invoices(
    session: Session,
    *,
    property_id: str,
    status: str | None = None,
) -> list[dict[str, object]]:
    stmt = (
        select(ArInvoice, ArAccount.account_name)
        .join(ArAccount, ArInvoice.ar_account_id == ArAccount.ar_account_id)
        .where(ArInvoice.property_id == property_id)
    )
    if status and status != "all":
        stmt = stmt.where(ArInvoice.status == status)
    stmt = stmt.order_by(ArInvoice.due_date.asc(), ArInvoice.ar_invoice_id.desc())
    rows = session.execute(stmt).all()
    paid_map = _receipt_totals_by_invoice(session, [inv.ar_invoice_id for inv, _ in rows])
    out: list[dict[str, object]] = []
    for inv, acct_name in rows:
        amt = Decimal(str(inv.amount))
        paid = paid_map.get(inv.ar_invoice_id, _ZERO)
        remaining = _ZERO if inv.status == "void" else max(_ZERO, amt - paid)
        out.append(
            {
                "ar_invoice_id": inv.ar_invoice_id,
                "property_id": inv.property_id,
                "ar_account_id": inv.ar_account_id,
                "account_name": acct_name,
                "invoice_number": inv.invoice_number,
                "invoice_date": inv.invoice_date.isoformat(),
                "due_date": inv.due_date.isoformat(),
                "amount": _fmt(amt),
                "paid_amount": _fmt(paid),
                "balance_due": _fmt(remaining),
                "status": inv.status,
                "source": inv.source,
                "memo": inv.memo,
                "created_by": inv.created_by,
                "created_at": inv.created_at.isoformat(),
            }
        )
    return out


def apply_ar_receipt(
    session: Session,
    *,
    invoice: ArInvoice,
    receipt_date: date,
    amount: Decimal,
    cash_account_code: str = "1000",
    bank_txn_id: int | None = None,
    reference: str | None = None,
    actor_subject: str,
    actor_username: str,
) -> ArReceipt:
    if invoice.status in ("paid", "void"):
        raise ArApConflictError(f"cannot apply receipt to {invoice.status} invoice")
    if amount <= _ZERO:
        raise ArApValidationError("receipt amount must be positive")

    already_paid = _receipt_totals_by_invoice(session, [invoice.ar_invoice_id]).get(
        invoice.ar_invoice_id, _ZERO
    )
    remaining = Decimal(str(invoice.amount)) - already_paid
    if _q2(amount) > _q2(remaining):
        raise ArApConflictError(
            f"receipt amount {_fmt(amount)} exceeds remaining balance {_fmt(remaining)}"
        )

    if bank_txn_id is not None and session.get(BankTransaction, bank_txn_id) is None:
        raise LookupError("referenced bank transaction not found")

    je_id: int | None = None
    if gl_posting.has_active_chart(session):
        ar_acct = gl_posting.role_account(session, "ar_clearing")
        memo = f"AR receipt {invoice.invoice_number}"
        je = _post_balanced_entry(
            session,
            property_id=invoice.property_id,
            entry_date=receipt_date,
            source_type="ar_receipt",
            memo=memo,
            actor=actor_username or actor_subject,
            lines=[
                (cash_account_code, "Debit", amount, memo),
                (ar_acct.account_code, "Credit", amount, memo),
            ],
        )
        je_id = je.entry_id if je is not None else None

    receipt = ArReceipt(
        property_id=invoice.property_id,
        ar_invoice_id=invoice.ar_invoice_id,
        receipt_date=receipt_date,
        amount=_q4(amount),
        cash_account_code=cash_account_code,
        bank_txn_id=bank_txn_id,
        journal_entry_id=je_id,
        reference=reference.strip()[:120] if reference and reference.strip() else None,
        recorded_by=(actor_username or actor_subject)[:120],
    )
    session.add(receipt)
    new_paid = already_paid + amount
    invoice.status = "paid" if _q2(new_paid) >= _q2(Decimal(str(invoice.amount))) else "partial"
    session.flush()
    session.add(
        AuditEvent(
            actor_subject=actor_subject,
            action="ar_receipt_recorded",
            resource_type="ar_invoice",
            resource_id=str(invoice.ar_invoice_id),
        )
    )
    return receipt


def sync_ar_from_pms(
    session: Session,
    *,
    property_id: str,
    actor_subject: str,
    actor_username: str,
) -> dict[str, object]:
    """Idempotently mirror the latest ingested PMS `AR_LEDGER` balance into the AR sub-ledger."""
    latest_date = session.execute(
        select(func.max(UsaliLedgerBalanceFact.business_date)).where(
            UsaliLedgerBalanceFact.property_id == property_id,
            UsaliLedgerBalanceFact.ledger_code == "AR_LEDGER",
            UsaliLedgerBalanceFact.kind == "balance",
        )
    ).scalar()
    if latest_date is None:
        return {"property_id": property_id, "business_date": None, "synced_count": 0, "skipped_count": 0}

    total_ar = session.execute(
        select(func.coalesce(func.sum(UsaliLedgerBalanceFact.amount), _ZERO)).where(
            UsaliLedgerBalanceFact.property_id == property_id,
            UsaliLedgerBalanceFact.business_date == latest_date,
            UsaliLedgerBalanceFact.ledger_code == "AR_LEDGER",
            UsaliLedgerBalanceFact.kind == "balance",
        )
    ).scalar_one()
    ar_balance = Decimal(str(total_ar))
    if ar_balance <= _ZERO:
        return {
            "property_id": property_id,
            "business_date": latest_date.isoformat(),
            "synced_count": 0,
            "skipped_count": 0,
        }

    acct = session.execute(
        select(ArAccount).where(
            ArAccount.property_id == property_id,
            ArAccount.account_name == "PMS City Ledger",
        )
    ).scalar_one_or_none()
    if acct is None:
        acct = create_ar_account(
            session,
            property_id=property_id,
            account_name="PMS City Ledger",
            account_code="CITY-LEDGER",
            payment_terms_days=30,
            notes="Auto-mirrored from PMS night-audit AR ledger balance",
            actor_subject=actor_subject,
        )

    inv_num = f"PMS-AR-{latest_date.isoformat()}"
    exists = session.execute(
        select(ArInvoice.ar_invoice_id).where(
            ArInvoice.property_id == property_id,
            ArInvoice.ar_account_id == acct.ar_account_id,
            ArInvoice.invoice_number == inv_num,
        )
    ).scalar_one_or_none()
    if exists is not None:
        return {
            "property_id": property_id,
            "business_date": latest_date.isoformat(),
            "synced_count": 0,
            "skipped_count": 1,
        }

    create_ar_invoice(
        session,
        property_id=property_id,
        ar_account_id=acct.ar_account_id,
        invoice_number=inv_num,
        invoice_date=latest_date,
        due_date=latest_date + timedelta(days=acct.payment_terms_days),
        amount=ar_balance,
        source="pms_aging",
        memo=f"Mirrored from PMS AR_LEDGER close on {latest_date.isoformat()}",
        actor_subject=actor_subject,
        actor_username=actor_username,
    )
    return {
        "property_id": property_id,
        "business_date": latest_date.isoformat(),
        "synced_count": 1,
        "skipped_count": 0,
    }


def ar_aging_report(
    session: Session, *, property_id: str, as_of: date
) -> dict[str, object]:
    """Deterministic city-ledger AR aging buckets as of `as_of`."""
    rows = session.execute(
        select(ArInvoice, ArAccount.account_name)
        .join(ArAccount, ArInvoice.ar_account_id == ArAccount.ar_account_id)
        .where(
            ArInvoice.property_id == property_id,
            ArInvoice.status.in_(("open", "partial")),
            ArInvoice.invoice_date <= as_of,
        )
    ).all()
    paid_map = _receipt_totals_by_invoice(session, [inv.ar_invoice_id for inv, _ in rows])
    totals = _empty_buckets()
    by_acct: dict[int, tuple[str, dict[str, Decimal]]] = {}

    for inv, acct_name in rows:
        bal = Decimal(str(inv.amount)) - paid_map.get(inv.ar_invoice_id, _ZERO)
        if bal <= _ZERO:
            continue
        bucket = _aging_bucket(inv.due_date, as_of)
        totals[bucket] += bal
        if inv.ar_account_id not in by_acct:
            by_acct[inv.ar_account_id] = (acct_name, _empty_buckets())
        by_acct[inv.ar_account_id][1][bucket] += bal

    account_rows = [
        {
            "ar_account_id": acct_id,
            "account_name": name,
            **{k: _fmt(v) for k, v in buckets.items()},
            "total": _fmt(sum(buckets.values(), _ZERO)),
        }
        for acct_id, (name, buckets) in sorted(by_acct.items(), key=lambda item: item[1][0].lower())
    ]
    return {
        "property_id": property_id,
        "as_of": as_of.isoformat(),
        "totals": {
            **{k: _fmt(v) for k, v in totals.items()},
            "total": _fmt(sum(totals.values(), _ZERO)),
        },
        "accounts": account_rows,
    }


# =============================================================================
# ACCOUNTS PAYABLE (VENDORS, USALI-CODED BILLS, APPROVALS, PAYMENTS)
# =============================================================================


def create_ap_vendor(
    session: Session,
    *,
    property_id: str | None,
    name: str,
    default_account_code: str | None,
    payment_terms_days: int,
    is_1099: bool,
    notes: str | None,
    actor_subject: str,
) -> ApVendor:
    clean_name = name.strip()
    if not clean_name or len(clean_name) > 150:
        raise ArApValidationError("vendor name must be 1..150 characters")
    if payment_terms_days < 0:
        raise ArApValidationError("payment_terms_days must be non-negative")

    code: str | None = None
    if default_account_code and default_account_code.strip():
        code = default_account_code.strip()
        if gl_posting.has_active_chart(session) and code not in gl_posting.chart(session):
            raise ArApValidationError(f"unknown or inactive default_account_code {code!r}")

    exists = session.execute(
        select(ApVendor.vendor_id).where(ApVendor.name == clean_name)
    ).scalar_one_or_none()
    if exists is not None:
        raise ArApConflictError(f"vendor {clean_name!r} already exists in this organization")

    vendor = ApVendor(
        property_id=property_id,
        name=clean_name,
        default_account_code=code,
        payment_terms_days=payment_terms_days,
        is_1099=is_1099,
        notes=notes.strip()[:500] if notes and notes.strip() else None,
    )
    session.add(vendor)
    session.flush()
    session.add(
        AuditEvent(
            actor_subject=actor_subject,
            action="ap_vendor_created",
            resource_type="ap_vendor",
            resource_id=str(vendor.vendor_id),
        )
    )
    return vendor


def list_ap_vendors(
    session: Session, *, property_id: str | None = None
) -> list[dict[str, object]]:
    stmt = select(ApVendor)
    if property_id is not None:
        stmt = stmt.where(
            or_(ApVendor.property_id.is_(None), ApVendor.property_id == property_id)
        )
    stmt = stmt.order_by(ApVendor.name.asc())
    vendors = session.execute(stmt).scalars().all()
    return [
        {
            "vendor_id": v.vendor_id,
            "property_id": v.property_id,
            "name": v.name,
            "default_account_code": v.default_account_code,
            "payment_terms_days": v.payment_terms_days,
            "is_1099": v.is_1099,
            "is_active": v.is_active,
            "notes": v.notes,
            "created_at": v.created_at.isoformat(),
        }
        for v in vendors
    ]


def _payment_totals_by_bill(
    session: Session, bill_ids: Sequence[int]
) -> dict[int, Decimal]:
    if not bill_ids:
        return {}
    rows = session.execute(
        select(ApPayment.bill_id, func.coalesce(func.sum(ApPayment.amount), _ZERO))
        .where(ApPayment.bill_id.in_(bill_ids))
        .group_by(ApPayment.bill_id)
    ).all()
    return {bid: Decimal(str(total)) for bid, total in rows}


def create_ap_bill(
    session: Session,
    *,
    property_id: str,
    vendor_id: int,
    invoice_number: str,
    bill_date: date,
    due_date: date | None,
    lines: Sequence[BillLineInput],
    memo: str | None,
    actor_subject: str,
    actor_username: str,
) -> ApBill:
    vendor = session.get(ApVendor, vendor_id)
    if vendor is None or (vendor.property_id is not None and vendor.property_id != property_id):
        raise LookupError("vendor not found for this property")
    clean_num = invoice_number.strip()
    if not clean_num or len(clean_num) > 60:
        raise ArApValidationError("invoice_number must be 1..60 characters")
    if not lines:
        raise ArApValidationError("at least one USALI/GL coding line is required")

    active_chart = gl_posting.chart(session)
    total = _ZERO
    cleaned_lines: list[BillLineInput] = []
    for ln in lines:
        code = ln.account_code.strip()
        desc = ln.description.strip()
        if not desc:
            raise ArApValidationError("each bill line must have a description")
        if ln.amount <= _ZERO:
            raise ArApValidationError("each bill line amount must be positive")
        if code not in active_chart:
            raise ArApValidationError(f"unknown or inactive GL account_code {code!r}")
        amt = _q4(ln.amount)
        total += amt
        cleaned_lines.append(BillLineInput(account_code=code, description=desc[:255], amount=amt))

    dup = session.execute(
        select(ApBill.bill_id).where(
            ApBill.property_id == property_id,
            ApBill.vendor_id == vendor_id,
            ApBill.invoice_number == clean_num,
        )
    ).scalar_one_or_none()
    if dup is not None:
        raise ArApConflictError(
            f"bill {clean_num!r} already exists for vendor {vendor.name!r} at {property_id}"
        )

    resolved_due = due_date or (bill_date + timedelta(days=vendor.payment_terms_days))
    bill = ApBill(
        property_id=property_id,
        vendor_id=vendor_id,
        invoice_number=clean_num,
        bill_date=bill_date,
        due_date=resolved_due,
        total_amount=total,
        status="draft",
        memo=memo.strip()[:300] if memo and memo.strip() else None,
        created_by=(actor_username or actor_subject)[:120],
    )
    session.add(bill)
    session.flush()

    for ln in cleaned_lines:
        session.add(
            ApBillLine(
                bill_id=bill.bill_id,
                account_code=ln.account_code,
                description=ln.description,
                amount=ln.amount,
            )
        )
    session.flush()
    session.add(
        AuditEvent(
            actor_subject=actor_subject,
            action="ap_bill_created",
            resource_type="ap_bill",
            resource_id=str(bill.bill_id),
        )
    )
    return bill


def approve_ap_bill(
    session: Session,
    *,
    bill: ApBill,
    actor_subject: str,
    actor_username: str,
) -> ApBill:
    """Approve a draft vendor bill and post its balanced GL entry (`Debit Expense / Credit AP`)."""
    if bill.status != "draft":
        raise ArApConflictError(f"only draft bills can be approved (current status: {bill.status})")

    bill_lines = session.execute(
        select(ApBillLine).where(ApBillLine.bill_id == bill.bill_id).order_by(ApBillLine.bill_line_id.asc())
    ).scalars().all()
    if not bill_lines:
        raise ArApConflictError("cannot approve a bill with no coding lines")

    je_id: int | None = None
    if gl_posting.has_active_chart(session):
        ap_acct = gl_posting.role_account(session, "accounts_payable")
        je_lines: list[tuple[str, str, Decimal, str]] = [
            (ln.account_code, "Debit", Decimal(str(ln.amount)), ln.description)
            for ln in bill_lines
        ]
        je_lines.append(
            (ap_acct.account_code, "Credit", Decimal(str(bill.total_amount)), f"AP bill {bill.invoice_number}")
        )
        je = _post_balanced_entry(
            session,
            property_id=bill.property_id,
            entry_date=bill.bill_date,
            source_type="ap_bill",
            memo=f"AP bill {bill.invoice_number}",
            actor=actor_username or actor_subject,
            lines=je_lines,
        )
        je_id = je.entry_id if je is not None else None

    bill.status = "approved"
    bill.journal_entry_id = je_id
    bill.approved_by = (actor_username or actor_subject)[:120]
    bill.approved_at = datetime.now(UTC)
    session.flush()
    session.add(
        AuditEvent(
            actor_subject=actor_subject,
            action="ap_bill_approved",
            resource_type="ap_bill",
            resource_id=str(bill.bill_id),
        )
    )
    return bill


def void_ap_bill(
    session: Session,
    *,
    bill: ApBill,
    actor_subject: str,
    actor_username: str,
) -> ApBill:
    """Void an unpaid bill; if already posted to the GL, appends an immutable reversal entry."""
    if bill.status == "void":
        raise ArApConflictError("bill is already void")
    if bill.status in ("partial", "paid"):
        raise ArApConflictError("cannot void a bill with recorded payments")

    paid = _payment_totals_by_bill(session, [bill.bill_id]).get(bill.bill_id, _ZERO)
    if paid > _ZERO:
        raise ArApConflictError("cannot void a bill with recorded payments")

    if bill.journal_entry_id is not None and gl_posting.has_active_chart(session):
        orig_lines = session.execute(
            select(JournalLine)
            .where(JournalLine.entry_id == bill.journal_entry_id)
            .order_by(JournalLine.line_id.asc())
        ).scalars().all()
        flipped = [
            (
                jl.account_code,
                "Credit" if jl.posting == "Debit" else "Debit",
                Decimal(str(jl.amount)),
                f"Reversal: {jl.memo or bill.invoice_number}",
            )
            for jl in orig_lines
        ]
        rev = _post_balanced_entry(
            session,
            property_id=bill.property_id,
            entry_date=bill.bill_date,
            source_type="ap_bill_reversal",
            memo=f"Void AP bill {bill.invoice_number}",
            actor=actor_username or actor_subject,
            lines=flipped,
            reversal_of=bill.journal_entry_id,
        )
        bill.reversal_entry_id = rev.entry_id if rev is not None else None

    bill.status = "void"
    session.flush()
    session.add(
        AuditEvent(
            actor_subject=actor_subject,
            action="ap_bill_voided",
            resource_type="ap_bill",
            resource_id=str(bill.bill_id),
        )
    )
    return bill


def record_ap_payment(
    session: Session,
    *,
    bill: ApBill,
    payment_date: date,
    amount: Decimal,
    cash_account_code: str = "1000",
    bank_txn_id: int | None = None,
    reference: str | None = None,
    actor_subject: str,
    actor_username: str,
) -> ApPayment:
    """Record a payment against an approved bill and post `Debit AP / Credit Cash`."""
    if bill.status not in ("approved", "partial"):
        raise ArApConflictError(
            f"payments can only be recorded on approved bills (current status: {bill.status})"
        )
    if amount <= _ZERO:
        raise ArApValidationError("payment amount must be positive")

    already_paid = _payment_totals_by_bill(session, [bill.bill_id]).get(bill.bill_id, _ZERO)
    remaining = Decimal(str(bill.total_amount)) - already_paid
    if _q2(amount) > _q2(remaining):
        raise ArApConflictError(
            f"payment amount {_fmt(amount)} exceeds remaining balance {_fmt(remaining)}"
        )

    if bank_txn_id is not None and session.get(BankTransaction, bank_txn_id) is None:
        raise LookupError("referenced bank transaction not found")

    je_id: int | None = None
    if gl_posting.has_active_chart(session):
        ap_acct = gl_posting.role_account(session, "accounts_payable")
        memo = f"AP payment {bill.invoice_number}"
        je = _post_balanced_entry(
            session,
            property_id=bill.property_id,
            entry_date=payment_date,
            source_type="ap_payment",
            memo=memo,
            actor=actor_username or actor_subject,
            lines=[
                (ap_acct.account_code, "Debit", amount, memo),
                (cash_account_code, "Credit", amount, memo),
            ],
        )
        je_id = je.entry_id if je is not None else None

    payment = ApPayment(
        property_id=bill.property_id,
        bill_id=bill.bill_id,
        payment_date=payment_date,
        amount=_q4(amount),
        cash_account_code=cash_account_code,
        bank_txn_id=bank_txn_id,
        journal_entry_id=je_id,
        reference=reference.strip()[:120] if reference and reference.strip() else None,
        recorded_by=(actor_username or actor_subject)[:120],
    )
    session.add(payment)
    new_paid = already_paid + amount
    bill.status = "paid" if _q2(new_paid) >= _q2(Decimal(str(bill.total_amount))) else "partial"
    session.flush()
    session.add(
        AuditEvent(
            actor_subject=actor_subject,
            action="ap_payment_recorded",
            resource_type="ap_bill",
            resource_id=str(bill.bill_id),
        )
    )
    return payment


def list_ap_bills(
    session: Session,
    *,
    property_id: str,
    status: str | None = None,
) -> list[dict[str, object]]:
    stmt = (
        select(ApBill, ApVendor.name)
        .join(ApVendor, ApBill.vendor_id == ApVendor.vendor_id)
        .where(ApBill.property_id == property_id)
    )
    if status and status != "all":
        stmt = stmt.where(ApBill.status == status)
    stmt = stmt.order_by(ApBill.due_date.asc(), ApBill.bill_id.desc())
    rows = session.execute(stmt).all()
    bill_ids = [b.bill_id for b, _ in rows]
    paid_map = _payment_totals_by_bill(session, bill_ids)

    lines_by_bill: dict[int, list[dict[str, object]]] = defaultdict(list)
    if bill_ids:
        all_lines = session.execute(
            select(ApBillLine)
            .where(ApBillLine.bill_id.in_(bill_ids))
            .order_by(ApBillLine.bill_line_id.asc())
        ).scalars().all()
        for ln in all_lines:
            lines_by_bill[ln.bill_id].append(
                {
                    "bill_line_id": ln.bill_line_id,
                    "account_code": ln.account_code,
                    "description": ln.description,
                    "amount": _fmt(Decimal(str(ln.amount))),
                }
            )

    out: list[dict[str, object]] = []
    for b, vendor_name in rows:
        total = Decimal(str(b.total_amount))
        paid = paid_map.get(b.bill_id, _ZERO)
        remaining = _ZERO if b.status == "void" else max(_ZERO, total - paid)
        out.append(
            {
                "bill_id": b.bill_id,
                "property_id": b.property_id,
                "vendor_id": b.vendor_id,
                "vendor_name": vendor_name,
                "invoice_number": b.invoice_number,
                "bill_date": b.bill_date.isoformat(),
                "due_date": b.due_date.isoformat(),
                "total_amount": _fmt(total),
                "paid_amount": _fmt(paid),
                "balance_due": _fmt(remaining),
                "status": b.status,
                "memo": b.memo,
                "journal_entry_id": b.journal_entry_id,
                "reversal_entry_id": b.reversal_entry_id,
                "created_by": b.created_by,
                "approved_by": b.approved_by,
                "approved_at": b.approved_at.isoformat() if b.approved_at is not None else None,
                "created_at": b.created_at.isoformat(),
                "lines": lines_by_bill[b.bill_id],
            }
        )
    return out


def ap_aging_report(
    session: Session, *, property_id: str, as_of: date
) -> dict[str, object]:
    """Deterministic AP aging buckets for approved/partial bills as of `as_of`."""
    rows = session.execute(
        select(ApBill, ApVendor.name)
        .join(ApVendor, ApBill.vendor_id == ApVendor.vendor_id)
        .where(
            ApBill.property_id == property_id,
            ApBill.status.in_(("approved", "partial")),
            ApBill.bill_date <= as_of,
        )
    ).all()
    paid_map = _payment_totals_by_bill(session, [b.bill_id for b, _ in rows])
    totals = _empty_buckets()
    by_vendor: dict[int, tuple[str, dict[str, Decimal]]] = {}

    for b, vendor_name in rows:
        bal = Decimal(str(b.total_amount)) - paid_map.get(b.bill_id, _ZERO)
        if bal <= _ZERO:
            continue
        bucket = _aging_bucket(b.due_date, as_of)
        totals[bucket] += bal
        if b.vendor_id not in by_vendor:
            by_vendor[b.vendor_id] = (vendor_name, _empty_buckets())
        by_vendor[b.vendor_id][1][bucket] += bal

    vendor_rows = [
        {
            "vendor_id": vid,
            "vendor_name": name,
            **{k: _fmt(v) for k, v in buckets.items()},
            "total": _fmt(sum(buckets.values(), _ZERO)),
        }
        for vid, (name, buckets) in sorted(by_vendor.items(), key=lambda item: item[1][0].lower())
    ]
    return {
        "property_id": property_id,
        "as_of": as_of.isoformat(),
        "totals": {
            **{k: _fmt(v) for k, v in totals.items()},
            "total": _fmt(sum(totals.values(), _ZERO)),
        },
        "vendors": vendor_rows,
    }
