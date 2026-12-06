"""Budget versions and period lines for Actual vs. Budget variance (OH-8).

Creates two OrgScoped, FORCE-RLS tables:
- `budget_version`: versioned annual property budgets with a DB-enforced
  single reporting baseline per `(org_id, property_id, fiscal_year)` via
  partial unique index `uq_budget_version_one_baseline`.
- `budget_line`: period-grain (`1..12`) cells for GL accounts (`account`),
  operating KPIs (`statistic`), and labor hours (`labor_hours`).
"""

import sqlalchemy as sa
from alembic import op

from usali.tenancy import RLS_ORG_VAR

revision = "s1a0budget"
down_revision = "r1a0dailyrep"
branch_labels = None
depends_on = None

_POLICY = "org_wall"
_PREDICATE = f"org_id = NULLIF(current_setting('{RLS_ORG_VAR}', true), '')::int"
_TABLES = (
    "budget_version",
    "budget_line",
)


def upgrade() -> None:
    op.create_table(
        "budget_version",
        sa.Column("budget_version_id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "org_id",
            sa.Integer(),
            sa.ForeignKey("organization.org_id", name="fk_budget_version_org"),
            server_default=sa.text("1"),
            nullable=False,
            index=True,
        ),
        sa.Column("property_id", sa.String(length=50), nullable=False),
        sa.Column("fiscal_year", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default=sa.text("'draft'"),
            nullable=False,
        ),
        sa.Column(
            "is_baseline",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("notes", sa.String(length=500), nullable=True),
        sa.Column("created_by", sa.String(length=120), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint(
            "org_id",
            "budget_version_id",
            name="uq_budget_version_org_id_version_id",
        ),
        sa.UniqueConstraint(
            "org_id",
            "property_id",
            "fiscal_year",
            "name",
            name="uq_budget_version_prop_year_name",
        ),
        sa.CheckConstraint(
            "fiscal_year BETWEEN 2000 AND 2100",
            name="ck_budget_version_fiscal_year",
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'active', 'archived')",
            name="ck_budget_version_status",
        ),
        sa.CheckConstraint(
            "NOT is_baseline OR status = 'active'",
            name="ck_budget_version_baseline_active",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "property_id"],
            ["property.org_id", "property.property_id"],
            name="fk_budget_version_property_org",
        ),
    )
    op.create_index(
        "uq_budget_version_one_baseline",
        "budget_version",
        ["org_id", "property_id", "fiscal_year"],
        unique=True,
        postgresql_where=sa.text("is_baseline"),
    )
    op.create_index(
        "ix_budget_version_prop_year",
        "budget_version",
        ["property_id", "fiscal_year"],
    )

    op.create_table(
        "budget_line",
        sa.Column("budget_line_id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "org_id",
            sa.Integer(),
            sa.ForeignKey("organization.org_id", name="fk_budget_line_org"),
            server_default=sa.text("1"),
            nullable=False,
            index=True,
        ),
        sa.Column("budget_version_id", sa.BigInteger(), nullable=False),
        sa.Column("line_kind", sa.String(length=20), nullable=False),
        sa.Column("line_code", sa.String(length=80), nullable=False),
        sa.Column("period_num", sa.Integer(), nullable=False),
        sa.Column("amount", sa.Numeric(15, 4), nullable=False),
        sa.UniqueConstraint(
            "org_id",
            "budget_version_id",
            "line_kind",
            "line_code",
            "period_num",
            name="uq_budget_line_key",
        ),
        sa.CheckConstraint(
            "line_kind IN ('account', 'statistic', 'labor_hours')",
            name="ck_budget_line_kind",
        ),
        sa.CheckConstraint(
            "period_num BETWEEN 1 AND 12",
            name="ck_budget_line_period_num",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "budget_version_id"],
            ["budget_version.org_id", "budget_version.budget_version_id"],
            ondelete="CASCADE",
            name="fk_budget_line_version_org",
        ),
    )
    op.create_index(
        "ix_budget_line_version",
        "budget_line",
        ["budget_version_id"],
    )

    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {_POLICY} ON {table} "
            f"USING ({_PREDICATE}) WITH CHECK ({_PREDICATE})"
        )


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.execute(f"DROP POLICY {_POLICY} ON {table}")
    op.drop_index("ix_budget_line_version", table_name="budget_line")
    op.drop_table("budget_line")
    op.drop_index("ix_budget_version_prop_year", table_name="budget_version")
    op.drop_index("uq_budget_version_one_baseline", table_name="budget_version")
    op.drop_table("budget_version")
