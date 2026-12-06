# migrations/versions/p1a0choice_rename_skytouch_to_choiceadvantage.py
"""OH-20 Phase A: rename pms_source 'SKYTOUCH' -> 'CHOICEADVANTAGE'.

The third PMS adapter parses choiceADVANTAGE's Standard Audit Pack (Choice
Hotels' franchise PMS); SkyTouch Hotel OS is a separate, unbuilt product
(ROADMAP §1.4 & §4). This migration updates every `pms_source` column across
the 13 tables that store it. `"CHOICEADVANTAGE"` is 15 characters, fitting
within the existing `String(20)` column width with no DDL changes.

RLS posture follows the `b1e0signupalias` precedent: the 12 org-scoped tables
carry `ENABLE + FORCE ROW LEVEL SECURITY`, and cloud migrations run as a
non-superuser table owner with no org bound, so `NO FORCE` is lifted around the
updates inside Alembic's transaction and `FORCE` restored immediately after.
`usali_mapping_dictionary` is org-free reference data (unpoliced).

Revision ID: p1a0choice
Revises: o1a0intake
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection

revision = "p1a0choice"
down_revision = "o1a0intake"
branch_labels = None
depends_on = None

# Org-scoped tables carrying `pms_source` (all ENABLE + FORCE RLS).
_FORCED_TABLES = (
    "ingest_batch",
    "pms_daily_financial_stage",
    "usali_financial_fact",
    "mapping_exception",
    "pms_daily_statistic_stage",
    "usali_statistic_fact",
    "pms_ledger_balance_stage",
    "usali_ledger_balance_fact",
    "pms_daily_segment_stage",
    "usali_segment_fact",
    "property",
    "property_detection_alias",
)

# Org-free reference table carrying `pms_source` (no RLS policy).
_GLOBAL_TABLES = ("usali_mapping_dictionary",)

_ALL_TABLES = _FORCED_TABLES + _GLOBAL_TABLES


def _rename_source(conn: Connection, old: str, new: str) -> None:
    for table in _FORCED_TABLES:
        conn.execute(sa.text(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY"))
    for table in _ALL_TABLES:
        conn.execute(
            sa.text(f"UPDATE {table} SET pms_source = :new WHERE pms_source = :old"),
            {"old": old, "new": new},
        )
    for table in _FORCED_TABLES:
        conn.execute(sa.text(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY"))


def upgrade() -> None:
    _rename_source(op.get_bind(), "SKYTOUCH", "CHOICEADVANTAGE")


def downgrade() -> None:
    _rename_source(op.get_bind(), "CHOICEADVANTAGE", "SKYTOUCH")
