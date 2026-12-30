"""The /api/arap surface (OH-29): City-ledger AR and USALI-coded AP.

Authorization:
- Reads (`GET /ar/...`, `GET /ap/...`): `require_operator` + `_require_readable_property`.
- Writes (`POST /ar/...`, `POST /ap/...`): `org_admin | accountant | property_gm`
  + `_require_readable_property` (property GMs confined to assigned properties;
  department_manager / payroll_admin remain read-only).
"""

from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from usali import ap_batch_export, arap, fiscal, gl_posting
from usali.auth import (
    ACCOUNTANT,
    ORG_ADMIN,
    PROPERTY_GM,
    Principal,
    request_session_factory,
    require_grants,
    require_operator,
)
from usali.models import ApBill, ApVendor, ArInvoice, AuditEvent
from usali.workforce import _require_readable_property, resolve_scope

router = APIRouter(prefix="/api/arap")

require_arap_writer = require_grants(ORG_ADMIN, ACCOUNTANT, PROPERTY_GM)


def _session(request: Request) -> Session:
    return request_session_factory(request)()


# --- Wire bodies -------------------------------------------------------------


class CreateArAccountBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    property_id: str = Field(min_length=1, max_length=50)
    account_name: str = Field(min_length=1, max_length=150)
    account_code: str | None = Field(default=None, max_length=40)
    payment_terms_days: int = Field(default=30, ge=0, le=365)
    notes: str | None = Field(default=None, max_length=500)


class CreateArInvoiceBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    property_id: str = Field(min_length=1, max_length=50)
    ar_account_id: int
    invoice_number: str = Field(min_length=1, max_length=60)
    invoice_date: date
    due_date: date | None = None
    amount: Decimal = Field(gt=Decimal("0"))
    memo: str | None = Field(default=None, max_length=300)


class ApplyArReceiptBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    receipt_date: date
    amount: Decimal = Field(gt=Decimal("0"))
    cash_account_code: str = Field(default="1000", min_length=1, max_length=20)
    bank_txn_id: int | None = None
    reference: str | None = Field(default=None, max_length=120)


class SyncArBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    property_id: str = Field(min_length=1, max_length=50)


class CreateApVendorBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    property_id: str | None = Field(default=None, max_length=50)
    name: str = Field(min_length=1, max_length=150)
    default_account_code: str | None = Field(default=None, max_length=20)
    payment_terms_days: int = Field(default=30, ge=0, le=365)
    is_1099: bool = False
    notes: str | None = Field(default=None, max_length=500)


class ApBillLineBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_code: str = Field(min_length=1, max_length=20)
    description: str = Field(min_length=1, max_length=255)
    amount: Decimal = Field(gt=Decimal("0"))


class CreateApBillBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    property_id: str = Field(min_length=1, max_length=50)
    vendor_id: int
    invoice_number: str = Field(min_length=1, max_length=60)
    bill_date: date
    due_date: date | None = None
    lines: list[ApBillLineBody] = Field(min_length=1, max_length=100)
    memo: str | None = Field(default=None, max_length=300)


class RecordApPaymentBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    payment_date: date
    amount: Decimal = Field(gt=Decimal("0"))
    cash_account_code: str = Field(default="1000", min_length=1, max_length=20)
    bank_txn_id: int | None = None
    reference: str | None = Field(default=None, max_length=120)


class BatchOriginatorBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=150)
    bank_id: str = Field(default="", max_length=64)
    account_number: str = Field(min_length=1, max_length=64)
    bic: str | None = Field(default=None, max_length=20)
    user_id: str | None = Field(default=None, max_length=32)
    fi_code: str | None = Field(default=None, max_length=10)


class BatchPaymentTargetBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bill_id: int
    bank_id: str = Field(default="", max_length=64)
    account_number: str = Field(min_length=1, max_length=64)
    bic: str | None = Field(default=None, max_length=20)
    reference: str | None = Field(default=None, max_length=140)


class ApBatchExportBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    property_id: str = Field(min_length=1, max_length=50)
    format: ap_batch_export.ApBatchFormat
    execution_date: date
    originator: BatchOriginatorBody
    payments: list[BatchPaymentTargetBody] = Field(min_length=1, max_length=200)


# --- AR endpoints ------------------------------------------------------------


@router.get("/ar/accounts")
def get_ar_accounts(
    request: Request,
    property_id: str = Query(min_length=1, max_length=50),
    principal: Principal = Depends(require_operator),
) -> dict[str, object]:
    with _session(request) as session:
        _require_readable_property(session, resolve_scope(principal, session), property_id)
        return {"property_id": property_id, "accounts": arap.list_ar_accounts(session, property_id=property_id)}


@router.post("/ar/accounts", status_code=201)
def post_ar_account(
    body: CreateArAccountBody,
    request: Request,
    principal: Principal = Depends(require_arap_writer),
) -> dict[str, object]:
    with _session(request) as session:
        _require_readable_property(session, resolve_scope(principal, session), body.property_id)
        try:
            acct = arap.create_ar_account(
                session,
                property_id=body.property_id,
                account_name=body.account_name,
                account_code=body.account_code,
                payment_terms_days=body.payment_terms_days,
                notes=body.notes,
                actor_subject=principal.subject,
            )
        except arap.ArApValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except arap.ArApConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        session.commit()
        return {
            "ar_account_id": acct.ar_account_id,
            "property_id": acct.property_id,
            "account_name": acct.account_name,
            "account_code": acct.account_code,
            "payment_terms_days": acct.payment_terms_days,
            "is_active": acct.is_active,
            "notes": acct.notes,
            "created_at": acct.created_at.isoformat(),
        }


@router.get("/ar/invoices")
def get_ar_invoices(
    request: Request,
    property_id: str = Query(min_length=1, max_length=50),
    status: str | None = Query(default=None, max_length=20),
    principal: Principal = Depends(require_operator),
) -> dict[str, object]:
    with _session(request) as session:
        _require_readable_property(session, resolve_scope(principal, session), property_id)
        return {
            "property_id": property_id,
            "invoices": arap.list_ar_invoices(session, property_id=property_id, status=status),
        }


@router.post("/ar/invoices", status_code=201)
def post_ar_invoice(
    body: CreateArInvoiceBody,
    request: Request,
    principal: Principal = Depends(require_arap_writer),
) -> dict[str, object]:
    with _session(request) as session:
        _require_readable_property(session, resolve_scope(principal, session), body.property_id)
        try:
            inv = arap.create_ar_invoice(
                session,
                property_id=body.property_id,
                ar_account_id=body.ar_account_id,
                invoice_number=body.invoice_number,
                invoice_date=body.invoice_date,
                due_date=body.due_date,
                amount=body.amount,
                memo=body.memo,
                actor_subject=principal.subject,
                actor_username=principal.username,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except arap.ArApValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except arap.ArApConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        session.commit()
        items = [
            i for i in arap.list_ar_invoices(session, property_id=body.property_id)
            if i["ar_invoice_id"] == inv.ar_invoice_id
        ]
        return items[0]


@router.post("/ar/invoices/{invoice_id}/receipts", status_code=201)
def post_ar_receipt(
    invoice_id: int,
    body: ApplyArReceiptBody,
    request: Request,
    principal: Principal = Depends(require_arap_writer),
) -> dict[str, object]:
    with _session(request) as session:
        inv = session.get(ArInvoice, invoice_id)
        if inv is None:
            raise HTTPException(status_code=404, detail="AR invoice not found")
        _require_readable_property(session, resolve_scope(principal, session), inv.property_id)
        try:
            rec = arap.apply_ar_receipt(
                session,
                invoice=inv,
                receipt_date=body.receipt_date,
                amount=body.amount,
                cash_account_code=body.cash_account_code,
                bank_txn_id=body.bank_txn_id,
                reference=body.reference,
                actor_subject=principal.subject,
                actor_username=principal.username,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except arap.ArApValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except (
            arap.ArApConflictError,
            fiscal.FiscalCalendarNotConfigured,
            gl_posting.PeriodClosedError,
            gl_posting.SystemRoleMissingError,
        ) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        session.commit()
        return {
            "ar_receipt_id": rec.ar_receipt_id,
            "ar_invoice_id": rec.ar_invoice_id,
            "receipt_date": rec.receipt_date.isoformat(),
            "amount": arap._fmt(Decimal(str(rec.amount))),
            "cash_account_code": rec.cash_account_code,
            "bank_txn_id": rec.bank_txn_id,
            "journal_entry_id": rec.journal_entry_id,
            "invoice_status": inv.status,
        }


@router.post("/ar/sync-from-pms")
def post_ar_sync_from_pms(
    body: SyncArBody,
    request: Request,
    principal: Principal = Depends(require_arap_writer),
) -> dict[str, object]:
    with _session(request) as session:
        _require_readable_property(session, resolve_scope(principal, session), body.property_id)
        out = arap.sync_ar_from_pms(
            session,
            property_id=body.property_id,
            actor_subject=principal.subject,
            actor_username=principal.username,
        )
        session.commit()
        return out


@router.get("/ar/aging")
def get_ar_aging(
    request: Request,
    property_id: str = Query(min_length=1, max_length=50),
    as_of: date | None = Query(default=None),
    principal: Principal = Depends(require_operator),
) -> dict[str, object]:
    with _session(request) as session:
        _require_readable_property(session, resolve_scope(principal, session), property_id)
        return arap.ar_aging_report(
            session, property_id=property_id, as_of=as_of or date.today()
        )


# --- AP endpoints ------------------------------------------------------------


@router.get("/ap/vendors")
def get_ap_vendors(
    request: Request,
    property_id: str | None = Query(default=None, max_length=50),
    principal: Principal = Depends(require_operator),
) -> dict[str, object]:
    with _session(request) as session:
        if property_id is not None:
            _require_readable_property(session, resolve_scope(principal, session), property_id)
        return {"vendors": arap.list_ap_vendors(session, property_id=property_id)}


@router.post("/ap/vendors", status_code=201)
def post_ap_vendor(
    body: CreateApVendorBody,
    request: Request,
    principal: Principal = Depends(require_arap_writer),
) -> dict[str, object]:
    with _session(request) as session:
        if body.property_id is not None:
            _require_readable_property(session, resolve_scope(principal, session), body.property_id)
        try:
            vendor = arap.create_ap_vendor(
                session,
                property_id=body.property_id,
                name=body.name,
                default_account_code=body.default_account_code,
                payment_terms_days=body.payment_terms_days,
                is_1099=body.is_1099,
                notes=body.notes,
                actor_subject=principal.subject,
            )
        except arap.ArApValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except arap.ArApConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        session.commit()
        return {
            "vendor_id": vendor.vendor_id,
            "property_id": vendor.property_id,
            "name": vendor.name,
            "default_account_code": vendor.default_account_code,
            "payment_terms_days": vendor.payment_terms_days,
            "is_1099": vendor.is_1099,
            "is_active": vendor.is_active,
            "notes": vendor.notes,
            "created_at": vendor.created_at.isoformat(),
        }


@router.get("/ap/bills")
def get_ap_bills(
    request: Request,
    property_id: str = Query(min_length=1, max_length=50),
    status: str | None = Query(default=None, max_length=20),
    principal: Principal = Depends(require_operator),
) -> dict[str, object]:
    with _session(request) as session:
        _require_readable_property(session, resolve_scope(principal, session), property_id)
        return {
            "property_id": property_id,
            "bills": arap.list_ap_bills(session, property_id=property_id, status=status),
        }


@router.post("/ap/bills", status_code=201)
def post_ap_bill(
    body: CreateApBillBody,
    request: Request,
    principal: Principal = Depends(require_arap_writer),
) -> dict[str, object]:
    with _session(request) as session:
        _require_readable_property(session, resolve_scope(principal, session), body.property_id)
        try:
            bill = arap.create_ap_bill(
                session,
                property_id=body.property_id,
                vendor_id=body.vendor_id,
                invoice_number=body.invoice_number,
                bill_date=body.bill_date,
                due_date=body.due_date,
                lines=[
                    arap.BillLineInput(
                        account_code=ln.account_code,
                        description=ln.description,
                        amount=ln.amount,
                    )
                    for ln in body.lines
                ],
                memo=body.memo,
                actor_subject=principal.subject,
                actor_username=principal.username,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except arap.ArApValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except arap.ArApConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        session.commit()
        items = [
            b for b in arap.list_ap_bills(session, property_id=body.property_id)
            if b["bill_id"] == bill.bill_id
        ]
        return items[0]


@router.post("/ap/bills/{bill_id}/approve")
def post_approve_ap_bill(
    bill_id: int,
    request: Request,
    principal: Principal = Depends(require_arap_writer),
) -> dict[str, object]:
    with _session(request) as session:
        bill = session.get(ApBill, bill_id)
        if bill is None:
            raise HTTPException(status_code=404, detail="AP bill not found")
        _require_readable_property(session, resolve_scope(principal, session), bill.property_id)
        try:
            arap.approve_ap_bill(
                session,
                bill=bill,
                actor_subject=principal.subject,
                actor_username=principal.username,
            )
        except arap.ArApValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except (
            arap.ArApConflictError,
            fiscal.FiscalCalendarNotConfigured,
            gl_posting.PeriodClosedError,
            gl_posting.SystemRoleMissingError,
        ) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        session.commit()
        items = [
            b for b in arap.list_ap_bills(session, property_id=bill.property_id)
            if b["bill_id"] == bill.bill_id
        ]
        return items[0]


@router.post("/ap/bills/{bill_id}/void")
def post_void_ap_bill(
    bill_id: int,
    request: Request,
    principal: Principal = Depends(require_arap_writer),
) -> dict[str, object]:
    with _session(request) as session:
        bill = session.get(ApBill, bill_id)
        if bill is None:
            raise HTTPException(status_code=404, detail="AP bill not found")
        _require_readable_property(session, resolve_scope(principal, session), bill.property_id)
        try:
            arap.void_ap_bill(
                session,
                bill=bill,
                actor_subject=principal.subject,
                actor_username=principal.username,
            )
        except (
            arap.ArApConflictError,
            fiscal.FiscalCalendarNotConfigured,
            gl_posting.PeriodClosedError,
            gl_posting.SystemRoleMissingError,
        ) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        session.commit()
        items = [
            b for b in arap.list_ap_bills(session, property_id=bill.property_id)
            if b["bill_id"] == bill.bill_id
        ]
        return items[0]


@router.post("/ap/bills/{bill_id}/payments", status_code=201)
def post_ap_payment(
    bill_id: int,
    body: RecordApPaymentBody,
    request: Request,
    principal: Principal = Depends(require_arap_writer),
) -> dict[str, object]:
    with _session(request) as session:
        bill = session.get(ApBill, bill_id)
        if bill is None:
            raise HTTPException(status_code=404, detail="AP bill not found")
        _require_readable_property(session, resolve_scope(principal, session), bill.property_id)
        try:
            pay = arap.record_ap_payment(
                session,
                bill=bill,
                payment_date=body.payment_date,
                amount=body.amount,
                cash_account_code=body.cash_account_code,
                bank_txn_id=body.bank_txn_id,
                reference=body.reference,
                actor_subject=principal.subject,
                actor_username=principal.username,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except arap.ArApValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except (
            arap.ArApConflictError,
            fiscal.FiscalCalendarNotConfigured,
            gl_posting.PeriodClosedError,
            gl_posting.SystemRoleMissingError,
        ) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        session.commit()
        return {
            "ap_payment_id": pay.ap_payment_id,
            "bill_id": pay.bill_id,
            "payment_date": pay.payment_date.isoformat(),
            "amount": arap._fmt(Decimal(str(pay.amount))),
            "cash_account_code": pay.cash_account_code,
            "bank_txn_id": pay.bank_txn_id,
            "journal_entry_id": pay.journal_entry_id,
            "bill_status": bill.status,
        }


@router.get("/ap/aging")
def get_ap_aging(
    request: Request,
    property_id: str = Query(min_length=1, max_length=50),
    as_of: date | None = Query(default=None),
    principal: Principal = Depends(require_operator),
) -> dict[str, object]:
    with _session(request) as session:
        _require_readable_property(session, resolve_scope(principal, session), property_id)
        return arap.ap_aging_report(
            session, property_id=property_id, as_of=as_of or date.today()
        )


@router.post("/ap/batch-export")
def post_ap_batch_export(
    body: ApBatchExportBody,
    request: Request,
    principal: Principal = Depends(require_arap_writer),
) -> Response:
    """Generate a stateless international AP bank batch file from approved/partial bills.

    Transient originator and payee bank details are validated and rendered in-memory;
    zero account numbers, sort codes, BSBs, or IBANs are persisted or logged.
    """
    with _session(request) as session:
        _require_readable_property(session, resolve_scope(principal, session), body.property_id)

        bill_ids = [p.bill_id for p in body.payments]
        if len(set(bill_ids)) != len(bill_ids):
            raise HTTPException(
                status_code=422,
                detail="duplicate bill_id values are not allowed in a batch export",
            )

        rows = session.execute(
            select(ApBill, ApVendor.name)
            .join(ApVendor, ApBill.vendor_id == ApVendor.vendor_id)
            .where(
                ApBill.property_id == body.property_id,
                ApBill.bill_id.in_(bill_ids),
            )
        ).all()
        by_id: dict[int, tuple[ApBill, str]] = {bill.bill_id: (bill, vname) for bill, vname in rows}

        paid_map = arap._payment_totals_by_bill(session, bill_ids)
        zero = Decimal("0")
        items: list[ap_batch_export.BatchPaymentItem] = []

        for target in body.payments:
            found = by_id.get(target.bill_id)
            if found is None:
                raise HTTPException(
                    status_code=404,
                    detail=f"AP bill {target.bill_id} not found for property {body.property_id}",
                )
            bill, vendor_name = found
            if bill.status not in ("approved", "partial"):
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"AP bill {bill.bill_id} must be approved or partial to export "
                        f"(current status: {bill.status})"
                    ),
                )
            paid = paid_map.get(bill.bill_id, zero)
            balance_due = arap._q2(Decimal(str(bill.total_amount)) - paid)
            if balance_due <= zero:
                raise HTTPException(
                    status_code=409,
                    detail=f"AP bill {bill.bill_id} has no remaining balance due",
                )
            ref = (
                target.reference.strip()
                if target.reference and target.reference.strip()
                else bill.invoice_number
            )
            items.append(
                ap_batch_export.BatchPaymentItem(
                    bill_id=bill.bill_id,
                    invoice_number=bill.invoice_number,
                    vendor_name=vendor_name,
                    amount=balance_due,
                    reference=ref,
                    bank_id=target.bank_id,
                    account_number=target.account_number,
                    bic=target.bic,
                )
            )

        originator = ap_batch_export.BatchOriginator(
            name=body.originator.name,
            bank_id=body.originator.bank_id,
            account_number=body.originator.account_number,
            currency=ap_batch_export.RAIL_CURRENCY[body.format],
            bic=body.originator.bic,
            user_id=body.originator.user_id,
            fi_code=body.originator.fi_code,
        )

        try:
            payload, safe_filename, media_type = ap_batch_export.render_ap_batch(
                body.format,
                originator,
                items,
                body.execution_date,
                property_id=body.property_id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        session.add(
            AuditEvent(
                actor_subject=principal.subject,
                action="ap_batch_exported",
                resource_type="property",
                resource_id=body.property_id,
            )
        )
        session.commit()

        return Response(
            content=payload,
            media_type=media_type,
            headers={"Content-Disposition": f'attachment; filename="{safe_filename}"'},
        )
