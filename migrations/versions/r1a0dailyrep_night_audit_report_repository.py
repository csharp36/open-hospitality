"""Night-audit report repository with append-only sign-off (OH-24).

Creates two OrgScoped, FORCE-RLS, append-only tables:
- `night_audit_report`: durable redacted extract of each recognized PMS report
  (words + deterministic rendered text + redaction audit metadata).
- `night_audit_report_review`: append-only review / sign-off / flag events.

Both tables REVOKE UPDATE, DELETE from `usali_app` (the `n2a0nightadjust` /
`g1a0glcore` compliance idiom) so archived extracts and sign-offs cannot be
rewritten or erased by the application role.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from usali.tenancy import APP_DB_ROLE, RLS_ORG_VAR

revision = "r1a0dailyrep"
down_revision = "q1a0bankrec"
branch_labels = None
depends_on = None

_POLICY = "org_wall"
_PREDICATE = f"org_id = NULLIF(current_setting('{RLS_ORG_VAR}', true), '')::int"
_TABLES = (
    "night_audit_report",
    "night_audit_report_review",
)


def upgrade() -> None:
    op.create_table(
        "night_audit_report",
        sa.Column("report_id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "org_id",
            sa.Integer(),
            sa.ForeignKey("organization.org_id", name="fk_night_audit_report_org"),
            server_default=sa.text("1"),
            nullable=False,
            index=True,
        ),
        sa.Column("property_id", sa.String(length=50), nullable=False),
        sa.Column(
            "ingest_batch_id",
            sa.BigInteger(),
            sa.ForeignKey("ingest_batch.batch_id", name="fk_night_audit_report_batch"),
            nullable=False,
        ),
        sa.Column("pms_source", sa.String(length=20), nullable=False),
        sa.Column("report_type", sa.String(length=40), nullable=False),
        sa.Column("business_date", sa.Date(), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("source_file", sa.String(length=255), nullable=False),
        sa.Column("file_sha256", sa.String(length=64), nullable=False),
        sa.Column("file_bytes", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column(
            "intake_channel",
            sa.String(length=20),
            server_default=sa.text("'upload'"),
            nullable=False,
        ),
        sa.Column(
            "sections_dropped",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "redaction_stats",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "words",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("rendered_text", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "org_id",
            "report_id",
            name="uq_night_audit_report_org_id_report_id",
        ),
        sa.UniqueConstraint(
            "org_id",
            "property_id",
            "business_date",
            "pms_source",
            "report_type",
            "file_sha256",
            name="uq_night_audit_report_dedup",
        ),
        sa.CheckConstraint(
            "kind IN ('single', 'pack')",
            name="ck_night_audit_report_kind",
        ),
        sa.CheckConstraint(
            "intake_channel IN ('upload', 'night_audit', 'email', 'cli')",
            name="ck_night_audit_report_intake_channel",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "property_id"],
            ["property.org_id", "property.property_id"],
            name="fk_night_audit_report_property_org",
        ),
    )
    op.create_index(
        "ix_night_audit_report_prop_date",
        "night_audit_report",
        ["property_id", "business_date"],
    )

    op.create_table(
        "night_audit_report_review",
        sa.Column("review_id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "org_id",
            sa.Integer(),
            sa.ForeignKey("organization.org_id", name="fk_night_audit_report_review_org"),
            server_default=sa.text("1"),
            nullable=False,
            index=True,
        ),
        sa.Column("report_id", sa.BigInteger(), nullable=False),
        sa.Column("property_id", sa.String(length=50), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("note", sa.String(length=500), nullable=True),
        sa.Column("reviewer_subject", sa.String(length=64), nullable=False),
        sa.Column("reviewer_username", sa.String(length=120), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('approved', 'flagged')",
            name="ck_night_audit_report_review_status",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "report_id"],
            ["night_audit_report.org_id", "night_audit_report.report_id"],
            name="fk_night_audit_report_review_report_org",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "property_id"],
            ["property.org_id", "property.property_id"],
            name="fk_night_audit_report_review_property_org",
        ),
    )
    op.create_index(
        "ix_night_audit_report_review_report_id",
        "night_audit_report_review",
        ["report_id"],
    )

    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {_POLICY} ON {table} "
            f"USING ({_PREDICATE}) WITH CHECK ({_PREDICATE})"
        )
        op.execute(f"REVOKE UPDATE, DELETE ON {table} FROM {APP_DB_ROLE}")


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.execute(f"GRANT UPDATE, DELETE ON {table} TO {APP_DB_ROLE}")
        op.execute(f"DROP POLICY {_POLICY} ON {table}")
    op.drop_index(
        "ix_night_audit_report_review_report_id",
        table_name="night_audit_report_review",
    )
    op.drop_table("night_audit_report_review")
    op.drop_index(
        "ix_night_audit_report_prop_date",
        table_name="night_audit_report",
    )
    op.drop_table("night_audit_report")
