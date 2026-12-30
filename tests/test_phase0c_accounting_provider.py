"""Phase 0C tests: AccountingProvider port, Xero adapter & mock, DATEV EXTF,
multi-provider OAuth, regional USALI CoA templates, GL crosswalk, and c2c0acct migration.
"""

from __future__ import annotations

import os
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import yaml
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from testcontainers.postgres import PostgresContainer

from tests.authkit import make_authkit
from tests.conftest import prod_settings
from tests.grants import grant_role
from tests.orgwall import ensure_app_role, ensure_provisioner_role
from tests.test_integrations import _connect
from usali import gl_chart, integrations, qbo_push, xero_adapter
from usali.accounting_provider import (
    AccountingError,
    AccountingProvider,
    AccountingUnreachable,
    DatevExtfAdapter,
    QboAccountingAdapter,
)
from usali.config import Settings, get_settings
from usali.db import make_session_factory
from usali.gl_posting import JeLine, JePlan
from usali.integrations import DbTokenStore, IntegrationNotConfigured
from usali.integrations_api import (
    accounting_redirect_uri,
    sign_state,
    verify_state,
    verify_state_with_provider,
)
from usali.keycloak_admin import InMemoryKeycloakAdmin
from usali.models import GlAccount, OrgIntegrationCredential, QboPushLedger
from usali.qbo_client import (
    QboClient,
    QboError,
    QboUnreachable,
    StaticTokenStore,
    SyncASGITransport,
)
from usali.qbo_mock import create_mock_qbo
from usali.server import _exchange_xero_code_from_settings, create_app
from usali.xero_adapter import XeroAdapter, exchange_xero_code, xero_manual_journal_body
from usali.xero_mock import create_mock_xero

DAY = date(2026, 7, 7)
ALL_FIVE_ROLES = {
    "ar_clearing",
    "guest_ledger_clearing",
    "accounts_payable",
    "accrued_payroll",
    "labor_wages_expense",
}


def _sample_plan() -> JePlan:
    return JePlan(
        property_id="HISJ",
        business_date=DAY,
        lines=(
            JeLine("1100", "Credit Card Clearing", "Debit", Decimal("150.00"), "Card settlements"),
            JeLine("4000", "Room Revenue", "Credit", Decimal("125.00"), "Room charges"),
            JeLine("2100", "Output VAT Payable", "Credit", Decimal("25.00"), "VAT"),
        ),
        total_debits=Decimal("150.00"),
        total_credits=Decimal("150.00"),
        request_hash="a" * 64,
    )


def _stored_xero_journals(mock_app: Any) -> list[dict[str, Any]]:
    with httpx.Client(transport=SyncASGITransport(mock_app), base_url="http://mock-xero") as c:
        entries: list[dict[str, Any]] = c.get("/mock/manualjournals").json()
        return entries


class _FaultTransport(httpx.BaseTransport):
    """Inject a sequence of X-Mock-Fault headers on ManualJournals POSTs."""

    def __init__(self, mock_app: Any, faults: list[str]) -> None:
        self._inner = SyncASGITransport(mock_app)
        self._faults = list(faults)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api.xro/2.0/ManualJournals" and self._faults:
            request.headers["X-Mock-Fault"] = self._faults.pop(0)
        return self._inner.handle_request(request)


# --------------------------------------------------- Settings & exception hierarchy


@pytest.mark.parametrize(
    "field_name",
    ["xero_base_url", "xero_authorize_url", "xero_token_url", "xero_connections_url"],
)
def test_prod_refuses_cleartext_remote_xero_urls(field_name: str) -> None:
    with pytest.raises(ValueError, match=field_name):
        prod_settings(**{field_name: "http://api.xero.example"})


@pytest.mark.parametrize(
    "field_name",
    ["xero_base_url", "xero_authorize_url", "xero_token_url", "xero_connections_url"],
)
def test_prod_accepts_https_and_loopback_xero_urls(field_name: str) -> None:
    s_https = prod_settings(**{field_name: "https://api.xero.com/path"})
    assert getattr(s_https, field_name) == "https://api.xero.com/path"
    s_loop = prod_settings(**{field_name: "http://127.0.0.1:9201/path"})
    assert getattr(s_loop, field_name) == "http://127.0.0.1:9201/path"
    s_dev = Settings(env="dev", **{field_name: "http://api.xero.example"})
    assert getattr(s_dev, field_name) == "http://api.xero.example"


def test_exception_hierarchy_and_protocol_conformance() -> None:
    assert issubclass(QboError, AccountingError)
    assert issubclass(QboUnreachable, QboError)
    assert issubclass(QboUnreachable, AccountingUnreachable)
    assert issubclass(AccountingUnreachable, AccountingError)
    assert str(QboError(400, "bad")) == "QBO 400: bad"

    mock_qbo = create_mock_qbo()
    qbo_adapter = QboAccountingAdapter(
        QboClient(
            "http://mock-qbo",
            "c",
            "s",
            "realm",
            StaticTokenStore("mock"),
            transport=SyncASGITransport(mock_qbo),
        )
    )
    xero = XeroAdapter(
        "http://mock-xero",
        "c",
        "s",
        "tenant-1",
        StaticTokenStore("mock"),
        transport=SyncASGITransport(create_mock_xero()),
    )
    datev = DatevExtfAdapter("12345/67890")
    assert isinstance(qbo_adapter, AccountingProvider)
    assert isinstance(xero, AccountingProvider)
    assert isinstance(datev, AccountingProvider)
    assert (qbo_adapter.provider_name, xero.provider_name, datev.provider_name) == (
        "qbo",
        "xero",
        "datev_extf",
    )


# --------------------------------------------------- Xero adapter vs xero_mock


def test_xero_manual_journal_body_is_signed_and_balanced() -> None:
    body = xero_manual_journal_body(_sample_plan())
    assert body["Narration"] == "USALI daily push HISJ 2026-07-07"
    assert body["Date"] == "2026-07-07"
    assert body["Status"] == "POSTED"
    assert body["LineAmountTypes"] == "NoTax"
    lines = body["JournalLines"]
    assert len(lines) == 3
    assert lines[0] == {
        "LineAmount": "150.00",
        "AccountCode": "1100",
        "Description": "Card settlements",
        "TaxType": "NONE",
    }
    assert lines[1]["LineAmount"] == "-125.00"
    assert lines[2]["LineAmount"] == "-25.00"
    assert sum(Decimal(line["LineAmount"]) for line in lines) == Decimal("0")


def test_xero_code_exchange_and_tenant_discovery() -> None:
    mock_app = create_mock_xero(tenant_id="xero-tenant-abc")
    tenant_id, refresh_token = exchange_xero_code(
        "auth-code-1",
        base_url="http://mock-xero",
        client_id="cid",
        client_secret="csec",
        redirect_uri="https://app.example/api/integrations/accounting/callback",
        transport=SyncASGITransport(mock_app),
    )
    assert tenant_id == "xero-tenant-abc"
    assert refresh_token and refresh_token != "auth-code-1"

    # Empty code is refused as AccountingError.
    with pytest.raises(AccountingError):
        exchange_xero_code(
            "",
            base_url="http://mock-xero",
            client_id="cid",
            client_secret="csec",
            redirect_uri="https://app.example/cb",
            transport=SyncASGITransport(mock_app),
        )


def test_xero_adapter_post_idempotency_401_rotation_and_429_retry(monkeypatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(xero_adapter, "_sleep", sleeps.append)

    mock_app = create_mock_xero(tenant_id="tenant-uk-1")
    tenant_id, refresh_token = exchange_xero_code(
        "code-init",
        base_url="http://mock-xero",
        client_id="cid",
        client_secret="csec",
        redirect_uri="https://app.example/cb",
        transport=SyncASGITransport(mock_app),
    )
    store = StaticTokenStore(refresh_token)
    transport = _FaultTransport(
        mock_app,
        faults=["expired-once:f1", "throttle-once:f2"],
    )
    adapter = XeroAdapter(
        "http://mock-xero",
        "cid",
        "csec",
        tenant_id,
        store,
        transport=transport,
    )
    plan = _sample_plan()
    first_id = adapter.post_journal_entry(plan, idempotency_key="idem-1")
    assert first_id == "xero-mj-1"
    # Refresh token rotated twice: initial lazy refresh + 401 refresh-retry.
    assert store.load() != refresh_token
    # 429 triggered one backoff sleep before succeeding.
    assert sleeps == [1.0]
    assert len(_stored_xero_journals(mock_app)) == 1

    # Replay with the same Idempotency-Key returns the same ID without double-posting.
    replayed_id = adapter.post_journal_entry(plan, idempotency_key="idem-1")
    assert replayed_id == first_id
    assert len(_stored_xero_journals(mock_app)) == 1

    # A fresh adapter using the rotated token in the store succeeds immediately.
    rebuilt = XeroAdapter(
        "http://mock-xero",
        "cid",
        "csec",
        tenant_id,
        store,
        transport=SyncASGITransport(mock_app),
    )
    second_id = rebuilt.post_journal_entry(plan, idempotency_key="idem-2")
    assert second_id == "xero-mj-2"
    assert len(_stored_xero_journals(mock_app)) == 2


def test_xero_adapter_never_echoes_raw_html_and_wraps_transport_errors() -> None:
    secret_html = "<html>proxy 10.9.8.7 internal_token=SECRET_XYZ</html>"
    html_transport = httpx.MockTransport(lambda _req: httpx.Response(502, text=secret_html))
    with pytest.raises(AccountingError) as exc_info:
        exchange_xero_code(
            "code",
            base_url="https://xero.example",
            client_id="cid",
            client_secret="csec",
            redirect_uri="https://app.example/cb",
            transport=html_transport,
        )
    assert "SECRET_XYZ" not in str(exc_info.value)
    assert "10.9.8.7" not in str(exc_info.value)
    assert "unparseable" in str(exc_info.value)

    def _boom(_req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused 10.9.8.7:443")

    adapter = XeroAdapter(
        "https://xero.example",
        "cid",
        "csec",
        "t1",
        StaticTokenStore("tok"),
        transport=httpx.MockTransport(_boom),
    )
    with pytest.raises(AccountingUnreachable) as net_exc:
        adapter.post_journal_entry(_sample_plan(), idempotency_key="k1")
    assert "ConnectError" in str(net_exc.value)
    assert "10.9.8.7" not in str(net_exc.value)


# --------------------------------------------------- QboAccountingAdapter & DbTokenStore


def test_qbo_accounting_adapter_parity_and_provider_stamp(
    db_session, seed_six_pdfs
) -> None:
    mock_qbo = create_mock_qbo()
    client = QboClient(
        "http://mock-qbo",
        "c",
        "s",
        "realm-1",
        StaticTokenStore("mock"),
        transport=SyncASGITransport(mock_qbo),
    )
    adapter = QboAccountingAdapter(client)
    res = qbo_push.push_day(db_session, adapter, property_id="HISJ", business_date=DAY)
    assert res.status == "pushed"
    assert res.qbo_je_id == "1"

    row = db_session.scalar(
        select(QboPushLedger).where(QboPushLedger.property_id == "HISJ")
    )
    assert row is not None
    assert row.provider == "qbo"


def test_db_token_store_refuses_when_provider_switched(
    org_bound_factory, db_session, unconnected_org
) -> None:
    _connect(db_session, "accounting", "datev_extf", company_id="12345/67890")
    qbo_store = DbTokenStore(org_bound_factory, provider="qbo")
    with pytest.raises(IntegrationNotConfigured):
        qbo_store.load()
    with pytest.raises(IntegrationNotConfigured):
        qbo_store.store("rotated-token")


# --------------------------------------------------- DATEV EXTF connect, verify & push-409


def test_datev_extf_connect_verify_and_push_409(
    db_engine, db_session, seed_six_pdfs, tmp_path
) -> None:
    # Clear the seeded QBO credential so org 1 starts clean for accounting.
    db_session.execute(
        text("DELETE FROM org_integration_credential WHERE org_id = 1 AND integration = 'accounting'")
    )
    db_session.commit()

    verifier, mint = make_authkit()
    grant_role(db_session, "org_admin", sub="datev-admin", org_id=1)
    app = create_app(
        inbox_dir=tmp_path / "inbox",
        processed_dir=tmp_path / "processed",
        failed_dir=tmp_path / "failed",
        session_factory=make_session_factory(db_engine),
        token_verifier=verifier,
        keycloak_admin=InMemoryKeycloakAdmin(),
    )
    client = TestClient(app)
    client.headers["Authorization"] = (
        f"Bearer {mint(roles=['org_admin'], sub='datev-admin')}"
    )

    # Whitespace-only company_id fails verify_credentials with 422.
    bad = client.put(
        "/api/integrations/accounting",
        json={"provider": "datev_extf", "company_id": "   "},
    )
    assert bad.status_code == 422

    # Valid Beraternummer/Mandantennummer connects cleanly.
    ok = client.put(
        "/api/integrations/accounting",
        json={"provider": "datev_extf", "company_id": "12345/67890"},
    )
    assert ok.status_code == 204, ok.text

    # Adapter unit contract raises AccountingError(409, ...).
    with pytest.raises(AccountingError) as exc_info:
        DatevExtfAdapter("12345/67890").post_journal_entry(
            _sample_plan(), idempotency_key="k1"
        )
    assert exc_info.value.status == 409
    assert "batch file export" in exc_info.value.message

    # Live push endpoint returns 409 and writes no ledger row.
    push_resp = client.post(
        "/api/qbo/push", json={"property": "HISJ", "date": DAY.isoformat()}
    )
    assert push_resp.status_code == 409, push_resp.text
    assert "DATEV EXTF" in push_resp.json()["detail"]
    assert client.get("/api/qbo/status").json() == []


# --------------------------------------------------- Multi-provider OAuth (Xero)


def test_oauth_state_format_qbo_vs_xero() -> None:
    qbo_state = sign_state(org_id=3, subject="sub-1", provider="qbo")
    assert len(qbo_state.split(":")) == 4
    assert verify_state(qbo_state) == (3, "sub-1")
    assert verify_state_with_provider(qbo_state) == (3, "sub-1", "qbo")

    xero_state = sign_state(org_id=3, subject="sub-1", provider="xero")
    assert len(xero_state.split(":")) == 5
    assert verify_state(xero_state) == (3, "sub-1")
    assert verify_state_with_provider(xero_state) == (3, "sub-1", "xero")

    # Tampering the provider in a signed Xero state fails MAC verification.
    assert verify_state_with_provider(xero_state.replace(":xero:", ":qbo:")) is None


def test_xero_oauth_authorize_and_callback_end_to_end(
    db_engine, db_session, unconnected_org, tmp_path
) -> None:
    mock_xero = create_mock_xero(tenant_id="xero-tenant-99")

    def _xero_exchange(code: str) -> tuple[str, str]:
        return exchange_xero_code(
            code,
            base_url="http://mock-xero",
            client_id="cid",
            client_secret="csec",
            redirect_uri=accounting_redirect_uri(get_settings()),
            transport=SyncASGITransport(mock_xero),
        )

    verifier, mint = make_authkit()
    grant_role(db_session, "org_admin", sub="xero-admin", org_id=1)
    default_app = create_app(
        inbox_dir=tmp_path / "in0",
        processed_dir=tmp_path / "p0",
        failed_dir=tmp_path / "f0",
        session_factory=make_session_factory(db_engine),
        token_verifier=verifier,
        keycloak_admin=InMemoryKeycloakAdmin(),
    )
    assert default_app.state.exchange_xero_code is _exchange_xero_code_from_settings

    app = create_app(
        inbox_dir=tmp_path / "inbox",
        processed_dir=tmp_path / "processed",
        failed_dir=tmp_path / "failed",
        session_factory=make_session_factory(db_engine),
        token_verifier=verifier,
        keycloak_admin=InMemoryKeycloakAdmin(),
        exchange_xero_code=_xero_exchange,
    )
    admin_client = TestClient(app, follow_redirects=False)
    admin_client.headers["Authorization"] = (
        f"Bearer {mint(roles=['org_admin'], sub='xero-admin')}"
    )
    anon_client = TestClient(app, follow_redirects=False)

    # Unsupported provider -> 422.
    assert (
        admin_client.get(
            "/api/integrations/accounting/authorize", params={"provider": "bogus"}
        ).status_code
        == 422
    )

    # Xero authorize returns Xero URL with signed 5-part state.
    auth_resp = admin_client.get(
        "/api/integrations/accounting/authorize", params={"provider": "xero"}
    )
    assert auth_resp.status_code == 200, auth_resp.text
    url = auth_resp.json()["url"]
    assert url.startswith(get_settings().xero_authorize_url + "?")
    params = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    assert params["client_id"] == get_settings().xero_client_id
    assert "accounting.transactions" in params["scope"]
    assert "offline_access" in params["scope"]
    assert params["redirect_uri"] == accounting_redirect_uri(get_settings())
    assert verify_state_with_provider(params["state"]) == (1, "xero-admin", "xero")

    # Missing code -> redirects with error and stores nothing.
    no_code = anon_client.get(
        "/api/integrations/accounting/callback", params={"state": params["state"]}
    )
    assert no_code.status_code == 307
    assert "error=" in no_code.headers["location"]

    # Valid Xero callback (no realmId query param!) exchanges code, discovers tenant, stores row.
    cb = anon_client.get(
        "/api/integrations/accounting/callback",
        params={"code": "xero-code-1", "state": params["state"]},
    )
    assert cb.status_code == 307
    assert cb.headers["location"] == "/integrations?connected=accounting"

    db_session.expire_all()
    row = db_session.scalar(
        select(OrgIntegrationCredential).where(
            OrgIntegrationCredential.org_id == 1,
            OrgIntegrationCredential.integration == "accounting",
        )
    )
    assert row is not None
    assert row.provider == "xero"
    assert row.realm_id == "xero-tenant-99"
    assert row.refresh_token is not None and len(row.refresh_token) > 10
    assert row.connected_by == "xero-admin"


def test_portal_push_against_xero_connected_org(
    db_engine, db_session, seed_six_pdfs, tmp_path, monkeypatch
) -> None:
    mock_xero = create_mock_xero(tenant_id="xero-org-42")
    tenant_id, bootstrap_refresh = exchange_xero_code(
        "seed-code",
        base_url="http://mock-xero",
        client_id="mock",
        client_secret="mock",
        redirect_uri="http://localhost:8100/api/integrations/accounting/callback",
        transport=SyncASGITransport(mock_xero),
    )

    # Replace founding org's seeded QBO credential with Xero.
    db_session.execute(
        text("DELETE FROM org_integration_credential WHERE org_id = 1 AND integration = 'accounting'")
    )
    db_session.commit()
    _connect(
        db_session,
        "accounting",
        "xero",
        realm_id=tenant_id,
        refresh_token=bootstrap_refresh,
    )

    # Subclass XeroAdapter only to inject the in-process ASGI transport so
    # integrations.resolve_accounting + DbTokenStore run end-to-end.
    class _MockTransportXeroAdapter(XeroAdapter):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            kwargs.setdefault("transport", SyncASGITransport(mock_xero))
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(integrations, "XeroAdapter", _MockTransportXeroAdapter)

    verifier, mint = make_authkit()
    grant_role(db_session, "accountant", sub="xero-acct", org_id=1)
    app = create_app(
        inbox_dir=tmp_path / "inbox",
        processed_dir=tmp_path / "processed",
        failed_dir=tmp_path / "failed",
        session_factory=make_session_factory(db_engine),
        token_verifier=verifier,
        keycloak_admin=InMemoryKeycloakAdmin(),
    )
    client = TestClient(app)
    client.headers["Authorization"] = (
        f"Bearer {mint(roles=['accountant'], sub='xero-acct')}"
    )

    r1 = client.post("/api/qbo/push", json={"property": "HISJ", "date": DAY.isoformat()})
    assert r1.status_code == 200, r1.text
    assert r1.json() == {"status": "pushed", "qbo_je_id": "xero-mj-1", "message": None}
    assert len(_stored_xero_journals(mock_xero)) == 1

    # Refresh token rotated durably in DB.
    db_session.expire_all()
    cred = db_session.scalar(
        select(OrgIntegrationCredential).where(
            OrgIntegrationCredential.org_id == 1,
            OrgIntegrationCredential.integration == "accounting",
        )
    )
    assert cred is not None
    assert cred.refresh_token != bootstrap_refresh

    # Status endpoint reports provider == "xero".
    status_rows = client.get("/api/qbo/status").json()
    assert len(status_rows) == 1
    assert status_rows[0]["provider"] == "xero"
    assert status_rows[0]["qbo_je_id"] == "xero-mj-1"

    # Re-push is idempotent no-op.
    r2 = client.post("/api/qbo/push", json={"property": "HISJ", "date": DAY.isoformat()})
    assert r2.status_code == 200
    assert r2.json() == {"status": "already-pushed", "qbo_je_id": "xero-mj-1", "message": None}
    assert len(_stored_xero_journals(mock_xero)) == 1

    # Second property push uses rotated token stored in DB.
    r3 = client.post("/api/qbo/push", json={"property": "SSSJ", "date": DAY.isoformat()})
    assert r3.status_code == 200, r3.text
    assert r3.json() == {"status": "pushed", "qbo_je_id": "xero-mj-2", "message": None}
    assert len(_stored_xero_journals(mock_xero)) == 2


# --------------------------------------------------- Regional CoA templates & GL API


@pytest.mark.parametrize(
    ("country", "expected_filename", "expected_2100_name"),
    [
        ("GB", "gl_accounts_usali_uk_vat.yaml", "Output VAT Payable"),
        ("gb", "gl_accounts_usali_uk_vat.yaml", "Output VAT Payable"),
        ("CA", "gl_accounts_usali_ca_gst.yaml", "GST/HST Payable"),
        ("AU", "gl_accounts_usali_au_gst.yaml", "GST Collected"),
        ("NZ", "gl_accounts_usali_au_gst.yaml", "GST Collected"),
        ("US", "gl_accounts_usali.yaml", "Sales & Occupancy Tax Payable"),
        ("DE", "gl_accounts_usali.yaml", "Sales & Occupancy Tax Payable"),
    ],
)
def test_template_for_country_and_invariants(
    country: str, expected_filename: str, expected_2100_name: str
) -> None:
    path = gl_chart.template_for_country(country)
    assert path.name == expected_filename
    assert path.is_file()

    accounts = gl_chart.load_template(path)
    roles = {a.system_role for a in accounts if a.system_role}
    assert ALL_FIVE_ROLES <= roles

    qbo_codes = {
        str(e["account_code"])
        for e in yaml.safe_load(Path("mapping/qbo_accounts.yaml").read_text(encoding="utf-8"))
    }
    template_codes = {a.account_code for a in accounts}
    assert qbo_codes <= template_codes

    by_code = {a.account_code: a for a in accounts}
    assert by_code["2100"].name == expected_2100_name


def test_seed_regional_chart_and_gl_api_crosswalk_round_trip(
    db_engine, db_session, founding_org, tmp_path
) -> None:
    inserted = gl_chart.seed_chart(
        db_session, org_id=1, path=gl_chart.template_for_country("GB")
    )
    assert inserted > 0
    db_session.commit()

    row_2100 = db_session.get(GlAccount, (1, "2100"))
    assert row_2100 is not None
    assert row_2100.tax_code == "OUTPUT2"

    verifier, mint = make_authkit()
    grant_role(db_session, "org_admin", sub="gl-0c-admin", org_id=1)
    app = create_app(
        inbox_dir=tmp_path / "inbox",
        processed_dir=tmp_path / "processed",
        failed_dir=tmp_path / "failed",
        session_factory=make_session_factory(db_engine),
        token_verifier=verifier,
        keycloak_admin=InMemoryKeycloakAdmin(),
    )
    client = TestClient(app)
    client.headers["Authorization"] = (
        f"Bearer {mint(roles=['org_admin'], sub='gl-0c-admin')}"
    )

    # GET exposes tax_code seeded from UK template.
    listed = client.get("/api/gl/accounts")
    assert listed.status_code == 200
    by_code = {a["account_code"]: a for a in listed.json()}
    assert by_code["2100"]["tax_code"] == "OUTPUT2"
    assert by_code["2100"]["statutory_account_code"] is None

    # PUT updates existing account with statutory_account_code & tax_code.
    put_existing = client.put(
        "/api/gl/accounts/4000",
        json={
            "name": "Room Revenue",
            "account_type": "income",
            "statutory_account_code": "SKR03-8400",
            "tax_code": "OUTPUT2",
        },
    )
    assert put_existing.status_code == 204, put_existing.text

    # PUT creates a brand-new extension account with statutory_account_code & tax_code.
    put_new = client.put(
        "/api/gl/accounts/4950",
        json={
            "name": "Spa VAT Revenue",
            "account_type": "income",
            "statutory_account_code": "PCG-706100",
            "tax_code": "OUTPUT2",
        },
    )
    assert put_new.status_code == 204, put_new.text

    refreshed = {a["account_code"]: a for a in client.get("/api/gl/accounts").json()}
    assert refreshed["4000"]["statutory_account_code"] == "SKR03-8400"
    assert refreshed["4000"]["tax_code"] == "OUTPUT2"
    assert refreshed["4950"]["statutory_account_code"] == "PCG-706100"
    assert refreshed["4950"]["tax_code"] == "OUTPUT2"

    # Max 32 chars enforced by Pydantic -> 422.
    too_long = client.put(
        "/api/gl/accounts/4951",
        json={
            "name": "Too Long",
            "account_type": "income",
            "statutory_account_code": "X" * 33,
        },
    )
    assert too_long.status_code == 422

    too_long_tax = client.put(
        "/api/gl/accounts/4952",
        json={
            "name": "Too Long Tax",
            "account_type": "income",
            "tax_code": "T" * 33,
        },
    )
    assert too_long_tax.status_code == 422


# --------------------------------------------------- Migration round-trip


def _mig_cfg(url: str) -> Config:
    os.environ["USALI_DB_URL"] = url
    cfg = Config("alembic.ini")
    cfg.set_main_option("script_location", "migrations")
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


def test_c2c0acct_upgrade_downgrade_round_trip_with_data() -> None:
    previous = os.environ.get("USALI_DB_URL")
    try:
        with PostgresContainer("postgres:16", driver="psycopg") as pg:
            url = pg.get_connection_url()
            ensure_app_role(url)
            ensure_provisioner_role(url)
            cfg = _mig_cfg(url)

            command.upgrade(cfg, "head")
            engine = create_engine(url)
            with engine.begin() as conn:
                conn.execute(
                    text("INSERT INTO organization (org_id, name) VALUES (1, 'Org')")
                )
                conn.execute(
                    text(
                        "INSERT INTO org_integration_credential "
                        "(org_id, integration, provider, realm_id, refresh_token, connected_by) "
                        "VALUES (1, 'accounting', 'xero', 'ten-1', 'enc-tok', 'sub')"
                    )
                )
                conn.execute(
                    text(
                        "INSERT INTO gl_account "
                        "(org_id, account_code, name, account_type, statutory_account_code, tax_code, is_active) "
                        "VALUES (1, '4000', 'Room Revenue', 'income', '8400', 'OUTPUT2', true)"
                    )
                )

            # Downgrade across c2c0acct -> b2b0kiosk -> l3a0aliaslookup, then back to head.
            command.downgrade(cfg, "b2b0kiosk")
            with engine.begin() as conn:
                cols = set(
                    conn.execute(
                        text(
                            "SELECT column_name FROM information_schema.columns "
                            "WHERE table_name = 'gl_account'"
                        )
                    ).scalars()
                )
                assert "statutory_account_code" not in cols
                assert "tax_code" not in cols
            command.downgrade(cfg, "l3a0aliaslookup")
            command.upgrade(cfg, "head")
            with engine.begin() as conn:
                cols = set(
                    conn.execute(
                        text(
                            "SELECT column_name FROM information_schema.columns "
                            "WHERE table_name = 'qbo_push_ledger'"
                        )
                    ).scalars()
                )
                assert "provider" in cols
            engine.dispose()
    finally:
        if previous is None:
            os.environ.pop("USALI_DB_URL", None)
        else:
            os.environ["USALI_DB_URL"] = previous
