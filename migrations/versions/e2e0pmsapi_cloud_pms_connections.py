"""Phase 1C: Direct Cloud PMS API connectors (`pms_connection` + `pms_api` intake channel).

Adds per-property `pms_connection` (`OrgScoped` + ENABLE/FORCE ROW LEVEL SECURITY
with the byte-identical `org_wall` predicate + explicit `usali_app` table and
sequence grants) and extends `night_audit_report.intake_channel` CHECK to allow
`'pms_api'`.

Revision ID: e2e0pmsapi
Revises: d2d0rails
"""

import sqlalchemy as sa
from alembic import op

from usali.tenancy import APP_DB_ROLE, RLS_ORG_VAR

revision = "e2e0pmsapi"
down_revision = "d2d0rails"
branch_labels = None
depends_on = None

_POLICY = "org_wall"
_PREDICATE = f"org_id = NULLIF(current_setting('{RLS_ORG_VAR}', true), '')::int"
_TABLES = ("pms_connection",)

_OLD_INTAKE_CHANNEL_CHECK = (
    "intake_channel IN ('upload', 'night_audit', 'email', 'cli')"
)
_NEW_INTAKE_CHANNEL_CHECK = (
    "intake_channel IN ('upload', 'night_audit', 'email', 'cli', 'pms_api')"
)


def upgrade() -> None:
    op.create_table(
        "pms_connection",
        sa.Column(
            "connection_id", sa.BigInteger(), primary_key=True, autoincrement=True
        ),
        sa.Column(
            "org_id",
            sa.Integer(),
            sa.ForeignKey("organization.org_id", name="fk_pms_connection_org"),
            server_default=sa.text("1"),
            nullable=False,
            index=True,
        ),
        sa.Column("property_id", sa.String(length=50), nullable=False),
        sa.Column("provider", sa.String(length=20), nullable=False),
        sa.Column("external_property_id", sa.String(length=128), nullable=True),
        sa.Column("access_token", sa.Text(), nullable=True),
        sa.Column("refresh_token", sa.Text(), nullable=True),
        sa.Column("token_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("api_base_url", sa.String(length=255), nullable=True),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_sync_business_date", sa.Date(), nullable=True),
        sa.Column("last_sync_status", sa.String(length=20), nullable=True),
        sa.Column("last_sync_error", sa.String(length=500), nullable=True),
        sa.Column(
            "connected_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("connected_by", sa.String(length=64), nullable=False),
        sa.CheckConstraint(
            "provider IN ('mews', 'cloudbeds')",
            name="ck_pms_connection_provider",
        ),
        sa.CheckConstraint(
            "last_sync_status IS NULL OR last_sync_status IN ('ok', 'error')",
            name="ck_pms_connection_last_sync_status",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "property_id"],
            ["property.org_id", "property.property_id"],
            name="fk_pms_connection_property",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "org_id",
            "property_id",
            name="uq_pms_connection_org_property",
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
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON pms_connection TO {APP_DB_ROLE}"
    )
    op.execute(
        "GRANT USAGE, SELECT ON SEQUENCE pms_connection_connection_id_seq "
        f"TO {APP_DB_ROLE}"
    )

    op.drop_constraint(
        "ck_night_audit_report_intake_channel",
        "night_audit_report",
        type_="check",
    )
    op.create_check_constraint(
        "ck_night_audit_report_intake_channel",
        "night_audit_report",
        _NEW_INTAKE_CHANNEL_CHECK,
    )


def downgrade() -> None:
    # Remove any pms_api reports and their reviews before restoring the
    # pre-e2e0pmsapi 4-channel CHECK constraint.
    op.execute(
        "DELETE FROM night_audit_report_review "
        "WHERE report_id IN ("
        "  SELECT report_id FROM night_audit_report "
        "  WHERE intake_channel = 'pms_api'"
        ")"
    )
    op.execute("DELETE FROM night_audit_report WHERE intake_channel = 'pms_api'")
    op.drop_constraint(
        "ck_night_audit_report_intake_channel",
        "night_audit_report",
        type_="check",
    )
    op.create_check_constraint(
        "ck_night_audit_report_intake_channel",
        "night_audit_report",
        _OLD_INTAKE_CHANNEL_CHECK,
    )

    for table in reversed(_TABLES):
        op.execute(f"DROP POLICY {_POLICY} ON {table}")
    op.drop_table("pms_connection")
