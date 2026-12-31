"""Deterministic Anomaly & Alert Radar for Morning Briefing (OH-9 / OH-12 / OH-15).

Pure-Python, `Decimal`-safe detectors running strictly over existing USALI
engines for `(property_id, as_of_date)`:
1. 30-day rolling KPI statistical outliers & WoW swings (`performance.trends`).
2. PMS-vs-computed reconciliation discrepancies (`performance.reconciliation`).
3. Labor overtime, unpriced hours & ADR-006 suppression (`reporting._labor_sections`).
4. Forward CRM group demand surges (`crm_pull.latest_demand`, e.g., Delphi blocks).
5. DSCR & lender covenant proximity (`bridge.compute_gop_bridge`).
6. Accounting & close hygiene (`packet._assemble_open_items` + AR/AP overdue aging).
7. CPA Reconciliation Pack variance & stale deposits (`reconciliation_pack`).

Design invariants:
- ADR-006: Never reads `Employee.full_name`, `AssignmentRate`,
  `EmployeePayrollProfile`, or `PayRunLine`. Any suppressed department wage stays
  withheld and sets `disclosure_redacted = True` with an explicit note.
- ADR-010: Domain-empty / unconfigured surfaces degrade cleanly without
  fabricating zeros.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Literal

from sqlalchemy.orm import Session

from usali import arap, bridge, crm_pull, inventory, packet, performance, reconciliation_pack, reporting
from usali.locale_fmt import fmt_money as _locale_fmt_money
from usali.models import Property, PropertyStatConfig

_ZERO = Decimal("0")
_Q1 = Decimal("0.1")
_Q2 = Decimal("0.01")

AlertSeverity = Literal["critical", "warning", "info", "positive"]
HighlightTone = Literal["positive", "neutral", "warning", "critical"]

_SEVERITY_ORDER: dict[str, int] = {
    "critical": 0,
    "warning": 1,
    "info": 2,
    "positive": 3,
}


@dataclass(frozen=True)
class AnomalyAlert:
    """One deterministic owner-actionable alert for the Morning Briefing Radar."""

    id: str
    severity: AlertSeverity
    category: str
    title: str
    detail: str
    metric_label: str | None
    deep_link: str
    ask_prompt: str

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "severity": self.severity,
            "category": self.category,
            "title": self.title,
            "detail": self.detail,
            "metric_label": self.metric_label,
            "deep_link": self.deep_link,
            "ask_prompt": self.ask_prompt,
        }


@dataclass(frozen=True)
class BriefingHighlight:
    """One headline KPI tile for the Morning Briefing header strip."""

    label: str
    value: str
    tone: HighlightTone = "neutral"
    sublabel: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "label": self.label,
            "value": self.value,
            "tone": self.tone,
            "sublabel": self.sublabel,
        }


@dataclass(frozen=True)
class AnomalyRadarResult:
    """Complete deterministic Morning Briefing radar output."""

    property_id: str
    property_name: str
    as_of_date: date
    window_start: date
    window_end: date
    alerts: list[AnomalyAlert]
    highlights: list[BriefingHighlight]
    disclosure_redacted: bool
    disclosure_notes: list[str]
    facts: dict[str, object]


def _q1(val: Decimal) -> Decimal:
    return val.quantize(_Q1, rounding=ROUND_HALF_UP)


def _q2(val: Decimal) -> Decimal:
    return val.quantize(_Q2, rounding=ROUND_HALF_UP)


def _fmt_money(
    val: Decimal,
    *,
    decimals: int = 2,
    currency: str = "USD",
    locale: str = "en-US",
) -> str:
    return _locale_fmt_money(val, currency=currency, locale=locale, decimals=decimals)


def _fmt_pct(val: Decimal, *, signed: bool = False) -> str:
    rounded = _q1(val)
    if signed and rounded > _ZERO:
        return f"+{rounded}%"
    return f"{rounded}%"


def _fmt_ratio_pct(ratio: Decimal) -> str:
    return f"{_q1(ratio * Decimal('100'))}%"


def _fmt_kpi_value(
    metric: str,
    val: Decimal,
    *,
    currency: str = "USD",
    locale: str = "en-US",
) -> str:
    if metric == "occupancy":
        return _fmt_ratio_pct(val)
    return _fmt_money(val, currency=currency, locale=locale)


def _metric_display_name(metric: str) -> str:
    return {
        "occupancy": "Occupancy",
        "adr": "ADR",
        "revpar": "RevPAR",
        "trevpar": "TRevPAR",
        "room_revenue": "Room Revenue",
        "rooms_available": "Rooms Available",
    }.get(metric, metric.replace("_", " ").title())


def _safe_sos_revenue(
    session: Session, property_id: str, start: date, end: date
) -> tuple[Decimal | None, str]:
    """Read MTD operating revenue via journal first, falling back to facts."""
    try:
        sos = reporting.summary_operating_statement_from_journal(
            session, property_id=property_id, date_from=start, date_to=end
        )
        return sos.total_operating_revenue, "journal"
    except reporting.NoFactsError:
        pass
    try:
        sos = reporting.summary_operating_statement(
            session, property_id=property_id, date_from=start, date_to=end
        )
        return sos.total_operating_revenue, "facts"
    except reporting.NoFactsError:
        return None, "none"


def build_anomaly_radar(
    session: Session,
    property_id: str,
    as_of_date: date,
    *,
    scope_properties: list[str] | None = None,
) -> AnomalyRadarResult:
    """Run all 6 deterministic anomaly detectors for `(property_id, as_of_date)`."""
    if scope_properties is not None and property_id not in scope_properties:
        raise PermissionError(f"property {property_id!r} is out of scope")

    prop = session.get(Property, property_id)
    if prop is None:
        raise LookupError(f"property {property_id!r} not found")

    month_start = as_of_date.replace(day=1)
    stat_cfg = session.get(PropertyStatConfig, property_id)
    basis = stat_cfg.adr_room_basis if stat_cfg is not None else "as_reported"

    alerts: list[AnomalyAlert] = []
    disclosure_redacted = False
    disclosure_notes: list[str] = []

    def _add_disclosure_note(note: str) -> None:
        nonlocal disclosure_redacted
        disclosure_redacted = True
        if note not in disclosure_notes:
            disclosure_notes.append(note)

    prop_currency = prop.currency or "USD"
    prop_locale = prop.locale or "en-US"
    facts: dict[str, object] = {
        "property_id": property_id,
        "property_name": prop.name,
        "currency": prop_currency,
        "locale": prop_locale,
        "as_of_date": as_of_date.isoformat(),
        "window_start": month_start.isoformat(),
        "window_end": as_of_date.isoformat(),
    }

    # --- Base MTD metrics, SOS revenue & profitability ---
    sos_revenue, sos_basis = _safe_sos_revenue(session, property_id, month_start, as_of_date)
    mtd_metrics: performance.CoreMetrics | None = None
    mtd_prof: performance.OperatingProfitability | None = None
    try:
        mtd_metrics = performance.core_metrics(
            session, property_id, month_start, as_of_date, basis=basis
        )
        mtd_prof = performance.operating_profitability(
            session, property_id, month_start, as_of_date, metrics=mtd_metrics
        )
    except (
        inventory.InventoryNotConfigured,
        inventory.InventoryInconsistent,
        performance.AdrBasisUnavailable,
        performance.SegmentInconsistent,
    ):
        mtd_metrics = None
        mtd_prof = None

    if mtd_prof is not None and mtd_prof.gop_suppressed:
        _add_disclosure_note(
            "GOP and labor-inclusive profitability are withheld under ADR-006 because "
            "at least one day in the window has fewer than two priced employees."
        )

    mtd_rev_value: Decimal | None = sos_revenue
    if mtd_rev_value is None and mtd_metrics is not None and mtd_metrics.total_revenue > _ZERO:
        mtd_rev_value = mtd_metrics.total_revenue

    facts["mtd"] = {
        "sos_basis": sos_basis,
        "operating_revenue": str(_q2(mtd_rev_value)) if mtd_rev_value is not None else None,
        "rooms_available": str(mtd_metrics.rooms_available) if mtd_metrics else None,
        "rooms_sold": str(mtd_metrics.rooms_sold) if mtd_metrics else None,
        "occupancy": (
            str(mtd_metrics.occupancy)
            if mtd_metrics and mtd_metrics.occupancy is not None
            else None
        ),
        "adr": str(_q2(mtd_metrics.adr)) if mtd_metrics and mtd_metrics.adr is not None else None,
        "revpar": (
            str(_q2(mtd_metrics.revpar))
            if mtd_metrics and mtd_metrics.revpar is not None
            else None
        ),
        "trevpar": (
            str(_q2(mtd_metrics.trevpar))
            if mtd_metrics and mtd_metrics.trevpar is not None
            else None
        ),
        "gop": str(_q2(mtd_prof.gop)) if mtd_prof and mtd_prof.gop is not None else None,
        "gop_margin": (
            str(mtd_prof.gop_margin)
            if mtd_prof and mtd_prof.gop_margin is not None
            else None
        ),
        "goppar": (
            str(_q2(mtd_prof.goppar))
            if mtd_prof and mtd_prof.goppar is not None
            else None
        ),
        "gop_suppressed": mtd_prof.gop_suppressed if mtd_prof else False,
    }

    # =========================================================================
    # DETECTOR 1: 30-day rolling KPI statistical outliers & WoW swings
    # =========================================================================
    trend_data: performance.Trends | None = None
    try:
        trend_data = performance.trends(session, property_id, as_of_date, basis=basis)
    except (
        inventory.InventoryNotConfigured,
        inventory.InventoryInconsistent,
        performance.AdrBasisUnavailable,
        performance.SegmentInconsistent,
    ):
        trend_data = None

    if trend_data is not None:
        kpi_candidates: list[tuple[Decimal, AnomalyAlert]] = []
        trend_facts: dict[str, object] = {}
        for metric in ("revpar", "occupancy", "adr", "trevpar"):
            r30 = trend_data.rolling_30[metric]
            wow = trend_data.wow[metric]
            dow = trend_data.dow[metric]
            label = _metric_display_name(metric)

            z_score: Decimal | None = None
            if (
                dow.current is not None
                and r30.avg is not None
                and r30.stdev is not None
                and r30.stdev > _ZERO
                and r30.n >= 5
            ):
                z_score = _q2((dow.current - r30.avg) / r30.stdev)

            trend_facts[metric] = {
                "day_current": str(dow.current) if dow.current is not None else None,
                "rolling_30_avg": str(r30.avg) if r30.avg is not None else None,
                "rolling_30_stdev": str(r30.stdev) if r30.stdev is not None else None,
                "rolling_30_n": r30.n,
                "z_score": str(z_score) if z_score is not None else None,
                "wow_current": str(wow.current) if wow.current is not None else None,
                "wow_prior": str(wow.prior) if wow.prior is not None else None,
                "wow_delta_pct": str(wow.delta_pct) if wow.delta_pct is not None else None,
            }

            if (
                z_score is not None
                and abs(z_score) >= Decimal("1.5")
                and dow.current is not None
                and r30.avg is not None
            ):
                direction = "above" if z_score > _ZERO else "below"
                if z_score <= Decimal("-2.5"):
                    sev: AlertSeverity = "critical"
                elif z_score < _ZERO:
                    sev = "warning"
                else:
                    sev = "positive"
                cur_fmt = _fmt_kpi_value(metric, dow.current, currency=prop_currency, locale=prop_locale)
                avg_fmt = _fmt_kpi_value(metric, r30.avg, currency=prop_currency, locale=prop_locale)
                kpi_candidates.append(
                    (
                        abs(z_score),
                        AnomalyAlert(
                            id=f"kpi-outlier-{metric}-{as_of_date.isoformat()}",
                            severity=sev,
                            category="Revenue & KPIs",
                            title=f"{label} Outlier ({direction.title()} 30-Day Norm)",
                            detail=(
                                f"{label} landed at {cur_fmt} on {as_of_date.isoformat()} vs. "
                                f"30-day rolling average {avg_fmt} across {r30.n} complete days."
                            ),
                            metric_label=cur_fmt,
                            deep_link="/performance",
                            ask_prompt=f"Why did {label} move to {cur_fmt} compared to our 30-day average?",
                        ),
                    )
                )
            elif (
                wow.delta_pct is not None
                and abs(wow.delta_pct) >= Decimal("10")
                and wow.current is not None
                and wow.prior is not None
            ):
                sev_w: AlertSeverity = "positive" if wow.delta_pct > _ZERO else "warning"
                cur_fmt = _fmt_kpi_value(metric, wow.current, currency=prop_currency, locale=prop_locale)
                prior_fmt = _fmt_kpi_value(metric, wow.prior, currency=prop_currency, locale=prop_locale)
                delta_fmt = _fmt_pct(wow.delta_pct, signed=True)
                kpi_candidates.append(
                    (
                        abs(wow.delta_pct) / Decimal("10"),
                        AnomalyAlert(
                            id=f"kpi-wow-{metric}-{as_of_date.isoformat()}",
                            severity=sev_w,
                            category="Revenue & KPIs",
                            title=f"{label} {delta_fmt} Week-over-Week",
                            detail=(
                                f"7-day {label} averaged {cur_fmt} vs. {prior_fmt} in the prior "
                                f"7-day window ({delta_fmt} WoW)."
                            ),
                            metric_label=f"{delta_fmt} WoW",
                            deep_link="/performance",
                            ask_prompt=f"Break down our {label} week-over-week trend and revenue drivers.",
                        ),
                    )
                )

        facts["trends"] = trend_facts
        kpi_candidates.sort(key=lambda item: item[0], reverse=True)
        for _score, alert in kpi_candidates[:2]:
            alerts.append(alert)

    # =========================================================================
    # DETECTOR 2: PMS-vs-computed reconciliation breaks
    # =========================================================================
    if mtd_metrics is not None:
        recon = performance.reconciliation(
            session, property_id, month_start, as_of_date, mtd_metrics
        )
        recon_breaks: list[dict[str, object]] = []
        for metric_name, line in recon.items():
            if line.agrees is False and line.computed is not None and line.ingested is not None:
                diff = line.computed - line.ingested
                recon_breaks.append(
                    {
                        "metric": metric_name,
                        "computed": str(line.computed),
                        "ingested": str(line.ingested),
                        "difference": str(diff),
                    }
                )
                label = _metric_display_name(metric_name)
                if metric_name == "occupancy":
                    comp_s = _fmt_ratio_pct(line.computed)
                    ing_s = _fmt_ratio_pct(line.ingested)
                    sev_r: AlertSeverity = "warning"
                elif metric_name == "rooms_available":
                    comp_s = str(int(line.computed))
                    ing_s = str(int(line.ingested))
                    sev_r = "warning"
                else:
                    comp_s = _fmt_money(line.computed, currency=prop_currency, locale=prop_locale)
                    ing_s = _fmt_money(line.ingested, currency=prop_currency, locale=prop_locale)
                    sev_r = (
                        "critical"
                        if metric_name == "room_revenue" and abs(diff) >= Decimal("100")
                        else "warning"
                    )
                alerts.append(
                    AnomalyAlert(
                        id=f"recon-break-{metric_name}-{as_of_date.isoformat()}",
                        severity=sev_r,
                        category="Reconciliation",
                        title=f"PMS Reconciliation Break: {label}",
                        detail=(
                            f"Computed {label} ({comp_s}) disagrees with PMS-reported {label} "
                            f"({ing_s}) over {month_start.isoformat()} to {as_of_date.isoformat()}."
                        ),
                        metric_label=f"{comp_s} vs {ing_s}",
                        deep_link="/performance",
                        ask_prompt=f"Explain the {label} reconciliation gap between computed and PMS figures.",
                    )
                )
        facts["reconciliation_breaks"] = recon_breaks

    # =========================================================================
    # DETECTOR 3: Labor overtime, unpriced hours & ADR-006 suppression
    # =========================================================================
    labor_lines, labor_cost, labor_hours, labor_ot, labor_fte, suppressed_depts, unpriced_hours = (
        reporting._labor_sections(session, property_id, month_start, as_of_date)
    )
    suppressed_dept_names = [ln.department for ln in labor_lines if ln.est_cost is None]
    if suppressed_depts > 0:
        dept_list = (
            ", ".join(suppressed_dept_names)
            if suppressed_dept_names
            else f"{suppressed_depts} department(s)"
        )
        _add_disclosure_note(
            f"Labor wage dollars for {dept_list} are withheld under ADR-006 "
            "(fewer than 2 priced employees on at least one business day) to protect "
            "individual pay rates; operational hours remain visible."
        )

    ot_share_pct = (
        _q1((labor_ot / labor_hours) * Decimal("100")) if labor_hours > _ZERO else None
    )
    facts["labor"] = {
        "total_hours": str(_q2(labor_hours)),
        "overtime_hours": str(_q2(labor_ot)),
        "overtime_share_pct": str(ot_share_pct) if ot_share_pct is not None else None,
        "fte": str(labor_fte) if labor_fte is not None else None,
        "disclosed_est_cost": str(_q2(labor_cost)) if labor_cost > _ZERO else None,
        "suppressed_departments_count": suppressed_depts,
        "suppressed_department_names": suppressed_dept_names,
        "unpriced_hours": str(_q2(unpriced_hours)),
        "departments": [
            {
                "department": ln.department,
                "hours": str(_q2(ln.hours)),
                "ot_hours": str(_q2(ln.ot_hours)),
                "est_cost": str(_q2(ln.est_cost)) if ln.est_cost is not None else None,
                "suppressed": ln.est_cost is None,
            }
            for ln in labor_lines
        ],
    }

    if labor_ot > _ZERO and (
        (ot_share_pct is not None and ot_share_pct >= Decimal("8.0"))
        or labor_ot >= Decimal("20")
    ):
        top_ot_depts = sorted(
            [ln for ln in labor_lines if ln.ot_hours > _ZERO],
            key=lambda ln: ln.ot_hours,
            reverse=True,
        )[:2]
        dept_note = (
            " Leading departments: "
            + ", ".join(f"{ln.department} ({_q1(ln.ot_hours)} hrs)" for ln in top_ot_depts)
            + "."
            if top_ot_depts
            else ""
        )
        ot_pct_str = f"{ot_share_pct}%" if ot_share_pct is not None else ""
        alerts.append(
            AnomalyAlert(
                id=f"labor-overtime-{as_of_date.isoformat()}",
                severity="warning",
                category="Labor & Staffing",
                title=f"Elevated Overtime ({_q1(labor_ot)} hrs MTD)",
                detail=(
                    f"Overtime reached {_q1(labor_ot)} hours ({ot_pct_str} of "
                    f"{_q1(labor_hours)} total hours) month-to-date.{dept_note}"
                ),
                metric_label=ot_pct_str or f"{_q1(labor_ot)} hrs OT",
                deep_link="/timecards",
                ask_prompt="Which departments are driving overtime this month and how do hours compare to budget?",
            )
        )

    if unpriced_hours > _ZERO:
        alerts.append(
            AnomalyAlert(
                id=f"labor-unpriced-{as_of_date.isoformat()}",
                severity="warning",
                category="Labor & Staffing",
                title=f"{_q1(unpriced_hours)} Unpriced Labor Hours",
                detail=(
                    f"{_q1(unpriced_hours)} approved labor hours have no pay rate on file, "
                    "causing estimated payroll expense to understate actual exposure."
                ),
                metric_label=f"{_q1(unpriced_hours)} hrs",
                deep_link="/employees",
                ask_prompt="Summarize our MTD labor hours, overtime, and unpriced hours.",
            )
        )

    # =========================================================================
    # DETECTOR 4: Forward CRM group demand surges (14-day lookahead)
    # =========================================================================
    horizon_end = as_of_date + timedelta(days=14)
    demand_days = crm_pull.latest_demand(session, property_id, as_of_date, horizon_end)
    trailing_daily_sold: Decimal | None = None
    if mtd_metrics is not None and mtd_metrics.rooms_sold > _ZERO:
        complete_cnt = len(performance.complete_days(session, property_id, month_start, as_of_date))
        if complete_cnt > 0:
            trailing_daily_sold = _q1(mtd_metrics.rooms_sold / Decimal(complete_cnt))

    surge_days: list[crm_pull.DemandDayRead] = []
    for day in demand_days:
        is_group_surge = day.group_rooms is not None and day.group_rooms >= 20
        is_occ_surge = (
            day.rooms_on_books is not None
            and trailing_daily_sold is not None
            and trailing_daily_sold > _ZERO
            and Decimal(day.rooms_on_books) >= trailing_daily_sold * Decimal("1.25")
        )
        if is_group_surge or is_occ_surge:
            surge_days.append(day)

    facts["forward_crm_demand"] = {
        "horizon_start": as_of_date.isoformat(),
        "horizon_end": horizon_end.isoformat(),
        "days_with_demand": len(demand_days),
        "surge_day_count": len(surge_days),
        "trailing_daily_rooms_sold": (
            str(trailing_daily_sold) if trailing_daily_sold is not None else None
        ),
        "days": [
            {
                "stay_date": d.stay_date.isoformat(),
                "rooms_on_books": d.rooms_on_books,
                "group_rooms": d.group_rooms,
                "event_covers": d.event_covers,
                "labels": d.labels,
                "provider": d.provider,
            }
            for d in demand_days[:14]
        ],
    }

    if surge_days:
        peak = max(
            surge_days,
            key=lambda d: (d.group_rooms or 0, d.rooms_on_books or 0, d.event_covers or 0),
        )
        parts: list[str] = []
        if peak.group_rooms is not None and peak.group_rooms > 0:
            parts.append(f"{peak.group_rooms} group rooms blocked")
        if peak.rooms_on_books is not None:
            parts.append(f"{peak.rooms_on_books} rooms on the books")
        if peak.event_covers is not None and peak.event_covers > 0:
            parts.append(f"{peak.event_covers} event covers")
        label_suffix = f" ({peak.labels})" if peak.labels else ""
        sev_crm: AlertSeverity = (
            "warning"
            if (peak.group_rooms or 0) >= 40 or (peak.event_covers or 0) >= 100
            else "info"
        )
        metric_val = (
            f"{peak.group_rooms} grp rms"
            if peak.group_rooms is not None and peak.group_rooms > 0
            else f"{peak.rooms_on_books or 0} OTB"
        )
        alerts.append(
            AnomalyAlert(
                id=f"crm-demand-surge-{peak.stay_date.isoformat()}",
                severity=sev_crm,
                category="Group Demand",
                title=f"Forward Demand Surge on {peak.stay_date.isoformat()}",
                detail=(
                    f"{peak.provider.title()} shows {', '.join(parts)} on "
                    f"{peak.stay_date.isoformat()}{label_suffix}; {len(surge_days)} elevated "
                    "day(s) in the next 14 days."
                ),
                metric_label=metric_val,
                deep_link="/schedule",
                ask_prompt="What group blocks and event demand are coming up over the next two weeks?",
            )
        )

    # =========================================================================
    # DETECTOR 5: DSCR & lender covenant proximity
    # =========================================================================
    bridge_dscr: Decimal | None = None
    bridge_cov: Decimal | None = None
    bridge_status: str = "unavailable"
    try:
        bridge_res = bridge.compute_gop_bridge(
            session,
            property_id=property_id,
            from_date=month_start,
            to_date=as_of_date,
        )
        if bridge_res.get("gop_suppressed"):
            _add_disclosure_note(
                "GOP-to-Net-Income bridge and DSCR are withheld under ADR-006 because "
                "posted labor includes a single-employee day."
            )
        summary_raw = bridge_res.get("summary")
        if isinstance(summary_raw, dict):
            facts["bridge_summary"] = summary_raw
            dscr_raw = summary_raw.get("dscr")
            cov_raw = summary_raw.get("min_dscr_covenant")
            bridge_status = str(summary_raw.get("covenant_status") or "unavailable")
            if isinstance(dscr_raw, str):
                bridge_dscr = Decimal(dscr_raw)
            if isinstance(cov_raw, str):
                bridge_cov = Decimal(cov_raw)

            if bridge_dscr is not None and bridge_cov is not None:
                dscr_2 = _q2(bridge_dscr)
                cov_2 = _q2(bridge_cov)
                headroom = _q2(bridge_dscr - bridge_cov)
                facts["bridge_headroom"] = str(headroom)
                if bridge_status == "breach" or bridge_dscr < bridge_cov:
                    alerts.append(
                        AnomalyAlert(
                            id=f"dscr-breach-{as_of_date.isoformat()}",
                            severity="critical",
                            category="Debt & Covenants",
                            title=f"DSCR Covenant Breach ({dscr_2}x vs {cov_2}x Floor)",
                            detail=(
                                f"MTD DSCR is {dscr_2}x, below the lender minimum covenant of "
                                f"{cov_2}x (shortfall of {abs(headroom)}x)."
                            ),
                            metric_label=f"{dscr_2}x DSCR",
                            deep_link="/bridge",
                            ask_prompt="Walk me through our GOP-to-Net-Income bridge and why DSCR is below covenant.",
                        )
                    )
                elif headroom <= Decimal("0.15"):
                    alerts.append(
                        AnomalyAlert(
                            id=f"dscr-watch-{as_of_date.isoformat()}",
                            severity="warning",
                            category="Debt & Covenants",
                            title=f"DSCR Covenant Watch ({dscr_2}x vs {cov_2}x Floor)",
                            detail=(
                                f"MTD DSCR of {dscr_2}x sits within {headroom}x of the "
                                f"{cov_2}x lender covenant floor."
                            ),
                            metric_label=f"+{headroom}x cushion",
                            deep_link="/bridge",
                            ask_prompt="How close is our DSCR to the lender covenant floor and what are our debt service obligations?",
                        )
                    )
                else:
                    alerts.append(
                        AnomalyAlert(
                            id=f"dscr-healthy-{as_of_date.isoformat()}",
                            severity="positive",
                            category="Debt & Covenants",
                            title=f"Healthy DSCR Coverage ({dscr_2}x)",
                            detail=(
                                f"MTD DSCR of {dscr_2}x maintains a +{headroom}x cushion above "
                                f"the {cov_2}x lender covenant floor."
                            ),
                            metric_label=f"{dscr_2}x DSCR",
                            deep_link="/bridge",
                            ask_prompt="Summarize our MTD GOP-to-Net-Income waterfall and DSCR coverage.",
                        )
                    )
    except (LookupError, bridge.BridgeValidationError):
        pass

    # =========================================================================
    # DETECTOR 6: Accounting & close hygiene (open items, bank, AR/AP aging)
    # =========================================================================
    open_items = packet._assemble_open_items(
        session, property_id=property_id, from_date=month_start, to_date=as_of_date
    )
    items_by_name: dict[str, int] = {}
    raw_items = open_items.get("items")
    if isinstance(raw_items, list):
        for entry in raw_items:
            if isinstance(entry, dict):
                item_label = str(entry.get("item") or "")
                cnt_val = entry.get("count")
                if isinstance(cnt_val, int):
                    items_by_name[item_label] = cnt_val

    unreviewed_reports = items_by_name.get("Unreviewed night-audit reports", 0)
    flagged_reports = items_by_name.get("Flagged night-audit reports", 0)
    unmatched_bank = items_by_name.get("Unmatched bank transactions", 0)
    draft_bills = items_by_name.get("Draft vendor bills awaiting approval", 0)
    unmapped_exceptions = items_by_name.get("Unmapped PMS transaction exceptions", 0)

    ar_aging = arap.ar_aging_report(session, property_id=property_id, as_of=as_of_date)
    ap_aging = arap.ap_aging_report(session, property_id=property_id, as_of=as_of_date)

    def _sum_overdue(report: dict[str, object]) -> Decimal:
        totals = report.get("totals")
        if not isinstance(totals, dict):
            return _ZERO
        overdue = _ZERO
        for bucket in ("1_30", "31_60", "61_90", "90_plus"):
            raw = totals.get(bucket)
            if isinstance(raw, str):
                overdue += Decimal(raw)
        return _q2(overdue)

    ar_overdue = _sum_overdue(ar_aging)
    ap_overdue = _sum_overdue(ap_aging)

    facts["close_hygiene"] = {
        "total_open_items": open_items.get("total_open", 0),
        "unreviewed_night_audits": unreviewed_reports,
        "flagged_night_audits": flagged_reports,
        "unmatched_bank_txns": unmatched_bank,
        "draft_ap_bills": draft_bills,
        "unmapped_pms_exceptions": unmapped_exceptions,
        "ar_overdue_total": str(ar_overdue),
        "ap_overdue_total": str(ap_overdue),
    }

    if unmapped_exceptions > 0:
        alerts.append(
            AnomalyAlert(
                id=f"hygiene-unmapped-{as_of_date.isoformat()}",
                severity="critical" if unmapped_exceptions >= 5 else "warning",
                category="Close Hygiene",
                title=f"{unmapped_exceptions} Unmapped PMS Transaction(s)",
                detail=(
                    f"{unmapped_exceptions} staged PMS transaction(s) failed USALI mapping "
                    "this month and need mapping rules before close."
                ),
                metric_label=f"{unmapped_exceptions} unmapped",
                deep_link="/coverage",
                ask_prompt="What accounting close items or mapping exceptions need attention right now?",
            )
        )

    if flagged_reports > 0 or unreviewed_reports > 0:
        sev_rep: AlertSeverity = "critical" if flagged_reports > 0 else "warning"
        title_rep = (
            f"{flagged_reports} Flagged Night-Audit Report(s)"
            if flagged_reports > 0
            else f"{unreviewed_reports} Unreviewed Night-Audit Report(s)"
        )
        alerts.append(
            AnomalyAlert(
                id=f"hygiene-daily-reports-{as_of_date.isoformat()}",
                severity=sev_rep,
                category="Close Hygiene",
                title=title_rep,
                detail=(
                    f"Month-to-date daily reports include {flagged_reports} flagged and "
                    f"{unreviewed_reports} unreviewed night-audit packet(s)."
                ),
                metric_label=f"{flagged_reports + unreviewed_reports} pending",
                deep_link="/daily-reports",
                ask_prompt="Summarize our open daily reports and close hygiene items.",
            )
        )

    if unmatched_bank > 0:
        alerts.append(
            AnomalyAlert(
                id=f"hygiene-bank-{as_of_date.isoformat()}",
                severity="warning",
                category="Close Hygiene",
                title=f"{unmatched_bank} Unmatched Bank Transaction(s)",
                detail=(
                    f"{unmatched_bank} bank feed transaction(s) remain unmatched to GL "
                    "entries in the current month."
                ),
                metric_label=f"{unmatched_bank} unmatched",
                deep_link="/bank",
                ask_prompt="How many bank transactions are unmatched and what else is open for close?",
            )
        )

    if ar_overdue > _ZERO or ap_overdue > _ZERO or draft_bills > 0:
        parts_ap: list[str] = []
        if ar_overdue > _ZERO:
            parts_ap.append(f"{_fmt_money(ar_overdue, currency=prop_currency, locale=prop_locale)} overdue AR")
        if ap_overdue > _ZERO:
            parts_ap.append(f"{_fmt_money(ap_overdue, currency=prop_currency, locale=prop_locale)} overdue AP")
        if draft_bills > 0:
            parts_ap.append(f"{draft_bills} draft vendor bill(s) awaiting approval")
        alerts.append(
            AnomalyAlert(
                id=f"hygiene-arap-{as_of_date.isoformat()}",
                severity="warning",
                category="Close Hygiene",
                title="Receivables / Payables Follow-Up",
                detail=f"Open AR/AP items as of {as_of_date.isoformat()}: {', '.join(parts_ap)}.",
                metric_label=(
                    _fmt_money(ar_overdue + ap_overdue, currency=prop_currency, locale=prop_locale)
                    if (ar_overdue + ap_overdue) > _ZERO
                    else f"{draft_bills} draft"
                ),
                deep_link="/arap",
                ask_prompt="Summarize overdue receivables, payables, and draft bills awaiting approval.",
            )
        )

    # =========================================================================
    # DETECTOR 7: CPA Reconciliation Pack (AR vs GL 1200 variance & stale deposits)
    # =========================================================================
    ar_rf = reconciliation_pack.build_ar_rollforward(
        session, property_id=property_id, from_date=month_start, to_date=as_of_date
    )
    uncleared_res = reconciliation_pack.build_uncleared_deposits(
        session, property_id=property_id, to_date=as_of_date, stale_days=5
    )

    ar_rf_totals = ar_rf.get("totals")
    subledger_closing = (
        Decimal(str(ar_rf_totals.get("closing_balance", "0.00")))
        if isinstance(ar_rf_totals, dict)
        else _ZERO
    )
    gl_ar_code = ar_rf.get("gl_ar_account_code")
    gl_ar_raw = ar_rf.get("gl_ar_closing_balance")
    gl_ar_closing = Decimal(str(gl_ar_raw)) if isinstance(gl_ar_raw, str) else None
    ar_var_raw = ar_rf.get("ar_control_variance")
    ar_control_var = Decimal(str(ar_var_raw)) if isinstance(ar_var_raw, str) else None
    abs_ar_var = abs(ar_control_var) if ar_control_var is not None else None

    stale_cnt_raw = uncleared_res.get("stale_count")
    stale_count = stale_cnt_raw if isinstance(stale_cnt_raw, int) else 0
    stale_total = Decimal(str(uncleared_res.get("stale_total") or "0.00"))
    cash_pending_total = Decimal(str(uncleared_res.get("cash_pending_total") or "0.00"))
    card_ota_timing_total = Decimal(str(uncleared_res.get("card_ota_timing_total") or "0.00"))
    unclassified_bank_total = Decimal(str(uncleared_res.get("unclassified_bank_total") or "0.00"))
    uncl_items_raw = uncleared_res.get("items")
    max_days_outstanding = 0
    if isinstance(uncl_items_raw, list):
        for item_obj in uncl_items_raw:
            if isinstance(item_obj, dict) and item_obj.get("is_stale") is True:
                d_val = item_obj.get("days_outstanding")
                if isinstance(d_val, int) and d_val > max_days_outstanding:
                    max_days_outstanding = d_val

    facts["reconciliation_pack"] = {
        "gl_ar_account_code": gl_ar_code,
        "subledger_closing_total": str(_q2(subledger_closing)),
        "gl_ar_closing_balance": str(_q2(gl_ar_closing)) if gl_ar_closing is not None else None,
        "ar_control_variance": str(_q2(ar_control_var)) if ar_control_var is not None else None,
        "abs_ar_control_variance": str(_q2(abs_ar_var)) if abs_ar_var is not None else None,
        "stale_count": stale_count,
        "stale_total": str(_q2(stale_total)),
        "cash_pending_total": str(_q2(cash_pending_total)),
        "card_ota_timing_total": str(_q2(card_ota_timing_total)),
        "unclassified_bank_total": str(_q2(unclassified_bank_total)),
        "max_days_outstanding": max_days_outstanding,
        "stale_days_threshold": 5,
    }

    if (
        gl_ar_closing is not None
        and ar_control_var is not None
        and abs_ar_var is not None
        and (subledger_closing != _ZERO or gl_ar_closing != _ZERO)
        and abs_ar_var > Decimal("0.01")
    ):
        sev_ar: AlertSeverity = "critical" if abs_ar_var >= Decimal("1000") else "warning"
        acct_lbl = f" ({gl_ar_code})" if isinstance(gl_ar_code, str) and gl_ar_code else ""
        sub_s = _fmt_money(subledger_closing, currency=prop_currency, locale=prop_locale)
        gl_s = _fmt_money(gl_ar_closing, currency=prop_currency, locale=prop_locale)
        var_s = _fmt_money(abs_ar_var, currency=prop_currency, locale=prop_locale)
        alerts.append(
            AnomalyAlert(
                id=f"recon-ar-control-variance-{as_of_date.isoformat()}",
                severity=sev_ar,
                category="Reconciliation",
                title=f"AR Sub-Ledger vs. GL Control Variance ({var_s})",
                detail=(
                    f"AR sub-ledger closing balance ({sub_s}) diverges from GL AR control"
                    f"{acct_lbl} ({gl_s}) by {var_s} as of {as_of_date.isoformat()}."
                ),
                metric_label=f"{var_s} variance",
                deep_link="/reports",
                ask_prompt=(
                    "Why does our AR sub-ledger closing balance disagree with the GL AR control "
                    "account and what reconciliation items need attention?"
                ),
            )
        )

    if stale_count > 0:
        sev_stale: AlertSeverity = (
            "critical"
            if (max_days_outstanding > 15 or stale_total >= Decimal("5000"))
            else "warning"
        )
        stale_s = _fmt_money(stale_total, currency=prop_currency, locale=prop_locale)
        breakdown_bits: list[str] = []
        if cash_pending_total > _ZERO:
            cash_s = _fmt_money(cash_pending_total, currency=prop_currency, locale=prop_locale)
            breakdown_bits.append(f"{cash_s} cash pending deposit")
        if card_ota_timing_total > _ZERO:
            card_s = _fmt_money(card_ota_timing_total, currency=prop_currency, locale=prop_locale)
            breakdown_bits.append(f"{card_s} card/OTA settlement timing")
        if unclassified_bank_total > _ZERO:
            uncl_s = _fmt_money(unclassified_bank_total, currency=prop_currency, locale=prop_locale)
            breakdown_bits.append(f"{uncl_s} unclassified bank deposit")
        breakdown_clause = (
            f" Total uncleared breakdown: {', '.join(breakdown_bits)}."
            if breakdown_bits
            else ""
        )
        alerts.append(
            AnomalyAlert(
                id=f"recon-stale-deposits-{as_of_date.isoformat()}",
                severity=sev_stale,
                category="Reconciliation",
                title=f"{stale_count} Stale Uncleared Deposit(s) ({stale_s})",
                detail=(
                    f"{stale_count} deposit(s) totaling {stale_s} remain uncleared past the "
                    f"5-day threshold (oldest {max_days_outstanding} days) as of "
                    f"{as_of_date.isoformat()}.{breakdown_clause}"
                ),
                metric_label=f"{stale_s} stale",
                deep_link="/reports",
                ask_prompt=(
                    "Break down our stale uncleared deposits and bank reconciliation timing "
                    "between cash pending deposit and card or OTA settlements."
                ),
            )
        )

    alerts.sort(key=lambda a: (_SEVERITY_ORDER.get(a.severity, 9), a.id))

    # =========================================================================
    # BUILD 3-4 CRISP BRIEFING HIGHLIGHTS
    # =========================================================================
    highlights: list[BriefingHighlight] = []
    window_label = f"{month_start.strftime('%b %d')}–{as_of_date.strftime('%b %d')}"

    if mtd_rev_value is not None:
        highlights.append(
            BriefingHighlight(
                label="MTD Revenue",
                value=_fmt_money(mtd_rev_value, decimals=0, currency=prop_currency, locale=prop_locale),
                tone="neutral",
                sublabel=window_label,
            )
        )

    if mtd_metrics is not None and mtd_metrics.occupancy is not None:
        occ_wow = trend_data.wow["occupancy"].delta_pct if trend_data is not None else None
        occ_sub = (
            f"{_fmt_pct(occ_wow, signed=True)} WoW"
            if occ_wow is not None
            else f"{int(mtd_metrics.rooms_sold)} / {int(mtd_metrics.rooms_available)} rms"
        )
        occ_tone: HighlightTone = (
            "positive"
            if occ_wow is not None and occ_wow >= Decimal("2")
            else ("warning" if occ_wow is not None and occ_wow <= Decimal("-5") else "neutral")
        )
        highlights.append(
            BriefingHighlight(
                label="Occupancy",
                value=_fmt_ratio_pct(mtd_metrics.occupancy),
                tone=occ_tone,
                sublabel=occ_sub,
            )
        )

    if mtd_metrics is not None and mtd_metrics.revpar is not None:
        revpar_wow = trend_data.wow["revpar"].delta_pct if trend_data is not None else None
        adr_sub = (
            f"ADR {_fmt_money(mtd_metrics.adr, currency=prop_currency, locale=prop_locale)}"
            if mtd_metrics.adr is not None
            else (
                f"{_fmt_pct(revpar_wow, signed=True)} WoW"
                if revpar_wow is not None
                else window_label
            )
        )
        rp_tone: HighlightTone = (
            "positive"
            if revpar_wow is not None and revpar_wow >= Decimal("2")
            else ("warning" if revpar_wow is not None and revpar_wow <= Decimal("-5") else "neutral")
        )
        highlights.append(
            BriefingHighlight(
                label="RevPAR",
                value=_fmt_money(mtd_metrics.revpar, currency=prop_currency, locale=prop_locale),
                tone=rp_tone,
                sublabel=adr_sub,
            )
        )

    if bridge_dscr is not None:
        dscr_tone: HighlightTone = "positive"
        if bridge_status == "breach":
            dscr_tone = "critical"
        elif bridge_cov is not None and (bridge_dscr - bridge_cov) <= Decimal("0.15"):
            dscr_tone = "warning"
        cov_sub = f"Floor {_q2(bridge_cov)}x" if bridge_cov is not None else "No covenant floor"
        highlights.append(
            BriefingHighlight(
                label="DSCR",
                value=f"{_q2(bridge_dscr)}x",
                tone=dscr_tone,
                sublabel=cov_sub,
            )
        )
    elif mtd_prof is not None and mtd_prof.gop_margin is not None and not mtd_prof.gop_suppressed:
        goppar_sub = (
            f"GOPPAR {_fmt_money(mtd_prof.goppar, currency=prop_currency, locale=prop_locale)}"
            if mtd_prof.goppar is not None
            else window_label
        )
        highlights.append(
            BriefingHighlight(
                label="GOP Margin",
                value=_fmt_ratio_pct(mtd_prof.gop_margin),
                tone="positive" if mtd_prof.gop_margin >= Decimal("0.30") else "neutral",
                sublabel=goppar_sub,
            )
        )
    elif labor_hours > _ZERO:
        highlights.append(
            BriefingHighlight(
                label="MTD Labor",
                value=f"{_q1(labor_hours)} hrs",
                tone="warning" if ot_share_pct is not None and ot_share_pct >= Decimal("8") else "neutral",
                sublabel=f"OT {_q1(labor_ot)} hrs" if labor_ot > _ZERO else "Zero overtime",
            )
        )

    return AnomalyRadarResult(
        property_id=property_id,
        property_name=prop.name,
        as_of_date=as_of_date,
        window_start=month_start,
        window_end=as_of_date,
        alerts=alerts,
        highlights=highlights,
        disclosure_redacted=disclosure_redacted,
        disclosure_notes=disclosure_notes,
        facts=facts,
    )
