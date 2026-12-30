"""Phase 2A: Extend `pms_connection` provider CHECK constraint to admit Apaleo.

Revision ID: f2f0apaleo
Revises: e2e0pmsapi
"""

from alembic import op

revision = "f2f0apaleo"
down_revision = "e2e0pmsapi"
branch_labels = None
depends_on = None

_OLD_PROVIDER_CHECK = "provider IN ('mews', 'cloudbeds')"
_NEW_PROVIDER_CHECK = "provider IN ('mews', 'cloudbeds', 'apaleo')"


def upgrade() -> None:
    op.drop_constraint(
        "ck_pms_connection_provider",
        "pms_connection",
        type_="check",
    )
    op.create_check_constraint(
        "ck_pms_connection_provider",
        "pms_connection",
        _NEW_PROVIDER_CHECK,
    )


def downgrade() -> None:
    # Remove any Apaleo rows the pre-f2f0apaleo CHECK cannot hold before
    # restoring the 2-provider constraint.
    op.execute("DELETE FROM pms_connection WHERE provider = 'apaleo'")
    op.drop_constraint(
        "ck_pms_connection_provider",
        "pms_connection",
        type_="check",
    )
    op.create_check_constraint(
        "ck_pms_connection_provider",
        "pms_connection",
        _OLD_PROVIDER_CHECK,
    )
