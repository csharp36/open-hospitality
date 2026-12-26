"""Tests for `_seed_accounting_demo` in `scripts/demo_seed.py`.

Verifies that the sentinel-outside accounting backfill:
- Works cleanly under `OrgBoundSessionFactory(..., FOUNDING_ORG_ID)`.
- Posts May–July 2026 GL journals (`pms_daily`), operating AP bills, 2026
  baseline budgets, and GOP bridge + debt schedules for both `HISJ` and `SSSJ`.
- Is 100% idempotent (zero duplicates on re-run) and fast on repeat execution.
- Produces realistic GOP margin (~38%–46%), GOPPAR, CPOR, budget variance rows,
  and calibrated July DSCR (`HISJ` ~1.55x–1.75x, `SSSJ` ~1.28x–1.36x).
"""

import importlib.util
import time
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from sqlalchemy import func, select

from usali import bridge, budget, performance
from usali.db import make_session_factory
from usali.models import (
    ApBill,
    ApBillLine,
    ApPayment,
    ApVendor,
    BudgetLine,
    BudgetVersion,
    GlAccount,
    GlPostingLedger,
    JournalEntry,
    PropertyBridgeConfig,
    PropertyDebtTranche,
)
from usali.tenancy import FOUNDING_ORG_ID, OrgBoundSessionFactory

_SCRIPT = Path(__file__).parent.parent / "scripts" / "demo_seed.py"
_spec = importlib.util.spec_from_file_location("demo_seed_accounting", _SCRIPT)
assert _spec is not None and _spec.loader is not None
demo_seed = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(demo_seed)


def _may_through_july_2026() -> list[date]:
    start = date(2026, 5, 1)
    end = date(2026, 7, 31)
    days: list[date] = []
    cur = start
    while cur <= end:
        days.append(cur)
        cur += timedelta(days=1)
    return days


def test_seed_accounting_demo_backfill_idempotent_and_calibrated(
    db_session, db_engine, monkeypatch
):
    """Run the full May–July 2026 accounting backfill through an org-bound
    session, assert strict idempotency on repeat runs, and verify live
    profitability, GOP bridge/DSCR, and budget variance outputs."""
    import usali.synthetic_year as sy

    days = _may_through_july_2026()
    assert len(days) == 92
    monkeypatch.setattr(sy, "synthetic_dates", lambda: days)

    factory = OrgBoundSessionFactory(make_session_factory(db_engine), FOUNDING_ORG_ID)

    with factory() as session:
        demo_seed._seed_base(session)
        demo_seed._seed_synthetic_year(session)
        demo_seed._seed_property_config(session)

        # First run: backfills GL, AP bills, 2026 budgets, bridge & debt.
        demo_seed._seed_accounting_demo(session)

        def _counts() -> dict[str, int]:
            models = {
                "gl_accounts": GlAccount,
                "posting_ledger": GlPostingLedger,
                "journal_entries": JournalEntry,
                "ap_vendors": ApVendor,
                "ap_bills": ApBill,
                "ap_bill_lines": ApBillLine,
                "ap_payments": ApPayment,
                "budget_versions": BudgetVersion,
                "budget_lines": BudgetLine,
                "bridge_configs": PropertyBridgeConfig,
                "debt_tranches": PropertyDebtTranche,
            }
            return {
                name: int(session.scalar(select(func.count()).select_from(model)) or 0)
                for name, model in models.items()
            }

        first_counts = _counts()
        assert first_counts["gl_accounts"] >= 15
        assert first_counts["posting_ledger"] == 184  # 92 days x 2 properties
        assert first_counts["ap_vendors"] == 4
        assert first_counts["ap_bills"] == 24  # 4 bills x 3 months x 2 properties
        assert first_counts["ap_bill_lines"] == 24
        assert first_counts["ap_payments"] == 16  # May & June paid; July open
        assert first_counts["budget_versions"] == 2
        assert first_counts["budget_lines"] > 0
        assert first_counts["bridge_configs"] == 2
        assert first_counts["debt_tranches"] == 2

        # Second run: must be a zero-duplicate, fast no-op.
        t0 = time.monotonic()
        demo_seed._seed_accounting_demo(session)
        second_elapsed = time.monotonic() - t0

        assert _counts() == first_counts
        assert second_elapsed < 5.0, f"idempotent re-run took {second_elapsed:.2f}s"

        # 1. Operating profitability (July 2026) for both properties.
        jul_start, jul_end = date(2026, 7, 1), date(2026, 7, 31)
        for pid, basis in (("HISJ", "exclude_comp_house"), ("SSSJ", "as_reported")):
            metrics = performance.core_metrics(
                session, pid, jul_start, jul_end, basis=basis
            )
            prof = performance.operating_profitability(
                session, pid, jul_start, jul_end, metrics=metrics
            )
            assert prof.revenue_basis == "gl"
            assert prof.gop_suppressed is False
            assert prof.has_operating_expenses is True
            assert prof.gop is not None and prof.gop > Decimal("0")
            assert prof.gop_margin is not None
            assert Decimal("0.38") <= prof.gop_margin <= Decimal("0.46"), (
                f"{pid} GOP margin {prof.gop_margin} outside 38%–46%"
            )
            assert prof.goppar is not None and prof.goppar > Decimal("0")
            assert prof.non_labor_cpor is not None and prof.non_labor_cpor > Decimal("0")
            assert prof.total_cpor is not None and prof.total_cpor > Decimal("0")

        # 2. GOP-to-Net-Income bridge & DSCR calibration (July 2026).
        hisj_bridge = bridge.compute_gop_bridge(
            session, property_id="HISJ", from_date=jul_start, to_date=jul_end
        )
        assert hisj_bridge["available"] is True
        hisj_summary = hisj_bridge["summary"]
        assert isinstance(hisj_summary, dict)
        assert hisj_summary["covenant_status"] == "compliant"
        hisj_dscr = Decimal(str(hisj_summary["dscr"]))
        assert Decimal("1.55") <= hisj_dscr <= Decimal("1.75"), (
            f"HISJ July DSCR {hisj_dscr} outside 1.55x–1.75x"
        )

        sssj_bridge = bridge.compute_gop_bridge(
            session, property_id="SSSJ", from_date=jul_start, to_date=jul_end
        )
        assert sssj_bridge["available"] is True
        sssj_summary = sssj_bridge["summary"]
        assert isinstance(sssj_summary, dict)
        assert sssj_summary["covenant_status"] == "compliant"
        sssj_dscr = Decimal(str(sssj_summary["dscr"]))
        assert Decimal("1.28") <= sssj_dscr <= Decimal("1.36"), (
            f"SSSJ July DSCR {sssj_dscr} outside 1.28x–1.36x"
        )

        # 3. Budget variance reporting for P05..P07 and July (P07).
        hisj_var = budget.compute_variance_report(
            session, property_id="HISJ", fiscal_year=2026, from_period=7, to_period=7
        )
        assert len(hisj_var["money"]) >= 6  # type: ignore[arg-type]
        assert len(hisj_var["statistics"]) >= 4  # type: ignore[arg-type]
        hisj_rev_total = hisj_var["totals"]["total_operating_revenue"]  # type: ignore[index]
        assert hisj_rev_total["favorable"] is True

        sssj_var = budget.compute_variance_report(
            session, property_id="SSSJ", fiscal_year=2026, from_period=7, to_period=7
        )
        assert len(sssj_var["money"]) >= 6  # type: ignore[arg-type]
        assert len(sssj_var["statistics"]) >= 4  # type: ignore[arg-type]
        sssj_util_rows = [
            r for r in sssj_var["money"] if r["line_code"] == "5500"  # type: ignore[union-attr]
        ]
        assert len(sssj_util_rows) == 1
        assert sssj_util_rows[0]["favorable"] is False


def test_seed_extends_july_through_december_and_backfills_str(
    db_session, db_engine, monkeypatch
):
    """Extending an already-seeded May–July world through Dec 25, 2026 must:
    - Seed Aug–Dec financial/stat/segment/ledger facts via `extend_to`.
    - Post Aug–Dec GL JEs, AP bills (May–Nov paid, Dec open), and backfill
      P08–P12 lines onto the existing 2026 baseline BudgetVersion.
    - Seed Weekly STAR benchmarks (July–Dec 2026) idempotently."""
    import usali.synthetic_year as sy
    from usali.models import StrBenchmarkFact, StrReportRun
    from usali.str_service import get_str_benchmarks_payload

    may_jul = _may_through_july_2026()
    monkeypatch.setattr(sy, "synthetic_dates", lambda: may_jul)
    factory = OrgBoundSessionFactory(make_session_factory(db_engine), FOUNDING_ORG_ID)

    with factory() as session:
        demo_seed._seed_base(session)
        demo_seed._seed_property_config(session)

        # Phase 1: original May–July world (like the existing demo DB)
        demo_seed._seed_synthetic_year(session)
        demo_seed._seed_accounting_demo(session)

        # Phase 2: extend through Dec 25, 2026 + STR benchmarks
        dec_25 = date(2026, 12, 25)
        demo_seed._seed_synthetic_year(session, extend_to=dec_25)
        demo_seed._seed_accounting_demo(session)
        demo_seed._seed_str_demo(session, end_date=dec_25)

        # Verify December GL, AP bills (8 months x 4 x 2 = 64 bills, 56 paid, 8 open)
        assert int(session.scalar(select(func.count()).select_from(ApBill)) or 0) == 64
        assert int(session.scalar(select(func.count()).select_from(ApPayment)) or 0) == 56
        assert int(session.scalar(select(func.count()).select_from(BudgetVersion)) or 0) == 2

        # Verify December budget variance (P12) backfilled onto existing BudgetVersion
        dec_var = budget.compute_variance_report(
            session, property_id="HISJ", fiscal_year=2026, from_period=12, to_period=12
        )
        assert len(dec_var["money"]) >= 6  # type: ignore[arg-type]

        # Verify December profitability & DSCR work cleanly
        dec_bridge = bridge.compute_gop_bridge(
            session, property_id="HISJ", from_date=date(2026, 12, 1), to_date=dec_25
        )
        assert dec_bridge["available"] is True

        # Verify STR benchmarks seeded through Dec 2026 and idempotent on re-run
        run_count = int(session.scalar(select(func.count()).select_from(StrReportRun)) or 0)
        fact_count = int(session.scalar(select(func.count()).select_from(StrBenchmarkFact)) or 0)
        assert run_count >= 48  # ~25 weeks x 2 properties
        assert fact_count > 0

        hisj_str = get_str_benchmarks_payload(session, property_id="HISJ")
        assert hisj_str["has_data"] is True
        assert hisj_str["selected_week_end"] == "2026-12-19"
        assert hisj_str["reconciliation"]["available"] is True

        # Re-run everything: must be 100% idempotent
        demo_seed._seed_accounting_demo(session)
        demo_seed._seed_str_demo(session, end_date=dec_25)
        assert int(session.scalar(select(func.count()).select_from(ApBill)) or 0) == 64
        assert int(session.scalar(select(func.count()).select_from(StrReportRun)) or 0) == run_count
        assert int(session.scalar(select(func.count()).select_from(StrBenchmarkFact)) or 0) == fact_count
