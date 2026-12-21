"""Consent-gated one-time support access grants (Sprint 3).

Creates 1 OrgScoped, FORCE-RLS table:
- `support_access_grant` (tenant-issued, single-use, time-bounded support access)
"""

import sqlalchemy as sa
from alembic import op

from usali.tenancy import APP_DB_ROLE, RLS_ORG_VAR

revision = "w1a0support"
down_revision = "v1a0notify"
branch_labels = None
depends_on = None

_POLICY = "org_wall"
_PREDICATE = f"org_id = NULLIF(current_setting('{RLS_ORG_VAR}', true), '')::int"
_TABLES = ("support_access_grant",)


def upgrade() -> None:
    op.create_table(
        "support_access_grant",
        sa.Column("grant_id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "org_id",
            sa.Integer(),
            sa.ForeignKey("organization.org_id", name="fk_support_access_grant_org"),
            server_default=sa.text("1"),
            nullable=False,
            index=True,
        ),
        sa.Column("code_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "scope",
            sa.String(length=16),
            server_default=sa.text("'read_only'"),
            nullable=False,
        ),
        sa.Column("reason", sa.String(length=500), nullable=False),
        sa.Column("created_by_subject", sa.String(length=200), nullable=False),
        sa.Column("created_by_username", sa.String(length=200), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("redeemed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("redeemed_by_subject", sa.String(length=200), nullable=True),
        sa.Column("redeemed_by_username", sa.String(length=200), nullable=True),
        sa.Column("session_token_hash", sa.String(length=64), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_by_subject", sa.String(length=200), nullable=True),
        sa.UniqueConstraint("code_hash", name="uq_support_access_grant_code_hash"),
        sa.UniqueConstraint(
            "session_token_hash", name="uq_support_access_grant_session_token_hash"
        ),
        sa.CheckConstraint(
            "scope IN ('read_only', 'read_write')",
            name="ck_support_access_grant_scope",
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
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON support_access_grant TO {APP_DB_ROLE}"
    )
    op.execute(
        "GRANT USAGE, SELECT ON SEQUENCE support_access_grant_grant_id_seq "
        f"TO {APP_DB_ROLE}"
    )


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.execute(f"DROP POLICY {_POLICY} ON {table}")
    op.drop_index("ix_support_access_grant_org_id", table_name="support_access_grant")
    op.drop_table("support_access_grant")
