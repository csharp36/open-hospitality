"""Configurable Reporting Packet assembler (OH-14).

Assembles ONE authoritative `dict[str, object]` reporting packet strictly by
calling existing engines (`reporting`, `performance`, `budget`, `arap`,
`daily_reports`, `BankTransaction`, `ApBill`, `MappingException`) — zero
re-implemented calculations — so Excel, PDF, and Word exports match the
on-screen UI figures exactly.

Standing rule: prose in `executive_summary` only cites figures computed by the
engines in this same packet and never introduces a figure of its own.
"""

from collections.abc import Sequence
from datetime import UTC, date, datetime
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from usali import arap, budget, daily_reports, fiscal, gl_posting, inventory, performance, reporting
from usali.locale_fmt import fmt_money as fmt_locale_money
from usali.models import (
    ApBill,
    BankAccount,
    BankTransaction,
    MappingException,
    PmsDailyFinancialStage,
    Property,
    PropertyStatConfig,
)

PACKET_SECTIONS: tuple[str, ...] = (
    "executive_summary",
    "operating_statement",
    "statistics",
    "variance",
    "ar_ap",
    "open_items",
)

PACKET_FORMATS: tuple[str, ...] = ("json", "xlsx", "pdf", "docx")

_Q2 = Decimal("0.01")


def _fmt_money(v: Decimal) -> str:
    return str(v.quantize(_Q2, rounding=ROUND_HALF_UP))


def _fmt_pct_ratio(v: Decimal | None) -> str | None:
    if v is None:
        return None
    return str((v * Decimal("100")).quantize(_Q2, rounding=ROUND_HALF_UP))


def _fmt_dec(v: Decimal | None, *, whole: bool = False) -> str | None:
    if v is None:
        return None
    q = Decimal("1") if whole else _Q2
    return str(v.quantize(q, rounding=ROUND_HALF_UP))


def validate_sections(sections: Sequence[str] | None) -> tuple[str, ...]:
    """Validate requested section names and return them in canonical order."""
    if not sections:
        return PACKET_SECTIONS
    requested = [s.strip().lower() for s in sections if s.strip()]
    if not requested:
        raise ValueError("at least one packet section must be selected")
    unknown = sorted(set(requested) - set(PACKET_SECTIONS))
    if unknown:
        raise ValueError(
            f"unknown packet section(s): {', '.join(unknown)} "
            f"(valid: {', '.join(PACKET_SECTIONS)})"
        )
    chosen = set(requested)
    return tuple(s for s in PACKET_SECTIONS if s in chosen)


def _assemble_sos(
    session: Session, *, property_id: str, from_date: date, to_date: date
) -> dict[str, object]:
    basis = "facts"
    sos: reporting.SosReport | None = None
    if gl_posting.has_active_chart(session):
        try:
            sos = reporting.summary_operating_statement_from_journal(
                session, property_id=property_id, date_from=from_date, date_to=to_date
            )
            basis = "journal"
        except (reporting.NoPostedEntriesError, ValueError, LookupError):
            sos = None

    if sos is None:
        try:
            sos = reporting.summary_operating_statement(
                session, property_id=property_id, date_from=from_date, date_to=to_date
            )
            basis = "facts"
        except LookupError:
            return {
                "available": False,
                "basis": "none",
                "reason": f"No financial facts on file for {property_id} between {from_date.isoformat()} and {to_date.isoformat()}.",
                "total_operating_revenue": "0.00",
                "misc_income_total": "0.00",
                "taxes_total": "0.00",
                "settlements_total": "0.00",
                "payroll_expense_total": "0.00",
                "operated_departments": [],
                "misc_income": [],
                "taxes": [],
                "settlements": [],
            }

    return {
        "available": True,
        "basis": basis,
        "total_operating_revenue": _fmt_money(sos.total_operating_revenue),
        "misc_income_total": _fmt_money(sos.misc_income_total),
        "taxes_total": _fmt_money(sos.taxes_total),
        "settlements_total": _fmt_money(sos.settlements_total),
        "payroll_expense_total": _fmt_money(sos.payroll_expense_total),
        "labor_hours_total": _fmt_money(sos.labor_hours_total),
        "operated_departments": [
            {
                "sub_category": d.sub_category,
                "total": _fmt_money(d.total),
                "lines": [
                    {"line_item": ln.line_item, "amount": _fmt_money(ln.total)}
                    for ln in d.lines
                ],
            }
            for d in sos.operated_departments
        ],
        "misc_income": [
            {"line_item": ln.line_item, "amount": _fmt_money(ln.total)}
            for ln in sos.misc_income
        ],
        "taxes": [
            {"line_item": ln.line_item, "amount": _fmt_money(ln.total)}
            for ln in sos.taxes
        ],
        "settlements": [
            {"line_item": ln.line_item, "amount": _fmt_money(ln.total)}
            for ln in sos.settlements
        ],
    }


def _assemble_statistics(
    session: Session, *, property_id: str, from_date: date, to_date: date
) -> dict[str, object]:
    stat_cfg = session.get(PropertyStatConfig, property_id)
    basis = stat_cfg.adr_room_basis if stat_cfg is not None else "as_reported"
    try:
        m = performance.core_metrics(
            session, property_id, from_date, to_date, basis=basis
        )
    except (
        inventory.InventoryNotConfigured,
        performance.AdrBasisUnavailable,
        performance.SegmentInconsistent,
    ) as exc:
        return {
            "available": False,
            "reason": str(exc),
            "adr_room_basis": basis,
        }

    prof = performance.operating_profitability(
        session, property_id, from_date, to_date, metrics=m
    )
    return {
        "available": True,
        "adr_room_basis": m.adr_room_basis,
        "rooms_available": _fmt_dec(m.rooms_available, whole=True),
        "rooms_sold": _fmt_dec(m.rooms_sold, whole=True),
        "adr_rooms_sold": _fmt_dec(m.adr_rooms_sold, whole=True),
        "room_revenue": _fmt_money(m.room_revenue),
        "total_revenue": _fmt_money(m.total_revenue),
        "occupancy_pct": _fmt_pct_ratio(m.occupancy),
        "adr": _fmt_dec(m.adr),
        "revpar": _fmt_dec(m.revpar),
        "trevpar": _fmt_dec(m.trevpar),
        "goppar": _fmt_dec(prof.goppar),
        "gop_margin_pct": _fmt_pct_ratio(prof.gop_margin),
        "non_labor_cpor": _fmt_dec(prof.non_labor_cpor),
        "total_cpor": _fmt_dec(prof.total_cpor),
        "gop_suppressed": prof.gop_suppressed,
    }


def _assemble_variance(
    session: Session, *, property_id: str, from_date: date, to_date: date
) -> dict[str, object]:
    cfg = fiscal.config_for(session, property_id)
    if cfg is None:
        return {
            "available": False,
            "reason": "Fiscal calendar not configured for this property.",
        }
    start_key = fiscal.period_containing(cfg, from_date)
    end_key = fiscal.period_containing(cfg, to_date)
    fy_start_str, p_start_str = start_key.split("-P")
    fy_end_str, p_end_str = end_key.split("-P")
    if fy_start_str != fy_end_str:
        return {
            "available": False,
            "reason": f"Selected window spans multiple fiscal years ({start_key} to {end_key}); select a single fiscal year for budget variance.",
        }
    try:
        report = budget.compute_variance_report(
            session,
            property_id=property_id,
            fiscal_year=int(fy_start_str),
            from_period=int(p_start_str),
            to_period=int(p_end_str),
        )
    except (LookupError, budget.BudgetValidationError, fiscal.FiscalCalendarNotConfigured) as exc:
        return {"available": False, "reason": str(exc)}

    return {"available": True, **report}


def _assemble_ar_ap(
    session: Session, *, property_id: str, as_of: date
) -> dict[str, object]:
    return {
        "as_of": as_of.isoformat(),
        "ar_aging": arap.ar_aging_report(session, property_id=property_id, as_of=as_of),
        "ap_aging": arap.ap_aging_report(session, property_id=property_id, as_of=as_of),
    }


def _assemble_open_items(
    session: Session, *, property_id: str, from_date: date, to_date: date
) -> dict[str, object]:
    reports = daily_reports.list_reports(
        session, property_id=property_id, from_date=from_date, to_date=to_date
    )
    unreviewed_reports = sum(1 for r in reports if r["review_status"] == "unreviewed")
    flagged_reports = sum(1 for r in reports if r["review_status"] == "flagged")

    unmatched_bank = int(
        session.execute(
            select(func.count(BankTransaction.bank_txn_id))
            .join(BankAccount, BankTransaction.bank_account_id == BankAccount.bank_account_id)
            .where(
                BankAccount.property_id == property_id,
                BankTransaction.status == "unmatched",
                BankTransaction.posted_date >= from_date,
                BankTransaction.posted_date <= to_date,
            )
        ).scalar_one()
    )
    draft_bills = int(
        session.execute(
            select(func.count(ApBill.bill_id)).where(
                ApBill.property_id == property_id,
                ApBill.status == "draft",
                ApBill.bill_date >= from_date,
                ApBill.bill_date <= to_date,
            )
        ).scalar_one()
    )
    unmapped_exceptions = int(
        session.execute(
            select(func.count(MappingException.exception_id))
            .join(
                PmsDailyFinancialStage,
                MappingException.stage_id == PmsDailyFinancialStage.stage_id,
            )
            .where(
                PmsDailyFinancialStage.property_id == property_id,
                MappingException.business_date >= from_date,
                MappingException.business_date <= to_date,
            )
        ).scalar_one()
    )

    items: list[dict[str, object]] = [
        {
            "category": "Daily Reports",
            "item": "Unreviewed night-audit reports",
            "count": unreviewed_reports,
            "severity": "warn" if unreviewed_reports > 0 else "ok",
        },
        {
            "category": "Daily Reports",
            "item": "Flagged night-audit reports",
            "count": flagged_reports,
            "severity": "danger" if flagged_reports > 0 else "ok",
        },
        {
            "category": "Bank Reconciliation",
            "item": "Unmatched bank transactions",
            "count": unmatched_bank,
            "severity": "warn" if unmatched_bank > 0 else "ok",
        },
        {
            "category": "Accounts Payable",
            "item": "Draft vendor bills awaiting approval",
            "count": draft_bills,
            "severity": "warn" if draft_bills > 0 else "ok",
        },
        {
            "category": "USALI Mapping",
            "item": "Unmapped PMS transaction exceptions",
            "count": unmapped_exceptions,
            "severity": "danger" if unmapped_exceptions > 0 else "ok",
        },
    ]
    total_open = (
        unreviewed_reports + flagged_reports + unmatched_bank + draft_bills + unmapped_exceptions
    )
    return {"total_open": total_open, "items": items}


def _build_executive_summary(
    *,
    property_name: str,
    from_date: date,
    to_date: date,
    sos: dict[str, object] | None,
    stats: dict[str, object] | None,
    variance: dict[str, object] | None,
    ar_ap: dict[str, object] | None,
    open_items: dict[str, object] | None,
    currency: str = "USD",
    locale: str = "en-US",
) -> list[str]:
    """Deterministic, numbers-grounded bullets derived solely from packet figures."""
    def _m(val: object) -> str:
        if val is None:
            return "—"
        return fmt_locale_money(str(val), currency=currency, locale=locale)

    bullets: list[str] = [
        f"Reporting window for {property_name}: {from_date.isoformat()} through {to_date.isoformat()}."
    ]
    if sos is not None and sos.get("available"):
        bullets.append(
            f"Total Operating Revenue: {_m(sos['total_operating_revenue'])} "
            f"(source basis: {sos['basis']}); Taxes: {_m(sos['taxes_total'])}; "
            f"Settlements: {_m(sos['settlements_total'])}."
        )
    if stats is not None and stats.get("available"):
        occ = f"{stats['occupancy_pct']}%" if stats.get("occupancy_pct") is not None else "withheld"
        adr = _m(stats["adr"]) if stats.get("adr") is not None else "withheld"
        revpar = _m(stats["revpar"]) if stats.get("revpar") is not None else "withheld"
        bullets.append(
            f"Operating KPIs: {stats['rooms_sold']} rooms sold of {stats['rooms_available']} "
            f"available — Occupancy {occ}, ADR {adr}, RevPAR {revpar}."
        )
    if variance is not None and variance.get("available"):
        totals = variance.get("totals")
        if isinstance(totals, dict):
            rev = totals.get("total_operating_revenue")
            net = totals.get("net_operating_contribution")
            if isinstance(rev, dict) and isinstance(net, dict):
                bullets.append(
                    f"Budget Variance ({variance.get('period_label')}): Revenue actual "
                    f"{_m(rev.get('actual'))} vs budget {_m(rev.get('budget'))} "
                    f"(variance {_m(rev.get('variance'))}); Net Operating Contribution actual "
                    f"{_m(net.get('actual'))} vs budget {_m(net.get('budget'))}."
                )
    if ar_ap is not None:
        ar_totals = ar_ap.get("ar_aging")
        ap_totals = ar_ap.get("ap_aging")
        if isinstance(ar_totals, dict) and isinstance(ap_totals, dict):
            ar_t = ar_totals.get("totals")
            ap_t = ap_totals.get("totals")
            if isinstance(ar_t, dict) and isinstance(ap_t, dict):
                bullets.append(
                    f"Sub-ledger balances as of {ar_ap.get('as_of')}: "
                    f"Open AR {_m(ar_t.get('total'))} · Open AP {_m(ap_t.get('total'))}."
                )
    if open_items is not None:
        bullets.append(f"Open operational items in window: {open_items.get('total_open', 0)}.")
    return bullets


def build_packet(
    session: Session,
    *,
    property_id: str,
    from_date: date,
    to_date: date,
    sections: Sequence[str] | None = None,
) -> dict[str, object]:
    """Assemble the complete, authoritative reporting packet payload."""
    if from_date > to_date:
        raise ValueError("from_date must be on or before to_date")
    chosen = validate_sections(sections)
    prop = session.get(Property, property_id)
    if prop is None:
        raise LookupError(f"property {property_id!r} not found")

    # Compute the requested analytical sections once.
    need_summary = "executive_summary" in chosen
    sos = (
        _assemble_sos(session, property_id=property_id, from_date=from_date, to_date=to_date)
        if ("operating_statement" in chosen or need_summary)
        else None
    )
    stats = (
        _assemble_statistics(
            session, property_id=property_id, from_date=from_date, to_date=to_date
        )
        if ("statistics" in chosen or need_summary)
        else None
    )
    variance = (
        _assemble_variance(session, property_id=property_id, from_date=from_date, to_date=to_date)
        if ("variance" in chosen or need_summary)
        else None
    )
    ar_ap = (
        _assemble_ar_ap(session, property_id=property_id, as_of=to_date)
        if ("ar_ap" in chosen or need_summary)
        else None
    )
    open_items = (
        _assemble_open_items(
            session, property_id=property_id, from_date=from_date, to_date=to_date
        )
        if ("open_items" in chosen or need_summary)
        else None
    )

    prop_currency = prop.currency or "USD"
    prop_locale = prop.locale or "en-US"
    payload: dict[str, object] = {
        "property_id": prop.property_id,
        "property_name": prop.name,
        "pms_source": prop.pms_source,
        "currency": prop_currency,
        "locale": prop_locale,
        "from_date": from_date.isoformat(),
        "to_date": to_date.isoformat(),
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "sections": list(chosen),
    }
    if "executive_summary" in chosen:
        payload["executive_summary"] = _build_executive_summary(
            property_name=prop.name,
            from_date=from_date,
            to_date=to_date,
            sos=sos,
            stats=stats,
            variance=variance,
            ar_ap=ar_ap,
            open_items=open_items,
            currency=prop_currency,
            locale=prop_locale,
        )
    if "operating_statement" in chosen and sos is not None:
        payload["operating_statement"] = sos
    if "statistics" in chosen and stats is not None:
        payload["statistics"] = stats
    if "variance" in chosen and variance is not None:
        payload["variance"] = variance
    if "ar_ap" in chosen and ar_ap is not None:
        payload["ar_ap"] = ar_ap
    if "open_items" in chosen and open_items is not None:
        payload["open_items"] = open_items
    return payload
