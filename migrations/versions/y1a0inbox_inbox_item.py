"""Admin night-audit inbox archive table (`inbox_item`, FORCE-RLS).

Creates 1 OrgScoped, FORCE-RLS table:
- `inbox_item` — stores PAN-masked metadata and 90-day CMEK GCS archive keys
  for every emailed attachment and manual night-audit upload across the org.
"""

import sqlalchemy as sa
from alembic import op

from usali.tenancy import APP_DB_ROLE, RLS_ORG_VAR

revision = "y1a0inbox"
down_revision = "x1a0billing"
branch_labels = None
depends_on = None

_POLICY = "org_wall"
_PREDICATE = f"org_id = NULLIF(current_setting('{RLS_ORG_VAR}', true), '')::int"
_TABLES = ("inbox_item",)


def upgrade() -> None:
    op.create_table(
        "inbox_item",
        sa.Column("item_id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "org_id",
            sa.Integer(),
            sa.ForeignKey("organization.org_id", name="fk_inbox_item_org"),
            server_default=sa.text("1"),
            nullable=False,
            index=True,
        ),
        sa.Column("property_id", sa.String(length=50), nullable=True),
        sa.Column(
            "email_event_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "email_intake_event.event_id", name="fk_inbox_item_email_event"
            ),
            nullable=True,
        ),
        sa.Column("channel", sa.String(length=16), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("detected_format", sa.String(length=16), nullable=False),
        sa.Column("declared_content_type", sa.String(length=128), nullable=True),
        sa.Column("byte_size", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("gcs_object_key", sa.String(length=512), nullable=True),
        sa.Column("sender", sa.String(length=320), nullable=True),
        sa.Column("subject", sa.String(length=500), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("pms_source", sa.String(length=32), nullable=True),
        sa.Column("report_type", sa.String(length=64), nullable=True),
        sa.Column("business_date", sa.Date(), nullable=True),
        sa.Column("date_source", sa.String(length=32), nullable=True),
        sa.Column(
            "batch_id",
            sa.BigInteger(),
            sa.ForeignKey("ingest_batch.batch_id", name="fk_inbox_item_batch"),
            nullable=True,
        ),
        sa.Column("error_message", sa.String(length=500), nullable=True),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("reprocessed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "channel IN ('email', 'upload')",
            name="ck_inbox_item_channel",
        ),
        sa.CheckConstraint(
            "detected_format IN ('pdf', 'xlsx', 'xml', 'text', 'unknown')",
            name="ck_inbox_item_detected_format",
        ),
        sa.CheckConstraint(
            "status IN ('processed', 'failed', 'unsupported', 'duplicate', "
            "'wrong_property', 'needs_review')",
            name="ck_inbox_item_status",
        ),
        sa.CheckConstraint(
            "date_source IS NULL OR date_source IN ('report_body', 'email_subject', "
            "'paired_trial_balance', 'email_date_inferred', 'night_audit_state', "
            "'manual_override')",
            name="ck_inbox_item_date_source",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "property_id"],
            ["property.org_id", "property.property_id"],
            name="fk_inbox_item_property_org",
        ),
    )

    op.create_index(
        "ix_inbox_item_org_received", "inbox_item", ["org_id", "received_at"]
    )
    op.create_index(
        "ix_inbox_item_org_prop_received",
        "inbox_item",
        ["org_id", "property_id", "received_at"],
    )
    op.create_index(
        "ix_inbox_item_org_status_received",
        "inbox_item",
        ["org_id", "status", "received_at"],
    )
    op.create_index("ix_inbox_item_org_sha256", "inbox_item", ["org_id", "sha256"])

    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {_POLICY} ON {table} "
            f"USING ({_PREDICATE}) WITH CHECK ({_PREDICATE})"
        )

    op.execute(
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON inbox_item TO {APP_DB_ROLE}"
    )
    op.execute(
        "GRANT USAGE, SELECT ON SEQUENCE inbox_item_item_id_seq "
        f"TO {APP_DB_ROLE}"
    )


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.execute(f"DROP POLICY {_POLICY} ON {table}")
    op.drop_index("ix_inbox_item_org_sha256", table_name="inbox_item")
    op.drop_index("ix_inbox_item_org_status_received", table_name="inbox_item")
    op.drop_index("ix_inbox_item_org_prop_received", table_name="inbox_item")
    op.drop_index("ix_inbox_item_org_received", table_name="inbox_item")
    op.drop_index("ix_inbox_item_org_id", table_name="inbox_item")
    op.drop_table("inbox_item")
