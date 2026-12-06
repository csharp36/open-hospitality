"""GOP-to-net-income bridge config & debt schedule tables (OH-10).

Creates 2 OrgScoped, FORCE-RLS tables:
- `property_bridge_config` (per-property below-GOP rates, fixed charges, DSCR covenant)
- `property_debt_tranche` (per-property debt facilities driving interest & debt service)
"""

import sqlalchemy as sa
from alembic import op

from usali.tenancy import RLS_ORG_VAR

revision = "u1a0bridge"
down_revision = "t1a0arap"
branch_labels = None
depends_on = None

_POLICY = "org_wall"
_PREDICATE = f"org_id = NULLIF(current_setting('{RLS_ORG_VAR}', true), '')::int"
_TABLES = (
    "property_bridge_config",
    "property_debt_tranche",
)


def upgrade() -> None:
    op.create_table(
        "property_bridge_config",
        sa.Column("property_id", sa.String(length=50), primary_key=True),
        sa.Column(
            "org_id",
            sa.Integer(),
            sa.ForeignKey("organization.org_id", name="fk_property_bridge_config_org"),
            server_default=sa.text("1"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "base_mgmt_fee_pct",
            sa.Numeric(7, 4),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "incentive_mgmt_fee_pct",
            sa.Numeric(7, 4),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "ffe_reserve_pct",
            sa.Numeric(7, 4),
            server_default=sa.text("0.0400"),
            nullable=False,
        ),
        sa.Column(
            "monthly_property_tax",
            sa.Numeric(15, 4),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "monthly_insurance",
            sa.Numeric(15, 4),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "monthly_rent_fixed",
            sa.Numeric(15, 4),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "monthly_depreciation",
            sa.Numeric(15, 4),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("min_dscr_covenant", sa.Numeric(7, 4), nullable=True),
        sa.Column("updated_by", sa.String(length=120), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "base_mgmt_fee_pct >= 0 AND base_mgmt_fee_pct <= 1",
            name="ck_bridge_base_mgmt_pct",
        ),
        sa.CheckConstraint(
            "incentive_mgmt_fee_pct >= 0 AND incentive_mgmt_fee_pct <= 1",
            name="ck_bridge_inc_mgmt_pct",
        ),
        sa.CheckConstraint(
            "ffe_reserve_pct >= 0 AND ffe_reserve_pct <= 1",
            name="ck_bridge_ffe_pct",
        ),
        sa.CheckConstraint("monthly_property_tax >= 0", name="ck_bridge_prop_tax_nonneg"),
        sa.CheckConstraint("monthly_insurance >= 0", name="ck_bridge_insurance_nonneg"),
        sa.CheckConstraint("monthly_rent_fixed >= 0", name="ck_bridge_rent_nonneg"),
        sa.CheckConstraint("monthly_depreciation >= 0", name="ck_bridge_depr_nonneg"),
        sa.CheckConstraint(
            "min_dscr_covenant IS NULL OR min_dscr_covenant > 0",
            name="ck_bridge_dscr_cov_pos",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "property_id"],
            ["property.org_id", "property.property_id"],
            name="fk_bridge_cfg_property_org",
        ),
    )

    op.create_table(
        "property_debt_tranche",
        sa.Column("tranche_id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "org_id",
            sa.Integer(),
            sa.ForeignKey("organization.org_id", name="fk_property_debt_tranche_org"),
            server_default=sa.text("1"),
            nullable=False,
            index=True,
        ),
        sa.Column("property_id", sa.String(length=50), nullable=False),
        sa.Column("lender_name", sa.String(length=150), nullable=False),
        sa.Column("tranche_name", sa.String(length=120), nullable=False),
        sa.Column("original_principal", sa.Numeric(15, 4), nullable=False),
        sa.Column("current_balance", sa.Numeric(15, 4), nullable=False),
        sa.Column("annual_interest_rate", sa.Numeric(7, 5), nullable=False),
        sa.Column("monthly_principal", sa.Numeric(15, 4), nullable=False),
        sa.Column("monthly_interest", sa.Numeric(15, 4), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("maturity_date", sa.Date(), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("notes", sa.String(length=500), nullable=True),
        sa.Column("created_by", sa.String(length=120), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint("original_principal > 0", name="ck_debt_orig_principal_pos"),
        sa.CheckConstraint("current_balance >= 0", name="ck_debt_cur_balance_nonneg"),
        sa.CheckConstraint("annual_interest_rate >= 0", name="ck_debt_rate_nonneg"),
        sa.CheckConstraint("monthly_principal >= 0", name="ck_debt_m_principal_nonneg"),
        sa.CheckConstraint("monthly_interest >= 0", name="ck_debt_m_interest_nonneg"),
        sa.CheckConstraint("maturity_date >= start_date", name="ck_debt_dates_ordered"),
        sa.ForeignKeyConstraint(
            ["org_id", "property_id"],
            ["property.org_id", "property.property_id"],
            name="fk_debt_tranche_property_org",
        ),
    )
    op.create_index("ix_property_debt_tranche_prop", "property_debt_tranche", ["property_id"])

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
    op.drop_index("ix_property_debt_tranche_prop", table_name="property_debt_tranche")
    op.drop_table("property_debt_tranche")
    op.drop_table("property_bridge_config")
