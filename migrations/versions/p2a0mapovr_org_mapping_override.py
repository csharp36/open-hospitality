# migrations/versions/p2a0mapovr_org_mapping_override.py
"""OH-20 Phase B1: global base CHECKs and per-org mapping override table (ADR-013).

1. Hardens the shared `usali_mapping_dictionary` global base with closed-set
   CHECK constraints on `confidence` and `review_status` (still unpoliced and
   read-only to `usali_app`, per `l2a0rlswall`).
2. Adds `org_mapping_override` as an `OrgScoped` table behind ENABLE + FORCE
   ROW LEVEL SECURITY with the byte-identical `org_wall` predicate (pinned in
   `tests/test_l2_rls_wall.py::test_the_stacked_migrations_share_the_l2_rls_predicate`).
   No explicit GRANT is needed: `usali_app` receives DML via `l2a0rlswall`'s
   ALTER DEFAULT PRIVILEGES.

Revision ID: p2a0mapovr
Revises: p1a0choice
"""

import sqlalchemy as sa
from alembic import op

from usali.tenancy import RLS_ORG_VAR

revision = "p2a0mapovr"
down_revision = "p1a0choice"
branch_labels = None
depends_on = None

_POLICY = "org_wall"
_PREDICATE = f"org_id = NULLIF(current_setting('{RLS_ORG_VAR}', true), '')::int"
_TABLE = "org_mapping_override"

_CONFIDENCES = "('HIGH', 'MEDIUM', 'LOW')"
_REVIEW_STATUSES = "('reviewed', 'needs-review', 'unreviewed')"


def upgrade() -> None:
    op.create_check_constraint(
        "ck_usali_mapping_dictionary_confidence",
        "usali_mapping_dictionary",
        f"confidence IN {_CONFIDENCES}",
    )
    op.create_check_constraint(
        "ck_usali_mapping_dictionary_review_status",
        "usali_mapping_dictionary",
        f"review_status IN {_REVIEW_STATUSES}",
    )

    op.create_table(
        _TABLE,
        sa.Column("override_id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "org_id",
            sa.Integer(),
            sa.ForeignKey("organization.org_id", name=f"fk_{_TABLE}_org"),
            server_default=sa.text("1"),
            nullable=False,
            index=True,
        ),
        sa.Column("pms_source", sa.String(length=20), nullable=False),
        sa.Column("pms_trx_code", sa.String(length=50), nullable=False),
        sa.Column("usali_edition", sa.Integer(), nullable=False),
        sa.Column("usali_schedule_id", sa.Integer(), nullable=True),
        sa.Column("usali_major_category", sa.String(length=100), nullable=False),
        sa.Column("usali_sub_category", sa.String(length=100), nullable=False),
        sa.Column("usali_line_item", sa.String(length=100), nullable=False),
        sa.Column("gl_account_code", sa.String(length=50), nullable=True),
        sa.Column("review_status", sa.String(length=20), nullable=False),
        sa.Column("notes", sa.String(length=500), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("updated_by", sa.String(length=200), nullable=False),
        sa.UniqueConstraint(
            "org_id", "pms_source", "pms_trx_code", "usali_edition",
            name="uq_org_mapping_override_key",
        ),
        sa.CheckConstraint(
            f"review_status IN {_REVIEW_STATUSES}",
            name="ck_org_mapping_override_review_status",
        ),
    )
    op.execute(f"ALTER TABLE {_TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {_TABLE} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {_POLICY} ON {_TABLE} "
        f"USING ({_PREDICATE}) WITH CHECK ({_PREDICATE})"
    )


def downgrade() -> None:
    op.execute(f"DROP POLICY {_POLICY} ON {_TABLE}")
    op.drop_table(_TABLE)
    op.drop_constraint(
        "ck_usali_mapping_dictionary_review_status",
        "usali_mapping_dictionary",
        type_="check",
    )
    op.drop_constraint(
        "ck_usali_mapping_dictionary_confidence",
        "usali_mapping_dictionary",
        type_="check",
    )
