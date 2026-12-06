# migrations/versions/q1a0bankrec_bank_feeds_and_reconciliation.py
"""OH-28: bank feeds and reconciliation tables (ADR-012).

Adds four `OrgScoped` tables — `bank_connection`, `bank_account`,
`bank_transaction`, and `bank_match` — each behind ENABLE + FORCE ROW LEVEL
SECURITY with the byte-identical `org_wall` predicate pinned in
`tests/test_l2_rls_wall.py::test_the_stacked_migrations_share_the_l2_rls_predicate`.

Revision ID: q1a0bankrec
Revises: p2a0mapovr
"""

import sqlalchemy as sa
from alembic import op

from usali.tenancy import RLS_ORG_VAR

revision = "q1a0bankrec"
down_revision = "p2a0mapovr"
branch_labels = None
depends_on = None

_POLICY = "org_wall"
_PREDICATE = f"org_id = NULLIF(current_setting('{RLS_ORG_VAR}', true), '')::int"
_TABLES = ("bank_connection", "bank_account", "bank_transaction", "bank_match")


def upgrade() -> None:
    op.create_table(
        "bank_connection",
        sa.Column("connection_id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "org_id",
            sa.Integer(),
            sa.ForeignKey("organization.org_id", name="fk_bank_connection_org"),
            server_default=sa.text("1"),
            nullable=False,
            index=True,
        ),
        sa.Column("provider", sa.String(length=20), nullable=False),
        sa.Column("institution_name", sa.String(length=120), nullable=False),
        sa.Column("external_item_id", sa.String(length=120), nullable=False),
        sa.Column("access_token", sa.Text(), nullable=False),
        sa.Column("sync_cursor", sa.String(length=500), nullable=True),
        sa.Column(
            "connected_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("connected_by", sa.String(length=200), nullable=False),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint(
            "org_id", "provider", "external_item_id",
            name="uq_bank_connection_org_item",
        ),
        sa.CheckConstraint("provider IN ('plaid')", name="ck_bank_connection_provider"),
    )

    op.create_table(
        "bank_account",
        sa.Column("bank_account_id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "org_id",
            sa.Integer(),
            sa.ForeignKey("organization.org_id", name="fk_bank_account_org"),
            server_default=sa.text("1"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "connection_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "bank_connection.connection_id",
                ondelete="CASCADE",
                name="fk_bank_account_connection",
            ),
            nullable=False,
        ),
        sa.Column("external_account_id", sa.String(length=120), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("mask", sa.String(length=4), nullable=True),
        sa.Column("subtype", sa.String(length=40), nullable=True),
        sa.Column("property_id", sa.String(length=50), nullable=True),
        sa.Column("gl_account_code", sa.String(length=50), nullable=True),
        sa.Column(
            "current_balance",
            sa.Numeric(precision=15, scale=4),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("balance_as_of", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint(
            "org_id", "connection_id", "external_account_id",
            name="uq_bank_account_org_ext",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "property_id"],
            ["property.org_id", "property.property_id"],
            name="fk_bank_account_property_org",
        ),
    )

    op.create_table(
        "bank_transaction",
        sa.Column("bank_txn_id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "org_id",
            sa.Integer(),
            sa.ForeignKey("organization.org_id", name="fk_bank_transaction_org"),
            server_default=sa.text("1"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "bank_account_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "bank_account.bank_account_id",
                ondelete="CASCADE",
                name="fk_bank_transaction_account",
            ),
            nullable=False,
        ),
        sa.Column("external_txn_id", sa.String(length=120), nullable=False),
        sa.Column("posted_date", sa.Date(), nullable=False),
        sa.Column("authorized_date", sa.Date(), nullable=True),
        sa.Column("amount", sa.Numeric(precision=15, scale=4), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("merchant_name", sa.String(length=200), nullable=True),
        sa.Column("category", sa.String(length=100), nullable=True),
        sa.Column(
            "pending",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default=sa.text("'unmatched'"),
            nullable=False,
        ),
        sa.Column("excluded_reason", sa.String(length=300), nullable=True),
        sa.UniqueConstraint(
            "org_id", "bank_account_id", "external_txn_id",
            name="uq_bank_transaction_org_ext",
        ),
        sa.CheckConstraint(
            "status IN ('unmatched', 'matched', 'excluded')",
            name="ck_bank_transaction_status",
        ),
    )

    op.create_table(
        "bank_match",
        sa.Column("match_id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "org_id",
            sa.Integer(),
            sa.ForeignKey("organization.org_id", name="fk_bank_match_org"),
            server_default=sa.text("1"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "bank_txn_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "bank_transaction.bank_txn_id",
                ondelete="CASCADE",
                name="fk_bank_match_txn",
            ),
            nullable=False,
        ),
        sa.Column("match_kind", sa.String(length=30), nullable=False),
        sa.Column("target_ref", sa.String(length=200), nullable=False),
        sa.Column("matched_amount", sa.Numeric(precision=15, scale=4), nullable=False),
        sa.Column("confidence", sa.String(length=20), nullable=False),
        sa.Column("matched_by", sa.String(length=200), nullable=False),
        sa.Column(
            "matched_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("notes", sa.String(length=300), nullable=True),
        sa.UniqueConstraint("org_id", "bank_txn_id", name="uq_bank_match_org_txn"),
        sa.CheckConstraint(
            "match_kind IN ('pms_settlement', 'payroll_debit', 'journal_entry', 'manual')",
            name="ck_bank_match_kind",
        ),
        sa.CheckConstraint(
            "confidence IN ('exact', 'manual')",
            name="ck_bank_match_confidence",
        ),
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
        op.drop_table(table)
