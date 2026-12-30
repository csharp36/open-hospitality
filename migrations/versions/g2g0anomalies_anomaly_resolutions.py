"""Pilot Trust & Operator Polish: Dismissible anomaly resolutions (`anomaly_resolution`).

Adds per-property `anomaly_resolution` (`OrgScoped` + ENABLE/FORCE ROW LEVEL
SECURITY with the byte-identical `org_wall` predicate + explicit `usali_app`
table and sequence grants) so operators can acknowledge or dismiss Morning
Briefing anomaly radar alerts with an optional note and restore them later.

Revision ID: g2g0anomalies
Revises: f2f0apaleo
"""

import sqlalchemy as sa
from alembic import op

from usali.tenancy import APP_DB_ROLE, RLS_ORG_VAR

revision = "g2g0anomalies"
down_revision = "f2f0apaleo"
branch_labels = None
depends_on = None

_POLICY = "org_wall"
_PREDICATE = f"org_id = NULLIF(current_setting('{RLS_ORG_VAR}', true), '')::int"
_TABLES = ("anomaly_resolution",)


def upgrade() -> None:
    op.create_table(
        "anomaly_resolution",
        sa.Column(
            "resolution_id", sa.BigInteger(), primary_key=True, autoincrement=True
        ),
        sa.Column(
            "org_id",
            sa.Integer(),
            sa.ForeignKey("organization.org_id", name="fk_anomaly_resolution_org"),
            server_default=sa.text("1"),
            nullable=False,
            index=True,
        ),
        sa.Column("property_id", sa.String(length=50), nullable=False),
        sa.Column("anomaly_id", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("note", sa.String(length=500), nullable=True),
        sa.Column("resolved_by", sa.String(length=64), nullable=False),
        sa.Column(
            "resolved_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('acknowledged', 'dismissed')",
            name="ck_anomaly_resolution_status",
        ),
        sa.ForeignKeyConstraint(
            ["org_id", "property_id"],
            ["property.org_id", "property.property_id"],
            name="fk_anomaly_resolution_property",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "org_id",
            "property_id",
            "anomaly_id",
            name="uq_anomaly_resolution_org_prop_anomaly",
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
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON anomaly_resolution TO {APP_DB_ROLE}"
    )
    op.execute(
        "GRANT USAGE, SELECT ON SEQUENCE anomaly_resolution_resolution_id_seq "
        f"TO {APP_DB_ROLE}"
    )


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.execute(f"DROP POLICY {_POLICY} ON {table}")
    op.drop_table("anomaly_resolution")
