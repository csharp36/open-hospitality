"""STR / Weekly STAR benchmark ingestion, query, and AI summary service (OH-13).

All monetary, occupancy, YoY, and index values stay exact `Decimal` inside
Python and serialize as exact decimal strings (zero Python floats) in API and
AI payloads. Occupancy is always on the 0–100 percentage scale.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from usali import inventory, performance
from usali.adaptors.str_weekly_star import parse_weekly_star_xlsx
from usali.intake import safe_component
from usali.models import (
    PropertyStatConfig,
    StrBenchmarkFact,
    StrReportRun,
    UsaliStatisticFact,
)
from usali.redaction import mask_pans
from usali.tenancy import current_org_id, is_org_instrumented

_Q4 = Decimal("0.0001")
_HUNDRED = Decimal("100")
_DOW_ORDER: tuple[str, ...] = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")
_SEGMENT_ORDER: tuple[str, ...] = ("total", "transient", "group", "contract")
_METRIC_ORDER: tuple[str, ...] = ("occupancy", "adr", "revpar")
_DAILY_SERIES_WINDOW_DAYS = 60


@dataclass(frozen=True)
class StrIngestResult:
    """Outcome of ingesting one STR / Weekly STAR `.xlsx` workbook."""

    run_id: int
    property_id: str
    week_start: date
    week_end: date
    row_count: int
    duplicate: bool
    str_property_id: str | None
    chain_id: str | None
    comp_set_size: int | None


def _q4(val: Decimal | None) -> Decimal | None:
    if val is None:
        return None
    return val.quantize(_Q4, rounding=ROUND_HALF_UP)


def _dec_str(val: Decimal | None) -> str | None:
    if val is None:
        return None
    return str(Decimal(str(val)))


def _safe_source_file(source_file: str) -> str:
    cleaned = safe_component(mask_pans(source_file))[:255]
    return cleaned or "weekly_star.xlsx"


def ingest_weekly_star_bytes(
    session: Session,
    data: bytes,
    *,
    property_id: str,
    source_file: str,
) -> StrIngestResult:
    """Parse and idempotently ingest a Weekly STAR `.xlsx` workbook.

    - Re-ingesting identical bytes (`sha256`) for the same `(org_id, property_id)`
      returns `duplicate=True` without mutating existing rows.
    - Overlapping calendar grains (e.g. `Daily by Month` days present across
      consecutive weekly reports) upsert cleanly on `uq_str_benchmark_fact_grain`,
      stamping `org_id` explicitly on every Core INSERT row dict and omitting
      `org_id` from the `ON CONFLICT DO UPDATE` `set_` clause.
    - Caller owns `session.commit()`.
    """
    file_hash = hashlib.sha256(data).hexdigest()

    existing = session.execute(
        select(StrReportRun).where(
            StrReportRun.property_id == property_id,
            StrReportRun.file_hash == file_hash,
        )
    ).scalar_one_or_none()
    if existing is not None:
        return StrIngestResult(
            run_id=existing.run_id,
            property_id=existing.property_id,
            week_start=existing.week_start,
            week_end=existing.week_end,
            row_count=existing.row_count,
            duplicate=True,
            str_property_id=existing.str_property_id,
            chain_id=existing.chain_id,
            comp_set_size=existing.comp_set_size,
        )

    parsed = parse_weekly_star_xlsx(data)
    meta = parsed.metadata
    safe_name = _safe_source_file(source_file)

    run = StrReportRun(
        property_id=property_id,
        str_property_id=(meta.str_property_id[:32] if meta.str_property_id else None),
        chain_id=(meta.chain_id[:32] if meta.chain_id else None),
        report_kind=(meta.report_kind or "weekly_star"),
        week_start=meta.week_start,
        week_end=meta.week_end,
        currency=(meta.currency or "USD")[:8],
        comp_set_size=meta.comp_set_size,
        file_hash=file_hash,
        source_file=safe_name,
        row_count=0,
    )
    session.add(run)
    session.flush()

    org_id = current_org_id(session) if is_org_instrumented(session) else run.org_id
    now = datetime.now(UTC)

    # Deduplicate by unique grain key (last-write-wins within one workbook) so
    # PostgreSQL ON CONFLICT DO UPDATE never hits CardinalityViolation.
    deduped: dict[tuple[object, ...], dict[str, Any]] = {}
    for fact in parsed.facts:
        gran = fact.granularity.strip().lower()
        dow = (fact.day_of_week or "all").strip().lower()
        seg = (fact.segment or "total").strip().lower()
        metric = fact.metric.strip().lower()
        key = (
            org_id,
            property_id,
            gran,
            fact.period_start,
            fact.period_end,
            dow,
            seg,
            metric,
        )
        deduped[key] = {
            "org_id": org_id,
            "property_id": property_id,
            "run_id": run.run_id,
            "granularity": gran,
            "period_start": fact.period_start,
            "period_end": fact.period_end,
            "day_of_week": dow,
            "segment": seg,
            "metric": metric,
            "my_value": _q4(fact.my_value),
            "my_yoy_pct": _q4(fact.my_yoy_pct),
            "comp_set_value": _q4(fact.comp_set_value),
            "comp_set_yoy_pct": _q4(fact.comp_set_yoy_pct),
            "index_value": _q4(fact.index_value),
            "index_yoy_pct": _q4(fact.index_yoy_pct),
            "rank_position": fact.rank_position,
            "rank_total": fact.rank_total,
            "updated_at": now,
        }

    rows = list(deduped.values())
    if rows:
        stmt = postgresql.insert(StrBenchmarkFact).values(rows)
        stmt = stmt.on_conflict_do_update(
            constraint="uq_str_benchmark_fact_grain",
            set_={
                "run_id": stmt.excluded.run_id,
                "my_value": stmt.excluded.my_value,
                "my_yoy_pct": stmt.excluded.my_yoy_pct,
                "comp_set_value": stmt.excluded.comp_set_value,
                "comp_set_yoy_pct": stmt.excluded.comp_set_yoy_pct,
                "index_value": stmt.excluded.index_value,
                "index_yoy_pct": stmt.excluded.index_yoy_pct,
                "rank_position": stmt.excluded.rank_position,
                "rank_total": stmt.excluded.rank_total,
                "updated_at": stmt.excluded.updated_at,
            },
        )
        session.execute(stmt)

    run.row_count = len(rows)
    session.flush()

    return StrIngestResult(
        run_id=run.run_id,
        property_id=run.property_id,
        week_start=run.week_start,
        week_end=run.week_end,
        row_count=run.row_count,
        duplicate=False,
        str_property_id=run.str_property_id,
        chain_id=run.chain_id,
        comp_set_size=run.comp_set_size,
    )


def _metric_card(fact: StrBenchmarkFact | None) -> dict[str, Any] | None:
    if fact is None:
        return None
    return {
        "my_value": _dec_str(fact.my_value),
        "my_yoy_pct": _dec_str(fact.my_yoy_pct),
        "comp_set_value": _dec_str(fact.comp_set_value),
        "comp_set_yoy_pct": _dec_str(fact.comp_set_yoy_pct),
        "index_value": _dec_str(fact.index_value),
        "index_yoy_pct": _dec_str(fact.index_yoy_pct),
        "rank_position": fact.rank_position,
        "rank_total": fact.rank_total,
    }


def _reconcile_with_pms(
    session: Session,
    *,
    property_id: str,
    week_start: date,
    week_end: date,
    weekly_facts: dict[str, StrBenchmarkFact],
) -> dict[str, Any]:
    """Compare STR `my_value` against PMS-computed Occ/ADR/RevPAR for the week."""
    has_pms_stat = (
        session.execute(
            select(UsaliStatisticFact.stat_fact_id)
            .where(
                UsaliStatisticFact.property_id == property_id,
                UsaliStatisticFact.period == "DAY",
                UsaliStatisticFact.is_prior_year.is_(False),
                UsaliStatisticFact.business_date >= week_start,
                UsaliStatisticFact.business_date <= week_end,
            )
            .limit(1)
        ).scalar_one_or_none()
        is not None
    )
    star_occ = (
        _q4(Decimal(str(weekly_facts["occupancy"].my_value)))
        if ("occupancy" in weekly_facts and weekly_facts["occupancy"].my_value is not None)
        else None
    )
    star_adr = (
        _q4(Decimal(str(weekly_facts["adr"].my_value)))
        if ("adr" in weekly_facts and weekly_facts["adr"].my_value is not None)
        else None
    )
    star_revpar = (
        _q4(Decimal(str(weekly_facts["revpar"].my_value)))
        if ("revpar" in weekly_facts and weekly_facts["revpar"].my_value is not None)
        else None
    )

    def _unavailable(reason: str, basis_val: str | None = None) -> dict[str, Any]:
        return {
            "available": False,
            "reason": reason,
            "basis": basis_val,
            "star_occupancy": _dec_str(star_occ),
            "pms_occupancy": None,
            "occupancy_diff": None,
            "star_adr": _dec_str(star_adr),
            "pms_adr": None,
            "adr_diff": None,
            "star_revpar": _dec_str(star_revpar),
            "pms_revpar": None,
            "revpar_diff": None,
        }

    if not has_pms_stat:
        return _unavailable("No PMS daily statistics ingested for this week.")

    stat_cfg = session.get(PropertyStatConfig, property_id)
    basis = stat_cfg.adr_room_basis if stat_cfg is not None else "as_reported"
    try:
        cm = performance.core_metrics(
            session, property_id, week_start, week_end, basis=basis
        )
    except (
        inventory.InventoryNotConfigured,
        inventory.InventoryInconsistent,
        performance.AdrBasisUnavailable,
        performance.SegmentInconsistent,
    ) as exc:
        return _unavailable(str(exc), basis)

    pms_occ = _q4(cm.occupancy * _HUNDRED) if cm.occupancy is not None else None
    pms_adr = _q4(cm.adr)
    pms_revpar = _q4(cm.revpar)

    def _diff(a: Decimal | None, b: Decimal | None) -> str | None:
        if a is None or b is None:
            return None
        return _dec_str(_q4(a - b))

    return {
        "available": True,
        "reason": None,
        "basis": basis,
        "star_occupancy": _dec_str(star_occ),
        "pms_occupancy": _dec_str(pms_occ),
        "occupancy_diff": _diff(star_occ, pms_occ),
        "star_adr": _dec_str(star_adr),
        "pms_adr": _dec_str(pms_adr),
        "adr_diff": _diff(star_adr, pms_adr),
        "star_revpar": _dec_str(star_revpar),
        "pms_revpar": _dec_str(pms_revpar),
        "revpar_diff": _diff(star_revpar, pms_revpar),
    }


def get_str_benchmarks_payload(
    session: Session,
    *,
    property_id: str,
    week_end: date | None = None,
) -> dict[str, Any]:
    """Return the complete `/api/benchmarks/str` JSON payload (zero Python floats)."""
    runs = (
        session.execute(
            select(StrReportRun)
            .where(StrReportRun.property_id == property_id)
            .order_by(StrReportRun.week_end.desc(), StrReportRun.run_id.desc())
        )
        .scalars()
        .all()
    )

    if not runs:
        return {
            "property_id": property_id,
            "has_data": False,
            "selected_week_end": None,
            "selected_week_start": None,
            "str_property_id": None,
            "chain_id": None,
            "currency": "USD",
            "comp_set_size": None,
            "available_weeks": [],
            "weekly": {m: None for m in _METRIC_ORDER},
            "running_28d": {m: None for m in _METRIC_ORDER},
            "dow_weekly": [],
            "dow_28d": [],
            "segmentation": {"weekly": [], "running_28d": []},
            "weekly_trend": [],
            "daily_series": [],
            "reconciliation": {
                "available": False,
                "reason": "No STR benchmark data ingested for this property.",
                "basis": None,
                "star_occupancy": None,
                "pms_occupancy": None,
                "occupancy_diff": None,
                "star_adr": None,
                "pms_adr": None,
                "adr_diff": None,
                "star_revpar": None,
                "pms_revpar": None,
                "revpar_diff": None,
            },
        }

    # Deduplicate available_weeks by week_end keeping newest run_id first.
    available_weeks: list[dict[str, Any]] = []
    seen_week_ends: set[date] = set()
    selected_run: StrReportRun | None = None
    for r in runs:
        if r.week_end not in seen_week_ends:
            seen_week_ends.add(r.week_end)
            available_weeks.append(
                {
                    "week_start": r.week_start.isoformat(),
                    "week_end": r.week_end.isoformat(),
                    "run_id": r.run_id,
                    "source_file": r.source_file,
                    "row_count": r.row_count,
                    "ingested_at": r.ingested_at.isoformat(),
                }
            )
        if week_end is not None and r.week_end == week_end and selected_run is None:
            selected_run = r

    if selected_run is None:
        selected_run = runs[0]

    sel_start = selected_run.week_start
    sel_end = selected_run.week_end

    # Fetch all non-daily facts for the selected week_end.
    selected_facts = (
        session.execute(
            select(StrBenchmarkFact).where(
                StrBenchmarkFact.property_id == property_id,
                StrBenchmarkFact.period_end == sel_end,
                StrBenchmarkFact.granularity.in_(
                    ("weekly", "running_28d", "dow_weekly", "dow_28d")
                ),
            )
        )
        .scalars()
        .all()
    )

    weekly_total: dict[str, StrBenchmarkFact] = {}
    r28_total: dict[str, StrBenchmarkFact] = {}
    dow_weekly_map: dict[tuple[str, str], StrBenchmarkFact] = {}
    dow_28d_map: dict[tuple[str, str], StrBenchmarkFact] = {}
    seg_weekly_map: dict[tuple[str, str], StrBenchmarkFact] = {}
    seg_28d_map: dict[tuple[str, str], StrBenchmarkFact] = {}

    for f in selected_facts:
        if f.granularity == "weekly" and f.day_of_week == "all":
            seg_weekly_map[(f.segment, f.metric)] = f
            if f.segment == "total":
                weekly_total[f.metric] = f
        elif f.granularity == "running_28d" and f.day_of_week == "all":
            seg_28d_map[(f.segment, f.metric)] = f
            if f.segment == "total":
                r28_total[f.metric] = f
        elif f.granularity == "dow_weekly" and f.segment == "total":
            dow_weekly_map[(f.day_of_week, f.metric)] = f
        elif f.granularity == "dow_28d" and f.segment == "total":
            dow_28d_map[(f.day_of_week, f.metric)] = f

    weekly_payload = {m: _metric_card(weekly_total.get(m)) for m in _METRIC_ORDER}
    r28_payload = {m: _metric_card(r28_total.get(m)) for m in _METRIC_ORDER}

    def _build_dow(
        grid: dict[tuple[str, str], StrBenchmarkFact],
    ) -> list[dict[str, Any]]:
        if not grid:
            return []
        out: list[dict[str, Any]] = []
        for dow in _DOW_ORDER:
            if any((dow, m) in grid for m in _METRIC_ORDER):
                out.append(
                    {
                        "day_of_week": dow,
                        "occupancy": _metric_card(grid.get((dow, "occupancy"))),
                        "adr": _metric_card(grid.get((dow, "adr"))),
                        "revpar": _metric_card(grid.get((dow, "revpar"))),
                    }
                )
        return out

    def _build_segments(
        grid: dict[tuple[str, str], StrBenchmarkFact],
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for seg in _SEGMENT_ORDER:
            if any((seg, m) in grid for m in _METRIC_ORDER):
                out.append(
                    {
                        "segment": seg,
                        "occupancy": _metric_card(grid.get((seg, "occupancy"))),
                        "adr": _metric_card(grid.get((seg, "adr"))),
                        "revpar": _metric_card(grid.get((seg, "revpar"))),
                    }
                )
        return out

    # Chronological weekly trend across all ingested weeks.
    all_weekly = (
        session.execute(
            select(StrBenchmarkFact)
            .where(
                StrBenchmarkFact.property_id == property_id,
                StrBenchmarkFact.granularity == "weekly",
                StrBenchmarkFact.day_of_week == "all",
                StrBenchmarkFact.segment == "total",
            )
            .order_by(StrBenchmarkFact.period_end.asc())
        )
        .scalars()
        .all()
    )
    trend_buckets: dict[tuple[date, date], dict[str, StrBenchmarkFact]] = {}
    for f in all_weekly:
        trend_buckets.setdefault((f.period_start, f.period_end), {})[f.metric] = f

    weekly_trend: list[dict[str, Any]] = []
    for (p_start, p_end), bucket in sorted(
        trend_buckets.items(), key=lambda kv: kv[0][1]
    ):
        occ = bucket.get("occupancy")
        adr = bucket.get("adr")
        rev = bucket.get("revpar")
        weekly_trend.append(
            {
                "week_start": p_start.isoformat(),
                "week_end": p_end.isoformat(),
                "mpi": _dec_str(occ.index_value) if occ else None,
                "ari": _dec_str(adr.index_value) if adr else None,
                "rgi": _dec_str(rev.index_value) if rev else None,
                "my_occ": _dec_str(occ.my_value) if occ else None,
                "comp_occ": _dec_str(occ.comp_set_value) if occ else None,
                "my_adr": _dec_str(adr.my_value) if adr else None,
                "comp_adr": _dec_str(adr.comp_set_value) if adr else None,
                "my_revpar": _dec_str(rev.my_value) if rev else None,
                "comp_revpar": _dec_str(rev.comp_set_value) if rev else None,
                "revpar_rank_position": rev.rank_position if rev else None,
                "revpar_rank_total": rev.rank_total if rev else None,
            }
        )

    # Daily series: up to last 60 days ending on selected_week_end.
    daily_start = sel_end - timedelta(days=_DAILY_SERIES_WINDOW_DAYS - 1)
    daily_rows = (
        session.execute(
            select(StrBenchmarkFact)
            .where(
                StrBenchmarkFact.property_id == property_id,
                StrBenchmarkFact.granularity == "daily",
                StrBenchmarkFact.day_of_week == "all",
                StrBenchmarkFact.segment == "total",
                StrBenchmarkFact.period_end >= daily_start,
                StrBenchmarkFact.period_end <= sel_end,
            )
            .order_by(StrBenchmarkFact.period_end.asc())
        )
        .scalars()
        .all()
    )
    daily_buckets: dict[date, dict[str, StrBenchmarkFact]] = {}
    for f in daily_rows:
        daily_buckets.setdefault(f.period_end, {})[f.metric] = f

    daily_series: list[dict[str, Any]] = []
    for biz_date, bucket in sorted(daily_buckets.items()):
        occ = bucket.get("occupancy")
        adr = bucket.get("adr")
        rev = bucket.get("revpar")
        daily_series.append(
            {
                "business_date": biz_date.isoformat(),
                "my_occ": _dec_str(occ.my_value) if occ else None,
                "comp_occ": _dec_str(occ.comp_set_value) if occ else None,
                "mpi": _dec_str(occ.index_value) if occ else None,
                "my_adr": _dec_str(adr.my_value) if adr else None,
                "comp_adr": _dec_str(adr.comp_set_value) if adr else None,
                "ari": _dec_str(adr.index_value) if adr else None,
                "my_revpar": _dec_str(rev.my_value) if rev else None,
                "comp_revpar": _dec_str(rev.comp_set_value) if rev else None,
                "rgi": _dec_str(rev.index_value) if rev else None,
            }
        )

    comp_set_size = selected_run.comp_set_size
    if comp_set_size is None:
        for m in _METRIC_ORDER:
            fact = weekly_total.get(m)
            if fact is not None and fact.rank_total is not None:
                comp_set_size = fact.rank_total
                break

    recon = _reconcile_with_pms(
        session,
        property_id=property_id,
        week_start=sel_start,
        week_end=sel_end,
        weekly_facts=weekly_total,
    )

    return {
        "property_id": property_id,
        "has_data": True,
        "selected_week_end": sel_end.isoformat(),
        "selected_week_start": sel_start.isoformat(),
        "str_property_id": selected_run.str_property_id,
        "chain_id": selected_run.chain_id,
        "currency": selected_run.currency,
        "comp_set_size": comp_set_size,
        "available_weeks": available_weeks,
        "weekly": weekly_payload,
        "running_28d": r28_payload,
        "dow_weekly": _build_dow(dow_weekly_map),
        "dow_28d": _build_dow(dow_28d_map),
        "segmentation": {
            "weekly": _build_segments(seg_weekly_map),
            "running_28d": _build_segments(seg_28d_map),
        },
        "weekly_trend": weekly_trend,
        "daily_series": daily_series,
        "reconciliation": recon,
    }


def _compact_window(block: dict[str, Any]) -> dict[str, Any]:
    occ = block.get("occupancy") or {}
    adr = block.get("adr") or {}
    rev = block.get("revpar") or {}

    def _rank_str(card: dict[str, Any]) -> str | None:
        pos = card.get("rank_position")
        tot = card.get("rank_total")
        if pos is not None and tot is not None:
            return f"{pos} of {tot}"
        return None

    return {
        "mpi": occ.get("index_value"),
        "ari": adr.get("index_value"),
        "rgi": rev.get("index_value"),
        "my_occ": occ.get("my_value"),
        "comp_occ": occ.get("comp_set_value"),
        "my_adr": adr.get("my_value"),
        "comp_adr": adr.get("comp_set_value"),
        "my_revpar": rev.get("my_value"),
        "comp_revpar": rev.get("comp_set_value"),
        "occ_rank": _rank_str(occ),
        "adr_rank": _rank_str(adr),
        "revpar_rank": _rank_str(rev),
        "revpar_rank_position": rev.get("rank_position"),
        "revpar_rank_total": rev.get("rank_total"),
    }


def get_str_summary_for_ai(
    session: Session, *, property_id: str
) -> dict[str, Any]:
    """Compact, exact-Decimal string summary for Ask AI `tool_str_benchmarks`."""
    payload = get_str_benchmarks_payload(session, property_id=property_id)
    if not payload.get("has_data"):
        return {
            "available": False,
            "property_id": property_id,
            "reason": "No STR Weekly STAR benchmark reports have been ingested for this property yet.",
        }

    dow_rows: list[dict[str, Any]] = payload.get("dow_weekly") or []
    scored_dow: list[tuple[Decimal, dict[str, Any]]] = []
    for row in dow_rows:
        rev = row.get("revpar") or {}
        occ = row.get("occupancy") or {}
        adr = row.get("adr") or {}
        rgi_s = rev.get("index_value")
        mpi_s = occ.get("index_value")
        score_s = rgi_s if isinstance(rgi_s, str) else mpi_s
        if isinstance(score_s, str):
            scored_dow.append(
                (
                    Decimal(score_s),
                    {
                        "day_of_week": row.get("day_of_week"),
                        "rgi": rgi_s,
                        "mpi": mpi_s,
                        "ari": adr.get("index_value"),
                        "my_revpar": rev.get("my_value"),
                        "comp_revpar": rev.get("comp_set_value"),
                        "my_occ": occ.get("my_value"),
                        "my_adr": adr.get("my_value"),
                    },
                )
            )
    scored_dow.sort(key=lambda item: item[0])
    weakest_dow = scored_dow[0][1] if scored_dow else None
    strongest_dow = scored_dow[-1][1] if scored_dow else None

    trend_raw: list[dict[str, Any]] = payload.get("weekly_trend") or []
    recent_trend = [
        {
            "week_end": row.get("week_end"),
            "mpi": row.get("mpi"),
            "ari": row.get("ari"),
            "rgi": row.get("rgi"),
            "my_revpar": row.get("my_revpar"),
            "comp_revpar": row.get("comp_revpar"),
        }
        for row in trend_raw[-8:]
    ]

    return {
        "available": True,
        "property_id": property_id,
        "str_property_id": payload.get("str_property_id"),
        "currency": payload.get("currency"),
        "comp_set_size": payload.get("comp_set_size"),
        "week_start": payload.get("selected_week_start"),
        "week_end": payload.get("selected_week_end"),
        "weeks_ingested": len(payload.get("available_weeks") or []),
        "latest_week": _compact_window(payload["weekly"]),
        "running_28d": _compact_window(payload["running_28d"]),
        "strongest_dow": strongest_dow,
        "weakest_dow": weakest_dow,
        "weekly_trend": recent_trend,
    }
