"""Phase 0D: International open banking, multi-currency billing & rail-tagged deposit accounts.

- Expands `ck_bank_connection_provider` on `bank_connection` to admit Wave 1/2
  Open Banking aggregators (`plaid`, `basiq`, `akahu`, `tink`, `enable_banking`,
  `truelayer`, `flinks`, `lean`).
- Adds ISO-4217 `currency VARCHAR(3) NOT NULL DEFAULT 'USD'` + length=3 CHECK
  constraints on `bank_account`, `bank_transaction`, and `org_subscription`.
- Adds `tax_id_type VARCHAR(16) NOT NULL DEFAULT 'us_ssn'` + CHECK constraint
  on `employee_payroll_profile`.
- Adds `rail_scheme VARCHAR(16) NOT NULL DEFAULT 'us_ach'` + CHECK constraint
  and `sealed_payload TEXT NULL` on `deposit_account`.
"""

import sqlalchemy as sa
from alembic import op

revision = "d2d0rails"
down_revision = "c2c0acct"
branch_labels = None
depends_on = None

_OLD_BANK_PROVIDER_CHECK = "provider IN ('plaid')"
_NEW_BANK_PROVIDER_CHECK = (
    "provider IN ('plaid', 'basiq', 'akahu', 'tink', "
    "'enable_banking', 'truelayer', 'flinks', 'lean')"
)
_TAX_ID_TYPE_CHECK = (
    "tax_id_type IN ('us_ssn', 'uk_nino', 'ca_sin', 'au_tfn', "
    "'nz_ird', 'de_steuer_id', 'in_pan', 'ae_emirates_id')"
)
_DEPOSIT_RAIL_SCHEME_CHECK = (
    "rail_scheme IN ('us_ach', 'uk_bacs', 'sepa_iban', 'ca_eft', "
    "'au_becs', 'nz_bank', 'in_neft', 'ae_iban')"
)


def upgrade() -> None:
    op.drop_constraint(
        "ck_bank_connection_provider",
        "bank_connection",
        type_="check",
    )
    op.create_check_constraint(
        "ck_bank_connection_provider",
        "bank_connection",
        _NEW_BANK_PROVIDER_CHECK,
    )

    op.add_column(
        "bank_account",
        sa.Column(
            "currency",
            sa.String(length=3),
            server_default="USD",
            nullable=False,
        ),
    )
    op.create_check_constraint(
        "ck_bank_account_currency_iso3",
        "bank_account",
        "length(currency) = 3",
    )

    op.add_column(
        "bank_transaction",
        sa.Column(
            "currency",
            sa.String(length=3),
            server_default="USD",
            nullable=False,
        ),
    )
    op.create_check_constraint(
        "ck_bank_transaction_currency_iso3",
        "bank_transaction",
        "length(currency) = 3",
    )

    op.add_column(
        "org_subscription",
        sa.Column(
            "currency",
            sa.String(length=3),
            server_default="USD",
            nullable=False,
        ),
    )
    op.create_check_constraint(
        "ck_org_subscription_currency_iso3",
        "org_subscription",
        "length(currency) = 3",
    )

    op.add_column(
        "employee_payroll_profile",
        sa.Column(
            "tax_id_type",
            sa.String(length=16),
            server_default="us_ssn",
            nullable=False,
        ),
    )
    op.create_check_constraint(
        "ck_employee_payroll_profile_tax_id_type",
        "employee_payroll_profile",
        _TAX_ID_TYPE_CHECK,
    )

    op.add_column(
        "deposit_account",
        sa.Column(
            "rail_scheme",
            sa.String(length=16),
            server_default="us_ach",
            nullable=False,
        ),
    )
    op.create_check_constraint(
        "ck_deposit_account_rail_scheme",
        "deposit_account",
        _DEPOSIT_RAIL_SCHEME_CHECK,
    )
    op.add_column(
        "deposit_account",
        sa.Column("sealed_payload", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("deposit_account", "sealed_payload")
    op.drop_constraint(
        "ck_deposit_account_rail_scheme",
        "deposit_account",
        type_="check",
    )
    op.drop_column("deposit_account", "rail_scheme")

    op.drop_constraint(
        "ck_employee_payroll_profile_tax_id_type",
        "employee_payroll_profile",
        type_="check",
    )
    op.drop_column("employee_payroll_profile", "tax_id_type")

    op.drop_constraint(
        "ck_org_subscription_currency_iso3",
        "org_subscription",
        type_="check",
    )
    op.drop_column("org_subscription", "currency")

    op.drop_constraint(
        "ck_bank_transaction_currency_iso3",
        "bank_transaction",
        type_="check",
    )
    op.drop_column("bank_transaction", "currency")

    op.drop_constraint(
        "ck_bank_account_currency_iso3",
        "bank_account",
        type_="check",
    )
    op.drop_column("bank_account", "currency")

    # Remove rows for non-Plaid providers the pre-d2d0rails CHECK cannot hold
    # before restoring the Plaid-only constraint.
    op.execute("DELETE FROM bank_connection WHERE provider != 'plaid'")
    op.drop_constraint(
        "ck_bank_connection_provider",
        "bank_connection",
        type_="check",
    )
    op.create_check_constraint(
        "ck_bank_connection_provider",
        "bank_connection",
        _OLD_BANK_PROVIDER_CHECK,
    )
