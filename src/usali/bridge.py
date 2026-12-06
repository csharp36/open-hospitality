"""GOP-to-net-income bridge and Debt Service Coverage Ratio (DSCR) (OH-10 / #12).

Extends the operating statement below Gross Operating Profit (GOP) per USALI
12th ed.:
  Total Operating Revenue
  − Total Operating Expenses
  = Gross Operating Profit (GOP)
  − Management Fees (Schedule 10 / 6100 or policy % of rev & GOP)
  − Non-Operating Fixed Charges (Property Taxes, Insurance, Rent, Other Non-Op)
  = EBITDA
  − FF&E Reserve (6400 or policy % of Total Operating Revenue)
  = NOI (EBITDA Less Replacement Reserve)
  − Interest Expense (6500 or active debt schedule)
  − Depreciation & Amortization (6600 or policy monthly amount)
  = Net Income (Pre-Tax)

  DSCR = NOI ÷ Total Debt Service (Principal + Interest)

Invariants:
- Starting GOP delegates strictly to `performance.operating_profitability`,
  inheriting both ADR-010 withholding and per-day `_discloses` labor suppression.
- Posted GL activity on below-GOP accounts always takes precedence (`source="gl"`),
  with policy parameters (`source="policy"`) and active debt tranches
  (`source="debt_schedule"`) transparently filling unbooked below-GOP items.
- Exact `Decimal` arithmetic throughout; monthly amounts prorate by summing
  `1 / days_in_month(d)` per calendar day in `[from_date, to_date]`.
"""

from calendar import monthrange
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from usali import inventory, performance
from usali.models import (
    AuditEvent,
    GlAccount,
    JournalEntry,
    JournalLine,
    Property,
    PropertyBridgeConfig,
    PropertyDebtTranche,
    PropertyStatConfig,
)

_ZERO = Decimal("0")
_Q2 = Decimal("0.01")
_Q4 = Decimal("0.0001")

DEFINITIONS: dict[str, str] = {
    "gop": "Total Operating Revenue − Total Operating Expenses (Departmental & Undistributed).",
    "ebitda": "GOP − Management Fees (USALI Schedule 10) − Non-Operating Fixed Charges (Property Taxes, Insurance, Rent, and other Schedule 11 Non-Operating items).",
    "noi": "EBITDA − FF&E / Replacement Reserve (USALI 12th ed. EBITDA Less Replacement Reserve).",
    "net_income": "NOI − Interest Expense − Depreciation & Amortization (Pre-Tax Net Income).",
    "dscr": "NOI ÷ Total Debt Service (Scheduled Principal + Interest for active debt tranches in the window).",
}


class BridgeValidationError(ValueError):
    """Invalid input to bridge config or debt tranche endpoints."""


def _q2(val: Decimal) -> Decimal:
    return val.quantize(_Q2)


def _q4(val: Decimal) -> Decimal:
    return val.quantize(_Q4)


def _fmt2(val: Decimal | None) -> str | None:
    return None if val is None else str(_q2(val))


def _fmt4(val: Decimal | None) -> str | None:
    return None if val is None else str(_q4(val))


def month_fraction(start: date, end: date) -> Decimal:
    """Exact calendar-month fraction covered by `[start, end]`: sums
    `1 / days_in_month(d)` for every day so any full month equals exactly `1`."""
    total = _ZERO
    cur = start
    while cur <= end:
        dim = monthrange(cur.year, cur.month)[1]
        total += Decimal("1") / Decimal(dim)
        cur += timedelta(days=1)
    return total


def _overlap_month_fraction(
    win_start: date, win_end: date, loan_start: date, loan_end: date
) -> Decimal:
    s = max(win_start, loan_start)
    e = min(win_end, loan_end)
    if e < s:
        return _ZERO
    return month_fraction(s, e)


def serialize_config(cfg: PropertyBridgeConfig | None, property_id: str) -> dict[str, object]:
    if cfg is None:
        return {
            "property_id": property_id,
            "configured": False,
            "base_mgmt_fee_pct": "0.0000",
            "incentive_mgmt_fee_pct": "0.0000",
            "ffe_reserve_pct": "0.0400",
            "monthly_property_tax": "0.00",
            "monthly_insurance": "0.00",
            "monthly_rent_fixed": "0.00",
            "monthly_depreciation": "0.00",
            "min_dscr_covenant": None,
            "updated_by": None,
            "updated_at": None,
        }
    return {
        "property_id": cfg.property_id,
        "configured": True,
        "base_mgmt_fee_pct": str(_q4(Decimal(str(cfg.base_mgmt_fee_pct)))),
        "incentive_mgmt_fee_pct": str(_q4(Decimal(str(cfg.incentive_mgmt_fee_pct)))),
        "ffe_reserve_pct": str(_q4(Decimal(str(cfg.ffe_reserve_pct)))),
        "monthly_property_tax": str(_q2(Decimal(str(cfg.monthly_property_tax)))),
        "monthly_insurance": str(_q2(Decimal(str(cfg.monthly_insurance)))),
        "monthly_rent_fixed": str(_q2(Decimal(str(cfg.monthly_rent_fixed)))),
        "monthly_depreciation": str(_q2(Decimal(str(cfg.monthly_depreciation)))),
        "min_dscr_covenant": (
            str(_q4(Decimal(str(cfg.min_dscr_covenant))))
            if cfg.min_dscr_covenant is not None
            else None
        ),
        "updated_by": cfg.updated_by,
        "updated_at": cfg.updated_at.isoformat(),
    }


def serialize_tranche(t: PropertyDebtTranche) -> dict[str, object]:
    return {
        "tranche_id": t.tranche_id,
        "property_id": t.property_id,
        "lender_name": t.lender_name,
        "tranche_name": t.tranche_name,
        "original_principal": str(_q2(Decimal(str(t.original_principal)))),
        "current_balance": str(_q2(Decimal(str(t.current_balance)))),
        "annual_interest_rate": str(Decimal(str(t.annual_interest_rate)).quantize(Decimal("0.00001"))),
        "monthly_principal": str(_q2(Decimal(str(t.monthly_principal)))),
        "monthly_interest": str(_q2(Decimal(str(t.monthly_interest)))),
        "monthly_debt_service": str(
            _q2(Decimal(str(t.monthly_principal)) + Decimal(str(t.monthly_interest)))
        ),
        "start_date": t.start_date.isoformat(),
        "maturity_date": t.maturity_date.isoformat(),
        "is_active": t.is_active,
        "notes": t.notes,
        "created_by": t.created_by,
        "created_at": t.created_at.isoformat(),
    }


def upsert_bridge_config(
    session: Session,
    *,
    property_id: str,
    base_mgmt_fee_pct: Decimal,
    incentive_mgmt_fee_pct: Decimal,
    ffe_reserve_pct: Decimal,
    monthly_property_tax: Decimal,
    monthly_insurance: Decimal,
    monthly_rent_fixed: Decimal,
    monthly_depreciation: Decimal,
    min_dscr_covenant: Decimal | None,
    actor_subject: str,
    actor_username: str,
) -> PropertyBridgeConfig:
    if session.get(Property, property_id) is None:
        raise LookupError(f"property {property_id!r} not found")
    for label, pct in (
        ("base_mgmt_fee_pct", base_mgmt_fee_pct),
        ("incentive_mgmt_fee_pct", incentive_mgmt_fee_pct),
        ("ffe_reserve_pct", ffe_reserve_pct),
    ):
        if pct < _ZERO or pct > Decimal("1"):
            raise BridgeValidationError(f"{label} must be between 0 and 1 (decimal fraction)")
    for label, amt in (
        ("monthly_property_tax", monthly_property_tax),
        ("monthly_insurance", monthly_insurance),
        ("monthly_rent_fixed", monthly_rent_fixed),
        ("monthly_depreciation", monthly_depreciation),
    ):
        if amt < _ZERO:
            raise BridgeValidationError(f"{label} must be non-negative")
    if min_dscr_covenant is not None and min_dscr_covenant <= _ZERO:
        raise BridgeValidationError("min_dscr_covenant must be positive")

    cfg = session.get(PropertyBridgeConfig, property_id)
    now = datetime.now(UTC)
    actor = (actor_username or actor_subject)[:120]
    if cfg is None:
        cfg = PropertyBridgeConfig(
            property_id=property_id,
            base_mgmt_fee_pct=base_mgmt_fee_pct,
            incentive_mgmt_fee_pct=incentive_mgmt_fee_pct,
            ffe_reserve_pct=ffe_reserve_pct,
            monthly_property_tax=monthly_property_tax,
            monthly_insurance=monthly_insurance,
            monthly_rent_fixed=monthly_rent_fixed,
            monthly_depreciation=monthly_depreciation,
            min_dscr_covenant=min_dscr_covenant,
            updated_by=actor,
            updated_at=now,
        )
        session.add(cfg)
    else:
        cfg.base_mgmt_fee_pct = base_mgmt_fee_pct
        cfg.incentive_mgmt_fee_pct = incentive_mgmt_fee_pct
        cfg.ffe_reserve_pct = ffe_reserve_pct
        cfg.monthly_property_tax = monthly_property_tax
        cfg.monthly_insurance = monthly_insurance
        cfg.monthly_rent_fixed = monthly_rent_fixed
        cfg.monthly_depreciation = monthly_depreciation
        cfg.min_dscr_covenant = min_dscr_covenant
        cfg.updated_by = actor
        cfg.updated_at = now
    session.flush()
    session.add(
        AuditEvent(
            actor_subject=actor_subject,
            action="bridge_config_updated",
            resource_type="property_bridge_config",
            resource_id=property_id,
        )
    )
    return cfg


def create_debt_tranche(
    session: Session,
    *,
    property_id: str,
    lender_name: str,
    tranche_name: str,
    original_principal: Decimal,
    current_balance: Decimal,
    annual_interest_rate: Decimal,
    monthly_principal: Decimal,
    monthly_interest: Decimal,
    start_date: date,
    maturity_date: date,
    notes: str | None,
    actor_subject: str,
    actor_username: str,
) -> PropertyDebtTranche:
    if session.get(Property, property_id) is None:
        raise LookupError(f"property {property_id!r} not found")
    if not lender_name.strip() or not tranche_name.strip():
        raise BridgeValidationError("lender_name and tranche_name are required")
    if original_principal <= _ZERO:
        raise BridgeValidationError("original_principal must be positive")
    if current_balance < _ZERO or annual_interest_rate < _ZERO:
        raise BridgeValidationError("balance and rate must be non-negative")
    if monthly_principal < _ZERO or monthly_interest < _ZERO:
        raise BridgeValidationError("monthly principal and interest must be non-negative")
    if maturity_date < start_date:
        raise BridgeValidationError("maturity_date must be on or after start_date")

    tranche = PropertyDebtTranche(
        property_id=property_id,
        lender_name=lender_name.strip()[:150],
        tranche_name=tranche_name.strip()[:120],
        original_principal=original_principal,
        current_balance=current_balance,
        annual_interest_rate=annual_interest_rate,
        monthly_principal=monthly_principal,
        monthly_interest=monthly_interest,
        start_date=start_date,
        maturity_date=maturity_date,
        is_active=True,
        notes=notes.strip()[:500] if notes and notes.strip() else None,
        created_by=(actor_username or actor_subject)[:120],
    )
    session.add(tranche)
    session.flush()
    session.add(
        AuditEvent(
            actor_subject=actor_subject,
            action="debt_tranche_created",
            resource_type="property_debt_tranche",
            resource_id=str(tranche.tranche_id),
        )
    )
    return tranche


def deactivate_debt_tranche(
    session: Session,
    *,
    tranche: PropertyDebtTranche,
    actor_subject: str,
) -> PropertyDebtTranche:
    tranche.is_active = False
    session.flush()
    session.add(
        AuditEvent(
            actor_subject=actor_subject,
            action="debt_tranche_deactivated",
            resource_type="property_debt_tranche",
            resource_id=str(tranche.tranche_id),
        )
    )
    return tranche


def _below_gop_gl_nets(
    session: Session, *, property_id: str, start: date, end: date
) -> dict[str, Decimal]:
    """Return posted GL net (`Debit - Credit`) for below-GOP expense accounts
    keyed by `account_code`."""
    prop = session.get(Property, property_id)
    acct_stmt = select(GlAccount).where(
        GlAccount.is_active.is_(True),
        GlAccount.account_type == "expense",
    )
    if prop is not None:
        acct_stmt = acct_stmt.where(GlAccount.org_id == prop.org_id)
    accounts = {a.account_code: a for a in session.scalars(acct_stmt).all()}

    rows = session.execute(
        select(
            JournalLine.account_code,
            JournalLine.posting,
            func.coalesce(func.sum(JournalLine.amount), _ZERO),
        )
        .join(JournalEntry, JournalLine.entry_id == JournalEntry.entry_id)
        .where(
            JournalEntry.property_id == property_id,
            JournalEntry.business_date >= start,
            JournalEntry.business_date <= end,
        )
        .group_by(JournalLine.account_code, JournalLine.posting)
    ).all()

    nets: dict[str, Decimal] = {}
    for code, posting, raw_amt in rows:
        acct = accounts.get(code)
        if acct is None:
            continue
        is_below = acct.usali_schedule_id in (10, 11) or acct.usali_major_category == "Non-Operating"
        if not is_below:
            continue
        amt = Decimal(str(raw_amt))
        delta = amt if posting == "Debit" else -amt
        nets[code] = nets.get(code, _ZERO) + delta
    return nets


def compute_gop_bridge(
    session: Session,
    *,
    property_id: str,
    from_date: date,
    to_date: date,
) -> dict[str, object]:
    """Compute the full USALI GOP-to-Net-Income bridge and DSCR for `[from_date, to_date]`."""
    if to_date < from_date:
        raise BridgeValidationError("to_date must not precede from_date")
    prop = session.get(Property, property_id)
    if prop is None:
        raise LookupError(f"property {property_id!r} not found")

    cfg = session.get(PropertyBridgeConfig, property_id)
    tranches = list(
        session.scalars(
            select(PropertyDebtTranche)
            .where(PropertyDebtTranche.property_id == property_id)
            .order_by(PropertyDebtTranche.is_active.desc(), PropertyDebtTranche.tranche_id.asc())
        ).all()
    )
    active_tranches = [t for t in tranches if t.is_active]

    stat_cfg = session.get(PropertyStatConfig, property_id)
    basis = stat_cfg.adr_room_basis if stat_cfg is not None else "as_reported"

    # Starting GOP via the authoritative performance engine (inherits ADR-010 & _discloses!)
    prof: performance.OperatingProfitability | None = None
    gop_unavailable_reason: str | None = None
    try:
        m = performance.core_metrics(session, property_id, from_date, to_date, basis=basis)
        prof = performance.operating_profitability(session, property_id, from_date, to_date, metrics=m)
    except (
        inventory.InventoryNotConfigured,
        inventory.InventoryInconsistent,
        performance.AdrBasisUnavailable,
        performance.SegmentInconsistent,
    ) as exc:
        gop_unavailable_reason = str(exc)

    if prof is not None:
        if prof.gop_suppressed:
            gop_unavailable_reason = (
                "GOP and downstream EBITDA/NOI/Net Income/DSCR are withheld because "
                "posted labor expense includes a day with too few priced employees to "
                "disclose without revealing an individual's pay rate."
            )
        elif not prof.has_operating_expenses or prof.gop is None:
            gop_unavailable_reason = (
                "No operating expenses posted to the general ledger for this window — "
                "approve vendor bills or post payroll accruals to compute GOP and DSCR."
            )

    # Below-GOP GL nets
    gl_nets = _below_gop_gl_nets(session, property_id=property_id, start=from_date, end=to_date)
    m_frac = month_fraction(from_date, to_date)

    # Scheduled debt service across active tranches overlapping [from_date, to_date]
    sched_principal = _ZERO
    sched_interest = _ZERO
    total_debt_balance = _ZERO
    for t in active_tranches:
        total_debt_balance += Decimal(str(t.current_balance))
        ov = _overlap_month_fraction(from_date, to_date, t.start_date, t.maturity_date)
        if ov > _ZERO:
            sched_principal += Decimal(str(t.monthly_principal)) * ov
            sched_interest += Decimal(str(t.monthly_interest)) * ov

    if prof is None or prof.gop is None or prof.operating_revenue is None or prof.gop_suppressed:
        return {
            "property_id": property_id,
            "property_name": prop.name,
            "from_date": from_date.isoformat(),
            "to_date": to_date.isoformat(),
            "available": False,
            "gop_suppressed": prof.gop_suppressed if prof is not None else False,
            "unavailable_reason": gop_unavailable_reason,
            "revenue_basis": prof.revenue_basis if prof is not None else "none",
            "lines": [],
            "summary": {
                "operating_revenue": _fmt2(prof.operating_revenue) if prof else None,
                "total_operating_expenses": _fmt2(prof.total_operating_expenses) if prof else None,
                "gop": None,
                "management_fees": None,
                "fixed_charges": None,
                "ebitda": None,
                "ffe_reserve": None,
                "noi": None,
                "interest_expense": None,
                "depreciation": None,
                "net_income": None,
                "scheduled_principal": _fmt2(sched_principal),
                "total_debt_service": _fmt2(sched_principal + sched_interest),
                "total_debt_balance": _fmt2(total_debt_balance),
                "dscr": None,
                "min_dscr_covenant": (
                    str(_q4(Decimal(str(cfg.min_dscr_covenant))))
                    if cfg is not None and cfg.min_dscr_covenant is not None
                    else None
                ),
                "covenant_status": "unconfigured"
                if (cfg is None or cfg.min_dscr_covenant is None)
                else "unavailable",
            },
            "definitions": DEFINITIONS,
            "config": serialize_config(cfg, property_id),
            "debt_tranches": [serialize_tranche(t) for t in tranches],
        }

    op_rev = prof.operating_revenue
    op_exp = prof.total_operating_expenses or _ZERO
    gop = prof.gop

    # 1. Management Fees (GL 6100 first, else policy % of revenue + % of positive GOP)
    if "6100" in gl_nets:
        mgmt_fees = gl_nets["6100"]
        mgmt_src = "gl"
    elif cfg is not None and (
        Decimal(str(cfg.base_mgmt_fee_pct)) > _ZERO
        or Decimal(str(cfg.incentive_mgmt_fee_pct)) > _ZERO
    ):
        base_pct = Decimal(str(cfg.base_mgmt_fee_pct))
        inc_pct = Decimal(str(cfg.incentive_mgmt_fee_pct))
        mgmt_fees = op_rev * base_pct + max(gop, _ZERO) * inc_pct
        mgmt_src = "policy"
    else:
        mgmt_fees = _ZERO
        mgmt_src = "none"

    # 2. Non-Operating Fixed Charges (GL 6000/6200/6300 + other non-op excl 6100/6400/6500/6600)
    fixed_gl_codes = [c for c in gl_nets if c not in {"6100", "6400", "6500", "6600"}]
    if fixed_gl_codes:
        fixed_charges = sum((gl_nets[c] for c in fixed_gl_codes), _ZERO)
        fixed_src = "gl"
    elif cfg is not None and (
        Decimal(str(cfg.monthly_property_tax))
        + Decimal(str(cfg.monthly_insurance))
        + Decimal(str(cfg.monthly_rent_fixed))
        > _ZERO
    ):
        monthly_fixed = (
            Decimal(str(cfg.monthly_property_tax))
            + Decimal(str(cfg.monthly_insurance))
            + Decimal(str(cfg.monthly_rent_fixed))
        )
        fixed_charges = monthly_fixed * m_frac
        fixed_src = "policy"
    else:
        fixed_charges = _ZERO
        fixed_src = "none"

    ebitda = gop - mgmt_fees - fixed_charges

    # 3. FF&E Reserve (GL 6400 first, else policy ffe_reserve_pct * op_rev)
    if "6400" in gl_nets:
        ffe_reserve = gl_nets["6400"]
        ffe_src = "gl"
    elif cfg is not None and Decimal(str(cfg.ffe_reserve_pct)) > _ZERO:
        ffe_reserve = op_rev * Decimal(str(cfg.ffe_reserve_pct))
        ffe_src = "policy"
    else:
        ffe_reserve = _ZERO
        ffe_src = "none"

    noi = ebitda - ffe_reserve

    # 4. Interest Expense (GL 6500 first, else active debt schedule monthly_interest)
    if "6500" in gl_nets:
        interest_exp = gl_nets["6500"]
        interest_src = "gl"
    elif sched_interest > _ZERO:
        interest_exp = sched_interest
        interest_src = "debt_schedule"
    else:
        interest_exp = _ZERO
        interest_src = "none"

    # 5. Depreciation & Amortization (GL 6600 first, else policy monthly_depreciation)
    if "6600" in gl_nets:
        depreciation = gl_nets["6600"]
        depr_src = "gl"
    elif cfg is not None and Decimal(str(cfg.monthly_depreciation)) > _ZERO:
        depreciation = Decimal(str(cfg.monthly_depreciation)) * m_frac
        depr_src = "policy"
    else:
        depreciation = _ZERO
        depr_src = "none"

    net_income = noi - interest_exp - depreciation

    # 6. Debt Service & DSCR (NOI / (Scheduled Principal + Interest))
    total_debt_service = sched_principal + interest_exp
    dscr: Decimal | None = (
        _q4(noi / total_debt_service) if total_debt_service > _ZERO else None
    )

    covenant = (
        Decimal(str(cfg.min_dscr_covenant))
        if cfg is not None and cfg.min_dscr_covenant is not None
        else None
    )
    if covenant is None:
        covenant_status = "unconfigured"
    elif dscr is None:
        covenant_status = "unavailable"
    elif dscr >= covenant:
        covenant_status = "compliant"
    else:
        covenant_status = "breach"

    lines: list[dict[str, object]] = [
        {
            "key": "operating_revenue",
            "label": "Total Operating Revenue",
            "amount": _fmt2(op_rev),
            "pct_of_revenue": "100.00",
            "source": prof.revenue_basis,
            "is_subtotal": False,
        },
        {
            "key": "total_operating_expenses",
            "label": "Less: Total Operating Expenses",
            "amount": _fmt2(-op_exp),
            "pct_of_revenue": str(_q2((op_exp / op_rev) * Decimal("100"))) if op_rev > _ZERO else None,
            "source": "gl",
            "is_subtotal": False,
        },
        {
            "key": "gop",
            "label": "Gross Operating Profit (GOP)",
            "amount": _fmt2(gop),
            "pct_of_revenue": str(_q2((gop / op_rev) * Decimal("100"))) if op_rev > _ZERO else None,
            "source": "derived",
            "is_subtotal": True,
            "definition": DEFINITIONS["gop"],
        },
        {
            "key": "management_fees",
            "label": "Less: Management Fees (Schedule 10)",
            "amount": _fmt2(-mgmt_fees),
            "pct_of_revenue": str(_q2((mgmt_fees / op_rev) * Decimal("100"))) if op_rev > _ZERO else None,
            "source": mgmt_src,
            "is_subtotal": False,
        },
        {
            "key": "fixed_charges",
            "label": "Less: Non-Operating Fixed Charges (Taxes, Insurance, Rent)",
            "amount": _fmt2(-fixed_charges),
            "pct_of_revenue": str(_q2((fixed_charges / op_rev) * Decimal("100"))) if op_rev > _ZERO else None,
            "source": fixed_src,
            "is_subtotal": False,
        },
        {
            "key": "ebitda",
            "label": "EBITDA",
            "amount": _fmt2(ebitda),
            "pct_of_revenue": str(_q2((ebitda / op_rev) * Decimal("100"))) if op_rev > _ZERO else None,
            "source": "derived",
            "is_subtotal": True,
            "definition": DEFINITIONS["ebitda"],
        },
        {
            "key": "ffe_reserve",
            "label": "Less: FF&E / Replacement Reserve",
            "amount": _fmt2(-ffe_reserve),
            "pct_of_revenue": str(_q2((ffe_reserve / op_rev) * Decimal("100"))) if op_rev > _ZERO else None,
            "source": ffe_src,
            "is_subtotal": False,
        },
        {
            "key": "noi",
            "label": "Net Operating Income (NOI)",
            "amount": _fmt2(noi),
            "pct_of_revenue": str(_q2((noi / op_rev) * Decimal("100"))) if op_rev > _ZERO else None,
            "source": "derived",
            "is_subtotal": True,
            "definition": DEFINITIONS["noi"],
        },
        {
            "key": "interest_expense",
            "label": "Less: Interest Expense",
            "amount": _fmt2(-interest_exp),
            "pct_of_revenue": str(_q2((interest_exp / op_rev) * Decimal("100"))) if op_rev > _ZERO else None,
            "source": interest_src,
            "is_subtotal": False,
        },
        {
            "key": "depreciation",
            "label": "Less: Depreciation & Amortization",
            "amount": _fmt2(-depreciation),
            "pct_of_revenue": str(_q2((depreciation / op_rev) * Decimal("100"))) if op_rev > _ZERO else None,
            "source": depr_src,
            "is_subtotal": False,
        },
        {
            "key": "net_income",
            "label": "Net Income (Pre-Tax)",
            "amount": _fmt2(net_income),
            "pct_of_revenue": str(_q2((net_income / op_rev) * Decimal("100"))) if op_rev > _ZERO else None,
            "source": "derived",
            "is_subtotal": True,
            "definition": DEFINITIONS["net_income"],
        },
    ]

    return {
        "property_id": property_id,
        "property_name": prop.name,
        "from_date": from_date.isoformat(),
        "to_date": to_date.isoformat(),
        "available": True,
        "gop_suppressed": False,
        "unavailable_reason": None,
        "revenue_basis": prof.revenue_basis,
        "lines": lines,
        "summary": {
            "operating_revenue": _fmt2(op_rev),
            "total_operating_expenses": _fmt2(op_exp),
            "gop": _fmt2(gop),
            "management_fees": _fmt2(mgmt_fees),
            "fixed_charges": _fmt2(fixed_charges),
            "ebitda": _fmt2(ebitda),
            "ffe_reserve": _fmt2(ffe_reserve),
            "noi": _fmt2(noi),
            "interest_expense": _fmt2(interest_exp),
            "depreciation": _fmt2(depreciation),
            "net_income": _fmt2(net_income),
            "scheduled_principal": _fmt2(sched_principal),
            "total_debt_service": _fmt2(total_debt_service),
            "total_debt_balance": _fmt2(total_debt_balance),
            "dscr": _fmt4(dscr),
            "min_dscr_covenant": _fmt4(covenant),
            "covenant_status": covenant_status,
        },
        "definitions": DEFINITIONS,
        "config": serialize_config(cfg, property_id),
        "debt_tranches": [serialize_tranche(t) for t in tranches],
    }
