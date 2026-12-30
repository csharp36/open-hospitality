"""Photo-free PIN kiosk, per-property biometric controls & multi-org kiosk RLS (Phase 0B).

Adds:
- `property` columns for kiosk authentication mode, per-property biometric enablement,
  localized notice version, punch-photo retention days, and Quebec Law 25 CAI declaration
  date, plus CHECK constraints (`ck_property_kiosk_auth_mode`,
  `ck_property_punch_photo_retention_days`).
- `employee` columns for hashed kiosk PIN (`kiosk_pin_hash`), `biometric_opt_out`, and
  `preferred_locale`.
- `employee_face_template` column `written_release_signed_on`.
- Narrow FOR SELECT RLS policy `kiosk_token_lookup` on `kiosk_device` keyed on
  `app.kiosk_token_hash` (mirroring `l3a0aliaslookup`) so kiosk requests resolve their
  device's true `org_id` under FORCE RLS without enumerating tenants.
"""

import sqlalchemy as sa
from alembic import op

from usali.tenancy import RLS_KIOSK_TOKEN_VAR

revision = "b2b0kiosk"
down_revision = "a2a0locale"
branch_labels = None
depends_on = None

_POLICY = "kiosk_token_lookup"
_PREDICATE = (
    f"token_hash = NULLIF(current_setting('{RLS_KIOSK_TOKEN_VAR}', true), '')"
)


def upgrade() -> None:
    op.add_column(
        "property",
        sa.Column(
            "kiosk_auth_mode",
            sa.String(length=20),
            server_default="photo_audit",
            nullable=False,
        ),
    )
    op.add_column(
        "property",
        sa.Column(
            "biometric_enabled",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )
    op.add_column(
        "property",
        sa.Column(
            "biometric_notice_version",
            sa.String(length=50),
            nullable=True,
        ),
    )
    op.add_column(
        "property",
        sa.Column(
            "punch_photo_retention_days",
            sa.Integer(),
            server_default="90",
            nullable=False,
        ),
    )
    op.add_column(
        "property",
        sa.Column(
            "biometric_cai_declaration_date",
            sa.Date(),
            nullable=True,
        ),
    )
    op.create_check_constraint(
        "ck_property_kiosk_auth_mode",
        "property",
        "kiosk_auth_mode IN ('pin', 'badge_nfc', 'photo_audit', 'biometric_opt_in')",
    )
    op.create_check_constraint(
        "ck_property_punch_photo_retention_days",
        "property",
        "punch_photo_retention_days >= 0",
    )

    op.add_column(
        "employee",
        sa.Column("kiosk_pin_hash", sa.String(length=128), nullable=True),
    )
    op.add_column(
        "employee",
        sa.Column(
            "biometric_opt_out",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )
    op.add_column(
        "employee",
        sa.Column("preferred_locale", sa.String(length=16), nullable=True),
    )

    op.add_column(
        "employee_face_template",
        sa.Column("written_release_signed_on", sa.Date(), nullable=True),
    )

    op.execute(
        f"CREATE POLICY {_POLICY} ON kiosk_device FOR SELECT "
        f"USING ({_PREDICATE})"
    )


def downgrade() -> None:
    op.execute(f"DROP POLICY {_POLICY} ON kiosk_device")

    op.drop_column("employee_face_template", "written_release_signed_on")

    op.drop_column("employee", "preferred_locale")
    op.drop_column("employee", "biometric_opt_out")
    op.drop_column("employee", "kiosk_pin_hash")

    op.drop_constraint(
        "ck_property_punch_photo_retention_days", "property", type_="check"
    )
    op.drop_constraint("ck_property_kiosk_auth_mode", "property", type_="check")
    op.drop_column("property", "biometric_cai_declaration_date")
    op.drop_column("property", "punch_photo_retention_days")
    op.drop_column("property", "biometric_notice_version")
    op.drop_column("property", "biometric_enabled")
    op.drop_column("property", "kiosk_auth_mode")
