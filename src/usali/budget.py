"""Budget import, versioning, baseline management, and Actual vs. Budget variance (OH-8).

Design invariants:
- Exact `Decimal` arithmetic end-to-end (no floats in CSV/XLSX import or variance math).
- Strict validation before write: CSV/XLSX imports validate every `line_kind`,
  active GL `account_code`, canonical `statistic` code, period header, and
  decimal cell before inserting a single row.
- Single reporting baseline per `(org_id, property_id, fiscal_year)`: enforced
  in Postgres by partial unique index `uq_budget_version_one_baseline` and
  maintained atomically by `activate_budget_version`.
- Active and archived versions are immutable; reforecasts clone into a new
  `draft` version.
- Fail-closed fiscal resolution via `fiscal.require_config` (ADR-010).
- Honest withholding: `variance_pct` is `None` whenever `budget == 0` or
  `actual` is withheld; labor hours report `labor_basis: "actual" | "estimated"
  | "none"` without silently blending pay-run actuals and timecard estimates.
"""

import csv
import io
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from openpyxl import load_workbook  # type: ignore[import-untyped]
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from usali import fiscal, inventory
from usali.models import (
    BUDGET_LINE_KINDS,
    BUDGET_STATISTIC_CODES,
    AuditEvent,
    BudgetLine,
    BudgetVersion,
    Department,
    GlAccount,
    JournalEntry,
    JournalLine,
    UsaliActualLaborFact,
    UsaliFinancialFact,
    UsaliLaborFact,
    UsaliStatisticFact,
)

_ZERO = Decimal("0")
_Q2 = Decimal("0.01")
_Q0 = Decimal("1")

STATISTIC_LABELS: dict[str, str] = {
    "ROOMS_AVAILABLE": "Rooms Available",
    "ROOMS_OCCUPIED": "Rooms Occupied",
    "OCCUPANCY_PCT": "Occupancy %",
    "ADR": "ADR",
    "REVPAR": "RevPAR",
}

_RATIO_STATS: frozenset[str] = frozenset({"OCCUPANCY_PCT", "ADR", "REVPAR"})
_WHOLE_STATS: frozenset[str] = frozenset({"ROOMS_AVAILABLE", "ROOMS_OCCUPIED"})

_PERIOD_COL_RE = re.compile(r"^(?:P)?0?([1-9]|1[0-2])$", re.IGNORECASE)


class BudgetValidationError(ValueError):
    """Raised when an import file or line edit fails validation."""

    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        super().__init__("; ".join(errors[:5]))


class BudgetConflictError(RuntimeError):
    """Raised on illegal lifecycle transitions (e.g. editing an active baseline)."""


@dataclass(frozen=True)
class ParsedBudgetCell:
    line_kind: str
    line_code: str
    period_num: int
    amount: Decimal


def _q2(val: Decimal) -> Decimal:
    return val.quantize(_Q2, rounding=ROUND_HALF_UP)


def _fmt(val: Decimal | None, *, whole: bool = False) -> str | None:
    if val is None:
        return None
    q = _Q0 if whole else _Q2
    return str(val.quantize(q, rounding=ROUND_HALF_UP))


def _parse_decimal_cell(raw: object) -> Decimal | None:
    """Parse one spreadsheet/CSV cell into an exact Decimal; blank -> None."""
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise ValueError("boolean is not a valid numeric amount")
    text = str(raw).strip()
    if text == "":
        return None
    # Allow common spreadsheet formatting: commas, leading $, accounting parens.
    cleaned = text.replace(",", "").replace("$", "").strip()
    if cleaned.startswith("(") and cleaned.endswith(")"):
        cleaned = "-" + cleaned[1:-1].strip()
    if cleaned.endswith("%"):
        cleaned = cleaned[:-1].strip()
    try:
        dec = Decimal(cleaned)
    except InvalidOperation as exc:
        raise ValueError(f"invalid number {text!r}") from exc
    if not dec.is_finite():
        raise ValueError(f"non-finite number {text!r}")
    return dec.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def _parse_period_header(header: object) -> int | None:
    if header is None:
        return None
    m = _PERIOD_COL_RE.fullmatch(str(header).strip())
    if m is None:
        return None
    return int(m.group(1))


def generate_template_csv(session: Session, *, property_id: str) -> str:
    """Build a ready-to-fill CSV template pre-populated with active income/expense
    GL accounts, canonical USALI statistics, and property labor-hours rows."""
    accounts = session.execute(
        select(GlAccount)
        .where(
            GlAccount.is_active.is_(True),
            GlAccount.account_type.in_(("income", "expense")),
        )
        .order_by(GlAccount.account_code.asc())
    ).scalars().all()
    depts = session.execute(
        select(Department)
        .where(Department.property_id == property_id)
        .order_by(Department.name.asc())
    ).scalars().all()

    buf = io.StringIO()
    writer = csv.writer(buf)
    period_headers = [f"P{i:02d}" for i in range(1, 13)]
    writer.writerow(["line_kind", "line_code", "label", *period_headers])
    zeros = ["0.00"] * 12
    for acct in accounts:
        writer.writerow(["account", acct.account_code, acct.name, *zeros])
    for code in BUDGET_STATISTIC_CODES:
        writer.writerow(["statistic", code, STATISTIC_LABELS[code], *zeros])
    writer.writerow(["labor_hours", "TOTAL", "Total Property Labor Hours", *zeros])
    for dept in depts:
        writer.writerow(["labor_hours", dept.name, f"{dept.name} Labor Hours", *zeros])
    return buf.getvalue()


def _extract_tabular_rows(data: bytes, filename: str) -> list[list[object]]:
    """Read CSV or XLSX bytes into a list of rows (first row is header)."""
    is_xlsx = data.startswith(b"PK\x03\x04") or filename.lower().endswith(".xlsx")
    if is_xlsx:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        try:
            ws = wb.active
            if ws is None:
                return []
            return [list(row) for row in ws.iter_rows(values_only=True)]
        finally:
            wb.close()
    try:
        decoded = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise BudgetValidationError(["CSV file must be valid UTF-8"]) from exc
    reader = csv.reader(io.StringIO(decoded))
    return [list(row) for row in reader]


def parse_and_validate_budget_file(
    session: Session,
    *,
    property_id: str,
    data: bytes,
    filename: str,
) -> list[ParsedBudgetCell]:
    """Parse CSV or XLSX budget bytes and validate every row against the active
    chart of accounts, canonical statistic codes, and property departments."""
    rows = _extract_tabular_rows(data, filename)
    # Strip completely empty leading/trailing rows.
    non_empty = [r for r in rows if any(cell is not None and str(cell).strip() != "" for cell in r)]
    if len(non_empty) < 2:
        raise BudgetValidationError(["budget file must include a header row and at least one data row"])

    header = [str(c).strip() if c is not None else "" for c in non_empty[0]]
    lower_header = [h.lower() for h in header]
    if "line_kind" not in lower_header or "line_code" not in lower_header:
        raise BudgetValidationError(
            ["missing required columns: header must include 'line_kind' and 'line_code'"]
        )
    kind_idx = lower_header.index("line_kind")
    code_idx = lower_header.index("line_code")

    period_cols: dict[int, int] = {}
    for col_idx, raw_h in enumerate(header):
        pnum = _parse_period_header(raw_h)
        if pnum is not None:
            if pnum in period_cols:
                raise BudgetValidationError([f"duplicate period column for P{pnum:02d}"])
            period_cols[pnum] = col_idx
    if not period_cols:
        raise BudgetValidationError(
            ["no period columns found: expected P01..P12 (or 1..12) headers"]
        )

    active_accounts = set(
        session.scalars(
            select(GlAccount.account_code).where(GlAccount.is_active.is_(True))
        ).all()
    )
    dept_names_by_lower = {
        name.lower(): name
        for name in session.scalars(
            select(Department.name).where(Department.property_id == property_id)
        ).all()
    }

    errors: list[str] = []
    seen_lines: set[tuple[str, str]] = set()
    cells: list[ParsedBudgetCell] = []

    for row_num, row in enumerate(non_empty[1:], start=2):
        raw_kind = str(row[kind_idx]).strip().lower() if kind_idx < len(row) and row[kind_idx] is not None else ""
        raw_code = str(row[code_idx]).strip() if code_idx < len(row) and row[code_idx] is not None else ""

        if raw_kind not in BUDGET_LINE_KINDS:
            errors.append(
                f"row {row_num}: invalid line_kind {raw_kind!r} "
                f"(expected one of {', '.join(BUDGET_LINE_KINDS)})"
            )
            continue
        if not raw_code or len(raw_code) > 80:
            errors.append(f"row {row_num}: line_code must be 1..80 characters")
            continue

        norm_code = raw_code
        if raw_kind == "account":
            if norm_code not in active_accounts:
                errors.append(
                    f"row {row_num}: unknown or inactive GL account_code {norm_code!r}"
                )
                continue
        elif raw_kind == "statistic":
            norm_code = raw_code.upper()
            if norm_code not in BUDGET_STATISTIC_CODES:
                errors.append(
                    f"row {row_num}: unknown statistic code {raw_code!r} "
                    f"(expected one of {', '.join(BUDGET_STATISTIC_CODES)})"
                )
                continue
        elif raw_kind == "labor_hours":
            if raw_code.upper() == "TOTAL":
                norm_code = "TOTAL"
            else:
                # Preserve canonical department casing when it matches an existing department.
                norm_code = dept_names_by_lower.get(raw_code.lower(), raw_code)

        key = (raw_kind, norm_code)
        if key in seen_lines:
            errors.append(f"row {row_num}: duplicate line ({raw_kind}, {norm_code})")
            continue
        seen_lines.add(key)

        for pnum, col_idx in sorted(period_cols.items()):
            raw_val = row[col_idx] if col_idx < len(row) else None
            try:
                dec = _parse_decimal_cell(raw_val)
            except ValueError as exc:
                errors.append(f"row {row_num} P{pnum:02d}: {exc}")
                continue
            if dec is not None:
                cells.append(
                    ParsedBudgetCell(
                        line_kind=raw_kind,
                        line_code=norm_code,
                        period_num=pnum,
                        amount=dec,
                    )
                )

    if errors:
        raise BudgetValidationError(errors)
    if not cells:
        raise BudgetValidationError(["budget file contained no numeric period values"])
    return cells


def import_budget(
    session: Session,
    *,
    property_id: str,
    fiscal_year: int,
    name: str,
    data: bytes,
    filename: str,
    notes: str | None,
    set_as_baseline: bool,
    actor_subject: str,
    actor_username: str,
) -> BudgetVersion:
    """Validate and persist a new versioned annual budget from CSV or XLSX bytes."""
    clean_name = name.strip()
    if not clean_name or len(clean_name) > 120:
        raise BudgetValidationError(["version name must be 1..120 characters"])
    if not (2000 <= fiscal_year <= 2100):
        raise BudgetValidationError(["fiscal_year must be between 2000 and 2100"])

    exists = session.execute(
        select(BudgetVersion.budget_version_id).where(
            BudgetVersion.property_id == property_id,
            BudgetVersion.fiscal_year == fiscal_year,
            BudgetVersion.name == clean_name,
        )
    ).scalar_one_or_none()
    if exists is not None:
        raise BudgetConflictError(
            f"a budget named {clean_name!r} already exists for {property_id} FY{fiscal_year}"
        )

    cells = parse_and_validate_budget_file(
        session, property_id=property_id, data=data, filename=filename
    )

    clean_notes = notes.strip()[:500] if notes and notes.strip() else None
    version = BudgetVersion(
        property_id=property_id,
        fiscal_year=fiscal_year,
        name=clean_name,
        status="draft",
        is_baseline=False,
        notes=clean_notes,
        created_by=(actor_username or actor_subject)[:120],
    )
    session.add(version)
    session.flush()

    for cell in cells:
        session.add(
            BudgetLine(
                budget_version_id=version.budget_version_id,
                line_kind=cell.line_kind,
                line_code=cell.line_code,
                period_num=cell.period_num,
                amount=cell.amount,
            )
        )
    session.flush()

    session.add(
        AuditEvent(
            actor_subject=actor_subject,
            action="budget_imported",
            resource_type="budget_version",
            resource_id=str(version.budget_version_id),
        )
    )
    if set_as_baseline:
        activate_budget_version(session, version=version, actor_subject=actor_subject)
    return version


def upsert_draft_lines(
    session: Session,
    *,
    version: BudgetVersion,
    cells: Iterable[ParsedBudgetCell],
    actor_subject: str,
) -> int:
    """Update or insert cells on a `draft` budget version. Refuses active/archived."""
    if version.status != "draft":
        raise BudgetConflictError(
            f"cannot edit budget version {version.name!r} because its status is {version.status!r} "
            "— clone it to a new draft for a reforecast"
        )

    active_accounts = set(
        session.scalars(
            select(GlAccount.account_code).where(GlAccount.is_active.is_(True))
        ).all()
    )
    cell_list = list(cells)
    errors: list[str] = []
    for idx, c in enumerate(cell_list, start=1):
        if c.line_kind not in BUDGET_LINE_KINDS:
            errors.append(f"cell {idx}: invalid line_kind {c.line_kind!r}")
        elif not (1 <= c.period_num <= 12):
            errors.append(f"cell {idx}: period_num must be 1..12")
        elif c.line_kind == "account" and c.line_code not in active_accounts:
            errors.append(f"cell {idx}: unknown or inactive GL account_code {c.line_code!r}")
        elif c.line_kind == "statistic" and c.line_code.upper() not in BUDGET_STATISTIC_CODES:
            errors.append(f"cell {idx}: unknown statistic code {c.line_code!r}")
    if errors:
        raise BudgetValidationError(errors)

    existing_rows = {
        (r.line_kind, r.line_code, r.period_num): r
        for r in session.execute(
            select(BudgetLine).where(BudgetLine.budget_version_id == version.budget_version_id)
        ).scalars().all()
    }
    updated = 0
    for c in cell_list:
        code = c.line_code.upper() if c.line_kind == "statistic" else (
            "TOTAL" if c.line_kind == "labor_hours" and c.line_code.upper() == "TOTAL" else c.line_code
        )
        amt = c.amount.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
        row = existing_rows.get((c.line_kind, code, c.period_num))
        if row is not None:
            row.amount = amt
        else:
            new_row = BudgetLine(
                budget_version_id=version.budget_version_id,
                line_kind=c.line_kind,
                line_code=code,
                period_num=c.period_num,
                amount=amt,
            )
            session.add(new_row)
            existing_rows[(c.line_kind, code, c.period_num)] = new_row
        updated += 1

    session.add(
        AuditEvent(
            actor_subject=actor_subject,
            action="budget_lines_updated",
            resource_type="budget_version",
            resource_id=str(version.budget_version_id),
        )
    )
    session.flush()
    return updated


def activate_budget_version(
    session: Session,
    *,
    version: BudgetVersion,
    actor_subject: str,
) -> BudgetVersion:
    """Atomically promote `version` to the sole reporting baseline for its
    `(property_id, fiscal_year)`, demoting any prior baseline."""
    if version.status == "archived":
        raise BudgetConflictError("archived budget versions cannot be activated; clone to a draft first")

    # Demote any existing baseline first so uq_budget_version_one_baseline stays satisfied.
    session.execute(
        update(BudgetVersion)
        .where(
            BudgetVersion.property_id == version.property_id,
            BudgetVersion.fiscal_year == version.fiscal_year,
            BudgetVersion.is_baseline.is_(True),
            BudgetVersion.budget_version_id != version.budget_version_id,
        )
        .values(is_baseline=False)
    )
    session.flush()

    version.status = "active"
    version.is_baseline = True
    version.activated_at = datetime.now(UTC)
    session.add(
        AuditEvent(
            actor_subject=actor_subject,
            action="budget_baseline_activated",
            resource_type="budget_version",
            resource_id=str(version.budget_version_id),
        )
    )
    session.flush()
    return version


def archive_budget_version(
    session: Session,
    *,
    version: BudgetVersion,
    actor_subject: str,
) -> BudgetVersion:
    """Archive an inactive budget version (refuses archiving the live baseline)."""
    if version.is_baseline:
        raise BudgetConflictError(
            "cannot archive the active reporting baseline — activate another version first"
        )
    version.status = "archived"
    session.add(
        AuditEvent(
            actor_subject=actor_subject,
            action="budget_archived",
            resource_type="budget_version",
            resource_id=str(version.budget_version_id),
        )
    )
    session.flush()
    return version


def clone_budget_version(
    session: Session,
    *,
    source: BudgetVersion,
    new_name: str,
    notes: str | None,
    actor_subject: str,
    actor_username: str,
) -> BudgetVersion:
    """Clone an existing version's lines into a new editable `draft` version."""
    clean_name = new_name.strip()
    if not clean_name or len(clean_name) > 120:
        raise BudgetValidationError(["new version name must be 1..120 characters"])

    exists = session.execute(
        select(BudgetVersion.budget_version_id).where(
            BudgetVersion.property_id == source.property_id,
            BudgetVersion.fiscal_year == source.fiscal_year,
            BudgetVersion.name == clean_name,
        )
    ).scalar_one_or_none()
    if exists is not None:
        raise BudgetConflictError(
            f"a budget named {clean_name!r} already exists for {source.property_id} FY{source.fiscal_year}"
        )

    clone = BudgetVersion(
        property_id=source.property_id,
        fiscal_year=source.fiscal_year,
        name=clean_name,
        status="draft",
        is_baseline=False,
        notes=notes.strip()[:500] if notes and notes.strip() else source.notes,
        created_by=(actor_username or actor_subject)[:120],
    )
    session.add(clone)
    session.flush()

    source_lines = session.execute(
        select(BudgetLine).where(BudgetLine.budget_version_id == source.budget_version_id)
    ).scalars().all()
    for line in source_lines:
        session.add(
            BudgetLine(
                budget_version_id=clone.budget_version_id,
                line_kind=line.line_kind,
                line_code=line.line_code,
                period_num=line.period_num,
                amount=Decimal(str(line.amount)),
            )
        )
    session.add(
        AuditEvent(
            actor_subject=actor_subject,
            action="budget_cloned",
            resource_type="budget_version",
            resource_id=str(clone.budget_version_id),
        )
    )
    session.flush()
    return clone


def serialize_version(session: Session, v: BudgetVersion) -> dict[str, object]:
    line_count = session.execute(
        select(func.count(BudgetLine.budget_line_id)).where(
            BudgetLine.budget_version_id == v.budget_version_id
        )
    ).scalar_one()
    return {
        "budget_version_id": v.budget_version_id,
        "property_id": v.property_id,
        "fiscal_year": v.fiscal_year,
        "name": v.name,
        "status": v.status,
        "is_baseline": v.is_baseline,
        "notes": v.notes,
        "created_by": v.created_by,
        "created_at": v.created_at.isoformat(),
        "activated_at": v.activated_at.isoformat() if v.activated_at is not None else None,
        "line_count": int(line_count),
    }


def list_budget_versions(
    session: Session,
    *,
    property_id: str,
    fiscal_year: int | None = None,
) -> list[dict[str, object]]:
    stmt = select(BudgetVersion).where(BudgetVersion.property_id == property_id)
    if fiscal_year is not None:
        stmt = stmt.where(BudgetVersion.fiscal_year == fiscal_year)
    stmt = stmt.order_by(
        BudgetVersion.fiscal_year.desc(),
        BudgetVersion.is_baseline.desc(),
        BudgetVersion.created_at.desc(),
    )
    rows = session.execute(stmt).scalars().all()
    return [serialize_version(session, v) for v in rows]


def get_version_detail(session: Session, *, version: BudgetVersion) -> dict[str, object]:
    """Return version metadata + grouped P01..P12 matrix for editing/inspection."""
    lines = session.execute(
        select(BudgetLine)
        .where(BudgetLine.budget_version_id == version.budget_version_id)
        .order_by(
            BudgetLine.line_kind.asc(),
            BudgetLine.line_code.asc(),
            BudgetLine.period_num.asc(),
        )
    ).scalars().all()
    accts = {
        a.account_code: a
        for a in session.execute(select(GlAccount)).scalars().all()
    }
    grouped: dict[tuple[str, str], dict[int, Decimal]] = defaultdict(dict)
    for ln in lines:
        grouped[(ln.line_kind, ln.line_code)][ln.period_num] = Decimal(str(ln.amount))

    matrix: list[dict[str, object]] = []
    for (kind, code), pmap in sorted(grouped.items()):
        if kind == "account":
            acct = accts.get(code)
            label = f"{code} — {acct.name}" if acct is not None else code
            account_type = acct.account_type if acct is not None else None
        elif kind == "statistic":
            label = STATISTIC_LABELS.get(code, code)
            account_type = None
        else:
            label = "Total Property Labor Hours" if code == "TOTAL" else f"{code} Labor Hours"
            account_type = None

        whole = kind == "statistic" and code in _WHOLE_STATS
        periods_dict = {f"P{p:02d}": _fmt(pmap.get(p), whole=whole) for p in range(1, 13)}
        if kind == "statistic" and code in _RATIO_STATS:
            vals = list(pmap.values())
            annual_val = (sum(vals, _ZERO) / Decimal(len(vals))) if vals else _ZERO
        else:
            annual_val = sum(pmap.values(), _ZERO)
        matrix.append(
            {
                "line_kind": kind,
                "line_code": code,
                "label": label,
                "account_type": account_type,
                "periods": periods_dict,
                "annual_total": _fmt(annual_val, whole=whole),
            }
        )
    return {
        **serialize_version(session, version),
        "lines": matrix,
    }


# --- Variance Engine ---------------------------------------------------------


def _variance_row(
    *,
    line_kind: str,
    line_code: str,
    label: str,
    actual: Decimal | None,
    budget: Decimal | None,
    higher_is_favorable: bool | None,
    whole: bool = False,
    account_type: str | None = None,
) -> dict[str, object]:
    variance: Decimal | None = None
    variance_pct: Decimal | None = None
    favorable: bool | None = None
    if actual is not None and budget is not None:
        variance = actual - budget
        if budget != _ZERO:
            variance_pct = _q2((variance / abs(budget)) * Decimal("100"))
        if higher_is_favorable is not None:
            if variance == _ZERO:
                favorable = True
            else:
                favorable = (variance > _ZERO) if higher_is_favorable else (variance < _ZERO)
    return {
        "line_kind": line_kind,
        "line_code": line_code,
        "label": label,
        "account_type": account_type,
        "actual": _fmt(actual, whole=whole),
        "budget": _fmt(budget, whole=whole),
        "variance": _fmt(variance, whole=whole),
        "variance_pct": _fmt(variance_pct),
        "favorable": favorable,
    }


def _aggregate_budget(
    lines_by_period: dict[int, Decimal],
    period_nums: list[int],
    *,
    is_ratio: bool,
) -> Decimal | None:
    vals = [lines_by_period[p] for p in period_nums if p in lines_by_period]
    if not vals:
        return None
    if is_ratio:
        return sum(vals, _ZERO) / Decimal(len(vals))
    return sum(vals, _ZERO)


def _actual_gl_balances(
    session: Session,
    *,
    property_id: str,
    start: date,
    end: date,
    accounts: dict[str, GlAccount],
) -> dict[str, Decimal]:
    """Posted GL net per account_code over `[start, end]`, signed by normal balance:
    income/liability/equity = credit - debit; expense/asset = debit - credit."""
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
    dr_by_code: dict[str, Decimal] = defaultdict(lambda: _ZERO)
    cr_by_code: dict[str, Decimal] = defaultdict(lambda: _ZERO)
    for code, posting, raw_amt in rows:
        amt = Decimal(str(raw_amt))
        if posting == "Debit":
            dr_by_code[code] += amt
        else:
            cr_by_code[code] += amt

    out: dict[str, Decimal] = {}
    for code in set(dr_by_code) | set(cr_by_code):
        acct = accounts.get(code)
        if acct is None:
            continue
        dr = dr_by_code[code]
        cr = cr_by_code[code]
        if acct.account_type in ("income", "liability", "equity"):
            out[code] = cr - dr
        else:
            out[code] = dr - cr
    return out


def _actual_statistics(
    session: Session,
    *,
    property_id: str,
    start: date,
    end: date,
) -> dict[str, Decimal | None]:
    """Compute actual USALI statistics over `[start, end]`. Withholds ratio
    metrics honestly when denominators are absent or zero."""
    avail: Decimal | None
    try:
        avail = Decimal(str(inventory.rooms_available(session, property_id, start, end)))
    except inventory.InventoryNotConfigured:
        # Fall back to ingested DAY ROOMS_AVAILABLE if present, else withhold.
        ingested_avail = session.execute(
            select(func.sum(UsaliStatisticFact.value)).where(
                UsaliStatisticFact.property_id == property_id,
                UsaliStatisticFact.business_date >= start,
                UsaliStatisticFact.business_date <= end,
                UsaliStatisticFact.metric_code == "ROOMS_AVAILABLE",
                UsaliStatisticFact.period == "DAY",
                UsaliStatisticFact.is_prior_year.is_(False),
            )
        ).scalar()
        avail = Decimal(str(ingested_avail)) if ingested_avail is not None else None

    occ_sum = session.execute(
        select(func.sum(UsaliStatisticFact.value)).where(
            UsaliStatisticFact.property_id == property_id,
            UsaliStatisticFact.business_date >= start,
            UsaliStatisticFact.business_date <= end,
            UsaliStatisticFact.metric_code == "ROOMS_OCCUPIED",
            UsaliStatisticFact.period == "DAY",
            UsaliStatisticFact.is_prior_year.is_(False),
        )
    ).scalar()
    occupied = Decimal(str(occ_sum)) if occ_sum is not None else None

    room_rev_raw = session.execute(
        select(func.sum(UsaliFinancialFact.amount)).where(
            UsaliFinancialFact.property_id == property_id,
            UsaliFinancialFact.business_date >= start,
            UsaliFinancialFact.business_date <= end,
            UsaliFinancialFact.usali_sub_category == "Rooms",
        )
    ).scalar()
    room_rev = Decimal(str(room_rev_raw)) if room_rev_raw is not None else None

    occ_pct = (
        (occupied / avail) * Decimal("100")
        if occupied is not None and avail is not None and avail > _ZERO
        else None
    )
    adr = (
        room_rev / occupied
        if room_rev is not None and occupied is not None and occupied > _ZERO
        else None
    )
    revpar = (
        room_rev / avail
        if room_rev is not None and avail is not None and avail > _ZERO
        else None
    )
    return {
        "ROOMS_AVAILABLE": avail,
        "ROOMS_OCCUPIED": occupied,
        "OCCUPANCY_PCT": occ_pct,
        "ADR": adr,
        "REVPAR": revpar,
    }


def _actual_labor_hours(
    session: Session,
    *,
    property_id: str,
    start: date,
    end: date,
) -> tuple[str, dict[str, Decimal]]:
    """Return `(basis, hours_by_code)` where `basis` is `'actual'`, `'estimated'`,
    or `'none'`. Keys are `'TOTAL'` plus lowercased department names."""
    dept_name_by_id = {
        dept_id: name
        for dept_id, name in session.execute(
            select(Department.department_id, Department.name).where(
                Department.property_id == property_id
            )
        ).all()
    }

    # Prefer pay-run actuals whose period_end falls inside the fiscal window.
    actual_rows = session.execute(
        select(UsaliActualLaborFact.department_id, func.sum(UsaliActualLaborFact.hours))
        .where(
            UsaliActualLaborFact.property_id == property_id,
            UsaliActualLaborFact.period_end >= start,
            UsaliActualLaborFact.period_end <= end,
        )
        .group_by(UsaliActualLaborFact.department_id)
    ).all()
    if actual_rows:
        out: dict[str, Decimal] = {}
        total = _ZERO
        for dept_id, hrs in actual_rows:
            val = Decimal(str(hrs))
            total += val
            if dept_id is not None and dept_id in dept_name_by_id:
                key = dept_name_by_id[dept_id].lower()
                out[key] = out.get(key, _ZERO) + val
        out["total"] = total
        return "actual", out

    est_rows = session.execute(
        select(UsaliLaborFact.department_id, func.sum(UsaliLaborFact.hours))
        .where(
            UsaliLaborFact.property_id == property_id,
            UsaliLaborFact.business_date >= start,
            UsaliLaborFact.business_date <= end,
        )
        .group_by(UsaliLaborFact.department_id)
    ).all()
    if est_rows:
        out = {}
        total = _ZERO
        for dept_id, hrs in est_rows:
            val = Decimal(str(hrs))
            total += val
            if dept_id is not None and dept_id in dept_name_by_id:
                key = dept_name_by_id[dept_id].lower()
                out[key] = out.get(key, _ZERO) + val
        out["total"] = total
        return "estimated", out

    return "none", {}


def compute_variance_report(
    session: Session,
    *,
    property_id: str,
    fiscal_year: int,
    from_period: int = 1,
    to_period: int = 12,
    budget_version_id: int | None = None,
) -> dict[str, object]:
    """Compute Actual vs. Budget variance across money (GL accounts), statistics,
    and labor hours for `[from_period..to_period]` of `fiscal_year`."""
    if not (1 <= from_period <= to_period <= 12):
        raise BudgetValidationError(["from_period and to_period must satisfy 1 <= from <= to <= 12"])

    cfg = fiscal.require_config(fiscal.config_for(session, property_id))
    period_nums = list(range(from_period, to_period + 1))
    start, _ = fiscal.resolve_period(cfg, f"{fiscal_year}-P{from_period:02d}")
    _, end = fiscal.resolve_period(cfg, f"{fiscal_year}-P{to_period:02d}")

    version: BudgetVersion | None
    if budget_version_id is not None:
        version = session.get(BudgetVersion, budget_version_id)
        if version is None or version.property_id != property_id:
            raise LookupError("budget version not found for this property")
        if version.fiscal_year != fiscal_year:
            raise BudgetValidationError(
                [f"budget version belongs to FY{version.fiscal_year}, not FY{fiscal_year}"]
            )
    else:
        version = session.execute(
            select(BudgetVersion).where(
                BudgetVersion.property_id == property_id,
                BudgetVersion.fiscal_year == fiscal_year,
                BudgetVersion.is_baseline.is_(True),
            )
        ).scalar_one_or_none()
        if version is None:
            raise LookupError(
                f"no active baseline budget for {property_id} FY{fiscal_year} "
                "— import and activate a baseline budget first"
            )

    lines = session.execute(
        select(BudgetLine).where(
            BudgetLine.budget_version_id == version.budget_version_id,
            BudgetLine.period_num.in_(period_nums),
        )
    ).scalars().all()
    by_kind_code: dict[tuple[str, str], dict[int, Decimal]] = defaultdict(dict)
    for ln in lines:
        by_kind_code[(ln.line_kind, ln.line_code)][ln.period_num] = Decimal(str(ln.amount))

    accounts = {
        a.account_code: a
        for a in session.execute(select(GlAccount)).scalars().all()
    }
    actual_gl = _actual_gl_balances(
        session, property_id=property_id, start=start, end=end, accounts=accounts
    )

    # Money lines: union of budgeted GL accounts and active income/expense GL activity.
    budgeted_acct_codes = {code for (kind, code) in by_kind_code if kind == "account"}
    active_ie_codes = {
        code
        for code, val in actual_gl.items()
        if val != _ZERO and accounts[code].account_type in ("income", "expense")
    }
    all_acct_codes = sorted(budgeted_acct_codes | active_ie_codes)

    money_rows: list[dict[str, object]] = []
    rev_actual = _ZERO
    rev_budget = _ZERO
    exp_actual = _ZERO
    exp_budget = _ZERO

    for code in all_acct_codes:
        acct = accounts.get(code)
        acct_type = acct.account_type if acct is not None else "expense"
        label = f"{code} — {acct.name}" if acct is not None else code
        act_val = actual_gl.get(code, _ZERO)
        bud_val = _aggregate_budget(
            by_kind_code.get(("account", code), {}), period_nums, is_ratio=False
        )
        if bud_val is None:
            bud_val = _ZERO
        higher_fav: bool | None = (
            True if acct_type == "income" else (False if acct_type == "expense" else None)
        )
        money_rows.append(
            _variance_row(
                line_kind="account",
                line_code=code,
                label=label,
                actual=act_val,
                budget=bud_val,
                higher_is_favorable=higher_fav,
                account_type=acct_type,
            )
        )
        if acct_type == "income":
            rev_actual += act_val
            rev_budget += bud_val
        elif acct_type == "expense":
            exp_actual += act_val
            exp_budget += bud_val

    totals = {
        "total_operating_revenue": _variance_row(
            line_kind="rollup",
            line_code="TOTAL_OPERATING_REVENUE",
            label="Total Operating Revenue",
            actual=rev_actual,
            budget=rev_budget,
            higher_is_favorable=True,
            account_type="income",
        ),
        "total_operating_expenses": _variance_row(
            line_kind="rollup",
            line_code="TOTAL_OPERATING_EXPENSES",
            label="Total Operating Expenses",
            actual=exp_actual,
            budget=exp_budget,
            higher_is_favorable=False,
            account_type="expense",
        ),
        "net_operating_contribution": _variance_row(
            line_kind="rollup",
            line_code="NET_OPERATING_CONTRIBUTION",
            label="Net Operating Contribution",
            actual=rev_actual - exp_actual,
            budget=rev_budget - exp_budget,
            higher_is_favorable=True,
        ),
    }

    # Statistics rows.
    actual_stats = _actual_statistics(session, property_id=property_id, start=start, end=end)
    stat_rows: list[dict[str, object]] = []
    for code in BUDGET_STATISTIC_CODES:
        bud = _aggregate_budget(
            by_kind_code.get(("statistic", code), {}),
            period_nums,
            is_ratio=(code in _RATIO_STATS),
        )
        act = actual_stats.get(code)
        if bud is None and act is None:
            continue
        stat_rows.append(
            _variance_row(
                line_kind="statistic",
                line_code=code,
                label=STATISTIC_LABELS[code],
                actual=act,
                budget=bud,
                higher_is_favorable=None if code == "ROOMS_AVAILABLE" else True,
                whole=(code in _WHOLE_STATS),
            )
        )

    # Labor-hours rows.
    labor_basis, actual_labor = _actual_labor_hours(
        session, property_id=property_id, start=start, end=end
    )
    budgeted_labor_codes = sorted(
        {code for (kind, code) in by_kind_code if kind == "labor_hours"},
        key=lambda c: (0 if c == "TOTAL" else 1, c.lower()),
    )
    labor_rows: list[dict[str, object]] = []
    seen_labor_lower: set[str] = set()
    for code in budgeted_labor_codes:
        seen_labor_lower.add(code.lower())
        bud = _aggregate_budget(
            by_kind_code.get(("labor_hours", code), {}), period_nums, is_ratio=False
        )
        act = actual_labor.get(code.lower(), _ZERO) if labor_basis != "none" else None
        labor_rows.append(
            _variance_row(
                line_kind="labor_hours",
                line_code=code,
                label="Total Property Labor Hours" if code == "TOTAL" else f"{code} Labor Hours",
                actual=act,
                budget=bud,
                higher_is_favorable=False,
            )
        )
    if "total" not in seen_labor_lower and labor_basis != "none":
        labor_rows.insert(
            0,
            _variance_row(
                line_kind="labor_hours",
                line_code="TOTAL",
                label="Total Property Labor Hours",
                actual=actual_labor["total"],
                budget=_ZERO,
                higher_is_favorable=False,
            ),
        )

    period_label = (
        f"{fiscal_year}-P{from_period:02d}"
        if from_period == to_period
        else f"{fiscal_year}-P{from_period:02d}..P{to_period:02d}"
    )
    return {
        "property_id": property_id,
        "fiscal_year": fiscal_year,
        "from_period": from_period,
        "to_period": to_period,
        "period_label": period_label,
        "window_start": start.isoformat(),
        "window_end": end.isoformat(),
        "version": serialize_version(session, version),
        "labor_basis": labor_basis,
        "money": money_rows,
        "totals": totals,
        "statistics": stat_rows,
        "labor_hours": labor_rows,
    }
