"""Notification delivery routes & append-only delivery audit log (OH-26).

Creates 2 OrgScoped, FORCE-RLS tables:
- `notification_route` (per-property or org-wide channel subscriptions)
- `notification_delivery_log` (append-only audit trail; UPDATE/DELETE revoked from `usali_app`)
"""

import sqlalchemy as sa
from alembic import op

from usali.tenancy import APP_DB_ROLE, RLS_ORG_VAR

revision = "v1a0notify"
down_revision = "u1a0bridge"
branch_labels = None
depends_on = None

_POLICY = "org_wall"
_PREDICATE = f"org_id = NULLIF(current_setting('{RLS_ORG_VAR}', true), '')::int"
_TABLES = (
    "notification_route",
    "notification_delivery_log",
)
_APPEND_ONLY_TABLES = ("notification_delivery_log",)


def upgrade() -> None:
    op.create_table(
        "notification_route",
        sa.Column("route_id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "org_id",
            sa.Integer(),
            sa.ForeignKey("organization.org_id", name="fk_notification_route_org"),
            server_default=sa.text("1"),
            nullable=False,
            index=True,
        ),
        sa.Column("property_id", sa.String(length=50), nullable=True),
        sa.Column("channel", sa.String(length=20), nullable=False),
        sa.Column("event_type", sa.String(length=40), nullable=False),
        sa.Column("recipient", sa.String(length=255), nullable=False),
        sa.Column("recipient_name", sa.String(length=120), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_by", sa.String(length=120), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("org_id", "route_id", name="uq_notification_route_org_id_id"),
        sa.CheckConstraint(
            "channel IN ('email', 'slack', 'sms')",
            name="ck_notification_route_channel",
        ),
        sa.CheckConstraint(
            "event_type IN ('daily_digest', 'night_audit_flagged', 'ap_bill_approval', 'dscr_breach', 'mapping_exception')",
            name="ck_notification_route_event_type",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "property_id"],
            ["property.org_id", "property.property_id"],
            name="fk_notification_route_property_org",
        ),
    )
    op.create_index(
        "ix_notification_route_prop_event",
        "notification_route",
        ["property_id", "event_type"],
    )

    op.create_table(
        "notification_delivery_log",
        sa.Column("delivery_id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "org_id",
            sa.Integer(),
            sa.ForeignKey("organization.org_id", name="fk_notification_delivery_log_org"),
            server_default=sa.text("1"),
            nullable=False,
            index=True,
        ),
        sa.Column("route_id", sa.BigInteger(), nullable=True),
        sa.Column("property_id", sa.String(length=50), nullable=True),
        sa.Column("channel", sa.String(length=20), nullable=False),
        sa.Column("event_type", sa.String(length=40), nullable=False),
        sa.Column("recipient", sa.String(length=255), nullable=False),
        sa.Column("subject", sa.String(length=200), nullable=False),
        sa.Column("body_preview", sa.String(length=1000), nullable=False),
        sa.Column(
            "disclosure_redacted",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("provider", sa.String(length=40), nullable=False),
        sa.Column("provider_message_id", sa.String(length=120), nullable=True),
        sa.Column("error_message", sa.String(length=500), nullable=True),
        sa.Column("triggered_by", sa.String(length=120), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "channel IN ('email', 'slack', 'sms')",
            name="ck_notification_delivery_channel",
        ),
        sa.CheckConstraint(
            "status IN ('sent', 'mock_sent', 'failed', 'suppressed')",
            name="ck_notification_delivery_status",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "property_id"],
            ["property.org_id", "property.property_id"],
            name="fk_notification_delivery_property_org",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "route_id"],
            ["notification_route.org_id", "notification_route.route_id"],
            ondelete="SET NULL",
            name="fk_notification_delivery_route_org",
        ),
    )
    op.create_index(
        "ix_notification_delivery_prop_created",
        "notification_delivery_log",
        ["property_id", "created_at"],
    )

    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {_POLICY} ON {table} "
            f"USING ({_PREDICATE}) WITH CHECK ({_PREDICATE})"
        )
    for table in _APPEND_ONLY_TABLES:
        op.execute(f"REVOKE UPDATE, DELETE ON {table} FROM {APP_DB_ROLE}")


def downgrade() -> None:
    for table in reversed(_APPEND_ONLY_TABLES):
        op.execute(f"GRANT UPDATE, DELETE ON {table} TO {APP_DB_ROLE}")
    for table in reversed(_TABLES):
        op.execute(f"DROP POLICY {_POLICY} ON {table}")
    op.drop_index("ix_notification_delivery_prop_created", table_name="notification_delivery_log")
    op.drop_table("notification_delivery_log")
    op.drop_index("ix_notification_route_prop_event", table_name="notification_route")
    op.drop_table("notification_route")
