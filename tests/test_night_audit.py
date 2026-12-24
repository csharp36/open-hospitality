"""Night-audit flow: state init, checklist, ledger checks, roll gating."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from fastapi.testclient import TestClient

from tests.authkit import DEFAULT_ORG_ALIAS, make_authkit
from tests.grants import grant_role
from usali.db import make_session_factory
from usali.keycloak_admin import InMemoryKeycloakAdmin
from usali.models import NightAuditState, Organization, Property
from usali.night_audit import (
    get_or_init_state,
    ledger_checks,
    roll_window,
    slot_status,
)
from usali.server import create_app


def _client(db_engine, tmp_path, verifier) -> TestClient:
    app = create_app(
        inbox_dir=tmp_path / "inbox", processed_dir=tmp_path / "processed",
        failed_dir=tmp_path / "failed",
        session_factory=make_session_factory(db_engine),
        token_verifier=verifier, keycloak_admin=InMemoryKeycloakAdmin(),
    )
    return TestClient(app)


def _org_and_property(db_session, pid="HISJ", pms_source="OPERA"):
    db_session.merge(Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Org"))
    db_session.add(Property(property_id=pid, org_id=1, name=pid, pms_source=pms_source))
    db_session.commit()


def _admin_headers(mint, db_session):
    grant_role(db_session, "org_admin", sub="na-admin", org_id=1)
    tok = mint(roles=["org_admin"], sub="na-admin")
    return {"Authorization": f"Bearer {tok}"}


def _seed_ledger_facts(
    db_session, facts, pid="HISJ", tag="lf", source="OPERA", report_type="trial_balance",
):
    """Promote (code, kind, amount, on) rows as ledger facts for `source` —
    OPERA trial-balance rows unless a caller says otherwise."""
    from usali.models import IngestBatch, PmsLedgerBalanceStage, UsaliLedgerBalanceFact

    batch = IngestBatch(pms_source=source, report_type=report_type,
                        source_file=f"{tag}.pdf", file_hash=f"{tag}-h")
    db_session.add(batch)
    db_session.flush()
    for code, kind, amount, on in facts:
        stage = PmsLedgerBalanceStage(
            property_id=pid, pms_source=source, report_type=report_type,
            business_date=on, ledger_label=code, kind=kind, amount=amount,
            source_file=f"{tag}.pdf", row_hash=f"{tag}-{code}-{on}",
            ingest_batch_id=batch.batch_id,
        )
        db_session.add(stage)
        db_session.flush()
        db_session.add(UsaliLedgerBalanceFact(
            property_id=pid, pms_source=source, business_date=on,
            ledger_code=code, ledger_name=code, kind=kind, amount=amount,
            ingest_batch_id=batch.batch_id, ledger_stage_id=stage.ledger_stage_id,
        ))
    db_session.commit()


def _passing_ledger_set(day):
    """A balanced identity plus an exactly-tying signed roll-forward:
    200 + 15 + (-5) == 210."""
    prior = day - timedelta(days=1)
    return [
        ("GUEST_LEDGER", "balance", Decimal("100"), day),
        ("AR_LEDGER", "balance", Decimal("210"), day),
        ("DEPOSIT_LEDGER", "balance", Decimal("-10"), day),
        ("PACKAGE_LEDGER", "balance", Decimal("0"), day),
        ("HOTEL_BALANCE", "balance", Decimal("300"), day),
        ("AR_CHARGES", "activity", Decimal("15"), day),
        ("AR_PAYMENTS", "activity", Decimal("-5"), day),
        ("AR_LEDGER", "balance", Decimal("200"), prior),
    ]


def _freeze_window(monkeypatch, *, open_now):
    """Pin the api module's roll_window; real boundary behavior is pinned by
    test_roll_window_boundaries."""
    import usali.night_audit_api as api

    monkeypatch.setattr(
        api, "roll_window",
        lambda prop, now=None: {"open": open_now, "hours": "00:00–05:00",
                                "timezone": prop.timezone,
                                "local_time": "01:00" if open_now else "08:00"},
    )


# ---- service ---------------------------------------------------------------


def test_state_initializes_after_last_fact(db_session):
    """A property with facts through D starts its night audit at D+1 — D's
    audit already happened, by definition."""
    from usali.models import IngestBatch, PmsDailyFinancialStage, UsaliFinancialFact

    _org_and_property(db_session)
    batch = IngestBatch(pms_source="OPERA", report_type="trial_balance",
                        source_file="x.pdf", file_hash="h1")
    db_session.add(batch)
    db_session.flush()
    stage = PmsDailyFinancialStage(
        property_id="HISJ", pms_source="OPERA", report_type="trial_balance",
        business_date=date(2026, 8, 17), pms_trx_code="1000",
        raw_amount=Decimal("100"), source_file="x.pdf",
        ingest_batch_id=batch.batch_id, row_hash="rh1",
    )
    db_session.add(stage)
    db_session.flush()
    db_session.add(UsaliFinancialFact(
        property_id="HISJ", pms_source="OPERA", business_date=date(2026, 8, 17),
        usali_edition=12, usali_schedule_id=None,
        usali_major_category="Operated Departments", usali_sub_category="Rooms",
        usali_line_item="Room Revenue", amount=Decimal("100"),
        ingest_batch_id=batch.batch_id, stage_id=stage.stage_id,
    ))
    db_session.commit()

    prop = db_session.get(Property, "HISJ")
    state = get_or_init_state(db_session, prop)
    assert state.current_business_date == date(2026, 8, 18)


def test_state_for_empty_property_is_local_today(db_session):
    _org_and_property(db_session, pid="EMPTY1")
    prop = db_session.get(Property, "EMPTY1")
    state = get_or_init_state(db_session, prop)
    # Property-local business date (04:00 cutoff) — cannot pin an absolute
    # value, but it must be within a day of now.
    assert abs((state.current_business_date - datetime.now(UTC).date()).days) <= 1


def test_slot_status_tracks_coverage(db_session):
    from usali.ingestion import record_coverage

    _org_and_property(db_session)
    day = date(2026, 8, 18)
    record_coverage(db_session, "HISJ", day, "trial_balance")
    db_session.commit()
    slots = slot_status(db_session, "HISJ", day, "OPERA")
    assert [(s["report_type"], s["landed"]) for s in slots] == [
        ("trial_balance", True), ("manager_flash", False), ("market_stats", False),
    ]


def test_ledger_checks_pass_and_fail(db_session):
    from usali.models import IngestBatch, PmsLedgerBalanceStage, UsaliLedgerBalanceFact

    _org_and_property(db_session)
    day = date(2026, 8, 18)
    batch = IngestBatch(pms_source="OPERA", report_type="trial_balance",
                        source_file="x.pdf", file_hash="h2")
    db_session.add(batch)
    db_session.flush()

    def _fact(code, name, kind, amount, on=day):
        stage = PmsLedgerBalanceStage(
            property_id="HISJ", pms_source="OPERA", report_type="trial_balance",
            business_date=on, ledger_label=name, kind=kind, amount=amount,
            source_file="x.pdf", row_hash=f"{code}-{on}-{amount}",
            ingest_batch_id=batch.batch_id,
        )
        db_session.add(stage)
        db_session.flush()
        db_session.add(UsaliLedgerBalanceFact(
            property_id="HISJ", pms_source="OPERA", business_date=on,
            ledger_code=code, ledger_name=name, kind=kind, amount=amount,
            ingest_batch_id=batch.batch_id, ledger_stage_id=stage.ledger_stage_id,
        ))

    # Balanced identity + a consistent AR roll-forward from the prior day.
    # Payments carry the report's own minus sign into the fact table -- the
    # parser preserves signs (test_sign_opposed_duplicate_pair_kept_distinct_by_
    # heading in test_ledger_capture.py) and promote_ledgers copies amounts
    # verbatim -- so a NONZERO payment here is Decimal("-5"), not 5.
    _fact("GUEST_LEDGER", "Guest Ledger", "balance", Decimal("100"))
    _fact("AR_LEDGER", "AR / City Ledger", "balance", Decimal("210"))
    _fact("DEPOSIT_LEDGER", "Deposit Ledger", "balance", Decimal("-10"))
    _fact("PACKAGE_LEDGER", "Package Ledger", "balance", Decimal("0"))
    _fact("HOTEL_BALANCE", "Hotel Balance", "balance", Decimal("300"))
    _fact("AR_CHARGES", "AR Charges", "activity", Decimal("15"))
    _fact("AR_PAYMENTS", "AR Payments", "activity", Decimal("-5"))
    _fact("AR_LEDGER", "AR / City Ledger", "balance", Decimal("200"),
          on=date(2026, 8, 17))
    db_session.commit()

    checks = {c.name: c for c in ledger_checks(db_session, "HISJ", day, "OPERA")}
    assert checks["balance_identity"].status == "pass"
    assert checks["ar_rollforward"].status == "pass"  # 200 + 15 + (-5) == 210
    assert checks["ar_rollforward"].delta == "0.00"  # exact, not just within tolerance

    # Break the identity: raise the hotel balance without moving the subs.
    from sqlalchemy import update
    db_session.execute(
        update(UsaliLedgerBalanceFact)
        .where(UsaliLedgerBalanceFact.ledger_code == "HOTEL_BALANCE")
        .values(amount=Decimal("999"))
    )
    db_session.commit()
    checks = {c.name: c for c in ledger_checks(db_session, "HISJ", day, "OPERA")}
    assert checks["balance_identity"].status == "fail"


def test_ledger_checks_skip_without_data(db_session):
    _org_and_property(db_session, pid="SSSJ", pms_source="AUTOCLERK")
    checks = ledger_checks(db_session, "SSSJ", date(2026, 8, 18), "AUTOCLERK")
    assert [c.status for c in checks] == ["skipped"]


def test_opera_empty_ledger_block_fails_once_trial_balance_lands(db_session):
    """LEDGER_BLOCK_REPORT lists OPERA's trial balance as the ledger-block
    carrier: once it has landed, zero parsed ledger balances is a parser
    regression (layout drift), and 'skipped' would let the roll through
    unverified. Before it lands, the skip stays honest."""
    from usali.ingestion import record_coverage

    _org_and_property(db_session)
    day = date(2026, 8, 18)
    checks = ledger_checks(db_session, "HISJ", day, "OPERA")
    assert [c.status for c in checks] == ["skipped"]

    record_coverage(db_session, "HISJ", day, "trial_balance")
    db_session.commit()
    checks = ledger_checks(db_session, "HISJ", day, "OPERA")
    assert [(c.name, c.status) for c in checks] == [("ledger_block", "fail")]
    assert "ledger block" in checks[0].detail


def test_roll_window_is_property_local():
    prop = Property(property_id="X", org_id=1, name="X", pms_source="OPERA",
                    timezone="America/Los_Angeles")
    # 10:00 UTC = 03:00 PDT -> open;  15:00 UTC = 08:00 PDT -> closed.
    assert roll_window(prop, datetime(2026, 8, 18, 10, 0, tzinfo=UTC))["open"] is True
    assert roll_window(prop, datetime(2026, 8, 18, 15, 0, tzinfo=UTC))["open"] is False


def test_roll_window_boundaries():
    """00:00 is inside the window (inclusive open); 05:00 is outside
    (exclusive close), while 04:59:59 is still inside."""
    prop = Property(property_id="X", org_id=1, name="X", pms_source="OPERA",
                    timezone="UTC")
    assert roll_window(prop, datetime(2026, 8, 17, 23, 59, 59, tzinfo=UTC))["open"] is False
    assert roll_window(prop, datetime(2026, 8, 18, 0, 0, 0, tzinfo=UTC))["open"] is True
    assert roll_window(prop, datetime(2026, 8, 18, 4, 59, 59, tzinfo=UTC))["open"] is True
    assert roll_window(prop, datetime(2026, 8, 18, 5, 0, 0, tzinfo=UTC))["open"] is False


# ---- endpoints -------------------------------------------------------------


def test_get_night_audit_state(db_session, db_engine, tmp_path):
    _org_and_property(db_session)
    verifier, mint = make_authkit()
    client = _client(db_engine, tmp_path, verifier)
    headers = _admin_headers(mint, db_session)

    r = client.get("/api/properties/HISJ/night-audit", headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["pms_source"] == "OPERA"
    assert [s["report_type"] for s in body["slots"]] == [
        "trial_balance", "manager_flash", "market_stats"]
    assert body["all_reports_landed"] is False
    assert body["can_roll"] is False


def test_roll_refuses_with_missing_reports(db_session, db_engine, tmp_path):
    _org_and_property(db_session)
    verifier, mint = make_authkit()
    client = _client(db_engine, tmp_path, verifier)
    headers = _admin_headers(mint, db_session)

    r = client.post("/api/properties/HISJ/night-audit/roll", headers=headers)
    assert r.status_code == 409
    assert "awaiting" in r.json()["detail"]


def test_roll_refuses_outside_window_and_rolls_inside(
    db_session, db_engine, tmp_path, monkeypatch
):
    from usali.ingestion import record_coverage
    import usali.night_audit_api as api

    _org_and_property(db_session)
    verifier, mint = make_authkit()
    client = _client(db_engine, tmp_path, verifier)
    headers = _admin_headers(mint, db_session)

    # Land all three reports for the (lazily initialized) current date.
    r = client.get("/api/properties/HISJ/night-audit", headers=headers)
    day = date.fromisoformat(r.json()["business_date"])
    for rt in ("trial_balance", "manager_flash", "market_stats"):
        record_coverage(db_session, "HISJ", day, rt)
    db_session.commit()
    # A landed trial balance with no parsed ledger balances is a FAIL
    # (test_opera_empty_ledger_block_fails_once_trial_balance_lands) — seed a
    # green set so only the window stands between this test and the roll.
    _seed_ledger_facts(db_session, _passing_ledger_set(day))

    # Freeze the window: closed (08:00 property-local = 15:00 UTC in August).
    monkeypatch.setattr(
        api, "roll_window",
        lambda prop, now=None: {"open": False, "hours": "00:00–05:00",
                                "timezone": prop.timezone, "local_time": "08:00"},
    )
    r = client.post("/api/properties/HISJ/night-audit/roll", headers=headers)
    assert r.status_code == 409
    assert "roll window" in r.json()["detail"]

    # Open the window: the roll advances the date and audits.
    monkeypatch.setattr(
        api, "roll_window",
        lambda prop, now=None: {"open": True, "hours": "00:00–05:00",
                                "timezone": prop.timezone, "local_time": "01:00"},
    )
    r = client.post("/api/properties/HISJ/night-audit/roll", headers=headers)
    assert r.status_code == 200, r.text
    # The roll's own response already shows the ADVANCED date.
    assert r.json()["business_date"] == (day + timedelta(days=1)).isoformat()
    db_session.expire_all()
    state = db_session.get(NightAuditState, "HISJ")
    assert (state.current_business_date - day).days == 1

    from sqlalchemy import select
    from usali.models import AuditEvent
    events = db_session.execute(
        select(AuditEvent.action).where(AuditEvent.resource_id == "HISJ")
    ).scalars().all()
    assert "night_audit_rolled" in events


def test_roll_refuses_on_failing_ledger_check(db_session, db_engine, tmp_path, monkeypatch):
    """All reports landed, window open, but a ledger check FAILS: the roll must
    409 naming the check and advance nothing."""
    from usali.ingestion import record_coverage

    _org_and_property(db_session)
    day = date(2026, 8, 18)
    db_session.add(NightAuditState(property_id="HISJ", current_business_date=day))
    for rt in ("trial_balance", "manager_flash", "market_stats"):
        record_coverage(db_session, "HISJ", day, rt)
    # Break the identity: hotel balance disagrees with the four sub-ledgers.
    facts = [
        ("HOTEL_BALANCE", "balance", Decimal("999"), on) if code == "HOTEL_BALANCE"
        else (code, kind, amount, on)
        for code, kind, amount, on in _passing_ledger_set(day)
    ]
    _seed_ledger_facts(db_session, facts)

    verifier, mint = make_authkit()
    client = _client(db_engine, tmp_path, verifier)
    headers = _admin_headers(mint, db_session)
    _freeze_window(monkeypatch, open_now=True)
    r = client.post("/api/properties/HISJ/night-audit/roll", headers=headers)
    assert r.status_code == 409
    assert "balance_identity" in r.json()["detail"]
    db_session.expire_all()
    assert db_session.get(NightAuditState, "HISJ").current_business_date == day


def test_roll_refuses_on_failing_segment_reconciliation(
    db_session, db_engine, tmp_path, monkeypatch
):
    """All reports landed, ledger checks green, window open, but the market-code
    table does not tie: the roll must 409 naming the reconciliation and advance
    nothing."""
    from sqlalchemy import update
    from usali.ingestion import record_coverage
    from usali.models import PmsDailySegmentStage

    day = _segment_world(db_session)
    # Break the table: D rooms 35 -> 32, so the code sum (59) misses flash (62).
    db_session.execute(update(PmsDailySegmentStage)
                       .where(PmsDailySegmentStage.segment_code == "D",
                              PmsDailySegmentStage.measure == "ROOMS")
                       .values(value=Decimal("32")))
    for rt in ("trial_balance", "manager_flash", "market_stats"):
        record_coverage(db_session, "HISJ", day, rt)
    # Green ledger checks, so only the segments gate stands between us and 200.
    _seed_ledger_facts(db_session, _passing_ledger_set(day))

    verifier, mint = make_authkit()
    client = _client(db_engine, tmp_path, verifier)
    headers = _admin_headers(mint, db_session)
    _freeze_window(monkeypatch, open_now=True)
    r = client.post("/api/properties/HISJ/night-audit/roll", headers=headers)
    assert r.status_code == 409
    assert "market-code reconciliation" in r.json()["detail"]
    db_session.expire_all()
    assert db_session.get(NightAuditState, "HISJ").current_business_date == day


def test_opera_empty_ledger_block_blocks_roll(db_session, db_engine, tmp_path, monkeypatch):
    """Everything landed but NO ledger balances parsed (the F4 regression
    shape): the ledger_block FAIL must block the roll, not slide through as a
    skip."""
    from usali.ingestion import record_coverage

    _org_and_property(db_session)
    day = date(2026, 8, 18)
    db_session.add(NightAuditState(property_id="HISJ", current_business_date=day))
    for rt in ("trial_balance", "manager_flash", "market_stats"):
        record_coverage(db_session, "HISJ", day, rt)
    db_session.commit()

    verifier, mint = make_authkit()
    client = _client(db_engine, tmp_path, verifier)
    headers = _admin_headers(mint, db_session)
    _freeze_window(monkeypatch, open_now=True)
    r = client.post("/api/properties/HISJ/night-audit/roll", headers=headers)
    assert r.status_code == 409
    # A deltaless fail (ledger_block carries no Δ) names the check bare —
    # never "(Δ None)".
    assert r.json()["detail"] == "cannot roll: ledger checks failed — ledger_block"
    db_session.expire_all()
    assert db_session.get(NightAuditState, "HISJ").current_business_date == day


def test_autoclerk_absent_ledger_block_stays_skipped_and_rollable(
    db_session, db_engine, tmp_path, monkeypatch
):
    """AUTOCLERK is not in LEDGER_BLOCK_REPORT: a full night with no ledger
    balances keeps the honest skip and the roll proceeds."""
    from usali.ingestion import record_coverage

    _org_and_property(db_session, pid="SSSJ", pms_source="AUTOCLERK")
    verifier, mint = make_authkit()
    client = _client(db_engine, tmp_path, verifier)
    headers = _admin_headers(mint, db_session)

    r = client.get("/api/properties/SSSJ/night-audit", headers=headers)
    day = date.fromisoformat(r.json()["business_date"])
    for rt in ("transaction_summary", "manager_report", "rate_plan"):
        record_coverage(db_session, "SSSJ", day, rt)
    db_session.commit()
    checks = ledger_checks(db_session, "SSSJ", day, "AUTOCLERK")
    assert [c.status for c in checks] == ["skipped"]

    _freeze_window(monkeypatch, open_now=True)
    r = client.post("/api/properties/SSSJ/night-audit/roll", headers=headers)
    assert r.status_code == 200, r.text
    db_session.expire_all()
    assert db_session.get(NightAuditState, "SSSJ").current_business_date == day + timedelta(days=1)


def test_upload_rejects_wrong_business_date(db_session, db_engine, tmp_path):
    """The shipped 2026-07-07 sample must be refused when the current business
    date is later — and nothing may be staged by the refusal."""
    from pathlib import Path
    from sqlalchemy import func, select
    from usali.mapping.property_registry import seed_properties
    from usali.mapping.schedules import seed_schedules
    from usali.models import PmsDailyFinancialStage

    db_session.merge(Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Org"))
    db_session.commit()
    seed_schedules(db_session, "mapping/usali_schedules.yaml")
    seed_properties(db_session, "mapping/properties.yaml")
    db_session.commit()

    verifier, mint = make_authkit()
    client = _client(db_engine, tmp_path, verifier)
    headers = _admin_headers(mint, db_session)

    # Pin the state ahead of the sample's date.
    db_session.add(NightAuditState(property_id="HISJ",
                                   current_business_date=date(2026, 8, 18)))
    db_session.commit()

    sample = Path("docs/reference/samples/Trial Balance 07.07.2026 - Opera.pdf")
    r = client.post(
        "/api/properties/HISJ/night-audit/upload", headers=headers,
        files={"file": (sample.name, sample.read_bytes(), "application/pdf")},
    )
    assert r.status_code == 422, r.text
    assert "current business date" in r.json()["detail"]
    staged = db_session.execute(
        select(func.count()).select_from(PmsDailyFinancialStage)
    ).scalar_one()
    assert staged == 0


def test_roles_gate_writes(db_session, db_engine, tmp_path):
    _org_and_property(db_session)
    verifier, mint = make_authkit()
    client = _client(db_engine, tmp_path, verifier)
    grant_role(db_session, "accountant", sub="na-acct", org_id=1)
    tok = mint(roles=["accountant"], sub="na-acct")
    headers = {"Authorization": f"Bearer {tok}"}
    r = client.post("/api/properties/HISJ/night-audit/roll", headers=headers)
    assert r.status_code == 403


# ---- pack mode (choiceADVANTAGE) --------------------------------------------------


def _seed_world(db_session):
    from usali.mapping.loader import load_mappings
    from usali.mapping.property_registry import seed_properties
    from usali.mapping.schedules import seed_schedules

    db_session.merge(Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Org"))
    db_session.commit()
    seed_schedules(db_session, "mapping/usali_schedules.yaml")
    load_mappings(db_session, "mapping/choiceadvantage.yaml")
    seed_properties(db_session, "mapping/properties.yaml")
    db_session.commit()


def test_pack_mode_announced_for_choiceadvantage(db_session, db_engine, tmp_path):
    _seed_world(db_session)
    verifier, mint = make_authkit()
    client = _client(db_engine, tmp_path, verifier)
    headers = _admin_headers(mint, db_session)
    r = client.get("/api/properties/STDEMO/night-audit", headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["upload_mode"] == "pack"
    assert "Audit Pack" in body["pack_label"]
    assert [s["report_type"] for s in body["slots"]] == [
        "hotel_journal", "hotel_statistics"]
    # Opera stays per-report.
    r = client.get("/api/properties/HISJ/night-audit", headers=headers)
    assert r.json()["upload_mode"] == "reports"


def test_pack_upload_fills_both_slots(db_session, db_engine, tmp_path):
    from pathlib import Path

    _seed_world(db_session)
    verifier, mint = make_authkit()
    client = _client(db_engine, tmp_path, verifier)
    headers = _admin_headers(mint, db_session)

    pack = Path("docs/reference/samples/choiceADVANTAGE - Standard Audit Pack (mock).pdf")
    # Pin the state to the pack's own business date.
    db_session.add(NightAuditState(property_id="STDEMO",
                                   current_business_date=date(2026, 6, 21)))
    db_session.commit()

    r = client.post(
        "/api/properties/STDEMO/night-audit/upload", headers=headers,
        files={"file": (pack.name, pack.read_bytes(), "application/pdf")},
    )
    assert r.status_code == 201, r.text
    body = r.json()
    landed = {s["report_type"]: s["landed"] for s in body["slots"]}
    assert landed == {"hotel_journal": True, "hotel_statistics": True}
    assert body["all_reports_landed"] is True
    kinds = {s["report_type"] for s in body["sections"] if not s["skipped"]}
    assert kinds == {"hotel_journal", "hotel_statistics"}
    # The A/R Aging filler is named and marked skipped, not silently dropped.
    assert any(s["skipped"] for s in body["sections"])


def test_pack_upload_rejects_wrong_business_date(db_session, db_engine, tmp_path):
    from pathlib import Path
    from sqlalchemy import func, select
    from usali.models import PmsDailyFinancialStage

    _seed_world(db_session)
    verifier, mint = make_authkit()
    client = _client(db_engine, tmp_path, verifier)
    headers = _admin_headers(mint, db_session)

    pack = Path("docs/reference/samples/choiceADVANTAGE - Standard Audit Pack (mock).pdf")
    db_session.add(NightAuditState(property_id="STDEMO",
                                   current_business_date=date(2026, 8, 23)))
    db_session.commit()

    r = client.post(
        "/api/properties/STDEMO/night-audit/upload", headers=headers,
        files={"file": (pack.name, pack.read_bytes(), "application/pdf")},
    )
    assert r.status_code == 422, r.text
    assert "current business date" in r.json()["detail"]
    staged = db_session.execute(
        select(func.count()).select_from(PmsDailyFinancialStage)
    ).scalar_one()
    assert staged == 0


def test_pack_validation_recognizes_a_section_by_its_title(
    db_session, db_engine, tmp_path, monkeypatch
):
    """The issue #78 shape at the VALIDATOR: a Hotel Statistics section that
    prints a `Rate Plan` column heading inside its 120-word header window. The
    window alone matches the AutoClerk rate_plan signature, which no longer
    resolves this choiceADVANTAGE property, so the validator used to skip the section.
    Its TITLE is what says what it is, exactly as ingestion.process_pack_bytes
    already decides."""
    from pathlib import Path

    import usali.night_audit_api as api
    from usali.adaptors.pack import split_pack as real_split_pack
    from usali.adaptors.pdf import Word

    _seed_world(db_session)
    db_session.add(NightAuditState(property_id="STDEMO",
                                   current_business_date=date(2026, 6, 21)))
    db_session.commit()

    def _split_with_a_rate_plan_column(pages):
        sections = real_split_pack(pages)
        for section in sections:
            if "Statistics" not in section.title:
                continue
            # Its own row in the header band: a column heading, not a title.
            # Index 13 is past `Property Name: Redstone Test Inn`, so the
            # registry alias stays contiguous and the section still resolves
            # to STDEMO.
            top = min(w.top for w in section.words) + 0.4
            section.words[13:13] = [Word(text="Rate", x0=400.0, top=top),
                                    Word(text="Plan", x0=430.0, top=top)]
        return sections

    monkeypatch.setattr(api, "split_pack", _split_with_a_rate_plan_column)

    verifier, mint = make_authkit()
    client = _client(db_engine, tmp_path, verifier)
    headers = _admin_headers(mint, db_session)
    pack = Path("docs/reference/samples/choiceADVANTAGE - Standard Audit Pack (mock).pdf")

    r = client.post(
        "/api/properties/STDEMO/night-audit/upload", headers=headers,
        files={"file": (pack.name, pack.read_bytes(), "application/pdf")},
    )

    assert r.status_code == 201, r.text
    stats = [s for s in r.json()["sections"] if s["report_type"] == "hotel_statistics"]
    assert stats and stats[0]["skipped"] is False, r.json()["sections"]


# ---- HotelKey: four per-report uploads, three of them spreadsheets ---------


def _seed_hotelkey_world(db_session):
    from usali.mapping.loader import load_mappings
    from usali.mapping.property_registry import seed_properties
    from usali.mapping.schedules import seed_schedules

    db_session.merge(Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Org"))
    db_session.commit()
    seed_schedules(db_session, "mapping/usali_schedules.yaml")
    load_mappings(db_session, "mapping/hotelkey.yaml")
    seed_properties(db_session, "mapping/properties.yaml")
    db_session.commit()


def test_hotelkey_slots_are_the_four_exports(db_session):
    """One slot per export, in the vendor's own order; the mode stays
    per-report (HotelKey is not in PACK_UPLOAD)."""
    from usali.night_audit import PACK_UPLOAD

    _org_and_property(db_session, pid="HKDEMO", pms_source="HOTELKEY")
    slots = slot_status(db_session, "HKDEMO", date(2026, 8, 13), "HOTELKEY")
    assert [(s["report_type"], s["label"], s["landed"]) for s in slots] == [
        ("hotel_statistics", "Hotel Statistics", False),
        ("settlement", "Settlement By Payment Type", False),
        ("all_payments", "All Payments", False),
        ("ar_aging", "AR Invoice Aging", False),
    ]
    assert "HOTELKEY" not in PACK_UPLOAD


def test_hotelkey_night_audit_accepts_a_spreadsheet_slot(db_session, db_engine, tmp_path):
    """The night-audit upload takes an XLSX export: magic-byte accepted, read
    through the content-dispatching reader, detected as HKDEMO, dated against
    the current business date, and landed in its slot."""
    _seed_hotelkey_world(db_session)
    verifier, mint = make_authkit()
    client = _client(db_engine, tmp_path, verifier)
    headers = _admin_headers(mint, db_session)

    db_session.add(NightAuditState(property_id="HKDEMO",
                                   current_business_date=date(2026, 8, 13)))
    db_session.commit()

    workbook = Path("tests/fixtures/hotelkey/AR Invoice Aging.xlsx")
    r = client.post(
        "/api/properties/HKDEMO/night-audit/upload", headers=headers,
        files={"file": (workbook.name, workbook.read_bytes(),
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["report_type"] == "ar_aging"
    assert body["upload_mode"] == "reports"
    landed = {s["report_type"]: s["landed"] for s in body["slots"]}
    assert landed == {"hotel_statistics": False, "settlement": False,
                      "all_payments": False, "ar_aging": True}
    assert body["all_reports_landed"] is False


def test_hotelkey_ar_rollforward_is_an_honest_skip_without_activity(db_session):
    """HOTELKEY is in BALANCES_ONLY_SOURCES (its AR aging maps AR_LEDGER and
    no activity codes; test_balances_only_sources_match_the_ledger_dictionary
    pins the registry to mapping/ledgers.yaml). Two nights of differing AR
    closes must therefore NOT read as a failed roll-forward with an "adjust
    the prior close" affordance: the check skips and says why."""
    _org_and_property(db_session, pid="HKDEMO", pms_source="HOTELKEY")
    day = date(2026, 8, 13)
    _seed_ledger_facts(db_session, [
        ("AR_LEDGER", "balance", Decimal("3400"), day),
        ("AR_AGING_CURRENT", "balance", Decimal("1000"), day),
        ("AR_LEDGER", "balance", Decimal("2900"), day - timedelta(days=1)),
        ("AR_AGING_CURRENT", "balance", Decimal("800"), day - timedelta(days=1)),
    ], pid="HKDEMO", tag="hk", source="HOTELKEY", report_type="ar_aging")

    checks = {c.name: c for c in ledger_checks(db_session, "HKDEMO", day, "HOTELKEY")}
    assert checks["ar_rollforward"].status == "skipped", checks["ar_rollforward"]
    assert "HOTELKEY" in checks["ar_rollforward"].detail
    assert checks["ar_rollforward"].adjust is None
    assert checks["ar_rollforward"].delta is None
    # No sub-ledger block either: the identity check stays its existing skip.
    assert checks["balance_identity"].status == "skipped"


def test_opera_ar_rollforward_still_computes_without_activity_facts(db_session):
    """The skip is PER SOURCE, not per day's data: OPERA is not in
    BALANCES_ONLY_SOURCES, so AR closes on both nights with no activity facts
    on file compute with zero activity and FAIL on the residual, adjust
    affordance and all -- a missing activity line in a trial balance is a
    hole to surface, not a reason to wave the roll through."""
    _org_and_property(db_session)
    day = date(2026, 8, 18)
    _seed_ledger_facts(db_session, [
        ("AR_LEDGER", "balance", Decimal("210"), day),
        ("AR_LEDGER", "balance", Decimal("200"), day - timedelta(days=1)),
    ])
    checks = {c.name: c for c in ledger_checks(db_session, "HISJ", day, "OPERA")}
    assert checks["ar_rollforward"].status == "fail"
    assert checks["ar_rollforward"].delta == "-10.00"
    assert checks["ar_rollforward"].adjust == {
        "business_date": "2026-08-17", "ledger_code": "AR_LEDGER",
        "stored": "200.00", "suggested": "210.00",
    }


def test_balances_only_sources_match_the_ledger_dictionary():
    """BALANCES_ONLY_SOURCES is a hand-kept registry; mapping/ledgers.yaml is
    where a source's ledger codes are actually declared. Pin them together:
    the registry must be exactly the sources with balance rows and no
    activity rows, so adding activity codes for a source (or a new
    balances-only source) fails here until the registry follows."""
    import yaml

    from usali.night_audit import BALANCES_ONLY_SOURCES

    rows = yaml.safe_load(Path("mapping/ledgers.yaml").read_text())
    kinds: dict[str, set[str]] = {}
    for row in rows:
        kinds.setdefault(row["source"], set()).add(row["kind"])
    balances_only = {src for src, k in kinds.items() if k == {"balance"}}
    assert balances_only == BALANCES_ONLY_SOURCES == frozenset({"HOTELKEY"})


# ---- direct-edit adjustment (cross-night correction) -----------------------


def _ledger_world(db_session):
    """HISJ with a failing AR roll-forward: today's signed activity implies a
    prior close of 20000.00 (19742.41 - 149.75 + 407.34), but 19000.00 is
    stored. Payments are signed-negative, as the staged rows are (the parser
    keeps the report's minus: test_sign_opposed_duplicate_pair_kept_distinct_
    by_heading in test_ledger_capture.py)."""
    from usali.models import IngestBatch, PmsLedgerBalanceStage, UsaliLedgerBalanceFact

    _org_and_property(db_session)
    batch = IngestBatch(pms_source="OPERA", report_type="trial_balance",
                        source_file="x.pdf", file_hash="adj-h")
    db_session.add(batch)
    db_session.flush()

    def _fact(code, name, kind, amount, on):
        stage = PmsLedgerBalanceStage(
            property_id="HISJ", pms_source="OPERA", report_type="trial_balance",
            business_date=on, ledger_label=name, kind=kind, amount=amount,
            source_file="x.pdf", row_hash=f"adj-{code}-{on}",
            ingest_batch_id=batch.batch_id,
        )
        db_session.add(stage)
        db_session.flush()
        db_session.add(UsaliLedgerBalanceFact(
            property_id="HISJ", pms_source="OPERA", business_date=on,
            ledger_code=code, ledger_name=name, kind=kind, amount=amount,
            ingest_batch_id=batch.batch_id, ledger_stage_id=stage.ledger_stage_id,
        ))

    today = date(2026, 7, 7)
    _fact("AR_LEDGER", "AR / City Ledger", "balance", Decimal("19742.41"), today)
    _fact("AR_CHARGES", "AR Charges", "activity", Decimal("149.75"), today)
    _fact("AR_PAYMENTS", "AR Payments", "activity", Decimal("-407.34"), today)
    _fact("AR_LEDGER", "AR / City Ledger", "balance", Decimal("19000.00"),
          date(2026, 7, 6))
    db_session.add(NightAuditState(property_id="HISJ", current_business_date=today))
    db_session.commit()


def test_adjust_fixes_rollforward_and_records_everything(db_session, db_engine, tmp_path):
    from sqlalchemy import select
    from usali.models import AuditEvent, NightAuditAdjustment

    _ledger_world(db_session)
    verifier, mint = make_authkit()
    client = _client(db_engine, tmp_path, verifier)
    headers = _admin_headers(mint, db_session)

    # Failing before, with the adjust affordance present and correctly computed.
    r = client.get("/api/properties/HISJ/night-audit", headers=headers)
    check = next(c for c in r.json()["verification"] if c["name"] == "ar_rollforward")
    assert check["status"] == "fail"
    assert check["delta"] == "-1000.00"  # 19000 + 149.75 + (-407.34) - 19742.41
    assert check["adjust"]["stored"] == "19000.00"  # money: 2dp everywhere
    # The suggestion must BE the true prior close -- the value under which
    # prior + charges + payments == today exactly -- because it is what the
    # adjust endpoint writes into the promoted fact.
    assert check["adjust"]["suggested"] == "20000.00"

    r = client.post(
        "/api/properties/HISJ/night-audit/adjust", headers=headers,
        json={"corrected_amount": "20000.00", "reason": "late city-ledger transfer"},
    )
    assert r.status_code == 200, r.text
    check = next(c for c in r.json()["verification"] if c["name"] == "ar_rollforward")
    assert check["status"] == "pass"
    assert check["adjust"] is None

    db_session.expire_all()
    adj = db_session.execute(select(NightAuditAdjustment)).scalar_one()
    assert str(adj.old_amount) == "19000.0000"
    assert str(adj.new_amount) == "20000.0000"
    assert adj.reason == "late city-ledger transfer"
    events = db_session.execute(
        select(AuditEvent.action).where(AuditEvent.resource_id == "HISJ")
    ).scalars().all()
    assert "night_audit_balance_adjusted" in events


def test_adjust_requires_reason_and_prior_close(db_session, db_engine, tmp_path):
    _ledger_world(db_session)
    verifier, mint = make_authkit()
    client = _client(db_engine, tmp_path, verifier)
    headers = _admin_headers(mint, db_session)

    # Reason too short -> pydantic 422, nothing changed.
    r = client.post("/api/properties/HISJ/night-audit/adjust", headers=headers,
                    json={"corrected_amount": "20000.00", "reason": "x"})
    assert r.status_code == 422

    # No prior close on file -> 409 names the skipped state.
    _org_and_property(db_session, pid="BARE1")
    db_session.add(NightAuditState(property_id="BARE1",
                                   current_business_date=date(2026, 7, 7)))
    db_session.commit()
    r = client.post("/api/properties/BARE1/night-audit/adjust", headers=headers,
                    json={"corrected_amount": "1.00", "reason": "should refuse"})
    assert r.status_code == 409
    assert "nothing to correct" in r.json()["detail"]


# ---- market-code reconciliation (tabular, RAW report codes) ----------------


def _segment_world(db_session):
    """HISJ 07-07 at the raw level: codes D=35/6047.33 and Y=27/4347.67 with a
    consistent TOTAL row (62/10395.00); flash total 62; trial-balance Rooms
    10395. D maps to TRANSIENT, Y to CONTRACT (mapping/segments.yaml)."""
    from usali.models import (
        IngestBatch, PmsDailyFinancialStage, PmsDailySegmentStage,
        PmsDailyStatisticStage, UsaliFinancialFact, UsaliStatisticFact,
    )

    _org_and_property(db_session)
    day = date(2026, 7, 7)
    batch = IngestBatch(pms_source="OPERA", report_type="trial_balance",
                        source_file="x.pdf", file_hash="seg-h")
    db_session.add(batch)
    db_session.flush()
    fin_stage = PmsDailyFinancialStage(
        property_id="HISJ", pms_source="OPERA", report_type="trial_balance",
        business_date=day, pms_trx_code="1000", raw_amount=Decimal("10395.00"),
        source_file="x.pdf", ingest_batch_id=batch.batch_id, row_hash="seg-fin",
    )
    db_session.add(fin_stage)
    db_session.flush()
    db_session.add(UsaliFinancialFact(
        property_id="HISJ", pms_source="OPERA", business_date=day,
        usali_edition=12, usali_schedule_id=1,
        usali_major_category="Operated Departments", usali_sub_category="Rooms",
        usali_line_item="Room Revenue", amount=Decimal("10395.00"),
        ingest_batch_id=batch.batch_id, stage_id=fin_stage.stage_id,
    ))
    stat_stage = PmsDailyStatisticStage(
        property_id="HISJ", pms_source="OPERA", report_type="manager_flash",
        business_date=day, metric_label="Rooms Occupied", period_label="DAY",
        is_prior_year=False, value=Decimal("62"), source_file="x.pdf",
        ingest_batch_id=batch.batch_id, row_hash="seg-stat",
    )
    db_session.add(stat_stage)
    db_session.flush()
    db_session.add(UsaliStatisticFact(
        property_id="HISJ", pms_source="OPERA", business_date=day,
        metric_code="ROOMS_OCCUPIED", period="DAY", is_prior_year=False,
        value=Decimal("62"), ingest_batch_id=batch.batch_id,
        stat_stage_id=stat_stage.stat_stage_id,
    ))
    rows = [
        ("D", "Discount - D", "ROOMS", "35"), ("D", "Discount - D", "ROOM_REVENUE", "6047.33"),
        ("Y", "Long-Term - Y", "ROOMS", "27"), ("Y", "Long-Term - Y", "ROOM_REVENUE", "4347.67"),
        ("TOTAL", None, "ROOMS", "62"), ("TOTAL", None, "ROOM_REVENUE", "10395.00"),
    ]
    for code, desc, measure, value in rows:
        db_session.add(PmsDailySegmentStage(
            property_id="HISJ", pms_source="OPERA", report_type="market_stats",
            business_date=day, segment_code=code, segment_desc=desc,
            measure=measure, period_label="DAY", value=Decimal(value),
            source_file="x.pdf", ingest_batch_id=batch.batch_id,
            row_hash=f"seg-{code}-{measure}",
        ))
    db_session.add(NightAuditState(property_id="HISJ", current_business_date=day))
    db_session.commit()
    return day


def test_segment_reconciliation_pass_fail_skipped(db_session):
    from sqlalchemy import update
    from usali.models import PmsDailySegmentStage
    from usali.night_audit import segment_reconciliation

    day = _segment_world(db_session)
    r = segment_reconciliation(db_session, "HISJ", day, "OPERA")
    assert r["status"] == "pass"
    assert [row["code"] for row in r["rows"]] == ["D", "Y"]
    assert r["rows"][0]["description"] == "Discount"  # " - D" suffix stripped
    assert r["report_total_rooms"] == "62"

    db_session.execute(update(PmsDailySegmentStage)
                       .where(PmsDailySegmentStage.segment_code == "D",
                              PmsDailySegmentStage.measure == "ROOMS")
                       .values(value=Decimal("32")))
    db_session.commit()
    r = segment_reconciliation(db_session, "HISJ", day, "OPERA")
    assert r["status"] == "fail" and r["rooms_delta"] == "-3"

    assert segment_reconciliation(db_session, "HISJ", day, "CHOICEADVANTAGE") is None
    assert segment_reconciliation(
        db_session, "HISJ", date(2026, 1, 1), "OPERA")["status"] == "skipped"


def test_segments_save_updates_stage_and_repromotes(db_session, db_engine, tmp_path):
    from sqlalchemy import select, update
    from usali.models import NightAuditAdjustment, PmsDailySegmentStage, UsaliSegmentFact

    day = _segment_world(db_session)
    # Break D rooms at the stage level (32 instead of 35): sum 59 vs flash 62,
    # and the report TOTAL row (62) now disagrees with the codes too.
    db_session.execute(update(PmsDailySegmentStage)
                       .where(PmsDailySegmentStage.segment_code == "D",
                              PmsDailySegmentStage.measure == "ROOMS")
                       .values(value=Decimal("32")))
    db_session.commit()

    verifier, mint = make_authkit()
    client = _client(db_engine, tmp_path, verifier)
    headers = _admin_headers(mint, db_session)

    r = client.get("/api/properties/HISJ/night-audit", headers=headers)
    assert r.json()["segments"]["status"] == "fail"
    assert r.json()["can_roll"] is False

    r = client.post(
        "/api/properties/HISJ/night-audit/segments", headers=headers,
        json={"rows": [
            {"code": "D", "rooms": "35", "room_revenue": "6047.33"},
            {"code": "Y", "rooms": "27", "room_revenue": "4347.67"},
        ]},
    )
    assert r.status_code == 200, r.text
    assert r.json()["segments"]["status"] == "pass"

    db_session.expire_all()
    # stage corrected + logged
    adj = db_session.execute(
        select(NightAuditAdjustment)
        .where(NightAuditAdjustment.ledger_code == "MKT:D:ROOMS")
    ).scalar_one()
    assert str(adj.old_amount) == "32.0000" and str(adj.new_amount) == "35.0000"
    # facts re-promoted through the strict path: D -> TRANSIENT 35, Y -> CONTRACT 27
    facts = {
        f.usali_segment: str(f.rooms)
        for f in db_session.execute(
            select(UsaliSegmentFact).where(
                UsaliSegmentFact.property_id == "HISJ",
                UsaliSegmentFact.business_date == day,
                UsaliSegmentFact.period == "DAY",
            )
        ).scalars()
    }
    assert facts == {"TRANSIENT": "35.0000", "CONTRACT": "27.0000"}

    # Unknown code refused.
    r = client.post(
        "/api/properties/HISJ/night-audit/segments", headers=headers,
        json={"rows": [{"code": "NOPE", "rooms": "1", "room_revenue": "1"}]},
    )
    assert r.status_code == 422


# --- registry drift guards (review follow-ups) -------------------------------


def test_every_required_report_has_a_business_date_extractor():
    """REQUIRED_REPORTS and _DATE_FNS are two dicts, in two modules, that must
    agree. The upload endpoint's core guarantee is "business date == the current
    business date"; it can only check that if the report type has an extractor.

    Adding a report type to REQUIRED_REPORTS without one used to drop that check
    SILENTLY for the new type. The endpoint now refuses instead, and this test is
    what keeps that refusal unreachable.
    """
    from usali.night_audit import REQUIRED_REPORTS
    from usali.night_audit_api import _DATE_FNS

    missing = [
        (source, report_type)
        for source, reports in REQUIRED_REPORTS.items()
        for report_type, _label in reports
        if (source, report_type) not in _DATE_FNS
    ]
    assert not missing, f"no _DATE_FNS business-date extractor for: {missing}"


def test_every_required_report_has_an_ingestion_handler():
    """REQUIRED_REPORTS and ingestion._PIPELINES are the other pair of dicts
    that must agree: the night-audit upload accepts a (source, report_type) it
    lists, and process_file can only run it if _PIPELINES has a handler for
    that same key. A required report with no handler would be accepted at the
    boundary and quarantined by the pipeline, every night.
    """
    from usali.ingestion import _PIPELINES
    from usali.night_audit import REQUIRED_REPORTS

    missing = [
        (source, report_type)
        for source, reports in REQUIRED_REPORTS.items()
        for report_type, _label in reports
        if (source, report_type) not in _PIPELINES
    ]
    assert not missing, f"no ingestion handler for: {missing}"


def test_ledger_reads_are_keyed_by_pms_source(db_session):
    """A property-day can hold ledger facts from two sources: the fact table's
    uniqueness is (property_id, pms_source, business_date, ledger_code), so a PMS
    migration or an /ingest backfill produces exactly that.

    Unfiltered, `_balances` kept whichever row the database returned last, and
    `ledger_checks` gates the ROLL on the result. Plant a decoy from a second
    source whose AR close would BREAK the identity if it were read, and prove the
    property's own source is the one that counts.
    """
    from usali.models import IngestBatch, PmsLedgerBalanceStage, UsaliLedgerBalanceFact
    from usali.night_audit import _balances

    _org_and_property(db_session)
    day = date(2026, 8, 18)

    def _fact(source: str, code: str, amount: Decimal) -> None:
        batch = IngestBatch(pms_source=source, report_type="trial_balance",
                            source_file=f"{source}-{code}.pdf", file_hash=f"h-{source}-{code}")
        db_session.add(batch)
        db_session.flush()
        stage = PmsLedgerBalanceStage(
            property_id="HISJ", pms_source=source, report_type="trial_balance",
            business_date=day, ledger_label=code, kind="balance", amount=amount,
            source_file=f"{source}.pdf", row_hash=f"r-{source}-{code}",
            ingest_batch_id=batch.batch_id,
        )
        db_session.add(stage)
        db_session.flush()
        db_session.add(UsaliLedgerBalanceFact(
            property_id="HISJ", pms_source=source, business_date=day,
            ledger_code=code, ledger_name=code, kind="balance", amount=amount,
            ingest_batch_id=batch.batch_id, ledger_stage_id=stage.ledger_stage_id,
        ))

    _fact("OPERA", "AR_LEDGER", Decimal("210"))
    # Same property, same day, same ledger — a different source. Permitted by
    # the unique constraint, and the value a collapsed read might pick up.
    _fact("AUTOCLERK", "AR_LEDGER", Decimal("999999"))
    db_session.flush()

    assert _balances(db_session, "HISJ", day, "OPERA")["AR_LEDGER"] == Decimal("210")
    assert _balances(db_session, "HISJ", day, "AUTOCLERK")["AR_LEDGER"] == Decimal("999999")


def test_segment_reconciliation_is_keyed_by_pms_source(db_session):
    """The _balances scenario, for the market-code reconciliation: decoy rows
    from a SECOND source on the same property-day. An unfiltered stage scan
    would pull the decoy code into the table (and its 999 rooms into the sum);
    an unfiltered revenue reference would add the decoy Rooms fact into
    revenue_ref. Either poisons a reconciliation the ROLL gates on."""
    from usali.models import (
        IngestBatch,
        PmsDailyFinancialStage,
        PmsDailySegmentStage,
        PmsDailyStatisticStage,
        UsaliFinancialFact,
        UsaliStatisticFact,
    )
    from usali.night_audit import segment_reconciliation

    day = _segment_world(db_session)
    batch = IngestBatch(pms_source="AUTOCLERK", report_type="rate_plan",
                        source_file="decoy.pdf", file_hash="decoy-h")
    db_session.add(batch)
    db_session.flush()
    # Decoy market-code stage row (DAY, would join the table's sums).
    db_session.add(PmsDailySegmentStage(
        property_id="HISJ", pms_source="AUTOCLERK", report_type="rate_plan",
        business_date=day, segment_code="QQ", segment_desc="Decoy",
        measure="ROOMS", period_label="DAY", value=Decimal("999"),
        source_file="decoy.pdf", ingest_batch_id=batch.batch_id,
        row_hash="decoy-seg",
    ))
    # Decoy occupied-rooms reference under the second source.
    stat_stage = PmsDailyStatisticStage(
        property_id="HISJ", pms_source="AUTOCLERK", report_type="manager_report",
        business_date=day, metric_label="Rooms Occupied", period_label="DAY",
        is_prior_year=False, value=Decimal("999"), source_file="decoy.pdf",
        ingest_batch_id=batch.batch_id, row_hash="decoy-stat",
    )
    db_session.add(stat_stage)
    db_session.flush()
    db_session.add(UsaliStatisticFact(
        property_id="HISJ", pms_source="AUTOCLERK", business_date=day,
        metric_code="ROOMS_OCCUPIED", period="DAY", is_prior_year=False,
        value=Decimal("999"), ingest_batch_id=batch.batch_id,
        stat_stage_id=stat_stage.stat_stage_id,
    ))
    # Decoy Rooms revenue: revenue_ref is a SUM, so an unfiltered read adds
    # this deterministically.
    fin_stage = PmsDailyFinancialStage(
        property_id="HISJ", pms_source="AUTOCLERK", report_type="transaction_summary",
        business_date=day, pms_trx_code="9999", raw_amount=Decimal("5000.00"),
        source_file="decoy.pdf", ingest_batch_id=batch.batch_id,
        row_hash="decoy-fin",
    )
    db_session.add(fin_stage)
    db_session.flush()
    db_session.add(UsaliFinancialFact(
        property_id="HISJ", pms_source="AUTOCLERK", business_date=day,
        usali_edition=12, usali_schedule_id=1,
        usali_major_category="Operated Departments", usali_sub_category="Rooms",
        usali_line_item="Room Revenue", amount=Decimal("5000.00"),
        ingest_batch_id=batch.batch_id, stage_id=fin_stage.stage_id,
    ))
    db_session.commit()

    r = segment_reconciliation(db_session, "HISJ", day, "OPERA")
    assert r["status"] == "pass"
    assert [row["code"] for row in r["rows"]] == ["D", "Y"]  # no decoy QQ


def test_segments_save_is_confined_to_the_property(db_session, db_engine, tmp_path):
    """A sibling property staged for the SAME (source, date) with strict-
    invalid rows (a code no mapping covers): its rows must neither fail this
    property's save nor be promoted by it. Drop promote's property filter and
    the sibling's ZZ9 turns this save into a refusal."""
    from sqlalchemy import select, update
    from usali.models import IngestBatch, PmsDailySegmentStage, UsaliSegmentFact

    day = _segment_world(db_session)
    db_session.add(Property(property_id="OPRB", org_id=1, name="OPRB",
                            pms_source="OPERA"))
    batch = IngestBatch(pms_source="OPERA", report_type="market_stats",
                        source_file="sib.pdf", file_hash="sib-h")
    db_session.add(batch)
    db_session.flush()
    for code, measure, value in (
        ("ZZ9", "ROOMS", "7"), ("ZZ9", "ROOM_REVENUE", "700.00"),
        ("TOTAL", "ROOMS", "7"), ("TOTAL", "ROOM_REVENUE", "700.00"),
    ):
        db_session.add(PmsDailySegmentStage(
            property_id="OPRB", pms_source="OPERA", report_type="market_stats",
            business_date=day, segment_code=code, segment_desc=None,
            measure=measure, period_label="DAY", value=Decimal(value),
            source_file="sib.pdf", ingest_batch_id=batch.batch_id,
            row_hash=f"sib-{code}-{measure}",
        ))
    # Break D rooms so the save has something to change and re-promote.
    db_session.execute(update(PmsDailySegmentStage)
                       .where(PmsDailySegmentStage.property_id == "HISJ",
                              PmsDailySegmentStage.segment_code == "D",
                              PmsDailySegmentStage.measure == "ROOMS")
                       .values(value=Decimal("32")))
    db_session.commit()

    verifier, mint = make_authkit()
    client = _client(db_engine, tmp_path, verifier)
    headers = _admin_headers(mint, db_session)
    r = client.post(
        "/api/properties/HISJ/night-audit/segments", headers=headers,
        json={"rows": [
            {"code": "D", "rooms": "35", "room_revenue": "6047.33"},
            {"code": "Y", "rooms": "27", "room_revenue": "4347.67"},
        ]},
    )
    assert r.status_code == 200, r.text
    assert r.json()["segments"]["status"] == "pass"
    db_session.expire_all()
    promoted_props = set(db_session.execute(
        select(UsaliSegmentFact.property_id)
    ).scalars())
    assert promoted_props == {"HISJ"}  # the sibling was NOT promoted alongside


def test_segments_save_strict_refusal_is_a_422(db_session, db_engine, tmp_path):
    """The target property's OWN promote refusal is the client's problem
    statement — the corrected table violates promotion's strict rules — so it
    surfaces as a 422 carrying the underlying message, not an unhandled 500.
    And the refused save rolls back whole: no facts, stage untouched."""
    from sqlalchemy import select
    from usali.models import IngestBatch, PmsDailySegmentStage, UsaliSegmentFact

    day = _segment_world(db_session)
    batch = IngestBatch(pms_source="OPERA", report_type="market_stats",
                        source_file="zz.pdf", file_hash="zz-h")
    db_session.add(batch)
    db_session.flush()
    for measure, value in (("ROOMS", "1"), ("ROOM_REVENUE", "10.00")):
        db_session.add(PmsDailySegmentStage(
            property_id="HISJ", pms_source="OPERA", report_type="market_stats",
            business_date=day, segment_code="ZZ9", segment_desc="Unmapped - ZZ9",
            measure=measure, period_label="DAY", value=Decimal(value),
            source_file="zz.pdf", ingest_batch_id=batch.batch_id,
            row_hash=f"zz-{measure}",
        ))
    db_session.commit()

    verifier, mint = make_authkit()
    client = _client(db_engine, tmp_path, verifier)
    headers = _admin_headers(mint, db_session)
    r = client.post(
        "/api/properties/HISJ/night-audit/segments", headers=headers,
        json={"rows": [{"code": "D", "rooms": "34", "room_revenue": "6047.33"}]},
    )
    assert r.status_code == 422, r.text
    assert "ZZ9" in r.json()["detail"]
    db_session.expire_all()
    assert db_session.execute(select(UsaliSegmentFact)).first() is None
    d_rooms = db_session.execute(
        select(PmsDailySegmentStage.value).where(
            PmsDailySegmentStage.segment_code == "D",
            PmsDailySegmentStage.measure == "ROOMS",
        )
    ).scalar_one()
    assert d_rooms == Decimal("35")  # the refused edit did not stick


def test_get_or_init_state_races_to_the_existing_row(db_session, monkeypatch):
    """Two tabs issue the property's FIRST dashboard GET concurrently: both
    find no state row, both insert. Simulated by blinding the opening get once
    so the code walks the insert path against a pre-existing row — ON CONFLICT
    DO NOTHING makes the loser re-read the winner's row instead of dying on
    the duplicate PK."""
    from sqlalchemy.orm import Session as OrmSession

    _org_and_property(db_session)
    db_session.add(NightAuditState(property_id="HISJ",
                                   current_business_date=date(2026, 8, 18)))
    db_session.commit()
    prop = db_session.get(Property, "HISJ")

    real_get = OrmSession.get
    blinded = {"done": False}

    def blind_once(self, entity, ident, *args, **kwargs):
        if entity is NightAuditState and not blinded["done"]:
            blinded["done"] = True
            return None
        return real_get(self, entity, ident, *args, **kwargs)

    monkeypatch.setattr(OrmSession, "get", blind_once)
    state = get_or_init_state(db_session, prop)
    # The winner's row came back — not a freshly initialized date, and no
    # duplicate-PK error.
    assert state.current_business_date == date(2026, 8, 18)


def test_adjust_reason_is_validated_after_strip(db_session, db_engine, tmp_path):
    """min_length used to validate PRE-strip: three spaces passed the floor
    and stored an empty reason. The validator strips first, then enforces —
    and what lands in the log is the stripped value."""
    from sqlalchemy import select
    from usali.models import NightAuditAdjustment

    _ledger_world(db_session)
    verifier, mint = make_authkit()
    client = _client(db_engine, tmp_path, verifier)
    headers = _admin_headers(mint, db_session)

    r = client.post("/api/properties/HISJ/night-audit/adjust", headers=headers,
                    json={"corrected_amount": "20000.00", "reason": "   "})
    assert r.status_code == 422
    db_session.expire_all()
    assert db_session.execute(select(NightAuditAdjustment)).first() is None

    r = client.post("/api/properties/HISJ/night-audit/adjust", headers=headers,
                    json={"corrected_amount": "20000.00", "reason": "  ok!  "})
    assert r.status_code == 200, r.text
    db_session.expire_all()
    adj = db_session.execute(select(NightAuditAdjustment)).scalar_one()
    assert adj.reason == "ok!"


def test_upload_refuses_non_pdf_bytes(db_session, db_engine, tmp_path):
    """The /ingest magic-byte refusal (PDF or XLSX), mirrored — and checked
    before the inbox write, so a blob that is neither leaves nothing in the
    inbox and nothing staged."""
    from sqlalchemy import func, select
    from usali.models import PmsDailyFinancialStage

    _org_and_property(db_session)
    verifier, mint = make_authkit()
    client = _client(db_engine, tmp_path, verifier)
    headers = _admin_headers(mint, db_session)

    r = client.post(
        "/api/properties/HISJ/night-audit/upload", headers=headers,
        files={"file": ("evil.pdf", b"MZ this is not a pdf", "application/pdf")},
    )
    assert r.status_code == 422, r.text
    assert "PDF, XLSX, or XML" in r.json()["detail"]
    inbox = tmp_path / "inbox"
    assert not inbox.exists() or not any(inbox.iterdir())
    staged = db_session.execute(
        select(func.count()).select_from(PmsDailyFinancialStage)
    ).scalar_one()
    assert staged == 0


def test_pack_refuses_recognized_section_without_date_extractor(
    db_session, db_engine, tmp_path, monkeypatch
):
    """Symmetric with the single-report path's loud refusal: a recognized
    pack section whose (source, report_type) has no _DATE_FNS entry cannot be
    checked against the current business date, so the WHOLE pack refuses
    naming the section — no silent continue, nothing staged."""
    from pathlib import Path
    from sqlalchemy import func, select
    import usali.night_audit_api as api
    from usali.models import PmsDailyFinancialStage

    _seed_world(db_session)
    db_session.add(NightAuditState(property_id="STDEMO",
                                   current_business_date=date(2026, 6, 21)))
    db_session.commit()
    monkeypatch.setattr(api, "_DATE_FNS", {
        k: v for k, v in api._DATE_FNS.items()
        if k != ("CHOICEADVANTAGE", "hotel_statistics")
    })

    verifier, mint = make_authkit()
    client = _client(db_engine, tmp_path, verifier)
    headers = _admin_headers(mint, db_session)
    pack = Path("docs/reference/samples/choiceADVANTAGE - Standard Audit Pack (mock).pdf")
    r = client.post(
        "/api/properties/STDEMO/night-audit/upload", headers=headers,
        files={"file": (pack.name, pack.read_bytes(), "application/pdf")},
    )
    assert r.status_code == 500, r.text
    assert "CHOICEADVANTAGE/hotel_statistics" in r.json()["detail"]
    assert "pack section" in r.json()["detail"]
    inbox = tmp_path / "inbox"
    # The endpoint never writes the upload anywhere, so a refusal has nothing
    # to clean up: the inbox is not even created.
    assert not inbox.exists()
    staged = db_session.execute(
        select(func.count()).select_from(PmsDailyFinancialStage)
    ).scalar_one()
    assert staged == 0


def test_the_adjustment_log_is_append_only_by_grant(app_role_engine):
    """n2a0nightadjust REVOKEs UPDATE, DELETE on night_audit_adjustment from
    the app role (the g1a0glcore journal idiom). The enumerable pin — the
    test_gl_wall.test_the_append_only_revoke_covers_the_whole_journal shape —
    so a later migration re-granting either privilege fails here, not in an
    audit. has_table_privilege evaluates as the connecting role: usali_app."""
    from sqlalchemy import text

    with app_role_engine.connect() as conn:
        for priv in ("UPDATE", "DELETE"):
            assert not conn.execute(
                text("SELECT has_table_privilege('night_audit_adjustment', :p)"),
                {"p": priv},
            ).scalar_one(), f"{priv} on night_audit_adjustment was re-granted"


# --- the validator's two checks, AT THE ENDPOINT ------------------------------
# Added 2026-09-21 after review: deleting either check from
# night_audit_validation.validate_single left every other test in this file
# green, so "test_night_audit.py stays green" was not on its own a parity pin
# for the property and report-type refusals. These two are.


def test_upload_refuses_a_report_for_another_property(db_session, db_engine, tmp_path):
    from pathlib import Path
    from sqlalchemy import func, select
    from usali.models import PmsDailyStatisticStage

    _seed_world(db_session)
    verifier, mint = make_authkit()
    client = _client(db_engine, tmp_path, verifier)
    headers = _admin_headers(mint, db_session)

    # HISJ's Manager Flash, uploaded to the AutoClerk property SSSJ.
    sample = Path("docs/reference/samples/Manager Flash 07.07.2026 - Opera.pdf")
    r = client.post(
        "/api/properties/SSSJ/night-audit/upload", headers=headers,
        files={"file": (sample.name, sample.read_bytes(), "application/pdf")},
    )
    assert r.status_code == 422, r.text
    assert "report is for property" in r.json()["detail"]
    assert "HISJ" in r.json()["detail"]
    staged = db_session.execute(
        select(func.count()).select_from(PmsDailyStatisticStage)
    ).scalar_one()
    assert staged == 0


def test_upload_refuses_a_report_outside_the_nights_required_set(
    db_session, db_engine, tmp_path
):
    """The AutoClerk rate plan resolves to SSSJ, so the property check passes.
    `rate_plan` is not one of OPERA's three required reports, so the
    report-type check is what has to refuse it."""
    from pathlib import Path
    from sqlalchemy import func, select
    from usali.models import PmsDailyFinancialStage

    _seed_world(db_session)
    # SSSJ's own report, but the property row says OPERA for this upload.
    db_session.query(Property).filter(Property.property_id == "SSSJ").update(
        {"pms_source": "OPERA"}
    )
    db_session.commit()

    verifier, mint = make_authkit()
    client = _client(db_engine, tmp_path, verifier)
    headers = _admin_headers(mint, db_session)
    sample = Path("docs/reference/samples/Autoclerk - Revenue by Rate Plan 07.07.2026.pdf")
    r = client.post(
        "/api/properties/SSSJ/night-audit/upload", headers=headers,
        files={"file": (sample.name, sample.read_bytes(), "application/pdf")},
    )
    assert r.status_code == 422, r.text
    assert "is not part of this property's night audit" in r.json()["detail"]
    staged = db_session.execute(
        select(func.count()).select_from(PmsDailyFinancialStage)
    ).scalar_one()
    assert staged == 0


def test_upload_refuses_unsafe_filenames(db_session, db_engine, tmp_path):
    """The multipart filename is attacker-controlled and ends up in the
    `source_file` an ingest records, so the endpoint refuses `.`, `..` and any
    separator or NUL before it reads a byte of the payload. Cited by
    usali.intake's note on what `_attachment_name` mirrors."""
    from pathlib import Path

    from tests.test_ingestion_boundary import _assert_no_file_carries

    _seed_world(db_session)
    verifier, mint = make_authkit()
    client = _client(db_engine, tmp_path, verifier)
    headers = _admin_headers(mint, db_session)

    payload = Path("docs/reference/samples/Manager Flash 07.07.2026 - Opera.pdf").read_bytes()
    # No NUL case: the multipart encoder rewrites `\x00` to a space on the way
    # out, so it never reaches the endpoint over HTTP. The guard still names
    # it, for a caller that is not this client.
    for filename in [".", "..", "a/b.pdf", "a\\b.pdf"]:
        r = client.post(
            "/api/properties/HISJ/night-audit/upload", headers=headers,
            files={"file": (filename, payload, "application/pdf")},
        )
        assert r.status_code == 422, (filename, r.text)
        assert r.json()["detail"] == "unsafe upload filename", filename

    _assert_no_file_carries(
        payload, processed=tmp_path / "processed", failed=tmp_path / "failed",
        inbox=tmp_path / "inbox",
    )
