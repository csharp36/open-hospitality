"""Self-serve Stripe billing subscription table and checklist key (OH-19, Sprint 4).

Creates 1 OrgScoped, FORCE-RLS table:
- `org_subscription` (1 subscription row per org, synced via Stripe webhooks)

And extends `org_checklist_override.item_key` CHECK constraint with `'billing'`.
"""

import sqlalchemy as sa
from alembic import op

from usali.tenancy import APP_DB_ROLE, RLS_ORG_VAR

revision = "x1a0billing"
down_revision = "w1a0support"
branch_labels = None
depends_on = None

_POLICY = "org_wall"
_PREDICATE = f"org_id = NULLIF(current_setting('{RLS_ORG_VAR}', true), '')::int"
_TABLES = ("org_subscription",)


def upgrade() -> None:
    op.create_table(
        "org_subscription",
        sa.Column(
            "subscription_id", sa.BigInteger(), primary_key=True, autoincrement=True
        ),
        sa.Column(
            "org_id",
            sa.Integer(),
            sa.ForeignKey("organization.org_id", name="fk_org_subscription_org"),
            server_default=sa.text("1"),
            nullable=False,
            index=True,
        ),
        sa.Column("stripe_customer_id", sa.String(length=120), nullable=True),
        sa.Column("stripe_subscription_id", sa.String(length=120), nullable=True),
        sa.Column(
            "plan_code",
            sa.String(length=64),
            server_default=sa.text("'standard_per_property'"),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.String(length=24),
            server_default=sa.text("'incomplete'"),
            nullable=False,
        ),
        sa.Column(
            "property_seats",
            sa.Integer(),
            server_default=sa.text("1"),
            nullable=False,
        ),
        sa.Column("trial_ends_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("current_period_end", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "cancel_at_period_end",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("org_id", name="uq_org_subscription_org_id"),
        sa.UniqueConstraint(
            "stripe_subscription_id",
            name="uq_org_subscription_stripe_subscription_id",
        ),
        sa.CheckConstraint(
            "status IN ('incomplete', 'trialing', 'active', 'past_due', 'canceled')",
            name="ck_org_subscription_status",
        ),
        sa.CheckConstraint(
            "property_seats >= 1",
            name="ck_org_subscription_property_seats",
        ),
    )

    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {_POLICY} ON {table} "
            f"USING ({_PREDICATE}) WITH CHECK ({_PREDICATE})"
        )

    op.execute(
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON org_subscription TO {APP_DB_ROLE}"
    )
    op.execute(
        "GRANT USAGE, SELECT ON SEQUENCE org_subscription_subscription_id_seq "
        f"TO {APP_DB_ROLE}"
    )

    op.drop_constraint(
        "ck_org_checklist_override_item_key",
        "org_checklist_override",
        type_="check",
    )
    op.create_check_constraint(
        "ck_org_checklist_override_item_key",
        "org_checklist_override",
        "item_key IN ('first_report', 'room_inventory', 'fiscal_calendar', "
        "'payroll', 'accounting', 'demand_feed', 'team', 'billing')",
    )


def downgrade() -> None:
    op.execute("DELETE FROM org_checklist_override WHERE item_key = 'billing'")
    op.drop_constraint(
        "ck_org_checklist_override_item_key",
        "org_checklist_override",
        type_="check",
    )
    op.create_check_constraint(
        "ck_org_checklist_override_item_key",
        "org_checklist_override",
        "item_key IN ('first_report', 'room_inventory', 'fiscal_calendar', "
        "'payroll', 'accounting', 'demand_feed', 'team')",
    )

    for table in reversed(_TABLES):
        op.execute(f"DROP POLICY {_POLICY} ON {table}")
    op.drop_index("ix_org_subscription_org_id", table_name="org_subscription")
    op.drop_table("org_subscription")
