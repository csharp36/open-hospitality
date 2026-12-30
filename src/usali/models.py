from datetime import date, datetime, time
from decimal import Decimal
from typing import cast

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    Time,
    UniqueConstraint,
    column,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, declared_attr, mapped_column

from usali.crypto import EncryptedBytes, EncryptedString


class Base(DeclarativeBase):
    pass


class OrgScoped:
    """The tenant key (Pillar L decision 1): every tenant-owned table carries
    `org_id` — denormalized, NOT NULL, indexed — the one column the L2 walls
    (the `do_orm_execute` criteria hook and per-table RLS) both filter on.
    Mixed into every model except `Organization` itself (keyed by org_id) and
    the two org-independent reference tables (`usali_schedule`,
    `usali_mapping_dictionary` — the judgment is recorded in `l1a0orgid`).

    The server default `1` is deliberate, and NOT the wage_jurisdiction case
    (e1f0nodefault): L1 ships schema only, no session carries an org context
    until L2/L3, so every existing write path must keep landing rows in the
    single founding tenant (org 1 by construction — A2.1 seeds exactly one
    org) unchanged. While one org exists the default cannot encode a wrong
    decision; the moment it could, L2's RLS WITH CHECK refuses any write
    whose org_id disagrees with the session org. The default is the bridge,
    RLS is the wall.

    L6a KEEPS the default rather than removing it (removing it would mean
    auditing every INSERT path that omits org_id — larger than L6a). Instead
    the write wall (`tenancy._stamp_wall`, a `before_flush` hook) now stamps
    org_id from the session context FIRST on every INSTRUMENTED session, so
    the default only ever applies where NO wall exists: un-instrumented
    owner/superuser paths — alembic data migrations, founding-bound seeds,
    Core `insert()` statements — which act within the founding org. On an
    instrumented org≠1 session the stamp BEATS the default, so the row lands
    in the session's org (pinned in `test_l3_org_resolution`), and an
    explicit cross-org org_id refuses loudly (`OrgContextMismatch`) before
    the DB wall. `Organization` is exempt (org-scoped by its own PK, not
    this mixin): its org_id is the identity provisioning creates.
    """

    # Provided by the Base subclass this is mixed into (for the typechecker;
    # declarative skips dunder annotations, so this maps nothing).
    __tablename__: str

    # declared_attr, not a plain mapped_column: the FK carries the SAME name
    # the migration gave it (fk_<table>_org), so the ORM's schema and the
    # migrated schema never disagree about what a constraint is called.
    @declared_attr
    def org_id(cls) -> Mapped[int]:
        table = getattr(cls, "__tablename__", None)
        if table is None:
            # The L2 application wall's `with_loader_criteria(OrgScoped,
            # lambda cls: cls.org_id == org)` (the documented SQLAlchemy
            # mixin recipe) evaluates its lambda ONCE against the BARE
            # mixin for structural analysis — SQLAlchemy's _WrapUserEntity
            # invokes this declared_attr with cls=OrgScoped, which has no
            # __tablename__. Hand that analysis a plain column expression
            # of the same shape; at compile time the lambda is re-invoked
            # per CONCRETE entity and takes the real mapped path below.
            return cast("Mapped[int]", column("org_id", Integer))
        return mapped_column(
            ForeignKey("organization.org_id", name=f"fk_{table}_org"),
            index=True,
            server_default=text("1"),
        )


class IngestBatch(OrgScoped, Base):
    __tablename__ = "ingest_batch"

    batch_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    pms_source: Mapped[str] = mapped_column(String(20))
    report_type: Mapped[str] = mapped_column(String(40))
    source_file: Mapped[str] = mapped_column(String(255))
    file_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(20), default="started")
    # Counts the report's PRIMARY staged rows (financial/statistic/segment). Rider rows
    # staged under the same batch (e.g. trial-balance ledger block) are not included.
    row_count: Mapped[int] = mapped_column(Integer, default=0)
    error_count: Mapped[int] = mapped_column(Integer, default=0)
    message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PmsDailyFinancialStage(OrgScoped, Base):
    __tablename__ = "pms_daily_financial_stage"
    # org_id discriminator (l8a0tenancyfix / L8-F4): without it the unique is
    # GLOBAL, and stage_records' on_conflict_do_nothing on it SILENTLY drops a
    # second org's row whose content hashes identically.
    __table_args__ = (
        UniqueConstraint(
            "org_id", "pms_source", "business_date", "row_hash",
            name="uq_pms_daily_financial_stage_org_row",
        ),
    )

    stage_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(String(50))
    pms_source: Mapped[str] = mapped_column(String(20))
    report_type: Mapped[str] = mapped_column(String(40))
    business_date: Mapped[date] = mapped_column(Date)
    pms_trx_code: Mapped[str] = mapped_column(String(50))
    pms_trx_desc: Mapped[str | None] = mapped_column(String(255), nullable=True)
    raw_amount: Mapped[float] = mapped_column(Numeric(15, 4))
    room_count: Mapped[int] = mapped_column(Integer, default=0)
    section: Mapped[str | None] = mapped_column(String(30), nullable=True)
    source_file: Mapped[str] = mapped_column(String(255))
    ingest_batch_id: Mapped[int] = mapped_column(ForeignKey("ingest_batch.batch_id"))
    row_hash: Mapped[str] = mapped_column(String(64))
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class UsaliSchedule(Base):
    __tablename__ = "usali_schedule"

    usali_edition: Mapped[int] = mapped_column(Integer, primary_key=True)
    schedule_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100))


MAPPING_CONFIDENCES: tuple[str, ...] = ("HIGH", "MEDIUM", "LOW")
MAPPING_REVIEW_STATUSES: tuple[str, ...] = ("reviewed", "needs-review", "unreviewed")


class UsaliMappingDictionary(Base):
    __tablename__ = "usali_mapping_dictionary"
    __table_args__ = (
        UniqueConstraint("pms_source", "pms_trx_code", "usali_edition"),
        CheckConstraint(
            "confidence IN ('HIGH', 'MEDIUM', 'LOW')",
            name="ck_usali_mapping_dictionary_confidence",
        ),
        CheckConstraint(
            "review_status IN ('reviewed', 'needs-review', 'unreviewed')",
            name="ck_usali_mapping_dictionary_review_status",
        ),
    )

    mapping_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    pms_source: Mapped[str] = mapped_column(String(20))
    pms_trx_code: Mapped[str] = mapped_column(String(50))
    usali_edition: Mapped[int] = mapped_column(Integer)
    usali_schedule_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    usali_major_category: Mapped[str] = mapped_column(String(100))
    usali_sub_category: Mapped[str] = mapped_column(String(100))
    usali_line_item: Mapped[str] = mapped_column(String(100))
    gl_account_code: Mapped[str | None] = mapped_column(String(50), nullable=True)
    confidence: Mapped[str] = mapped_column(String(10), default="MEDIUM")
    review_status: Mapped[str] = mapped_column(String(20), default="unreviewed")
    notes: Mapped[str | None] = mapped_column(String(500), nullable=True)


class OrgMappingOverride(OrgScoped, Base):
    """Per-org overlay on `usali_mapping_dictionary` (ADR-013, OH-20).

    Overrides a global base row or maps a franchise-specific code absent from
    the base. Protected by the L2 FORCE RLS `org_wall` policy; deleting a row
    reverts the org to the global base (or back to unmapped).
    """

    __tablename__ = "org_mapping_override"
    __table_args__ = (
        UniqueConstraint(
            "org_id", "pms_source", "pms_trx_code", "usali_edition",
            name="uq_org_mapping_override_key",
        ),
        CheckConstraint(
            "review_status IN ('reviewed', 'needs-review', 'unreviewed')",
            name="ck_org_mapping_override_review_status",
        ),
    )

    override_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    pms_source: Mapped[str] = mapped_column(String(20))
    pms_trx_code: Mapped[str] = mapped_column(String(50))
    usali_edition: Mapped[int] = mapped_column(Integer)
    usali_schedule_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    usali_major_category: Mapped[str] = mapped_column(String(100))
    usali_sub_category: Mapped[str] = mapped_column(String(100))
    usali_line_item: Mapped[str] = mapped_column(String(100))
    gl_account_code: Mapped[str | None] = mapped_column(String(50), nullable=True)
    review_status: Mapped[str] = mapped_column(String(20), default="reviewed")
    notes: Mapped[str | None] = mapped_column(String(500), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_by: Mapped[str] = mapped_column(String(200))


class UsaliFinancialFact(OrgScoped, Base):
    __tablename__ = "usali_financial_fact"
    __table_args__ = (UniqueConstraint("stage_id"),)

    fact_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(String(50))
    pms_source: Mapped[str] = mapped_column(String(20))
    business_date: Mapped[date] = mapped_column(Date)
    usali_edition: Mapped[int] = mapped_column(Integer)
    usali_schedule_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    usali_major_category: Mapped[str] = mapped_column(String(100))
    usali_sub_category: Mapped[str] = mapped_column(String(100))
    usali_line_item: Mapped[str] = mapped_column(String(100))
    amount: Mapped[float] = mapped_column(Numeric(15, 4))
    room_count: Mapped[int] = mapped_column(Integer, default=0)
    gl_account_code: Mapped[str | None] = mapped_column(String(50), nullable=True)
    ingest_batch_id: Mapped[int] = mapped_column(ForeignKey("ingest_batch.batch_id"))
    stage_id: Mapped[int] = mapped_column(ForeignKey("pms_daily_financial_stage.stage_id"))


class MappingException(OrgScoped, Base):
    __tablename__ = "mapping_exception"
    __table_args__ = (UniqueConstraint("stage_id"),)

    exception_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    pms_source: Mapped[str] = mapped_column(String(20))
    pms_trx_code: Mapped[str] = mapped_column(String(50))
    pms_trx_desc: Mapped[str | None] = mapped_column(String(255), nullable=True)
    stage_id: Mapped[int] = mapped_column(ForeignKey("pms_daily_financial_stage.stage_id"))
    raw_amount: Mapped[float] = mapped_column(Numeric(15, 4))
    business_date: Mapped[date] = mapped_column(Date)
    ingest_batch_id: Mapped[int] = mapped_column(ForeignKey("ingest_batch.batch_id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PmsDailyStatisticStage(OrgScoped, Base):
    __tablename__ = "pms_daily_statistic_stage"
    # org_id discriminator (l8a0tenancyfix / L8-F4): see PmsDailyFinancialStage.
    __table_args__ = (
        UniqueConstraint(
            "org_id", "pms_source", "business_date", "row_hash",
            name="uq_pms_daily_statistic_stage_org_row",
        ),
    )

    stat_stage_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(String(50))
    pms_source: Mapped[str] = mapped_column(String(20))
    report_type: Mapped[str] = mapped_column(String(40))
    business_date: Mapped[date] = mapped_column(Date)
    metric_label: Mapped[str] = mapped_column(String(200))
    period_label: Mapped[str] = mapped_column(String(20))
    is_prior_year: Mapped[bool] = mapped_column(Boolean, default=False)
    value: Mapped[float] = mapped_column(Numeric(18, 4))
    source_file: Mapped[str] = mapped_column(String(255))
    ingest_batch_id: Mapped[int] = mapped_column(ForeignKey("ingest_batch.batch_id"))
    row_hash: Mapped[str] = mapped_column(String(64))
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class UsaliStatisticFact(OrgScoped, Base):
    __tablename__ = "usali_statistic_fact"
    __table_args__ = (UniqueConstraint("stat_stage_id"),)

    stat_fact_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(String(50))
    pms_source: Mapped[str] = mapped_column(String(20))
    business_date: Mapped[date] = mapped_column(Date)
    metric_code: Mapped[str] = mapped_column(String(50))
    period: Mapped[str] = mapped_column(String(10))
    is_prior_year: Mapped[bool] = mapped_column(Boolean, default=False)
    value: Mapped[float] = mapped_column(Numeric(18, 4))
    ingest_batch_id: Mapped[int] = mapped_column(ForeignKey("ingest_batch.batch_id"))
    stat_stage_id: Mapped[int] = mapped_column(
        ForeignKey("pms_daily_statistic_stage.stat_stage_id")
    )


class PmsLedgerBalanceStage(OrgScoped, Base):
    __tablename__ = "pms_ledger_balance_stage"
    # org_id discriminator (l8a0tenancyfix / L8-F4): see PmsDailyFinancialStage.
    __table_args__ = (
        UniqueConstraint(
            "org_id", "pms_source", "business_date", "row_hash",
            name="uq_pms_ledger_balance_stage_org_row",
        ),
    )

    ledger_stage_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(String(50))
    pms_source: Mapped[str] = mapped_column(String(20))
    report_type: Mapped[str] = mapped_column(String(40))
    business_date: Mapped[date] = mapped_column(Date)
    ledger_label: Mapped[str] = mapped_column(String(200))
    amount: Mapped[float] = mapped_column(Numeric(15, 4))
    kind: Mapped[str] = mapped_column(String(20))  # "balance" | "activity"
    source_file: Mapped[str] = mapped_column(String(255))
    ingest_batch_id: Mapped[int] = mapped_column(ForeignKey("ingest_batch.batch_id"))
    row_hash: Mapped[str] = mapped_column(String(64))
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class UsaliLedgerBalanceFact(OrgScoped, Base):
    __tablename__ = "usali_ledger_balance_fact"
    __table_args__ = (
        UniqueConstraint("ledger_stage_id"),
        # One fact per ledger per property per day. A corrected re-export of the same
        # business date re-stages under fresh row hashes (different file_hash); without
        # this constraint promote would add a second GUEST_LEDGER fact and the A/R
        # report would double-count. The conflict surfaces as an IntegrityError through
        # process_file's quarantine path — loud, never silent.
        UniqueConstraint("property_id", "pms_source", "business_date", "ledger_code"),
    )

    ledger_fact_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(String(50))
    pms_source: Mapped[str] = mapped_column(String(20))
    business_date: Mapped[date] = mapped_column(Date)
    ledger_code: Mapped[str] = mapped_column(String(50))
    ledger_name: Mapped[str] = mapped_column(String(100))
    kind: Mapped[str] = mapped_column(String(20))
    amount: Mapped[float] = mapped_column(Numeric(15, 4))
    ingest_batch_id: Mapped[int] = mapped_column(ForeignKey("ingest_batch.batch_id"))
    ledger_stage_id: Mapped[int] = mapped_column(
        ForeignKey("pms_ledger_balance_stage.ledger_stage_id")
    )


class QboPushLedger(OrgScoped, Base):
    """One row per (property, business date) QBO journal-entry push outcome.

    `request_hash` fingerprints the JE content that was (or would be) posted;
    it doubles as the Intuit `requestid` (truncated to 50 chars) so retries of
    the same content replay instead of double-posting. Status lifecycle:
    `pushed` (JE exists in QBO), `failed` (POST attempt rejected — retryable),
    `stale` (the pushed JE no longer matches the current plan — facts changed,
    or the chart did, after a successful push; needs manual correction —
    re-pushing is refused).
    """

    __tablename__ = "qbo_push_ledger"
    __table_args__ = (UniqueConstraint("property_id", "business_date"),)

    push_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(String(50))
    business_date: Mapped[date] = mapped_column(Date)
    request_hash: Mapped[str] = mapped_column(String(64))
    qbo_je_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    provider: Mapped[str] = mapped_column(String(20), default="qbo", server_default="qbo")
    status: Mapped[str] = mapped_column(String(16))  # "pushed" | "failed" | "stale"
    message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    pushed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class GlAccount(OrgScoped, Base):
    """One chart-of-accounts row per org (ADR-011 §1). Seeded from
    mapping/gl_accounts_usali.yaml at provisioning; orgs extend by adding
    rows. `system_role` is how the engine finds structural accounts
    (D-OH27.2) — unique per org where set, so renumbering is free and
    deleting a role-bearing account is refused in gl_api, the enforcement
    point for that rule."""

    __tablename__ = "gl_account"
    __table_args__ = (
        CheckConstraint(
            "account_type IN ('asset', 'contra_asset', 'liability', "
            "'equity', 'income', 'expense')",
            name="ck_gl_account_type",
        ),
        Index(
            "uq_gl_account_org_role",
            "org_id",
            "system_role",
            unique=True,
            postgresql_where=text("system_role IS NOT NULL"),
        ),
    )

    org_id: Mapped[int] = mapped_column(
        ForeignKey("organization.org_id", name="fk_gl_account_org"),
        primary_key=True,
    )
    account_code: Mapped[str] = mapped_column(String(20), primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    account_type: Mapped[str] = mapped_column(String(20))
    usali_schedule_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    usali_major_category: Mapped[str | None] = mapped_column(String(100), nullable=True)
    usali_sub_category: Mapped[str | None] = mapped_column(String(100), nullable=True)
    usali_line_item: Mapped[str | None] = mapped_column(String(100), nullable=True)
    system_role: Mapped[str | None] = mapped_column(String(40), nullable=True)
    statutory_account_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    tax_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class JournalEntry(OrgScoped, Base):
    """One posting event (ADR-011 §2, §3). Append-only: the g1a0glcore
    migration REVOKEs UPDATE and DELETE from the application role, so
    correction is a reversal entry (`reversal_of`), never an edit."""

    __tablename__ = "journal_entry"
    __table_args__ = (
        UniqueConstraint("org_id", "entry_id", name="uq_journal_entry_org"),
        ForeignKeyConstraint(
            ["org_id", "property_id"],
            ["property.org_id", "property.property_id"],
            name="fk_journal_entry_property_org",
        ),
        ForeignKeyConstraint(
            ["org_id", "reversal_of"],
            ["journal_entry.org_id", "journal_entry.entry_id"],
            name="fk_journal_entry_reversal_org",
        ),
    )

    entry_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(String(50))
    business_date: Mapped[date] = mapped_column(Date)
    source_type: Mapped[str] = mapped_column(String(30))
    source_hash: Mapped[str] = mapped_column(String(64))
    memo: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # The FK on this column is the composite fk_journal_entry_reversal_org in
    # __table_args__: (org_id, reversal_of) -> (org_id, entry_id), the same
    # shape every other org-crossing reference here uses. A single-column FK
    # would let the DB accept a reversal pointing at another org's entry.
    reversal_of: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    posted_by: Mapped[str] = mapped_column(String(64))
    posted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class JournalLine(OrgScoped, Base):
    """One side of one entry. Direction lives in `posting`, never in the
    sign — amounts are strictly positive (the JeLine convention, which is
    also what the QBO export body requires). `fact_id` is the drill-through
    link for the pms_daily source; payroll_accrual lines carry NULL and
    name their department in `memo` (design D-OH27.3)."""

    __tablename__ = "journal_line"
    __table_args__ = (
        CheckConstraint(
            "posting IN ('Debit', 'Credit')", name="ck_journal_line_posting"
        ),
        CheckConstraint("amount > 0", name="ck_journal_line_amount_positive"),
        ForeignKeyConstraint(
            ["org_id", "entry_id"],
            ["journal_entry.org_id", "journal_entry.entry_id"],
            name="fk_journal_line_entry_org",
        ),
        ForeignKeyConstraint(
            ["org_id", "account_code"],
            ["gl_account.org_id", "gl_account.account_code"],
            name="fk_journal_line_account_org",
        ),
        # Mirrored in g1a0glcore: the probe shape shared by the balance
        # trigger's per-row SELECT, the composite entry FK, and drill-through
        # reads of one entry's lines.
        Index("ix_journal_line_org_entry", "org_id", "entry_id"),
    )

    line_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    entry_id: Mapped[int] = mapped_column(BigInteger)
    account_code: Mapped[str] = mapped_column(String(20))
    posting: Mapped[str] = mapped_column(String(6))
    amount: Mapped[Decimal] = mapped_column(Numeric(15, 4))
    memo: Mapped[str | None] = mapped_column(String(255), nullable=True)
    fact_id: Mapped[int | None] = mapped_column(
        ForeignKey("usali_financial_fact.fact_id", name="fk_journal_line_fact"),
        nullable=True,
    )


class GlPostingLedger(OrgScoped, Base):
    """One row per (property, business date, source) posting outcome — the
    QboPushLedger precedent (D-OH27.6). `entry_id` is the CURRENT entry for
    that grain; `source_hash` is its content hash, so an unchanged re-run is
    a no-op and a changed one reverses-and-reposts. `message` carries the
    latest refusal and clears on success; `status` says whether a current
    entry exists. The unique constraint is the concurrency arbiter: the
    loser of a simultaneous post raises IntegrityError, loudly."""

    __tablename__ = "gl_posting_ledger"
    __table_args__ = (
        UniqueConstraint(
            "org_id", "property_id", "business_date", "source_type",
            name="uq_gl_posting_ledger_org_row",
        ),
        CheckConstraint(
            "status IN ('posted', 'failed')", name="ck_gl_posting_ledger_status"
        ),
        # Paired: posted <=> a current entry exists (the ck_fiscal_weekday_pair idiom).
        CheckConstraint(
            "(status = 'posted') = (entry_id IS NOT NULL)",
            name="ck_gl_posting_ledger_entry_pair",
        ),
        ForeignKeyConstraint(
            ["org_id", "property_id"],
            ["property.org_id", "property.property_id"],
            name="fk_gl_posting_ledger_property_org",
        ),
        ForeignKeyConstraint(
            ["org_id", "entry_id"],
            ["journal_entry.org_id", "journal_entry.entry_id"],
            name="fk_gl_posting_ledger_entry_org",
        ),
    )

    posting_ledger_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )
    property_id: Mapped[str] = mapped_column(String(50))
    business_date: Mapped[date] = mapped_column(Date)
    source_type: Mapped[str] = mapped_column(String(30))
    source_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    entry_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    status: Mapped[str] = mapped_column(String(10))
    message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    posted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class GlPeriodEvent(OrgScoped, Base):
    """Close/reopen events per (property, fiscal period) — append-only like
    the journal; a period's state is the LAST event (D-OH27.7, the D-B4.1
    derived-not-stored rule). This table IS the audit record for close:
    actor, reason, timestamp live here, not in a parallel AuditEvent."""

    __tablename__ = "gl_period_event"
    __table_args__ = (
        CheckConstraint("event IN ('close', 'reopen')", name="ck_gl_period_event_kind"),
        ForeignKeyConstraint(
            ["org_id", "property_id"],
            ["property.org_id", "property.property_id"],
            name="fk_gl_period_event_property_org",
        ),
    )

    period_event_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )
    property_id: Mapped[str] = mapped_column(String(50))
    period_key: Mapped[str] = mapped_column(String(10))
    event: Mapped[str] = mapped_column(String(10))
    actor_subject: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class PmsDailySegmentStage(OrgScoped, Base):
    __tablename__ = "pms_daily_segment_stage"
    # org_id discriminator (l8a0tenancyfix / L8-F4): see PmsDailyFinancialStage.
    __table_args__ = (
        UniqueConstraint(
            "org_id", "pms_source", "business_date", "row_hash",
            name="uq_pms_daily_segment_stage_org_row",
        ),
    )

    segment_stage_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(String(50))
    pms_source: Mapped[str] = mapped_column(String(20))
    report_type: Mapped[str] = mapped_column(String(40))
    business_date: Mapped[date] = mapped_column(Date)
    segment_code: Mapped[str] = mapped_column(String(50))
    segment_desc: Mapped[str | None] = mapped_column(String(200), nullable=True)
    measure: Mapped[str] = mapped_column(String(30))
    period_label: Mapped[str] = mapped_column(String(20))
    value: Mapped[float] = mapped_column(Numeric(18, 4))
    source_file: Mapped[str] = mapped_column(String(255))
    ingest_batch_id: Mapped[int] = mapped_column(ForeignKey("ingest_batch.batch_id"))
    row_hash: Mapped[str] = mapped_column(String(64))
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class UsaliSegmentFact(OrgScoped, Base):
    __tablename__ = "usali_segment_fact"
    __table_args__ = (
        UniqueConstraint("pms_source", "property_id", "business_date", "usali_segment", "period"),
    )

    segment_fact_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(String(50))
    pms_source: Mapped[str] = mapped_column(String(20))
    business_date: Mapped[date] = mapped_column(Date)
    usali_segment: Mapped[str] = mapped_column(String(20))
    period: Mapped[str] = mapped_column(String(10))
    rooms: Mapped[float] = mapped_column(Numeric(18, 4))
    room_revenue: Mapped[float] = mapped_column(Numeric(15, 4))
    ingest_batch_id: Mapped[int] = mapped_column(ForeignKey("ingest_batch.batch_id"))


# GUARD: Organization deliberately does NOT inherit OrgScoped — its org_id
# is the PRIMARY KEY / tenant identity, not a reference to some other tenant.
# The write wall's exemption (tenancy._stamp_wall) depends on this: do NOT
# make it inherit OrgScoped, or provisioning's founding-bound insert of the
# new org≠1 row would trip OrgContextMismatch (its org_id ≠ the session org).
class Organization(Base):
    """The hotel group. The org is the top of the workforce hierarchy; a
    property belongs to exactly one org. A2.1 seeds a single default org."""

    __tablename__ = "organization"
    __table_args__ = (
        UniqueConstraint("kc_org_alias", name="uq_organization_kc_org_alias"),
    )

    org_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(200), unique=True)
    # The join key to the Keycloak organization alias (L1, for L3): alias ->
    # org_id resolves HERE — the DB is the source of truth; nothing numeric
    # from a token is ever an org_id. NULLABLE (no alias declared yet is the
    # honest state), UNIQUE (two orgs answering to one alias would make
    # resolution a guess, which L3 refuses), bounded (an identifier, not a
    # payload).
    kc_org_alias: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Invite(Base):
    """A one-time, expiring, invite-gate row (Track B/B1, D-B3/D-B4). NOT
    OrgScoped: an invite precedes any tenant, so it carries no org_id and no
    org_wall RLS policy. The raw token is a BEARER secret shown once in the
    emailed link and stored only hashed (SHA-256 hex). `consumed_org_id` is set
    on consume for audit — the tenant the invite became."""

    __tablename__ = "invite"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_invite_token_hash"),
        CheckConstraint(
            "status IN ('pending', 'consumed', 'revoked')",
            name="ck_invite_status",
        ),
    )

    invite_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String(320))
    token_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(10), server_default="pending")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    consumed_org_id: Mapped[int | None] = mapped_column(
        ForeignKey("organization.org_id", name="fk_invite_consumed_org"),
        nullable=True,
    )


class OtpChallenge(Base):
    """A short-lived, hashed, attempt-limited one-time code (Track B/B1). NOT
    OrgScoped — it gates SIGNUP, before any tenant exists. The code is a bearer
    secret stored only as its SHA-256; `attempts` is the fail-closed counter."""

    __tablename__ = "otp_challenge"
    __table_args__ = (
        Index("ix_otp_challenge_purpose_target", "purpose", "target"),
    )

    otp_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    purpose: Mapped[str] = mapped_column(String(30))
    target: Mapped[str] = mapped_column(String(200))
    code_hash: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class PmsInterestRequest(Base):
    """A captured request for a PMS we don't support yet (Track B/B1 Part-2).
    NOT OrgScoped — platform-level demand data an admin reads ACROSS orgs (same
    rationale as Invite/OtpChallenge). The requesting workspace is stored as its
    `org_alias` STRING, deliberately NOT an org_id: a non-tenant table with a
    (nullable) org_id violates the tenancy invariant that org_id ⟺ a NOT NULL,
    RLS-scoped tenant column. `normalized_pms` is the de-dupe key (lowercased,
    non-alphanumerics stripped); UNIQUE(org_alias, normalized_pms) stops one
    workspace spamming the same PMS while admins aggregate demand by
    normalized_pms."""

    __tablename__ = "pms_interest_request"
    __table_args__ = (
        UniqueConstraint("org_alias", "normalized_pms",
                         name="uq_pms_interest_org_norm"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    org_alias: Mapped[str] = mapped_column(String(63))
    email: Mapped[str] = mapped_column(String(320))
    raw_pms: Mapped[str] = mapped_column(String(60))
    normalized_pms: Mapped[str] = mapped_column(String(60))
    status: Mapped[str] = mapped_column(String(12), server_default="new")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class OrgIntegrationCredential(OrgScoped, Base):
    """One tenant's credentials for ONE integration (OH-17, D-OH17.1).

    The row IS the connection: it carries the provider AND its credentials, so
    the two cannot drift. A tenant structurally cannot pick a provider without
    supplying credentials for it. This replaces `OrgSettings`, whose
    `crm_provider` said WHICH provider while `Settings` held its keys — two
    places, one of which was not even per-tenant.

    `org_id` is part of the composite primary key and the FK to `organization`
    (the `OrgChecklistOverride` shape), so both L2 walls confine it
    automatically — the ORM criteria hook and the `org_wall` RLS policy.

    Secrets are `EncryptedString` (ADR-005, AES-256-GCM under a key the server
    HOLDS). That regime and not ADR-004's blind vault because Intuit rotates
    the QBO refresh token on every grant, server-side, with no browser in the
    loop: the server must write the new token back, which a blind-at-rest
    envelope cannot do (D-OH17.2).

    Identifiers (`realm_id`, `company_id`, `client_id`) stay PLAINTEXT
    deliberately — they are not secrets, and reading them during a support
    conversation is worth more than encrypting a company id.

    `connected_at` / `connected_by` record the write EVENT. No probe reads
    them: a `verified_at` consulted as status would be the stored copy D-B4.1
    forbids.

    The CHECK is the SCHEMA MIRROR of `usali.integrations.PROVIDERS` — kept
    literal on purpose so the DB refuses a malformed credential row
    independently of the app import (the `org_checklist_override.item_key`
    discipline). Its "must be NULL" half is not decoration: it is what stops a
    stale `api_key` surviving a switch from Tripleseat to Delphi. If PROVIDERS
    changes, this and the b3a0integcred migration CHECK change with it.
    """

    __tablename__ = "org_integration_credential"
    __table_args__ = (
        CheckConstraint(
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
            "  AND subscription_key IS NULL)",
            name="ck_org_integration_credential_provider_fields",
        ),
    )

    org_id: Mapped[int] = mapped_column(
        ForeignKey("organization.org_id", name="fk_org_integration_credential_org"),
        primary_key=True,
    )
    integration: Mapped[str] = mapped_column(String(20), primary_key=True)
    provider: Mapped[str] = mapped_column(String(20))

    realm_id: Mapped[str | None] = mapped_column(String(64))
    refresh_token: Mapped[str | None] = mapped_column(EncryptedString)
    api_token: Mapped[str | None] = mapped_column(EncryptedString)
    company_id: Mapped[str | None] = mapped_column(String(64))
    client_id: Mapped[str | None] = mapped_column(String(128))
    client_secret: Mapped[str | None] = mapped_column(EncryptedString)
    subscription_key: Mapped[str | None] = mapped_column(EncryptedString)
    api_key: Mapped[str | None] = mapped_column(EncryptedString)

    connected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    connected_by: Mapped[str] = mapped_column(String(64))  # actor keycloak subject


class OrgChecklistOverride(OrgScoped, Base):
    """A dismissed onboarding open item (Track B/B4, D-B4.1). The ONLY
    persisted checklist state: every item's done/open status is DERIVED by
    probing what is actually configured, so there is no stored status to go
    stale. Presence of a row means dismissed; un-dismissing is a row delete
    (no `state` column — with one legal value it could only say one thing).

    `org_id` is part of the composite primary key and the FK to
    `organization`, the `OrgIntegrationCredential` "org-scoped by its own
    composite key" shape. Both L2 walls therefore confine it automatically —
    the ORM criteria hook and the `org_wall` RLS policy.

    A dismissal LOSES to a probe that says done (D-B4.4): `checklist.evaluate`
    consults this table only when the probe reports the item still open.
    """

    __tablename__ = "org_checklist_override"
    # The CHECK is the SCHEMA MIRROR of the keys in usali.checklist.ITEMS —
    # kept literal on purpose so the DB refuses an unknown key independently
    # of the app import (the org_integration_credential.integration
    # discipline). Adding an item means editing ITEMS *and* this literal plus
    # its migration.
    __table_args__ = (
        CheckConstraint(
            "item_key IN ('first_report', 'room_inventory', 'fiscal_calendar', "
            "'payroll', 'accounting', 'demand_feed', 'team', 'billing')",
            name="ck_org_checklist_override_item_key",
        ),
    )

    org_id: Mapped[int] = mapped_column(
        ForeignKey("organization.org_id", name="fk_org_checklist_override_org"),
        primary_key=True,
    )
    item_key: Mapped[str] = mapped_column(String(40), primary_key=True)
    note: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Property(OrgScoped, Base):
    """The DB system of record for a property. `property_id` is the SAME short
    code ("HISJ"/"SSSJ") already denormalized across every fact/stage table, so
    existing rows remain referentially meaningful without a data rewrite."""

    __tablename__ = "property"
    # (org_id, property_id) unique: the target of the composite FKs from
    # role_assignment / employee_assignment / timecard_adjustment (l1a0orgid).
    # org_id itself comes from OrgScoped since L1.
    __table_args__ = (
        UniqueConstraint("org_id", "property_id", name="uq_property_org"),
        CheckConstraint("length(country_code) = 2", name="ck_property_country_code_iso2"),
        CheckConstraint("length(currency) = 3", name="ck_property_currency_iso3"),
        CheckConstraint(
            "kiosk_auth_mode IN ('pin', 'badge_nfc', 'photo_audit', 'biometric_opt_in')",
            name="ck_property_kiosk_auth_mode",
        ),
        CheckConstraint(
            "punch_photo_retention_days >= 0",
            name="ck_property_punch_photo_retention_days",
        ),
    )

    property_id: Mapped[str] = mapped_column(String(50), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    pms_source: Mapped[str] = mapped_column(String(20))
    country_code: Mapped[str] = mapped_column(String(2), server_default="US", default="US")
    currency: Mapped[str] = mapped_column(String(3), server_default="USD", default="USD")
    locale: Mapped[str] = mapped_column(String(16), server_default="en-US", default="en-US")
    # IANA timezone — punches are attributed to a business date in the PROPERTY'S
    # local time (see usali.attendance). Defaults to the pilot's zone.
    timezone: Mapped[str] = mapped_column(
        String(50), server_default="America/Los_Angeles"
    )
    # Which jurisdiction's WAGE rules price this property's hours. Distinct from
    # `timezone`: the same zone spans states with very different overtime law
    # (America/Los_Angeles covers California, Nevada, and Washington, whose daily
    # overtime rules differ or are absent). Resolved through
    # usali.overtime_rules, which refuses unknown values rather than defaulting.
    # NO server default: creating a property must be an explicit decision about
    # which wage rules price its hours. A lingering 'US-CA' default silently gave
    # a new out-of-state property California daily overtime and double time --
    # converting overtime_rules' deliberate refusal into a silent miscosting,
    # since that refusal fires on an UNRECOGNIZED jurisdiction, never an unset one.
    # NO DEFAULT, in the model OR the schema, and NULLABLE on purpose.
    #
    # `e1f0nodefault` dropped the server default so a new property could not
    # silently inherit California daily overtime and double time. A Python-side
    # `default="US-CA"` defeated that entirely -- the ORM is the only path that
    # creates properties, so a Texas property still came out Californian. Both
    # guarding tests asserted on `information_schema.column_default` and passed
    # while the behaviour they described was false.
    #
    # Removing the default then exposed the real gap: PMS ingestion CREATES
    # properties, and a nightly revenue file knows nothing about wage law. So
    # NULL is the honest state for "nobody has said yet" -- a property can exist
    # for revenue reporting without one. `rules_for(None)` refuses, which turns
    # an unstated jurisdiction into a blocked pay run naming the property rather
    # than into silently Californian overtime.
    wage_jurisdiction: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # The CRM-side identity of this property (Pillar J, plan decision 6):
    # a Delphi hotel ref or Tripleseat location id, declared in
    # `mapping/properties.yaml` and seeded here — the wage_jurisdiction
    # pattern verbatim, including "a re-seed never blanks an operator-set
    # value". NULL is the honest state for "no CRM speaks for this
    # property"; the pull path refuses it BY NAME rather than guessing.
    crm_ref: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # Phase 0B: per-property kiosk authentication mode and biometric privacy controls.
    kiosk_auth_mode: Mapped[str] = mapped_column(
        String(20), server_default="photo_audit", default="photo_audit"
    )
    biometric_enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    biometric_notice_version: Mapped[str | None] = mapped_column(
        String(50), nullable=True
    )
    punch_photo_retention_days: Mapped[int] = mapped_column(
        Integer, server_default="90", default=90
    )
    biometric_cai_declaration_date: Mapped[date | None] = mapped_column(
        Date, nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class PropertyDetectionAlias(OrgScoped, Base):
    """Carries what the `properties.yaml` rows held: the (property, pms_source,
    match_phrase) triple `detect.py` resolves a report's property from. Replaces
    the YAML file as the runtime detection registry."""

    __tablename__ = "property_detection_alias"
    __table_args__ = (
        UniqueConstraint("property_id", "pms_source", "match_phrase"),
    )

    alias_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(ForeignKey("property.property_id"))
    pms_source: Mapped[str] = mapped_column(String(20))
    match_phrase: Mapped[str] = mapped_column(String(200))


class Department(OrgScoped, Base):
    __tablename__ = "department"
    __table_args__ = (
        UniqueConstraint("property_id", "name"),
        # Composite-FK target: the money facts attribute dollars on this axis.
        UniqueConstraint("org_id", "department_id", name="uq_department_org"),
        # ...and a composite FK in its own right. L8 left this one single-column
        # on the reasoning that its unique is (property_id, name), so a squat
        # denies one named slot rather than a whole capability. That weighed the
        # DoS and nothing else, and it predates POST /api/departments — which
        # takes property_id from the CALLER. A single-column FK validates that
        # id with owner privileges, i.e. past RLS, so it would happily anchor an
        # org-1 department to an org-2 property. The composite makes the
        # cross-org reference unrepresentable; the endpoint's own scope check is
        # the first door, this is the wall behind it. (l9a0deptfk)
        ForeignKeyConstraint(
            ["org_id", "property_id"], ["property.org_id", "property.property_id"],
            name="fk_department_property_org",
        ),
    )

    department_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(String(50))
    name: Mapped[str] = mapped_column(String(100))
    # The labor-cost seam to USALI Schedule 14/15 (populated when Pillar B
    # produces labor cost). Nullable now — not every department maps yet.
    usali_schedule_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    usali_edition: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Position(OrgScoped, Base):
    __tablename__ = "position"
    # Composite-FK target (employee_assignment): flsa_exempt prices overtime.
    __table_args__ = (
        UniqueConstraint("org_id", "position_id", name="uq_position_org"),
    )

    position_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    department_id: Mapped[int] = mapped_column(ForeignKey("department.department_id"))
    title: Mapped[str] = mapped_column(String(100))
    flsa_exempt: Mapped[bool] = mapped_column(Boolean)  # FLSA exempt vs non-exempt
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


# The closed set of pay types, enforced at every door (onboarding API, roster
# seed) rather than written twice — the E1 ramp lesson: every copy of a
# predicate is an independent chance to get it wrong.
EXCLUDE_FROM_PAYROLL = "exclude_from_payroll"
PAY_TYPES = frozenset({"hourly", "salary", EXCLUDE_FROM_PAYROLL})

# Closed vocabularies for property config (property_config_api + demo seed).
# The DB CHECKs below are the literal SCHEMA MIRROR of these sets — kept literal
# on purpose so the database refuses an unknown value independently of the app
# import, the `ck_org_integration_credential_provider_fields` idiom.
OOO_REASON_CODES = frozenset({
    "maintenance", "renovation", "damage", "deep_clean", "other",
    "do_not_rent", "owner_occupied",
})
CALENDAR_TYPES = frozenset({"calendar_month", "445"})
ADR_ROOM_BASES = frozenset({"as_reported", "exclude_comp_house"})
KIOSK_AUTH_MODES = frozenset({"pin", "badge_nfc", "photo_audit", "biometric_opt_in"})


class Employee(OrgScoped, Base):
    __tablename__ = "employee"
    __table_args__ = (
        UniqueConstraint("keycloak_subject"),
        # The enum answers the STATUS question, the date answers the DATE
        # question (schedule_api compares against it), and this keeps the two
        # from ever disagreeing about whether someone is terminated. Mirrored
        # in e3a0class; drift between model and migration is a known blind
        # spot (see BACKLOG: census UniqueConstraint), mirrored anyway.
        CheckConstraint(
            "(employment_status = 'terminated') = (termination_date IS NOT NULL)",
            name="ck_employee_terminated_iff_dated",
        ),
        # The composite-FK anchor of the whole wage/PII spine (l1a0orgid):
        # every table that pays, records hours for, or holds PII about an
        # employee references (org_id, employee_id), so a cross-org reference
        # is refused by the SCHEMA — FK checks bypass RLS.
        UniqueConstraint("org_id", "employee_id", name="uq_employee_org"),
        # The manager chain stays inside the org (PII graph).
        ForeignKeyConstraint(
            ["org_id", "manager_employee_id"],
            ["employee.org_id", "employee.employee_id"],
            name="fk_employee_manager_org",
        ),
    )

    employee_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # 1:1 to a Keycloak subject id. NULL until A2.3 onboarding provisions the
    # Keycloak user; the app record is the system of record either way.
    keycloak_subject: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # property_id / department_id / position_id REMOVED in E1 Task 9 — they live
    # on employee_assignment now, effective-dated and many-per-employee. See
    # usali.assignments for every question they used to answer.
    full_name: Mapped[str] = mapped_column(String(200))
    # "hourly" | "salary" | "exclude_from_payroll". The third is a PAY TYPE and
    # not a boolean beside the others: hourly+excluded would express a person
    # who is simultaneously priced and unpriceable. Excluded staff produce no
    # UsaliLaborFact rows at all and are filtered from the pay-run population
    # (E3 decision 4) — four El Sendero staff carry it today.
    pay_type: Mapped[str] = mapped_column(String(20))
    # "full_time" | "part_time" | NULL (unknown — not backfillable from the
    # incumbent). No consumer gates on it yet; E4's PTO accrual will.
    full_part_time: Mapped[str | None] = mapped_column(String(10), nullable=True)
    # Compliance metadata, not documents. Storage of the artifacts themselves
    # is blocked on the I-9 retention question (BACKLOG).
    i9_submitted_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    w4_submitted_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    # "active" | "inactive" | "leave" | "terminated". `terminated` is entered
    # ONLY through onboarding.terminate_employee — it is the one path that
    # closes assignments and refuses to strand a filed day. Python default,
    # no server default (e1f0: a new row's status must be this code's
    # decision, not the schema's).
    employment_status: Mapped[str] = mapped_column(String(10), default="active")
    # Stored, set by people, NOT derived from the I-9/W-4 dates — the real
    # definition of "complete" grows (E5 deposit accounts, documents later)
    # and a derived flag would silently flip when it does. False blocks
    # pay-run inclusion with a blocker naming the employee.
    payroll_data_complete: Mapped[bool] = mapped_column(Boolean, default=False)
    hire_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    termination_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    manager_employee_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # PII placeholder — encrypted at rest, Payroll-Admin-gated. Pillar C adds
    # real SSN/bank fields using this same EncryptedString pattern.
    compensation_note: Mapped[str | None] = mapped_column(EncryptedString(), nullable=True)
    # GM-maintained scheduling aid ("can't work Tuesdays"). Operational, not
    # PII; scheduler-editable; shown in the builder. Never money, never medical.
    availability_note: Mapped[str | None] = mapped_column(String(300), nullable=True)
    # Phase 0B: hashed 4-6 digit kiosk PIN (PBKDF2-SHA256), biometric opt-out,
    # and employee preferred BCP-47 locale.
    kiosk_pin_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    biometric_opt_out: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    preferred_locale: Mapped[str | None] = mapped_column(String(16), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class EmployeeAssignment(OrgScoped, Base):
    """One employee's effective-dated binding to a (property, department, position).

    An employee may hold several concurrently — at the pilot, 21 of 28 active
    staff work at both hotels and three hold two DIFFERENT jobs (front desk +
    night audit, housekeeping + laundry, breakfast + housekeeping). The
    superseded `Employee.property_id`/`department_id`/`position_id` were single
    FKs, so every hour those people worked was attributed to whichever one
    property their employee row happened to name.

    Exactly one concurrent assignment carries `is_primary`. That property's PAY
    RUN issues the employee's single paycheck — the population predicate keys on
    it precisely so one timecard cannot be picked up by two property pay runs
    and paid twice. Cost is a separate concern: it is allocated to EVERY property
    the person actually worked at, in proportion to hours recorded there. One
    paycheck, two P&Ls.

    Dating is [effective_from, effective_to) — inclusive start, EXCLUSIVE end.
    Resolve it through `usali.assignments`, never with ad-hoc date comparisons at
    call sites.

    NOTE: this does NOT replace `RoleAssignment`. That is the RBAC scope record
    keyed on a Keycloak subject; this is the employment record keyed on an
    employee. A housekeeper has an assignment and no role assignment.
    """

    __tablename__ = "employee_assignment"
    __table_args__ = (
        UniqueConstraint("employee_id", "property_id", "effective_from"),
        # Composite-FK target for assignment_rate: a rate prices a placement.
        UniqueConstraint("org_id", "assignment_id", name="uq_employee_assignment_org"),
        # All composite (l1a0orgid): the employment record decides which
        # property's run pays and what FLSA class prices the hours — every
        # reference must stay inside the org.
        ForeignKeyConstraint(
            ["org_id", "employee_id"],
            ["employee.org_id", "employee.employee_id"],
            name="fk_employee_assignment_employee_org",
        ),
        ForeignKeyConstraint(
            ["org_id", "property_id"],
            ["property.org_id", "property.property_id"],
            name="fk_employee_assignment_property_org",
        ),
        ForeignKeyConstraint(
            ["org_id", "department_id"],
            ["department.org_id", "department.department_id"],
            name="fk_employee_assignment_department_org",
        ),
        ForeignKeyConstraint(
            ["org_id", "position_id"],
            ["position.org_id", "position.position_id"],
            name="fk_employee_assignment_position_org",
        ),
    )

    assignment_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    employee_id: Mapped[int] = mapped_column(Integer)
    property_id: Mapped[str] = mapped_column(String(50))
    department_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    position_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The paycheck-issuing assignment. Exactly one per employee per date range.
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(20))  # "active" | "inactive"
    effective_from: Mapped[date] = mapped_column(Date)
    effective_to: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class RoleAssignment(OrgScoped, Base):
    """The DB source of truth for a subject's role + scope — since L4
    (Pillar L decision 4) THE role authority for every org-gated surface:
    realm token roles are realm-global and gate only the coarse
    operator/employee door, while these rows, read under the ACTIVE org's
    RLS, decide what the caller may actually do there. Scope nesting:
    `property_id` NULL = ORG-WIDE grant (l4a0orggrant), `department_id`
    NULL = property-wide (e.g. GM). The unique is NULLS NOT DISTINCT —
    one grant, one row: revocation is a row delete, and a duplicate
    grant would survive its own revocation."""

    __tablename__ = "role_assignment"
    __table_args__ = (
        UniqueConstraint(
            "org_id", "keycloak_subject", "role", "property_id",
            "department_id", name="uq_role_assignment_grant",
            postgresql_nulls_not_distinct=True,
        ),
        # Composite (l1a0orgid): a grant scoped to another org's property or
        # department would be RBAC authority across the wall — decision 4
        # makes these grants THE role authority, so the schema refuses.
        ForeignKeyConstraint(
            ["org_id", "property_id"],
            ["property.org_id", "property.property_id"],
            name="fk_role_assignment_property_org",
        ),
        ForeignKeyConstraint(
            ["org_id", "department_id"],
            ["department.org_id", "department.department_id"],
            name="fk_role_assignment_department_org",
        ),
    )

    assignment_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    keycloak_subject: Mapped[str] = mapped_column(String(64))
    role: Mapped[str] = mapped_column(String(30))
    # NULL = org-wide grant. The L1 composite FK onto property is MATCH
    # SIMPLE, so a NULL property reference is simply not checked — the
    # wanted semantics: an org-wide grant names no property. org_id stays
    # enforced by the mixin's FK onto organization.
    property_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    department_id: Mapped[int | None] = mapped_column(Integer, nullable=True)


class AuditEvent(OrgScoped, Base):
    """Who did what to which workforce/PII record, when. Written on every PII
    read (Payroll-Admin compensation gate) — the HIPAA-grade access trail."""

    __tablename__ = "audit_event"

    event_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    actor_subject: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(50))
    resource_type: Mapped[str] = mapped_column(String(50))
    resource_id: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class KioskDevice(OrgScoped, Base):
    """An enrolled time-clock iPad. The device token is a BEARER credential —
    stored hashed (SHA-256 of a high-entropy random token), surfaced in plaintext
    exactly once at enrollment, property-scoped, and revocable."""

    __tablename__ = "kiosk_device"
    # Composite-FK target (punch): hour attribution flows through the device.
    __table_args__ = (
        UniqueConstraint("org_id", "device_id", name="uq_kiosk_device_org"),
    )

    device_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(ForeignKey("property.property_id"))
    name: Mapped[str] = mapped_column(String(100))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    enrolled_by: Mapped[str] = mapped_column(String(64))  # actor keycloak subject
    enrolled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    last_seen_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class Punch(OrgScoped, Base):
    """One immutable clock event. Corrections are NEVER edits — B2 adds
    `timecard_adjustment` rows (and `punch.timecard_id`) for that. `photo_key`
    points into the PhotoStore; the image itself never lives in the DB."""

    __tablename__ = "punch"
    # Mirrored in f1a0face; drift between model and migration is the known
    # blind spot, mirrored anyway (the e3a0class posture).
    __table_args__ = (
        CheckConstraint(
            "match_state IN ('verified', 'unverified', 'no_template')",
            name="ck_punch_match_state",
        ),
        CheckConstraint(
            "match_state IS DISTINCT FROM 'verified' OR match_score IS NOT NULL",
            name="ck_punch_verified_has_score",
        ),
        CheckConstraint(
            "match_score IS NULL OR match_state IS NOT NULL",
            name="ck_punch_score_has_state",
        ),
        CheckConstraint(
            "match_score IS NULL OR (match_score >= 0 AND match_score <= 1)",
            name="ck_punch_score_range",
        ),
        # The timecard chain is composite end to end (l1a0orgid): a punch is
        # worked hours becoming money, and its device decides which
        # property's P&L carries them.
        ForeignKeyConstraint(
            ["org_id", "employee_id"],
            ["employee.org_id", "employee.employee_id"],
            name="fk_punch_employee_org",
        ),
        ForeignKeyConstraint(
            ["org_id", "kiosk_device_id"],
            ["kiosk_device.org_id", "kiosk_device.device_id"],
            name="fk_punch_kiosk_device_org",
        ),
        ForeignKeyConstraint(
            ["org_id", "timecard_id"],
            ["timecard.org_id", "timecard.timecard_id"],
            name="fk_punch_timecard_org",
        ),
    )

    punch_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    employee_id: Mapped[int] = mapped_column(Integer)
    kiosk_device_id: Mapped[int] = mapped_column(Integer)
    # "clock_in" | "lunch_start" | "lunch_end" | "clock_out"
    punch_type: Mapped[str] = mapped_column(String(20))
    punched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    business_date: Mapped[date] = mapped_column(Date)
    photo_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # Set at assembly (B2). NULL until the punch is rolled into a timecard.
    timecard_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # F1: what identification concluded, gating APPROVAL, never recording
    # (wage rule). NULL = recorded before/without matching — deliberately
    # distinct from 'no_template' (matching ran, found nobody enrolled).
    # 'verified' requires a score AND cleared the top1-top2 margin; a close
    # second-best is 'unverified', never a guess.
    match_state: Mapped[str | None] = mapped_column(String(12), nullable=True)
    match_score: Mapped[float | None] = mapped_column(
        Numeric(4, 3, asdecimal=False), nullable=True
    )


class EmployeeFaceTemplate(OrgScoped, Base):
    """One employee's face embedding for kiosk identification (F1).

    Encrypted at rest with `field_encryption_key` — server-readable, because
    matching needs the vector in memory, deliberately NOT HPKE-sealed like
    payroll PII. One row per employee: re-enrollment REPLACES; termination
    DELETES (retention posture: separation + <=30 days). Nothing FKs to this
    table, so deletion never cascades into punches or timecards.

    `notice_version`/`notified_on` record which notice-at-collection document
    the employee was shown, and when — the CA compliance artifact IS this
    data model (plan decision 7). They are a pair: half a fact is refused.
    """

    __tablename__ = "employee_face_template"
    __table_args__ = (
        UniqueConstraint("employee_id"),
        CheckConstraint(
            "(notice_version IS NULL) = (notified_on IS NULL)",
            name="ck_face_template_notice_pair",
        ),
        # Composite (l1a0orgid): biometric PII must anchor inside the org.
        ForeignKeyConstraint(
            ["org_id", "employee_id"],
            ["employee.org_id", "employee.employee_id"],
            name="fk_employee_face_template_employee_org",
        ),
    )

    template_id: Mapped[int] = mapped_column(
        Integer, primary_key=True, autoincrement=True
    )
    employee_id: Mapped[int] = mapped_column(Integer)
    embedding: Mapped[bytes] = mapped_column(EncryptedBytes())
    # Which model produced the vector. Embeddings from different models are
    # not comparable — identification (F2) must refuse a template whose
    # version differs from the loaded model's rather than score garbage.
    model_version: Mapped[str] = mapped_column(String(50))
    notice_version: Mapped[str | None] = mapped_column(String(50), nullable=True)
    notified_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    written_release_signed_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_by: Mapped[str] = mapped_column(String(64))  # actor keycloak subject
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Timecard(OrgScoped, Base):
    """One employee's biweekly card. `open` until a GM approves it; approval
    LOCKS it (no further adjustments) and starts the photo retention clock.

    There is no `submitted` state: employees have no login, so no actor could
    ever submit. See the B2 plan's deviation note."""

    __tablename__ = "timecard"
    __table_args__ = (
        UniqueConstraint("employee_id", "period_start"),
        # Composite-FK anchor of the timecard chain (l1a0orgid).
        UniqueConstraint("org_id", "timecard_id", name="uq_timecard_org"),
        ForeignKeyConstraint(
            ["org_id", "employee_id"],
            ["employee.org_id", "employee.employee_id"],
            name="fk_timecard_employee_org",
        ),
    )

    timecard_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    employee_id: Mapped[int] = mapped_column(Integer)
    period_start: Mapped[date] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(20), default="open")  # "open" | "approved"
    approved_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    photos_purged_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class TimecardAdjustment(OrgScoped, Base):
    """A manager correction. Punches are IMMUTABLE — a correction is an ADDITIVE
    synthetic event merged into the timeline, never an edit. Every adjustment is
    also written to `audit_event`."""

    __tablename__ = "timecard_adjustment"
    # Composite (l1a0orgid): an adjustment is corrected minutes (money)
    # merged into a card and attributed to a property P&L.
    __table_args__ = (
        ForeignKeyConstraint(
            ["org_id", "timecard_id"],
            ["timecard.org_id", "timecard.timecard_id"],
            name="fk_timecard_adjustment_timecard_org",
        ),
        ForeignKeyConstraint(
            ["org_id", "property_id"],
            ["property.org_id", "property.property_id"],
            name="fk_timecard_adjustment_property_org",
        ),
    )

    adjustment_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    timecard_id: Mapped[int] = mapped_column(Integer)
    punch_type: Mapped[str] = mapped_column(String(20))
    adjusted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    business_date: Mapped[date] = mapped_column(Date)
    reason: Mapped[str] = mapped_column(String(300))
    actor_subject: Mapped[str] = mapped_column(String(64))
    # WHERE the corrected work happened. A punch carries this implicitly through
    # its kiosk device; an adjustment has no device, so without this column a
    # correction's minutes cannot be attributed to a property — and for an
    # employee working two hotels that means guessing which P&L carries the cost.
    #
    # NULLABLE only for rows written before E1. Those are attributed
    # proportionally to the same day's device-derived split (see
    # usali.attribution). New adjustments should always set it.
    property_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class UsaliLaborFact(OrgScoped, Base):
    """Estimated labor cost + hours promoted from an APPROVED timecard.

    Deliberately has NO stage_id / ingest_batch_id: labor has no PMS file or
    stage row — its provenance is the `timecard_id`. (Every PMS-sourced fact
    requires a NOT-NULL unique stage FK; labor cannot satisfy that, which is
    exactly why it is a separate table unioned at the reporting layer rather
    than a row in usali_financial_fact.) `UsaliSegmentFact` is the precedent for
    natural-key uniqueness in place of a stage FK.

    The row is a DEPARTMENT-LEVEL aggregate. Individual pay rates are read
    server-side during promote and never stored here — only summed cost. `est_cost`
    is an ESTIMATE (meal-break premiums are not priced; Pillar C supersedes it)."""

    __tablename__ = "usali_labor_fact"
    __table_args__ = (
        # One row per (timecard, day, department) — a re-promote replaces rather
        # than double-counts.
        UniqueConstraint("property_id", "business_date", "department_id", "timecard_id"),
        # Composite (l1a0orgid): promoted wage cost — its lineage card and
        # its attribution axis both stay inside the org.
        ForeignKeyConstraint(
            ["org_id", "department_id"],
            ["department.org_id", "department.department_id"],
            name="fk_usali_labor_fact_department_org",
        ),
        ForeignKeyConstraint(
            ["org_id", "timecard_id"],
            ["timecard.org_id", "timecard.timecard_id"],
            name="fk_usali_labor_fact_timecard_org",
        ),
    )

    labor_fact_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(String(50))
    business_date: Mapped[date] = mapped_column(Date)
    department_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    hours: Mapped[float] = mapped_column(Numeric(10, 2))       # total worked (reg+ot+dt)
    ot_hours: Mapped[float] = mapped_column(Numeric(10, 2))    # premium hours (ot+dt)
    est_cost: Mapped[float] = mapped_column(Numeric(15, 4))    # ESTIMATE
    timecard_id: Mapped[int] = mapped_column(Integer)
    promoted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


TAX_ID_TYPES: tuple[str, ...] = (
    "us_ssn",
    "uk_nino",
    "ca_sin",
    "au_tfn",
    "nz_ird",
    "de_steuer_id",
    "in_pan",
    "ae_emirates_id",
)

DEPOSIT_RAIL_SCHEMES: tuple[str, ...] = (
    "us_ach",
    "uk_bacs",
    "sepa_iban",
    "ca_eft",
    "au_becs",
    "nz_bank",
    "in_neft",
    "ae_iban",
)


class EmployeePayrollProfile(OrgScoped, Base):
    """Client-side-sealed PII, isolated from the hot `employee` row so the ePHI
    is separately gated/audited/rotated. Every *_sealed column stores an opaque
    HPKE envelope (see usali.pii_crypto) the server CANNOT read. No plaintext
    columns; account_type is non-sensitive."""

    __tablename__ = "employee_payroll_profile"
    __table_args__ = (
        UniqueConstraint("employee_id"),
        CheckConstraint(
            "tax_id_type IN ('us_ssn', 'uk_nino', 'ca_sin', 'au_tfn', "
            "'nz_ird', 'de_steuer_id', 'in_pan', 'ae_emirates_id')",
            name="ck_employee_payroll_profile_tax_id_type",
        ),
        # Composite (l1a0orgid): sealed identity PII anchors inside the org.
        ForeignKeyConstraint(
            ["org_id", "employee_id"],
            ["employee.org_id", "employee.employee_id"],
            name="fk_employee_payroll_profile_employee_org",
        ),
    )

    profile_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    employee_id: Mapped[int] = mapped_column(Integer)
    ssn_sealed: Mapped[str | None] = mapped_column(Text, nullable=True)
    tax_id_type: Mapped[str] = mapped_column(
        String(16), default="us_ssn", server_default="us_ssn"
    )
    # bank_account_sealed / bank_routing_sealed / account_type DROPPED in E5
    # (e5b0dropbank): the deposit destination is a CHAIN on `deposit_account`.
    # Identity PII (ssn, tax elections) stays here.
    tax_elections_sealed: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class DepositAccount(OrgScoped, Base):
    """One sealed deposit destination in an employee's allocation chain (E5).

    Replaces the singular `bank_account_sealed`/`bank_routing_sealed` that
    lived on `employee_payroll_profile`. The chain routes NET pay: non-final
    accounts carve off a fixed `amount` (dollars) or `percent` (of what the
    amounts leave behind), and EXACTLY ONE `remainder` account — always the
    last ordinal — receives everything left. That shape is enforced three
    times on purpose (schema constraints below, `allocation_violation()` at
    the API door and at preflight): money that sums to 99% is silently lost
    and 101% is a provider rejection, so an illegal chain must be
    unrepresentable, not merely unlikely.

    Sealing: `sealed_account`/`sealed_routing` are opaque HPKE envelopes the
    server CANNOT read (C1). New envelopes bind their slot with aad
    `{employee_id}:deposit:{ordinal}:{account|routing}`, so two accounts'
    ciphertexts are not interchangeable. Backfilled rows carry the OLD
    envelopes verbatim — the migration can never re-seal — and are marked
    `legacy_sealed`, telling the open path to derive the legacy aad
    (`{employee_id}:bank_account` / `{employee_id}:bank_routing`). The aad is
    never stored: it derives from row identity, which is what makes it a
    binding. Flipping `legacy_sealed` on any other row only makes the open
    FAIL (HPKE auth), which refuses the run rather than paying wrongly.
    """

    __tablename__ = "deposit_account"
    __table_args__ = (
        UniqueConstraint("employee_id", "ordinal"),
        # remainder ⟺ no value, the E3 CHECK pattern. Mirrored in e5a0deposit.
        CheckConstraint(
            "(allocation_type = 'remainder') = (allocation_value IS NULL)",
            name="ck_deposit_remainder_iff_valueless",
        ),
        CheckConstraint(
            "rail_scheme IN ('us_ach', 'uk_bacs', 'sepa_iban', 'ca_eft', "
            "'au_becs', 'nz_bank', 'in_neft', 'ae_iban')",
            name="ck_deposit_account_rail_scheme",
        ),
        Index(
            "uq_one_remainder_per_employee",
            "employee_id",
            unique=True,
            postgresql_where=text("allocation_type = 'remainder'"),
        ),
        # Composite (l1a0orgid): a deposit chain is where net pay GOES —
        # attached across the wall it routes another org's money.
        ForeignKeyConstraint(
            ["org_id", "employee_id"],
            ["employee.org_id", "employee.employee_id"],
            name="fk_deposit_account_employee_org",
        ),
    )

    deposit_account_id: Mapped[int] = mapped_column(
        Integer, primary_key=True, autoincrement=True
    )
    employee_id: Mapped[int] = mapped_column(Integer)
    ordinal: Mapped[int] = mapped_column(Integer)  # 1..N, deposit priority
    allocation_type: Mapped[str] = mapped_column(String(10))  # amount|percent|remainder
    allocation_value: Mapped[Decimal | None] = mapped_column(
        Numeric(10, 2), nullable=True
    )
    rail_scheme: Mapped[str] = mapped_column(
        String(16), default="us_ach", server_default="us_ach"
    )
    # checking | savings | NULL (unknown). NULL exists ONLY on backfilled
    # rows whose pre-E5 profile never stated a type, or non-us_ach rails —
    # the E5 review's finding: COALESCE'ing to 'checking' invented an affirmative
    # claim the employee never made, on the column that tells the provider which
    # account class to route an ACH to. Unknown stays unknown; preflight names it,
    # and the API requires a real type on every new us_ach write.
    account_type: Mapped[str | None] = mapped_column(String(10), nullable=True)
    sealed_account: Mapped[str] = mapped_column(Text, default="")
    sealed_routing: Mapped[str] = mapped_column(Text, default="")
    sealed_payload: Mapped[str | None] = mapped_column(Text, nullable=True)
    legacy_sealed: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class SickLeaveLedger(OrgScoped, Base):
    """One append-only sick-leave fact (E4). Balance, caps, and cost are all
    DERIVED from this table — never stored — so a re-promote or late approval
    reproduces the same answers from the same facts and no scalar goes stale.

    `accrual` rows (positive) are written by timecard promotion, idempotently
    keyed on `timecard_id`, UNCAPPED in `hours`: the accrual cap applies at
    read time by `sick_leave.balance_on`'s fold. Each POSITIVE entry records
    `cap_hours` — the accrual cap in force WHEN IT HAPPENED, derived from the
    facts as of its own date — and the fold clamps at each day's recorded
    cap. Recording the cap as a fact is what makes the fold non-retroactive:
    the E4 review proved that clamping history at TODAY'S cap extinguishes
    lawfully banked hours whenever an employee's day length decays (an
    unlawful denial), and that today's-D folds silently restate a quiet
    quarter's balance. NULL cap_hours = no clamp (no day-length data, or a
    jurisdiction with no mandate) — employee-favorable, lawful.

    `usage` rows (negative), `usage_void` rows (positive — they reverse a
    mistaken usage AND restore the calendar-year cap headroom the mistake
    consumed, which a plain adjustment cannot do), and `adjustment` rows
    (either sign; also the audited human path for OPENING balances — the
    incumbent's numbers are not trustworthy enough to backfill, see
    docs/reference/ca-sick-leave.md) come through the payroll-gated API.
    `note` is context for adjustments and is NEVER money, never PII.
    """

    __tablename__ = "sick_leave_ledger"
    __table_args__ = (
        # The sign IS the semantics; a positive usage row would silently
        # grant hours. Mirrored in e4a0sick.
        CheckConstraint(
            "(entry_type = 'accrual' AND hours > 0) OR "
            "(entry_type = 'usage' AND hours < 0) OR "
            "(entry_type = 'usage_void' AND hours > 0) OR "
            "(entry_type = 'adjustment' AND hours <> 0)",
            name="ck_sick_ledger_sign_matches_type",
        ),
        # A client retry must not silently double-book sick hours (the punch
        # debounce, applied to this surface): an identical usage for one
        # employee-day is refused; a genuine second same-day absence of the
        # same length is recorded via a differing figure or an adjustment.
        Index(
            "uq_sick_usage_dedup",
            "employee_id", "effective_on", "hours",
            unique=True,
            postgresql_where=text("entry_type = 'usage'"),
        ),
        # Composite (l1a0orgid): statutory paid-leave hours are money.
        ForeignKeyConstraint(
            ["org_id", "employee_id"],
            ["employee.org_id", "employee.employee_id"],
            name="fk_sick_leave_ledger_employee_org",
        ),
        ForeignKeyConstraint(
            ["org_id", "timecard_id"],
            ["timecard.org_id", "timecard.timecard_id"],
            name="fk_sick_leave_ledger_timecard_org",
        ),
    )

    entry_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    employee_id: Mapped[int] = mapped_column(Integer)
    # accrual | usage | usage_void | adjustment
    entry_type: Mapped[str] = mapped_column(String(10))
    hours: Mapped[Decimal] = mapped_column(Numeric(6, 2))
    # The accrual cap in force when this POSITIVE entry happened (see class
    # docstring). NULL on negative entries and where no data/mandate governs.
    cap_hours: Mapped[Decimal | None] = mapped_column(Numeric(6, 2), nullable=True)
    effective_on: Mapped[date] = mapped_column(Date)
    timecard_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    note: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class PaySchedule(OrgScoped, Base):
    """A property's pay schedule. `anchor` is display/config metadata
    constrained (at the API) to the platform payroll grid — all period math
    runs on settings.payroll_period_anchor; per-property grids are future work."""

    __tablename__ = "pay_schedule"
    __table_args__ = (
        UniqueConstraint("property_id"),
        # Composite (l8a0tenancyfix / L8-F2): the one-per-property unique is
        # GLOBAL on property_id, so a single-column FK let an org-2 session
        # SQUAT org 1's pay_schedule slot (the FK is checked with owner
        # privileges, bypassing RLS) — a cross-tenant denial of service on a
        # row RLS makes the victim unable to even see. The composite FK makes
        # the cross-org reference structurally impossible, the same wall the
        # money/PII chain uses.
        ForeignKeyConstraint(
            ["org_id", "property_id"],
            ["property.org_id", "property.property_id"],
            name="fk_pay_schedule_property_org",
        ),
    )

    pay_schedule_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(String(50))
    frequency: Mapped[str] = mapped_column(String(20), default="biweekly")
    anchor: Mapped[date] = mapped_column(Date)
    check_date_offset_days: Mapped[int] = mapped_column(Integer, default=5)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RoomInventory(OrgScoped, Base):
    """A property's sellable-room count, EFFECTIVE-DATED. The count in force
    for a date D is the row with the greatest `effective_date <= D`; to change
    the count you INSERT a new row, so a renovation never rewrites history
    (issue #8). One count per property per effective date; a re-POST for the
    same date is a correction (upsert)."""

    __tablename__ = "room_inventory"
    __table_args__ = (
        UniqueConstraint("property_id", "effective_date", name="uq_room_inventory_prop_date"),
        CheckConstraint("total_rooms > 0", name="ck_room_inventory_total_positive"),
        ForeignKeyConstraint(
            ["org_id", "property_id"], ["property.org_id", "property.property_id"],
            name="fk_room_inventory_property_org",
        ),
    )

    inventory_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(String(50))
    effective_date: Mapped[date] = mapped_column(Date)
    total_rooms: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class OutOfOrderRoom(OrgScoped, Base):
    """A block of rooms out of order / out of service for a date range, with a
    reason (issue #8). Blocks may overlap the query window partially and may
    overlap each other; room-nights sum across blocks."""

    __tablename__ = "out_of_order_room"
    __table_args__ = (
        CheckConstraint("end_date >= start_date", name="ck_ooo_range"),
        CheckConstraint("room_count > 0", name="ck_ooo_count_positive"),
        # Literal mirror of OOO_REASON_CODES (kept in sync by test).
        CheckConstraint(
            "reason_code IN ('maintenance', 'renovation', 'damage', 'deep_clean', "
            "'other', 'do_not_rent', 'owner_occupied')",
            name="ck_ooo_reason_code",
        ),
        ForeignKeyConstraint(
            ["org_id", "property_id"], ["property.org_id", "property.property_id"],
            name="fk_ooo_property_org",
        ),
    )

    ooo_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(String(50))
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)
    room_count: Mapped[int] = mapped_column(Integer)
    reason_code: Mapped[str] = mapped_column(String(20))
    note: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class FiscalCalendar(OrgScoped, Base):
    """A property's fiscal calendar (issue #8). One row per property (the
    PaySchedule precedent). `calendar_month` runs the twelve calendar months
    from `fiscal_year_start_month`; `445` runs 4/4/5-week periods anchored on
    the first `week_start_weekday` on/after the 1st of the start month. The two
    are a pair: `week_start_weekday` is present iff the type is `445`."""

    __tablename__ = "fiscal_calendar"
    __table_args__ = (
        CheckConstraint(
            "calendar_type IN ('calendar_month', '445')", name="ck_fiscal_type"
        ),
        CheckConstraint(
            "fiscal_year_start_month BETWEEN 1 AND 12", name="ck_fiscal_start_month"
        ),
        CheckConstraint(
            "week_start_weekday IS NULL OR week_start_weekday BETWEEN 0 AND 6",
            name="ck_fiscal_weekday_range",
        ),
        # Paired: 445 <=> a weekday is set (the biometric notice-pair idiom).
        CheckConstraint(
            "(calendar_type = '445') = (week_start_weekday IS NOT NULL)",
            name="ck_fiscal_weekday_pair",
        ),
        ForeignKeyConstraint(
            ["org_id", "property_id"], ["property.org_id", "property.property_id"],
            name="fk_fiscal_calendar_property_org",
        ),
    )

    property_id: Mapped[str] = mapped_column(String(50), primary_key=True)
    calendar_type: Mapped[str] = mapped_column(String(20))
    fiscal_year_start_month: Mapped[int] = mapped_column(Integer)
    week_start_weekday: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class NightAuditState(OrgScoped, Base):
    """The property's EXPLICIT current business date (night-audit flow). One row
    per property (the FiscalCalendar precedent), created lazily on first read
    and initialized from the property's own data (max fact date + 1). The ROLL
    action advances it by one day, gated on the night's required reports having
    landed, the ledger checks passing, and the property-local roll window
    (00:00–05:00 for now — becomes onboarding config later)."""

    __tablename__ = "night_audit_state"
    __table_args__ = (
        ForeignKeyConstraint(
            ["org_id", "property_id"], ["property.org_id", "property.property_id"],
            name="fk_night_audit_state_property_org",
        ),
    )

    property_id: Mapped[str] = mapped_column(String(50), primary_key=True)
    current_business_date: Mapped[date] = mapped_column(Date)
    last_rolled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class NightAuditAdjustment(OrgScoped, Base):
    """One night-audit balance correction: the auditor edited a stored ledger
    close directly (the roll-forward hole a re-upload cannot fix, since the PMS
    export is what it is). The stage row keeps the PMS-said value; this row
    keeps old -> new + the mandatory reason, so the edit stays attributable."""

    __tablename__ = "night_audit_adjustment"
    __table_args__ = (
        ForeignKeyConstraint(
            ["org_id", "property_id"], ["property.org_id", "property.property_id"],
            name="fk_night_audit_adjustment_property_org",
        ),
    )

    adjustment_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(String(50))
    business_date: Mapped[date] = mapped_column(Date)
    ledger_code: Mapped[str] = mapped_column(String(50))
    old_amount: Mapped[float] = mapped_column(Numeric(15, 4))
    new_amount: Mapped[float] = mapped_column(Numeric(15, 4))
    reason: Mapped[str] = mapped_column(String(300))
    actor_subject: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class PropertyStatConfig(OrgScoped, Base):
    """Per-property performance-metric settings (issue #9). One row per property
    (the FiscalCalendar precedent). `adr_room_basis` decides whether comp and
    house-use rooms are netted out of ADR's rooms-sold denominator:
    `as_reported` uses ROOMS_OCCUPIED as the PMS reports it; `exclude_comp_house`
    subtracts segment COMPLIMENTARY/HOUSE_USE rooms (refusing loudly if the
    segment data is absent)."""

    __tablename__ = "property_stat_config"
    __table_args__ = (
        CheckConstraint(
            "adr_room_basis IN ('as_reported', 'exclude_comp_house')",
            name="ck_stat_config_adr_basis",
        ),
        ForeignKeyConstraint(
            ["org_id", "property_id"], ["property.org_id", "property.property_id"],
            name="fk_property_stat_config_property_org",
        ),
    )

    property_id: Mapped[str] = mapped_column(String(50), primary_key=True)
    adr_room_basis: Mapped[str] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class IngestionCoverage(OrgScoped, Base):
    """Which source report types landed for a property on a business date
    (issue #9). One row per (property, business_date, report_type). A metric is
    'complete' for a day when the required report types are present; trend bases
    exclude data-incomplete days. Also the visibility surface for the #26 expense
    ingestion as it comes online (a new report_type appears here)."""

    __tablename__ = "ingestion_coverage"
    __table_args__ = (
        UniqueConstraint("property_id", "business_date", "report_type",
                         name="uq_ingestion_coverage_prop_date_report"),
        ForeignKeyConstraint(
            ["org_id", "property_id"], ["property.org_id", "property.property_id"],
            name="fk_ingestion_coverage_property_org"),
    )

    coverage_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(String(50))
    business_date: Mapped[date] = mapped_column(Date)
    report_type: Mapped[str] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class ProviderEmployeeRef(OrgScoped, Base):
    """The provider-side id for an employee, per provider — so switching
    providers re-syncs rather than clobbering the old mapping."""

    __tablename__ = "provider_employee_ref"
    __table_args__ = (
        UniqueConstraint("employee_id", "provider"),
        # Composite (l1a0orgid): the sync path ships PII payloads keyed on
        # this mapping — it must not span orgs.
        ForeignKeyConstraint(
            ["org_id", "employee_id"],
            ["employee.org_id", "employee.employee_id"],
            name="fk_provider_employee_ref_employee_org",
        ),
    )

    ref_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    employee_id: Mapped[int] = mapped_column(Integer)
    provider: Mapped[str] = mapped_column(String(20))  # "gusto" | "adp"
    provider_employee_id: Mapped[str] = mapped_column(String(100))
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # H2 (decision 8): SHA-256 hex over exactly the fields the sync payload
    # ships (ciphertext, never opened). Staleness = stored != current (H7);
    # NULL — every pre-H ref — reads STALE, so one re-send self-heals it.
    # `synced_at` becomes display-only once H7 lands.
    payload_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)


class PayRun(OrgScoped, Base):
    """One pay run per property + period. status: draft -> submitted ->
    processed | failed. A failed run may be replaced by re-POSTing the period."""

    __tablename__ = "pay_run"
    __table_args__ = (
        UniqueConstraint("property_id", "period_start"),
        # Composite-FK anchor of the pay surfaces (l1a0orgid).
        UniqueConstraint("org_id", "pay_run_id", name="uq_pay_run_org"),
    )

    pay_run_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(ForeignKey("property.property_id"))
    period_start: Mapped[date] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date)
    check_date: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(20), default="draft")
    provider: Mapped[str] = mapped_column(String(20))
    provider_run_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_by: Mapped[str] = mapped_column(String(64))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(String(300), nullable=True)


class PayRunLine(OrgScoped, Base):
    """Per-employee actual gross-to-net returned by the provider. Money fields
    are ENCRYPTED at rest via the compute-on symmetric regime (like
    `AssignmentRate.amount`) —
    the server aggregates them into department facts; C3's Payroll-Admin detail
    endpoint reads them. NOT HPKE-sealed: the server must compute on them."""

    __tablename__ = "pay_run_line"
    __table_args__ = (
        UniqueConstraint("pay_run_id", "employee_id"),
        # A negative would let a void REDUCE what a run claims it paid,
        # flipping the H6 comparison direction.
        CheckConstraint("sick_hours >= 0",
                        name="ck_pay_run_line_sick_hours_nonneg"),
        # All composite (l1a0orgid): the named FK-bypass case — a line
        # referencing another org's employee pays that person from this
        # org's run; referencing another org's run injects money into it.
        ForeignKeyConstraint(
            ["org_id", "pay_run_id"],
            ["pay_run.org_id", "pay_run.pay_run_id"],
            name="fk_pay_run_line_pay_run_org",
        ),
        ForeignKeyConstraint(
            ["org_id", "employee_id"],
            ["employee.org_id", "employee.employee_id"],
            name="fk_pay_run_line_employee_org",
        ),
        ForeignKeyConstraint(
            ["org_id", "department_id"],
            ["department.org_id", "department.department_id"],
            name="fk_pay_run_line_department_org",
        ),
    )

    line_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    pay_run_id: Mapped[int] = mapped_column(Integer)
    employee_id: Mapped[int] = mapped_column(Integer)
    # Department SNAPSHOT taken at fetch time — the same live
    # Employee.department_id the department aggregation read at that moment,
    # frozen so reporting-side employee counts and the aggregated money share
    # ONE attribution (a later transfer must not re-key this line). NULL only
    # on legacy pre-C3 rows fetched before the column existed.
    department_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    hours: Mapped[float] = mapped_column(Numeric(10, 2))
    # H2 (decision 5): the statutory sick hours THIS run paid, frozen at
    # execute time — a stored fact, so the §246(n) guard (H6) and the
    # apportionment split (H5) never re-derive from a ledger that kept
    # moving after submission. 0 on every pre-H line (they recorded no
    # sick) and on any insert that omits it; a negative is CHECK-refused.
    sick_hours: Mapped[float] = mapped_column(
        Numeric(10, 2), nullable=False, server_default=text("0")
    )
    gross: Mapped[str] = mapped_column(EncryptedString())          # decimal string
    employee_taxes: Mapped[str] = mapped_column(EncryptedString())
    employer_taxes: Mapped[str] = mapped_column(EncryptedString())
    net: Mapped[str] = mapped_column(EncryptedString())


class AssignmentRate(OrgScoped, Base):
    """One rate, for one PLACEMENT, for one date range.

    Rates belong to an assignment, not to a person: the same employee can earn
    one rate at the front desk and another in laundry, and both change over
    time. `Employee.pay_rate` was a single scalar with no dating, so a raise
    entered today silently re-costed already-worked hours — an April period
    costing $160 became $240 because a raise dated 1 August was entered, and a
    filed Schedule 14 no longer tied to what was filed.

    Dating is **[effective_from, effective_to)**, identical to
    `EmployeeAssignment`. Resolve through `usali.rates`, never with ad-hoc date
    comparisons — the same rule, and the same reason, as `usali.assignments`.

    ## Why all four types are STORED rather than derived

    `ot` and `dot` are computable today as `regular x 1.5` and `regular x 2`.
    That is a coincidence of the two jurisdictions currently encoded (FLSA and
    CA), not a property of the domain: states do change relationships this
    fundamental, and a stored rate is also how union and contract premiums are
    expressed. Deriving them would mean reopening the costing path later to add
    the modelling.

    **A stored `ot`/`dot` rate may exceed the statutory floor but never fall
    below it.** Above is lawful and is the whole point. Below is a data error,
    refused rather than silently lifted (which pays a figure no record shows) or
    silently honoured (which underpays against a rule we hold a citation for).
    Enforced in `usali.rates`.

    `amount` is `EncryptedString` because it is compensation, and it is stored
    as a decimal STRING for the same reason `Employee.pay_rate` was — the
    ciphertext is opaque to the database, so no SQL arithmetic can touch it and
    every consumer must go through the resolver.
    """

    __tablename__ = "assignment_rate"
    __table_args__ = (
        UniqueConstraint("assignment_id", "rate_type", "effective_from"),
        # Composite (l1a0orgid): a rate is compensation pricing a placement —
        # priced onto another org's placement it crosses the wall.
        ForeignKeyConstraint(
            ["org_id", "assignment_id"],
            ["employee_assignment.org_id", "employee_assignment.assignment_id"],
            name="fk_assignment_rate_assignment_org",
        ),
    )

    assignment_rate_id: Mapped[int] = mapped_column(
        Integer, primary_key=True, autoincrement=True
    )
    assignment_id: Mapped[int] = mapped_column(Integer)
    # "regular" | "ot" | "dot" | "holiday"
    rate_type: Mapped[str] = mapped_column(String(20))
    amount: Mapped[str] = mapped_column(EncryptedString())
    effective_from: Mapped[date] = mapped_column(Date)
    effective_to: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class PayRunLineProperty(OrgScoped, Base):
    """One employee's share of one pay run, PER PROPERTY. The suppression census.

    ## Why this table exists

    Since E1 a paycheck is issued by the employee's primary property but the COST
    is apportioned across every property they actually worked at. `PayRunLine`
    records the whole paycheck and has no property dimension, so it answers
    "who was paid by this run", never "whose money is in THIS property's number".

    Counting the wrong one disclosed an individual's exact pay. An employee whose
    primary is A but who worked the period at B contributes a HEADCOUNT to A and
    ZERO DOLLARS to it — so a department where one person actually worked read as
    two, escaped suppression, and published that person's gross and employer
    burden. `160.00 / 8.00h` re-derives their hourly rate. That was the sixth
    instance of the same counting bug (D1), and the first where the population
    and the money came from different tables.

    `fetch_pay_run_results` already computes this split to write the department
    aggregates; it simply threw it away. Persisting it means the census and the
    money are written from the SAME apportionment in the same transaction and
    cannot disagree — the fetch-time-snapshot principle, extended to property.

    ## Why rows and not a stored count

    A headcount column would double-count anyone appearing in two pay runs for
    one reporting window (1 + 1 = 2 falsely un-suppresses a solo department).
    Distinct `employee_id` over rows is correct by construction.

    This is a CENSUS, not a disclosure surface: nothing renders it, and `gross`
    lives here only so the gate can count the PRICED population — an employee
    whose share of this property is zero must not lift it over the floor.
    """

    __tablename__ = "pay_run_line_property"
    __table_args__ = (
        UniqueConstraint("pay_run_id", "employee_id", "property_id"),
        # All composite (l1a0orgid): the suppression census — a cross-org
        # member either discloses pay or falsely lifts the floor.
        ForeignKeyConstraint(
            ["org_id", "pay_run_id"],
            ["pay_run.org_id", "pay_run.pay_run_id"],
            name="fk_pay_run_line_property_pay_run_org",
        ),
        ForeignKeyConstraint(
            ["org_id", "employee_id"],
            ["employee.org_id", "employee.employee_id"],
            name="fk_pay_run_line_property_employee_org",
        ),
        ForeignKeyConstraint(
            ["org_id", "department_id"],
            ["department.org_id", "department.department_id"],
            name="fk_pay_run_line_property_department_org",
        ),
    )

    pay_run_line_property_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )
    pay_run_id: Mapped[int] = mapped_column(Integer)
    employee_id: Mapped[int] = mapped_column(Integer)
    property_id: Mapped[str] = mapped_column(String(50))
    department_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Decimal, not float (I1): Numeric returns Decimal at runtime, and fetch
    # now ASSIGNS Decimal money onto these rows in place — the float
    # annotation was a fiction the constructor path never exposed.
    hours: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    gross: Mapped[Decimal] = mapped_column(Numeric(15, 4))
    employer_burden: Mapped[Decimal] = mapped_column(Numeric(15, 4))


class WageSettlement(OrgScoped, Base):
    """One settlement ACT: a named worked-hours delta on a submitted run,
    paid OUTSIDE the integration and acknowledged by an authorized actor.

    The missing terminal resolution for the worked-hours guard
    (`_paid_worked_problems`): a reopened card whose re-derived hours
    exceed what the run paid blocks every later run at the property
    FOREVER unless the operator either voids the extra time (wrong — it
    was worked) or pays it off-system with no record (worse). This row IS
    the record. The server computes the delta itself (derived minus
    stored minus already-settled) and stores exactly that — the caller
    acknowledges what IS, never a figure they typed, so a settlement can
    neither overshoot nor mask a later drift.

    Several rows per (run, employee) are LEGAL by design: a post-
    settlement punch re-blocks with the residual only, and that residual
    settles as its own act. The CHECK is the semantics — a negative
    settlement would UN-PAY someone, and a zero one would record an act
    that had no effect (the F6 acknowledgment rule). `note` is bounded
    operator free text like `TimecardAdjustment.reason`: audit-surface
    only, never echoed into preflight strings."""

    __tablename__ = "wage_settlement"
    __table_args__ = (
        CheckConstraint("hours > 0", name="ck_wage_settlement_hours_positive"),
        # Composite (l1a0orgid): a settlement is a money act on a run for a
        # person — both must be this org's.
        ForeignKeyConstraint(
            ["org_id", "pay_run_id"],
            ["pay_run.org_id", "pay_run.pay_run_id"],
            name="fk_wage_settlement_pay_run_org",
        ),
        ForeignKeyConstraint(
            ["org_id", "employee_id"],
            ["employee.org_id", "employee.employee_id"],
            name="fk_wage_settlement_employee_org",
        ),
    )

    settlement_id: Mapped[int] = mapped_column(
        Integer, primary_key=True, autoincrement=True
    )
    pay_run_id: Mapped[int] = mapped_column(Integer)
    employee_id: Mapped[int] = mapped_column(Integer)
    hours: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    actor_subject: Mapped[str] = mapped_column(String(64))
    note: Mapped[str] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class CrmPullBatch(OrgScoped, Base):
    """One explicit, audited CRM pull (Pillar J, plan decisions 3 and 6).

    The batch is the as-of identity for everything the pull wrote: its
    snapshot rows point here, and the pull's AuditEvent points here
    (resource_type "crm_pull_batch" — the settlement idiom: the domain
    row carries the detail, the audit row points at it). `property_id`
    lives ONLY on the batch — a snapshot row's property is its batch's
    property, one copy, so the two can never disagree. `pulled_at` is
    record-keeping (which pull is newest), never compared against
    business clocks by any guard — demand is decision-support data.
    """

    __tablename__ = "crm_pull_batch"
    __table_args__ = (
        # A pull whose horizon ends before it starts fetched nothing and
        # means nothing — refuse at the schema, not just the endpoint.
        CheckConstraint("horizon_end >= horizon_start",
                        name="ck_crm_pull_batch_horizon"),
    )

    batch_id: Mapped[int] = mapped_column(
        Integer, primary_key=True, autoincrement=True
    )
    property_id: Mapped[str] = mapped_column(
        ForeignKey("property.property_id")
    )
    provider: Mapped[str] = mapped_column(String(30))  # delphi | tripleseat
    horizon_start: Mapped[date] = mapped_column(Date)
    horizon_end: Mapped[date] = mapped_column(Date)
    pulled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class CrmDemandSnapshot(OrgScoped, Base):
    """One stay-date's demand as ONE pull saw it — append-only, forever.

    Booking pace is inherently temporal: "Aug 15 has 140 rooms on the
    books today vs 90 a week ago" compares SNAPSHOTS, so rows are never
    updated in place and no unique wider than (batch_id, stay_date)
    exists — a re-pull is a new batch carrying the same stay dates, and
    forbidding that would destroy the only data that makes pace
    computable. Within one batch a stay-date appears once (a batch that
    says two different things about one day is corrupt).

    Figures are `int | None` mirroring `CrmDemandDay`: NULL means "this
    provider does not speak that dimension", never zero, and negatives
    refuse at the schema. `labels` is the bounded, comma-joined
    block/event display string — scheduler-surface working data (a
    wedding's label is somebody's name): never logged, never on the
    kiosk (plan decision 5).
    """

    __tablename__ = "crm_demand_snapshot"
    __table_args__ = (
        UniqueConstraint("batch_id", "stay_date"),
        CheckConstraint("rooms_on_books >= 0",
                        name="ck_crm_demand_rooms_on_books_nonneg"),
        CheckConstraint("group_rooms >= 0",
                        name="ck_crm_demand_group_rooms_nonneg"),
        CheckConstraint("event_covers >= 0",
                        name="ck_crm_demand_event_covers_nonneg"),
    )

    snapshot_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )
    batch_id: Mapped[int] = mapped_column(
        ForeignKey("crm_pull_batch.batch_id")
    )
    stay_date: Mapped[date] = mapped_column(Date)
    rooms_on_books: Mapped[int | None] = mapped_column(Integer, nullable=True)
    group_rooms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    event_covers: Mapped[int | None] = mapped_column(Integer, nullable=True)
    labels: Mapped[str] = mapped_column(String(300))


class UsaliActualLaborFact(OrgScoped, Base):
    """ACTUAL labor cost from a processed pay run, PERIOD-grain (the provider's
    truth — no fabricated daily spread), department AGGREGATES only. Lineage =
    pay_run_id; unique (pay_run_id, property_id, department_id) so a re-fetch
    replaces rather than double-counts (mirrors usali_labor_fact /
    UsaliSegmentFact — no stage FK).

    PROPERTY IS PART OF THE KEY since E1. One pay run now writes facts for every
    property the employee worked at — the paycheck comes from their primary
    property, but the cost belongs to each. Two properties share a department_id
    whenever the department snapshot is the primary assignment's, so keying on
    (pay_run_id, department_id) alone made the second row a duplicate-key
    violation and the multi-property write could not execute at all."""

    __tablename__ = "usali_actual_labor_fact"
    __table_args__ = (
        UniqueConstraint("pay_run_id", "property_id", "department_id"),
        # Composite (l1a0orgid): actual labor cost — its lineage run and its
        # attribution axis both stay inside the org.
        ForeignKeyConstraint(
            ["org_id", "pay_run_id"],
            ["pay_run.org_id", "pay_run.pay_run_id"],
            name="fk_usali_actual_labor_fact_pay_run_org",
        ),
        ForeignKeyConstraint(
            ["org_id", "department_id"],
            ["department.org_id", "department.department_id"],
            name="fk_usali_actual_labor_fact_department_org",
        ),
    )

    actual_fact_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(String(50))
    period_start: Mapped[date] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date)
    department_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    hours: Mapped[float] = mapped_column(Numeric(10, 2))
    gross: Mapped[float] = mapped_column(Numeric(15, 4))
    employer_burden: Mapped[float] = mapped_column(Numeric(15, 4))
    pay_run_id: Mapped[int] = mapped_column(Integer)
    promoted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ShiftTemplate(OrgScoped, Base):
    """A recurring shift shape (e.g. Front Desk AM 7-15). Times are PROPERTY-LOCAL
    (the property's IANA timezone); a crosses_midnight shift ends the next
    calendar day. Templates are provenance only — editing one never rewrites
    shifts already created from it."""

    __tablename__ = "shift_template"
    __table_args__ = (UniqueConstraint("property_id", "name"),)

    template_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(ForeignKey("property.property_id"))
    department_id: Mapped[int] = mapped_column(ForeignKey("department.department_id"))
    name: Mapped[str] = mapped_column(String(100))
    start_time: Mapped[time] = mapped_column(Time)
    end_time: Mapped[time] = mapped_column(Time)
    crosses_midnight: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Schedule(OrgScoped, Base):
    """One property's week. week_start is a Monday on the SAME grid as the
    payroll workweek (validated at the API), so weekly-40/7th-day projection is
    exact within the week. draft -> published; republish bumps version."""

    __tablename__ = "schedule"
    __table_args__ = (UniqueConstraint("property_id", "week_start"),)

    schedule_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(ForeignKey("property.property_id"))
    week_start: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(20), default="draft")  # draft | published
    version: Mapped[int] = mapped_column(Integer, default=0)  # bumped on each publish
    published_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Shift(OrgScoped, Base):
    """One shift on one business date. employee_id NULL = an OPEN shift —
    planned coverage nobody is assigned to yet (counts toward department hours,
    toward no one's OT, and produces no cost)."""

    __tablename__ = "shift"
    # Composite on the employee only (l1a0orgid): a placement of a PERSON.
    # The schedule/department/template FKs stay single-column — scheduling
    # config, no money or PII in the reference.
    __table_args__ = (
        ForeignKeyConstraint(
            ["org_id", "employee_id"],
            ["employee.org_id", "employee.employee_id"],
            name="fk_shift_employee_org",
        ),
    )

    shift_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    schedule_id: Mapped[int] = mapped_column(ForeignKey("schedule.schedule_id"))
    business_date: Mapped[date] = mapped_column(Date)
    department_id: Mapped[int] = mapped_column(ForeignKey("department.department_id"))
    start_time: Mapped[time] = mapped_column(Time)
    end_time: Mapped[time] = mapped_column(Time)
    crosses_midnight: Mapped[bool] = mapped_column(Boolean, default=False)
    employee_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    template_id: Mapped[int | None] = mapped_column(
        ForeignKey("shift_template.template_id"), nullable=True
    )


class LaborStandard(OrgScoped, Base):
    """How a department's target hours derive from demand. fixed_hours_per_day
    is a constant daily target; minutes_per_occupied_room multiplies the GM's
    occupancy forecast. One standard per department."""

    __tablename__ = "labor_standard"
    __table_args__ = (
        UniqueConstraint("department_id",),
        # Composite (l8a0tenancyfix / L8-F2 re-audit): the SAME squat shape as
        # pay_schedule — a GLOBAL one-per-department unique backed by a
        # single-column FK, so an org-2 session could plant a labor_standard
        # for org 1's department and permanently deny org 1 its own. The
        # composite (org_id, department_id) FK closes it. (The property FK
        # stays single-column: no unique rides property_id here, so it carries
        # only the L1-judged provenance risk, not a squat.)
        ForeignKeyConstraint(
            ["org_id", "department_id"],
            ["department.org_id", "department.department_id"],
            name="fk_labor_standard_department_org",
        ),
    )

    standard_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(ForeignKey("property.property_id"))
    department_id: Mapped[int] = mapped_column(Integer)
    basis: Mapped[str] = mapped_column(String(30))  # fixed_hours_per_day | minutes_per_occupied_room
    value: Mapped[float] = mapped_column(Numeric(10, 2))


class OccupancyForecast(OrgScoped, Base):
    """GM-entered expected occupied rooms for one property-day. The UI shows
    history HINTS beside the input (same-day-last-week, trailing average from
    our own promoted ROOMS_OCCUPIED facts) — hints inform, never dictate."""

    __tablename__ = "occupancy_forecast"
    __table_args__ = (UniqueConstraint("property_id", "business_date"),)

    forecast_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(ForeignKey("property.property_id"))
    business_date: Mapped[date] = mapped_column(Date)
    occupied_rooms: Mapped[int] = mapped_column(Integer)
    entered_by: Mapped[str] = mapped_column(String(64))
    entered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PropertyIntakeAddress(Base):
    """Per-property inbound address (D-OH23.3). NOT OrgScoped: D-OH23.3
    requires the webhook resolve a local part before any org is known, so
    that lookup must run on the unbound base session, and a policy keyed on
    app.org_id would refuse it. Operator routes are required to filter by
    the caller's org; `tests/test_intake_address_api.py::
    test_an_address_of_another_org_is_invisible_and_unrotatable` is the pin.

    It therefore carries org_id WITHOUT the mixin's RLS wall. Two tests fix
    that shape:
    `test_migration_on_populated_data.py::test_l1_every_tenant_table_carries_org_id_and_the_backfill_landed_org_1`
    (org_id NOT NULL) and the exclusion loop in
    `test_l2_rls_wall.py::test_the_rls_inventory_is_complete_and_forced`
    (this table named as unpolicied). The composite (org_id, property_id)
    FK below makes a row naming another org's property unrepresentable;
    `uq_property_intake_address_active` makes a second live address for one
    property unrepresentable.
    """

    __tablename__ = "property_intake_address"
    __table_args__ = (
        UniqueConstraint("local_part", name="uq_property_intake_address_local_part"),
        # One live address per property, at the database: a partial unique
        # over the un-revoked rows. Two concurrent creates cannot both land,
        # so a rotate never has two live capabilities to revoke. The
        # obligation it puts on Task 4's rotate: set revoked_at on the old
        # row BEFORE inserting the new one, in one transaction, or the
        # insert is refused. tests/test_intake_schema.py pins the WHERE
        # clause and both behaviors.
        Index(
            "uq_property_intake_address_active", "org_id", "property_id",
            unique=True, postgresql_where=text("revoked_at IS NULL"),
        ),
        # Stored lowercase or refused, so the unique on local_part is
        # case-insensitive in effect. Duplicated as o1a0intake's CHECK of the
        # same name; compare_metadata does not compare CHECKs.
        CheckConstraint(
            "local_part = lower(local_part)",
            name="ck_property_intake_address_local_part_lower",
        ),
        ForeignKeyConstraint(
            ["org_id", "property_id"], ["property.org_id", "property.property_id"],
            name="fk_property_intake_address_property_org",
        ),
    )

    address_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # Stored in clear, unlike an invite's token_hash: D-OH23.3 requires the
    # address be displayable. Knowing it is the capability to submit a report
    # for this property, so it is revocable — `revoked_at` below.
    local_part: Mapped[str] = mapped_column(String(64))
    org_id: Mapped[int] = mapped_column(
        ForeignKey("organization.org_id", name="fk_property_intake_address_org"),
    )
    property_id: Mapped[str] = mapped_column(String(50))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # D-OH23.4 defines the column: NULL is "any authenticated sender", a list
    # narrows it to those envelope-sender domains.
    sender_domains: Mapped[list[str] | None] = mapped_column(JSONB, nullable=True)


class EmailIntakeEvent(OrgScoped, Base):
    """One row per message received for a property's address (D-OH23.7).
    This table has no body column. D-OH23.7 requires subject and error text
    pass mask_pans before the write, and the two halves are pinned in
    different places:

    * the SUBJECT (and, with it, every attachment `name`) is masked in
      `intake_api._record` / `intake_api._safe_name`, pinned by
      `tests/test_intake_email.py::test_event_text_carries_no_card_numbers`;
    * an ERROR string is masked by `ingestion._safe_message` before it is
      ever an exception's text here — that is the enforcement point, pinned
      by `tests/test_ingestion_boundary.py::
      test_a_card_number_in_an_exception_never_reaches_the_batch_or_the_record`.
      `intake_api._masked` is a second coat over the same text, not the
      guarantee."""

    __tablename__ = "email_intake_event"
    __table_args__ = (
        # CHECK over D-OH23.7's closed outcome set, duplicated as o1a0intake's
        # _OUTCOMES and as intake.INTAKE_OUTCOMES. compare_metadata does not
        # compare CHECKs, so nothing in this file holds the copies together;
        # tests/test_intake_schema.py is where they are pinned --
        # test_each_check_matches_the_models_declaration against the migrated
        # catalog and test_intake_outcomes_match_the_check_constraint against
        # the frozenset.
        CheckConstraint(
            "outcome IN ('ingested', 'partial', 'duplicate', 'no_attachment', "
            "'sender_rejected', 'wrong_property', 'not_a_night_audit_report', "
            "'unreadable', 'failed', 'revoked_address')",
            name="ck_email_intake_event_outcome",
        ),
        ForeignKeyConstraint(
            ["org_id", "property_id"], ["property.org_id", "property.property_id"],
            name="fk_email_intake_event_property_org",
        ),
    )

    event_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    # Plain Integer, not an FK. A single-column FK to property_intake_address
    # would let a row cite another org's address, and there is no
    # (org_id, address_id) unique on that table to hang a composite FK from.
    # This row's tenancy rides the composite property FK declared above.
    address_id: Mapped[int] = mapped_column(Integer)
    property_id: Mapped[str] = mapped_column(String(50))
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # The four String widths below are hard limits: Postgres raises
    # StringDataRightTruncation on overflow (trailing whitespace is the one
    # exception: trimmed silently), so the writer must clip envelope_from,
    # subject, auth_result and message_id to width before the INSERT — an
    # obligation on Task 3 that this schema creates.
    envelope_from: Mapped[str] = mapped_column(String(320))
    subject: Mapped[str | None] = mapped_column(String(500), nullable=True)
    auth_result: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    message_id: Mapped[str | None] = mapped_column(String(320), nullable=True)
    outcome: Mapped[str] = mapped_column(String(32))
    # Shape (D-OH23.7): [{name, sha256, bytes, outcome, batch_id?, error?}].
    attachments: Mapped[list[dict[str, object]]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )


# --- Bank feeds and reconciliation (OH-28 / ADR-012) -------------------------

BANK_PROVIDERS: tuple[str, ...] = (
    "plaid",
    "basiq",
    "akahu",
    "tink",
    "enable_banking",
    "truelayer",
    "flinks",
    "lean",
)
BANK_TXN_STATUSES: tuple[str, ...] = ("unmatched", "matched", "excluded")
BANK_MATCH_KINDS: tuple[str, ...] = (
    "pms_settlement", "payroll_debit", "journal_entry", "manual",
)
BANK_MATCH_CONFIDENCES: tuple[str, ...] = ("exact", "manual")


class BankConnection(OrgScoped, Base):
    """One revocable, read-only bank aggregator connection (ADR-012).

    Holds ONLY an aggregator access token encrypted at rest per ADR-005 — never
    online-banking credentials, account numbers, or routing numbers.
    """

    __tablename__ = "bank_connection"
    __table_args__ = (
        UniqueConstraint(
            "org_id", "provider", "external_item_id",
            name="uq_bank_connection_org_item",
        ),
        CheckConstraint(
            "provider IN ('plaid', 'basiq', 'akahu', 'tink', "
            "'enable_banking', 'truelayer', 'flinks', 'lean')",
            name="ck_bank_connection_provider",
        ),
    )

    connection_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    provider: Mapped[str] = mapped_column(String(20))
    institution_name: Mapped[str] = mapped_column(String(120))
    external_item_id: Mapped[str] = mapped_column(String(120))
    access_token: Mapped[str] = mapped_column(EncryptedString)
    sync_cursor: Mapped[str | None] = mapped_column(String(500), nullable=True)
    connected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    connected_by: Mapped[str] = mapped_column(String(200))
    last_synced_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class BankAccount(OrgScoped, Base):
    """One business operating account returned by a connected bank aggregator.

    Carries only last-4 `mask` and opaque `external_account_id` — never an
    account or routing number (ADR-012 §1). Links to a property and GL account
    (e.g. 1100 Cash) for reconciliation.
    """

    __tablename__ = "bank_account"
    __table_args__ = (
        UniqueConstraint(
            "org_id", "connection_id", "external_account_id",
            name="uq_bank_account_org_ext",
        ),
        CheckConstraint(
            "length(currency) = 3",
            name="ck_bank_account_currency_iso3",
        ),
        ForeignKeyConstraint(
            ["org_id", "property_id"], ["property.org_id", "property.property_id"],
            name="fk_bank_account_property_org",
        ),
    )

    bank_account_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    connection_id: Mapped[int] = mapped_column(
        ForeignKey("bank_connection.connection_id", ondelete="CASCADE", name="fk_bank_account_connection")
    )
    external_account_id: Mapped[str] = mapped_column(String(120))
    name: Mapped[str] = mapped_column(String(120))
    mask: Mapped[str | None] = mapped_column(String(4), nullable=True)
    subtype: Mapped[str | None] = mapped_column(String(40), nullable=True)
    currency: Mapped[str] = mapped_column(
        String(3), default="USD", server_default="USD"
    )
    property_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    gl_account_code: Mapped[str | None] = mapped_column(String(50), nullable=True)
    current_balance: Mapped[Decimal] = mapped_column(
        Numeric(15, 4), default=Decimal("0"), server_default=text("0")
    )
    balance_as_of: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class BankTransaction(OrgScoped, Base):
    """One synced bank transaction. Signed amount: positive = inflow/deposit,
    negative = outflow/withdrawal (canonical OH sign convention, independent of
    Plaid's inverted wire sign). Idempotent on `(org_id, bank_account_id,
    external_txn_id)`."""

    __tablename__ = "bank_transaction"
    __table_args__ = (
        UniqueConstraint(
            "org_id", "bank_account_id", "external_txn_id",
            name="uq_bank_transaction_org_ext",
        ),
        CheckConstraint(
            "status IN ('unmatched', 'matched', 'excluded')",
            name="ck_bank_transaction_status",
        ),
        CheckConstraint(
            "length(currency) = 3",
            name="ck_bank_transaction_currency_iso3",
        ),
    )

    bank_txn_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    bank_account_id: Mapped[int] = mapped_column(
        ForeignKey("bank_account.bank_account_id", ondelete="CASCADE", name="fk_bank_transaction_account")
    )
    external_txn_id: Mapped[str] = mapped_column(String(120))
    posted_date: Mapped[date] = mapped_column(Date)
    authorized_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(15, 4))
    currency: Mapped[str] = mapped_column(
        String(3), default="USD", server_default="USD"
    )
    name: Mapped[str] = mapped_column(String(200))
    merchant_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    category: Mapped[str | None] = mapped_column(String(100), nullable=True)
    pending: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    status: Mapped[str] = mapped_column(
        String(20), default="unmatched", server_default=text("'unmatched'")
    )
    excluded_reason: Mapped[str | None] = mapped_column(String(300), nullable=True)


class BankMatch(OrgScoped, Base):
    """Links one reconciled `bank_transaction` to its book-side target."""

    __tablename__ = "bank_match"
    __table_args__ = (
        UniqueConstraint("org_id", "bank_txn_id", name="uq_bank_match_org_txn"),
        CheckConstraint(
            "match_kind IN ('pms_settlement', 'payroll_debit', 'journal_entry', 'manual')",
            name="ck_bank_match_kind",
        ),
        CheckConstraint(
            "confidence IN ('exact', 'manual')",
            name="ck_bank_match_confidence",
        ),
    )

    match_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    bank_txn_id: Mapped[int] = mapped_column(
        ForeignKey("bank_transaction.bank_txn_id", ondelete="CASCADE", name="fk_bank_match_txn")
    )
    match_kind: Mapped[str] = mapped_column(String(30))
    target_ref: Mapped[str] = mapped_column(String(200))
    matched_amount: Mapped[Decimal] = mapped_column(Numeric(15, 4))
    confidence: Mapped[str] = mapped_column(String(20))
    matched_by: Mapped[str] = mapped_column(String(200))
    matched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    notes: Mapped[str | None] = mapped_column(String(300), nullable=True)


# --- Night-audit report repository with sign-off (OH-24) ---------------------

REPORT_KINDS: tuple[str, ...] = ("single", "pack")
REPORT_INTAKE_CHANNELS: tuple[str, ...] = (
    "upload",
    "night_audit",
    "email",
    "cli",
    "pms_api",
)
REPORT_REVIEW_STATUSES: tuple[str, ...] = ("approved", "flagged")


class NightAuditReport(OrgScoped, Base):
    """Durable, redacted extract of one recognized ingested PMS report (OH-24).

    Constructed exclusively from `retention.retain_section(...)` so raw PDF/XLSX
    bytes, unrecognized pack sections, XLSX PII/operator cells, and unmasked
    card PANs never reach Postgres (OH-32). Append-only by DB grant
    (`REVOKE UPDATE, DELETE` from `usali_app`): identical re-uploads dedupe on
    `uq_night_audit_report_dedup`, while revised uploads append a new revision
    without overwriting audit history.
    """

    __tablename__ = "night_audit_report"
    __table_args__ = (
        UniqueConstraint(
            "org_id", "report_id",
            name="uq_night_audit_report_org_id_report_id",
        ),
        UniqueConstraint(
            "org_id", "property_id", "business_date", "pms_source",
            "report_type", "file_sha256",
            name="uq_night_audit_report_dedup",
        ),
        CheckConstraint(
            "kind IN ('single', 'pack')",
            name="ck_night_audit_report_kind",
        ),
        CheckConstraint(
            "intake_channel IN ('upload', 'night_audit', 'email', 'cli', 'pms_api')",
            name="ck_night_audit_report_intake_channel",
        ),
        ForeignKeyConstraint(
            ["org_id", "property_id"], ["property.org_id", "property.property_id"],
            name="fk_night_audit_report_property_org",
        ),
        Index("ix_night_audit_report_prop_date", "property_id", "business_date"),
    )

    report_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(String(50))
    ingest_batch_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("ingest_batch.batch_id", name="fk_night_audit_report_batch"),
    )
    pms_source: Mapped[str] = mapped_column(String(20))
    report_type: Mapped[str] = mapped_column(String(40))
    business_date: Mapped[date] = mapped_column(Date)
    title: Mapped[str] = mapped_column(String(255))
    source_file: Mapped[str] = mapped_column(String(255))
    file_sha256: Mapped[str] = mapped_column(String(64))
    file_bytes: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(16))
    intake_channel: Mapped[str] = mapped_column(
        String(20), default="upload", server_default=text("'upload'")
    )
    sections_dropped: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    redaction_stats: Mapped[dict[str, int]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    words: Mapped[list[dict[str, object]]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    rendered_text: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class NightAuditReportReview(OrgScoped, Base):
    """Append-only compliance sign-off / flag record on a `night_audit_report`.

    A report's current review status (`unreviewed` | `approved` | `flagged`) is
    derived from its latest row here; `UPDATE` and `DELETE` are revoked from
    `usali_app` so no sign-off or flag can be erased or rewritten.
    """

    __tablename__ = "night_audit_report_review"
    __table_args__ = (
        CheckConstraint(
            "status IN ('approved', 'flagged')",
            name="ck_night_audit_report_review_status",
        ),
        ForeignKeyConstraint(
            ["org_id", "report_id"],
            ["night_audit_report.org_id", "night_audit_report.report_id"],
            name="fk_night_audit_report_review_report_org",
        ),
        ForeignKeyConstraint(
            ["org_id", "property_id"], ["property.org_id", "property.property_id"],
            name="fk_night_audit_report_review_property_org",
        ),
        Index("ix_night_audit_report_review_report_id", "report_id"),
    )

    review_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    report_id: Mapped[int] = mapped_column(BigInteger)
    property_id: Mapped[str] = mapped_column(String(50))
    status: Mapped[str] = mapped_column(String(20))
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    reviewer_subject: Mapped[str] = mapped_column(String(64))
    reviewer_username: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


# --- Budgets and variance reporting (OH-8) -----------------------------------

BUDGET_VERSION_STATUSES: tuple[str, ...] = ("draft", "active", "archived")
BUDGET_LINE_KINDS: tuple[str, ...] = ("account", "statistic", "labor_hours")
BUDGET_STATISTIC_CODES: tuple[str, ...] = (
    "ROOMS_AVAILABLE",
    "ROOMS_OCCUPIED",
    "OCCUPANCY_PCT",
    "ADR",
    "REVPAR",
)


class BudgetVersion(OrgScoped, Base):
    """One versioned annual budget for a property and fiscal year (OH-8).

    Multiple versions (original, Q2 reforecast, draft) may coexist per
    `(org_id, property_id, fiscal_year)`; the partial unique index
    `uq_budget_version_one_baseline` enforces at most ONE reporting baseline
    (`is_baseline = true`) per `(org_id, property_id, fiscal_year)`.
    """

    __tablename__ = "budget_version"
    __table_args__ = (
        UniqueConstraint(
            "org_id", "budget_version_id",
            name="uq_budget_version_org_id_version_id",
        ),
        UniqueConstraint(
            "org_id", "property_id", "fiscal_year", "name",
            name="uq_budget_version_prop_year_name",
        ),
        CheckConstraint(
            "fiscal_year BETWEEN 2000 AND 2100",
            name="ck_budget_version_fiscal_year",
        ),
        CheckConstraint(
            "status IN ('draft', 'active', 'archived')",
            name="ck_budget_version_status",
        ),
        CheckConstraint(
            "NOT is_baseline OR status = 'active'",
            name="ck_budget_version_baseline_active",
        ),
        ForeignKeyConstraint(
            ["org_id", "property_id"], ["property.org_id", "property.property_id"],
            name="fk_budget_version_property_org",
        ),
        Index(
            "uq_budget_version_one_baseline",
            "org_id", "property_id", "fiscal_year",
            unique=True,
            postgresql_where=text("is_baseline"),
        ),
        Index("ix_budget_version_prop_year", "property_id", "fiscal_year"),
    )

    budget_version_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(String(50))
    fiscal_year: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(
        String(20), default="draft", server_default=text("'draft'")
    )
    is_baseline: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    notes: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_by: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    activated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class BudgetLine(OrgScoped, Base):
    """One budgeted period cell inside a `budget_version`.

    Keyed by `(line_kind, line_code, period_num)` where `period_num` is 1..12
    (aligning with `fiscal.py`'s `YYYY-P01..P12` for both calendar-month and
    4-4-5 fiscal calendars). Money lines attach to `gl_account.account_code`
    (`line_kind = 'account'`); statistics and labor hours use `'statistic'`
    and `'labor_hours'`.
    """

    __tablename__ = "budget_line"
    __table_args__ = (
        UniqueConstraint(
            "org_id", "budget_version_id", "line_kind", "line_code", "period_num",
            name="uq_budget_line_key",
        ),
        CheckConstraint(
            "line_kind IN ('account', 'statistic', 'labor_hours')",
            name="ck_budget_line_kind",
        ),
        CheckConstraint(
            "period_num BETWEEN 1 AND 12",
            name="ck_budget_line_period_num",
        ),
        ForeignKeyConstraint(
            ["org_id", "budget_version_id"],
            ["budget_version.org_id", "budget_version.budget_version_id"],
            ondelete="CASCADE",
            name="fk_budget_line_version_org",
        ),
        Index("ix_budget_line_version", "budget_version_id"),
    )

    budget_line_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    budget_version_id: Mapped[int] = mapped_column(BigInteger)
    line_kind: Mapped[str] = mapped_column(String(20))
    line_code: Mapped[str] = mapped_column(String(80))
    period_num: Mapped[int] = mapped_column(Integer)
    amount: Mapped[Decimal] = mapped_column(Numeric(15, 4))


# --- Receivables and payables (OH-29) ----------------------------------------

AR_INVOICE_STATUSES: tuple[str, ...] = ("open", "partial", "paid", "void")
AR_INVOICE_SOURCES: tuple[str, ...] = ("manual", "pms_aging")
AP_BILL_STATUSES: tuple[str, ...] = ("draft", "approved", "partial", "paid", "void")


class ArAccount(OrgScoped, Base):
    """One direct-bill / city-ledger customer account at a property (OH-29)."""

    __tablename__ = "ar_account"
    __table_args__ = (
        UniqueConstraint("org_id", "ar_account_id", name="uq_ar_account_org_id_id"),
        UniqueConstraint(
            "org_id", "property_id", "account_name",
            name="uq_ar_account_org_prop_name",
        ),
        CheckConstraint("payment_terms_days >= 0", name="ck_ar_account_terms_nonneg"),
        ForeignKeyConstraint(
            ["org_id", "property_id"], ["property.org_id", "property.property_id"],
            name="fk_ar_account_property_org",
        ),
        Index("ix_ar_account_property", "property_id"),
    )

    ar_account_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(String(50))
    account_name: Mapped[str] = mapped_column(String(150))
    account_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    payment_terms_days: Mapped[int] = mapped_column(Integer, default=30, server_default=text("30"))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    notes: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class ArInvoice(OrgScoped, Base):
    """One city-ledger AR invoice mirrored from the PMS or entered manually (OH-29)."""

    __tablename__ = "ar_invoice"
    __table_args__ = (
        UniqueConstraint("org_id", "ar_invoice_id", name="uq_ar_invoice_org_id_id"),
        UniqueConstraint(
            "org_id", "property_id", "ar_account_id", "invoice_number",
            name="uq_ar_invoice_org_prop_acct_num",
        ),
        CheckConstraint("amount > 0", name="ck_ar_invoice_amount_positive"),
        CheckConstraint(
            "status IN ('open', 'partial', 'paid', 'void')",
            name="ck_ar_invoice_status",
        ),
        CheckConstraint(
            "source IN ('manual', 'pms_aging')",
            name="ck_ar_invoice_source",
        ),
        ForeignKeyConstraint(
            ["org_id", "property_id"], ["property.org_id", "property.property_id"],
            name="fk_ar_invoice_property_org",
        ),
        ForeignKeyConstraint(
            ["org_id", "ar_account_id"], ["ar_account.org_id", "ar_account.ar_account_id"],
            name="fk_ar_invoice_account_org",
        ),
        Index("ix_ar_invoice_prop_due", "property_id", "due_date"),
    )

    ar_invoice_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(String(50))
    ar_account_id: Mapped[int] = mapped_column(BigInteger)
    invoice_number: Mapped[str] = mapped_column(String(60))
    invoice_date: Mapped[date] = mapped_column(Date)
    due_date: Mapped[date] = mapped_column(Date)
    amount: Mapped[Decimal] = mapped_column(Numeric(15, 4))
    status: Mapped[str] = mapped_column(
        String(20), default="open", server_default=text("'open'")
    )
    source: Mapped[str] = mapped_column(
        String(20), default="manual", server_default=text("'manual'")
    )
    memo: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_by: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class ArReceipt(OrgScoped, Base):
    """Append-only cash receipt applied against an `ar_invoice` (OH-29).

    `UPDATE` and `DELETE` are revoked from `usali_app` so receipt history and
    GL linkage remain immutable.
    """

    __tablename__ = "ar_receipt"
    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_ar_receipt_amount_positive"),
        ForeignKeyConstraint(
            ["org_id", "property_id"], ["property.org_id", "property.property_id"],
            name="fk_ar_receipt_property_org",
        ),
        ForeignKeyConstraint(
            ["org_id", "ar_invoice_id"], ["ar_invoice.org_id", "ar_invoice.ar_invoice_id"],
            name="fk_ar_receipt_invoice_org",
        ),
        ForeignKeyConstraint(
            ["org_id", "journal_entry_id"], ["journal_entry.org_id", "journal_entry.entry_id"],
            name="fk_ar_receipt_je_org",
        ),
        Index("ix_ar_receipt_invoice", "ar_invoice_id"),
    )

    ar_receipt_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(String(50))
    ar_invoice_id: Mapped[int] = mapped_column(BigInteger)
    receipt_date: Mapped[date] = mapped_column(Date)
    amount: Mapped[Decimal] = mapped_column(Numeric(15, 4))
    cash_account_code: Mapped[str] = mapped_column(
        String(20), default="1000", server_default=text("'1000'")
    )
    bank_txn_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("bank_transaction.bank_txn_id", ondelete="SET NULL", name="fk_ar_receipt_bank_txn"),
        nullable=True,
    )
    journal_entry_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    reference: Mapped[str | None] = mapped_column(String(120), nullable=True)
    recorded_by: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class ApVendor(OrgScoped, Base):
    """Vendor master for USALI-coded payables (OH-29).

    Deliberately stores NO vendor bank/ACH account details — payment execution
    rails stay external per `docs/reference/build-vs-integrate.md`.
    """

    __tablename__ = "ap_vendor"
    __table_args__ = (
        UniqueConstraint("org_id", "vendor_id", name="uq_ap_vendor_org_id_id"),
        UniqueConstraint("org_id", "name", name="uq_ap_vendor_org_name"),
        CheckConstraint("payment_terms_days >= 0", name="ck_ap_vendor_terms_nonneg"),
        ForeignKeyConstraint(
            ["org_id", "property_id"], ["property.org_id", "property.property_id"],
            name="fk_ap_vendor_property_org",
        ),
    )

    vendor_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    property_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    name: Mapped[str] = mapped_column(String(150))
    default_account_code: Mapped[str | None] = mapped_column(String(20), nullable=True)
    payment_terms_days: Mapped[int] = mapped_column(Integer, default=30, server_default=text("30"))
    is_1099: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    notes: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class ApBill(OrgScoped, Base):
    """One vendor bill header coded to USALI GL accounts (OH-29)."""

    __tablename__ = "ap_bill"
    __table_args__ = (
        UniqueConstraint("org_id", "bill_id", name="uq_ap_bill_org_id_id"),
        UniqueConstraint(
            "org_id", "property_id", "vendor_id", "invoice_number",
            name="uq_ap_bill_org_prop_vendor_num",
        ),
        CheckConstraint("total_amount > 0", name="ck_ap_bill_amount_positive"),
        CheckConstraint(
            "status IN ('draft', 'approved', 'partial', 'paid', 'void')",
            name="ck_ap_bill_status",
        ),
        ForeignKeyConstraint(
            ["org_id", "property_id"], ["property.org_id", "property.property_id"],
            name="fk_ap_bill_property_org",
        ),
        ForeignKeyConstraint(
            ["org_id", "vendor_id"], ["ap_vendor.org_id", "ap_vendor.vendor_id"],
            name="fk_ap_bill_vendor_org",
        ),
        ForeignKeyConstraint(
            ["org_id", "journal_entry_id"], ["journal_entry.org_id", "journal_entry.entry_id"],
            name="fk_ap_bill_je_org",
        ),
        ForeignKeyConstraint(
            ["org_id", "reversal_entry_id"], ["journal_entry.org_id", "journal_entry.entry_id"],
            name="fk_ap_bill_reversal_je_org",
        ),
        Index("ix_ap_bill_prop_due", "property_id", "due_date"),
    )

    bill_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(String(50))
    vendor_id: Mapped[int] = mapped_column(BigInteger)
    invoice_number: Mapped[str] = mapped_column(String(60))
    bill_date: Mapped[date] = mapped_column(Date)
    due_date: Mapped[date] = mapped_column(Date)
    total_amount: Mapped[Decimal] = mapped_column(Numeric(15, 4))
    status: Mapped[str] = mapped_column(
        String(20), default="draft", server_default=text("'draft'")
    )
    memo: Mapped[str | None] = mapped_column(String(300), nullable=True)
    journal_entry_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    reversal_entry_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_by: Mapped[str] = mapped_column(String(120))
    approved_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class ApBillLine(OrgScoped, Base):
    """One USALI/GL expense coding line on an `ap_bill` (OH-29)."""

    __tablename__ = "ap_bill_line"
    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_ap_bill_line_amount_positive"),
        ForeignKeyConstraint(
            ["org_id", "bill_id"], ["ap_bill.org_id", "ap_bill.bill_id"],
            ondelete="CASCADE",
            name="fk_ap_bill_line_bill_org",
        ),
        ForeignKeyConstraint(
            ["org_id", "account_code"], ["gl_account.org_id", "gl_account.account_code"],
            name="fk_ap_bill_line_account_org",
        ),
        Index("ix_ap_bill_line_bill", "bill_id"),
    )

    bill_line_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    bill_id: Mapped[int] = mapped_column(BigInteger)
    account_code: Mapped[str] = mapped_column(String(20))
    description: Mapped[str] = mapped_column(String(255))
    amount: Mapped[Decimal] = mapped_column(Numeric(15, 4))


class ApPayment(OrgScoped, Base):
    """Append-only payment recorded against an approved `ap_bill` (OH-29).

    `UPDATE` and `DELETE` are revoked from `usali_app` so payment history and
    GL linkage remain immutable.
    """

    __tablename__ = "ap_payment"
    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_ap_payment_amount_positive"),
        ForeignKeyConstraint(
            ["org_id", "property_id"], ["property.org_id", "property.property_id"],
            name="fk_ap_payment_property_org",
        ),
        ForeignKeyConstraint(
            ["org_id", "bill_id"], ["ap_bill.org_id", "ap_bill.bill_id"],
            name="fk_ap_payment_bill_org",
        ),
        ForeignKeyConstraint(
            ["org_id", "journal_entry_id"], ["journal_entry.org_id", "journal_entry.entry_id"],
            name="fk_ap_payment_je_org",
        ),
        Index("ix_ap_payment_bill", "bill_id"),
    )

    ap_payment_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(String(50))
    bill_id: Mapped[int] = mapped_column(BigInteger)
    payment_date: Mapped[date] = mapped_column(Date)
    amount: Mapped[Decimal] = mapped_column(Numeric(15, 4))
    cash_account_code: Mapped[str] = mapped_column(
        String(20), default="1000", server_default=text("'1000'")
    )
    bank_txn_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("bank_transaction.bank_txn_id", ondelete="SET NULL", name="fk_ap_payment_bank_txn"),
        nullable=True,
    )
    journal_entry_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    reference: Mapped[str | None] = mapped_column(String(120), nullable=True)
    recorded_by: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


# =============================================================================
# GOP-TO-NET-INCOME BRIDGE & DEBT SCHEDULE (OH-10)
# =============================================================================


class PropertyBridgeConfig(OrgScoped, Base):
    """Per-property below-GOP policy parameters and lender DSCR covenant (OH-10).

    Used when below-GOP lines (management fees, property taxes, insurance, rent,
    FF&E reserve, depreciation) have not yet been booked directly to the GL; any
    posted GL activity in `[from_date, to_date]` takes precedence.
    """

    __tablename__ = "property_bridge_config"
    __table_args__ = (
        CheckConstraint("base_mgmt_fee_pct >= 0 AND base_mgmt_fee_pct <= 1", name="ck_bridge_base_mgmt_pct"),
        CheckConstraint("incentive_mgmt_fee_pct >= 0 AND incentive_mgmt_fee_pct <= 1", name="ck_bridge_inc_mgmt_pct"),
        CheckConstraint("ffe_reserve_pct >= 0 AND ffe_reserve_pct <= 1", name="ck_bridge_ffe_pct"),
        CheckConstraint("monthly_property_tax >= 0", name="ck_bridge_prop_tax_nonneg"),
        CheckConstraint("monthly_insurance >= 0", name="ck_bridge_insurance_nonneg"),
        CheckConstraint("monthly_rent_fixed >= 0", name="ck_bridge_rent_nonneg"),
        CheckConstraint("monthly_depreciation >= 0", name="ck_bridge_depr_nonneg"),
        CheckConstraint("min_dscr_covenant IS NULL OR min_dscr_covenant > 0", name="ck_bridge_dscr_cov_pos"),
        ForeignKeyConstraint(
            ["org_id", "property_id"],
            ["property.org_id", "property.property_id"],
            name="fk_bridge_cfg_property_org",
        ),
    )

    property_id: Mapped[str] = mapped_column(String(50), primary_key=True)
    base_mgmt_fee_pct: Mapped[Decimal] = mapped_column(
        Numeric(7, 4), default=Decimal("0"), server_default=text("0")
    )
    incentive_mgmt_fee_pct: Mapped[Decimal] = mapped_column(
        Numeric(7, 4), default=Decimal("0"), server_default=text("0")
    )
    ffe_reserve_pct: Mapped[Decimal] = mapped_column(
        Numeric(7, 4), default=Decimal("0.0400"), server_default=text("0.0400")
    )
    monthly_property_tax: Mapped[Decimal] = mapped_column(
        Numeric(15, 4), default=Decimal("0"), server_default=text("0")
    )
    monthly_insurance: Mapped[Decimal] = mapped_column(
        Numeric(15, 4), default=Decimal("0"), server_default=text("0")
    )
    monthly_rent_fixed: Mapped[Decimal] = mapped_column(
        Numeric(15, 4), default=Decimal("0"), server_default=text("0")
    )
    monthly_depreciation: Mapped[Decimal] = mapped_column(
        Numeric(15, 4), default=Decimal("0"), server_default=text("0")
    )
    min_dscr_covenant: Mapped[Decimal | None] = mapped_column(Numeric(7, 4), nullable=True)
    updated_by: Mapped[str] = mapped_column(String(120))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class PropertyDebtTranche(OrgScoped, Base):
    """Per-property debt schedule tranche driving interest & DSCR (OH-10)."""

    __tablename__ = "property_debt_tranche"
    __table_args__ = (
        CheckConstraint("original_principal > 0", name="ck_debt_orig_principal_pos"),
        CheckConstraint("current_balance >= 0", name="ck_debt_cur_balance_nonneg"),
        CheckConstraint("annual_interest_rate >= 0", name="ck_debt_rate_nonneg"),
        CheckConstraint("monthly_principal >= 0", name="ck_debt_m_principal_nonneg"),
        CheckConstraint("monthly_interest >= 0", name="ck_debt_m_interest_nonneg"),
        CheckConstraint("maturity_date >= start_date", name="ck_debt_dates_ordered"),
        ForeignKeyConstraint(
            ["org_id", "property_id"],
            ["property.org_id", "property.property_id"],
            name="fk_debt_tranche_property_org",
        ),
        Index("ix_property_debt_tranche_prop", "property_id"),
    )

    tranche_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    property_id: Mapped[str] = mapped_column(String(50))
    lender_name: Mapped[str] = mapped_column(String(150))
    tranche_name: Mapped[str] = mapped_column(String(120))
    original_principal: Mapped[Decimal] = mapped_column(Numeric(15, 4))
    current_balance: Mapped[Decimal] = mapped_column(Numeric(15, 4))
    annual_interest_rate: Mapped[Decimal] = mapped_column(Numeric(7, 5))
    monthly_principal: Mapped[Decimal] = mapped_column(Numeric(15, 4))
    monthly_interest: Mapped[Decimal] = mapped_column(Numeric(15, 4))
    start_date: Mapped[date] = mapped_column(Date)
    maturity_date: Mapped[date] = mapped_column(Date)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    notes: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_by: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


# =============================================================================
# NOTIFICATION DELIVERY (OH-26)
# =============================================================================


class NotificationRoute(OrgScoped, Base):
    """Per-property or org-wide notification subscription (OH-26)."""

    __tablename__ = "notification_route"
    __table_args__ = (
        UniqueConstraint("org_id", "route_id", name="uq_notification_route_org_id_id"),
        CheckConstraint(
            "channel IN ('email', 'slack', 'sms')",
            name="ck_notification_route_channel",
        ),
        CheckConstraint(
            "event_type IN ('daily_digest', 'night_audit_flagged', 'ap_bill_approval', 'dscr_breach', 'mapping_exception')",
            name="ck_notification_route_event_type",
        ),
        ForeignKeyConstraint(
            ["org_id", "property_id"],
            ["property.org_id", "property.property_id"],
            name="fk_notification_route_property_org",
        ),
        Index("ix_notification_route_prop_event", "property_id", "event_type"),
    )

    route_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    property_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    channel: Mapped[str] = mapped_column(String(20))
    event_type: Mapped[str] = mapped_column(String(40))
    recipient: Mapped[str] = mapped_column(String(255))
    recipient_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    created_by: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class NotificationDeliveryLog(OrgScoped, Base):
    """Append-only notification delivery audit log (OH-26).

    `UPDATE` and `DELETE` are revoked from `usali_app` so the compliance trail
    of dispatched alerts and disclosure-redacted digests remains immutable.
    """

    __tablename__ = "notification_delivery_log"
    __table_args__ = (
        CheckConstraint(
            "channel IN ('email', 'slack', 'sms')",
            name="ck_notification_delivery_channel",
        ),
        CheckConstraint(
            "status IN ('sent', 'mock_sent', 'failed', 'suppressed')",
            name="ck_notification_delivery_status",
        ),
        ForeignKeyConstraint(
            ["org_id", "property_id"],
            ["property.org_id", "property.property_id"],
            name="fk_notification_delivery_property_org",
        ),
        ForeignKeyConstraint(
            ["org_id", "route_id"],
            ["notification_route.org_id", "notification_route.route_id"],
            ondelete="SET NULL",
            name="fk_notification_delivery_route_org",
        ),
        Index("ix_notification_delivery_prop_created", "property_id", "created_at"),
    )

    delivery_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    route_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    property_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    channel: Mapped[str] = mapped_column(String(20))
    event_type: Mapped[str] = mapped_column(String(40))
    recipient: Mapped[str] = mapped_column(String(255))
    subject: Mapped[str] = mapped_column(String(200))
    body_preview: Mapped[str] = mapped_column(String(1000))
    disclosure_redacted: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    status: Mapped[str] = mapped_column(String(20))
    provider: Mapped[str] = mapped_column(String(40))
    provider_message_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    triggered_by: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


# =============================================================================
# CONSENT-GATED ONE-TIME SUPPORT ACCESS (Sprint 3)
# =============================================================================

SUPPORT_GRANT_SCOPES: tuple[str, ...] = ("read_only", "read_write")


class SupportAccessGrant(OrgScoped, Base):
    """Tenant-issued, single-use, time-bounded support access grant.

    Zero standing developer access: a `platform_support` engineer holds no
    `role_assignment` rows in any tenant org and is refused everywhere until a
    hotel `org_admin` mints a grant here. Both the one-time code and the
    redeemed session token carry `<org_alias>.<secret>` so validation binds
    `ActiveOrgSessionFactory` first and queries strictly inside FORCE RLS; only
    the SHA-256 digests (`code_hash`, `session_token_hash`) are stored.
    """

    __tablename__ = "support_access_grant"
    __table_args__ = (
        UniqueConstraint("code_hash", name="uq_support_access_grant_code_hash"),
        UniqueConstraint(
            "session_token_hash", name="uq_support_access_grant_session_token_hash"
        ),
        CheckConstraint(
            "scope IN ('read_only', 'read_write')",
            name="ck_support_access_grant_scope",
        ),
    )

    grant_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    code_hash: Mapped[str] = mapped_column(String(64))
    scope: Mapped[str] = mapped_column(
        String(16), default="read_only", server_default=text("'read_only'")
    )
    reason: Mapped[str] = mapped_column(String(500))
    created_by_subject: Mapped[str] = mapped_column(String(200))
    created_by_username: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    redeemed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    redeemed_by_subject: Mapped[str | None] = mapped_column(String(200), nullable=True)
    redeemed_by_username: Mapped[str | None] = mapped_column(String(200), nullable=True)
    session_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    revoked_by_subject: Mapped[str | None] = mapped_column(String(200), nullable=True)


# =============================================================================
# SELF-SERVE STRIPE BILLING (OH-19, Sprint 4)
# =============================================================================

SUBSCRIPTION_STATUSES: tuple[str, ...] = (
    "incomplete",
    "trialing",
    "active",
    "past_due",
    "canceled",
)


class OrgSubscription(OrgScoped, Base):
    """Per-organization subscription state synced from Stripe webhooks (OH-19).

    Exactly one row per tenant organization (`uq_org_subscription_org_id`),
    strictly isolated behind the L2 `org_wall` FORCE-RLS policy.
    """

    __tablename__ = "org_subscription"
    __table_args__ = (
        UniqueConstraint("org_id", name="uq_org_subscription_org_id"),
        UniqueConstraint(
            "stripe_subscription_id",
            name="uq_org_subscription_stripe_subscription_id",
        ),
        CheckConstraint(
            "status IN ('incomplete', 'trialing', 'active', 'past_due', 'canceled')",
            name="ck_org_subscription_status",
        ),
        CheckConstraint(
            "property_seats >= 1",
            name="ck_org_subscription_property_seats",
        ),
        CheckConstraint(
            "length(currency) = 3",
            name="ck_org_subscription_currency_iso3",
        ),
    )

    subscription_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )
    stripe_customer_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    stripe_subscription_id: Mapped[str | None] = mapped_column(
        String(120), nullable=True
    )
    plan_code: Mapped[str] = mapped_column(
        String(64),
        default="standard_per_property",
        server_default=text("'standard_per_property'"),
    )
    currency: Mapped[str] = mapped_column(
        String(3), default="USD", server_default="USD"
    )
    status: Mapped[str] = mapped_column(
        String(24),
        default="incomplete",
        server_default=text("'incomplete'"),
    )
    property_seats: Mapped[int] = mapped_column(
        Integer, default=1, server_default=text("1")
    )
    trial_ends_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    current_period_end: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    cancel_at_period_end: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


# =============================================================================
# ADMIN NIGHT-AUDIT INBOX ARCHIVE
# =============================================================================

INBOX_CHANNELS: tuple[str, ...] = ("email", "upload")
INBOX_FORMATS: tuple[str, ...] = ("pdf", "xlsx", "xml", "text", "unknown")
INBOX_STATUSES: tuple[str, ...] = (
    "processed",
    "failed",
    "unsupported",
    "duplicate",
    "wrong_property",
    "needs_review",
)
INBOX_DATE_SOURCES: tuple[str, ...] = (
    "report_body",
    "email_subject",
    "paired_trial_balance",
    "email_date_inferred",
    "night_audit_state",
    "manual_override",
)


class InboxItem(OrgScoped, Base):
    """Archived record for every emailed attachment and manual night-audit upload.

    Raw file bytes live outside Postgres in CMEK-encrypted GCS (or local
    encrypted archive) under `gcs_object_key` (`inbox/org-{org_id}/...`) with a
    90-day lifecycle expiry (`expires_at`). Strictly isolated behind the L2
    `org_wall` FORCE-RLS policy.
    """

    __tablename__ = "inbox_item"
    __table_args__ = (
        CheckConstraint(
            "channel IN ('email', 'upload')",
            name="ck_inbox_item_channel",
        ),
        CheckConstraint(
            "detected_format IN ('pdf', 'xlsx', 'xml', 'text', 'unknown')",
            name="ck_inbox_item_detected_format",
        ),
        CheckConstraint(
            "status IN ('processed', 'failed', 'unsupported', 'duplicate', "
            "'wrong_property', 'needs_review')",
            name="ck_inbox_item_status",
        ),
        CheckConstraint(
            "date_source IS NULL OR date_source IN ('report_body', 'email_subject', "
            "'paired_trial_balance', 'email_date_inferred', 'night_audit_state', "
            "'manual_override')",
            name="ck_inbox_item_date_source",
        ),
        ForeignKeyConstraint(
            ["org_id", "property_id"],
            ["property.org_id", "property.property_id"],
            name="fk_inbox_item_property_org",
        ),
        Index("ix_inbox_item_org_received", "org_id", "received_at"),
        Index("ix_inbox_item_org_prop_received", "org_id", "property_id", "received_at"),
        Index("ix_inbox_item_org_status_received", "org_id", "status", "received_at"),
        Index("ix_inbox_item_org_sha256", "org_id", "sha256"),
    )

    item_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    property_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    email_event_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("email_intake_event.event_id", name="fk_inbox_item_email_event"),
        nullable=True,
    )
    channel: Mapped[str] = mapped_column(String(16))
    filename: Mapped[str] = mapped_column(String(255))
    detected_format: Mapped[str] = mapped_column(String(16))
    declared_content_type: Mapped[str | None] = mapped_column(String(128), nullable=True)
    byte_size: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    gcs_object_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    sender: Mapped[str | None] = mapped_column(String(320), nullable=True)
    subject: Mapped[str | None] = mapped_column(String(500), nullable=True)
    status: Mapped[str] = mapped_column(String(32))
    pms_source: Mapped[str | None] = mapped_column(String(32), nullable=True)
    report_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    business_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    date_source: Mapped[str | None] = mapped_column(String(32), nullable=True)
    batch_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("ingest_batch.batch_id", name="fk_inbox_item_batch"),
        nullable=True,
    )
    error_message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    reprocessed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


# =============================================================================
# STR / WEEKLY STAR BENCHMARKING (OH-13)
# =============================================================================

STR_REPORT_KINDS: tuple[str, ...] = ("weekly_star", "monthly_star", "dstar")
STR_GRANULARITIES: tuple[str, ...] = (
    "daily",
    "weekly",
    "running_28d",
    "dow_weekly",
    "dow_28d",
)
STR_DAYS_OF_WEEK: tuple[str, ...] = (
    "all",
    "sun",
    "mon",
    "tue",
    "wed",
    "thu",
    "fri",
    "sat",
)
STR_SEGMENTS: tuple[str, ...] = ("total", "transient", "group", "contract")
STR_METRICS: tuple[str, ...] = ("occupancy", "adr", "revpar")


class StrReportRun(OrgScoped, Base):
    """One ingested STR / Weekly STAR benchmark workbook per property (OH-13).

    Strictly tenant-isolated via `OrgScoped` + L2 `org_wall` FORCE-RLS; STR
    comp-set data is never pooled across organizations.
    """

    __tablename__ = "str_report_run"
    __table_args__ = (
        CheckConstraint(
            "report_kind IN ('weekly_star', 'monthly_star', 'dstar')",
            name="ck_str_report_run_report_kind",
        ),
        ForeignKeyConstraint(
            ["org_id", "property_id"],
            ["property.org_id", "property.property_id"],
            name="fk_str_report_run_property_org",
        ),
        UniqueConstraint(
            "org_id",
            "property_id",
            "file_hash",
            name="uq_str_report_run_org_prop_hash",
        ),
        UniqueConstraint(
            "org_id",
            "run_id",
            name="uq_str_report_run_org_id_run_id",
        ),
        Index(
            "ix_str_report_run_org_prop_week",
            "org_id",
            "property_id",
            "week_end",
        ),
    )

    run_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )
    property_id: Mapped[str] = mapped_column(String(50))
    str_property_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    chain_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    report_kind: Mapped[str] = mapped_column(
        String(32),
        default="weekly_star",
        server_default=text("'weekly_star'"),
    )
    week_start: Mapped[date] = mapped_column(Date)
    week_end: Mapped[date] = mapped_column(Date)
    currency: Mapped[str] = mapped_column(
        String(8),
        default="USD",
        server_default=text("'USD'"),
    )
    comp_set_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    file_hash: Mapped[str] = mapped_column(String(64))
    source_file: Mapped[str] = mapped_column(String(255))
    row_count: Mapped[int] = mapped_column(
        Integer,
        default=0,
        server_default=text("0"),
    )
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class StrBenchmarkFact(OrgScoped, Base):
    """Normalized STR comp-set benchmark facts (daily, weekly, 28d, DOW, segment).

    `occupancy` is always stored on the 0–100 percentage scale. `day_of_week`
    uses `'all'` for non-DOW grains so `uq_str_benchmark_fact_grain` stays
    strictly non-null for PostgreSQL `ON CONFLICT DO UPDATE` upserts.
    """

    __tablename__ = "str_benchmark_fact"
    __table_args__ = (
        CheckConstraint(
            "granularity IN ('daily', 'weekly', 'running_28d', 'dow_weekly', 'dow_28d')",
            name="ck_str_benchmark_fact_granularity",
        ),
        CheckConstraint(
            "day_of_week IN ('all', 'sun', 'mon', 'tue', 'wed', 'thu', 'fri', 'sat')",
            name="ck_str_benchmark_fact_day_of_week",
        ),
        CheckConstraint(
            "segment IN ('total', 'transient', 'group', 'contract')",
            name="ck_str_benchmark_fact_segment",
        ),
        CheckConstraint(
            "metric IN ('occupancy', 'adr', 'revpar')",
            name="ck_str_benchmark_fact_metric",
        ),
        ForeignKeyConstraint(
            ["org_id", "property_id"],
            ["property.org_id", "property.property_id"],
            name="fk_str_benchmark_fact_property_org",
        ),
        ForeignKeyConstraint(
            ["org_id", "run_id"],
            ["str_report_run.org_id", "str_report_run.run_id"],
            ondelete="CASCADE",
            name="fk_str_benchmark_fact_run_org",
        ),
        UniqueConstraint(
            "org_id",
            "property_id",
            "granularity",
            "period_start",
            "period_end",
            "day_of_week",
            "segment",
            "metric",
            name="uq_str_benchmark_fact_grain",
        ),
        Index(
            "ix_str_benchmark_fact_lookup",
            "org_id",
            "property_id",
            "granularity",
            "period_end",
        ),
    )

    fact_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )
    property_id: Mapped[str] = mapped_column(String(50))
    run_id: Mapped[int] = mapped_column(BigInteger)
    granularity: Mapped[str] = mapped_column(String(20))
    period_start: Mapped[date] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date)
    day_of_week: Mapped[str] = mapped_column(
        String(8),
        default="all",
        server_default=text("'all'"),
    )
    segment: Mapped[str] = mapped_column(
        String(20),
        default="total",
        server_default=text("'total'"),
    )
    metric: Mapped[str] = mapped_column(String(16))
    my_value: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    my_yoy_pct: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    comp_set_value: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    comp_set_yoy_pct: Mapped[Decimal | None] = mapped_column(
        Numeric(14, 4), nullable=True
    )
    index_value: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    index_yoy_pct: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    rank_position: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rank_total: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


# =============================================================================
# DIRECT CLOUD PMS API CONNECTORS (Phase 1C / 2A — Mews, Cloudbeds & Apaleo)
# =============================================================================

PMS_API_PROVIDERS: tuple[str, ...] = ("mews", "cloudbeds", "apaleo")
PMS_SYNC_STATUSES: tuple[str, ...] = ("ok", "error")


class PmsConnection(OrgScoped, Base):
    """Per-property direct Cloud PMS API connection (Mews, Cloudbeds, or Apaleo).

    Tokens (`access_token`, `refresh_token`) are AES-256-GCM encrypted at rest
    via `EncryptedString` and never returned over any API response. Strictly
    isolated behind the L2 `org_wall` FORCE-RLS policy and bound to a single
    property via composite FK `(org_id, property_id) -> property`.
    """

    __tablename__ = "pms_connection"
    __table_args__ = (
        CheckConstraint(
            "provider IN ('mews', 'cloudbeds', 'apaleo')",
            name="ck_pms_connection_provider",
        ),
        CheckConstraint(
            "last_sync_status IS NULL OR last_sync_status IN ('ok', 'error')",
            name="ck_pms_connection_last_sync_status",
        ),
        ForeignKeyConstraint(
            ["org_id", "property_id"],
            ["property.org_id", "property.property_id"],
            name="fk_pms_connection_property",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "org_id",
            "property_id",
            name="uq_pms_connection_org_property",
        ),
    )

    connection_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )
    property_id: Mapped[str] = mapped_column(String(50))
    provider: Mapped[str] = mapped_column(String(20))
    external_property_id: Mapped[str | None] = mapped_column(
        String(128), nullable=True
    )
    access_token: Mapped[str | None] = mapped_column(EncryptedString, nullable=True)
    refresh_token: Mapped[str | None] = mapped_column(EncryptedString, nullable=True)
    token_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    api_base_url: Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_sync_business_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    last_sync_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    last_sync_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    connected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    connected_by: Mapped[str] = mapped_column(String(64))


# =============================================================================
# DISMISSIBLE ANOMALY RESOLUTIONS (OH-9 / OH-12 — Pilot Trust & Polish)
# =============================================================================

ANOMALY_RESOLUTION_STATUSES: tuple[str, ...] = ("acknowledged", "dismissed")


class AnomalyResolution(OrgScoped, Base):
    """Per-property operator resolution for a deterministic Morning Briefing anomaly.

    Records whether an alert (`anomaly_id`) has been `acknowledged` or `dismissed`
    with an optional operator note. Strictly isolated behind the L2 `org_wall`
    FORCE-RLS policy and bound to a single property via composite FK
    `(org_id, property_id) -> property`.
    """

    __tablename__ = "anomaly_resolution"
    __table_args__ = (
        CheckConstraint(
            "status IN ('acknowledged', 'dismissed')",
            name="ck_anomaly_resolution_status",
        ),
        ForeignKeyConstraint(
            ["org_id", "property_id"],
            ["property.org_id", "property.property_id"],
            name="fk_anomaly_resolution_property",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "org_id",
            "property_id",
            "anomaly_id",
            name="uq_anomaly_resolution_org_prop_anomaly",
        ),
    )

    resolution_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )
    property_id: Mapped[str] = mapped_column(String(50))
    anomaly_id: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(20))
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    resolved_by: Mapped[str] = mapped_column(String(64))
    resolved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )





