"""Read-only, disclosure-safe AI copilot tools, router, and grounded composers (OH-21).

Design invariants:
- Strictly READ-ONLY: zero database writes; all numbers come from existing
  USALI Python (`Decimal`) engines.
- ADR-006 disclosure safety: ZERO access to `Employee`, `AssignmentRate`,
  `EmployeePayrollProfile`, or `PayRunLine`. Any labor cost withheld by
  `reporting._discloses` stays withheld (`est_cost=None`), sets
  `disclosure_redacted=True`, and emits an explicit ADR-006 note.
- Computed-only prose: both the deterministic composer and the Gemini prompt
  contract cite ONLY figures present in the returned `facts` JSON so server-side
  `verify_grounding` passes cleanly.
"""

from __future__ import annotations

import json
import re
from calendar import monthrange
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import select
from sqlalchemy.orm import Session

from usali import (
    anomalies,
    bridge,
    budget,
    crm_pull,
    fiscal,
    inventory,
    performance,
    portfolio,
    reporting,
    str_service,
)
from usali.locale_fmt import fmt_money as _locale_fmt_money
from usali.models import Department, Property, PropertyStatConfig

_ZERO = Decimal("0")
_Q1 = Decimal("0.1")
_Q2 = Decimal("0.01")

_MONTH_NAMES: dict[str, int] = {
    "january": 1,
    "jan": 1,
    "february": 2,
    "feb": 2,
    "march": 3,
    "mar": 3,
    "april": 4,
    "apr": 4,
    "may": 5,
    "june": 6,
    "jun": 6,
    "july": 7,
    "jul": 7,
    "august": 8,
    "aug": 8,
    "september": 9,
    "sept": 9,
    "sep": 9,
    "october": 10,
    "oct": 10,
    "november": 11,
    "nov": 11,
    "december": 12,
    "dec": 12,
}

_ISO_DATE_RE = re.compile(r"\b(20\d{2})-(\d{2})-(\d{2})\b")
_MONTH_YEAR_RE = re.compile(
    r"\b(january|jan|february|feb|march|mar|april|apr|may|june|jun|"
    r"july|jul|august|aug|september|sept|sep|october|oct|november|nov|december|dec)"
    r"(?:\s+(20\d{2}))?\b",
    re.IGNORECASE,
)
_STR_TOKEN_RE = re.compile(r"\b(str|star|mpi|ari|rgi)\b", re.IGNORECASE)

COPILOT_SYSTEM_PROMPT = (
    "You are Open Hospitality's AI Financial Analyst for hotel owners. "
    "Cite ONLY figures present in the JSON tool results. Never invent or estimate numbers. "
    "If a figure is marked suppressed/withheld under ADR-006, clearly explain that Open Hospitality "
    "withholds single-employee or thin-department wages to protect payroll privacy while keeping "
    "operational hours visible. Keep responses crisp, structured with short bullets, and actionable."
)

BRIEFING_SYSTEM_PROMPT = (
    "You are Open Hospitality's AI Financial Analyst writing a concise Owner Morning Briefing. "
    "Cite ONLY figures present in the JSON briefing facts. Never invent or estimate numbers. "
    "Write 2 to 4 crisp executive sentences or short bullets summarizing MTD performance, "
    "any critical/warning alerts, and the highest-priority next action. "
    "If any figure is withheld under ADR-006, state why without inventing numbers."
)


@dataclass(frozen=True)
class ToolExecutionBundle:
    """Computed facts, evidence chips, and disclosure metadata for one `/api/ai/ask` call."""

    property_id: str
    property_name: str
    as_of_date: date
    window_start: date
    window_end: date
    tools_used: list[str]
    facts: dict[str, object]
    evidence: list[dict[str, object]]
    disclosure_redacted: bool
    disclosure_notes: list[str]
    suggested_followups: list[str]


def _q1(val: Decimal) -> Decimal:
    return val.quantize(_Q1, rounding=ROUND_HALF_UP)


def _q2(val: Decimal) -> Decimal:
    return val.quantize(_Q2, rounding=ROUND_HALF_UP)


def _fmt_money(
    val: Decimal | str | None,
    *,
    decimals: int = 2,
    currency: str = "USD",
    locale: str = "en-US",
) -> str:
    if val is None:
        return "withheld"
    return _locale_fmt_money(val, currency=currency, locale=locale, decimals=decimals)


def _fmt_ratio_pct(val: Decimal | str | None) -> str:
    if val is None:
        return "withheld"
    dec = Decimal(val) if isinstance(val, str) else val
    return f"{_q1(dec * Decimal('100'))}%"


def _fmt_pct(val: Decimal | str | None, *, signed: bool = False) -> str:
    if val is None:
        return "withheld"
    dec = _q1(Decimal(val) if isinstance(val, str) else val)
    if signed and dec > _ZERO:
        return f"+{dec}%"
    return f"{dec}%"


def _fmt_dscr(val: Decimal | str | None) -> str:
    if val is None:
        return "withheld"
    dec = _q2(Decimal(val) if isinstance(val, str) else val)
    return f"{dec}x"


def _parse_window_from_question(question: str, as_of_date: date) -> tuple[date, date]:
    """Infer an inclusive `(start, end)` date window from natural-language time hints."""
    q_low = question.lower()

    # Explicit ISO dates (take min..max if two dates appear, else that single day)
    iso_matches = _ISO_DATE_RE.findall(question)
    parsed_dates: list[date] = []
    for y_s, m_s, d_s in iso_matches:
        try:
            parsed_dates.append(date(int(y_s), int(m_s), int(d_s)))
        except ValueError:
            continue
    if len(parsed_dates) >= 2:
        return min(parsed_dates), max(parsed_dates)
    if len(parsed_dates) == 1:
        return parsed_dates[0], parsed_dates[0]

    if "yesterday" in q_low:
        yday = as_of_date - timedelta(days=1)
        return yday, yday
    if "today" in q_low and "month" not in q_low and "mtd" not in q_low:
        return as_of_date, as_of_date
    if "last 7 days" in q_low or "past 7 days" in q_low or "this week" in q_low:
        return as_of_date - timedelta(days=6), as_of_date
    if "last 30 days" in q_low or "past 30 days" in q_low:
        return as_of_date - timedelta(days=29), as_of_date
    if "ytd" in q_low or "year to date" in q_low or "year-to-date" in q_low:
        return date(as_of_date.year, 1, 1), as_of_date
    if "last month" in q_low or "prior month" in q_low or "previous month" in q_low:
        prev_end = as_of_date.replace(day=1) - timedelta(days=1)
        return prev_end.replace(day=1), prev_end

    # Named calendar month e.g. "June", "July 2026"
    month_match = _MONTH_YEAR_RE.search(question)
    if month_match is not None:
        m_num = _MONTH_NAMES[month_match.group(1).lower()]
        year = int(month_match.group(2)) if month_match.group(2) else as_of_date.year
        # If user asks about a future month without a year (e.g., asking in Jan about Dec),
        # keep current year if within 2 months (forward demand) else prior year.
        if month_match.group(2) is None and m_num > as_of_date.month + 2:
            year -= 1
        last_day = monthrange(year, m_num)[1]
        start = date(year, m_num, 1)
        end = date(year, m_num, last_day)
        # If asking about the current month, cap at as_of_date so MTD denominators match
        if year == as_of_date.year and m_num == as_of_date.month:
            end = min(end, as_of_date)
        return start, end

    # Default: MTD of as_of_date
    return as_of_date.replace(day=1), as_of_date


# =============================================================================
# 8 READ-ONLY, DISCLOSURE-SAFE TOOLS
# =============================================================================


def tool_portfolio_rollup(
    session: Session,
    *,
    allowed_properties: Sequence[str],
    start: date,
    end: date,
) -> dict[str, object]:
    """Tool 1: Portfolio-wide rooms-weighted KPIs and property ranking."""
    rollup = portfolio.portfolio_rollup(
        session,
        allowed_property_ids=allowed_properties,
        from_date=start,
        to_date=end,
    )
    kpis = rollup.get("kpis")
    sos = rollup.get("consolidated_sos")
    props_raw = rollup.get("properties")
    compact_props: list[dict[str, object]] = []
    if isinstance(props_raw, list):
        for p in props_raw:
            if not isinstance(p, dict):
                continue
            compact_props.append(
                {
                    "property_id": p.get("property_id"),
                    "property_name": p.get("property_name"),
                    "currency": p.get("currency"),
                    "locale": p.get("locale"),
                    "total_operating_revenue": p.get("total_operating_revenue"),
                    "revenue_share_pct": p.get("revenue_share_pct"),
                    "rooms_available": p.get("rooms_available"),
                    "rooms_sold": p.get("rooms_sold"),
                    "occupancy": p.get("occupancy"),
                    "adr": p.get("adr"),
                    "revpar": p.get("revpar"),
                    "trevpar": p.get("trevpar"),
                    "gop": p.get("gop"),
                    "gop_margin": p.get("gop_margin"),
                    "goppar": p.get("goppar"),
                    "gop_suppressed": p.get("gop_suppressed"),
                }
            )
    return {
        "window_start": start.isoformat(),
        "window_end": end.isoformat(),
        "property_count": rollup.get("property_count"),
        "currencies_aligned": rollup.get("currencies_aligned"),
        "currency": rollup.get("currency"),
        "fiscal_calendars_aligned": rollup.get("fiscal_calendars_aligned"),
        "calendar_warnings": rollup.get("calendar_warnings"),
        "kpis": kpis if isinstance(kpis, dict) else {},
        "consolidated_total_operating_revenue": (
            sos.get("total_operating_revenue") if isinstance(sos, dict) else None
        ),
        "properties": compact_props,
    }


def tool_performance_summary(
    session: Session,
    *,
    property_id: str,
    start: date,
    end: date,
    as_of_date: date,
) -> dict[str, object]:
    """Tool 2: Property core KPIs, prior-period/YoY deltas, trends, profitability, recon."""
    stat_cfg = session.get(PropertyStatConfig, property_id)
    basis = stat_cfg.adr_room_basis if stat_cfg is not None else "as_reported"
    try:
        comp = performance.compare(session, property_id, start, end, basis=basis)
    except (
        inventory.InventoryNotConfigured,
        inventory.InventoryInconsistent,
        performance.AdrBasisUnavailable,
        performance.SegmentInconsistent,
    ) as exc:
        return {
            "available": False,
            "reason": str(exc),
            "window_start": start.isoformat(),
            "window_end": end.isoformat(),
        }

    prof = performance.operating_profitability(
        session, property_id, start, end, metrics=comp.current
    )
    trend_data = performance.trends(session, property_id, min(end, as_of_date), basis=basis)
    recon = performance.reconciliation(session, property_id, start, end, comp.current)

    top_expenses = sorted(
        prof.expense_breakdown,
        key=lambda ln: abs(ln.amount),
        reverse=True,
    )[:5]

    recon_breaks = [
        {
            "metric": name,
            "computed": str(line.computed),
            "ingested": str(line.ingested),
        }
        for name, line in recon.items()
        if line.agrees is False
    ]

    return {
        "available": True,
        "property_id": property_id,
        "window_start": start.isoformat(),
        "window_end": end.isoformat(),
        "adr_room_basis": comp.current.adr_room_basis,
        "current": {
            "rooms_available": str(comp.current.rooms_available),
            "rooms_sold": str(comp.current.rooms_sold),
            "room_revenue": str(_q2(comp.current.room_revenue)),
            "total_revenue": str(_q2(comp.current.total_revenue)),
            "occupancy": str(comp.current.occupancy) if comp.current.occupancy is not None else None,
            "adr": str(_q2(comp.current.adr)) if comp.current.adr is not None else None,
            "revpar": str(_q2(comp.current.revpar)) if comp.current.revpar is not None else None,
            "trevpar": str(_q2(comp.current.trevpar)) if comp.current.trevpar is not None else None,
        },
        "prior_period_delta_pct": {
            k: str(v) if v is not None else None
            for k, v in comp.prior_period_delta_pct.items()
        },
        "prior_year_delta_pct": {
            k: str(v) if v is not None else None
            for k, v in comp.prior_year_delta_pct.items()
        },
        "wow_delta_pct": {
            k: str(pair.delta_pct) if pair.delta_pct is not None else None
            for k, pair in trend_data.wow.items()
        },
        "profitability": {
            "revenue_basis": prof.revenue_basis,
            "operating_revenue": str(_q2(prof.operating_revenue)) if prof.operating_revenue is not None else None,
            "non_labor_operating_expenses": (
                str(_q2(prof.non_labor_operating_expenses))
                if prof.non_labor_operating_expenses is not None
                else None
            ),
            "labor_operating_expenses": (
                str(_q2(prof.labor_operating_expenses))
                if prof.labor_operating_expenses is not None
                else None
            ),
            "total_operating_expenses": (
                str(_q2(prof.total_operating_expenses))
                if prof.total_operating_expenses is not None
                else None
            ),
            "gop": str(_q2(prof.gop)) if prof.gop is not None else None,
            "gop_margin": str(prof.gop_margin) if prof.gop_margin is not None else None,
            "goppar": str(_q2(prof.goppar)) if prof.goppar is not None else None,
            "non_labor_cpor": str(_q2(prof.non_labor_cpor)) if prof.non_labor_cpor is not None else None,
            "total_cpor": str(_q2(prof.total_cpor)) if prof.total_cpor is not None else None,
            "gop_suppressed": prof.gop_suppressed,
            "top_non_labor_expenses": [
                {
                    "account_code": ln.account_code,
                    "account_name": ln.account_name,
                    "amount": str(_q2(ln.amount)),
                    "cpor": str(_q2(ln.cpor)) if ln.cpor is not None else None,
                }
                for ln in top_expenses
            ],
        },
        "reconciliation_breaks": recon_breaks,
    }


def tool_sos_summary(
    session: Session,
    *,
    property_id: str,
    start: date,
    end: date,
) -> dict[str, object]:
    """Tool 3: Summary Operating Statement (journal-backed first, else fact-backed)."""
    sos: reporting.SosReport | None = None
    basis = "none"
    try:
        sos = reporting.summary_operating_statement_from_journal(
            session, property_id=property_id, date_from=start, date_to=end
        )
        basis = "journal"
    except reporting.NoFactsError:
        try:
            sos = reporting.summary_operating_statement(
                session, property_id=property_id, date_from=start, date_to=end
            )
            basis = "facts"
        except reporting.NoFactsError:
            return {
                "available": False,
                "basis": "none",
                "property_id": property_id,
                "window_start": start.isoformat(),
                "window_end": end.isoformat(),
                "reason": "No financial facts posted in this date window.",
            }

    return {
        "available": True,
        "basis": basis,
        "property_id": property_id,
        "window_start": start.isoformat(),
        "window_end": end.isoformat(),
        "total_operating_revenue": str(_q2(sos.total_operating_revenue)),
        "misc_income_total": str(_q2(sos.misc_income_total)),
        "taxes_total": str(_q2(sos.taxes_total)),
        "settlements_total": str(_q2(sos.settlements_total)),
        "operated_departments": [
            {
                "sub_category": d.sub_category,
                "total": str(_q2(d.total)),
                "top_lines": [
                    {"line_item": ln.line_item, "amount": str(_q2(ln.total))}
                    for ln in sorted(d.lines, key=lambda item: abs(item.total), reverse=True)[:4]
                ],
            }
            for d in sos.operated_departments
        ],
        "labor": {
            "total_hours": str(_q2(sos.labor_hours_total)),
            "overtime_hours": str(_q2(sos.labor_ot_hours_total)),
            "fte": str(sos.labor_fte) if sos.labor_fte is not None else None,
            "disclosed_payroll_expense_total": str(_q2(sos.payroll_expense_total)),
            "suppressed_departments": sos.labor_suppressed_departments,
            "unpriced_hours": str(_q2(sos.labor_unpriced_hours)),
            "departments": [
                {
                    "department": ln.department,
                    "hours": str(_q2(ln.hours)),
                    "ot_hours": str(_q2(ln.ot_hours)),
                    "est_cost": str(_q2(ln.est_cost)) if ln.est_cost is not None else None,
                    "suppressed": ln.est_cost is None,
                }
                for ln in sos.payroll_expense
            ],
        },
    }


def tool_budget_variance(
    session: Session,
    *,
    property_id: str,
    start: date,
    end: date,
) -> dict[str, object]:
    """Tool 4: Actual vs. Baseline Budget variance report."""
    cfg = fiscal.config_for(session, property_id)
    if cfg is None:
        return {
            "available": False,
            "property_id": property_id,
            "reason": "Fiscal calendar is not configured for this property.",
        }
    start_key = fiscal.period_containing(cfg, start)
    end_key = fiscal.period_containing(cfg, end)
    fy_s, p_s = start_key.split("-P")
    fy_e, p_e = end_key.split("-P")
    if fy_s != fy_e:
        return {
            "available": False,
            "property_id": property_id,
            "reason": f"Date range spans multiple fiscal years ({start_key} to {end_key}).",
        }
    try:
        report = budget.compute_variance_report(
            session,
            property_id=property_id,
            fiscal_year=int(fy_s),
            from_period=int(p_s),
            to_period=int(p_e),
        )
    except (LookupError, budget.BudgetValidationError, fiscal.FiscalCalendarNotConfigured) as exc:
        return {
            "available": False,
            "property_id": property_id,
            "reason": str(exc),
        }

    money_rows = report.get("money")
    top_variances: list[dict[str, object]] = []
    if isinstance(money_rows, list):
        scored: list[tuple[Decimal, dict[str, object]]] = []
        for row in money_rows:
            if not isinstance(row, dict):
                continue
            var_raw = row.get("variance")
            if isinstance(var_raw, str):
                scored.append((abs(Decimal(var_raw)), row))
        scored.sort(key=lambda item: item[0], reverse=True)
        top_variances = [row for _, row in scored[:6]]

    return {
        "available": True,
        "property_id": property_id,
        "period_label": report.get("period_label"),
        "window_start": report.get("window_start"),
        "window_end": report.get("window_end"),
        "labor_basis": report.get("labor_basis"),
        "totals": report.get("totals"),
        "statistics": report.get("statistics"),
        "labor_hours": report.get("labor_hours"),
        "top_money_variances": top_variances,
    }


def tool_gop_bridge_dscr(
    session: Session,
    *,
    property_id: str,
    start: date,
    end: date,
) -> dict[str, object]:
    """Tool 5: USALI GOP-to-Net-Income waterfall and DSCR covenant status."""
    try:
        res = bridge.compute_gop_bridge(
            session,
            property_id=property_id,
            from_date=start,
            to_date=end,
        )
    except (LookupError, bridge.BridgeValidationError) as exc:
        return {
            "available": False,
            "property_id": property_id,
            "reason": str(exc),
        }

    tranches_raw = res.get("debt_tranches")
    active_tranches: list[dict[str, object]] = []
    if isinstance(tranches_raw, list):
        for t in tranches_raw:
            if isinstance(t, dict) and t.get("is_active"):
                active_tranches.append(
                    {
                        "lender_name": t.get("lender_name"),
                        "tranche_name": t.get("tranche_name"),
                        "current_balance": t.get("current_balance"),
                        "monthly_debt_service": t.get("monthly_debt_service"),
                        "maturity_date": t.get("maturity_date"),
                    }
                )

    summary = res.get("summary")
    headroom: str | None = None
    if isinstance(summary, dict):
        dscr_s = summary.get("dscr")
        cov_s = summary.get("min_dscr_covenant")
        if isinstance(dscr_s, str) and isinstance(cov_s, str):
            headroom = str(_q2(Decimal(dscr_s) - Decimal(cov_s)))

    return {
        "available": res.get("available"),
        "property_id": property_id,
        "window_start": start.isoformat(),
        "window_end": end.isoformat(),
        "gop_suppressed": res.get("gop_suppressed"),
        "unavailable_reason": res.get("unavailable_reason"),
        "summary": summary if isinstance(summary, dict) else {},
        "dscr_headroom": headroom,
        "active_debt_tranches": active_tranches,
    }


def tool_anomalies_and_open_items(
    session: Session,
    *,
    property_id: str,
    as_of_date: date,
) -> tuple[dict[str, object], bool, list[str]]:
    """Tool 6: Deterministic anomaly radar + close hygiene open items."""
    radar = anomalies.build_anomaly_radar(session, property_id, as_of_date)
    payload: dict[str, object] = {
        "property_id": radar.property_id,
        "property_name": radar.property_name,
        "as_of_date": radar.as_of_date.isoformat(),
        "highlights": [h.to_dict() for h in radar.highlights],
        "alerts": [a.to_dict() for a in radar.alerts],
        "close_hygiene": radar.facts.get("close_hygiene"),
        "reconciliation_breaks": radar.facts.get("reconciliation_breaks"),
        "reconciliation_pack": radar.facts.get("reconciliation_pack"),
    }
    return payload, radar.disclosure_redacted, list(radar.disclosure_notes)


def tool_forward_crm_demand(
    session: Session,
    *,
    property_id: str,
    as_of_date: date,
    horizon_days: int = 21,
) -> dict[str, object]:
    """Tool 7: Forward CRM group blocks & banquet/event covers."""
    horizon_end = as_of_date + timedelta(days=horizon_days)
    days = crm_pull.latest_demand(session, property_id, as_of_date, horizon_end)
    if not days:
        return {
            "available": False,
            "property_id": property_id,
            "horizon_start": as_of_date.isoformat(),
            "horizon_end": horizon_end.isoformat(),
            "days": [],
            "reason": "No forward CRM demand snapshots found in this horizon.",
        }

    total_group_rooms = sum((d.group_rooms or 0) for d in days)
    total_event_covers = sum((d.event_covers or 0) for d in days)
    peak = max(
        days,
        key=lambda d: (d.group_rooms or 0, d.rooms_on_books or 0, d.event_covers or 0),
    )
    return {
        "available": True,
        "property_id": property_id,
        "provider": peak.provider,
        "horizon_start": as_of_date.isoformat(),
        "horizon_end": horizon_end.isoformat(),
        "days_count": len(days),
        "total_group_rooms": total_group_rooms,
        "total_event_covers": total_event_covers,
        "peak_day": {
            "stay_date": peak.stay_date.isoformat(),
            "rooms_on_books": peak.rooms_on_books,
            "group_rooms": peak.group_rooms,
            "event_covers": peak.event_covers,
            "labels": peak.labels,
        },
        "days": [
            {
                "stay_date": d.stay_date.isoformat(),
                "rooms_on_books": d.rooms_on_books,
                "group_rooms": d.group_rooms,
                "event_covers": d.event_covers,
                "labels": d.labels,
            }
            for d in days[:14]
        ],
    }


def tool_labor_privacy_check(
    session: Session,
    *,
    property_id: str,
    start: date,
    end: date,
    question: str,
) -> tuple[dict[str, object], bool, list[str]]:
    """Tool 8: Disclosure-safe department labor check honoring ADR-006.

    NEVER queries `Employee`, `AssignmentRate`, `EmployeePayrollProfile`, or
    `PayRunLine`. Relies strictly on `reporting._labor_sections` (which applies
    per-day `_discloses` k-anonymity) and `Department.name`.
    """
    lines, cost_total, hours_total, ot_total, fte, suppressed_count, unpriced_hours = (
        reporting._labor_sections(session, property_id, start, end)
    )
    all_dept_names = list(
        session.scalars(
            select(Department.name)
            .where(Department.property_id == property_id)
            .order_by(Department.name.asc())
        ).all()
    )

    q_low = question.lower()
    matched_depts = [name for name in all_dept_names if name.lower() in q_low]
    # Also match common aliases (e.g. "engineering" / "maintenance")
    for ln in lines:
        if ln.department.lower() in q_low and ln.department not in matched_depts:
            matched_depts.append(ln.department)

    asks_individual_or_rate = any(
        kw in q_low
        for kw in (
            "hourly rate",
            "pay rate",
            "wage",
            "wages",
            "salary",
            "salaries",
            "compensation",
            "employee pay",
            "how much does",
            "what does",
            "paid per hour",
            "per hour",
            "adr-006",
            "privacy",
            "suppressed",
        )
    )

    suppressed_depts = [ln.department for ln in lines if ln.est_cost is None]
    disclosure_redacted = False
    notes: list[str] = []

    if suppressed_count > 0:
        disclosure_redacted = True
        sup_names = ", ".join(suppressed_depts) if suppressed_depts else f"{suppressed_count} department(s)"
        notes.append(
            f"ADR-006 privacy protection: wage dollars for {sup_names} are withheld "
            "because at least one business day in the window had fewer than two distinct "
            "priced employees (preventing derivation of an individual pay rate). "
            "Operational hours remain visible."
        )

    if asks_individual_or_rate:
        disclosure_redacted = True
        individual_note = (
            "ADR-006 policy: Open Hospitality never discloses individual employee pay rates, "
            "salaries, or personally identifiable payroll figures in the AI Copilot. "
            "Only aggregate, k-anonymous department totals (>= 2 priced employees per day) "
            "and operational hours are available."
        )
        if individual_note not in notes:
            notes.append(individual_note)

    dept_entries = [
        {
            "department": ln.department,
            "hours": str(_q2(ln.hours)),
            "ot_hours": str(_q2(ln.ot_hours)),
            "est_cost": str(_q2(ln.est_cost)) if ln.est_cost is not None else None,
            "wage_status": "withheld_adr_006" if ln.est_cost is None else "disclosed_aggregate",
        }
        for ln in lines
    ]

    payload: dict[str, object] = {
        "property_id": property_id,
        "window_start": start.isoformat(),
        "window_end": end.isoformat(),
        "matched_departments": matched_depts,
        "all_property_departments": all_dept_names,
        "total_hours": str(_q2(hours_total)),
        "overtime_hours": str(_q2(ot_total)),
        "fte": str(fte) if fte is not None else None,
        "disclosed_payroll_expense_total": str(_q2(cost_total)) if cost_total > _ZERO else None,
        "suppressed_departments_count": suppressed_count,
        "suppressed_departments": suppressed_depts,
        "unpriced_hours": str(_q2(unpriced_hours)),
        "individual_rate_query_blocked": asks_individual_or_rate,
        "departments": dept_entries,
    }
    return payload, disclosure_redacted, notes


def tool_str_benchmarks(
    session: Session,
    *,
    property_id: str,
) -> dict[str, object]:
    """Tool 9: Latest STR / Weekly STAR comp-set indices, rank, DOW, and trend."""
    return str_service.get_str_summary_for_ai(session, property_id=property_id)


# =============================================================================
# DETERMINISTIC TOOL ROUTER
# =============================================================================


def _contains_any(text: str, terms: Sequence[str]) -> bool:
    return any(term in text for term in terms)


def select_and_run_tools(
    session: Session,
    *,
    question: str,
    property_id: str,
    as_of_date: date,
    allowed_properties: Sequence[str],
) -> ToolExecutionBundle:
    """Route `question` to 1-4 read-only USALI tools and return frozen computed facts."""
    q_low = question.lower()
    window_start, window_end = _parse_window_from_question(question, as_of_date)

    # Detect if user mentioned specific allowed properties in the question.
    props_map: dict[str, Property] = {
        p.property_id: p
        for p in session.scalars(
            select(Property).where(Property.property_id.in_(allowed_properties))
        ).all()
    }
    mentioned_pids: list[str] = []
    for pid in allowed_properties:
        p = props_map.get(pid)
        pid_pat = rf"\b{re.escape(pid.lower())}\b"
        if re.search(pid_pat, q_low) or (p is not None and p.name.lower() in q_low):
            mentioned_pids.append(pid)

    target_pid = mentioned_pids[0] if len(mentioned_pids) == 1 else property_id
    target_prop = props_map.get(target_pid) or session.get(Property, target_pid)
    target_name = target_prop.name if target_prop is not None else target_pid
    target_currency = (target_prop.currency if target_prop is not None else None) or "USD"
    target_locale = (target_prop.locale if target_prop is not None else None) or "en-US"

    # Check if any department name of target_pid is mentioned
    dept_names = list(
        session.scalars(
            select(Department.name).where(Department.property_id == target_pid)
        ).all()
    )
    mentions_dept = any(d.lower() in q_low for d in dept_names)

    # Score / select relevant tools (ordered by intent clarity, capped at 4)
    selected: list[str] = []

    def _add(name: str) -> None:
        if name not in selected and len(selected) < 4:
            selected.append(name)

    wants_str = bool(_STR_TOKEN_RE.search(q_low)) or _contains_any(
        q_low,
        (
            "comp set",
            "compset",
            "comp-set",
            "market share",
            "benchmark",
            "competitor",
            "index",
        ),
    )
    wants_portfolio = (
        len(mentioned_pids) >= 2
        or _contains_any(
            q_low,
            (
                "portfolio",
                "compare",
                "comparison",
                "all properties",
                "all hotels",
                "both properties",
                "both hotels",
                "across properties",
                "rank",
                " vs ",
                "versus",
            ),
        )
    )
    wants_labor_privacy = (
        mentions_dept
        or _contains_any(
            q_low,
            (
                "wage",
                "wages",
                "hourly",
                "pay rate",
                "salary",
                "salaries",
                "payroll",
                "overtime",
                "labor",
                "maintenance",
                "housekeeping",
                "employee pay",
                "adr-006",
                "suppressed",
                "privacy",
                "unpriced",
                "fte",
            ),
        )
    )
    wants_bridge = _contains_any(
        q_low,
        (
            "dscr",
            "covenant",
            "debt",
            "lender",
            "bridge",
            "waterfall",
            "ebitda",
            "noi",
            "net income",
            "ff&e",
            "ffe",
            "management fee",
            "interest",
            "tranche",
        ),
    )
    wants_budget = _contains_any(
        q_low,
        ("budget", "variance", "baseline", "plan", "target", "over budget", "under budget"),
    )
    wants_crm = _contains_any(
        q_low,
        (
            "group",
            "crm",
            "demand",
            "delphi",
            "tripleseat",
            "next week",
            "upcoming",
            "forward",
            "on the books",
            "event",
            "banquet",
            "fat thursday",
            "schedule",
            "staffing",
        ),
    )
    wants_anomalies = _contains_any(
        q_low,
        (
            "open item",
            "bank",
            "unmatched",
            "reconcil",
            "overdue",
            "aging",
            "ar ",
            "ap ",
            "receivable",
            "payable",
            "unreviewed",
            "flagged",
            "unmapped",
            "alert",
            "anomal",
            "attention",
            "risk",
            "briefing",
            "close",
            "hygiene",
            "wrong",
            "issue",
        ),
    )
    wants_performance = _contains_any(
        q_low,
        (
            "revpar",
            "trevpar",
            "adr",
            "occupancy",
            "occ ",
            "gop",
            "goppar",
            "cpor",
            "margin",
            "performance",
            "kpi",
            "trend",
            "wow",
            "profit",
        ),
    )
    wants_sos = _contains_any(
        q_low,
        (
            "sos",
            "operating statement",
            "p&l",
            "revenue",
            "sales",
            "department",
            "misc income",
            "tax",
            "settlement",
        ),
    )

    if wants_labor_privacy:
        _add("labor_privacy_check")
    if wants_str:
        _add("str_benchmarks")
    if wants_portfolio:
        _add("portfolio_rollup")
    if wants_bridge:
        _add("gop_bridge_dscr")
    if wants_budget:
        _add("budget_variance")
    if wants_crm:
        _add("forward_crm_demand")
    if wants_anomalies:
        _add("anomalies_and_open_items")
    if wants_performance:
        _add("performance_summary")
    if wants_sos:
        _add("sos_summary")

    # Default executive snapshot if question was broad / open-ended
    if not selected:
        selected = ["performance_summary", "gop_bridge_dscr", "anomalies_and_open_items"]

    window_str = f"{window_start.isoformat()} to {window_end.isoformat()}"
    facts: dict[str, object] = {
        "property_id": target_pid,
        "property_name": target_name,
        "currency": target_currency,
        "locale": target_locale,
        "as_of_date": as_of_date.isoformat(),
        "window_start": window_start.isoformat(),
        "window_end": window_end.isoformat(),
    }
    evidence: list[dict[str, object]] = []
    disclosure_redacted = False
    disclosure_notes: list[str] = []

    def _merge_disclosure(redacted: bool, notes: Sequence[str]) -> None:
        nonlocal disclosure_redacted
        if redacted:
            disclosure_redacted = True
        for n in notes:
            if n not in disclosure_notes:
                disclosure_notes.append(n)

    for tool_name in selected:
        if tool_name == "portfolio_rollup":
            res = tool_portfolio_rollup(
                session,
                allowed_properties=allowed_properties,
                start=window_start,
                end=window_end,
            )
            facts["portfolio_rollup"] = res
            kpis = res.get("kpis")
            if isinstance(kpis, dict) and kpis.get("gop_suppressed"):
                _merge_disclosure(
                    True,
                    [str(kpis.get("gop_note") or "Portfolio GOP withheld under ADR-006.")],
                )
            port_cur = str(res.get("currency") or "USD")
            port_loc = target_locale if port_cur == target_currency else "en-US"
            port_highlights: list[str] = [f"Window: {window_str}"]
            if res.get("property_count") is not None:
                port_highlights.append(f"{res['property_count']} properties")
            if isinstance(res.get("consolidated_total_operating_revenue"), str):
                port_highlights.append(
                    f"Revenue {_fmt_money(str(res['consolidated_total_operating_revenue']), currency=port_cur, locale=port_loc)}"
                )
            if isinstance(kpis, dict) and isinstance(kpis.get("revpar"), str):
                port_highlights.append(
                    f"RevPAR {_fmt_money(str(kpis['revpar']), currency=port_cur, locale=port_loc)}"
                )
            if isinstance(kpis, dict) and isinstance(kpis.get("occupancy"), str):
                port_highlights.append(f"Occ {_fmt_ratio_pct(str(kpis['occupancy']))}")
            evidence.append(
                {
                    "tool": "portfolio_rollup",
                    "label": "Portfolio Roll-Up",
                    "deep_link": "/portfolio",
                    "highlights": port_highlights,
                }
            )

        elif tool_name == "performance_summary":
            res = tool_performance_summary(
                session,
                property_id=target_pid,
                start=window_start,
                end=window_end,
                as_of_date=as_of_date,
            )
            facts["performance_summary"] = res
            prof = res.get("profitability")
            if isinstance(prof, dict) and prof.get("gop_suppressed"):
                _merge_disclosure(
                    True,
                    [
                        "GOP and GOPPAR are withheld under ADR-006 because posted labor "
                        "includes a single-employee business day."
                    ],
                )
            cur = res.get("current")
            perf_highlights: list[str] = [f"Window: {window_str}"]
            if isinstance(cur, dict):
                if isinstance(cur.get("occupancy"), str):
                    perf_highlights.append(f"Occ {_fmt_ratio_pct(str(cur['occupancy']))}")
                if isinstance(cur.get("adr"), str):
                    perf_highlights.append(f"ADR {_fmt_money(str(cur['adr']), currency=target_currency, locale=target_locale)}")
                if isinstance(cur.get("revpar"), str):
                    perf_highlights.append(f"RevPAR {_fmt_money(str(cur['revpar']), currency=target_currency, locale=target_locale)}")
            if isinstance(prof, dict) and isinstance(prof.get("goppar"), str):
                perf_highlights.append(f"GOPPAR {_fmt_money(str(prof['goppar']), currency=target_currency, locale=target_locale)}")
            evidence.append(
                {
                    "tool": "performance_summary",
                    "label": f"Performance KPIs ({target_pid})",
                    "deep_link": "/performance",
                    "highlights": perf_highlights,
                }
            )

        elif tool_name == "sos_summary":
            res = tool_sos_summary(
                session,
                property_id=target_pid,
                start=window_start,
                end=window_end,
            )
            facts["sos_summary"] = res
            labor = res.get("labor")
            if isinstance(labor, dict):
                sup_cnt = labor.get("suppressed_departments")
                if isinstance(sup_cnt, int) and sup_cnt > 0:
                    _merge_disclosure(
                        True,
                        [
                            f"Wage dollars for {sup_cnt} department(s) are withheld on the SOS "
                            "under ADR-006 to protect individual pay rates; hours remain visible."
                        ],
                    )
            sos_highlights: list[str] = [f"Window: {window_str}"]
            if isinstance(res.get("total_operating_revenue"), str):
                sos_highlights.append(
                    f"Operating Rev {_fmt_money(str(res['total_operating_revenue']), currency=target_currency, locale=target_locale)}"
                )
            if isinstance(res.get("basis"), str):
                sos_highlights.append(f"Basis: {res['basis']}")
            if isinstance(labor, dict) and isinstance(labor.get("total_hours"), str):
                sos_highlights.append(f"Labor {labor['total_hours']} hrs")
            evidence.append(
                {
                    "tool": "sos_summary",
                    "label": f"USALI Operating Statement ({target_pid})",
                    "deep_link": "/sos",
                    "highlights": sos_highlights,
                }
            )

        elif tool_name == "budget_variance":
            res = tool_budget_variance(
                session,
                property_id=target_pid,
                start=window_start,
                end=window_end,
            )
            facts["budget_variance"] = res
            totals = res.get("totals")
            rev_tot = totals.get("total_operating_revenue") if isinstance(totals, dict) else None
            exp_tot = totals.get("total_operating_expenses") if isinstance(totals, dict) else None
            bv_highlights: list[str] = [f"Period: {res.get('period_label') or window_str}"]
            if isinstance(rev_tot, dict) and isinstance(rev_tot.get("variance"), str):
                bv_highlights.append(
                    f"Rev Var {_fmt_money(str(rev_tot['variance']), currency=target_currency, locale=target_locale)}"
                )
            if isinstance(exp_tot, dict) and isinstance(exp_tot.get("variance"), str):
                bv_highlights.append(
                    f"Exp Var {_fmt_money(str(exp_tot['variance']), currency=target_currency, locale=target_locale)}"
                )
            evidence.append(
                {
                    "tool": "budget_variance",
                    "label": f"Budget vs. Actual ({target_pid})",
                    "deep_link": "/budget",
                    "highlights": bv_highlights,
                }
            )

        elif tool_name == "gop_bridge_dscr":
            res = tool_gop_bridge_dscr(
                session,
                property_id=target_pid,
                start=window_start,
                end=window_end,
            )
            facts["gop_bridge_dscr"] = res
            if res.get("gop_suppressed"):
                _merge_disclosure(
                    True,
                    [
                        "GOP-to-Net-Income bridge and DSCR are withheld under ADR-006 because "
                        "posted labor includes a single-employee business day."
                    ],
                )
            summ = res.get("summary")
            br_highlights: list[str] = [f"Window: {window_str}"]
            if isinstance(summ, dict):
                if isinstance(summ.get("noi"), str):
                    br_highlights.append(
                        f"NOI {_fmt_money(str(summ['noi']), currency=target_currency, locale=target_locale)}"
                    )
                if isinstance(summ.get("dscr"), str):
                    br_highlights.append(f"DSCR {_fmt_dscr(str(summ['dscr']))}")
                if isinstance(summ.get("covenant_status"), str):
                    br_highlights.append(f"Covenant: {summ['covenant_status']}")
            evidence.append(
                {
                    "tool": "gop_bridge_dscr",
                    "label": f"GOP Bridge & DSCR ({target_pid})",
                    "deep_link": "/bridge",
                    "highlights": br_highlights,
                }
            )

        elif tool_name == "anomalies_and_open_items":
            res, rad_redacted, rad_notes = tool_anomalies_and_open_items(
                session,
                property_id=target_pid,
                as_of_date=as_of_date,
            )
            facts["anomalies_and_open_items"] = res
            _merge_disclosure(rad_redacted, rad_notes)
            raw_alerts = res.get("alerts")
            hygiene = res.get("close_hygiene")
            alert_cnt = len(raw_alerts) if isinstance(raw_alerts, list) else 0
            open_cnt = hygiene.get("total_open_items") if isinstance(hygiene, dict) else 0
            evidence.append(
                {
                    "tool": "anomalies_and_open_items",
                    "label": f"Anomaly Radar & Close Hygiene ({target_pid})",
                    "deep_link": "/dashboard",
                    "highlights": [
                        f"As of {as_of_date.isoformat()}",
                        f"{alert_cnt} active alert(s)",
                        f"{open_cnt} open close item(s)",
                    ],
                }
            )

        elif tool_name == "forward_crm_demand":
            res = tool_forward_crm_demand(
                session,
                property_id=target_pid,
                as_of_date=as_of_date,
            )
            facts["forward_crm_demand"] = res
            peak = res.get("peak_day")
            crm_highlights: list[str] = [
                f"{res.get('horizon_start')} to {res.get('horizon_end')}"
            ]
            if res.get("total_group_rooms") is not None:
                crm_highlights.append(f"{res['total_group_rooms']} group rooms")
            if isinstance(peak, dict) and peak.get("stay_date"):
                crm_highlights.append(
                    f"Peak {peak['stay_date']} ({peak.get('group_rooms') or 0} grp rms)"
                )
            evidence.append(
                {
                    "tool": "forward_crm_demand",
                    "label": f"Forward CRM Demand ({target_pid})",
                    "deep_link": "/schedule",
                    "highlights": crm_highlights,
                }
            )

        elif tool_name == "labor_privacy_check":
            res, priv_redacted, priv_notes = tool_labor_privacy_check(
                session,
                property_id=target_pid,
                start=window_start,
                end=window_end,
                question=question,
            )
            facts["labor_privacy_check"] = res
            _merge_disclosure(priv_redacted, priv_notes)
            lp_highlights: list[str] = [f"Window: {window_str}"]
            if isinstance(res.get("total_hours"), str):
                lp_highlights.append(f"{res['total_hours']} total hrs")
            if isinstance(res.get("overtime_hours"), str):
                lp_highlights.append(f"{res['overtime_hours']} OT hrs")
            sup_c = res.get("suppressed_departments_count")
            if isinstance(sup_c, int) and sup_c > 0:
                lp_highlights.append(f"{sup_c} dept(s) ADR-006 withheld")
            evidence.append(
                {
                    "tool": "labor_privacy_check",
                    "label": f"Labor & ADR-006 Guard ({target_pid})",
                    "deep_link": "/sos",
                    "highlights": lp_highlights,
                }
            )

        elif tool_name == "str_benchmarks":
            res = tool_str_benchmarks(session, property_id=target_pid)
            facts["str_benchmarks"] = res
            str_highlights: list[str] = []
            if res.get("available"):
                ws = res.get("week_start")
                we = res.get("week_end")
                if ws and we:
                    str_highlights.append(f"Week: {ws} to {we}")
                lw = res.get("latest_week")
                if isinstance(lw, dict):
                    if isinstance(lw.get("mpi"), str):
                        str_highlights.append(f"MPI {_q1(Decimal(str(lw['mpi'])))}")
                    if isinstance(lw.get("ari"), str):
                        str_highlights.append(f"ARI {_q1(Decimal(str(lw['ari'])))}")
                    if isinstance(lw.get("rgi"), str):
                        str_highlights.append(f"RGI {_q1(Decimal(str(lw['rgi'])))}")
                    if isinstance(lw.get("revpar_rank"), str):
                        str_highlights.append(f"Rank #{lw['revpar_rank']}")
            else:
                str_highlights.append("No STR data ingested")
            evidence.append(
                {
                    "tool": "str_benchmarks",
                    "label": f"STR Comp-Set Benchmarks ({target_pid})",
                    "deep_link": "/benchmarks",
                    "highlights": str_highlights,
                }
            )

    followups = _build_suggested_followups(selected, len(allowed_properties) > 1)
    return ToolExecutionBundle(
        property_id=target_pid,
        property_name=target_name,
        as_of_date=as_of_date,
        window_start=window_start,
        window_end=window_end,
        tools_used=selected,
        facts=facts,
        evidence=evidence,
        disclosure_redacted=disclosure_redacted,
        disclosure_notes=disclosure_notes,
        suggested_followups=followups,
    )


def _build_suggested_followups(tools_used: Sequence[str], multi_property: bool) -> list[str]:
    pool: list[str] = []
    if "gop_bridge_dscr" not in tools_used:
        pool.append("Walk me through our MTD GOP-to-Net-Income waterfall and DSCR covenant headroom.")
    if "budget_variance" not in tools_used:
        pool.append("Where are our largest Actual vs. Budget variances this month?")
    if "forward_crm_demand" not in tools_used:
        pool.append("What group blocks and event surges are coming up in the next two weeks?")
    if multi_property and "portfolio_rollup" not in tools_used:
        pool.append("Compare RevPAR, occupancy, and GOPPAR across all properties this month.")
    if "anomalies_and_open_items" not in tools_used:
        pool.append("What close hygiene items, unmatched bank txns, or overdue AR/AP need attention?")
    if "labor_privacy_check" not in tools_used:
        pool.append("Which departments have overtime this month and are any wages ADR-006 protected?")
    return pool[:3]


# =============================================================================
# DETERMINISTIC EXECUTIVE COMPOSERS (100% GROUNDED IN `facts`)
# =============================================================================


def compose_deterministic_briefing(radar: anomalies.AnomalyRadarResult) -> tuple[str, str]:
    """Compose a crisp, executive Morning Briefing `(headline, narrative)` strictly
    from `radar.facts` and `radar.alerts`."""
    crit_count = sum(1 for a in radar.alerts if a.severity == "critical")
    warn_count = sum(1 for a in radar.alerts if a.severity == "warning")

    if crit_count > 0:
        headline = (
            f"{radar.property_name}: {crit_count} critical item(s) require owner attention "
            f"as of {radar.as_of_date.isoformat()}"
        )
    elif warn_count > 0:
        headline = (
            f"{radar.property_name}: {warn_count} operational watch item(s) flagged "
            f"as of {radar.as_of_date.isoformat()}"
        )
    else:
        headline = f"{radar.property_name}: Operations & close hygiene on track as of {radar.as_of_date.isoformat()}"

    cur_code = str(radar.facts.get("currency") or "USD")
    loc_code = str(radar.facts.get("locale") or "en-US")

    sentences: list[str] = []
    mtd = radar.facts.get("mtd")
    if isinstance(mtd, dict):
        kpi_bits: list[str] = []
        rev_s = mtd.get("operating_revenue")
        occ_s = mtd.get("occupancy")
        adr_s = mtd.get("adr")
        revpar_s = mtd.get("revpar")
        if isinstance(rev_s, str):
            kpi_bits.append(f"MTD operating revenue of {_fmt_money(rev_s, decimals=0, currency=cur_code, locale=loc_code)}")
        if isinstance(occ_s, str):
            kpi_bits.append(f"{_fmt_ratio_pct(occ_s)} occupancy")
        if isinstance(adr_s, str):
            kpi_bits.append(f"ADR {_fmt_money(adr_s, currency=cur_code, locale=loc_code)}")
        if isinstance(revpar_s, str):
            kpi_bits.append(f"RevPAR {_fmt_money(revpar_s, currency=cur_code, locale=loc_code)}")
        if kpi_bits:
            sentences.append(
                f"From {radar.window_start.isoformat()} to {radar.window_end.isoformat()}, "
                f"{radar.property_name} delivered " + ", ".join(kpi_bits) + "."
            )

    bridge_sum = radar.facts.get("bridge_summary")
    if isinstance(bridge_sum, dict):
        dscr_s = bridge_sum.get("dscr")
        cov_s = bridge_sum.get("min_dscr_covenant")
        noi_s = bridge_sum.get("noi")
        if isinstance(dscr_s, str):
            cov_clause = f" against the {_fmt_dscr(cov_s)} lender covenant" if isinstance(cov_s, str) else ""
            noi_clause = (
                f" on NOI of {_fmt_money(noi_s, decimals=0, currency=cur_code, locale=loc_code)}"
                if isinstance(noi_s, str)
                else ""
            )
            sentences.append(
                f"MTD DSCR stands at {_fmt_dscr(dscr_s)}{cov_clause}{noi_clause}."
            )

    if radar.alerts:
        top = radar.alerts[0]
        sentences.append(f"Top radar signal: {top.detail}")

    if radar.disclosure_redacted and radar.disclosure_notes:
        sentences.append(f"Privacy notice (ADR-006): {radar.disclosure_notes[0]}")

    if not sentences:
        sentences.append(
            f"No promoted financial or operational anomalies detected for {radar.property_name} "
            f"through {radar.as_of_date.isoformat()}."
        )

    return headline, " ".join(sentences)


def compose_deterministic_answer(question: str, bundle: ToolExecutionBundle) -> str:
    """Compose a structured, executive-grade markdown response strictly from `bundle.facts`."""
    _ = question
    cur_code = str(bundle.facts.get("currency") or "USD")
    loc_code = str(bundle.facts.get("locale") or "en-US")

    def _m(v: Decimal | str | None, *, decimals: int = 2) -> str:
        return _fmt_money(v, decimals=decimals, currency=cur_code, locale=loc_code)

    sections: list[str] = []
    window_label = f"{bundle.window_start.isoformat()} to {bundle.window_end.isoformat()}"

    # 1. Labor Privacy / ADR-006 section (lead with privacy clarity when asked!)
    priv = bundle.facts.get("labor_privacy_check")
    if isinstance(priv, dict):
        lines = [f"### Labor & Privacy Summary ({bundle.property_name}, {window_label})"]
        if priv.get("individual_rate_query_blocked") or priv.get("suppressed_departments_count"):
            for note in bundle.disclosure_notes:
                lines.append(f"- **ADR-006 Protection:** {note}")
        tot_hrs = priv.get("total_hours")
        ot_hrs = priv.get("overtime_hours")
        unp_hrs = priv.get("unpriced_hours")
        if isinstance(tot_hrs, str):
            ot_part = f" (including {ot_hrs} overtime hours)" if isinstance(ot_hrs, str) and Decimal(ot_hrs) > _ZERO else ""
            lines.append(f"- **Operational Hours:** {tot_hrs} total hours{ot_part}.")
        if isinstance(unp_hrs, str) and Decimal(unp_hrs) > _ZERO:
            lines.append(f"- **Unpriced Hours:** {unp_hrs} hours have no pay rate on file.")
        depts = priv.get("departments")
        if isinstance(depts, list) and depts:
            matched = priv.get("matched_departments")
            matched_set = {str(m).lower() for m in matched} if isinstance(matched, list) else set()
            display_depts = [
                d for d in depts
                if isinstance(d, dict) and (not matched_set or str(d.get("department", "")).lower() in matched_set)
            ] or [d for d in depts if isinstance(d, dict)]
            for d in display_depts[:6]:
                name = d.get("department")
                hrs = d.get("hours")
                ot = d.get("ot_hours")
                cost = d.get("est_cost")
                if cost is None:
                    lines.append(
                        f"- **{name}:** {hrs} hrs ({ot} OT hrs) — wage dollars **withheld under ADR-006**."
                    )
                else:
                    lines.append(
                        f"- **{name}:** {hrs} hrs ({ot} OT hrs), aggregate estimated wages {_m(str(cost))}."
                    )
        sections.append("\n".join(lines))

    # 2. STR Comp-Set Benchmarks
    str_data = bundle.facts.get("str_benchmarks")
    if isinstance(str_data, dict):
        lines = [f"### STR Comp-Set Benchmarks ({bundle.property_name})"]
        if not str_data.get("available"):
            lines.append(f"- {str_data.get('reason')}")
        else:
            ws = str_data.get("week_start")
            we = str_data.get("week_end")
            lw = str_data.get("latest_week")
            if isinstance(lw, dict):
                idx_bits: list[str] = []
                if isinstance(lw.get("mpi"), str):
                    idx_bits.append(f"MPI {_q1(Decimal(str(lw['mpi'])))}")
                if isinstance(lw.get("ari"), str):
                    idx_bits.append(f"ARI {_q1(Decimal(str(lw['ari'])))}")
                if isinstance(lw.get("rgi"), str):
                    idx_bits.append(f"RGI {_q1(Decimal(str(lw['rgi'])))}")
                rank_clause = (
                    f" (RevPAR Rank #{lw['revpar_rank']})"
                    if isinstance(lw.get("revpar_rank"), str)
                    else ""
                )
                if idx_bits:
                    lines.append(
                        f"- **Latest Week ({ws} to {we}):** "
                        + ", ".join(idx_bits)
                        + f"{rank_clause}."
                    )
                vs_bits: list[str] = []
                if isinstance(lw.get("my_occ"), str) and isinstance(lw.get("comp_occ"), str):
                    vs_bits.append(
                        f"Occupancy {_fmt_pct(str(lw['my_occ']))} vs. Comp Set {_fmt_pct(str(lw['comp_occ']))}"
                    )
                if isinstance(lw.get("my_adr"), str) and isinstance(lw.get("comp_adr"), str):
                    vs_bits.append(
                        f"ADR {_m(str(lw['my_adr']))} vs. Comp Set {_m(str(lw['comp_adr']))}"
                    )
                if isinstance(lw.get("my_revpar"), str) and isinstance(lw.get("comp_revpar"), str):
                    vs_bits.append(
                        f"RevPAR {_m(str(lw['my_revpar']))} vs. Comp Set {_m(str(lw['comp_revpar']))}"
                    )
                if vs_bits:
                    lines.append("- **Property vs. Comp Set:** " + "; ".join(vs_bits) + ".")
            r28 = str_data.get("running_28d")
            if isinstance(r28, dict):
                r28_bits: list[str] = []
                if isinstance(r28.get("mpi"), str):
                    r28_bits.append(f"MPI {_q1(Decimal(str(r28['mpi'])))}")
                if isinstance(r28.get("ari"), str):
                    r28_bits.append(f"ARI {_q1(Decimal(str(r28['ari'])))}")
                if isinstance(r28.get("rgi"), str):
                    r28_bits.append(f"RGI {_q1(Decimal(str(r28['rgi'])))}")
                if r28_bits:
                    r28_rank = (
                        f" (RevPAR Rank #{r28['revpar_rank']})"
                        if isinstance(r28.get("revpar_rank"), str)
                        else ""
                    )
                    lines.append(
                        "- **Running 28-Day:** " + ", ".join(r28_bits) + f"{r28_rank}."
                    )
            strong = str_data.get("strongest_dow")
            weak = str_data.get("weakest_dow")
            if isinstance(strong, dict) and isinstance(weak, dict):
                s_day = str(strong.get("day_of_week", "")).upper()
                w_day = str(weak.get("day_of_week", "")).upper()
                s_rgi = (
                    f"RGI {_q1(Decimal(str(strong['rgi'])))}"
                    if isinstance(strong.get("rgi"), str)
                    else ""
                )
                w_rgi = (
                    f"RGI {_q1(Decimal(str(weak['rgi'])))}"
                    if isinstance(weak.get("rgi"), str)
                    else ""
                )
                if s_day and w_day:
                    lines.append(
                        f"- **Day-of-Week Spread:** Strongest {s_day} ({s_rgi}), "
                        f"weakest {w_day} ({w_rgi})."
                    )
        sections.append("\n".join(lines))

    # 3. Portfolio Comparison
    port = bundle.facts.get("portfolio_rollup")
    if isinstance(port, dict):
        lines = [f"### Portfolio Roll-Up ({window_label})"]
        kpis = port.get("kpis")
        tot_rev = port.get("consolidated_total_operating_revenue")
        port_cur = str(port.get("currency") or "USD")
        port_loc = loc_code if port_cur == cur_code else "en-US"
        if isinstance(kpis, dict):
            bits: list[str] = []
            if isinstance(tot_rev, str):
                bits.append(f"Consolidated Operating Revenue {_fmt_money(tot_rev, currency=port_cur, locale=port_loc)}")
            if isinstance(kpis.get("occupancy"), str):
                bits.append(f"Occupancy {_fmt_ratio_pct(str(kpis['occupancy']))}")
            if isinstance(kpis.get("adr"), str):
                bits.append(f"ADR {_fmt_money(str(kpis['adr']), currency=port_cur, locale=port_loc)}")
            if isinstance(kpis.get("revpar"), str):
                bits.append(f"RevPAR {_fmt_money(str(kpis['revpar']), currency=port_cur, locale=port_loc)}")
            if isinstance(kpis.get("goppar"), str):
                bits.append(f"GOPPAR {_fmt_money(str(kpis['goppar']), currency=port_cur, locale=port_loc)}")
            if bits:
                lines.append("- **Portfolio Weighted KPIs:** " + ", ".join(bits) + ".")
            if kpis.get("gop_note") and kpis.get("goppar") is None:
                lines.append(f"- **GOP Note:** {kpis['gop_note']}")
        props = port.get("properties")
        if isinstance(props, list):
            for p in props:
                if not isinstance(p, dict):
                    continue
                p_cur = str(p.get("currency") or "USD")
                p_loc = str(p.get("locale") or "en-US")
                p_bits: list[str] = []
                if isinstance(p.get("total_operating_revenue"), str):
                    p_bits.append(f"Rev {_fmt_money(str(p['total_operating_revenue']), currency=p_cur, locale=p_loc)}")
                if isinstance(p.get("occupancy"), str):
                    p_bits.append(f"Occ {_fmt_ratio_pct(str(p['occupancy']))}")
                if isinstance(p.get("adr"), str):
                    p_bits.append(f"ADR {_fmt_money(str(p['adr']), currency=p_cur, locale=p_loc)}")
                if isinstance(p.get("revpar"), str):
                    p_bits.append(f"RevPAR {_fmt_money(str(p['revpar']), currency=p_cur, locale=p_loc)}")
                if isinstance(p.get("goppar"), str):
                    p_bits.append(f"GOPPAR {_fmt_money(str(p['goppar']), currency=p_cur, locale=p_loc)}")
                lines.append(
                    f"- **{p.get('property_id')} ({p.get('property_name')}):** "
                    + (", ".join(p_bits) if p_bits else "No metrics posted in window")
                    + "."
                )
        sections.append("\n".join(lines))

    # 3. Performance KPIs & Profitability
    perf = bundle.facts.get("performance_summary")
    if isinstance(perf, dict):
        lines = [f"### Operating Performance ({bundle.property_name}, {window_label})"]
        if not perf.get("available"):
            lines.append(f"- Unavailable: {perf.get('reason')}")
        else:
            cur = perf.get("current")
            if isinstance(cur, dict):
                bits = []
                if isinstance(cur.get("occupancy"), str):
                    bits.append(f"Occupancy {_fmt_ratio_pct(str(cur['occupancy']))}")
                if isinstance(cur.get("adr"), str):
                    bits.append(f"ADR {_m(str(cur['adr']))}")
                if isinstance(cur.get("revpar"), str):
                    bits.append(f"RevPAR {_m(str(cur['revpar']))}")
                if isinstance(cur.get("trevpar"), str):
                    bits.append(f"TRevPAR {_m(str(cur['trevpar']))}")
                if bits:
                    lines.append("- **Core KPIs:** " + ", ".join(bits) + ".")
                if isinstance(cur.get("total_revenue"), str) and isinstance(cur.get("room_revenue"), str):
                    lines.append(
                        f"- **Revenue Volume:** {_m(str(cur['total_revenue']))} total "
                        f"({_m(str(cur['room_revenue']))} rooms) across "
                        f"{cur.get('rooms_sold')} sold of {cur.get('rooms_available')} available rooms."
                    )
            prof = perf.get("profitability")
            if isinstance(prof, dict):
                if prof.get("gop_suppressed"):
                    lines.append("- **Profitability:** GOP and GOPPAR withheld under ADR-006.")
                elif isinstance(prof.get("gop"), str):
                    margin_s = (
                        f" ({_fmt_ratio_pct(str(prof['gop_margin']))} margin)"
                        if isinstance(prof.get("gop_margin"), str)
                        else ""
                    )
                    goppar_s = (
                        f", GOPPAR {_m(str(prof['goppar']))}"
                        if isinstance(prof.get("goppar"), str)
                        else ""
                    )
                    lines.append(
                        f"- **Profitability:** GOP {_m(str(prof['gop']))}{margin_s}{goppar_s}."
                    )
        sections.append("\n".join(lines))

    # 4. USALI SOS Summary
    sos = bundle.facts.get("sos_summary")
    if isinstance(sos, dict):
        lines = [f"### USALI Operating Statement ({bundle.property_name}, {window_label})"]
        if not sos.get("available"):
            lines.append(f"- {sos.get('reason')}")
        else:
            lines.append(
                f"- **Total Operating Revenue:** {_m(str(sos.get('total_operating_revenue')))} "
                f"(basis: {sos.get('basis')}); Misc Income {_m(str(sos.get('misc_income_total')))}; "
                f"Taxes {_m(str(sos.get('taxes_total')))}."
            )
            depts_sos = sos.get("operated_departments")
            if isinstance(depts_sos, list):
                for d in depts_sos[:4]:
                    if isinstance(d, dict):
                        lines.append(
                            f"- **{d.get('sub_category')}:** {_m(str(d.get('total')))}."
                        )
        sections.append("\n".join(lines))

    # 5. GOP Bridge & DSCR
    br = bundle.facts.get("gop_bridge_dscr")
    if isinstance(br, dict):
        lines = [f"### GOP-to-Net-Income Bridge & DSCR ({bundle.property_name}, {window_label})"]
        if not br.get("available"):
            lines.append(f"- Bridge unavailable: {br.get('unavailable_reason') or br.get('reason')}")
        else:
            s = br.get("summary")
            if isinstance(s, dict):
                lines.append(
                    f"- **Waterfall:** Revenue {_m(str(s.get('operating_revenue')))} → "
                    f"GOP {_m(str(s.get('gop')))} → EBITDA {_m(str(s.get('ebitda')))} → "
                    f"NOI {_m(str(s.get('noi')))} → Net Income {_m(str(s.get('net_income')))}."
                )
                if isinstance(s.get("dscr"), str):
                    cov_s = (
                        f" vs. {_fmt_dscr(str(s['min_dscr_covenant']))} covenant floor "
                        f"({s.get('covenant_status')})"
                        if isinstance(s.get("min_dscr_covenant"), str)
                        else ""
                    )
                    lines.append(
                        f"- **Debt Service Coverage:** DSCR {_fmt_dscr(str(s['dscr']))}{cov_s} on "
                        f"total debt service of {_m(str(s.get('total_debt_service')))}."
                    )
        sections.append("\n".join(lines))

    # 6. Budget Variance
    bv = bundle.facts.get("budget_variance")
    if isinstance(bv, dict):
        lines = [f"### Actual vs. Budget Variance ({bundle.property_name})"]
        if not bv.get("available"):
            lines.append(f"- Unavailable: {bv.get('reason')}")
        else:
            totals = bv.get("totals")
            if isinstance(totals, dict):
                for key, label in (
                    ("total_operating_revenue", "Operating Revenue"),
                    ("total_operating_expenses", "Operating Expenses"),
                    ("net_operating_contribution", "Net Operating Contribution"),
                ):
                    row = totals.get(key)
                    if isinstance(row, dict):
                        pct_s = (
                            f" ({_fmt_pct(str(row['variance_pct']), signed=True)})"
                            if isinstance(row.get("variance_pct"), str)
                            else ""
                        )
                        lines.append(
                            f"- **{label}:** Actual {_m(str(row.get('actual')))} vs. "
                            f"Budget {_m(str(row.get('budget')))} "
                            f"(Var {_m(str(row.get('variance')))}{pct_s})."
                        )
        sections.append("\n".join(lines))

    # 7. Forward CRM Demand
    crm = bundle.facts.get("forward_crm_demand")
    if isinstance(crm, dict):
        lines = [f"### Forward CRM Demand ({bundle.property_name})"]
        if not crm.get("available"):
            lines.append(f"- {crm.get('reason')}")
        else:
            peak = crm.get("peak_day")
            lines.append(
                f"- **Horizon ({crm.get('horizon_start')} to {crm.get('horizon_end')}):** "
                f"{crm.get('total_group_rooms')} total group rooms and "
                f"{crm.get('total_event_covers')} event covers across {crm.get('days_count')} day(s)."
            )
            if isinstance(peak, dict):
                lbl = f" ({peak.get('labels')})" if peak.get("labels") else ""
                lines.append(
                    f"- **Peak Day ({peak.get('stay_date')}):** {peak.get('group_rooms') or 0} group rooms, "
                    f"{peak.get('rooms_on_books') or 0} rooms on the books, "
                    f"{peak.get('event_covers') or 0} event covers{lbl}."
                )
        sections.append("\n".join(lines))

    # 8. Anomalies & Open Items
    anom = bundle.facts.get("anomalies_and_open_items")
    if isinstance(anom, dict):
        lines = [f"### Radar Alerts & Close Hygiene ({bundle.property_name})"]
        raw_alerts = anom.get("alerts")
        if isinstance(raw_alerts, list) and raw_alerts:
            for a in raw_alerts[:4]:
                if isinstance(a, dict):
                    lines.append(f"- **[{str(a.get('severity', '')).upper()}] {a.get('title')}:** {a.get('detail')}")
        else:
            lines.append("- No active anomalies or open close hygiene blockers detected.")
        sections.append("\n".join(lines))

    if not sections:
        return (
            f"No financial or operational data was available for {bundle.property_name} "
            f"in {window_label}."
        )
    return "\n\n".join(sections)


# =============================================================================
# GEMINI PROMPT BUILDERS (COMPACT FROZEN JSON FACTS ONLY)
# =============================================================================


def build_briefing_prompts(radar: anomalies.AnomalyRadarResult) -> tuple[str, str]:
    """Build `(system_prompt, user_prompt)` for live LLM Morning Briefing synthesis."""
    compact = {
        "property_id": radar.property_id,
        "property_name": radar.property_name,
        "as_of_date": radar.as_of_date.isoformat(),
        "highlights": [h.to_dict() for h in radar.highlights],
        "alerts": [a.to_dict() for a in radar.alerts[:6]],
        "disclosure_redacted": radar.disclosure_redacted,
        "disclosure_notes": radar.disclosure_notes,
        "facts": radar.facts,
    }
    user_prompt = (
        "Write the Owner Morning Briefing narrative for this property using ONLY the "
        "computed JSON facts below:\n\n"
        f"{json.dumps(compact, indent=2, sort_keys=True)}"
    )
    return BRIEFING_SYSTEM_PROMPT, user_prompt


def build_ask_prompts(
    question: str,
    bundle: ToolExecutionBundle,
    history: Sequence[dict[str, str]] | None = None,
) -> tuple[str, str]:
    """Build `(system_prompt, user_prompt)` for live LLM Copilot `/api/ai/ask`."""
    parts: list[str] = []
    if history:
        recent = list(history)[-4:]
        hist_lines = [
            f"{turn.get('role', 'user')}: {turn.get('content', '')[:300]}"
            for turn in recent
            if turn.get("content")
        ]
        if hist_lines:
            parts.append("Recent conversation context:\n" + "\n".join(hist_lines))

    parts.append(f"Owner question: {question}")
    parts.append(
        "Computed tool facts (JSON — cite ONLY numbers present here):\n"
        + json.dumps(
            {
                "disclosure_redacted": bundle.disclosure_redacted,
                "disclosure_notes": bundle.disclosure_notes,
                "facts": bundle.facts,
            },
            indent=2,
            sort_keys=True,
        )
    )
    return COPILOT_SYSTEM_PROMPT, "\n\n".join(parts)
