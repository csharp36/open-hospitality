"""Basic receivables (AR city ledger) and payables (AP vendor bills) (OH-29).

Creates 7 OrgScoped, FORCE-RLS tables:
- AR: `ar_account`, `ar_invoice`, `ar_receipt` (append-only by grant)
- AP: `ap_vendor`, `ap_bill`, `ap_bill_line`, `ap_payment` (append-only by grant)

`ar_receipt` and `ap_payment` REVOKE UPDATE, DELETE from `usali_app` so
recorded cash receipts and bill payments stay immutable once posted to the GL.
"""

import sqlalchemy as sa
from alembic import op

from usali.tenancy import APP_DB_ROLE, RLS_ORG_VAR

revision = "t1a0arap"
down_revision = "s1a0budget"
branch_labels = None
depends_on = None

_POLICY = "org_wall"
_PREDICATE = f"org_id = NULLIF(current_setting('{RLS_ORG_VAR}', true), '')::int"
_TABLES = (
    "ar_account",
    "ar_invoice",
    "ar_receipt",
    "ap_vendor",
    "ap_bill",
    "ap_bill_line",
    "ap_payment",
)
_APPEND_ONLY_TABLES = ("ar_receipt", "ap_payment")


def upgrade() -> None:
    op.create_table(
        "ar_account",
        sa.Column("ar_account_id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "org_id",
            sa.Integer(),
            sa.ForeignKey("organization.org_id", name="fk_ar_account_org"),
            server_default=sa.text("1"),
            nullable=False,
            index=True,
        ),
        sa.Column("property_id", sa.String(length=50), nullable=False),
        sa.Column("account_name", sa.String(length=150), nullable=False),
        sa.Column("account_code", sa.String(length=40), nullable=True),
        sa.Column(
            "payment_terms_days",
            sa.Integer(),
            server_default=sa.text("30"),
            nullable=False,
        ),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("notes", sa.String(length=500), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("org_id", "ar_account_id", name="uq_ar_account_org_id_id"),
        sa.UniqueConstraint(
            "org_id", "property_id", "account_name", name="uq_ar_account_org_prop_name"
        ),
        sa.CheckConstraint("payment_terms_days >= 0", name="ck_ar_account_terms_nonneg"),
        sa.ForeignKeyConstraint(
            ["org_id", "property_id"],
            ["property.org_id", "property.property_id"],
            name="fk_ar_account_property_org",
        ),
    )
    op.create_index("ix_ar_account_property", "ar_account", ["property_id"])

    op.create_table(
        "ar_invoice",
        sa.Column("ar_invoice_id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "org_id",
            sa.Integer(),
            sa.ForeignKey("organization.org_id", name="fk_ar_invoice_org"),
            server_default=sa.text("1"),
            nullable=False,
            index=True,
        ),
        sa.Column("property_id", sa.String(length=50), nullable=False),
        sa.Column("ar_account_id", sa.BigInteger(), nullable=False),
        sa.Column("invoice_number", sa.String(length=60), nullable=False),
        sa.Column("invoice_date", sa.Date(), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=False),
        sa.Column("amount", sa.Numeric(15, 4), nullable=False),
        sa.Column("status", sa.String(length=20), server_default=sa.text("'open'"), nullable=False),
        sa.Column(
            "source", sa.String(length=20), server_default=sa.text("'manual'"), nullable=False
        ),
        sa.Column("memo", sa.String(length=300), nullable=True),
        sa.Column("created_by", sa.String(length=120), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("org_id", "ar_invoice_id", name="uq_ar_invoice_org_id_id"),
        sa.UniqueConstraint(
            "org_id",
            "property_id",
            "ar_account_id",
            "invoice_number",
            name="uq_ar_invoice_org_prop_acct_num",
        ),
        sa.CheckConstraint("amount > 0", name="ck_ar_invoice_amount_positive"),
        sa.CheckConstraint(
            "status IN ('open', 'partial', 'paid', 'void')",
            name="ck_ar_invoice_status",
        ),
        sa.CheckConstraint(
            "source IN ('manual', 'pms_aging')",
            name="ck_ar_invoice_source",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "property_id"],
            ["property.org_id", "property.property_id"],
            name="fk_ar_invoice_property_org",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "ar_account_id"],
            ["ar_account.org_id", "ar_account.ar_account_id"],
            name="fk_ar_invoice_account_org",
        ),
    )
    op.create_index("ix_ar_invoice_prop_due", "ar_invoice", ["property_id", "due_date"])

    op.create_table(
        "ar_receipt",
        sa.Column("ar_receipt_id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "org_id",
            sa.Integer(),
            sa.ForeignKey("organization.org_id", name="fk_ar_receipt_org"),
            server_default=sa.text("1"),
            nullable=False,
            index=True,
        ),
        sa.Column("property_id", sa.String(length=50), nullable=False),
        sa.Column("ar_invoice_id", sa.BigInteger(), nullable=False),
        sa.Column("receipt_date", sa.Date(), nullable=False),
        sa.Column("amount", sa.Numeric(15, 4), nullable=False),
        sa.Column(
            "cash_account_code",
            sa.String(length=20),
            server_default=sa.text("'1000'"),
            nullable=False,
        ),
        sa.Column(
            "bank_txn_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "bank_transaction.bank_txn_id",
                ondelete="SET NULL",
                name="fk_ar_receipt_bank_txn",
            ),
            nullable=True,
        ),
        sa.Column("journal_entry_id", sa.BigInteger(), nullable=True),
        sa.Column("reference", sa.String(length=120), nullable=True),
        sa.Column("recorded_by", sa.String(length=120), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint("amount > 0", name="ck_ar_receipt_amount_positive"),
        sa.ForeignKeyConstraint(
            ["org_id", "property_id"],
            ["property.org_id", "property.property_id"],
            name="fk_ar_receipt_property_org",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "ar_invoice_id"],
            ["ar_invoice.org_id", "ar_invoice.ar_invoice_id"],
            name="fk_ar_receipt_invoice_org",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "journal_entry_id"],
            ["journal_entry.org_id", "journal_entry.entry_id"],
            name="fk_ar_receipt_je_org",
        ),
    )
    op.create_index("ix_ar_receipt_invoice", "ar_receipt", ["ar_invoice_id"])

    op.create_table(
        "ap_vendor",
        sa.Column("vendor_id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "org_id",
            sa.Integer(),
            sa.ForeignKey("organization.org_id", name="fk_ap_vendor_org"),
            server_default=sa.text("1"),
            nullable=False,
            index=True,
        ),
        sa.Column("property_id", sa.String(length=50), nullable=True),
        sa.Column("name", sa.String(length=150), nullable=False),
        sa.Column("default_account_code", sa.String(length=20), nullable=True),
        sa.Column(
            "payment_terms_days",
            sa.Integer(),
            server_default=sa.text("30"),
            nullable=False,
        ),
        sa.Column("is_1099", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("notes", sa.String(length=500), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("org_id", "vendor_id", name="uq_ap_vendor_org_id_id"),
        sa.UniqueConstraint("org_id", "name", name="uq_ap_vendor_org_name"),
        sa.CheckConstraint("payment_terms_days >= 0", name="ck_ap_vendor_terms_nonneg"),
        sa.ForeignKeyConstraint(
            ["org_id", "property_id"],
            ["property.org_id", "property.property_id"],
            name="fk_ap_vendor_property_org",
        ),
    )

    op.create_table(
        "ap_bill",
        sa.Column("bill_id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "org_id",
            sa.Integer(),
            sa.ForeignKey("organization.org_id", name="fk_ap_bill_org"),
            server_default=sa.text("1"),
            nullable=False,
            index=True,
        ),
        sa.Column("property_id", sa.String(length=50), nullable=False),
        sa.Column("vendor_id", sa.BigInteger(), nullable=False),
        sa.Column("invoice_number", sa.String(length=60), nullable=False),
        sa.Column("bill_date", sa.Date(), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=False),
        sa.Column("total_amount", sa.Numeric(15, 4), nullable=False),
        sa.Column(
            "status", sa.String(length=20), server_default=sa.text("'draft'"), nullable=False
        ),
        sa.Column("memo", sa.String(length=300), nullable=True),
        sa.Column("journal_entry_id", sa.BigInteger(), nullable=True),
        sa.Column("reversal_entry_id", sa.BigInteger(), nullable=True),
        sa.Column("created_by", sa.String(length=120), nullable=False),
        sa.Column("approved_by", sa.String(length=120), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("org_id", "bill_id", name="uq_ap_bill_org_id_id"),
        sa.UniqueConstraint(
            "org_id",
            "property_id",
            "vendor_id",
            "invoice_number",
            name="uq_ap_bill_org_prop_vendor_num",
        ),
        sa.CheckConstraint("total_amount > 0", name="ck_ap_bill_amount_positive"),
        sa.CheckConstraint(
            "status IN ('draft', 'approved', 'partial', 'paid', 'void')",
            name="ck_ap_bill_status",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "property_id"],
            ["property.org_id", "property.property_id"],
            name="fk_ap_bill_property_org",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "vendor_id"],
            ["ap_vendor.org_id", "ap_vendor.vendor_id"],
            name="fk_ap_bill_vendor_org",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "journal_entry_id"],
            ["journal_entry.org_id", "journal_entry.entry_id"],
            name="fk_ap_bill_je_org",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "reversal_entry_id"],
            ["journal_entry.org_id", "journal_entry.entry_id"],
            name="fk_ap_bill_reversal_je_org",
        ),
    )
    op.create_index("ix_ap_bill_prop_due", "ap_bill", ["property_id", "due_date"])

    op.create_table(
        "ap_bill_line",
        sa.Column("bill_line_id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "org_id",
            sa.Integer(),
            sa.ForeignKey("organization.org_id", name="fk_ap_bill_line_org"),
            server_default=sa.text("1"),
            nullable=False,
            index=True,
        ),
        sa.Column("bill_id", sa.BigInteger(), nullable=False),
        sa.Column("account_code", sa.String(length=20), nullable=False),
        sa.Column("description", sa.String(length=255), nullable=False),
        sa.Column("amount", sa.Numeric(15, 4), nullable=False),
        sa.CheckConstraint("amount > 0", name="ck_ap_bill_line_amount_positive"),
        sa.ForeignKeyConstraint(
            ["org_id", "bill_id"],
            ["ap_bill.org_id", "ap_bill.bill_id"],
            ondelete="CASCADE",
            name="fk_ap_bill_line_bill_org",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "account_code"],
            ["gl_account.org_id", "gl_account.account_code"],
            name="fk_ap_bill_line_account_org",
        ),
    )
    op.create_index("ix_ap_bill_line_bill", "ap_bill_line", ["bill_id"])

    op.create_table(
        "ap_payment",
        sa.Column("ap_payment_id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "org_id",
            sa.Integer(),
            sa.ForeignKey("organization.org_id", name="fk_ap_payment_org"),
            server_default=sa.text("1"),
            nullable=False,
            index=True,
        ),
        sa.Column("property_id", sa.String(length=50), nullable=False),
        sa.Column("bill_id", sa.BigInteger(), nullable=False),
        sa.Column("payment_date", sa.Date(), nullable=False),
        sa.Column("amount", sa.Numeric(15, 4), nullable=False),
        sa.Column(
            "cash_account_code",
            sa.String(length=20),
            server_default=sa.text("'1000'"),
            nullable=False,
        ),
        sa.Column(
            "bank_txn_id",
            sa.BigInteger(),
            sa.ForeignKey(
                "bank_transaction.bank_txn_id",
                ondelete="SET NULL",
                name="fk_ap_payment_bank_txn",
            ),
            nullable=True,
        ),
        sa.Column("journal_entry_id", sa.BigInteger(), nullable=True),
        sa.Column("reference", sa.String(length=120), nullable=True),
        sa.Column("recorded_by", sa.String(length=120), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint("amount > 0", name="ck_ap_payment_amount_positive"),
        sa.ForeignKeyConstraint(
            ["org_id", "property_id"],
            ["property.org_id", "property.property_id"],
            name="fk_ap_payment_property_org",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "bill_id"],
            ["ap_bill.org_id", "ap_bill.bill_id"],
            name="fk_ap_payment_bill_org",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "journal_entry_id"],
            ["journal_entry.org_id", "journal_entry.entry_id"],
            name="fk_ap_payment_je_org",
        ),
    )
    op.create_index("ix_ap_payment_bill", "ap_payment", ["bill_id"])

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
    op.drop_index("ix_ap_payment_bill", table_name="ap_payment")
    op.drop_table("ap_payment")
    op.drop_index("ix_ap_bill_line_bill", table_name="ap_bill_line")
    op.drop_table("ap_bill_line")
    op.drop_index("ix_ap_bill_prop_due", table_name="ap_bill")
    op.drop_table("ap_bill")
    op.drop_table("ap_vendor")
    op.drop_index("ix_ar_receipt_invoice", table_name="ar_receipt")
    op.drop_table("ar_receipt")
    op.drop_index("ix_ar_invoice_prop_due", table_name="ar_invoice")
    op.drop_table("ar_invoice")
    op.drop_index("ix_ar_account_property", table_name="ar_account")
    op.drop_table("ar_account")
