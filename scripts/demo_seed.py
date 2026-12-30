"""GM demo seed: real roster identities, synthetic money.

Reads the Inn-Flow roster export (JSON, on the encrypted volume) and seeds the
dev database with the REAL people — names, properties, departments, pay types —
so the GM can picture how the product works. Everything with a dollar sign or a
government identifier is SYNTHETIC, generated here:

  - The importer takes an ALLOWLIST of identity/org fields and drops everything
    else. A dropped field whose name matches the compensation/identifier
    patterns (`roster_seed._FORBIDDEN_COLUMNS`) is reported BY NAME — its value
    is never read into a variable, never printed, never stored. This is the
    E2-recorded rule: real compensation data stays on the encrypted volume and
    never enters this repository or its database.
  - Pay rates, SSNs, and deposit accounts are synthetic, derived
    deterministically from the incumbent employee number so re-runs agree.

Run via scripts/demo.sh, which starts the stack and exports the shared dev
HPKE key (USALI_PII_HPKE_PRIVATE_KEY) so the sealed synthetic PII this script
plants can be opened by the running API:

    scripts/demo.sh /Volumes/Employees/inn-flow-roster-2026-07-18.json

The demo world (once, guarded by a sentinel audit event):
  - Two closed biweekly periods of punches (2026-06-22..07-05, 07-06..07-19)
    with varied day lengths, assembled, approved, and promoted — so timecards,
    labor facts, Schedule 14/15, and CA sick-leave accrual all have history.
    The sample PDFs (business date 2026-07-07) land revenue facts in the same
    window, so an SOS over 07-06..07-19 prices labor against real revenue.
  - One mid-period raise (a dated AssignmentRate change), one employee with no
    rate on file, one with payroll_data_complete=False — the pay-run preflight
    blocker showcase. All three live at ONE property (G6), so the OTHER
    property (the sick department's) preflights clean and its runs EXECUTE:
    sick hours ride its period-2 submission (G3), and editing the chain
    star's deposit split between runs demos the silent re-sync (G2/G4)
    instead of a stale-payload blocker.
  - The settle story (I5): a period-0 run at the clean property is filed by
    the seed itself, then a corrected evening shift lands AFTER payment —
    unlinked (H1), named by preflight (H4), and resolved live through the
    full loop: reopen → re-approve → settle the drift (I3) → green.
  - Sealed payroll profiles + deposit chains (one 2-account chain), sick
    opening balances and one usage, a published schedule for the coming week,
    a few open punches from yesterday, and kiosk devices with printed tokens.
  - The demand story (J6): one audited CRM pull through the config-selected
    Delphi adapter against the local mock — the fixed world's fat Thursday
    (2026-08-06: 132 on the books + a 50-room block spread over two groups)
    renders as chips and labels on the Schedule page, week of 2026-08-03.
    Contact and rate salt in the mock payloads is dropped unread, counted
    by field name in the talking points.
  - Face matching (Pillar F, when enabled and models are fetched): one hourly
    worker per property enrolled with the committed SYNTHETIC faces
    (tests/fixtures/faces/ — these people do not exist), and the open punches
    stamped green/red/grey so the timecard approval gate demos immediately.
    Real faces are NEVER seeded as reference photos.
"""

import argparse
import calendar
import json
import os
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import httpx  # noqa: E402
from sqlalchemy import func, select, update  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from usali import arap, bridge, budget, fiscal, gl_chart, gl_posting, inventory  # noqa: E402
from usali.config import get_settings  # noqa: E402
from usali.db import make_engine, make_session_factory  # noqa: E402
from usali.deposit_accounts import account_slot, routing_slot  # noqa: E402
from usali.ingestion import process_document, record_coverage  # noqa: E402
from usali.keycloak_admin import KeycloakAdminClient, KeycloakAdminError  # noqa: E402
from usali.kiosk import mint_device_token  # noqa: E402
from usali.labor import promote_timecard  # noqa: E402
from usali.mapping.loader import load_mappings  # noqa: E402
from usali.mapping.property_registry import seed_properties  # noqa: E402
from usali.mapping.schedules import seed_schedules  # noqa: E402
from usali.crm_pull import store_pull  # noqa: E402
from usali.integrations import DEMAND_FEED, connected_provider  # noqa: E402
from usali.models import (  # noqa: E402
    ApBill,
    ApVendor,
    AssignmentRate,
    AuditEvent,
    BudgetLine,
    BudgetVersion,
    DepositAccount,
    Employee,
    EmployeeAssignment,
    EmployeePayrollProfile,
    FiscalCalendar,
    GlAccount,
    GlPostingLedger,
    IngestBatch,
    JournalEntry,
    JournalLine,
    KioskDevice,
    OutOfOrderRoom,
    PaySchedule,
    Property,
    PropertyBridgeConfig,
    PropertyDebtTranche,
    PropertyStatConfig,
    Punch,
    RoleAssignment,
    RoomInventory,
    Schedule,
    Shift,
    SickLeaveLedger,
    StrBenchmarkFact,
    StrReportRun,
    UsaliFinancialFact,
    UsaliStatisticFact,
)
from usali.opener import SoftwareOpener, seal_for_test  # noqa: E402
from usali.payroll_run import execute_pay_run  # noqa: E402
from usali.roster_seed import (  # noqa: E402
    _FORBIDDEN_COLUMNS,
    RosterRow,
    _department_id,
    seed_roster,
)
from usali.sick_leave import cap_hours_on  # noqa: E402
from usali.tenancy import (  # noqa: E402
    FOUNDING_ORG_ID,
    OrgBoundSessionFactory,
    current_org_id,
    is_org_instrumented,
)
from usali.timecards import assemble_timecard  # noqa: E402

# ---------------------------------------------------------------- import rules

# The Inn-Flow EHIDs, mapped onto the property registry (mapping/properties.yaml).
EHID_TO_PROPERTY = {"SJCES": "HISJ", "58033": "SSSJ"}

PAY_TYPE_MAP = {
    "Hourly Wage": "hourly",
    "Salary Exempt from OT": "salary",
    "Exclude from Payroll": "exclude_from_payroll",
}

# Inn-Flow job titles -> demo departments. Anything unmapped becomes its own
# title-cased department rather than failing: a new job title in a re-export
# should not block a demo.
POSITION_TO_DEPARTMENT = {
    "BREAKFAST ATTENDANT": "Breakfast",
    "FACILITIES ENG": "Maintenance",
    "FRONT DESK ASSOCIATE": "Front Desk",
    "FRONT OFFICE": "Front Desk",
    "NIGHT AUDITOR": "Front Desk",
    "GENERAL MANAGER": "Administration",
    "HOUSEKEEPER": "Housekeeping",
    "LAUNDRY ATTENDANT": "Laundry",
}

# The only per-employee fields this importer will read. Everything else is
# dropped unread — see _filter_record.
ALLOWED_KEYS = frozenset({
    "employee_number", "username", "first_name", "last_name",
    "status", "pay_type", "ehids", "role", "positions",
})

ANCHOR = date(2026, 1, 5)  # settings.payroll_period_anchor (a Monday)
# The two most recent CLOSED biweekly periods on the anchor grid; the sample
# PDFs' revenue facts (2026-07-07) fall inside the second.
PERIOD_STARTS = (date(2026, 6, 22), date(2026, 7, 6))
# The settle story's period (I5): filed BEFORE the demo's two, its run
# submitted by the SEED itself — so the late corrected shift has paid
# history to drift against and the reopen -> re-approve -> settle loop
# can be walked live to a green preflight.
PERIOD0_START = PERIOD_STARTS[0] - timedelta(days=14)
PERIOD_DAYS = 14


class DemoRosterError(Exception):
    pass


@dataclass(frozen=True)
class DemoWorker:
    ref: int  # incumbent employee number: the idempotency + determinism key
    full_name: str
    pay_type: str  # already mapped to PAY_TYPES
    # (property_id, department_name) per EHID assignment; index 0 is primary.
    placements: tuple[tuple[str, str], ...]


def _filter_record(raw: dict, dropped: dict[str, int]) -> dict:
    """Return only the allowlisted fields; count dropped keys BY NAME.

    Never reads a dropped value — `raw[key]` is simply not touched for keys
    outside the allowlist, so compensation data in a future re-export cannot
    leak into logs, errors, or the database through this path.
    """
    for key in raw.keys() - ALLOWED_KEYS:
        dropped[key] += 1
    return {k: raw[k] for k in raw.keys() & ALLOWED_KEYS}


def load_demo_roster(path: Path) -> tuple[list[DemoWorker], list[str]]:
    """Parse the export; return active workers + human-readable filter report."""
    with path.open() as fh:
        data = json.load(fh)

    actives = data.get("employees")
    if not isinstance(actives, list) or not actives:
        raise DemoRosterError("export has no employees[] list")

    dropped: dict[str, int] = defaultdict(int)
    workers: list[DemoWorker] = []
    for raw in actives:
        rec = _filter_record(raw, dropped)
        ref = rec.get("employee_number")
        first, last = rec.get("first_name", ""), rec.get("last_name", "")
        full_name = f"{first} {last}".strip()
        if not isinstance(ref, int) or not full_name:
            raise DemoRosterError(
                "a roster record is missing employee_number or a name "
                "(values withheld; inspect the export on the volume)"
            )
        pay_type = PAY_TYPE_MAP.get(rec.get("pay_type", ""))
        if pay_type is None:
            raise DemoRosterError(
                f"employee_number {ref}: unrecognized pay_type "
                "(value withheld; expected one of "
                f"{sorted(PAY_TYPE_MAP)})"
            )
        ehids = rec.get("ehids") or []
        positions = rec.get("positions") or []
        if not ehids:
            raise DemoRosterError(f"employee_number {ref}: no EHIDs")
        placements = []
        for i, ehid in enumerate(ehids):
            prop = EHID_TO_PROPERTY.get(ehid)
            if prop is None:
                raise DemoRosterError(
                    f"employee_number {ref}: unknown EHID {ehid!r} "
                    f"(known: {sorted(EHID_TO_PROPERTY)})"
                )
            # positions[] is "one per EHID assignment" (export field notes).
            title = positions[i] if i < len(positions) else None
            dept = (
                POSITION_TO_DEPARTMENT.get(title, title.title())
                if title else "Unassigned"
            )
            placements.append((prop, dept))
        workers.append(DemoWorker(
            ref=ref, full_name=full_name, pay_type=pay_type,
            placements=tuple(placements),
        ))

    report = []
    inactive = data.get("inactive_employees") or []
    if inactive:
        report.append(
            f"skipped {len(inactive)} inactive employees (the export marks its "
            "inactive set as partial; the demo seeds active staff only)"
        )
    for key, n in sorted(dropped.items()):
        sensitive = any(tok in key.lower() for tok in _FORBIDDEN_COLUMNS)
        tag = "COMPENSATION/IDENTIFIER — value never read" if sensitive else "unused"
        report.append(f"dropped field {key!r} on {n} record(s) [{tag}]")
    return workers, report


# ------------------------------------------------------------ synthetic money

_BASE_RATE = {
    "Housekeeping": Decimal("21.00"), "Laundry": Decimal("20.00"),
    "Front Desk": Decimal("22.00"), "Breakfast": Decimal("19.00"),
    "Maintenance": Decimal("28.00"), "Administration": Decimal("30.00"),
}


def _rate_for(worker: DemoWorker, department: str) -> Decimal:
    """SYNTHETIC hourly rate: department base + a deterministic per-person
    wiggle from the incumbent employee number. Bears no relationship to what
    anyone is actually paid."""
    base = _BASE_RATE.get(department, Decimal("20.00"))
    return base + Decimal(worker.ref % 7) * Decimal("0.25")


def _ssn_for(worker: DemoWorker) -> bytes:
    # 900-xx range is never issued as an SSN; unmistakably synthetic.
    return f"900-55-{worker.ref % 10000:04d}".encode()


def _account_for(worker: DemoWorker) -> bytes:
    return f"0001{worker.ref % 100000:05d}".encode()


_DEMO_ROUTING = b"021000021"  # a well-known test routing number


# --------------------------------------------------------------- world seeding

def _seed_base(session: Session) -> None:
    seed_schedules(session, str(REPO_ROOT / "mapping" / "usali_schedules.yaml"))
    load_mappings(session, str(REPO_ROOT / "mapping" / "opera.yaml"))
    load_mappings(session, str(REPO_ROOT / "mapping" / "autoclerk.yaml"))
    load_mappings(session, str(REPO_ROOT / "mapping" / "choiceadvantage.yaml"))
    load_mappings(session, str(REPO_ROOT / "mapping" / "hotelkey.yaml"))
    seed_properties(session, str(REPO_ROOT / "mapping" / "properties.yaml"))
    session.commit()


def _seed_people(session: Session, workers: list[DemoWorker]) -> None:
    """Roster people via the guarded seed path, then the demo extras the CSV
    path deliberately does not do: secondary placements and backdating."""
    from usali.keycloak_admin import InMemoryKeycloakAdmin

    # No roster row carries an operator role, so Keycloak is never called —
    # the in-memory admin keeps this seed independent of the realm being up.
    kc = InMemoryKeycloakAdmin()
    by_primary: dict[str, list[RosterRow]] = defaultdict(list)
    for w in workers:
        prop, dept = w.placements[0]
        by_primary[prop].append(RosterRow(
            full_name=w.full_name, pay_type=w.pay_type, department=dept,
            employee_ref=str(w.ref),
        ))
    for prop, rows in sorted(by_primary.items()):
        result = seed_roster(session, kc, rows, property_id=prop,
                             actor_subject="demo-seed")
        print(f"  {prop}: {result.created} created, {result.skipped} existing, "
              f"{result.departments_created} new department(s)")

    ids = _employee_ids(session, workers)

    # Secondary placements: the export pairs positions[i] with ehids[i], so a
    # person can hold a different job at the other property.
    for w in workers:
        for prop, dept in w.placements[1:]:
            emp_id = ids[w.full_name]
            exists = session.execute(
                select(EmployeeAssignment).where(
                    EmployeeAssignment.employee_id == emp_id,
                    EmployeeAssignment.property_id == prop,
                )
            ).scalar_one_or_none()
            if exists is None:
                dept_id, _ = _department_id(session, prop, dept)
                session.add(EmployeeAssignment(
                    employee_id=emp_id, property_id=prop,
                    department_id=dept_id, is_primary=False, status="active",
                    effective_from=ANCHOR,
                ))

    # Onboarding stamps hire_date/effective_from with TODAY; the demo's worked
    # periods are in June/July, so backdate everyone to the payroll anchor —
    # otherwise rate resolution finds no placement on the worked days.
    emp_ids = list(ids.values())
    session.execute(update(Employee).where(Employee.employee_id.in_(emp_ids))
                    .values(hire_date=ANCHOR))
    session.execute(
        update(EmployeeAssignment)
        .where(EmployeeAssignment.employee_id.in_(emp_ids))
        .values(effective_from=ANCHOR)
    )
    session.commit()


def _employee_ids(session: Session, workers: list[DemoWorker]) -> dict[str, int]:
    names = [w.full_name for w in workers]
    rows = session.execute(
        select(Employee.full_name, Employee.employee_id)
        .where(Employee.full_name.in_(names))
    ).all()
    ids: dict[str, int] = {}
    for name, emp_id in rows:
        if name in ids:
            raise DemoRosterError(
                f"two employee rows share the name {name!r}; refusing to guess "
                "which is the roster person. Wipe and re-seed (demo.sh --fresh)."
            )
        ids[name] = emp_id
    missing = set(names) - set(ids)
    if missing:
        raise DemoRosterError(f"{len(missing)} roster people never seeded")
    return ids


def _workdays(worker: DemoWorker, period_start: date) -> list[tuple[date, int]]:
    """(business_date, shift_hours) for one period: 5 days a week, start-day
    and shift length varied by employee number so day-length data (and the CA
    sick caps derived from it) differ across people. ref%5==0 people pull one
    10h day a week — daily-OT material."""
    days = []
    first = worker.ref % 2  # 0: Mon-Fri, 1: Tue-Sat
    length = 7 + worker.ref % 3
    for week in (0, 1):
        for i in range(5):
            day = period_start + timedelta(days=week * 7 + first + i)
            hours = 10 if worker.ref % 5 == 0 and i == 3 else length
            days.append((day, hours))
    return days


def _punch_period(session: Session, emp_id: int, worker: DemoWorker,
                  kiosks: dict[str, int], period_start: date,
                  skip: frozenset[date] = frozenset()) -> None:
    """Punches at the PRIMARY property's kiosk — except dual-property people,
    who spend the last two workdays of each week at their second hotel.
    Promotion splits each day's hours by where they were worked (combined-first
    overtime, then apportioned), so this is the cross-property payroll story —
    and it also puts enough distinct priced people at the smaller property to
    clear the ≥2-employee disclosure floor on its SOS. `skip` drops whole
    days: the sick stars were OUT on their usage day, so they must not also
    punch a full shift on it — worked + full-day sick on one date is the
    double-pay shape the G7 stacking guard refuses by name."""
    for i, (day, hours) in enumerate(_workdays(worker, period_start)):
        if day in skip:
            continue
        prop = (worker.placements[1][0]
                if len(worker.placements) > 1 and i % 5 >= 3
                else worker.placements[0][0])
        for punch_type, hour in (("clock_in", 9), ("clock_out", 9 + hours)):
            session.add(Punch(
                employee_id=emp_id, kiosk_device_id=kiosks[prop],
                punch_type=punch_type,
                punched_at=datetime(day.year, day.month, day.day, hour,
                                    tzinfo=UTC),
                business_date=day,
            ))


def _founding_factory() -> OrgBoundSessionFactory:
    """A founding-org-bound session factory — the shape `integrations`'
    `resolve_*` takes (OH-17). Built fresh rather than threaded down from
    `main`, so the two seams below keep their zero-argument shape and stay
    monkeypatchable by the G6 tests. Cheap: each is called once per seed, and
    the engine connects lazily."""
    return OrgBoundSessionFactory(
        make_session_factory(make_engine(get_settings().db_url)),
        FOUNDING_ORG_ID,
    )


def _payroll_provider():
    """The same adapter the API process uses (the C2 seam) — a module-level
    function so the G6 tests can point it at the in-process mock instead of
    the :9300 dev service.

    Returns a `ResolvedPayroll` (adapter + provider NAME), matching the API
    seam exactly: the name is what `execute_pay_run` keys ProviderEmployeeRefs
    on, so it must come from the same row the adapter did.

    Since OH-17 it resolves from the founding org's `org_integration_credential`
    row, not from `settings.payroll_provider`. `_seed_base` runs first and
    commits that row (seed_properties -> ensure_default_org), so the row is
    there by the time `_seed_world` calls this — and payroll has no OFF state
    (the row is seeded unconditionally), so a None here means the seed order
    broke rather than that the demo is unconfigured. Say so instead of handing
    back a None that surfaces as an AttributeError three frames later."""
    from usali import integrations

    resolved = integrations.resolve_payroll(_founding_factory())
    if resolved is None:
        raise RuntimeError(
            "the founding org has no payroll credential row — _seed_base "
            "(seed_properties -> ensure_default_org) must run and COMMIT "
            "before _seed_world resolves the payroll seam"
        )
    return resolved


def _crm_feed():
    """The same demand feed the API uses (the J4/L5 seam) — None when the
    founding org has no demand_feed credential row, which is what an unset
    USALI_CRM_PROVIDER leaves behind (demo.sh sets delphi). The demo seeds the
    FOUNDING org, and OH-17 makes that row the single source for both the
    provider name and its credentials. Tests point this at the in-process
    mock."""
    from usali import integrations

    return integrations.resolve_crm_feed(_founding_factory())


# The Delphi mock's world is FIXED: the week of 2026-08-03, a fat Thursday
# group block landing 2026-08-06. The pull windows THAT week (plus the
# endpoint's 90-day span) rather than a today-relative horizon — this is a
# talking-point world with anchored dates, like the pay periods above.
DEMAND_WEEK = date(2026, 8, 3)


def _seed_property_config(session: Session) -> None:
    """Per-property config (room inventory, fiscal calendars, OOO, stat
    config — issues #8/#9), IDEMPOTENT and run on EVERY seed.

    Deliberately OUTSIDE the `_seed_world` sentinel: these are additive
    config rows a re-deploy must be able to BACKFILL onto an already-seeded
    world. `_seed_world` is sentinel-sealed and cannot re-run, so config
    that once lived there never reached a world seeded before it was added —
    that is how the live demo ended up with no room inventory, failing every
    performance/availability query. Find-or-create keeps a re-run a no-op.

    HISJ: calendar-month fiscal year with a mid-history inventory change (the
    effective-dated path); nets comp/house-use out of ADR's denominator.
    SSSJ: 4-4-5 fiscal year; ROOMS_OCCUPIED as reported.
    """
    def _room(
        property_id: str,
        effective_date: date,
        total_rooms: int,
        *,
        legacy_defaults: tuple[int, ...] = (),
    ) -> None:
        exists = session.execute(
            select(RoomInventory).where(
                RoomInventory.property_id == property_id,
                RoomInventory.effective_date == effective_date,
            )
        ).scalar_one_or_none()
        if exists is None:
            session.add(RoomInventory(property_id=property_id,
                                      effective_date=effective_date,
                                      total_rooms=total_rooms))
        elif exists.total_rooms in legacy_defaults:
            exists.total_rooms = total_rooms

    def _fiscal(property_id: str, **kwargs: object) -> None:
        if session.get(FiscalCalendar, property_id) is None:
            session.add(FiscalCalendar(property_id=property_id, **kwargs))

    def _stat(property_id: str, adr_room_basis: str) -> None:
        if session.get(PropertyStatConfig, property_id) is None:
            session.add(PropertyStatConfig(property_id=property_id,
                                           adr_room_basis=adr_room_basis))

    # Aligned with synthetic_year._ROOMS (HISJ=120, SSSJ=62) so the demo
    # occupancy denominator reconciles cleanly without phantom discrepancies.
    _room("HISJ", date(2025, 1, 1), 122, legacy_defaults=(140,))
    _room("HISJ", date(2026, 3, 1), 120, legacy_defaults=(138,))
    _room("SSSJ", date(2025, 1, 1), 62, legacy_defaults=(90,))
    _fiscal("HISJ", calendar_type="calendar_month",
            fiscal_year_start_month=1, week_start_weekday=None)
    _fiscal("SSSJ", calendar_type="445",
            fiscal_year_start_month=1, week_start_weekday=6)
    _stat("HISJ", "exclude_comp_house")
    _stat("SSSJ", "as_reported")

    # One OOO block (HISJ renovation). OOO has no natural unique key, so a
    # re-run is guarded on the block's own shape to avoid stacking duplicates.
    ooo_exists = session.execute(
        select(OutOfOrderRoom).where(
            OutOfOrderRoom.property_id == "HISJ",
            OutOfOrderRoom.start_date == date(2026, 2, 2),
            OutOfOrderRoom.end_date == date(2026, 2, 8),
            OutOfOrderRoom.reason_code == "renovation",
        )
    ).scalar_one_or_none()
    if ooo_exists is None:
        session.add(OutOfOrderRoom(
            property_id="HISJ", start_date=date(2026, 2, 2),
            end_date=date(2026, 2, 8), room_count=3, reason_code="renovation",
            note="Wing 2 soft-goods refresh"))
    session.commit()


# --------------------------------------------------------- accounting backfill

_ACCOUNTING_PROPERTIES: tuple[str, ...] = ("HISJ", "SSSJ")
_ACCOUNTING_START = date(2026, 5, 1)
_ACCOUNTING_END = date(2026, 7, 31)
_ACCOUNTING_MONTHS: tuple[int, ...] = (5, 6, 7, 8, 9, 10, 11, 12)
_DEMO_BUDGET_NAME = "2026 Operating Budget (Baseline)"
_Q2 = Decimal("0.01")
_Q4 = Decimal("0.0001")

# Four realistic monthly operating vendors per property.
# (invoice_code, vendor_name, account_code, terms_days, line_description)
_DEMO_AP_VENDORS: tuple[tuple[str, str, str, int, str], ...] = (
    (
        "ROOMS",
        "Cintas Hospitality Linen",
        "5100",
        30,
        "Rooms linen, guest supplies & contracted housekeeping",
    ),
    (
        "ADMIN",
        "Brand Franchise Services",
        "5200",
        30,
        "Monthly franchise royalty, reservation & A&G services",
    ),
    (
        "OTA",
        "Expedia Partner Central",
        "5300",
        15,
        "OTA booking commissions & digital channel marketing",
    ),
    (
        "UTIL",
        "Pacific Gas & Electric",
        "5500",
        20,
        "Electricity, natural gas & water utilities",
    ),
)

# Monthly non-labor opex shares of posted monthly operating revenue.
# Calibrated so HISJ lands around 44.5%–45.5% GOP margin (select-service peak
# summer leverage) and SSSJ lands around 39.5%–42.2% GOP margin (economy hotel
# with summer utilities/OTA pressure).
_AP_EXPENSE_SHARES: dict[str, dict[int, dict[str, Decimal]]] = {
    "HISJ": {
        5: {"ROOMS": Decimal("0.215"), "ADMIN": Decimal("0.150"), "OTA": Decimal("0.115"), "UTIL": Decimal("0.075")},
        6: {"ROOMS": Decimal("0.210"), "ADMIN": Decimal("0.148"), "OTA": Decimal("0.112"), "UTIL": Decimal("0.080")},
        7: {"ROOMS": Decimal("0.205"), "ADMIN": Decimal("0.145"), "OTA": Decimal("0.110"), "UTIL": Decimal("0.085")},
        8: {"ROOMS": Decimal("0.208"), "ADMIN": Decimal("0.146"), "OTA": Decimal("0.112"), "UTIL": Decimal("0.086")},
        9: {"ROOMS": Decimal("0.212"), "ADMIN": Decimal("0.148"), "OTA": Decimal("0.114"), "UTIL": Decimal("0.082")},
        10: {"ROOMS": Decimal("0.215"), "ADMIN": Decimal("0.150"), "OTA": Decimal("0.116"), "UTIL": Decimal("0.078")},
        11: {"ROOMS": Decimal("0.222"), "ADMIN": Decimal("0.154"), "OTA": Decimal("0.118"), "UTIL": Decimal("0.080")},
        12: {"ROOMS": Decimal("0.228"), "ADMIN": Decimal("0.158"), "OTA": Decimal("0.120"), "UTIL": Decimal("0.084")},
    },
    "SSSJ": {
        5: {"ROOMS": Decimal("0.225"), "ADMIN": Decimal("0.155"), "OTA": Decimal("0.118"), "UTIL": Decimal("0.080")},
        6: {"ROOMS": Decimal("0.225"), "ADMIN": Decimal("0.155"), "OTA": Decimal("0.120"), "UTIL": Decimal("0.085")},
        7: {"ROOMS": Decimal("0.230"), "ADMIN": Decimal("0.158"), "OTA": Decimal("0.122"), "UTIL": Decimal("0.095")},
        8: {"ROOMS": Decimal("0.228"), "ADMIN": Decimal("0.156"), "OTA": Decimal("0.122"), "UTIL": Decimal("0.094")},
        9: {"ROOMS": Decimal("0.226"), "ADMIN": Decimal("0.156"), "OTA": Decimal("0.120"), "UTIL": Decimal("0.088")},
        10: {"ROOMS": Decimal("0.228"), "ADMIN": Decimal("0.158"), "OTA": Decimal("0.120"), "UTIL": Decimal("0.084")},
        11: {"ROOMS": Decimal("0.232"), "ADMIN": Decimal("0.160"), "OTA": Decimal("0.122"), "UTIL": Decimal("0.086")},
        12: {"ROOMS": Decimal("0.236"), "ADMIN": Decimal("0.162"), "OTA": Decimal("0.124"), "UTIL": Decimal("0.090")},
    },
}

# Budget-to-actual multipliers per (property, period_num) so /budgets variance
# reporting tells a sharp, realistic story across May–December 2026: HISJ
# beating peak/fall revenue and controlling costs; SSSJ slightly behind revenue
# and over budget on utilities.
_BUDGET_REV_MULT: dict[str, dict[int, Decimal]] = {
    "HISJ": {
        5: Decimal("1.01"), 6: Decimal("0.98"), 7: Decimal("0.96"),
        8: Decimal("0.97"), 9: Decimal("0.98"), 10: Decimal("0.97"),
        11: Decimal("0.99"), 12: Decimal("0.98"),
    },
    "SSSJ": {
        5: Decimal("0.99"), 6: Decimal("1.01"), 7: Decimal("1.03"),
        8: Decimal("1.02"), 9: Decimal("1.01"), 10: Decimal("1.02"),
        11: Decimal("1.03"), 12: Decimal("1.02"),
    },
}
_BUDGET_EXP_MULT: dict[str, dict[int, dict[str, Decimal]]] = {
    "HISJ": {
        5: {"5100": Decimal("1.00"), "5200": Decimal("1.00"), "5300": Decimal("1.01"), "5500": Decimal("1.02")},
        6: {"5100": Decimal("1.02"), "5200": Decimal("1.01"), "5300": Decimal("1.02"), "5500": Decimal("1.03")},
        7: {"5100": Decimal("1.03"), "5200": Decimal("1.02"), "5300": Decimal("1.03"), "5500": Decimal("1.04")},
        8: {"5100": Decimal("1.02"), "5200": Decimal("1.01"), "5300": Decimal("1.02"), "5500": Decimal("1.03")},
        9: {"5100": Decimal("1.01"), "5200": Decimal("1.01"), "5300": Decimal("1.02"), "5500": Decimal("1.02")},
        10: {"5100": Decimal("1.02"), "5200": Decimal("1.01"), "5300": Decimal("1.02"), "5500": Decimal("1.03")},
        11: {"5100": Decimal("1.01"), "5200": Decimal("1.00"), "5300": Decimal("1.01"), "5500": Decimal("1.02")},
        12: {"5100": Decimal("1.01"), "5200": Decimal("1.01"), "5300": Decimal("1.02"), "5500": Decimal("1.03")},
    },
    "SSSJ": {
        5: {"5100": Decimal("0.99"), "5200": Decimal("1.00"), "5300": Decimal("0.99"), "5500": Decimal("0.97")},
        6: {"5100": Decimal("0.98"), "5200": Decimal("0.99"), "5300": Decimal("0.98"), "5500": Decimal("0.95")},
        7: {"5100": Decimal("0.97"), "5200": Decimal("0.98"), "5300": Decimal("0.96"), "5500": Decimal("0.91")},
        8: {"5100": Decimal("0.98"), "5200": Decimal("0.99"), "5300": Decimal("0.97"), "5500": Decimal("0.93")},
        9: {"5100": Decimal("0.99"), "5200": Decimal("0.99"), "5300": Decimal("0.98"), "5500": Decimal("0.95")},
        10: {"5100": Decimal("0.98"), "5200": Decimal("0.99"), "5300": Decimal("0.97"), "5500": Decimal("0.94")},
        11: {"5100": Decimal("0.97"), "5200": Decimal("0.98"), "5300": Decimal("0.97"), "5500": Decimal("0.93")},
        12: {"5100": Decimal("0.98"), "5200": Decimal("0.98"), "5300": Decimal("0.97"), "5500": Decimal("0.92")},
    },
}
_BUDGET_OCC_MULT: dict[str, dict[int, Decimal]] = {
    "HISJ": {
        5: Decimal("1.005"), 6: Decimal("0.985"), 7: Decimal("0.970"),
        8: Decimal("0.980"), 9: Decimal("0.985"), 10: Decimal("0.975"),
        11: Decimal("0.990"), 12: Decimal("0.985"),
    },
    "SSSJ": {
        5: Decimal("0.995"), 6: Decimal("1.005"), 7: Decimal("1.020"),
        8: Decimal("1.015"), 9: Decimal("1.010"), 10: Decimal("1.015"),
        11: Decimal("1.020"), 12: Decimal("1.015"),
    },
}

# Below-GOP bridge & debt schedule parameters calibrated so:
#   - HISJ July 2026 DSCR lands in 1.55x–1.75x (healthy green headroom vs 1.25x)
#   - SSSJ July 2026 DSCR lands in 1.28x–1.36x (passing, tight covenant watch)
_BRIDGE_DEMO_CONFIG: dict[str, dict[str, Decimal]] = {
    "HISJ": {
        "base_mgmt_fee_pct": Decimal("0.0300"),
        "incentive_mgmt_fee_pct": Decimal("0.0000"),
        "ffe_reserve_pct": Decimal("0.0400"),
        "monthly_property_tax": Decimal("18500.00"),
        "monthly_insurance": Decimal("6500.00"),
        "monthly_rent_fixed": Decimal("0.00"),
        "monthly_depreciation": Decimal("42000.00"),
        "min_dscr_covenant": Decimal("1.2500"),
    },
    "SSSJ": {
        "base_mgmt_fee_pct": Decimal("0.0300"),
        "incentive_mgmt_fee_pct": Decimal("0.0000"),
        "ffe_reserve_pct": Decimal("0.0400"),
        "monthly_property_tax": Decimal("6800.00"),
        "monthly_insurance": Decimal("2700.00"),
        "monthly_rent_fixed": Decimal("0.00"),
        "monthly_depreciation": Decimal("14500.00"),
        "min_dscr_covenant": Decimal("1.2500"),
    },
}

_DEBT_DEMO_TRANCHES: dict[str, dict[str, object]] = {
    "HISJ": {
        "lender_name": "First Republic Commercial Bank",
        "tranche_name": "First Republic Senior Hotel Loan",
        "original_principal": Decimal("18500000.00"),
        "current_balance": Decimal("17200000.00"),
        "annual_interest_rate": Decimal("0.06250"),
        "monthly_principal": Decimal("44000.00"),
        "monthly_interest": Decimal("89583.33"),
        "start_date": date(2023, 1, 1),
        "maturity_date": date(2033, 1, 1),
        "notes": "Senior fixed-rate hotel mortgage (demo seed)",
    },
    "SSSJ": {
        "lender_name": "Pacific Coast Business Bank",
        "tranche_name": "Pacific Coast SBA 504 Loan",
        "original_principal": Decimal("6100000.00"),
        "current_balance": Decimal("5650000.00"),
        "annual_interest_rate": Decimal("0.06500"),
        "monthly_principal": Decimal("12895.83"),
        "monthly_interest": Decimal("30604.17"),
        "start_date": date(2024, 1, 1),
        "maturity_date": date(2034, 1, 1),
        "notes": "SBA 504 senior facility with 1.25x DSCR covenant (demo seed)",
    },
}


def _posted_gl_nets_for_window(
    session: Session,
    *,
    property_id: str,
    start: date,
    end: date,
    accounts: dict[str, GlAccount],
) -> dict[str, Decimal]:
    """Posted GL balances by account_code signed by normal balance."""
    rows = session.execute(
        select(
            JournalLine.account_code,
            JournalLine.posting,
            func.coalesce(func.sum(JournalLine.amount), Decimal("0")),
        )
        .join(JournalEntry, JournalLine.entry_id == JournalEntry.entry_id)
        .where(
            JournalEntry.property_id == property_id,
            JournalEntry.business_date >= start,
            JournalEntry.business_date <= end,
        )
        .group_by(JournalLine.account_code, JournalLine.posting)
    ).all()
    dr: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    cr: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    for code, posting, raw_amt in rows:
        amt = Decimal(str(raw_amt))
        if posting == "Debit":
            dr[code] += amt
        else:
            cr[code] += amt
    out: dict[str, Decimal] = {}
    for code in set(dr) | set(cr):
        acct = accounts.get(code)
        if acct is None:
            continue
        if acct.account_type in ("income", "liability", "equity"):
            out[code] = cr[code] - dr[code]
        else:
            out[code] = dr[code] - cr[code]
    return out


def _seed_accounting_demo(session: Session) -> None:
    """Idempotent accounting backfill (GL posting, AP bills, 2026 baseline
    budgets, and GOP bridge / debt schedules) for May–July 2026 across HISJ
    and SSSJ.

    Lives OUTSIDE the `_seed_world` sentinel so a redeploy backfills it cleanly
    onto the already-seeded `demo.mandati.ai` database, while repeat runs (such
    as `smoke_cloud.sh`) skip existing rows and finish in a fraction of a second.

    Note: posts `pms_daily` only (never `payroll_accrual`) so single-employee
    departments in the demo roster never trigger ADR-006 GOP suppression across
    monthly performance/bridge views.
    """
    org_id = current_org_id(session) if is_org_instrumented(session) else FOUNDING_ORG_ID

    # 1. Default USALI chart of accounts (insert-only, idempotent).
    inserted_accts = gl_chart.seed_chart(session, org_id=org_id)
    gl_chart.fill_usali(session, org_id=org_id)
    if inserted_accts:
        session.commit()

    # Discover all seeded financial facts from May 2026 onward (naturally
    # covering May–July in fixed unit tests AND May–today in cloud demos).
    fact_pairs = set(
        session.execute(
            select(UsaliFinancialFact.property_id, UsaliFinancialFact.business_date)
            .where(
                UsaliFinancialFact.property_id.in_(_ACCOUNTING_PROPERTIES),
                UsaliFinancialFact.business_date >= _ACCOUNTING_START,
            )
            .distinct()
        ).all()
    )
    active_props = sorted({pid for pid, _ in fact_pairs})
    if not active_props:
        print("  no May 2026+ financial facts found — accounting backfill skipped")
        return

    max_fact_date = max(d for _, d in fact_pairs)
    seeded_months = sorted({(d.year, d.month) for _, d in fact_pairs})
    latest_ym = seeded_months[-1]

    # 2. GL Journal Posting for unposted pms_daily dates from 2026-05-01 onward.
    already_posted = set(
        session.execute(
            select(GlPostingLedger.property_id, GlPostingLedger.business_date).where(
                GlPostingLedger.property_id.in_(active_props),
                GlPostingLedger.source_type == "pms_daily",
                GlPostingLedger.status == "posted",
                GlPostingLedger.entry_id.is_not(None),
                GlPostingLedger.business_date >= _ACCOUNTING_START,
                GlPostingLedger.business_date <= max_fact_date,
            )
        ).all()
    )
    to_post = sorted(fact_pairs - already_posted)
    posted_count = 0
    for pid, day in to_post:
        out = gl_posting.post_and_record(
            session,
            property_id=pid,
            business_date=day,
            source_type="pms_daily",
            actor="demo-seed",
        )
        if out.status in ("posted", "reposted"):
            posted_count += 1
    if to_post:
        session.commit()

    active_accounts = gl_posting.chart(session)

    # 3. Realistic posted operating AP bills (4 per property per month, May–July 2026).
    vendors_by_code: dict[str, ApVendor] = {}
    existing_vendors = {
        v.name: v for v in session.execute(select(ApVendor)).scalars().all()
    }
    for inv_code, v_name, acct_code, terms_days, _desc in _DEMO_AP_VENDORS:
        vendor = existing_vendors.get(v_name)
        if vendor is None:
            vendor = arap.create_ap_vendor(
                session,
                property_id=None,
                name=v_name,
                default_account_code=acct_code,
                payment_terms_days=terms_days,
                is_1099=False,
                notes="Demo seed operating vendor",
                actor_subject="demo-seed",
            )
            existing_vendors[v_name] = vendor
        vendors_by_code[inv_code] = vendor

    existing_bills_by_key = {
        (b.property_id, b.invoice_number): b
        for b in session.execute(
            select(ApBill).where(
                ApBill.property_id.in_(active_props),
                ApBill.invoice_number.like("DEMO-%"),
            )
        ).scalars().all()
    }
    bills_created = 0
    bills_settled = 0
    for pid in active_props:
        prop_shares = _AP_EXPENSE_SHARES.get(pid)
        if prop_shares is None:
            continue
        for year, month in seeded_months:
            m_start = date(year, month, 1)
            m_last_day = calendar.monthrange(year, month)[1]
            m_end = min(date(year, month, m_last_day), max_fact_date)
            month_nets = _posted_gl_nets_for_window(
                session,
                property_id=pid,
                start=m_start,
                end=m_end,
                accounts=active_accounts,
            )
            monthly_rev = sum(
                (
                    val
                    for code, val in month_nets.items()
                    if active_accounts[code].account_type == "income"
                ),
                Decimal("0"),
            )
            if monthly_rev <= Decimal("0"):
                continue

            # Mid-month date (15th, or m_end for partial early-month runs) lands
            # cleanly inside both calendar months (HISJ) and 4-4-5 periods (SSSJ).
            bill_date = min(date(year, month, 15), m_end)
            shares = prop_shares.get(month, prop_shares[7])
            for inv_code, _v_name, acct_code, _terms_days, line_desc in _DEMO_AP_VENDORS:
                inv_num = f"DEMO-{pid}-{year}-{month:02d}-{inv_code}"
                existing_bill = existing_bills_by_key.get((pid, inv_num))
                if existing_bill is not None:
                    # Settle previously-open demo bills from prior months once
                    # newer months arrive (e.g. July bills when extending to Dec).
                    if (year, month) < latest_ym and existing_bill.status == "approved":
                        arap.record_ap_payment(
                            session,
                            bill=existing_bill,
                            payment_date=date(year, month, min(28, m_last_day)),
                            amount=Decimal(str(existing_bill.total_amount)),
                            cash_account_code="1000",
                            reference=f"ACH-{inv_num}",
                            actor_subject="demo-seed",
                            actor_username="demo-seed",
                        )
                        bills_settled += 1
                    continue
                amount = (monthly_rev * shares[inv_code]).quantize(_Q2)
                if amount <= Decimal("0"):
                    continue
                bill = arap.create_ap_bill(
                    session,
                    property_id=pid,
                    vendor_id=vendors_by_code[inv_code].vendor_id,
                    invoice_number=inv_num,
                    bill_date=bill_date,
                    due_date=None,
                    lines=[
                        arap.BillLineInput(
                            account_code=acct_code,
                            description=f"{line_desc} ({year}-{month:02d})",
                            amount=amount,
                        )
                    ],
                    memo=f"Monthly operating bill for {year}-{month:02d} (demo seed)",
                    actor_subject="demo-seed",
                    actor_username="demo-seed",
                )
                arap.approve_ap_bill(
                    session,
                    bill=bill,
                    actor_subject="demo-seed",
                    actor_username="demo-seed",
                )
                # Settle every completed prior month so /arap shows paid history
                # alongside open current-month payables.
                if (year, month) < latest_ym:
                    arap.record_ap_payment(
                        session,
                        bill=bill,
                        payment_date=date(year, month, min(28, m_last_day)),
                        amount=amount,
                        cash_account_code="1000",
                        reference=f"ACH-{inv_num}",
                        actor_subject="demo-seed",
                        actor_username="demo-seed",
                    )
                existing_bills_by_key[(pid, inv_num)] = bill
                bills_created += 1
    if bills_created or bills_settled:
        session.commit()

    # 4. Baseline 2026 Annual Budget (creates version if absent; backfills newly
    #    seeded periods like P08–P12 onto an already-existing baseline idempotently).
    budgets_created = 0
    budget_lines_backfilled = 0
    seeded_2026_months = sorted({m for y, m in seeded_months if y == 2026})
    for pid in active_props:
        f_cfg = fiscal.config_for(session, pid)
        if f_cfg is None:
            continue

        version = session.execute(
            select(BudgetVersion).where(
                BudgetVersion.property_id == pid,
                BudgetVersion.fiscal_year == 2026,
                (
                    BudgetVersion.is_baseline.is_(True)
                    | (BudgetVersion.name == _DEMO_BUDGET_NAME)
                ),
            ).limit(1)
        ).scalar_one_or_none()
        created_new = version is None
        if version is None:
            version = BudgetVersion(
                property_id=pid,
                fiscal_year=2026,
                name=_DEMO_BUDGET_NAME,
                status="draft",
                is_baseline=False,
                notes="2026 operating budget calibrated for demo variance reporting",
                created_by="demo-seed",
            )
            session.add(version)
            session.flush()

        existing_line_keys = set(
            session.execute(
                select(
                    BudgetLine.line_kind,
                    BudgetLine.line_code,
                    BudgetLine.period_num,
                ).where(BudgetLine.budget_version_id == version.budget_version_id)
            ).all()
        )

        rev_mults = _BUDGET_REV_MULT[pid]
        exp_mults = _BUDGET_EXP_MULT[pid]
        occ_mults = _BUDGET_OCC_MULT[pid]
        lines_added = 0

        for p_num in seeded_2026_months:
            p_start, p_end = fiscal.resolve_period(f_cfg, f"2026-P{p_num:02d}")
            eff_end = min(p_end, max_fact_date)
            if eff_end < p_start:
                continue
            p_nets = _posted_gl_nets_for_window(
                session,
                property_id=pid,
                start=p_start,
                end=eff_end,
                accounts=active_accounts,
            )
            rev_mult = rev_mults.get(p_num, Decimal("1.00"))
            exp_mult_map = exp_mults.get(p_num, exp_mults[7])
            occ_mult = occ_mults.get(p_num, Decimal("1.00"))

            bud_room_rev = Decimal("0")
            for code in ("4000", "4100", "4200"):
                act = p_nets.get(code, Decimal("0"))
                if act <= Decimal("0"):
                    continue
                bud_amt = (act * rev_mult).quantize(_Q2)
                if code == "4000":
                    bud_room_rev = bud_amt
                key = ("account", code, p_num)
                if key not in existing_line_keys:
                    session.add(
                        BudgetLine(
                            budget_version_id=version.budget_version_id,
                            line_kind="account",
                            line_code=code,
                            period_num=p_num,
                            amount=bud_amt,
                        )
                    )
                    existing_line_keys.add(key)
                    lines_added += 1

            for code in ("5100", "5200", "5300", "5500"):
                act = p_nets.get(code, Decimal("0"))
                if act <= Decimal("0"):
                    continue
                bud_amt = (act * exp_mult_map[code]).quantize(_Q2)
                key = ("account", code, p_num)
                if key not in existing_line_keys:
                    session.add(
                        BudgetLine(
                            budget_version_id=version.budget_version_id,
                            line_kind="account",
                            line_code=code,
                            period_num=p_num,
                            amount=bud_amt,
                        )
                    )
                    existing_line_keys.add(key)
                    lines_added += 1

            # Statistical budget lines (rooms available, occupied, occ %, ADR, RevPAR).
            try:
                avail = Decimal(str(inventory.rooms_available(session, pid, p_start, eff_end)))
            except inventory.InventoryNotConfigured:
                avail = Decimal("0")
            occ_raw = session.execute(
                select(func.sum(UsaliStatisticFact.value)).where(
                    UsaliStatisticFact.property_id == pid,
                    UsaliStatisticFact.business_date >= p_start,
                    UsaliStatisticFact.business_date <= eff_end,
                    UsaliStatisticFact.metric_code == "ROOMS_OCCUPIED",
                    UsaliStatisticFact.period == "DAY",
                    UsaliStatisticFact.is_prior_year.is_(False),
                )
            ).scalar()
            act_occ = Decimal(str(occ_raw)) if occ_raw is not None else Decimal("0")
            if avail > Decimal("0") and act_occ > Decimal("0"):
                bud_occ = min(
                    (act_occ * occ_mult).quantize(Decimal("1")),
                    avail,
                )
                bud_occ_pct = ((bud_occ / avail) * Decimal("100")).quantize(_Q2)
                stat_cells: list[tuple[str, Decimal]] = [
                    ("ROOMS_AVAILABLE", avail),
                    ("ROOMS_OCCUPIED", bud_occ),
                    ("OCCUPANCY_PCT", bud_occ_pct),
                ]
                if bud_room_rev > Decimal("0") and bud_occ > Decimal("0"):
                    stat_cells.append(("ADR", (bud_room_rev / bud_occ).quantize(_Q2)))
                    stat_cells.append(("REVPAR", (bud_room_rev / avail).quantize(_Q2)))
                for stat_code, stat_val in stat_cells:
                    key = ("statistic", stat_code, p_num)
                    if key not in existing_line_keys:
                        session.add(
                            BudgetLine(
                                budget_version_id=version.budget_version_id,
                                line_kind="statistic",
                                line_code=stat_code,
                                period_num=p_num,
                                amount=stat_val,
                            )
                        )
                        existing_line_keys.add(key)
                        lines_added += 1

        if created_new:
            if lines_added > 0:
                session.flush()
                budget.activate_budget_version(
                    session, version=version, actor_subject="demo-seed"
                )
                budgets_created += 1
            else:
                session.delete(version)
                session.flush()
        elif lines_added > 0:
            budget_lines_backfilled += lines_added
            session.flush()
    if budgets_created or budget_lines_backfilled:
        session.commit()

    # 5. GOP Bridge Config & Debt Schedule (idempotent).
    bridge_cfgs = 0
    tranches_created = 0
    for pid in active_props:
        if session.get(PropertyBridgeConfig, pid) is None and pid in _BRIDGE_DEMO_CONFIG:
            cfg_vals = _BRIDGE_DEMO_CONFIG[pid]
            bridge.upsert_bridge_config(
                session,
                property_id=pid,
                base_mgmt_fee_pct=cfg_vals["base_mgmt_fee_pct"],
                incentive_mgmt_fee_pct=cfg_vals["incentive_mgmt_fee_pct"],
                ffe_reserve_pct=cfg_vals["ffe_reserve_pct"],
                monthly_property_tax=cfg_vals["monthly_property_tax"],
                monthly_insurance=cfg_vals["monthly_insurance"],
                monthly_rent_fixed=cfg_vals["monthly_rent_fixed"],
                monthly_depreciation=cfg_vals["monthly_depreciation"],
                min_dscr_covenant=cfg_vals["min_dscr_covenant"],
                actor_subject="demo-seed",
                actor_username="demo-seed",
            )
            bridge_cfgs += 1

        has_tranche = session.execute(
            select(PropertyDebtTranche.tranche_id)
            .where(PropertyDebtTranche.property_id == pid)
            .limit(1)
        ).scalar_one_or_none()
        if has_tranche is None and pid in _DEBT_DEMO_TRANCHES:
            t_spec = _DEBT_DEMO_TRANCHES[pid]
            bridge.create_debt_tranche(
                session,
                property_id=pid,
                lender_name=str(t_spec["lender_name"]),
                tranche_name=str(t_spec["tranche_name"]),
                original_principal=t_spec["original_principal"],  # type: ignore[arg-type]
                current_balance=t_spec["current_balance"],  # type: ignore[arg-type]
                annual_interest_rate=t_spec["annual_interest_rate"],  # type: ignore[arg-type]
                monthly_principal=t_spec["monthly_principal"],  # type: ignore[arg-type]
                monthly_interest=t_spec["monthly_interest"],  # type: ignore[arg-type]
                start_date=t_spec["start_date"],  # type: ignore[arg-type]
                maturity_date=t_spec["maturity_date"],  # type: ignore[arg-type]
                notes=str(t_spec["notes"]),
                actor_subject="demo-seed",
                actor_username="demo-seed",
            )
            tranches_created += 1
    if bridge_cfgs or tranches_created:
        session.commit()

    print(
        f"  accounting demo ({', '.join(active_props)}): "
        f"{inserted_accts} GL account(s) seeded, "
        f"{posted_count} pms_daily JE(s) posted ({len(already_posted)} already posted), "
        f"{bills_created} AP bill(s) posted, "
        f"{budgets_created} 2026 baseline budget(s) "
        f"({budget_lines_backfilled} period line(s) backfilled), "
        f"{bridge_cfgs} bridge config(s), {tranches_created} debt tranche(s)"
    )


def _seed_world(
    session: Session, workers: list[DemoWorker]
) -> tuple[list[str], list[int]]:
    """The run-once demo enrichment. Returns talking-point lines to print
    and the ids of the open punches it created (the stamping population)."""
    ids = _employee_ids(session, workers)
    notes: list[str] = []

    # Pay schedules + one kiosk per property.
    kiosks: dict[str, int] = {}
    kiosk_tokens: dict[str, str] = {}
    for prop in sorted(EHID_TO_PROPERTY.values()):
        session.add(PaySchedule(property_id=prop, frequency="biweekly",
                                anchor=ANCHOR, check_date_offset_days=5))
        token, token_hash = mint_device_token()
        device = KioskDevice(property_id=prop, name=f"Demo Kiosk {prop}",
                             token_hash=token_hash, enrolled_by="demo-seed")
        session.add(device)
        session.flush()
        kiosks[prop] = device.device_id
        kiosk_tokens[prop] = token
    (REPO_ROOT / ".demo-kiosk-token").write_text(
        "".join(f"{p} {t}\n" for p, t in sorted(kiosk_tokens.items()))
    )

    # Property config (room inventory, fiscal calendars, OOO, stat config —
    # issues #8/#9) is NOT seeded here: it lives in `_seed_property_config`,
    # which `main` runs on EVERY seed, outside this run-once sentinel. It was
    # here originally, but `_seed_world` is sentinel-sealed (it inserts
    # punches/pay-runs/etc. unconditionally and cannot re-run), so config
    # added after a world was first seeded never reached an already-seeded
    # demo — the live demo lost room inventory exactly this way. Additive,
    # idempotent config belongs on the always-run path.

    hourly = sorted((w for w in workers if w.pay_type == "hourly"),
                    key=lambda w: w.ref)
    if len(hourly) < 4:
        raise DemoRosterError("fewer than 4 hourly people; demo needs variety")
    # Sick stars come from ONE primary department: the SOS sick-pay block
    # discloses per department per date only with >= 2 distinct priced
    # people, so takers spread across departments would all suppress.
    # Picked FIRST (G6): their property becomes the CLEAN property, whose
    # runs must EXECUTE end to end — sick hours riding the submission (G3)
    # and the between-runs chain-edit re-sync (G2/G4). The intended
    # preflight blockers live at the OTHER property, so the blocker story
    # can never block the executable one.
    by_dept: dict[tuple[str, str], list[DemoWorker]] = defaultdict(list)
    for w in hourly:
        by_dept[w.placements[0]].append(w)
    sick_stars = max(by_dept.values(), key=len)[:3]  # opening sick balances
    clean_prop = sick_stars[0].placements[0][0]
    home = [w for w in hourly if w.placements[0][0] == clean_prop]
    away = [w for w in hourly if w.placements[0][0] != clean_prop]
    if len(away) >= 3:
        raise_star = away[0]        # mid-period raise story
        incomplete_star = away[-2]  # pay-run blocker: paperwork incomplete
        norate_star = away[-1]      # pay-run blocker: no pay rate on file
    else:
        # Single-property (or lopsided) roster: the pre-G6 blind picks.
        # The blocker stories then gum up the executable ones — a tiny
        # demo can live with preflight-only pay-run stories.
        raise_star, norate_star, incomplete_star = (
            hourly[0], hourly[-1], hourly[-2])
    blockers = {raise_star, norate_star, incomplete_star}
    sick_stars = [w for w in sick_stars if w not in blockers]
    if len(sick_stars) < 2:  # tiny roster fallback; sick pay may suppress
        sick_stars = [w for w in hourly if w not in blockers][:3]
    # The chain star hosts the between-runs deposit edit, so they live at
    # the clean property too — and outside the sick cast when possible, so
    # each talking point has its own face.
    chain_pool = (
        [w for w in home if w not in blockers and w not in sick_stars]
        or [w for w in home if w not in blockers]
        or [w for w in hourly if w not in blockers]
    )
    chain_star = chain_pool[0]  # 2-account deposit chain

    # Everyone's paperwork is "in" except the named blocker.
    session.execute(
        update(Employee)
        .where(Employee.employee_id.in_(list(ids.values())),
               Employee.employee_id != ids[incomplete_star.full_name])
        .values(payroll_data_complete=True)
    )

    # SYNTHETIC rates on every placement of every hourly person (except the
    # no-rate star). The raise star's primary rate steps up mid-period.
    assignments = {
        (a.employee_id, a.property_id): a
        for a in session.execute(
            select(EmployeeAssignment).where(
                EmployeeAssignment.employee_id.in_(list(ids.values()))
            )
        ).scalars()
    }
    raise_day = PERIOD_STARTS[1] + timedelta(days=7)  # Monday of week 2
    for w in hourly:
        if w is norate_star:
            continue
        # ONE rate across all of a person's placements: the pay run submits a
        # single rate per employee and refuses when several are in force, so
        # per-placement differentials would blocker-flood every dual-property
        # worker. (Differing placement rates ARE supported — surfacing them
        # through the provider port is the recorded E2/E5 deferral.) The
        # primary placement's department sets the rate.
        for i, (prop, _dept) in enumerate(w.placements):
            a = assignments[(ids[w.full_name], prop)]
            rate = _rate_for(w, w.placements[0][1])
            if w is raise_star and i == 0:
                session.add(AssignmentRate(
                    assignment_id=a.assignment_id, rate_type="regular",
                    amount=str(rate), effective_from=ANCHOR,
                    effective_to=raise_day,
                ))
                session.add(AssignmentRate(
                    assignment_id=a.assignment_id, rate_type="regular",
                    amount=str(rate + Decimal("1.50")),
                    effective_from=raise_day,
                ))
            else:
                session.add(AssignmentRate(
                    assignment_id=a.assignment_id, rate_type="regular",
                    amount=str(rate), effective_from=ANCHOR,
                ))
    notes.append(f"raise: {raise_star.full_name} "
                 f"({raise_star.placements[0][0]}) steps up $1.50 on "
                 f"{raise_day.isoformat()} — mid-period, so the pay run "
                 "REFUSES to average and asks for a period split (intended)")
    notes.append(f"pay-run blockers: {norate_star.full_name} (no rate on "
                 f"file), {incomplete_star.full_name} (paperwork incomplete) "
                 f"— {clean_prop}'s runs stay clean and EXECUTABLE")

    # Sealed SYNTHETIC payroll PII for every payable hourly person, sealed to
    # the shared dev HPKE key demo.sh exports for the API process too.
    opener = SoftwareOpener.from_settings(get_settings())

    def _sealed(emp_id: int, slot: str, plaintext: bytes) -> str:
        return seal_for_test(opener.public_key(), plaintext,
                             aad=f"{emp_id}:{slot}".encode()).to_json()

    for w in hourly:
        if w in (norate_star, incomplete_star):
            continue  # their blockers should be the ONLY thing preflight names
        emp_id = ids[w.full_name]
        session.add(EmployeePayrollProfile(
            employee_id=emp_id, ssn_sealed=_sealed(emp_id, "ssn", _ssn_for(w)),
        ))
        chain = (
            [("amount", Decimal("100.00"), "checking"),
             ("remainder", None, "savings")]
            if w is chain_star else [("remainder", None, "checking")]
        )
        for ordinal, (alloc, value, acct_type) in enumerate(chain, start=1):
            session.add(DepositAccount(
                employee_id=emp_id, ordinal=ordinal, allocation_type=alloc,
                allocation_value=value, account_type=acct_type,
                sealed_account=_sealed(emp_id, account_slot(ordinal, False),
                                       _account_for(w)),
                sealed_routing=_sealed(emp_id, routing_slot(ordinal, False),
                                       _DEMO_ROUTING),
                legacy_sealed=False,
            ))
    notes.append(f"deposit chains: everyone payable has one; "
                 f"{chain_star.full_name} splits $100 to checking + remainder "
                 "to savings")
    notes.append(f"re-sync: run {clean_prop} period 1, edit "
                 f"{chain_star.full_name}'s deposit split on the Employees "
                 "page, then run period 2 — no stale-payload blocker; the "
                 "provider receives ONE full-replace update (G2/G4)")
    session.commit()

    # Two closed periods of punches at the PRIMARY property's kiosk, then
    # assemble -> approve -> promote (labor facts + CA sick accrual land here).
    # The two sick takers do NOT punch on their usage day — they were out
    # sick; a full shift AND a full sick day on one date is the double-pay
    # shape preflight now refuses (G7 money C), and it would block the very
    # run the sick story rides.
    usage_day = PERIOD_STARTS[1] + timedelta(days=2)
    takers = {ids[w.full_name] for w in sick_stars[:2]}
    promoted = 0
    for w in hourly:
        if w is norate_star:
            continue  # unpriced hours would gum up every SOS demo
        emp_id = ids[w.full_name]
        for start in PERIOD_STARTS:
            _punch_period(session, emp_id, w, kiosks, start,
                          skip=(frozenset({usage_day}) if emp_id in takers
                                else frozenset()))
            card = assemble_timecard(session, emp_id, start, anchor=ANCHOR)
            card.status = "approved"
            card.approved_by = "demo-seed"
            card.approved_at = datetime.now(UTC)
            session.flush()
            promoted += len(promote_timecard(session, card, anchor=ANCHOR))
    session.commit()
    notes.append(f"history: {len(PERIOD_STARTS)} closed periods, "
                 f"{promoted} labor facts promoted, sick leave accrued")

    # H8 -> I5: the settle story, END TO END, at the CLEAN property. Period
    # 0 is filed history: one worker's card was approved and PAID by a
    # run the seed submits itself (through the same config-selected
    # adapter the API uses), and THEN a corrected evening shift keys in.
    # H1 keeps it OFF the locked card (recorded, unlinked), the pay-run
    # preflight names it by employee and date (H4) — and since I3 the
    # loop CLOSES: reopen relinks it, re-approval turns the marker into
    # the worked-hours drift blocker (what the run paid vs what the card
    # now shows), and the settlement records the 4h as paid outside the
    # integration. The loop gums the clean property's period-1 run UNTIL
    # it is walked — that is the talking point, not a defect: the old
    # half-loop story ended at a blocker with no resolution.
    late_pool = (
        [w for w in home if w not in blockers and w is not chain_star
         and ids[w.full_name] not in takers]
        or [w for w in home if w not in blockers]
        or home[:1]
    )
    if late_pool:
        late = late_pool[0]
        late_emp = ids[late.full_name]
        _punch_period(session, late_emp, late, kiosks, PERIOD0_START)
        card0 = assemble_timecard(session, late_emp, PERIOD0_START,
                                  anchor=ANCHOR)
        card0.status = "approved"
        card0.approved_by = "demo-seed"
        card0.approved_at = datetime.now(UTC)
        session.flush()
        promote_timecard(session, card0, anchor=ANCHOR)
        session.commit()
        # Adapter and NAME from the same resolution, never the name from env:
        # `provider_name` keys the ProviderEmployeeRefs this run submits on.
        payroll = _payroll_provider()
        run0 = execute_pay_run(
            session, clean_prop, PERIOD0_START, anchor=ANCHOR,
            provider=payroll.adapter,
            provider_name=payroll.provider_name,
            opener=opener, actor="demo-seed",
        )
        session.commit()
        if run0.status != "submitted":
            notes.append(
                f"WARNING: the settle story's {PERIOD0_START.isoformat()} "
                f"run did not submit ({run0.failure_reason}) — is the "
                "payroll mock running? The reopen/settle loop is off this "
                "demo."
            )
        else:
            late_day = PERIOD0_START + timedelta(days=2)
            for punch_type, hour in (("clock_in", 18), ("clock_out", 22)):
                session.add(Punch(
                    employee_id=late_emp,
                    kiosk_device_id=kiosks[clean_prop],
                    punch_type=punch_type,
                    punched_at=datetime(late_day.year, late_day.month,
                                        late_day.day, hour, tzinfo=UTC),
                    business_date=late_day,
                ))
            card0 = assemble_timecard(session, late_emp, PERIOD0_START,
                                      anchor=ANCHOR)
            assert card0.status == "approved", "the story needs a locked card"
            session.commit()
            notes.append(
                f"settle: {late.full_name}'s corrected evening shift on "
                f"{late_day.isoformat()} keyed in AFTER {clean_prop}'s "
                f"{PERIOD0_START.isoformat()} run had already PAID that "
                "card — it stays UNLINKED (H1) and the preflight names it. "
                "Walk the full loop: Timecards → Reopen → re-approve (the "
                "marker becomes the worked-hours drift blocker: what the "
                "run paid vs what the card now shows) → settle the 4h "
                "delta via POST /api/payroll/runs/"
                f"{run0.pay_run_id}/settlements (org or payroll admin; "
                "the server computes the delta, the note is audit-only) → "
                "preflight goes GREEN and period 1 executes. Bonus: try "
                "approving an OPEN card — the current period refuses "
                "until it closes, naming the earliest approvable date"
            )

    # Sick-leave stories: opening balances (audited adjustments, cap recorded)
    # and one usage that will price onto the SOS.
    opening_day = PERIOD_STARTS[1]
    for w in sick_stars:
        emp_id = ids[w.full_name]
        session.add(SickLeaveLedger(
            employee_id=emp_id, entry_type="adjustment",
            hours=Decimal("16.00"), effective_on=opening_day,
            note="demo opening balance (synthetic)",
            cap_hours=cap_hours_on(session, emp_id, opening_day),
        ))
    # TWO people out sick the same day (usage_day, their punches skipped
    # above): the SOS sick-pay block discloses per date only with >= 2
    # distinct priced employees, so a lone usage would demo as a
    # suppression marker instead of a dollar line.
    for w in sick_stars[:2]:
        session.add(SickLeaveLedger(
            employee_id=ids[w.full_name], entry_type="usage",
            hours=Decimal("-8.00"), effective_on=usage_day,
        ))
    session.commit()
    taker_names = " and ".join(w.full_name for w in sick_stars[:2])
    notes.append(f"sick leave: {taker_names} each took 8h on "
                 f"{usage_day.isoformat()} — priced on the SOS sick-pay "
                 f"block AND riding {clean_prop}'s period-2 pay run (G3: "
                 "the submitted entries carry sick_hours)")

    # A published schedule for the coming week, so the schedule and kiosk
    # my-week views have something to show.
    week_start = date.today() - timedelta(days=date.today().weekday()) \
        + timedelta(days=7)
    scheduled = 0
    for prop in sorted(EHID_TO_PROPERTY.values()):
        sched = Schedule(property_id=prop, week_start=week_start,
                         status="published", version=1,
                         published_by="demo-seed",
                         published_at=datetime.now(UTC))
        session.add(sched)
        session.flush()
        staff = [w for w in hourly
                 if w.placements[0][0] == prop and w is not norate_star][:6]
        for w in staff:
            a = assignments[(ids[w.full_name], prop)]
            for offset in range(5):
                day = week_start + timedelta(days=offset + w.ref % 2)
                session.add(Shift(
                    schedule_id=sched.schedule_id, business_date=day,
                    department_id=a.department_id, start_time=time(9, 0),
                    end_time=time(17, 0), crosses_midnight=False,
                    employee_id=ids[w.full_name],
                ))
                scheduled += 1
    notes.append(f"published schedule for week of {week_start.isoformat()}: "
                 f"{scheduled} shifts")

    # The demand story (J6): ONE audited pull through the config-selected
    # adapter — the exact path POST /api/crm/refresh takes — against the
    # Delphi mock's fixed world. HISJ is the crm_ref property (the
    # registry file declares it); labels land in the snapshots for the
    # scheduler page, and deliberately NOT in these notes (stdout is
    # terminal scrollback and CI logs — the roster-import lesson).
    feed = _crm_feed()
    crm_prop = session.get(Property, "HISJ")
    if feed is None:
        notes.append("CRM demand: skipped — set USALI_CRM_PROVIDER=delphi "
                     "(demo.sh does) and re-seed to pull the demand world")
    elif crm_prop is None or crm_prop.crm_ref is None:
        notes.append("CRM demand: skipped — HISJ has no crm_ref in "
                     "mapping/properties.yaml")
    else:
        horizon_end = DEMAND_WEEK + timedelta(days=90)
        pull = feed.fetch_demand(crm_prop.crm_ref, DEMAND_WEEK, horizon_end)
        batch = store_pull(
            session, property_id="HISJ",
            # The ROW's provider, matching `crm_api.refresh_demand` — and NOT
            # `settings.crm_provider`, which is only the SEED default and can
            # already disagree today: a founding org holding a demand_feed row
            # with USALI_CRM_PROVIDER unset in the serving environment would
            # stamp the batch `provider=""`.
            provider=connected_provider(session, DEMAND_FEED),
            horizon_start=DEMAND_WEEK, horizon_end=horizon_end, pull=pull,
        )
        session.add(AuditEvent(
            actor_subject="demo-seed", action="crm_refresh",
            resource_type="crm_pull_batch", resource_id=str(batch.batch_id),
        ))
        session.commit()
        fat = max(pull.days, key=lambda d: d.rooms_on_books or 0)
        notes.append(
            f"CRM demand pulled for HISJ ({len(pull.days)} days; dropped "
            f"unread by name: {', '.join(sorted(pull.dropped_fields))}). "
            f"Fat Thursday {fat.stay_date.isoformat()}: "
            f"{fat.rooms_on_books} on books + {fat.group_rooms} group "
            f"rooms — open the Schedule page, week {DEMAND_WEEK.isoformat()},"
            " to see the chips and the block names beside the forecast"
        )

    # A few open punches from yesterday: live, unapproved timecards to review.
    # Their ids are RETURNED: they are the only punches the face stamping may
    # ever touch (a live punch is never the seed's to rewrite — F8).
    yesterday = date.today() - timedelta(days=1)
    open_punches: list[Punch] = []
    for w in hourly[:5]:
        if w is norate_star:
            continue
        emp_id = ids[w.full_name]
        device_id = kiosks[w.placements[0][0]]
        for punch_type, hour in (("clock_in", 9), ("clock_out", 17)):
            p = Punch(
                employee_id=emp_id, kiosk_device_id=device_id,
                punch_type=punch_type,
                punched_at=datetime(yesterday.year, yesterday.month,
                                    yesterday.day, hour, tzinfo=UTC),
                business_date=yesterday,
            )
            session.add(p)
            open_punches.append(p)
        assemble_timecard(session, emp_id, yesterday, anchor=ANCHOR)
    session.commit()
    notes.append(f"open timecards: punches from {yesterday.isoformat()} "
                 "awaiting review/approval")
    return notes, [p.punch_id for p in open_punches]


# ----------------------------------------------------------------- face demo

# Committed SYNTHETIC faces (SFHQ samples; these people DO NOT EXIST — see
# tests/fixtures/faces/README.md). One per property, so each hotel's kiosk
# has someone the matcher can find: hold the photo up to the camera, or
# enroll yourself from the Employees page and punch as that person.
_FACE_FIXTURES = (
    REPO_ROOT / "tests" / "fixtures" / "faces" / "person_a.jpg",
    REPO_ROOT / "tests" / "fixtures" / "faces" / "person_b.jpg",
)


def _face_stars(workers: list[DemoWorker]) -> list[DemoWorker]:
    """One hourly worker per primary property, lowest employee number first,
    capped at the number of committed synthetic faces."""
    stars: list[DemoWorker] = []
    seen: set[str] = set()
    for w in sorted(workers, key=lambda w: w.ref):
        if w.pay_type != "hourly" or w.placements[0][0] in seen:
            continue
        seen.add(w.placements[0][0])
        stars.append(w)
        if len(stars) == len(_FACE_FIXTURES):
            break
    return stars


def _stamp_demo_match_states(session: Session, enrolled_ids: list[int],
                             seed_punch_ids: list[int]) -> None:
    """Stamp the punches THIS run's world seed created — identified by id,
    nothing else — with the story enrollment implies: enrolled people
    verified, their last stamped punch red so the approval gate has
    something to gate, everyone else a grey cold start.

    The id list IS the guard (F8 money lens): 'NULL and recent' described
    live punches too — a punch recorded during an engine outage carries
    NULL as its honest verdict, and a re-run must not fabricate over it.
    Only what the seed wrote is the seed's to rewrite."""
    if not seed_punch_ids or not enrolled_ids:
        return
    session.execute(
        update(Punch)
        .where(Punch.punch_id.in_(seed_punch_ids),
               Punch.employee_id.notin_(enrolled_ids))
        .values(match_state="no_template")
    )
    session.execute(
        update(Punch)
        .where(Punch.punch_id.in_(seed_punch_ids),
               Punch.employee_id.in_(enrolled_ids))
        .values(match_state="verified", match_score=0.93)
    )
    red = session.execute(
        select(Punch.punch_id)
        .where(Punch.employee_id == enrolled_ids[0],
               Punch.punch_id.in_(seed_punch_ids),
               Punch.match_state == "verified")
        .order_by(Punch.punched_at.desc())
    ).scalars().first()
    if red is not None:
        session.execute(
            update(Punch).where(Punch.punch_id == red)
            .values(match_state="unverified", match_score=0.41)
        )
    session.commit()


def _seed_faces(session: Session, workers: list[DemoWorker],
                seed_punch_ids: list[int]) -> None:
    """Enroll the demo stars with the committed synthetic faces via the same
    writer the API uses, then stamp the match story onto the open punches
    the world seed created THIS run (seed_punch_ids — empty on a topped-up
    re-run, so stamping is structurally impossible then). Idempotent: an
    enrolled star is left alone; live punches are identified by NOT being
    in the id list, never by their verdict shape."""
    from usali.face_enrollment import write_face_template
    from usali.face_match import FaceModelsMissing, OnnxFaceEngine
    from usali.models import EmployeeFaceTemplate
    from usali.photo_store import photo_store_from_settings

    settings = get_settings()
    if not settings.biometric_matching_enabled:
        print("  matching disabled (USALI_BIOMETRIC_MATCHING_ENABLED) — "
              "kiosk demos search-only")
        return
    try:
        engine = OnnxFaceEngine(settings.face_model_dir)
    except FaceModelsMissing as exc:
        print(f"  WARNING: {exc}")
        print("  no templates enrolled — kiosk demos search-only")
        return

    store = photo_store_from_settings(settings)
    ids = _employee_ids(session, workers)
    notice = settings.biometric_notice_version.strip() or None
    enrolled_ids: list[int] = []
    for w, photo in zip(_face_stars(workers), _FACE_FIXTURES):
        emp_id = ids[w.full_name]
        already = session.execute(
            select(EmployeeFaceTemplate).where(
                EmployeeFaceTemplate.employee_id == emp_id)
        ).first()
        if already:
            print(f"  {w.full_name}: already enrolled")
            continue
        action = write_face_template(
            session, engine, store, employee_id=emp_id,
            photo_bytes=photo.read_bytes(), actor_subject="demo-seed",
            notice_version=notice,
        )
        if action is None:  # unreachable with the committed fixtures
            print(f"  WARNING: no face found in {photo.name}; skipped")
            continue
        enrolled_ids.append(emp_id)
        print(f"  {w.full_name} enrolled with synthetic face {photo.name} "
              f"(hold tests/fixtures/faces/{photo.name} up to the kiosk "
              "camera to match as them)")
    session.commit()
    if enrolled_ids and seed_punch_ids:
        _stamp_demo_match_states(session, enrolled_ids, seed_punch_ids)
        print("  seeded open punches stamped: green for the enrolled stars, "
              "one red for the approval-gate story, grey for everyone else")
    elif enrolled_ids:
        print("  enrolled on an already-seeded world — open punches left "
              "exactly as recorded (live verdicts are not the seed's to "
              "rewrite)")


def _seed_documents(session: Session) -> None:
    """Ingest the sample PDFs: single reports and the choiceADVANTAGE
    pack, every property.

    Skips PER FILE by content hash: a pre-existing dev database may hold a
    PARTIAL ingestion (it did — Opera only), and a batch-level guard would
    leave the other property's revenue missing and every SOS for it refusing.
    """
    import hashlib
    import shutil
    import tempfile

    done = set(session.execute(
        select(IngestBatch.file_hash)
        .where(IngestBatch.status == "transformed")
    ).scalars())
    samples = REPO_ROOT / "docs" / "reference" / "samples"
    ingested = skipped = 0
    with tempfile.TemporaryDirectory(prefix="usali-demo-") as tmp:
        work = Path(tmp)
        inbox = work / "inbox"
        inbox.mkdir()
        for sample in sorted(samples.glob("*.pdf")):
            if hashlib.sha256(sample.read_bytes()).hexdigest() in done:
                skipped += 1
                continue
            target = inbox / sample.name
            shutil.copy(sample, target)
            process_document(session, target, processed_dir=work / "processed",
                             failed_dir=work / "failed")
            ingested += 1
    print(f"  ingested {ingested} sample PDFs, {skipped} already present "
          "(Opera/AutoClerk 2026-07-07, choiceADVANTAGE pack 2026-06-21, "
          "HotelKey statistics 2026-08-13)")


def _seed_synthetic_year(
    session: Session, *, extend_to: date | None = None
) -> None:
    """The cloud world's financials (K6b): INVENTED days per property through
    the real stage -> transform/promote pipeline. Replaces `_seed_documents`
    under --synthetic-year — the sample PDFs carry real production figures, and
    the public instance must be fictitious by construction. Idempotent per
    (property, day): every stream of a day shares one file_hash marker, statuses
    flip to `transformed` together in the day's single transaction, and a re-run
    skips the day whole — a partially seeded day can never be stranded half-done.

    When `extend_to` is provided (e.g. yesterday in `main()`), appends dates from
    `YEAR_END + 1` through `extend_to` onto the canonical 365-day year so the
    live demo always stays fresh through today without breaking fixed-date tests.
    """
    import hashlib

    from usali.ledger_promote import promote_ledgers
    from usali.ledger_stage import stage_ledgers
    from usali.segment_promote import promote_segments
    from usali.segment_stage import stage_segments
    from usali.stage import stage_records
    from usali.stats_promote import promote_statistics
    from usali.stats_stage import stage_statistics
    from usali.synthetic_year import (
        PROPERTY_SOURCE,
        YEAR_END,
        synthetic_dates,
        synthetic_day,
    )
    from usali.transform import transform

    days = list(synthetic_dates())
    if extend_to is not None and days and days[-1] == YEAR_END and extend_to > YEAR_END:
        cur = YEAR_END + timedelta(days=1)
        while cur <= extend_to:
            days.append(cur)
            cur += timedelta(days=1)

    done = set(session.execute(
        select(IngestBatch.file_hash)
        .where(IngestBatch.status == "transformed")
    ).scalars())
    ledgers_yaml = str(REPO_ROOT / "mapping" / "ledgers.yaml")
    stats_yaml = str(REPO_ROOT / "mapping" / "statistics.yaml")
    segments_yaml = str(REPO_ROOT / "mapping" / "segments.yaml")
    for pid, source in sorted(PROPERTY_SOURCE.items()):
        report_type = "manager_flash" if source == "OPERA" else "manager_report"
        # Coverage BACKFILL (idempotent): ensure coverage for already-seeded days.
        backfilled = 0
        for day_date in days:
            marker = hashlib.sha256(
                f"synthetic-v1:{pid}:{day_date}".encode()).hexdigest()
            if marker in done:
                record_coverage(session, pid, day_date, report_type)
                backfilled += 1
        session.commit()

        seeded = skipped = 0
        for day_date in days:
            marker = hashlib.sha256(
                f"synthetic-v1:{pid}:{day_date}".encode()).hexdigest()
            if marker in done:
                skipped += 1
                continue
            day = synthetic_day(pid, day_date)
            name = f"synthetic:{pid}:{day_date}"
            batches = [stage_records(session, day.financial,
                                     source_file=name, file_hash=marker)]
            result = transform(session, source=source,
                               business_date=day_date, edition=12)
            if result.unmapped:
                raise SystemExit(
                    f"synthetic day {name} staged {result.unmapped} unmapped "
                    "rows — the generator drifted from the mapping YAML")
            if day.ledgers:
                stage_ledgers(session, day.ledgers, batch=batches[0],
                              source_file=name, file_hash=marker)
                promote_ledgers(session, ledgers_yaml, source=source,
                                business_date=day_date)
            batches.append(stage_statistics(session, day.statistics,
                                            source_file=name, file_hash=marker))
            promote_statistics(session, stats_yaml, source=source,
                               business_date=day_date)
            # Coverage row for the day's statistics report (issue #9).
            record_coverage(session, pid, day_date, report_type)
            batches.append(stage_segments(session, day.segments,
                                          source_file=name, file_hash=marker))
            promote_segments(session, segments_yaml, source=source,
                             business_date=day_date)
            for batch in batches:
                batch.status = "transformed"
            session.commit()
            seeded += 1
        print(f"  {pid}: {seeded} synthetic days seeded, {skipped} already "
              f"present ({backfilled} coverage backfilled)")


def _seed_str_demo(session: Session, *, end_date: date | None = None) -> None:
    """Idempotent synthetic Weekly STAR benchmark seed (July 2026 through latest
    completed week) for HISJ and SSSJ so `/benchmarks`, Dashboard/Performance
    KPI strips, and Ask AI STR queries light up on the live demo."""
    import hashlib

    from sqlalchemy.dialects import postgresql

    from usali.synthetic_year import PROPERTY_SOURCE, synthetic_str_weeks

    target_end = end_date if end_date is not None else (date.today() - timedelta(days=1))
    start_date = date(2026, 6, 28)
    if target_end < start_date + timedelta(days=6):
        return

    org_id = current_org_id(session) if is_org_instrumented(session) else FOUNDING_ORG_ID
    existing_hashes = set(
        session.execute(
            select(StrReportRun.property_id, StrReportRun.file_hash)
        ).all()
    )
    runs_added = 0
    runs_skipped = 0
    now = datetime.now(UTC)

    for pid in sorted(PROPERTY_SOURCE):
        if session.get(Property, pid) is None:
            continue
        for wk_start, wk_end, str_pid, chain_id, comp_size, facts in synthetic_str_weeks(
            pid, start_date=start_date, end_date=target_end
        ):
            file_hash = hashlib.sha256(
                f"synthetic-str-v1:{pid}:{wk_end.isoformat()}".encode()
            ).hexdigest()
            if (pid, file_hash) in existing_hashes:
                runs_skipped += 1
                continue
            run = StrReportRun(
                property_id=pid,
                str_property_id=str_pid,
                chain_id=chain_id,
                report_kind="weekly_star",
                week_start=wk_start,
                week_end=wk_end,
                currency="USD",
                comp_set_size=comp_size,
                file_hash=file_hash,
                source_file=f"Weekly_STAR_{str_pid}_{wk_end.strftime('%Y%m%d')}.xlsx",
                row_count=len(facts),
            )
            session.add(run)
            session.flush()

            rows = [
                {
                    "org_id": org_id,
                    "property_id": pid,
                    "run_id": run.run_id,
                    "granularity": f.granularity,
                    "period_start": f.period_start,
                    "period_end": f.period_end,
                    "day_of_week": f.day_of_week,
                    "segment": f.segment,
                    "metric": f.metric,
                    "my_value": f.my_value,
                    "my_yoy_pct": f.my_yoy_pct,
                    "comp_set_value": f.comp_set_value,
                    "comp_set_yoy_pct": f.comp_set_yoy_pct,
                    "index_value": f.index_value,
                    "index_yoy_pct": f.index_yoy_pct,
                    "rank_position": f.rank_position,
                    "rank_total": f.rank_total,
                    "updated_at": now,
                }
                for f in facts
            ]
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
            existing_hashes.add((pid, file_hash))
            runs_added += 1
        session.commit()
    print(f"  STR demo benchmarks: {runs_added} week(s) seeded, {runs_skipped} already present")


# The dev personas' ORG-WIDE grants (Pillar L decision 4): role authority
# is the org-scoped role_assignment rows, not realm token roles — no SQL
# backfill can derive these from tokens, so the seed writes them. A row
# with property_id None is an org-wide grant; the seed session is bound
# to the FOUNDING org (L2 wiring), so org_id lands as org 1's.
_PERSONA_ORG_GRANTS = (
    ("dev-admin", "org_admin"),
    ("dev-payroll", "payroll_admin"),
    ("dev-accountant", "accountant"),
)


def _ensure_grant(session: Session, subject: str, role: str,
                  property_id: str | None) -> None:
    """Find-or-create ONE grant row — a re-seed never duplicates (also
    DB-enforced since l4a0orggrant: the unique is NULLS NOT DISTINCT)."""
    exists = session.execute(
        select(RoleAssignment).where(
            RoleAssignment.keycloak_subject == subject,
            RoleAssignment.role == role,
            # IS NOT DISTINCT FROM: matches NULL = NULL (the org-wide row).
            RoleAssignment.property_id.is_not_distinct_from(property_id),
        )
    ).scalar_one_or_none()
    if exists is None:
        session.add(RoleAssignment(keycloak_subject=subject, role=role,
                                   property_id=property_id))


def _grant_persona_roles(session: Session) -> None:
    """The dev personas' role authority, planted as role_assignment rows;
    the realm import cannot write those, so the seed does: dev-gm gets
    property_gm scoped to both properties, dev-admin/dev-payroll/
    dev-accountant get their roles ORG-WIDE (property_id None)."""
    try:
        kc = KeycloakAdminClient.from_settings(get_settings())
        lookups = {
            username: kc.find_user_by_username(username)
            for username, _ in _PERSONA_ORG_GRANTS
        }
        lookups["dev-gm"] = kc.find_user_by_username("dev-gm")
    except (KeycloakAdminError, httpx.HTTPError) as exc:
        print(f"  WARNING: cannot reach Keycloak to grant persona roles "
              f"({exc}); operator logins will hold NO org authority")
        return
    for username, role in _PERSONA_ORG_GRANTS:
        found = lookups[username]
        if found is None:
            print(f"  WARNING: realm has no {username} user (old Keycloak "
                  "container?); run demo.sh again with --fresh")
            continue
        _ensure_grant(session, found[0], role, None)
        print(f"  {username} granted {role} org-wide")
    gm = lookups["dev-gm"]
    if gm is None:
        print("  WARNING: realm has no dev-gm user (old Keycloak container?); "
              "run demo.sh again with --fresh, or log in as dev-payroll")
    else:
        for prop in sorted(EHID_TO_PROPERTY.values()):
            _ensure_grant(session, gm[0], "property_gm", prop)
        print("  dev-gm scoped as property_gm over HISJ + SSSJ")
    extra_admin_email = os.environ.get("USALI_DEMO_ADMIN_EMAIL", "").strip()
    if extra_admin_email:
        extra = kc.find_user_by_email(extra_admin_email)
        if extra is None:
            print("  WARNING: USALI_DEMO_ADMIN_EMAIL not found in Keycloak realm")
        else:
            _ensure_grant(session, extra[0], "org_admin", None)
            print("  demo admin email granted org_admin org-wide")
    session.commit()


_SENTINEL_ACTION = "demo_seed"
# The enrichment marker's two states. `_seed_world` commits many times
# and inserts UNCONDITIONALLY (payroll profiles, punches, pay runs, sick
# ledgers, schedules) — it is not safe to re-run over a partial world.
# A STARTED marker written before it and a DONE marker after turn a
# crash mid-enrichment into a loud refusal, not a silent double-seed on
# the next run (K7 ops lens). DONE stays "v1" so a world seeded before
# this fence still reads as complete.
_SENTINEL_DONE = "v1"
_SENTINEL_STARTED = "v1-started"


def _enrichment_state(session: Session) -> str:
    """'done' | 'interrupted' | 'fresh' for the demo-world enrichment."""
    markers = set(session.execute(
        select(AuditEvent.resource_id).where(
            AuditEvent.action == _SENTINEL_ACTION,
            AuditEvent.resource_type == "demo",
        )
    ).scalars())
    if _SENTINEL_DONE in markers:
        return "done"
    if _SENTINEL_STARTED in markers:
        return "interrupted"
    return "fresh"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--roster", required=True, type=Path,
                        help="Inn-Flow roster export (JSON, on the volume)")
    parser.add_argument("--synthetic-year", action="store_true",
                        help="seed 365 INVENTED financial days instead of "
                             "ingesting the sample PDFs (cloud: real report "
                             "figures must never reach the public instance)")
    args = parser.parse_args()
    if not args.roster.exists():
        raise SystemExit(f"roster not found: {args.roster} — is the encrypted "
                         "volume mounted?")

    workers, report = load_demo_roster(args.roster)
    print(f"Roster: {len(workers)} active people")
    for line in report:
        print(f"  {line}")

    # L2: the seed runs as the OWNER role (job.sh keeps it), which FORCE
    # RLS still filters at query time — so the session must be org-bound
    # like every serving session. FOUNDING_ORG_ID is the L3 seam; the
    # demo world is the founding org's by construction.
    factory = OrgBoundSessionFactory(
        make_session_factory(make_engine(get_settings().db_url)),
        FOUNDING_ORG_ID,
    )
    with factory() as session:
        print("Base seeds (schedules, mappings, properties)")
        _seed_base(session)

        print("People")
        _seed_people(session, workers)

        if args.synthetic_year:
            yesterday = date.today() - timedelta(days=1)
            print(f"Synthetic financial history (through {yesterday.isoformat()} per property)")
            _seed_synthetic_year(session, extend_to=yesterday)
        else:
            print("Documents (per-file idempotent)")
            _seed_documents(session)

        # Additive, idempotent property config — OUTSIDE the sentinel so a
        # re-deploy backfills it onto an already-seeded world (the room
        # inventory / stat-config the sealed enrichment could never add).
        print("Property config (room inventory, fiscal, OOO, stat — idempotent)")
        _seed_property_config(session)

        # Additive, idempotent accounting demo backfill — OUTSIDE the sentinel
        # so redeploying onto the existing demo DB unlocks live GL, GOP/GOPPAR,
        # AP bills, 2026 baseline budgets, and GOP-to-Net-Income / DSCR views.
        print("Accounting demo backfill (GL, AP bills, budgets, bridge/debt — idempotent)")
        _seed_accounting_demo(session)

        if args.synthetic_year:
            print("STR Weekly STAR demo benchmarks (July through latest week — idempotent)")
            _seed_str_demo(session, end_date=date.today() - timedelta(days=1))

        state = _enrichment_state(session)
        seed_punch_ids: list[int] = []
        if state == "done":
            print("Demo world already seeded — people topped up, enrichment "
                  "skipped (scripts/demo.sh --fresh rebuilds from scratch)")
        elif state == "interrupted":
            raise SystemExit(
                "Demo world enrichment was INTERRUPTED on a previous run "
                "(started marker present, no completion). The world is "
                "half-seeded and _seed_world cannot be re-run safely — it "
                "inserts unconditionally and would double-seed. Drop the "
                "usali database (or run scripts/cloud/teardown.sh) and "
                "reseed from scratch.")
        else:
            print("Demo world (synthetic rates, history, sick leave, PII)")
            # STARTED before the multi-commit enrichment, DONE after —
            # so a crash in between is caught as 'interrupted' next run.
            session.add(AuditEvent(actor_subject="demo-seed",
                                   action=_SENTINEL_ACTION,
                                   resource_type="demo",
                                   resource_id=_SENTINEL_STARTED))
            session.commit()
            notes, seed_punch_ids = _seed_world(session, workers)
            session.add(AuditEvent(actor_subject="demo-seed",
                                   action=_SENTINEL_ACTION,
                                   resource_type="demo",
                                   resource_id=_SENTINEL_DONE))
            session.commit()
            print("Talking points:")
            for note in notes:
                print(f"  - {note}")

        print("Faces (synthetic enrollment)")
        _seed_faces(session, workers, seed_punch_ids)

        _grant_persona_roles(session)
    print("Seed complete.")


if __name__ == "__main__":
    main()
