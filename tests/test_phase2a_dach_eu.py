"""Phase 2A test suite: Wave 2 DACH/EU Pack (Apaleo PMS + Enable Banking & TrueLayer).

Covers:
1. Unit tests (no DB):
   - ApaleoAdapter verify (explicit & discovered), night-audit pull, exact Decimal
     sign convention (positive revenue/tax, negative settlements), 14 KPIs,
     OAuth2 code exchange, refresh-token rotation, and direct Bearer auth.
   - Domain-tagged `pms_apaleo:` HMAC state isolation vs Cloudbeds & QBO/Xero.
   - EnableBankingAdapter (EU/DACH PSD2/FinTS): auth_url, last-4 mask privacy
     (no full IBAN per ADR-012 §1), CRDT/DBIT canonical signs, session revoke.
   - TrueLayerAdapter (UK/EU Open Banking): read-only scopes (never `payments`),
     last-4 mask privacy (no full account number/sort code/IBAN), CREDIT/DEBIT
     canonical signs, consent revoke.
2. Postgres + FastAPI integration tests under non-superuser `usali_app` (FORCE RLS):
   - Apaleo OAuth2 authorize -> callback -> encrypted tokens -> refresh rotation
     on sync -> USALI facts + 14 KPIs + balanced GL JE + NightAuditReport
     (intake_channel='pms_api') + 100% idempotent replay + direct Bearer connect.
   - Multi-provider `/api/bank/providers`, `/api/bank/link-token?provider=...`,
     `/api/bank/connections`, provider-dispatched `/sync` & `DELETE` (including
     404-before-dispatch, 503-when-unconfigured, revocation-before-delete).
   - Alembic `f2f0apaleo` upgrade/downgrade round-trip with `'apaleo'` rows present.
"""

from __future__ import annotations

import os
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session
from testcontainers.postgres import PostgresContainer

from tests.authkit import DEFAULT_ORG_ALIAS, make_authkit
from tests.grants import grant_role
from tests.orgwall import app_role_url, ensure_app_role, ensure_provisioner_role
from usali.apaleo_adapter import ApaleoAdapter, exchange_apaleo_code
from usali.apaleo_mock import ApaleoMockState, ApaleoMockTransport
from usali.auth import ACTIVE_ORG_HEADER, SUPPORT_GRANT_HEADER, hash_support_secret
from usali.bank_provider import BankProviderError
from usali.db import make_engine, make_session_factory
from usali.enable_banking_adapter import EnableBankingAdapter
from usali.enable_banking_mock import (
    EnableBankingMockState,
    create_enable_banking_mock_app,
)
from usali.gl_chart import seed_chart
from usali.integrations_api import (
    sign_state as sign_accounting_state,
)
from usali.integrations_api import (
    verify_state_with_provider as verify_accounting_state,
)
from usali.keycloak_admin import InMemoryKeycloakAdmin
from usali.mapping.loader import load_all_base_mappings
from usali.mapping.property_registry import ensure_default_org
from usali.mapping.schedules import seed_schedules
from usali.models import (
    BankAccount,
    BankConnection,
    BankTransaction,
    FiscalCalendar,
    JournalEntry,
    JournalLine,
    NightAuditReport,
    PmsConnection,
    Property,
    SupportAccessGrant,
    UsaliFinancialFact,
    UsaliStatisticFact,
)
from usali.opener import SoftwareOpener
from usali.photo_store import InMemoryPhotoStore
from usali.plaid_adapter import PlaidAdapter
from usali.plaid_mock import PlaidMockState, create_plaid_mock_app
from usali.pms_api import (
    sign_apaleo_state,
    sign_cloudbeds_state,
    verify_apaleo_state,
    verify_cloudbeds_state,
)
from usali.pms_provider import PmsAuthError, PmsProvider, PmsTokenUpdate
from usali.server import create_app
from usali.truelayer_adapter import TRUELAYER_SCOPES, TrueLayerAdapter
from usali.truelayer_mock import TrueLayerMockState, create_truelayer_mock_app

os.environ.setdefault("TESTCONTAINERS_RYUK_DISABLED", "true")

SYNC_DATE = date(2026, 8, 15)


# =============================================================================
# 1. UNIT TESTS (no DB required)
# =============================================================================


def test_apaleo_adapter_verify_fetch_and_oauth_rotation() -> None:
    state = ApaleoMockState()
    transport = ApaleoMockTransport(state)

    # 1) OAuth2 authorization_code exchange
    tokens = exchange_apaleo_code(
        "apaleo-auth-code-1",
        token_url="https://identity.apaleo.test/connect/token",
        client_id="oh-client",
        client_secret="oh-secret",
        redirect_uri="https://app.example.test/api/pms/apaleo/callback",
        transport=transport,
    )
    assert tokens.access_token.startswith("apaleo-oauth-access-")
    assert tokens.refresh_token is not None
    assert tokens.refresh_token.startswith("apaleo-oauth-refresh-")

    # 2) Verify with auto-discovery (no external_property_id provided)
    adapter = ApaleoAdapter(
        access_token=tokens.access_token,
        refresh_token=tokens.refresh_token,
        token_expires_at=datetime.now(UTC) - timedelta(seconds=10),  # force proactive refresh!
        base_url="https://api.apaleo.test",
        token_url="https://identity.apaleo.test/connect/token",
        client_id="oh-client",
        client_secret="oh-secret",
        transport=transport,
    )
    info = adapter.verify()
    assert info.external_property_id == "MUC1"
    assert info.name == "Alpenblick Hotel München"
    assert info.currency == "EUR"
    assert info.timezone == "Europe/Berlin"
    assert adapter.rotated_tokens is not None
    assert adapter.rotated_tokens.access_token.startswith("apaleo-rotated-access-")

    # 3) Night audit fetch -> exact Decimal signs + 14 KPIs
    payload = adapter.fetch_night_audit("MUC1", SYNC_DATE)
    assert payload.pms_source == "APALEO"
    assert payload.property_id == "MUC1"
    assert payload.business_date == SYNC_DATE
    assert payload.token_update is not None

    by_code = {r.pms_trx_code: r.raw_amount for r in payload.financials}
    # Revenues & taxes MUST be positive (GL Credits)
    assert by_code["ROOM_REVENUE"] == Decimal("9600.0000")
    assert by_code["FB_REVENUE"] == Decimal("1400.0000")
    assert by_code["PARKING_REVENUE"] == Decimal("300.0000")
    assert by_code["OTHER_REVENUE"] == Decimal("200.0000")
    assert by_code["TAX_OCCUPANCY"] == Decimal("480.0000")
    assert by_code["TAX_SALES"] == Decimal("1020.0000")
    # Settlements MUST be negative (GL Debits)
    assert by_code["PAYMENT_CARD"] == Decimal("-10100.0000")
    assert by_code["PAYMENT_CASH"] == Decimal("-850.0000")
    assert by_code["PAYMENT_BANK"] == Decimal("-1150.0000")
    assert by_code["PAYMENT_DIRECT_BILL"] == Decimal("-900.0000")
    # Exact zero net balance
    assert sum(by_code.values(), Decimal("0")) == Decimal("0.0000")

    stats_by_label = {s.metric_label: s.value for s in payload.statistics}
    assert len(stats_by_label) == 14
    assert stats_by_label["Total Rooms"] == Decimal("50")
    assert stats_by_label["Rooms Available"] == Decimal("50")
    assert stats_by_label["Rooms Occupied"] == Decimal("40")
    assert stats_by_label["Occupancy %"] == Decimal("80.00")
    assert stats_by_label["ADR"] == Decimal("240.00")
    assert stats_by_label["RevPAR"] == Decimal("192.00")
    assert stats_by_label["Arrivals"] == Decimal("12")
    assert stats_by_label["Departures"] == Decimal("10")
    assert stats_by_label["No Shows"] == Decimal("1")
    assert stats_by_label["In-House Guests"] == Decimal("52")


def test_apaleo_direct_bearer_and_bad_token_rejected() -> None:
    state = ApaleoMockState()
    transport = ApaleoMockTransport(state)

    direct = ApaleoAdapter(
        access_token="apaleo-access-token-1",
        external_property_id="MUC1",
        base_url="https://api.apaleo.test",
        transport=transport,
    )
    info = direct.verify()
    assert info.external_property_id == "MUC1"

    bad = ApaleoAdapter(
        access_token="invalid-apaleo-token",
        external_property_id="MUC1",
        base_url="https://api.apaleo.test",
        transport=transport,
    )
    with pytest.raises(PmsAuthError):
        bad.verify()


def test_apaleo_hmac_state_domain_isolation() -> None:
    apaleo_state = sign_apaleo_state(org_id=3, property_id="MUC1", subject="admin-de")
    assert apaleo_state.startswith("pms_apaleo:")
    assert verify_apaleo_state(apaleo_state) == (3, "MUC1", "admin-de")

    # Cross-callback isolation: rejected by Cloudbeds and accounting OAuth callbacks
    assert verify_cloudbeds_state(apaleo_state) is None
    assert verify_accounting_state(apaleo_state) is None

    # Reverse isolation: Cloudbeds & QBO states rejected by Apaleo callback
    cb_state = sign_cloudbeds_state(org_id=3, property_id="MUC1", subject="admin-de")
    qbo_state = sign_accounting_state(org_id=3, subject="admin-de", provider="qbo")
    assert verify_apaleo_state(cb_state) is None
    assert verify_apaleo_state(qbo_state) is None

    # Expired state rejected
    expired = sign_apaleo_state(
        org_id=3, property_id="MUC1", subject="admin-de", now=1000.0
    )
    assert verify_apaleo_state(expired) is None


def test_enable_banking_adapter_privacy_signs_and_revocation() -> None:
    st = EnableBankingMockState()
    mock_app = create_enable_banking_mock_app(st)
    tc = TestClient(mock_app)
    adapter = EnableBankingAdapter(
        base_url="http://enablebanking.mock",
        app_id="eb-app-mock",
        private_key="eb-key-mock",
        redirect_url="https://app.example.test/bank",
        transport=tc._transport,
    )

    link = adapter.create_link_token(
        client_user_id="admin-de", country_codes=["AT", "DE"], language="de-AT"
    )
    assert link.link_token.startswith("eb-auth-")
    assert link.auth_url is not None and "country=AT" in link.auth_url
    assert st.auth_requests[0]["aspsp"]["country"] == "AT"
    assert st.auth_requests[0]["language"] == "de"

    exch = adapter.exchange_public_token("eb-code-consent-1")
    assert exch.access_token.startswith("eb-sess-")
    assert "***" in repr(exch) and exch.access_token not in repr(exch)

    accounts = adapter.get_accounts(exch.access_token)
    assert len(accounts) == 2
    assert accounts[0].external_account_id == "eb-acct-de-01"
    assert accounts[0].mask == "3000"
    assert accounts[0].currency == "EUR"
    assert accounts[0].current_balance == Decimal("62450.00")
    assert accounts[1].mask == "9890"
    # ADR-012 §1: full IBAN NEVER stored or exposed
    for acct in accounts:
        assert acct.mask is None or len(acct.mask) <= 4
        assert "DE89" not in acct.external_account_id
        assert "DE89" not in acct.name
        assert "DE12" not in acct.external_account_id

    page = adapter.sync_transactions(exch.access_token)
    by_id = {t.external_txn_id: t for t in page.added}
    assert by_id["eb-txn-card-01"].amount == Decimal("2450.00")  # CRDT -> positive
    assert by_id["eb-txn-ota-02"].amount == Decimal("1320.50")  # CRDT -> positive
    assert by_id["eb-txn-linen-03"].amount == Decimal("-410.25")  # DBIT -> negative
    assert by_id["eb-txn-payroll-04"].amount == Decimal("-5800.00")  # DBIT -> negative
    assert all(t.currency == "EUR" for t in page.added)

    # ADR-012 §2: revoke session invalidates subsequent reads
    adapter.remove_item(exch.access_token)
    assert exch.access_token in st.revoked_sessions
    with pytest.raises(BankProviderError):
        adapter.get_accounts(exch.access_token)


def test_truelayer_adapter_scopes_privacy_signs_and_revocation() -> None:
    assert "payments" not in TRUELAYER_SCOPES
    st = TrueLayerMockState()
    mock_app = create_truelayer_mock_app(st)
    tc = TestClient(mock_app)
    adapter = TrueLayerAdapter(
        base_url="http://truelayer.mock",
        auth_url="http://truelayer.mock",
        client_id="tl-client-mock",
        client_secret="tl-secret-mock",
        redirect_uri="https://app.example.test/bank",
        transport=tc._transport,
    )

    link = adapter.create_link_token(
        client_user_id="admin-uk", country_codes=["GB", "IE"], language="en-GB"
    )
    assert link.auth_url is not None
    qs = parse_qs(urlsplit(link.auth_url).query)
    assert "payments" not in qs["scope"][0]
    assert "transactions" in qs["scope"][0]
    assert "uk-ob-all" in qs["providers"][0]

    exch = adapter.exchange_public_token("tl-code-uk-1")
    assert exch.access_token.startswith("tl-access-")
    assert "Barclays" in exch.institution_name
    assert "***" in repr(exch) and exch.access_token not in repr(exch)

    accounts = adapter.get_accounts(exch.access_token)
    assert len(accounts) == 1
    assert accounts[0].external_account_id == "tl-acct-uk-01"
    assert accounts[0].mask == "5678"
    assert accounts[0].currency == "GBP"
    assert accounts[0].current_balance == Decimal("34800.00")
    # ADR-012 §1: full UK account number, sort code, and IBAN NEVER exposed
    assert "12345678" not in accounts[0].name
    assert "20-00-00" not in accounts[0].name
    assert "GB29" not in accounts[0].name

    page = adapter.sync_transactions(exch.access_token)
    by_id = {t.external_txn_id: t for t in page.added}
    assert by_id["tl-txn-card-01"].amount == Decimal("1890.00")  # CREDIT -> positive
    assert by_id["tl-txn-ota-02"].amount == Decimal("960.00")  # CREDIT -> positive
    assert by_id["tl-txn-paye-03"].amount == Decimal("-3150.00")  # DEBIT -> negative
    assert by_id["tl-txn-linen-04"].amount == Decimal("-285.50")  # DEBIT -> negative
    assert all(t.currency == "GBP" for t in page.added)

    adapter.remove_item(exch.access_token)
    assert exch.access_token in st.revoked_tokens
    with pytest.raises(BankProviderError):
        adapter.get_accounts(exch.access_token)


# =============================================================================
# 2. POSTGRES + FASTAPI INTEGRATION TESTS (usali_app FORCE RLS)
# =============================================================================


def _seed_dach_world(db_session: Session) -> None:
    ensure_default_org(db_session)
    seed_schedules(db_session, "mapping/usali_schedules.yaml")
    load_all_base_mappings(db_session)
    seed_chart(db_session, org_id=1)

    db_session.add(
        Property(
            property_id="MUC1",
            org_id=1,
            name="Alpenblick Hotel München",
            pms_source="APALEO",
            country_code="DE",
            currency="EUR",
            locale="de-DE",
            timezone="Europe/Berlin",
            created_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
    )
    db_session.add(
        Property(
            property_id="VIE1",
            org_id=1,
            name="Ringstraße Boutique Wien",
            pms_source="APALEO",
            country_code="AT",
            currency="EUR",
            locale="de-AT",
            timezone="Europe/Vienna",
            created_at=datetime(2026, 1, 2, tzinfo=UTC),
        )
    )
    db_session.add(
        Property(
            property_id="ZRH1",
            org_id=1,
            name="Seeblick Hotel Zürich",
            pms_source="APALEO",
            country_code="CH",
            currency="CHF",
            locale="de-CH",
            timezone="Europe/Zurich",
            created_at=datetime(2026, 1, 3, tzinfo=UTC),
        )
    )
    db_session.flush()
    db_session.add(
        FiscalCalendar(
            property_id="MUC1",
            org_id=1,
            calendar_type="calendar_month",
            fiscal_year_start_month=1,
            week_start_weekday=None,
        )
    )
    db_session.commit()


def _make_apaleo_client(
    db_url: str,
    tmp_path: Path,
    apaleo_state: ApaleoMockState,
) -> tuple[TestClient, Any]:
    app_engine = make_engine(app_role_url(db_url))
    app_factory = make_session_factory(app_engine)
    verifier, mint = make_authkit()
    apaleo_transport = ApaleoMockTransport(apaleo_state)

    def _build_provider(
        *,
        provider: str,
        access_token: str,
        refresh_token: str | None = None,
        token_expires_at: datetime | None = None,
        external_property_id: str | None = None,
        api_base_url: str | None = None,
    ) -> PmsProvider:
        if provider == "apaleo":
            return ApaleoAdapter(
                access_token=access_token,
                refresh_token=refresh_token,
                token_expires_at=token_expires_at,
                external_property_id=external_property_id,
                base_url=api_base_url or "https://api.apaleo.test",
                token_url="https://identity.apaleo.test/connect/token",
                client_id="oh-apaleo-client",
                client_secret="oh-apaleo-secret",
                transport=apaleo_transport,
            )
        raise ValueError(f"unexpected provider {provider!r}")

    def _exchange_apaleo(code: str) -> PmsTokenUpdate:
        return exchange_apaleo_code(
            code,
            token_url="https://identity.apaleo.test/connect/token",
            client_id="oh-apaleo-client",
            client_secret="oh-apaleo-secret",
            redirect_uri="https://app.example.test/api/pms/apaleo/callback",
            transport=apaleo_transport,
        )

    app = create_app(
        inbox_dir=tmp_path / "inbox",
        processed_dir=tmp_path / "processed",
        failed_dir=tmp_path / "failed",
        session_factory=app_factory,
        token_verifier=verifier,
        keycloak_admin=InMemoryKeycloakAdmin(),
        photo_store=InMemoryPhotoStore(),
        opener=SoftwareOpener.generate(key_id="test-1"),
        public_base_url="https://app.example.test",
        pms_provider_factory=_build_provider,
        exchange_apaleo_code=_exchange_apaleo,
    )
    return TestClient(app), mint


def _hdr(
    mint: Any,
    db_session: Session,
    *,
    role: str,
    sub: str,
    org_id: int = 1,
    org_alias: str = DEFAULT_ORG_ALIAS,
) -> dict[str, str]:
    grant_role(db_session, role, sub=sub, org_id=org_id)
    tok = mint(roles=[role], sub=sub, organizations=[org_alias])
    return {"Authorization": f"Bearer {tok}", ACTIVE_ORG_HEADER: org_alias}


def test_apaleo_oauth_callback_rotation_sync_gl_and_idempotency(
    db_url: str, db_session: Session, tmp_path: Path
) -> None:
    _seed_dach_world(db_session)
    apaleo_state = ApaleoMockState()
    client, mint = _make_apaleo_client(db_url, tmp_path, apaleo_state)
    admin_h = _hdr(mint, db_session, role="org_admin", sub="dach-admin")

    # 1) Default authorize URL stays Cloudbeds for backwards compatibility
    r_default = client.get("/api/properties/MUC1/pms-connection/authorize", headers=admin_h)
    assert r_default.status_code == 200
    assert "cloudbeds" in r_default.json()["url"]

    # 2) Apaleo authorize URL uses pms_apaleo: domain-tagged HMAC state
    r_auth = client.get(
        "/api/properties/MUC1/pms-connection/authorize?provider=apaleo",
        headers=admin_h,
    )
    assert r_auth.status_code == 200
    auth_url = r_auth.json()["url"]
    assert "identity.apaleo.com/connect/authorize" in auth_url
    parsed_qs = parse_qs(urlsplit(auth_url).query)
    state_param = parsed_qs["state"][0]
    assert state_param.startswith("pms_apaleo:")
    assert parsed_qs["redirect_uri"][0] == "https://app.example.test/api/pms/apaleo/callback"

    # 3) Cloudbeds callback MUST reject Apaleo state; Apaleo callback MUST reject Cloudbeds state
    r_wrong1 = client.get(
        "/api/pms/cloudbeds/callback",
        params={"code": "cb-code", "state": state_param},
        follow_redirects=False,
    )
    assert r_wrong1.status_code == 302
    assert "pms_error=" in r_wrong1.headers["location"]

    cb_state = sign_cloudbeds_state(org_id=1, property_id="MUC1", subject="dach-admin")
    r_wrong2 = client.get(
        "/api/pms/apaleo/callback",
        params={"code": "apaleo-auth-code-1", "state": cb_state},
        follow_redirects=False,
    )
    assert r_wrong2.status_code == 302
    assert "pms_error=" in r_wrong2.headers["location"]

    # 4) Valid Apaleo OAuth2 callback persists encrypted tokens and redirects cleanly
    r_cb = client.get(
        "/api/pms/apaleo/callback",
        params={"code": "apaleo-auth-code-1", "state": state_param},
        follow_redirects=False,
    )
    assert r_cb.status_code == 302
    assert (
        r_cb.headers["location"]
        == "https://app.example.test/property-config?pms_connected=apaleo&property=MUC1"
    )

    # Status endpoint reports provider='apaleo' and NEVER leaks tokens
    r_status = client.get("/api/properties/MUC1/pms-connection", headers=admin_h)
    assert r_status.status_code == 200
    conn_json = r_status.json()["connection"]
    assert conn_json["provider"] == "apaleo"
    assert conn_json["external_property_id"] == "MUC1"
    assert conn_json["has_access_token"] is True
    assert conn_json["has_refresh_token"] is True
    assert "access_token" not in conn_json
    assert "refresh_token" not in conn_json

    # Verify DB stores ciphertext (not plaintext) and force expiry to trigger rotation during sync
    raw_tok = db_session.execute(
        text("SELECT access_token, refresh_token FROM pms_connection WHERE property_id = 'MUC1'")
    ).one()
    assert "apaleo-oauth-access-" not in str(raw_tok[0])
    assert "apaleo-oauth-refresh-" not in str(raw_tok[1])

    conn_row = db_session.scalar(
        select(PmsConnection).where(PmsConnection.property_id == "MUC1")
    )
    assert conn_row is not None
    old_refresh = conn_row.refresh_token
    conn_row.token_expires_at = datetime.now(UTC) - timedelta(minutes=5)
    db_session.commit()

    # 5) First sync: rotates refresh token, promotes 10 USALI facts + 14 KPIs + balanced GL JE
    r_sync1 = client.post(
        "/api/properties/MUC1/pms-connection/sync",
        json={"business_date": SYNC_DATE.isoformat()},
        headers=admin_h,
    )
    assert r_sync1.status_code == 200, r_sync1.text
    sync1 = r_sync1.json()
    assert sync1["provider"] == "apaleo"
    assert sync1["financial_rows"] == 10
    assert sync1["statistic_rows"] == 14
    assert sync1["promoted_facts"] == 10
    assert sync1["mapping_exceptions"] == 0
    assert sync1["journal_entry_id"] is not None
    assert sync1["idempotent_replay"] is False

    # Confirm rotated refresh token was persisted
    db_session.expire_all()
    conn_after = db_session.scalar(
        select(PmsConnection).where(PmsConnection.property_id == "MUC1")
    )
    assert conn_after is not None
    assert conn_after.refresh_token != old_refresh
    assert conn_after.refresh_token is not None and conn_after.refresh_token.startswith(
        "apaleo-rotated-refresh-"
    )

    # Confirm balanced GL journal entry (13000.00 Debits == 13000.00 Credits)
    je = db_session.get(JournalEntry, sync1["journal_entry_id"])
    assert je is not None
    lines = db_session.scalars(
        select(JournalLine).where(JournalLine.entry_id == je.entry_id)
    ).all()
    debits = sum((ln.amount for ln in lines if ln.posting == "Debit"), Decimal("0"))
    credits = sum((ln.amount for ln in lines if ln.posting == "Credit"), Decimal("0"))
    assert debits == credits == Decimal("13000.0000")

    # Confirm NightAuditReport recorded with intake_channel='pms_api'
    report = db_session.get(NightAuditReport, sync1["retained_report_id"])
    assert report is not None
    assert report.intake_channel == "pms_api"
    assert report.pms_source == "APALEO"

    # Confirm 14 KPI facts promoted
    kpi_count = db_session.scalar(
        select(func.count(UsaliStatisticFact.stat_fact_id)).where(
            UsaliStatisticFact.property_id == "MUC1",
            UsaliStatisticFact.pms_source == "APALEO",
        )
    )
    assert kpi_count == 14

    # 6) Second sync on same date is 100% idempotent
    r_sync2 = client.post(
        "/api/properties/MUC1/pms-connection/sync",
        json={"business_date": SYNC_DATE.isoformat()},
        headers=admin_h,
    )
    assert r_sync2.status_code == 200
    sync2 = r_sync2.json()
    assert sync2["idempotent_replay"] is True
    assert sync2["batch_id"] == sync1["batch_id"]
    fact_count = db_session.scalar(
        select(func.count(UsaliFinancialFact.fact_id)).where(
            UsaliFinancialFact.property_id == "MUC1"
        )
    )
    assert fact_count == 10


def test_apaleo_direct_bearer_connect_and_support_session_blocked(
    db_url: str, db_session: Session, tmp_path: Path
) -> None:
    _seed_dach_world(db_session)
    apaleo_state = ApaleoMockState()
    client, mint = _make_apaleo_client(db_url, tmp_path, apaleo_state)
    admin_h = _hdr(mint, db_session, role="org_admin", sub="dach-admin-2")

    # Direct Bearer token connect
    r_put = client.put(
        "/api/properties/MUC1/pms-connection",
        json={
            "provider": "apaleo",
            "access_token": "apaleo-access-token-1",
            "external_property_id": "MUC1",
        },
        headers=admin_h,
    )
    assert r_put.status_code == 200
    assert r_put.json()["connection"]["provider"] == "apaleo"
    assert r_put.json()["connection"]["has_access_token"] is True
    assert r_put.json()["connection"]["has_refresh_token"] is False

    # Support session MUST be blocked from ?provider=apaleo authorize & PUT
    raw_session_secret = "sup-secret-apaleo-1"
    db_session.add(
        SupportAccessGrant(
            org_id=1,
            code_hash=hash_support_secret("code-apaleo-1"),
            scope="read_write",
            reason="debug",
            created_by_subject="dach-admin-2",
            created_by_username="dach-admin-2",
            expires_at=datetime.now(UTC) + timedelta(hours=1),
            redeemed_at=datetime.now(UTC),
            redeemed_by_subject="support-eng",
            redeemed_by_username="support-eng",
            session_token_hash=hash_support_secret(raw_session_secret),
        )
    )
    db_session.commit()
    sup_tok = mint(roles=["platform_support"], sub="support-eng", organizations=[])
    sup_h = {
        "Authorization": f"Bearer {sup_tok}",
        SUPPORT_GRANT_HEADER: f"{DEFAULT_ORG_ALIAS}.{raw_session_secret}",
    }
    assert (
        client.get(
            "/api/properties/MUC1/pms-connection/authorize?provider=apaleo",
            headers=sup_h,
        ).status_code
        == 403
    )
    assert (
        client.put(
            "/api/properties/MUC1/pms-connection",
            json={"provider": "apaleo", "access_token": "apaleo-access-token-1"},
            headers=sup_h,
        ).status_code
        == 403
    )


def test_multi_provider_open_banking_api_lifecycle(
    db_url: str, db_session: Session, tmp_path: Path
) -> None:
    _seed_dach_world(db_session)
    app_engine = make_engine(app_role_url(db_url))
    app_factory = make_session_factory(app_engine)
    verifier, mint = make_authkit()

    plaid_st = PlaidMockState()
    eb_st = EnableBankingMockState()
    tl_st = TrueLayerMockState()

    plaid_adapter = PlaidAdapter(
        base_url="http://plaid.mock",
        client_id="mock",
        secret="mock",
        transport=TestClient(create_plaid_mock_app(plaid_st))._transport,
    )
    eb_adapter = EnableBankingAdapter(
        base_url="http://eb.mock",
        app_id="eb-app-mock",
        private_key="eb-key-mock",
        redirect_url="https://app.example.test/bank",
        transport=TestClient(create_enable_banking_mock_app(eb_st))._transport,
    )
    tl_adapter = TrueLayerAdapter(
        base_url="http://tl.mock",
        auth_url="http://tl.mock",
        client_id="tl-client-mock",
        client_secret="tl-secret-mock",
        redirect_uri="https://app.example.test/bank",
        transport=TestClient(create_truelayer_mock_app(tl_st))._transport,
    )

    # First boot with Enable Banking + Plaid configured, TrueLayer NOT configured
    app = create_app(
        inbox_dir=tmp_path / "in",
        processed_dir=tmp_path / "p",
        failed_dir=tmp_path / "f",
        session_factory=app_factory,
        token_verifier=verifier,
        keycloak_admin=InMemoryKeycloakAdmin(),
        photo_store=InMemoryPhotoStore(),
        opener=SoftwareOpener.generate(key_id="test-1"),
        bank_providers={"plaid": plaid_adapter, "enable_banking": eb_adapter},
    )
    c = TestClient(app)
    admin_h = _hdr(mint, db_session, role="org_admin", sub="bank-dach-admin")
    acct_h = _hdr(mint, db_session, role="accountant", sub="bank-dach-acct")

    # 1) GET /api/bank/providers shows accurate configured flags
    r_prov = c.get("/api/bank/providers", headers=acct_h)
    assert r_prov.status_code == 200
    provs = {p["provider"]: p for p in r_prov.json()["providers"]}
    assert set(provs) == {"plaid", "enable_banking", "truelayer"}
    assert provs["plaid"]["configured"] is True
    assert provs["enable_banking"]["configured"] is True
    assert provs["truelayer"]["configured"] is False
    assert "DE" in provs["enable_banking"]["countries"]
    assert "AT" in provs["enable_banking"]["countries"]
    assert "CH" in provs["enable_banking"]["countries"]
    assert "GB" in provs["truelayer"]["countries"]

    # 2) Unconfigured provider returns 503; unknown returns 422; non-admin returns 403
    assert c.post("/api/bank/link-token?provider=truelayer", headers=admin_h).status_code == 503
    assert c.post("/api/bank/link-token?provider=bogus", headers=admin_h).status_code == 422
    assert c.post("/api/bank/link-token?provider=enable_banking", headers=acct_h).status_code == 403

    # 3) Enable Banking link token receives raw DACH country & de locale + returns auth_url
    r_eb_lt = c.post("/api/bank/link-token?provider=enable_banking", headers=admin_h)
    assert r_eb_lt.status_code == 200
    eb_lt = r_eb_lt.json()
    assert eb_lt["provider"] == "enable_banking"
    assert eb_lt["auth_url"] is not None and "country=DE" in eb_lt["auth_url"]
    assert eb_st.auth_requests[0]["aspsp"]["country"] == "DE"
    assert eb_st.auth_requests[0]["language"] == "de"

    # Plaid link token still filters to Plaid-supported countries (DE only; AT/CH stripped)
    r_pl_lt = c.post("/api/bank/link-token?provider=plaid", headers=admin_h)
    assert r_pl_lt.status_code == 200
    assert r_pl_lt.json()["auth_url"] is None
    assert plaid_st.link_requests[0]["country_codes"] == ["DE"]
    assert plaid_st.link_requests[0]["language"] == "de"

    # 4) Connect Enable Banking -> stores provider='enable_banking' and last-4 mask ONLY
    r_eb_conn = c.post(
        "/api/bank/connections",
        json={"public_token": "eb-code-dach-1", "provider": "enable_banking"},
        headers=admin_h,
    )
    assert r_eb_conn.status_code == 201, r_eb_conn.text
    eb_conn = r_eb_conn.json()
    assert eb_conn["provider"] == "enable_banking"
    assert "access_token" not in eb_conn
    assert [a["mask"] for a in eb_conn["accounts"]] == ["3000", "9890"]
    assert [a["currency"] for a in eb_conn["accounts"]] == ["EUR", "EUR"]
    eb_conn_id = eb_conn["connection_id"]

    # Check raw Postgres rows: zero full IBAN stored anywhere!
    db_accts = db_session.scalars(
        select(BankAccount).where(BankAccount.connection_id == eb_conn_id)
    ).all()
    for a in db_accts:
        assert a.mask is None or len(a.mask) <= 4
        assert "DE89" not in a.external_account_id and "DE89" not in a.name
        assert "DE12" not in a.external_account_id and "DE12" not in a.name

    # 5) Sync Enable Banking connection (accountant allowed) -> canonical EUR signs
    r_eb_sync = c.post(f"/api/bank/connections/{eb_conn_id}/sync", headers=acct_h)
    assert r_eb_sync.status_code == 200
    assert r_eb_sync.json()["added"] == 4
    txns = db_session.scalars(
        select(BankTransaction).order_by(BankTransaction.external_txn_id)
    ).all()
    by_ext = {t.external_txn_id: t for t in txns}
    assert Decimal(str(by_ext["eb-txn-card-01"].amount)) == Decimal("2450.00")
    assert Decimal(str(by_ext["eb-txn-payroll-04"].amount)) == Decimal("-5800.00")
    assert all(t.currency == "EUR" for t in txns)

    # 6) Missing connection ID returns 404 BEFORE provider dispatch
    assert c.post("/api/bank/connections/999999/sync", headers=acct_h).status_code == 404
    assert c.delete("/api/bank/connections/999999", headers=admin_h).status_code == 404

    # 7) Revocation failure on DELETE leaves BankConnection intact (ADR-012 §2)
    eb_st.fail_remove = True
    assert c.delete(f"/api/bank/connections/{eb_conn_id}", headers=admin_h).status_code == 502
    assert db_session.get(BankConnection, eb_conn_id) is not None

    # Successful DELETE revokes session at Enable Banking and deletes DB row
    eb_st.fail_remove = False
    assert c.delete(f"/api/bank/connections/{eb_conn_id}", headers=admin_h).status_code == 204
    assert len(eb_st.revoked_sessions) == 1
    db_session.expire_all()
    assert db_session.get(BankConnection, eb_conn_id) is None

    # 8) Now wire TrueLayer too -> full connect + sync + 503 if later unconfigured
    app.state.bank_providers["truelayer"] = tl_adapter
    r_tl_lt = c.post("/api/bank/link-token?provider=truelayer", headers=admin_h)
    assert r_tl_lt.status_code == 200
    assert r_tl_lt.json()["provider"] == "truelayer"
    assert r_tl_lt.json()["auth_url"] is not None

    r_tl_conn = c.post(
        "/api/bank/connections",
        json={"public_token": "tl-code-barclays-1", "provider": "truelayer"},
        headers=admin_h,
    )
    assert r_tl_conn.status_code == 201
    tl_conn_id = r_tl_conn.json()["connection_id"]
    assert r_tl_conn.json()["provider"] == "truelayer"
    assert r_tl_conn.json()["accounts"][0]["mask"] == "5678"
    assert r_tl_conn.json()["accounts"][0]["currency"] == "GBP"

    r_tl_sync = c.post(f"/api/bank/connections/{tl_conn_id}/sync", headers=acct_h)
    assert r_tl_sync.status_code == 200
    assert r_tl_sync.json()["added"] == 4

    # Remove TrueLayer from configured providers -> sync & delete MUST return 503 (strict dispatch on conn.provider)
    del app.state.bank_providers["truelayer"]
    assert c.post(f"/api/bank/connections/{tl_conn_id}/sync", headers=acct_h).status_code == 503
    assert c.delete(f"/api/bank/connections/{tl_conn_id}", headers=admin_h).status_code == 503

    # Re-enable TrueLayer and cleanly disconnect
    app.state.bank_providers["truelayer"] = tl_adapter
    assert c.delete(f"/api/bank/connections/{tl_conn_id}", headers=admin_h).status_code == 204
    assert len(tl_st.revoked_tokens) == 1


def test_f2f0apaleo_migration_round_trips_with_apaleo_rows() -> None:
    """Verify f2f0apaleo upgrade admits 'apaleo' on pms_connection, downgrade
    safely deletes 'apaleo' rows before restoring the 2-provider CHECK, and
    re-upgrade converges cleanly."""
    previous = os.environ.get("USALI_DB_URL")
    try:
        with PostgresContainer("postgres:16", driver="psycopg") as pg:
            url = pg.get_connection_url()
            ensure_app_role(url)
            ensure_provisioner_role(url)
            os.environ["USALI_DB_URL"] = url
            cfg = Config("alembic.ini")
            cfg.set_main_option("script_location", "migrations")
            cfg.set_main_option("sqlalchemy.url", url)

            command.upgrade(cfg, "f2f0apaleo")
            engine = create_engine(url)
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO organization (org_id, name, kc_org_alias) "
                        "VALUES (1, 'DACH Test', 'dach-test') ON CONFLICT DO NOTHING"
                    )
                )
                conn.execute(
                    text(
                        "INSERT INTO property (property_id, org_id, name, pms_source) "
                        "VALUES ('MUC1', 1, 'Munich Hotel', 'APALEO'), "
                        "       ('LDN1', 1, 'London Hotel', 'MEWS')"
                    )
                )
                conn.execute(
                    text(
                        "INSERT INTO pms_connection (org_id, property_id, provider, connected_by) "
                        "VALUES (1, 'MUC1', 'apaleo', 'admin'), "
                        "       (1, 'LDN1', 'mews', 'admin')"
                    )
                )

            # Downgrade to e2e0pmsapi removes apaleo row while keeping mews row intact
            command.downgrade(cfg, "e2e0pmsapi")
            with engine.begin() as conn:
                remaining = conn.execute(
                    text("SELECT property_id, provider FROM pms_connection ORDER BY property_id")
                ).all()
                assert remaining == [("LDN1", "mews")]

            # Re-upgrade to f2f0apaleo re-admits apaleo
            command.upgrade(cfg, "f2f0apaleo")
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO pms_connection (org_id, property_id, provider, connected_by) "
                        "VALUES (1, 'MUC1', 'apaleo', 'admin')"
                    )
                )
                count = conn.execute(
                    text("SELECT count(*) FROM pms_connection WHERE provider = 'apaleo'")
                ).scalar_one()
                assert count == 1
            engine.dispose()
    finally:
        if previous is None:
            os.environ.pop("USALI_DB_URL", None)
        else:
            os.environ["USALI_DB_URL"] = previous
