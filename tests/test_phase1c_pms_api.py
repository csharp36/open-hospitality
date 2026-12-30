"""Phase 1C test suite: Direct Cloud PMS API connectors (Mews & Cloudbeds).

Covers:
1. Unit tests for `MewsAdapter`, `CloudbedsAdapter`, OAuth2 code exchange and
   refresh-token rotation, exact `Decimal` sign convention, SSRF URL validation,
   secret scrubbing, and domain-tagged HMAC state isolation.
2. End-to-end Postgres + FastAPI tests running under the non-superuser
   `usali_app` role (FORCE RLS active):
   - Mews verify-before-persist, encrypted storage, zero-secret responses,
     full night-audit sync -> USALI facts + 14 KPIs + balanced GL JE +
     `NightAuditReport(intake_channel='pms_api')` + idempotent replay.
   - Cloudbeds OAuth2 authorize -> callback -> encrypted token persistence ->
     automatic refresh-token rotation during sync -> full USALI + GL promotion
     + direct API key connect & disconnect.
   - RBAC (`org_admin`, `property_gm`, `accountant`), property scoping,
     cross-org RLS isolation, error scrubbing, and support-session exclusions.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from tests.authkit import DEFAULT_ORG_ALIAS, make_authkit
from tests.grants import grant_role
from tests.orgwall import app_role_url
from usali.auth import ACTIVE_ORG_HEADER, SUPPORT_GRANT_HEADER, hash_support_secret
from usali.cloudbeds_adapter import CloudbedsAdapter, exchange_cloudbeds_code
from usali.cloudbeds_mock import CloudbedsMockState, CloudbedsMockTransport
from usali.db import make_engine, make_session_factory
from usali.gl_chart import seed_chart
from usali.integrations_api import (
    sign_state as sign_accounting_state,
    verify_state_with_provider as verify_accounting_state,
)
from usali.keycloak_admin import InMemoryKeycloakAdmin
from usali.mapping.loader import load_all_base_mappings
from usali.mapping.property_registry import ensure_default_org
from usali.mapping.schedules import seed_schedules
from usali.mews_adapter import MewsAdapter
from usali.mews_mock import MewsMockState, MewsMockTransport
from usali.models import (
    AuditEvent,
    FiscalCalendar,
    IngestBatch,
    IngestionCoverage,
    JournalEntry,
    JournalLine,
    NightAuditReport,
    Organization,
    PmsConnection,
    Property,
    SupportAccessGrant,
    UsaliFinancialFact,
    UsaliStatisticFact,
)
from usali.opener import SoftwareOpener
from usali.photo_store import InMemoryPhotoStore
from usali.pms_api import sign_cloudbeds_state, verify_cloudbeds_state
from usali.pms_provider import (
    PmsAuthError,
    PmsError,
    PmsPropertyInfo,
    PmsProvider,
    PmsSyncPayload,
    PmsTokenUpdate,
    scrub_error_text,
    validate_api_base_url,
)
from usali.server import create_app

RIVAL_ALIAS = "rival-boutique-group"
SYNC_DATE = date(2026, 8, 15)


# =============================================================================
# 1. UNIT TESTS (no DB required)
# =============================================================================


def test_mews_adapter_verify_and_fetch_sign_convention() -> None:
    state = MewsMockState()
    transport = MewsMockTransport(state)
    adapter = MewsAdapter(
        access_token=state.valid_access_token,
        client_token=state.valid_client_token,
        base_url="https://api.mews.test",
        transport=transport,
    )

    info = adapter.verify()
    assert info.external_property_id == "ent-mews-london-01"
    assert info.name == "Thames Boutique Hotel"
    assert info.currency == "GBP"
    assert info.timezone == "Europe/London"

    payload = adapter.fetch_night_audit("THAMES", SYNC_DATE)
    assert payload.pms_source == "MEWS"
    assert payload.property_id == "THAMES"
    assert payload.business_date == SYNC_DATE

    by_code = {r.pms_trx_code: r.raw_amount for r in payload.financials}
    # Revenue & tax are positive (Credits on GL posting)
    assert by_code["ROOM_REVENUE"] == Decimal("12000.0000")
    assert by_code["FB_REVENUE"] == Decimal("1850.0000")
    assert by_code["PARKING_REVENUE"] == Decimal("350.0000")
    assert by_code["OTHER_REVENUE"] == Decimal("400.0000")
    assert by_code["TAX_OCCUPANCY"] == Decimal("600.0000")
    assert by_code["TAX_SALES"] == Decimal("1425.0000")
    # Settlements MUST be negative (Debits on GL posting)
    assert by_code["PAYMENT_CARD"] == Decimal("-12500.0000")
    assert by_code["PAYMENT_CASH"] == Decimal("-900.0000")
    assert by_code["PAYMENT_BANK"] == Decimal("-1100.0000")
    assert by_code["PAYMENT_DIRECT_BILL"] == Decimal("-1500.0000")
    assert len(payload.financials) == 10

    # All 14 KPIs emitted with DAY period
    assert len(payload.statistics) == 14
    stats = {s.metric_label: s.value for s in payload.statistics}
    assert stats["Total Rooms"] == Decimal("100")
    assert stats["Rooms Available"] == Decimal("98")
    assert stats["Rooms Occupied"] == Decimal("75")
    assert stats["Arrivals"] == Decimal("20")
    assert stats["Departures"] == Decimal("18")
    assert stats["No Shows"] == Decimal("2")
    assert stats["Room Revenue"] == Decimal("12000.0000")
    assert state.valid_access_token not in payload.raw_snapshot_json
    assert state.valid_client_token not in payload.raw_snapshot_json


def test_mews_adapter_rejects_invalid_token() -> None:
    transport = MewsMockTransport(MewsMockState())
    adapter = MewsAdapter(
        access_token="wrong-token",
        client_token="mews-valid-client-token",
        base_url="https://api.mews.test",
        transport=transport,
    )
    with pytest.raises(PmsAuthError):
        adapter.verify()


def test_cloudbeds_adapter_oauth_exchange_rotation_and_sign_convention() -> None:
    cb_state = CloudbedsMockState()
    transport = CloudbedsMockTransport(cb_state)

    tokens = exchange_cloudbeds_code(
        "cb-auth-code-1",
        token_url="https://hotels.cloudbeds.test/api/v1.1/access_token",
        client_id="cb-cid",
        client_secret="cb-secret",
        redirect_uri="https://app.example.test/api/pms/cloudbeds/callback",
        transport=transport,
    )
    assert tokens.access_token == "cb-oauth-access-1"
    assert tokens.refresh_token == "cb-oauth-refresh-1"
    assert tokens.token_expires_at is not None

    # Force immediate refresh rotation via past token_expires_at
    adapter = CloudbedsAdapter(
        access_token=tokens.access_token,
        refresh_token=tokens.refresh_token,
        token_expires_at=datetime.now(UTC) - timedelta(seconds=60),
        base_url="https://api.cloudbeds.test/api/v1.2",
        token_url="https://hotels.cloudbeds.test/api/v1.1/access_token",
        client_id="cb-cid",
        client_secret="cb-secret",
        transport=transport,
    )
    info = adapter.verify()
    assert info.external_property_id == "cb-prop-4412"
    assert info.currency == "CAD"
    assert adapter.rotated_tokens is not None
    assert adapter.rotated_tokens.access_token == "cb-rotated-access-2"
    assert adapter.rotated_tokens.refresh_token == "cb-rotated-refresh-2"

    payload = adapter.fetch_night_audit("HARB", SYNC_DATE)
    assert payload.pms_source == "CLOUDBEDS"
    assert payload.token_update is not None
    assert payload.token_update.refresh_token == "cb-rotated-refresh-2"

    by_code = {r.pms_trx_code: r.raw_amount for r in payload.financials}
    assert by_code["ROOM_REVENUE"] == Decimal("8400.0000")
    assert by_code["FB_REVENUE"] == Decimal("1150.0000")
    assert by_code["PARKING_REVENUE"] == Decimal("250.0000")
    assert by_code["OTHER_REVENUE"] == Decimal("300.0000")
    assert by_code["TAX_OCCUPANCY"] == Decimal("420.0000")
    assert by_code["TAX_SALES"] == Decimal("985.0000")
    assert by_code["PAYMENT_CARD"] == Decimal("-9200.0000")
    assert by_code["PAYMENT_CASH"] == Decimal("-605.0000")
    assert by_code["PAYMENT_BANK"] == Decimal("-800.0000")
    assert by_code["PAYMENT_DIRECT_BILL"] == Decimal("-900.0000")
    assert sum(by_code.values(), Decimal("0")) == Decimal("0")
    assert len(payload.statistics) == 14


def test_validate_api_base_url_blocks_ssrf_and_cleartext_in_prod() -> None:
    assert (
        validate_api_base_url("https://api.mews.com/", is_production=True)
        == "https://api.mews.com"
    )
    assert (
        validate_api_base_url("http://127.0.0.1:9999/", is_production=False)
        == "http://127.0.0.1:9999"
    )
    for bad_prod in (
        "http://api.mews.com",
        "https://169.254.169.254/latest/meta-data",
        "https://metadata.google.internal/computeMetadata/v1",
        "https://localhost:8443",
        "https://127.0.0.1/api",
        "https://10.0.0.1/api",
        "https://user:pass@api.mews.com",
        "ftp://api.mews.com",
    ):
        with pytest.raises(ValueError):
            validate_api_base_url(bad_prod, is_production=True)

    # Metadata host is blocked even in dev
    with pytest.raises(ValueError):
        validate_api_base_url("http://169.254.169.254/latest/meta-data", is_production=False)


def test_scrub_error_text_strips_secrets_and_truncates() -> None:
    secret = "super-secret-pms-token-xyz123"
    raw = f"Auth failed with Bearer abcd1234567890 and {secret} card 4111-1111-1111-1111 " + ("x" * 600)
    cleaned = scrub_error_text(raw, secret)
    assert secret not in cleaned
    assert "abcd1234567890" not in cleaned
    assert "4111-1111-1111-1111" not in cleaned
    assert "[REDACTED]" in cleaned
    assert len(cleaned) <= 500


def test_oauth_state_domain_isolation_between_pms_and_accounting() -> None:
    pms_state = sign_cloudbeds_state(org_id=1, property_id="PROP1", subject="admin-sub")
    assert pms_state.startswith("pms_cloudbeds:")
    assert verify_cloudbeds_state(pms_state) == (1, "PROP1", "admin-sub")
    # Accounting callback MUST reject Cloudbeds PMS state immediately
    assert verify_accounting_state(pms_state) is None

    # Cloudbeds callback MUST reject accounting state immediately
    acct_state = sign_accounting_state(org_id=1, subject="admin-sub", provider="xero")
    assert verify_cloudbeds_state(acct_state) is None

    # Tampered and expired states fail closed with None
    tampered = pms_state[:-1] + ("0" if pms_state[-1] != "0" else "1")
    assert verify_cloudbeds_state(tampered) is None
    expired = sign_cloudbeds_state(
        org_id=1, property_id="PROP1", subject="admin-sub", now=1.0
    )
    assert verify_cloudbeds_state(expired) is None


# =============================================================================
# 2. FULL POSTGRES + FASTAPI INTEGRATION TESTS (FORCE RLS as usali_app)
# =============================================================================


@pytest.fixture
def pms_world(db_session: Session) -> dict[str, Any]:
    """Seed two orgs, properties with fiscal calendars, GL charts, and USALI mappings."""
    ensure_default_org(db_session)
    seed_schedules(db_session, "mapping/usali_schedules.yaml")
    load_all_base_mappings(db_session)
    seed_chart(db_session, org_id=1)

    db_session.add(
        Organization(org_id=2, name="Rival Boutique Group", kc_org_alias=RIVAL_ALIAS)
    )
    db_session.flush()
    seed_chart(db_session, org_id=2)

    db_session.add(
        Property(
            property_id="MEWS1",
            org_id=1,
            name="Thames Boutique Hotel",
            pms_source="MEWS",
            country_code="GB",
            currency="GBP",
            locale="en-GB",
            timezone="Europe/London",
        )
    )
    db_session.add(
        Property(
            property_id="CB1",
            org_id=1,
            name="Harbour View Inn",
            pms_source="CLOUDBEDS",
            country_code="CA",
            currency="CAD",
            locale="en-CA",
            timezone="America/Toronto",
        )
    )
    db_session.add(
        Property(
            property_id="RIVAL1",
            org_id=2,
            name="Rival Hotel",
            pms_source="MEWS",
            country_code="US",
            currency="USD",
            locale="en-US",
            timezone="America/New_York",
        )
    )
    db_session.flush()

    for pid, oid in (("MEWS1", 1), ("CB1", 1), ("RIVAL1", 2)):
        db_session.add(
            FiscalCalendar(
                org_id=oid,
                property_id=pid,
                calendar_type="calendar_month",
                fiscal_year_start_month=1,
            )
        )
    db_session.commit()

    grant_role(db_session, "org_admin", sub="admin-1", org_id=1)
    grant_role(db_session, "property_gm", sub="gm-mews", property_id="MEWS1", org_id=1)
    grant_role(db_session, "accountant", sub="acct-1", org_id=1)
    grant_role(db_session, "org_admin", sub="admin-2", org_id=2)

    return {"org1_props": ("MEWS1", "CB1"), "org2_props": ("RIVAL1",)}


def _build_client(
    db_url: str,
    tmp_path: Path,
    verifier: Any,
    *,
    mews_state: MewsMockState,
    cb_state: CloudbedsMockState,
    public_base_url: str = "https://portal.example.test",
    pms_provider_override: Any = None,
) -> TestClient:
    mews_transport = MewsMockTransport(mews_state)
    cb_transport = CloudbedsMockTransport(cb_state)

    def _provider_factory(
        *,
        provider: str,
        access_token: str,
        refresh_token: str | None = None,
        token_expires_at: datetime | None = None,
        external_property_id: str | None = None,
        api_base_url: str | None = None,
    ) -> PmsProvider:
        if pms_provider_override is not None:
            return pms_provider_override(
                provider=provider,
                access_token=access_token,
                refresh_token=refresh_token,
                token_expires_at=token_expires_at,
                external_property_id=external_property_id,
                api_base_url=api_base_url,
            )
        if provider == "mews":
            return MewsAdapter(
                access_token=access_token,
                client_token=mews_state.valid_client_token,
                base_url=api_base_url or "https://api.mews.test",
                external_property_id=external_property_id,
                transport=mews_transport,
            )
        return CloudbedsAdapter(
            access_token=access_token,
            refresh_token=refresh_token,
            token_expires_at=token_expires_at,
            external_property_id=external_property_id,
            base_url=api_base_url or "https://api.cloudbeds.test/api/v1.2",
            token_url="https://hotels.cloudbeds.test/api/v1.1/access_token",
            client_id="cb-cid",
            client_secret="cb-secret",
            transport=cb_transport,
        )

    def _exchange_cb(code: str) -> PmsTokenUpdate:
        return exchange_cloudbeds_code(
            code,
            token_url="https://hotels.cloudbeds.test/api/v1.1/access_token",
            client_id="cb-cid",
            client_secret="cb-secret",
            redirect_uri=f"{public_base_url}/api/pms/cloudbeds/callback",
            transport=cb_transport,
        )

    # Serve through the non-superuser `usali_app` role so FORCE RLS + grants are exercised!
    app_engine = make_engine(app_role_url(db_url))
    app = create_app(
        inbox_dir=tmp_path / "in",
        processed_dir=tmp_path / "p",
        failed_dir=tmp_path / "f",
        session_factory=make_session_factory(app_engine),
        token_verifier=verifier,
        keycloak_admin=InMemoryKeycloakAdmin(),
        photo_store=InMemoryPhotoStore(),
        opener=SoftwareOpener.generate(key_id="p1c"),
        public_base_url=public_base_url,
        pms_provider_factory=_provider_factory,
        exchange_cloudbeds_code=_exchange_cb,
    )
    return TestClient(app)


def test_mews_connect_verify_sync_gl_and_idempotent_replay(
    db_url: str, db_session: Session, tmp_path: Path, pms_world: dict[str, Any]
) -> None:
    verifier, mint = make_authkit()
    mews_state = MewsMockState()
    cb_state = CloudbedsMockState()
    client = _build_client(
        db_url, tmp_path, verifier, mews_state=mews_state, cb_state=cb_state
    )
    admin_hdrs = {
        "Authorization": f"Bearer {mint(roles=['org_admin'], sub='admin-1', organizations=[DEFAULT_ORG_ALIAS])}"
    }

    # Initially unconnected
    r0 = client.get("/api/properties/MEWS1/pms-connection", headers=admin_hdrs)
    assert r0.status_code == 200
    assert r0.json() == {"connection": None}

    # Invalid token MUST fail verify() BEFORE persisting
    r_bad = client.put(
        "/api/properties/MEWS1/pms-connection",
        json={"provider": "mews", "access_token": "bad-mews-token"},
        headers=admin_hdrs,
    )
    assert r_bad.status_code == 422
    assert "bad-mews-token" not in r_bad.text
    assert client.get("/api/properties/MEWS1/pms-connection", headers=admin_hdrs).json() == {
        "connection": None
    }

    # Valid Mews connect persists encrypted token and returns safe status
    r_save = client.put(
        "/api/properties/MEWS1/pms-connection",
        json={"provider": "mews", "access_token": mews_state.valid_access_token},
        headers=admin_hdrs,
    )
    assert r_save.status_code == 200, r_save.text
    assert mews_state.valid_access_token not in r_save.text
    conn_data = r_save.json()["connection"]
    assert set(conn_data) == {
        "property_id",
        "provider",
        "external_property_id",
        "api_base_url",
        "has_access_token",
        "has_refresh_token",
        "token_expires_at",
        "last_synced_at",
        "last_sync_business_date",
        "last_sync_status",
        "last_sync_error",
        "connected_at",
        "connected_by",
    }
    assert conn_data["property_id"] == "MEWS1"
    assert conn_data["provider"] == "mews"
    assert conn_data["external_property_id"] == "ent-mews-london-01"
    assert conn_data["has_access_token"] is True
    assert conn_data["has_refresh_token"] is False

    # Verify token is actually AES-GCM encrypted in raw DB column (not plaintext)
    raw_cipher = db_session.execute(
        text("SELECT access_token FROM pms_connection WHERE property_id = 'MEWS1'")
    ).scalar_one()
    assert raw_cipher != mews_state.valid_access_token

    # List connections endpoint exposes connection without secrets
    r_list = client.get("/api/pms/connections", headers=admin_hdrs)
    assert r_list.status_code == 200
    assert mews_state.valid_access_token not in r_list.text
    assert len(r_list.json()["connections"]) == 1

    # First sync promotes financials, 14 KPIs, balanced GL JE, and pms_api NightAuditReport
    r_sync1 = client.post(
        "/api/properties/MEWS1/pms-connection/sync",
        json={"business_date": SYNC_DATE.isoformat()},
        headers=admin_hdrs,
    )
    assert r_sync1.status_code == 200, r_sync1.text
    s1 = r_sync1.json()
    assert s1["property_id"] == "MEWS1"
    assert s1["provider"] == "mews"
    assert s1["business_date"] == SYNC_DATE.isoformat()
    assert s1["financial_rows"] == 10
    assert s1["statistic_rows"] == 14
    assert s1["promoted_facts"] == 10
    assert s1["mapping_exceptions"] == 0
    assert s1["journal_entry_id"] is not None
    assert s1["retained_report_id"] > 0
    assert s1["idempotent_replay"] is False

    # Verify DB state: facts, stats, balanced GL journal, NightAuditReport, coverage, audit
    db_session.expire_all()
    fact_count = db_session.scalar(
        select(func.count(UsaliFinancialFact.fact_id)).where(
            UsaliFinancialFact.property_id == "MEWS1",
            UsaliFinancialFact.business_date == SYNC_DATE,
        )
    )
    stat_count = db_session.scalar(
        select(func.count(UsaliStatisticFact.stat_fact_id)).where(
            UsaliStatisticFact.property_id == "MEWS1",
            UsaliStatisticFact.business_date == SYNC_DATE,
        )
    )
    assert fact_count == 10
    assert stat_count == 14

    je = db_session.get(JournalEntry, s1["journal_entry_id"])
    assert je is not None and je.posted_by == "pms_api" and je.source_type == "pms_daily"
    lines = db_session.scalars(
        select(JournalLine).where(JournalLine.entry_id == je.entry_id)
    ).all()
    debits = sum((Decimal(str(ln.amount)) for ln in lines if ln.posting == "Debit"), Decimal("0"))
    credits = sum((Decimal(str(ln.amount)) for ln in lines if ln.posting == "Credit"), Decimal("0"))
    assert debits == credits == Decimal("16625.0000")
    # Revenue 4000 is Credit, Credit Card Clearing 1100 is Debit, Guest Ledger 1210 is Debit 625
    by_acct = {(ln.account_code, ln.posting): Decimal(str(ln.amount)) for ln in lines}
    assert by_acct[("4000", "Credit")] == Decimal("12000.0000")
    assert by_acct[("1100", "Debit")] == Decimal("12500.0000")
    assert by_acct[("1210", "Debit")] == Decimal("625.0000")

    report = db_session.get(NightAuditReport, s1["retained_report_id"])
    assert report is not None
    assert report.intake_channel == "pms_api"
    assert report.pms_source == "MEWS"
    assert report.report_type == "pms_api_sync"

    cov = db_session.scalar(
        select(IngestionCoverage).where(
            IngestionCoverage.property_id == "MEWS1",
            IngestionCoverage.business_date == SYNC_DATE,
            IngestionCoverage.report_type == "pms_api_sync",
        )
    )
    assert cov is not None

    audit = db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.action == "pms_api_synced",
            AuditEvent.resource_id == "MEWS1",
        )
    )
    assert audit is not None

    # Second sync is 100% idempotent — zero duplicate rows anywhere
    r_sync2 = client.post(
        "/api/properties/MEWS1/pms-connection/sync",
        json={"business_date": SYNC_DATE.isoformat()},
        headers=admin_hdrs,
    )
    assert r_sync2.status_code == 200, r_sync2.text
    s2 = r_sync2.json()
    assert s2["idempotent_replay"] is True
    assert s2["batch_id"] == s1["batch_id"]
    assert s2["journal_entry_id"] == s1["journal_entry_id"]
    assert s2["retained_report_id"] == s1["retained_report_id"]

    db_session.expire_all()
    assert db_session.scalar(
        select(func.count(IngestBatch.batch_id)).where(IngestBatch.pms_source == "MEWS")
    ) == 1
    assert db_session.scalar(
        select(func.count(UsaliFinancialFact.fact_id)).where(UsaliFinancialFact.property_id == "MEWS1")
    ) == 10
    assert db_session.scalar(
        select(func.count(UsaliStatisticFact.stat_fact_id)).where(UsaliStatisticFact.property_id == "MEWS1")
    ) == 14
    assert db_session.scalar(
        select(func.count(JournalEntry.entry_id)).where(JournalEntry.property_id == "MEWS1")
    ) == 1
    assert db_session.scalar(
        select(func.count(NightAuditReport.report_id)).where(NightAuditReport.property_id == "MEWS1")
    ) == 1


def test_cloudbeds_oauth_callback_refresh_rotation_and_sync(
    db_url: str, db_session: Session, tmp_path: Path, pms_world: dict[str, Any]
) -> None:
    verifier, mint = make_authkit()
    mews_state = MewsMockState()
    cb_state = CloudbedsMockState()
    client = _build_client(
        db_url, tmp_path, verifier, mews_state=mews_state, cb_state=cb_state
    )
    admin_hdrs = {
        "Authorization": f"Bearer {mint(roles=['org_admin'], sub='admin-1', organizations=[DEFAULT_ORG_ALIAS])}"
    }

    # 1. Authorize URL carries domain-tagged pms_cloudbeds state
    r_auth = client.get(
        "/api/properties/CB1/pms-connection/authorize", headers=admin_hdrs
    )
    assert r_auth.status_code == 200, r_auth.text
    auth_url = r_auth.json()["url"]
    qs = parse_qs(urlsplit(auth_url).query)
    state_param = qs["state"][0]
    assert state_param.startswith("pms_cloudbeds:")
    assert verify_accounting_state(state_param) is None

    # 2. Tampered state and accounting state are rejected with 302 error redirect
    r_tamper = client.get(
        "/api/pms/cloudbeds/callback",
        params={"code": "cb-auth-code-1", "state": state_param[:-1] + "z"},
        follow_redirects=False,
    )
    assert r_tamper.status_code == 302
    assert "pms_error=" in r_tamper.headers["location"]

    acct_state = sign_accounting_state(org_id=1, subject="admin-1", provider="qbo")
    r_cross = client.get(
        "/api/pms/cloudbeds/callback",
        params={"code": "cb-auth-code-1", "state": acct_state},
        follow_redirects=False,
    )
    assert r_cross.status_code == 302
    assert "pms_error=" in r_cross.headers["location"]

    # 3. Valid callback exchanges code, verifies hotel, persists encrypted tokens, redirects 302
    r_cb = client.get(
        "/api/pms/cloudbeds/callback",
        params={"code": "cb-auth-code-1", "state": state_param},
        follow_redirects=False,
    )
    assert r_cb.status_code == 302
    assert (
        r_cb.headers["location"]
        == "https://portal.example.test/property-config?pms_connected=cloudbeds&property=CB1"
    )

    r_get = client.get("/api/properties/CB1/pms-connection", headers=admin_hdrs)
    assert r_get.status_code == 200
    conn_json = r_get.json()["connection"]
    assert conn_json["provider"] == "cloudbeds"
    assert conn_json["external_property_id"] == "cb-prop-4412"
    assert conn_json["has_access_token"] is True
    assert conn_json["has_refresh_token"] is True
    assert "cb-oauth-access-1" not in r_get.text
    assert "cb-oauth-refresh-1" not in r_get.text

    # 4. Expire token_expires_at in DB to force refresh-token rotation during sync
    conn_row = db_session.scalar(
        select(PmsConnection).where(PmsConnection.property_id == "CB1")
    )
    assert conn_row is not None
    assert conn_row.access_token == "cb-oauth-access-1"
    assert conn_row.refresh_token == "cb-oauth-refresh-1"
    conn_row.token_expires_at = datetime.now(UTC) - timedelta(minutes=5)
    db_session.commit()

    # 5. Sync rotates tokens, persists rotated tokens, and promotes financials + KPIs + GL JE
    r_sync = client.post(
        "/api/properties/CB1/pms-connection/sync",
        json={"business_date": SYNC_DATE.isoformat()},
        headers=admin_hdrs,
    )
    assert r_sync.status_code == 200, r_sync.text
    res = r_sync.json()
    assert res["provider"] == "cloudbeds"
    assert res["financial_rows"] == 10
    assert res["statistic_rows"] == 14
    assert res["promoted_facts"] == 10
    assert res["mapping_exceptions"] == 0
    assert res["journal_entry_id"] is not None
    assert res["idempotent_replay"] is False

    db_session.expire_all()
    refreshed = db_session.scalar(
        select(PmsConnection).where(PmsConnection.property_id == "CB1")
    )
    assert refreshed is not None
    assert refreshed.access_token == "cb-rotated-access-2"
    assert refreshed.refresh_token == "cb-rotated-refresh-2"
    assert refreshed.last_sync_status == "ok"

    # 6. Direct API-key connect & disconnect
    r_direct = client.put(
        "/api/properties/CB1/pms-connection",
        json={
            "provider": "cloudbeds",
            "access_token": "cb-access-token-1",
            "external_property_id": "cb-prop-4412",
        },
        headers=admin_hdrs,
    )
    assert r_direct.status_code == 200
    assert r_direct.json()["connection"]["has_refresh_token"] is False

    r_del = client.delete("/api/properties/CB1/pms-connection", headers=admin_hdrs)
    assert r_del.status_code == 200
    assert r_del.json() == {"disconnected": True, "property_id": "CB1"}
    assert client.get("/api/properties/CB1/pms-connection", headers=admin_hdrs).json() == {
        "connection": None
    }


def test_rbac_cross_org_support_exclusion_and_error_scrubbing(
    db_url: str, db_session: Session, tmp_path: Path, pms_world: dict[str, Any]
) -> None:
    verifier, mint = make_authkit()
    mews_state = MewsMockState()
    cb_state = CloudbedsMockState()
    client = _build_client(
        db_url, tmp_path, verifier, mews_state=mews_state, cb_state=cb_state
    )

    admin1 = {
        "Authorization": f"Bearer {mint(roles=['org_admin'], sub='admin-1', organizations=[DEFAULT_ORG_ALIAS])}"
    }
    gm_mews = {
        "Authorization": f"Bearer {mint(roles=['property_gm'], sub='gm-mews', organizations=[DEFAULT_ORG_ALIAS])}"
    }
    acct1 = {
        "Authorization": f"Bearer {mint(roles=['accountant'], sub='acct-1', organizations=[DEFAULT_ORG_ALIAS])}"
    }
    admin2 = {
        "Authorization": f"Bearer {mint(roles=['org_admin'], sub='admin-2', organizations=[RIVAL_ALIAS])}",
        ACTIVE_ORG_HEADER: RIVAL_ALIAS,
    }

    # Connect MEWS1 as org1 admin
    assert (
        client.put(
            "/api/properties/MEWS1/pms-connection",
            json={"provider": "mews", "access_token": mews_state.valid_access_token},
            headers=admin1,
        ).status_code
        == 200
    )

    # Accountant: can read, CANNOT mutate or sync
    assert client.get("/api/pms/connections", headers=acct1).status_code == 200
    assert client.get("/api/properties/MEWS1/pms-connection", headers=acct1).status_code == 200
    assert (
        client.put(
            "/api/properties/MEWS1/pms-connection",
            json={"provider": "mews", "access_token": mews_state.valid_access_token},
            headers=acct1,
        ).status_code
        == 403
    )
    assert client.delete("/api/properties/MEWS1/pms-connection", headers=acct1).status_code == 403
    assert client.get("/api/properties/MEWS1/pms-connection/authorize", headers=acct1).status_code == 403
    assert client.post("/api/properties/MEWS1/pms-connection/sync", headers=acct1).status_code == 403

    # Property GM for MEWS1: can sync MEWS1 (even with empty body -> defaults yesterday),
    # sees ONLY MEWS1 in list, CANNOT save/delete/authorize or touch CB1
    assert client.get("/api/pms/connections", headers=gm_mews).json()["connections"][0]["property_id"] == "MEWS1"
    assert client.get("/api/properties/CB1/pms-connection", headers=gm_mews).status_code == 403
    assert (
        client.put(
            "/api/properties/MEWS1/pms-connection",
            json={"provider": "mews", "access_token": mews_state.valid_access_token},
            headers=gm_mews,
        ).status_code
        == 403
    )
    assert client.delete("/api/properties/MEWS1/pms-connection", headers=gm_mews).status_code == 403
    assert client.get("/api/properties/MEWS1/pms-connection/authorize", headers=gm_mews).status_code == 403
    assert client.post("/api/properties/CB1/pms-connection/sync", headers=gm_mews).status_code == 403
    r_gm_sync = client.post("/api/properties/MEWS1/pms-connection/sync", headers=gm_mews)
    assert r_gm_sync.status_code == 200

    # Cross-org isolation: Org 2 admin cannot read/write/sync Org 1's MEWS1
    assert client.get("/api/pms/connections", headers=admin2).json() == {"connections": []}
    assert client.get("/api/properties/MEWS1/pms-connection", headers=admin2).status_code == 403
    assert (
        client.put(
            "/api/properties/MEWS1/pms-connection",
            json={"provider": "mews", "access_token": mews_state.valid_access_token},
            headers=admin2,
        ).status_code
        == 403
    )
    assert client.delete("/api/properties/MEWS1/pms-connection", headers=admin2).status_code == 403
    assert client.get("/api/properties/MEWS1/pms-connection/authorize", headers=admin2).status_code == 403
    assert client.post("/api/properties/MEWS1/pms-connection/sync", headers=admin2).status_code == 403

    # Support-session exclusion (even with scope='read_write'):
    # GET reads allowed; authorize + PUT/DELETE/POST sync MUST be 403!
    support_secret = "support-session-secret-phase1c"
    db_session.add(
        SupportAccessGrant(
            org_id=1,
            code_hash=hash_support_secret("one-time-code-phase1c"),
            scope="read_write",
            reason="Diagnosing PMS sync",
            created_by_subject="admin-1",
            created_by_username="admin1",
            expires_at=datetime.now(UTC) + timedelta(hours=1),
            redeemed_at=datetime.now(UTC),
            redeemed_by_subject="sup-eng-1",
            redeemed_by_username="support1",
            session_token_hash=hash_support_secret(support_secret),
        )
    )
    db_session.commit()
    support_hdrs = {
        "Authorization": f"Bearer {mint(roles=['platform_support'], sub='sup-eng-1', organizations=[])}",
        SUPPORT_GRANT_HEADER: f"{DEFAULT_ORG_ALIAS}.{support_secret}",
    }
    assert client.get("/api/pms/connections", headers=support_hdrs).status_code == 200
    assert client.get("/api/properties/MEWS1/pms-connection", headers=support_hdrs).status_code == 200
    assert client.get("/api/properties/MEWS1/pms-connection/authorize", headers=support_hdrs).status_code == 403
    assert (
        client.put(
            "/api/properties/MEWS1/pms-connection",
            json={"provider": "mews", "access_token": mews_state.valid_access_token},
            headers=support_hdrs,
        ).status_code
        == 403
    )
    assert client.delete("/api/properties/MEWS1/pms-connection", headers=support_hdrs).status_code == 403
    assert client.post("/api/properties/MEWS1/pms-connection/sync", headers=support_hdrs).status_code == 403

    # Sync error scrubbing: secret echoed in provider exception NEVER lands in last_sync_error
    class _LeakingProvider:
        provider_name = "mews"
        pms_source = "MEWS"

        def verify(self) -> PmsPropertyInfo:
            return PmsPropertyInfo(external_property_id="x", name="X")

        def fetch_night_audit(self, property_id: str, business_date: date) -> PmsSyncPayload:
            raise PmsError(
                f"upstream rejected Bearer {mews_state.valid_access_token} token={mews_state.valid_access_token}",
                status_code=500,
                provider="Mews",
            )

    err_client = _build_client(
        db_url,
        tmp_path,
        verifier,
        mews_state=mews_state,
        cb_state=cb_state,
        pms_provider_override=lambda **_kw: _LeakingProvider(),
    )
    r_err = err_client.post(
        "/api/properties/MEWS1/pms-connection/sync",
        json={"business_date": SYNC_DATE.isoformat()},
        headers=admin1,
    )
    assert r_err.status_code == 502
    assert mews_state.valid_access_token not in r_err.text
    r_after = err_client.get("/api/properties/MEWS1/pms-connection", headers=admin1)
    assert r_after.status_code == 200
    conn_after = r_after.json()["connection"]
    assert conn_after["last_sync_status"] == "error"
    assert conn_after["last_sync_error"] is not None
    assert mews_state.valid_access_token not in conn_after["last_sync_error"]
    assert "[REDACTED]" in conn_after["last_sync_error"]
