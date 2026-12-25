"""STR / Weekly STAR benchmark tables (`str_report_run`, `str_benchmark_fact`, FORCE-RLS).

Creates 2 OrgScoped, FORCE-RLS tables for OH-13:
- `str_report_run` — tracks each ingested STR / Weekly STAR workbook per property
  with SHA-256 idempotency and tenant-scoped composite FK targets.
- `str_benchmark_fact` — stores normalized daily, weekly, running 28-day,
  day-of-week, and segment comp-set metrics (`occupancy`, `adr`, `revpar`).
"""

import sqlalchemy as sa
from alembic import op

from usali.tenancy import APP_DB_ROLE, RLS_ORG_VAR

revision = "z1a0str"
down_revision = "y1a0inbox"
branch_labels = None
depends_on = None

_POLICY = "org_wall"
_PREDICATE = f"org_id = NULLIF(current_setting('{RLS_ORG_VAR}', true), '')::int"
_TABLES = ("str_report_run", "str_benchmark_fact")


def upgrade() -> None:
    op.create_table(
        "str_report_run",
        sa.Column("run_id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "org_id",
            sa.Integer(),
            sa.ForeignKey("organization.org_id", name="fk_str_report_run_org"),
            server_default=sa.text("1"),
            nullable=False,
            index=True,
        ),
        sa.Column("property_id", sa.String(length=50), nullable=False),
        sa.Column("str_property_id", sa.String(length=32), nullable=True),
        sa.Column("chain_id", sa.String(length=32), nullable=True),
        sa.Column(
            "report_kind",
            sa.String(length=32),
            server_default=sa.text("'weekly_star'"),
            nullable=False,
        ),
        sa.Column("week_start", sa.Date(), nullable=False),
        sa.Column("week_end", sa.Date(), nullable=False),
        sa.Column(
            "currency",
            sa.String(length=8),
            server_default=sa.text("'USD'"),
            nullable=False,
        ),
        sa.Column("comp_set_size", sa.Integer(), nullable=True),
        sa.Column("file_hash", sa.String(length=64), nullable=False),
        sa.Column("source_file", sa.String(length=255), nullable=False),
        sa.Column(
            "row_count",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "ingested_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "report_kind IN ('weekly_star', 'monthly_star', 'dstar')",
            name="ck_str_report_run_report_kind",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "property_id"],
            ["property.org_id", "property.property_id"],
            name="fk_str_report_run_property_org",
        ),
        sa.UniqueConstraint(
            "org_id",
            "property_id",
            "file_hash",
            name="uq_str_report_run_org_prop_hash",
        ),
        sa.UniqueConstraint(
            "org_id",
            "run_id",
            name="uq_str_report_run_org_id_run_id",
        ),
    )
    op.create_index(
        "ix_str_report_run_org_prop_week",
        "str_report_run",
        ["org_id", "property_id", "week_end"],
    )

    op.create_table(
        "str_benchmark_fact",
        sa.Column("fact_id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "org_id",
            sa.Integer(),
            sa.ForeignKey("organization.org_id", name="fk_str_benchmark_fact_org"),
            server_default=sa.text("1"),
            nullable=False,
            index=True,
        ),
        sa.Column("property_id", sa.String(length=50), nullable=False),
        sa.Column("run_id", sa.BigInteger(), nullable=False),
        sa.Column("granularity", sa.String(length=20), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column(
            "day_of_week",
            sa.String(length=8),
            server_default=sa.text("'all'"),
            nullable=False,
        ),
        sa.Column(
            "segment",
            sa.String(length=20),
            server_default=sa.text("'total'"),
            nullable=False,
        ),
        sa.Column("metric", sa.String(length=16), nullable=False),
        sa.Column("my_value", sa.Numeric(precision=14, scale=4), nullable=True),
        sa.Column("my_yoy_pct", sa.Numeric(precision=14, scale=4), nullable=True),
        sa.Column("comp_set_value", sa.Numeric(precision=14, scale=4), nullable=True),
        sa.Column("comp_set_yoy_pct", sa.Numeric(precision=14, scale=4), nullable=True),
        sa.Column("index_value", sa.Numeric(precision=14, scale=4), nullable=True),
        sa.Column("index_yoy_pct", sa.Numeric(precision=14, scale=4), nullable=True),
        sa.Column("rank_position", sa.Integer(), nullable=True),
        sa.Column("rank_total", sa.Integer(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "granularity IN ('daily', 'weekly', 'running_28d', 'dow_weekly', 'dow_28d')",
            name="ck_str_benchmark_fact_granularity",
        ),
        sa.CheckConstraint(
            "day_of_week IN ('all', 'sun', 'mon', 'tue', 'wed', 'thu', 'fri', 'sat')",
            name="ck_str_benchmark_fact_day_of_week",
        ),
        sa.CheckConstraint(
            "segment IN ('total', 'transient', 'group', 'contract')",
            name="ck_str_benchmark_fact_segment",
        ),
        sa.CheckConstraint(
            "metric IN ('occupancy', 'adr', 'revpar')",
            name="ck_str_benchmark_fact_metric",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "property_id"],
            ["property.org_id", "property.property_id"],
            name="fk_str_benchmark_fact_property_org",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "run_id"],
            ["str_report_run.org_id", "str_report_run.run_id"],
            ondelete="CASCADE",
            name="fk_str_benchmark_fact_run_org",
        ),
        sa.UniqueConstraint(
            "org_id",
            "property_id",
            "granularity",
            "period_start",
            "period_end",
            "day_of_week",
            "segment",
            "metric",
            name="uq_str_benchmark_fact_grain",
        ),
    )
    op.create_index(
        "ix_str_benchmark_fact_lookup",
        "str_benchmark_fact",
        ["org_id", "property_id", "granularity", "period_end"],
    )

    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {_POLICY} ON {table} "
            f"USING ({_PREDICATE}) WITH CHECK ({_PREDICATE})"
        )

    op.execute(
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON str_report_run TO {APP_DB_ROLE}"
    )
    op.execute(
        "GRANT USAGE, SELECT ON SEQUENCE str_report_run_run_id_seq "
        f"TO {APP_DB_ROLE}"
    )
    op.execute(
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON str_benchmark_fact TO {APP_DB_ROLE}"
    )
    op.execute(
        "GRANT USAGE, SELECT ON SEQUENCE str_benchmark_fact_fact_id_seq "
        f"TO {APP_DB_ROLE}"
    )


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.execute(f"DROP POLICY {_POLICY} ON {table}")
    op.drop_index("ix_str_benchmark_fact_lookup", table_name="str_benchmark_fact")
    op.drop_index("ix_str_benchmark_fact_org_id", table_name="str_benchmark_fact")
    op.drop_table("str_benchmark_fact")
    op.drop_index("ix_str_report_run_org_prop_week", table_name="str_report_run")
    op.drop_index("ix_str_report_run_org_id", table_name="str_report_run")
    op.drop_table("str_report_run")
