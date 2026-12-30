"""Property locale, currency, country_code columns & wider wage_jurisdiction (Phase 0A).

Adds ISO-2 `country_code`, ISO-3 `currency`, and BCP-47 `locale` columns to
`property` (defaulting to US / USD / en-US for zero-regression backwards
compatibility), widens `wage_jurisdiction` from VARCHAR(10) to VARCHAR(20)
while preserving NULL default semantics (e1f0nodefault), and enforces ISO length
CHECK constraints.
"""

import sqlalchemy as sa
from alembic import op

revision = "a2a0locale"
down_revision = "z1a0str"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "property",
        sa.Column(
            "country_code",
            sa.String(length=2),
            server_default="US",
            nullable=False,
        ),
    )
    op.add_column(
        "property",
        sa.Column(
            "currency",
            sa.String(length=3),
            server_default="USD",
            nullable=False,
        ),
    )
    op.add_column(
        "property",
        sa.Column(
            "locale",
            sa.String(length=16),
            server_default="en-US",
            nullable=False,
        ),
    )
    op.alter_column(
        "property",
        "wage_jurisdiction",
        existing_type=sa.String(length=10),
        type_=sa.String(length=20),
        existing_nullable=True,
    )
    op.create_check_constraint(
        "ck_property_country_code_iso2",
        "property",
        "length(country_code) = 2",
    )
    op.create_check_constraint(
        "ck_property_currency_iso3",
        "property",
        "length(currency) = 3",
    )


def downgrade() -> None:
    op.drop_constraint("ck_property_currency_iso3", "property", type_="check")
    op.drop_constraint("ck_property_country_code_iso2", "property", type_="check")
    op.alter_column(
        "property",
        "wage_jurisdiction",
        existing_type=sa.String(length=20),
        type_=sa.String(length=10),
        existing_nullable=True,
    )
    op.drop_column("property", "locale")
    op.drop_column("property", "currency")
    op.drop_column("property", "country_code")
