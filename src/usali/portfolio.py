"""Portfolio roll-up across properties (OH-11 / issue #13).

Pure read-side aggregation over the authoritative reporting and performance
services:
- Consolidated USALI Operating Statement summed by (major, sub_category, line_item).
- Rooms-weighted KPIs derived from summed primitives (never unweighted averages).
- Side-by-side ranked per-property comparison with drill-through provenance.
- Explicit fiscal-calendar mismatch detection and reporting.
- Strict ADR-010 (withhold rather than fabricate zeros) and cross-property
  disclosure safety (withhold portfolio labor-inclusive totals if any member
  property is disclosure-suppressed).
"""

from collections.abc import Sequence
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from usali import fiscal, inventory, performance, reporting
from usali.models import FiscalCalendar, Property, PropertyStatConfig

_ZERO = Decimal("0")
_Q4 = Decimal("0.0001")
_Q2 = Decimal("0.01")


def _q2(val: Decimal) -> Decimal:
    return val.quantize(_Q2)


def _q4(val: Decimal) -> Decimal:
    return val.quantize(_Q4)


def _ratio(num: Decimal, den: Decimal) -> Decimal | None:
    if den <= _ZERO:
        return None
    return _q4(num / den)


def _fmt(val: Decimal | None, *, decimals: int = 4) -> str | None:
    if val is None:
        return None
    q = _Q2 if decimals == 2 else _Q4
    return str(val.quantize(q))


def _fmt_whole(val: Decimal) -> str:
    return str(val.quantize(Decimal("1")))


def _calendar_signature(cfg: FiscalCalendar | None) -> tuple[str, int, int | None] | None:
    if cfg is None:
        return None
    return (cfg.calendar_type, cfg.fiscal_year_start_month, cfg.week_start_weekday)


def _calendar_label(cfg: FiscalCalendar | None) -> str:
    if cfg is None:
        return "Unconfigured"
    if cfg.calendar_type == "445":
        return f"4-4-5 (start month {cfg.fiscal_year_start_month}, wkday {cfg.week_start_weekday})"
    return f"Calendar month (start month {cfg.fiscal_year_start_month})"


def _resolve_property_sos(
    session: Session,
    *,
    property_id: str,
    start: date,
    end: date,
) -> tuple[reporting.SosReport | None, str]:
    """Read authoritative SOS for one property: journal-backed first, falling
    back cleanly to fact-backed, or (None, 'none') when no facts exist."""
    try:
        return (
            reporting.summary_operating_statement_from_journal(
                session, property_id=property_id, date_from=start, date_to=end
            ),
            "journal",
        )
    except reporting.NoPostedEntriesError:
        try:
            return (
                reporting.summary_operating_statement(
                    session, property_id=property_id, date_from=start, date_to=end
                ),
                "facts",
            )
        except reporting.NoFactsError:
            return None, "none"
    except reporting.NoFactsError:
        return None, "none"


def portfolio_rollup(
    session: Session,
    *,
    allowed_property_ids: Sequence[str],
    requested_property_ids: Sequence[str] | None = None,
    from_date: date | None = None,
    to_date: date | None = None,
    period: str | None = None,
) -> dict[str, object]:
    """Compute consolidated USALI SOS, rooms-weighted KPIs, and per-property
    comparison across the selected properties."""
    ranged = from_date is not None and to_date is not None
    if ranged == (period is not None):
        raise ValueError("pass exactly one of period, or both from_date and to_date")
    if ranged:
        assert from_date is not None and to_date is not None
        if to_date < from_date:
            raise ValueError("to_date must not precede from_date")

    allowed_set = set(allowed_property_ids)
    if requested_property_ids:
        selected_ids: list[str] = []
        seen: set[str] = set()
        for pid in requested_property_ids:
            clean = pid.strip()
            if not clean or clean in seen:
                continue
            if clean not in allowed_set:
                raise PermissionError(f"property {clean!r} is out of scope")
            seen.add(clean)
            selected_ids.append(clean)
    else:
        selected_ids = sorted(allowed_set)

    props_by_id: dict[str, Property] = {
        p.property_id: p
        for p in session.scalars(
            select(Property).where(Property.property_id.in_(selected_ids))
        ).all()
    } if selected_ids else {}

    ordered_ids = [pid for pid in selected_ids if pid in props_by_id]

    distinct_currencies = {
        (props_by_id[pid].currency or "USD").upper() for pid in ordered_ids
    }
    currencies_aligned = len(distinct_currencies) <= 1
    shared_currency: str | None = (
        next(iter(distinct_currencies)) if len(distinct_currencies) == 1 else None
    )

    cals: dict[str, FiscalCalendar | None] = {
        pid: session.get(FiscalCalendar, pid) for pid in ordered_ids
    }
    stat_cfgs: dict[str, PropertyStatConfig | None] = {
        pid: session.get(PropertyStatConfig, pid) for pid in ordered_ids
    }

    # --- Fiscal calendar alignment analysis ---
    signatures = {
        pid: _calendar_signature(cals[pid]) for pid in ordered_ids
    }
    distinct_sigs = {sig for sig in signatures.values() if sig is not None}
    unconfigured_cal_ids = [pid for pid, sig in signatures.items() if sig is None]

    calendar_warnings: list[str] = []
    fiscal_calendars_aligned = True
    if len(distinct_sigs) > 1:
        fiscal_calendars_aligned = False
        desc = "; ".join(f"{pid}: {_calendar_label(cals[pid])}" for pid in ordered_ids)
        if period is not None:
            calendar_warnings.append(
                f"Mismatched fiscal calendars across selected properties for period {period} — "
                f"each property is evaluated on its own fiscal period dates ({desc})."
            )
        else:
            calendar_warnings.append(
                f"Selected properties use different fiscal calendars ({desc}); "
                f"aligned on shared calendar dates {from_date} to {to_date}."
            )
    if unconfigured_cal_ids:
        if period is not None:
            fiscal_calendars_aligned = False
            calendar_warnings.append(
                f"Fiscal calendar not configured for {', '.join(unconfigured_cal_ids)} — "
                f"excluded from fiscal period {period} roll-up."
            )
        elif distinct_sigs:
            calendar_warnings.append(
                f"Fiscal calendar not configured for {', '.join(unconfigured_cal_ids)}; "
                "using explicit date range."
            )

    # --- Per-property evaluation & accumulation ---
    # Consolidated SOS line accumulators:
    # operated: sub_category -> (major, sub_category, line_item) -> Decimal
    op_lines: dict[tuple[str, str, str], Decimal] = {}
    misc_lines: dict[tuple[str, str, str], Decimal] = {}
    tax_lines: dict[tuple[str, str, str], Decimal] = {}
    settle_lines: dict[tuple[str, str, str], Decimal] = {}
    other_lines: dict[tuple[str, str, str], Decimal] = {}

    cons_tor = _ZERO
    cons_misc = _ZERO
    cons_taxes = _ZERO
    cons_settlements = _ZERO
    cons_other = _ZERO

    # Rooms-weighted KPI primitives
    sum_rooms_avail = _ZERO
    sum_rooms_sold = _ZERO
    sum_adr_rooms_sold = _ZERO
    sum_room_rev = _ZERO
    sum_total_rev = _ZERO
    stats_included_count = 0

    # Profitability accumulators
    sum_op_rev_for_gop = _ZERO
    sum_non_labor_exp = _ZERO
    sum_labor_exp = _ZERO
    sum_total_opex = _ZERO
    props_with_opex = 0
    props_with_non_labor = 0
    any_gop_suppressed = False

    resolved_windows: set[tuple[date, date]] = set()
    property_rows: list[dict[str, object]] = []
    raw_tor_by_prop: dict[str, Decimal] = {}

    for pid in ordered_ids:
        prop = props_by_id[pid]
        cal = cals[pid]
        warnings: list[str] = []

        if period is not None:
            if cal is None:
                property_rows.append(
                    {
                        "property_id": pid,
                        "property_name": prop.name,
                        "pms_source": prop.pms_source,
                        "currency": prop.currency,
                        "locale": prop.locale,
                        "fiscal_calendar": _calendar_label(cal),
                        "window_start": None,
                        "window_end": None,
                        "sos_basis": "none",
                        "total_operating_revenue": None,
                        "rooms_available": None,
                        "rooms_sold": None,
                        "occupancy": None,
                        "adr": None,
                        "revpar": None,
                        "trevpar": None,
                        "gop": None,
                        "gop_margin": None,
                        "goppar": None,
                        "non_labor_cpor": None,
                        "total_cpor": None,
                        "gop_suppressed": False,
                        "revenue_share_pct": None,
                        "excluded_reason": "fiscal_calendar_not_configured",
                        "warnings": ["Fiscal calendar not configured for this property."],
                    }
                )
                continue
            fcfg = fiscal.config_for(session, pid)
            p_start, p_end = fiscal.resolve_period(fiscal.require_config(fcfg), period)
        else:
            assert from_date is not None and to_date is not None
            p_start, p_end = from_date, to_date

        resolved_windows.add((p_start, p_end))

        # 1. SOS
        sos_report, sos_basis = _resolve_property_sos(
            session, property_id=pid, start=p_start, end=p_end
        )
        prop_tor: Decimal | None = None
        if sos_report is not None:
            prop_tor = sos_report.total_operating_revenue
            raw_tor_by_prop[pid] = prop_tor
            cons_tor += sos_report.total_operating_revenue
            cons_misc += sos_report.misc_income_total
            cons_taxes += sos_report.taxes_total
            cons_settlements += sos_report.settlements_total
            cons_other += sos_report.other_total
            for dept in sos_report.operated_departments:
                for ln in dept.lines:
                    k = (ln.major, ln.sub_category, ln.line_item)
                    op_lines[k] = op_lines.get(k, _ZERO) + ln.total
            for ln in sos_report.misc_income:
                k = (ln.major, ln.sub_category, ln.line_item)
                misc_lines[k] = misc_lines.get(k, _ZERO) + ln.total
            for ln in sos_report.taxes:
                k = (ln.major, ln.sub_category, ln.line_item)
                tax_lines[k] = tax_lines.get(k, _ZERO) + ln.total
            for ln in sos_report.settlements:
                k = (ln.major, ln.sub_category, ln.line_item)
                settle_lines[k] = settle_lines.get(k, _ZERO) + ln.total
            for ln in sos_report.other:
                k = (ln.major, ln.sub_category, ln.line_item)
                other_lines[k] = other_lines.get(k, _ZERO) + ln.total
        else:
            warnings.append("No operating statement facts in window.")

        # 2. Core performance & operating profitability
        cfg = stat_cfgs[pid]
        basis = cfg.adr_room_basis if cfg is not None else "as_reported"
        metrics: performance.CoreMetrics | None = None
        prof: performance.OperatingProfitability | None = None
        try:
            metrics = performance.core_metrics(session, pid, p_start, p_end, basis=basis)
        except (
            inventory.InventoryNotConfigured,
            inventory.InventoryInconsistent,
            performance.AdrBasisUnavailable,
            performance.SegmentInconsistent,
        ) as exc:
            warnings.append(str(exc))

        if metrics is not None:
            stats_included_count += 1
            sum_rooms_avail += metrics.rooms_available
            sum_rooms_sold += metrics.rooms_sold
            sum_adr_rooms_sold += metrics.adr_rooms_sold
            sum_room_rev += metrics.room_revenue
            sum_total_rev += metrics.total_revenue

            prof = performance.operating_profitability(
                session, pid, p_start, p_end, metrics=metrics
            )
            if prof.gop_suppressed:
                any_gop_suppressed = True
            if prof.has_non_labor_expenses and prof.non_labor_operating_expenses is not None:
                props_with_non_labor += 1
                sum_non_labor_exp += prof.non_labor_operating_expenses
            if (
                prof.has_operating_expenses
                and not prof.gop_suppressed
                and prof.total_operating_expenses is not None
                and prof.operating_revenue is not None
            ):
                props_with_opex += 1
                sum_op_rev_for_gop += prof.operating_revenue
                sum_total_opex += prof.total_operating_expenses
                if prof.labor_operating_expenses is not None:
                    sum_labor_exp += prof.labor_operating_expenses

        property_rows.append(
            {
                "property_id": pid,
                "property_name": prop.name,
                "pms_source": prop.pms_source,
                "currency": prop.currency,
                "locale": prop.locale,
                "fiscal_calendar": _calendar_label(cal),
                "window_start": p_start.isoformat(),
                "window_end": p_end.isoformat(),
                "sos_basis": sos_basis,
                "total_operating_revenue": _fmt(prop_tor, decimals=2),
                "rooms_available": _fmt_whole(metrics.rooms_available) if metrics else None,
                "rooms_sold": _fmt_whole(metrics.rooms_sold) if metrics else None,
                "occupancy": _fmt(metrics.occupancy) if metrics else None,
                "adr": _fmt(metrics.adr) if metrics else None,
                "revpar": _fmt(metrics.revpar) if metrics else None,
                "trevpar": _fmt(metrics.trevpar) if metrics else None,
                "gop": _fmt(prof.gop, decimals=2) if prof else None,
                "gop_margin": _fmt(prof.gop_margin) if prof else None,
                "goppar": _fmt(prof.goppar) if prof else None,
                "non_labor_cpor": _fmt(prof.non_labor_cpor) if prof else None,
                "total_cpor": _fmt(prof.total_cpor) if prof else None,
                "gop_suppressed": prof.gop_suppressed if prof else False,
                "revenue_share_pct": None,  # populated after loop
                "excluded_reason": None,
                "warnings": warnings,
                "_sort_revpar": metrics.revpar if metrics else None,
            }
        )

    if len(resolved_windows) > 1:
        fiscal_calendars_aligned = False

    # Populate revenue share % and rank by RevPAR descending (None last).
    for row in property_rows:
        pid = str(row["property_id"])
        tor_val = raw_tor_by_prop.get(pid)
        if tor_val is not None and cons_tor > _ZERO:
            row["revenue_share_pct"] = str(_q2((tor_val / cons_tor) * Decimal("100")))

    def _rank_key(r: dict[str, object]) -> tuple[int, Decimal, str]:
        rv = r.get("_sort_revpar")
        if isinstance(rv, Decimal):
            return (0, -rv, str(r["property_id"]))
        return (1, _ZERO, str(r["property_id"]))

    property_rows.sort(key=_rank_key)
    for row in property_rows:
        row.pop("_sort_revpar", None)

    # --- Portfolio rooms-weighted KPIs & profitability ---
    port_occ = _ratio(sum_rooms_sold, sum_rooms_avail) if stats_included_count else None
    port_adr = _ratio(sum_room_rev, sum_adr_rooms_sold) if stats_included_count else None
    port_revpar = _ratio(sum_room_rev, sum_rooms_avail) if stats_included_count else None
    port_trevpar = _ratio(sum_total_rev, sum_rooms_avail) if stats_included_count else None

    # Portfolio GOPPAR: publish ONLY when ALL stats-included properties have
    # posted operating expenses and ZERO properties are disclosure-suppressed
    # (ADR-010 + cross-property differencing guard).
    port_gop: Decimal | None = None
    port_gop_margin: Decimal | None = None
    port_goppar: Decimal | None = None
    port_total_opex: Decimal | None = None
    port_total_cpor: Decimal | None = None
    port_gop_note: str | None = None

    if any_gop_suppressed:
        port_gop_note = (
            "Portfolio GOP and GOPPAR are withheld because one or more included properties "
            "have suppressed labor costs (single-employee disclosure guard)."
        )
    elif stats_included_count == 0 or props_with_opex == 0:
        port_gop_note = "No operating expenses posted to the GL across selected properties."
    elif props_with_opex < stats_included_count:
        port_gop_note = (
            f"Portfolio GOPPAR is withheld: {props_with_opex} of {stats_included_count} "
            "properties have posted operating expenses (ADR-010)."
        )
    else:
        port_total_opex = sum_total_opex
        port_gop = sum_op_rev_for_gop - sum_total_opex
        port_gop_margin = (
            _ratio(port_gop, sum_op_rev_for_gop) if sum_op_rev_for_gop > _ZERO else None
        )
        port_goppar = _ratio(port_gop, sum_rooms_avail)
        port_total_cpor = _ratio(port_total_opex, sum_rooms_sold)

    # Non-labor CPOR carries zero employee money; publish when every stats-included
    # property has posted non-labor operating expenses.
    port_non_labor_exp: Decimal | None = None
    port_non_labor_cpor: Decimal | None = None
    if stats_included_count > 0 and props_with_non_labor == stats_included_count:
        port_non_labor_exp = sum_non_labor_exp
        port_non_labor_cpor = _ratio(sum_non_labor_exp, sum_rooms_sold)

    # --- Consolidated SOS structure ---
    by_sub: dict[str, list[dict[str, object]]] = {}
    sub_totals: dict[str, Decimal] = {}
    for (major, sub, item), amt in sorted(op_lines.items()):
        by_sub.setdefault(sub, []).append(
            {
                "major": major,
                "sub_category": sub,
                "line_item": item,
                "amount": str(_q2(amt)),
            }
        )
        sub_totals[sub] = sub_totals.get(sub, _ZERO) + amt

    operated_departments = [
        {
            "sub_category": sub,
            "total": str(_q2(sub_totals[sub])),
            "lines": by_sub[sub],
        }
        for sub in sorted(by_sub, key=lambda s: (s != "Rooms", s))
    ]

    def _flat_lines(acc: dict[tuple[str, str, str], Decimal]) -> list[dict[str, object]]:
        return [
            {
                "major": major,
                "sub_category": sub,
                "line_item": item,
                "amount": str(_q2(amt)),
            }
            for (major, sub, item), amt in sorted(acc.items())
        ]

    return {
        "mode": "period" if period is not None else "range",
        "period": period,
        "from_date": from_date.isoformat() if from_date is not None else None,
        "to_date": to_date.isoformat() if to_date is not None else None,
        "property_count": len(ordered_ids),
        "included_stats_count": stats_included_count,
        "currencies_aligned": currencies_aligned,
        "currency": shared_currency,
        "fiscal_calendars_aligned": fiscal_calendars_aligned,
        "calendar_warnings": calendar_warnings,
        "kpis": {
            "rooms_available": _fmt_whole(sum_rooms_avail) if stats_included_count else None,
            "rooms_sold": _fmt_whole(sum_rooms_sold) if stats_included_count else None,
            "room_revenue": _fmt(sum_room_rev, decimals=2) if stats_included_count else None,
            "total_revenue": _fmt(sum_total_rev, decimals=2) if stats_included_count else None,
            "occupancy": _fmt(port_occ),
            "adr": _fmt(port_adr),
            "revpar": _fmt(port_revpar),
            "trevpar": _fmt(port_trevpar),
            "gop": _fmt(port_gop, decimals=2),
            "gop_margin": _fmt(port_gop_margin),
            "goppar": _fmt(port_goppar),
            "non_labor_operating_expenses": _fmt(port_non_labor_exp, decimals=2),
            "non_labor_cpor": _fmt(port_non_labor_cpor),
            "total_operating_expenses": _fmt(port_total_opex, decimals=2),
            "total_cpor": _fmt(port_total_cpor),
            "gop_suppressed": any_gop_suppressed,
            "gop_note": port_gop_note,
        },
        "consolidated_sos": {
            "operated_departments": operated_departments,
            "misc_income": _flat_lines(misc_lines),
            "misc_income_total": str(_q2(cons_misc)),
            "total_operating_revenue": str(_q2(cons_tor)),
            "taxes": _flat_lines(tax_lines),
            "taxes_total": str(_q2(cons_taxes)),
            "settlements": _flat_lines(settle_lines),
            "settlements_total": str(_q2(cons_settlements)),
            "other": _flat_lines(other_lines),
            "other_total": str(_q2(cons_other)),
        },
        "properties": property_rows,
    }
