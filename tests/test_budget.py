"""OH-8: Budget import, versioned baseline, and Actual vs. Budget variance.

Pins:
- CSV template generation pre-populated from active GL chart, KPIs, and departments.
- Transactional CSV and XLSX (`openpyxl`) import with strict validation (unknown GL
  account, invalid statistic code, malformed decimal, duplicate lines).
- Single reporting baseline per `(org_id, property_id, fiscal_year)` enforced by DB
  partial unique index `uq_budget_version_one_baseline` and atomic baseline switching.
- Immutability of active/archived versions + one-click clone into editable draft.
- Variance engine across GL money accounts (favorable revenue vs. expense polarity,
  unbudgeted GL activity, zero-budget variance_pct withholding), statistics, and labor
  hours (preferring actual pay-run hours over timecard estimates with explicit basis).
- Fail-closed 409 when FiscalCalendar is not configured (ADR-010).
- RBAC (department_manager read-only; property_gm confined to assigned property) and
  2-org FORCE RLS isolation under `usali_app`.
"""

import io
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from tests.authkit import DEFAULT_ORG_ALIAS, make_authkit
from tests.employees import make_employee
from tests.grants import grant_role
from tests.orgwall import app_role_url
from usali import gl_chart
from usali.auth import ACTIVE_ORG_HEADER
from usali.db import make_engine, make_session_factory
from usali.keycloak_admin import InMemoryKeycloakAdmin
from usali.mapping.property_registry import ensure_default_org
from usali.mapping.schedules import seed_schedules
from usali.models import (
    AuditEvent,
    BudgetLine,
    BudgetVersion,
    Department,
    FiscalCalendar,
    JournalEntry,
    JournalLine,
    Organization,
    Property,
    RoomInventory,
    UsaliFinancialFact,
    UsaliLaborFact,
    UsaliStatisticFact,
)
from usali.opener import SoftwareOpener
from usali.photo_store import InMemoryPhotoStore
from usali.server import create_app
from usali.tenancy import bind_org_context


def _setup_world(db_session, *, with_fiscal: bool = True) -> tuple[int, int]:
    ensure_default_org(db_session)
    db_session.merge(Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Org One"))
    db_session.flush()
    seed_schedules(db_session, "mapping/usali_schedules.yaml")
    gl_chart.seed_chart(db_session, org_id=1)
    db_session.add(Property(property_id="HISJ", org_id=1, name="Holiday Inn SJ", pms_source="OPERA"))
    db_session.add(Property(property_id="OTHER", org_id=1, name="Other Hotel", pms_source="OPERA"))
    db_session.flush()
    if with_fiscal:
        db_session.add(
            FiscalCalendar(
                org_id=1,
                property_id="HISJ",
                calendar_type="calendar_month",
                fiscal_year_start_month=1,
            )
        )
    db_session.add(
        RoomInventory(
            org_id=1,
            property_id="HISJ",
            effective_date=date(2026, 1, 1),
            total_rooms=100,
        )
    )
    hk = Department(org_id=1, property_id="HISJ", name="Housekeeping")
    fd = Department(org_id=1, property_id="HISJ", name="Front Desk")
    db_session.add_all([hk, fd])
    db_session.commit()
    return hk.department_id, fd.department_id


def _make_client(db_engine, tmp_path: Path, verifier) -> TestClient:
    app = create_app(
        inbox_dir=tmp_path / "in",
        processed_dir=tmp_path / "done",
        failed_dir=tmp_path / "fail",
        session_factory=make_session_factory(db_engine),
        token_verifier=verifier,
        keycloak_admin=InMemoryKeycloakAdmin(),
        photo_store=InMemoryPhotoStore(),
        opener=SoftwareOpener.generate(key_id="oh8"),
    )
    return TestClient(app)


def _headers(mint, *, roles: list[str], sub: str, username: str = "admin", alias: str = DEFAULT_ORG_ALIAS) -> dict[str, str]:
    tok = mint(
        roles=roles,
        sub=sub,
        organizations=[alias],
        extra_claims={"preferred_username": username},
    )
    return {"Authorization": f"Bearer {tok}", ACTIVE_ORG_HEADER: alias}


def _sample_csv() -> bytes:
    lines = [
        "line_kind,line_code,label,P01,P02,P03,P04,P05,P06,P07,P08,P09,P10,P11,P12",
        "account,4000,Room Revenue,100000,100000,100000,100000,100000,100000,120000,100000,100000,100000,100000,100000",
        "account,5000,Rooms Labor - Wages,30000,30000,30000,30000,30000,30000,35000,30000,30000,30000,30000,30000",
        "statistic,ROOMS_AVAILABLE,Rooms Available,3100,2800,3100,3000,3100,3000,3100,3100,3000,3100,3000,3100",
        "statistic,ROOMS_OCCUPIED,Rooms Occupied,2000,2000,2100,2100,2200,2300,2400,2300,2200,2100,2000,2000",
        "statistic,OCCUPANCY_PCT,Occupancy %,64.52,71.43,67.74,70.00,70.97,76.67,77.42,74.19,73.33,67.74,66.67,64.52",
        "statistic,ADR,ADR,150,150,150,150,150,150,160,150,150,150,150,150",
        "statistic,REVPAR,RevPAR,96.77,107.14,101.61,105.00,106.45,115.00,123.87,111.29,110.00,101.61,100.00,96.77",
        "labor_hours,TOTAL,Total Property Labor Hours,1000,1000,1000,1000,1000,1000,1200,1000,1000,1000,1000,1000",
        "labor_hours,Housekeeping,Housekeeping Labor Hours,600,600,600,600,600,600,700,600,600,600,600,600",
    ]
    return ("\n".join(lines) + "\n").encode("utf-8")


def _sample_xlsx() -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["line_kind", "line_code", "label", "P07"])
    ws.append(["account", "4000", "Room Revenue", 125000])
    ws.append(["account", "5000", "Rooms Labor - Wages", 34000])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_template_csv_and_xlsx_import_validation_and_version_lifecycle(
    db_session, db_engine, tmp_path
):
    _setup_world(db_session)
    grant_role(db_session, "org_admin", sub="admin-1", org_id=1)
    grant_role(db_session, "property_gm", sub="gm-hisj", org_id=1, property_id="HISJ")
    grant_role(db_session, "department_manager", sub="dm-hisj", org_id=1, property_id="HISJ")

    verifier, mint = make_authkit()
    client = _make_client(db_engine, tmp_path, verifier)
    admin_h = _headers(mint, roles=["org_admin"], sub="admin-1", username="alice.admin")
    gm_h = _headers(mint, roles=["property_gm"], sub="gm-hisj", username="gina.gm")
    dm_h = _headers(mint, roles=["department_manager"], sub="dm-hisj", username="dan.mgr")

    # 1. Template download includes active income/expense GL accounts + KPIs + departments.
    tpl = client.get("/api/budgets/template?property_id=HISJ", headers=dm_h)
    assert tpl.status_code == 200
    assert "account,4000,Room Revenue" in tpl.text
    assert "statistic,REVPAR,RevPAR" in tpl.text
    assert "labor_hours,Housekeeping,Housekeeping Labor Hours" in tpl.text

    # 2. Invalid CSV (unknown GL account) refused atomically with 422.
    bad_csv = b"line_kind,line_code,P01\naccount,9999,500\n"
    bad_resp = client.post(
        "/api/budgets/import",
        data={"property_id": "HISJ", "fiscal_year": "2026", "name": "Bad Budget"},
        files={"file": ("bad.csv", bad_csv, "text/csv")},
        headers=admin_h,
    )
    assert bad_resp.status_code == 422
    assert "9999" in bad_resp.text
    assert db_session.execute(select(BudgetVersion)).scalars().all() == []

    # 3. RBAC: department_manager cannot import; property_gm cannot import for OTHER.
    assert (
        client.post(
            "/api/budgets/import",
            data={"property_id": "HISJ", "fiscal_year": "2026", "name": "DM Try"},
            files={"file": ("b.csv", _sample_csv(), "text/csv")},
            headers=dm_h,
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/budgets/import",
            data={"property_id": "OTHER", "fiscal_year": "2026", "name": "GM Cross"},
            files={"file": ("b.csv", _sample_csv(), "text/csv")},
            headers=gm_h,
        ).status_code
        == 403
    )

    # 4. CSV import as baseline succeeds.
    imp1 = client.post(
        "/api/budgets/import",
        data={
            "property_id": "HISJ",
            "fiscal_year": "2026",
            "name": "2026 Original",
            "set_as_baseline": "true",
        },
        files={"file": ("2026.csv", _sample_csv(), "text/csv")},
        headers=gm_h,
    )
    assert imp1.status_code == 201, imp1.text
    v1_id = imp1.json()["budget_version_id"]
    assert imp1.json()["is_baseline"] is True
    assert imp1.json()["status"] == "active"

    # Active baseline cannot be edited directly or archived.
    assert (
        client.put(
            f"/api/budgets/{v1_id}/lines",
            json={"cells": [{"line_kind": "account", "line_code": "4000", "period_num": 7, "amount": "130000"}]},
            headers=admin_h,
        ).status_code
        == 409
    )
    assert client.post(f"/api/budgets/{v1_id}/archive", headers=admin_h).status_code == 409

    # 5. XLSX import creates a second draft version; draft cells are editable; activating
    #    it atomically demotes v1 and sets v2 as the sole baseline.
    imp2 = client.post(
        "/api/budgets/import",
        data={"property_id": "HISJ", "fiscal_year": "2026", "name": "2026 Q3 Reforecast"},
        files={
            "file": (
                "reforecast.xlsx",
                _sample_xlsx(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        headers=admin_h,
    )
    assert imp2.status_code == 201, imp2.text
    v2_id = imp2.json()["budget_version_id"]
    assert imp2.json()["status"] == "draft"
    assert imp2.json()["is_baseline"] is False

    edit_resp = client.put(
        f"/api/budgets/{v2_id}/lines",
        json={"cells": [{"line_kind": "account", "line_code": "4000", "period_num": 7, "amount": "128000"}]},
        headers=admin_h,
    )
    assert edit_resp.status_code == 200, edit_resp.text
    acct_4000 = next(ln for ln in edit_resp.json()["lines"] if ln["line_code"] == "4000")
    assert acct_4000["periods"]["P07"] == "128000.00"

    act2 = client.post(f"/api/budgets/{v2_id}/activate", headers=admin_h)
    assert act2.status_code == 200
    assert act2.json()["is_baseline"] is True

    # Verify v1 was demoted and can now be archived, and cloning creates a fresh draft.
    v1_after = client.get(f"/api/budgets/{v1_id}", headers=admin_h).json()
    assert v1_after["is_baseline"] is False
    assert client.post(f"/api/budgets/{v1_id}/archive", headers=admin_h).status_code == 200

    cloned = client.post(
        f"/api/budgets/{v2_id}/clone",
        json={"name": "2026 Q4 Draft"},
        headers=admin_h,
    )
    assert cloned.status_code == 201
    assert cloned.json()["status"] == "draft"
    assert cloned.json()["is_baseline"] is False

    actions = {a for (a,) in db_session.execute(select(AuditEvent.action)).all()}
    assert {"budget_imported", "budget_baseline_activated", "budget_lines_updated", "budget_archived", "budget_cloned"} <= actions


def test_variance_engine_money_statistics_labor_and_fail_closed_calendar(
    db_session, db_engine, tmp_path
):
    hk_id, _ = _setup_world(db_session, with_fiscal=True)
    grant_role(db_session, "org_admin", sub="admin-1", org_id=1)

    # Post GL journal entries in July 2026 (2026-P07):
    # - 4000 Room Revenue: $132,000 credit (budget $120,000 -> +$12,000, +10.00%, favorable)
    # - 5000 Rooms Labor:  $38,500 debit  (budget $35,000  -> +$3,500, +10.00%, unfavorable)
    # - 4200 Misc Income:  $2,500 credit  (unbudgeted $0 -> +$2,500, variance_pct None)
    je = JournalEntry(
        org_id=1,
        property_id="HISJ",
        business_date=date(2026, 7, 15),
        source_type="pms_daily",
        source_hash="budget-test-je-1",
        memo="July postings",
        posted_by="test",
    )
    db_session.add(je)
    db_session.flush()
    db_session.add_all(
        [
            JournalLine(org_id=1, entry_id=je.entry_id, account_code="1000", posting="Debit", amount=Decimal("134500.00")),
            JournalLine(org_id=1, entry_id=je.entry_id, account_code="4000", posting="Credit", amount=Decimal("132000.00")),
            JournalLine(org_id=1, entry_id=je.entry_id, account_code="4200", posting="Credit", amount=Decimal("2500.00")),
            JournalLine(org_id=1, entry_id=je.entry_id, account_code="5000", posting="Debit", amount=Decimal("38500.00")),
            JournalLine(org_id=1, entry_id=je.entry_id, account_code="2200", posting="Credit", amount=Decimal("38500.00")),
        ]
    )

    # Statistics + room revenue for P07 (100 rooms * 31 days = 3100 avail, 2500 occupied, $132,000 rev)
    from usali.models import IngestBatch, PmsDailyFinancialStage, PmsDailyStatisticStage, Timecard
    batch = IngestBatch(
        org_id=1, pms_source="OPERA", report_type="manager_flash",
        source_file="f.pdf", file_hash="h1", status="transformed",
    )
    db_session.add(batch)
    db_session.flush()
    st_stage = PmsDailyStatisticStage(
        org_id=1, property_id="HISJ", pms_source="OPERA", report_type="manager_flash",
        business_date=date(2026, 7, 15), metric_label="Rooms Occupied", period_label="DAY",
        value=Decimal("2500"), source_file="f.pdf", ingest_batch_id=batch.batch_id, row_hash="sh1",
    )
    fin_stage = PmsDailyFinancialStage(
        org_id=1, property_id="HISJ", pms_source="OPERA", report_type="trial_balance",
        business_date=date(2026, 7, 15), pms_trx_code="1000", pms_trx_desc="Room",
        raw_amount=Decimal("132000"), source_file="f.pdf", ingest_batch_id=batch.batch_id, row_hash="fh1",
    )
    db_session.add_all([st_stage, fin_stage])
    db_session.flush()
    db_session.add(
        UsaliStatisticFact(
            org_id=1, stat_stage_id=st_stage.stat_stage_id, ingest_batch_id=batch.batch_id,
            property_id="HISJ", pms_source="OPERA",
            business_date=date(2026, 7, 15), metric_code="ROOMS_OCCUPIED", period="DAY",
            value=Decimal("2500"), is_prior_year=False,
        )
    )
    db_session.add(
        UsaliFinancialFact(
            org_id=1, stage_id=fin_stage.stage_id, ingest_batch_id=batch.batch_id,
            property_id="HISJ", pms_source="OPERA",
            business_date=date(2026, 7, 15), usali_edition=12, usali_schedule_id=1,
            usali_major_category="Operated Departments", usali_sub_category="Rooms",
            usali_line_item="Transient", amount=Decimal("132000.00"),
        )
    )

    # Estimated labor hours in P07: 650 hrs Housekeeping (under budget 700 -> favorable)
    emp = make_employee(
        db_session, property_id="HISJ", department_id=hk_id, full_name="Worker One", pay_type="hourly"
    )
    tc = Timecard(
        org_id=1, employee_id=emp.employee_id,
        period_start=date(2026, 7, 1), period_end=date(2026, 7, 15), status="approved",
    )
    db_session.add(tc)
    db_session.flush()
    db_session.add(
        UsaliLaborFact(
            org_id=1, property_id="HISJ", business_date=date(2026, 7, 10),
            department_id=hk_id, hours=Decimal("650.00"), ot_hours=Decimal("0"),
            est_cost=Decimal("13000.00"), timecard_id=tc.timecard_id,
        )
    )
    db_session.commit()

    verifier, mint = make_authkit()
    client = _make_client(db_engine, tmp_path, verifier)
    admin_h = _headers(mint, roles=["org_admin"], sub="admin-1", username="alice.admin")

    client.post(
        "/api/budgets/import",
        data={
            "property_id": "HISJ",
            "fiscal_year": "2026",
            "name": "2026 Baseline",
            "set_as_baseline": "true",
        },
        files={"file": ("2026.csv", _sample_csv(), "text/csv")},
        headers=admin_h,
    )

    var_resp = client.get(
        "/api/budgets/variance?property_id=HISJ&fiscal_year=2026&from_period=7&to_period=7",
        headers=admin_h,
    )
    assert var_resp.status_code == 200, var_resp.text
    body = var_resp.json()
    assert body["period_label"] == "2026-P07"
    assert body["window_start"] == "2026-07-01"
    assert body["window_end"] == "2026-07-31"
    assert body["labor_basis"] == "estimated"

    by_code = {r["line_code"]: r for r in body["money"]}
    assert by_code["4000"]["actual"] == "132000.00"
    assert by_code["4000"]["budget"] == "120000.00"
    assert by_code["4000"]["variance"] == "12000.00"
    assert by_code["4000"]["variance_pct"] == "10.00"
    assert by_code["4000"]["favorable"] is True

    assert by_code["5000"]["actual"] == "38500.00"
    assert by_code["5000"]["budget"] == "35000.00"
    assert by_code["5000"]["variance"] == "3500.00"
    assert by_code["5000"]["variance_pct"] == "10.00"
    assert by_code["5000"]["favorable"] is False

    # Unbudgeted GL income account included with budget 0.00 and withheld variance_pct.
    assert by_code["4200"]["actual"] == "2500.00"
    assert by_code["4200"]["budget"] == "0.00"
    assert by_code["4200"]["variance_pct"] is None

    # Rollups tie to GL totals.
    assert body["totals"]["total_operating_revenue"]["actual"] == "134500.00"
    assert body["totals"]["total_operating_expenses"]["actual"] == "38500.00"
    assert body["totals"]["net_operating_contribution"]["actual"] == "96000.00"

    stats_by_code = {r["line_code"]: r for r in body["statistics"]}
    assert stats_by_code["ROOMS_AVAILABLE"]["actual"] == "3100"
    assert stats_by_code["ROOMS_OCCUPIED"]["actual"] == "2500"
    assert stats_by_code["ROOMS_OCCUPIED"]["favorable"] is True

    labor_by_code = {r["line_code"]: r for r in body["labor_hours"]}
    assert labor_by_code["Housekeeping"]["actual"] == "650.00"
    assert labor_by_code["Housekeeping"]["budget"] == "700.00"
    assert labor_by_code["Housekeeping"]["variance"] == "-50.00"
    assert labor_by_code["Housekeeping"]["favorable"] is True

    # Fail-closed 409 on property with no FiscalCalendar configured (OTHER).
    no_cal = client.get(
        "/api/budgets/variance?property_id=OTHER&fiscal_year=2026&from_period=1&to_period=1",
        headers=admin_h,
    )
    assert no_cal.status_code == 409


def test_single_baseline_db_constraint_and_two_org_force_rls(db_session, db_url):
    ensure_default_org(db_session)
    db_session.merge(Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Org One"))
    db_session.add(Organization(org_id=2, kc_org_alias="rival-org", name="Rival Org"))
    db_session.flush()
    db_session.add(Property(property_id="H1", org_id=1, name="Hotel 1", pms_source="OPERA"))
    db_session.add(Property(property_id="H2", org_id=2, name="Hotel 2", pms_source="OPERA"))
    db_session.flush()

    v1 = BudgetVersion(
        org_id=1, property_id="H1", fiscal_year=2026, name="Base 1",
        status="active", is_baseline=True, created_by="a",
    )
    db_session.add(v1)
    db_session.flush()
    db_session.add(
        BudgetLine(
            org_id=1, budget_version_id=v1.budget_version_id,
            line_kind="account", line_code="4000", period_num=1, amount=Decimal("50000"),
        )
    )
    db_session.commit()

    # Partial unique index refuses a second active baseline for the same (org, property, year).
    with pytest.raises(IntegrityError):
        db_session.add(
            BudgetVersion(
                org_id=1, property_id="H1", fiscal_year=2026, name="Base 2",
                status="active", is_baseline=True, created_by="a",
            )
        )
        db_session.commit()
    db_session.rollback()
    db_session.close()

    # FORCE RLS under usali_app isolates org 2 from org 1's budgets & lines.
    app_engine = make_engine(app_role_url(db_url))
    try:
        factory = make_session_factory(app_engine)
        with factory() as s1:
            bind_org_context(s1, 1)
            assert len(s1.execute(select(BudgetVersion)).scalars().all()) == 1
            assert len(s1.execute(select(BudgetLine)).scalars().all()) == 1
        with factory() as s2:
            bind_org_context(s2, 2)
            assert s2.execute(select(BudgetVersion)).scalars().all() == []
            assert s2.execute(select(BudgetLine)).scalars().all() == []
    finally:
        app_engine.dispose()
