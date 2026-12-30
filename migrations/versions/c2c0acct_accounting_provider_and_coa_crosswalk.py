"""Phase 0C: Multi-provider accounting credentials (Xero + DATEV EXTF), push ledger
provider column, and GL statutory/tax crosswalk columns.

- Extends `ck_org_integration_credential_provider_fields` on
  `org_integration_credential` with two new accounting arms:
    * `accounting/xero` requiring `refresh_token` and `realm_id` (Xero tenant_id)
    * `accounting/datev_extf` requiring `company_id` (Beraternummer/Mandantennummer)
- Adds `provider VARCHAR(20) NOT NULL DEFAULT 'qbo'` to `qbo_push_ledger`.
- Adds `statutory_account_code VARCHAR(32) NULL` and `tax_code VARCHAR(32) NULL`
  to `gl_account`.
"""

import sqlalchemy as sa
from alembic import op

revision = "c2c0acct"
down_revision = "b2b0kiosk"
branch_labels = None
depends_on = None

# Original 5-arm CHECK from b3a0integcred, restored verbatim on downgrade().
_OLD_CHECK = (
    "(integration = 'payroll' AND provider = 'gusto'"
    "  AND api_token IS NOT NULL AND company_id IS NOT NULL"
    "  AND refresh_token IS NULL AND realm_id IS NULL"
    "  AND client_id IS NULL AND client_secret IS NULL"
    "  AND subscription_key IS NULL AND api_key IS NULL)"
    " OR (integration = 'payroll' AND provider = 'adp'"
    "  AND client_id IS NOT NULL AND client_secret IS NOT NULL"
    "  AND refresh_token IS NULL AND realm_id IS NULL"
    "  AND api_token IS NULL AND company_id IS NULL"
    "  AND subscription_key IS NULL AND api_key IS NULL)"
    " OR (integration = 'accounting' AND provider = 'qbo'"
    "  AND refresh_token IS NOT NULL AND realm_id IS NOT NULL"
    "  AND api_token IS NULL AND company_id IS NULL"
    "  AND client_id IS NULL AND client_secret IS NULL"
    "  AND subscription_key IS NULL AND api_key IS NULL)"
    " OR (integration = 'demand_feed' AND provider = 'delphi'"
    "  AND subscription_key IS NOT NULL"
    "  AND refresh_token IS NULL AND realm_id IS NULL"
    "  AND api_token IS NULL AND company_id IS NULL"
    "  AND client_id IS NULL AND client_secret IS NULL"
    "  AND api_key IS NULL)"
    " OR (integration = 'demand_feed' AND provider = 'tripleseat'"
    "  AND api_key IS NOT NULL"
    "  AND refresh_token IS NULL AND realm_id IS NULL"
    "  AND api_token IS NULL AND company_id IS NULL"
    "  AND client_id IS NULL AND client_secret IS NULL"
    "  AND subscription_key IS NULL)"
)

# BYTE-IDENTICAL to `models.OrgIntegrationCredential.__table_args__`.
# Pinned by `tests/test_integrations.py::test_the_models_check_is_byte_identical_to_the_migrations`.
_CHECK = (
    "(integration = 'payroll' AND provider = 'gusto'"
    "  AND api_token IS NOT NULL AND company_id IS NOT NULL"
    "  AND refresh_token IS NULL AND realm_id IS NULL"
    "  AND client_id IS NULL AND client_secret IS NULL"
    "  AND subscription_key IS NULL AND api_key IS NULL)"
    " OR (integration = 'payroll' AND provider = 'adp'"
    "  AND client_id IS NOT NULL AND client_secret IS NOT NULL"
    "  AND refresh_token IS NULL AND realm_id IS NULL"
    "  AND api_token IS NULL AND company_id IS NULL"
    "  AND subscription_key IS NULL AND api_key IS NULL)"
    " OR (integration = 'accounting' AND provider = 'qbo'"
    "  AND refresh_token IS NOT NULL AND realm_id IS NOT NULL"
    "  AND api_token IS NULL AND company_id IS NULL"
    "  AND client_id IS NULL AND client_secret IS NULL"
    "  AND subscription_key IS NULL AND api_key IS NULL)"
    " OR (integration = 'accounting' AND provider = 'xero'"
    "  AND refresh_token IS NOT NULL AND realm_id IS NOT NULL"
    "  AND api_token IS NULL AND company_id IS NULL"
    "  AND client_id IS NULL AND client_secret IS NULL"
    "  AND subscription_key IS NULL AND api_key IS NULL)"
    " OR (integration = 'accounting' AND provider = 'datev_extf'"
    "  AND company_id IS NOT NULL"
    "  AND refresh_token IS NULL AND realm_id IS NULL"
    "  AND api_token IS NULL"
    "  AND client_id IS NULL AND client_secret IS NULL"
    "  AND subscription_key IS NULL AND api_key IS NULL)"
    " OR (integration = 'demand_feed' AND provider = 'delphi'"
    "  AND subscription_key IS NOT NULL"
    "  AND refresh_token IS NULL AND realm_id IS NULL"
    "  AND api_token IS NULL AND company_id IS NULL"
    "  AND client_id IS NULL AND client_secret IS NULL"
    "  AND api_key IS NULL)"
    " OR (integration = 'demand_feed' AND provider = 'tripleseat'"
    "  AND api_key IS NOT NULL"
    "  AND refresh_token IS NULL AND realm_id IS NULL"
    "  AND api_token IS NULL AND company_id IS NULL"
    "  AND client_id IS NULL AND client_secret IS NULL"
    "  AND subscription_key IS NULL)"
)


def upgrade() -> None:
    op.drop_constraint(
        "ck_org_integration_credential_provider_fields",
        "org_integration_credential",
        type_="check",
    )
    op.create_check_constraint(
        "ck_org_integration_credential_provider_fields",
        "org_integration_credential",
        _CHECK,
    )

    op.add_column(
        "qbo_push_ledger",
        sa.Column(
            "provider",
            sa.String(length=20),
            server_default="qbo",
            nullable=False,
        ),
    )

    op.add_column(
        "gl_account",
        sa.Column("statutory_account_code", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "gl_account",
        sa.Column("tax_code", sa.String(length=32), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("gl_account", "tax_code")
    op.drop_column("gl_account", "statutory_account_code")
    op.drop_column("qbo_push_ledger", "provider")

    # Remove rows for accounting providers the pre-c2c0acct CHECK cannot hold
    # before restoring the 5-arm constraint.
    op.execute(
        "DELETE FROM org_integration_credential "
        "WHERE integration = 'accounting' AND provider IN ('xero', 'datev_extf')"
    )
    op.drop_constraint(
        "ck_org_integration_credential_provider_fields",
        "org_integration_credential",
        type_="check",
    )
    op.create_check_constraint(
        "ck_org_integration_credential_provider_fields",
        "org_integration_credential",
        _OLD_CHECK,
    )
