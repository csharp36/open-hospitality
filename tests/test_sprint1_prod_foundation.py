"""Sprint 1 backend tests:
1. Self-serve multi-property creation (`POST /api/properties`)
2. Real Intuit QBO 3-host split (`qbo_token_url`)
3. Zero-demo base reference seed CLI (`usali seed-base`)
"""

from datetime import date

import httpx
import pytest
from sqlalchemy import func, select
from typer.testing import CliRunner

from tests.authkit import DEFAULT_ORG_ALIAS, make_authkit
from tests.conftest import prod_settings
from tests.grants import grant_role
from tests.orgworld import ORG1_ADMIN, ORG2_ALIAS, rls_client
from usali.auth import ACTIVE_ORG_HEADER
from usali.cli import app as cli_app
from usali.config import Settings
from usali.models import (
    AuditEvent,
    Employee,
    FiscalCalendar,
    Organization,
    Property,
    PropertyDetectionAlias,
    RoomInventory,
    UsaliFinancialFact,
    UsaliMappingDictionary,
    UsaliSchedule,
)
from usali.qbo_client import (
    QboClient,
    StaticTokenStore,
    exchange_authorization_code,
)


# ---------------------------------------------------------------------------
# 1. Self-serve multi-property creation: POST /api/properties
# ---------------------------------------------------------------------------


def test_org_admin_creates_property_with_rooms_calendar_and_audit(
    db_url, db_session, two_tenant_world, tmp_path
) -> None:
    verifier, mint = make_authkit()
    client = rls_client(db_url, tmp_path, verifier)

    tok = mint(roles=["org_admin"], sub=ORG1_ADMIN, organizations=[DEFAULT_ORG_ALIAS])
    headers = {"Authorization": f"Bearer {tok}", ACTIVE_ORG_HEADER: DEFAULT_ORG_ALIAS}

    resp = client.post(
        "/api/properties",
        json={
            "property_id": "  hisj2  ",
            "name": "  Holiday Inn San Jose South  ",
            "pms_source": "opera",
            "wage_jurisdiction": "US-CA",
            "total_rooms": 142,
            "calendar_type": "calendar_month",
            "fiscal_year_start_month": 4,
        },
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    assert resp.json() == {
        "property_id": "HISJ2",
        "name": "Holiday Inn San Jose South",
        "pms_source": "OPERA",
        "wage_jurisdiction": "US-CA",
        "country_code": "US",
        "currency": "USD",
        "locale": "en-US",
        "timezone": "America/Los_Angeles",
        "total_rooms": 142,
        "calendar_type": "calendar_month",
        "fiscal_year_start_month": 4,
        "kiosk_auth_mode": "photo_audit",
        "biometric_enabled": False,
        "biometric_notice_version": None,
        "punch_photo_retention_days": 90,
        "biometric_cai_declaration_date": None,
    }

    # Verify DB rows via owner session (bypasses RLS)
    db_session.expire_all()
    prop = db_session.get(Property, "HISJ2")
    assert prop is not None
    assert prop.org_id == 1
    assert prop.name == "Holiday Inn San Jose South"
    assert prop.pms_source == "OPERA"
    assert prop.wage_jurisdiction == "US-CA"

    inv = db_session.execute(
        select(RoomInventory).where(RoomInventory.property_id == "HISJ2")
    ).scalar_one()
    assert inv.org_id == 1
    assert inv.total_rooms == 142
    assert inv.effective_date == date(date.today().year, 1, 1)

    cal = db_session.get(FiscalCalendar, "HISJ2")
    assert cal is not None
    assert cal.org_id == 1
    assert cal.calendar_type == "calendar_month"
    assert cal.fiscal_year_start_month == 4
    assert cal.week_start_weekday is None

    alias = db_session.execute(
        select(PropertyDetectionAlias).where(
            PropertyDetectionAlias.property_id == "HISJ2"
        )
    ).scalar_one()
    assert alias.org_id == 1
    assert alias.pms_source == "OPERA"
    assert alias.match_phrase == "Holiday Inn San Jose South"

    audit = db_session.execute(
        select(AuditEvent).where(
            AuditEvent.action == "property_created",
            AuditEvent.resource_type == "property",
            AuditEvent.resource_id == "HISJ2",
        )
    ).scalar_one()
    assert audit.org_id == 1
    assert audit.actor_subject == ORG1_ADMIN


def test_org_admin_creates_property_with_445_fiscal_calendar(
    db_url, db_session, two_tenant_world, tmp_path
) -> None:
    """`4-4-5` in the API maps cleanly to the DB CHECK value `445` + default
    week_start_weekday=0 so the paired check constraint passes."""
    verifier, mint = make_authkit()
    client = rls_client(db_url, tmp_path, verifier)

    tok = mint(roles=["org_admin"], sub=ORG1_ADMIN, organizations=[DEFAULT_ORG_ALIAS])
    headers = {"Authorization": f"Bearer {tok}", ACTIVE_ORG_HEADER: DEFAULT_ORG_ALIAS}

    resp = client.post(
        "/api/properties",
        json={
            "property_id": "RETAIL445",
            "name": "Retail Calendar Hotel",
            "pms_source": "OPERA",
            "calendar_type": "4-4-5",
            "fiscal_year_start_month": 2,
        },
        headers=headers,
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["calendar_type"] == "4-4-5"
    assert body["fiscal_year_start_month"] == 2
    assert body["wage_jurisdiction"] == "US-FEDERAL"
    assert body["total_rooms"] is None

    db_session.expire_all()
    cal = db_session.get(FiscalCalendar, "RETAIL445")
    assert cal is not None
    assert cal.calendar_type == "445"
    assert cal.fiscal_year_start_month == 2
    assert cal.week_start_weekday == 0


def test_create_property_duplicate_returns_409(
    db_url, db_session, two_tenant_world, tmp_path
) -> None:
    verifier, mint = make_authkit()
    client = rls_client(db_url, tmp_path, verifier)

    tok = mint(roles=["org_admin"], sub=ORG1_ADMIN, organizations=[DEFAULT_ORG_ALIAS])
    headers = {"Authorization": f"Bearer {tok}", ACTIVE_ORG_HEADER: DEFAULT_ORG_ALIAS}

    # ONE1 already exists in org 1
    resp = client.post(
        "/api/properties",
        json={
            "property_id": "one1",
            "name": "Duplicate Hotel",
            "pms_source": "OPERA",
        },
        headers=headers,
    )
    assert resp.status_code == 409
    assert "ONE1" in resp.json()["detail"]


def test_create_property_validation_rejects_bad_pms_and_fields(
    db_url, db_session, two_tenant_world, tmp_path
) -> None:
    verifier, mint = make_authkit()
    client = rls_client(db_url, tmp_path, verifier)

    tok = mint(roles=["org_admin"], sub=ORG1_ADMIN, organizations=[DEFAULT_ORG_ALIAS])
    headers = {"Authorization": f"Bearer {tok}", ACTIVE_ORG_HEADER: DEFAULT_ORG_ALIAS}

    # Unsupported PMS source
    r_pms = client.post(
        "/api/properties",
        json={
            "property_id": "BADPMS",
            "name": "Unknown PMS Hotel",
            "pms_source": "UNKNOWN_VENDOR",
        },
        headers=headers,
    )
    assert r_pms.status_code == 422
    assert "OPERA" in r_pms.text

    # Invalid property_id regex
    r_id = client.post(
        "/api/properties",
        json={
            "property_id": "BAD ID!",
            "name": "Bad ID Hotel",
            "pms_source": "OPERA",
        },
        headers=headers,
    )
    assert r_id.status_code == 422

    # Out-of-range total_rooms
    r_rooms = client.post(
        "/api/properties",
        json={
            "property_id": "BADROOMS",
            "name": "Zero Room Hotel",
            "pms_source": "OPERA",
            "total_rooms": 0,
        },
        headers=headers,
    )
    assert r_rooms.status_code == 422

    # Extra unknown field forbidden
    r_extra = client.post(
        "/api/properties",
        json={
            "property_id": "EXTRA1",
            "name": "Extra Field Hotel",
            "pms_source": "OPERA",
            "unexpected": "nope",
        },
        headers=headers,
    )
    assert r_extra.status_code == 422


def test_property_gm_cannot_create_property(
    db_url, db_session, two_tenant_world, tmp_path
) -> None:
    gm_sub = "org1-gm-user"
    grant_role(db_session, "property_gm", sub=gm_sub, property_id="ONE1", org_id=1)

    verifier, mint = make_authkit()
    client = rls_client(db_url, tmp_path, verifier)

    tok = mint(roles=["property_gm"], sub=gm_sub, organizations=[DEFAULT_ORG_ALIAS])
    headers = {"Authorization": f"Bearer {tok}", ACTIVE_ORG_HEADER: DEFAULT_ORG_ALIAS}

    resp = client.post(
        "/api/properties",
        json={
            "property_id": "GMNEW",
            "name": "GM Should Fail",
            "pms_source": "OPERA",
        },
        headers=headers,
    )
    assert resp.status_code == 403

    db_session.expire_all()
    assert db_session.get(Property, "GMNEW") is None


def test_create_property_cross_org_isolation(
    db_url, db_session, two_tenant_world, tmp_path
) -> None:
    """Org 1 and Org 2 each create properties scoped strictly to their own org;
    neither org can see the other's property, and a cross-org property_id
    collision on the global PK returns a clean 409 without leaking tenant data."""
    world = two_tenant_world
    verifier, mint = make_authkit()
    client = rls_client(db_url, tmp_path, verifier)

    tok1 = mint(roles=["org_admin"], sub=ORG1_ADMIN, organizations=[DEFAULT_ORG_ALIAS])
    h1 = {"Authorization": f"Bearer {tok1}", ACTIVE_ORG_HEADER: DEFAULT_ORG_ALIAS}

    tok2 = mint(roles=["org_admin"], sub=world.org2_admin, organizations=[ORG2_ALIAS])
    h2 = {"Authorization": f"Bearer {tok2}", ACTIVE_ORG_HEADER: ORG2_ALIAS}

    # Org 1 creates ORG1_P2
    r1 = client.post(
        "/api/properties",
        json={
            "property_id": "ORG1_P2",
            "name": "Org One Second Hotel",
            "pms_source": "OPERA",
            "total_rooms": 80,
        },
        headers=h1,
    )
    assert r1.status_code == 201, r1.text

    # Org 2 creates ORG2_P2 -> lands in org 2
    r2 = client.post(
        "/api/properties",
        json={
            "property_id": "ORG2_P2",
            "name": "Org Two Second Hotel",
            "pms_source": "AUTOCLERK",
            "total_rooms": 110,
        },
        headers=h2,
    )
    assert r2.status_code == 201, r2.text

    # Neither org can read the other's newly created property
    assert client.get("/api/properties/ORG1_P2/config", headers=h2).status_code == 403
    assert client.get("/api/properties/ORG2_P2/config", headers=h1).status_code == 403

    # Each org CAN read its own newly created property AND sees it immediately
    # in GET /api/properties on Day 0 (before any night-audit facts exist).
    list1 = client.get("/api/properties", headers=h1)
    assert list1.status_code == 200, list1.text
    by_id_1 = {p["property_id"]: p for p in list1.json()}
    assert "ORG1_P2" in by_id_1 and "ORG2_P2" not in by_id_1
    assert by_id_1["ORG1_P2"]["first_date"] is None
    assert by_id_1["ORG1_P2"]["last_date"] is None
    assert by_id_1["ORG1_P2"]["name"] == "Org One Second Hotel"

    list2 = client.get("/api/properties", headers=h2)
    assert list2.status_code == 200, list2.text
    by_id_2 = {p["property_id"]: p for p in list2.json()}
    assert "ORG2_P2" in by_id_2 and "ORG1_P2" not in by_id_2
    assert by_id_2["ORG2_P2"]["first_date"] is None
    assert by_id_2["ORG2_P2"]["last_date"] is None

    c1 = client.get("/api/properties/ORG1_P2/config", headers=h1)
    assert c1.status_code == 200
    assert c1.json()["inventory"][0]["total_rooms"] == 80

    c2 = client.get("/api/properties/ORG2_P2/config", headers=h2)
    assert c2.status_code == 200
    assert c2.json()["inventory"][0]["total_rooms"] == 110

    # Cross-org collision on global property_id PK returns clean 409 (no 500, no leak)
    r_collision = client.post(
        "/api/properties",
        json={
            "property_id": "ORG1_P2",
            "name": "Colliding Name",
            "pms_source": "OPERA",
        },
        headers=h2,
    )
    assert r_collision.status_code == 409
    assert "Org One Second Hotel" not in r_collision.text

    # Verify DB org ownership via owner session
    db_session.expire_all()
    p1 = db_session.get(Property, "ORG1_P2")
    p2 = db_session.get(Property, "ORG2_P2")
    assert p1 is not None and p1.org_id == 1
    assert p2 is not None and p2.org_id == world.org2_id == 2


# ---------------------------------------------------------------------------
# 2. Real Intuit QBO split-host OAuth (qbo_token_url)
# ---------------------------------------------------------------------------


def test_exchange_authorization_code_uses_explicit_token_url() -> None:
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        return httpx.Response(200, json={"refresh_token": "rot-1"})

    token = exchange_authorization_code(
        "auth-code-123",
        base_url="https://sandbox-quickbooks.api.intuit.com",
        token_url="https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer",
        client_id="cid",
        client_secret="csec",
        redirect_uri="https://app.mandati.ai/api/integrations/accounting/qbo/callback",
        transport=httpx.MockTransport(handler),
    )
    assert token == "rot-1"
    assert seen_urls == ["https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer"]


def test_exchange_authorization_code_falls_back_to_base_url_when_token_url_empty() -> None:
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        return httpx.Response(200, json={"refresh_token": "rot-mock"})

    token = exchange_authorization_code(
        "auth-code-123",
        base_url="http://127.0.0.1:9200",
        token_url="",
        client_id="cid",
        client_secret="csec",
        redirect_uri="http://localhost:8100/api/integrations/accounting/qbo/callback",
        transport=httpx.MockTransport(handler),
    )
    assert token == "rot-mock"
    assert seen_urls == ["http://127.0.0.1:9200/oauth2/v1/tokens/bearer"]


def test_qbo_client_splits_token_refresh_and_v3_api_hosts() -> None:
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.host, request.url.path))
        if request.url.host == "oauth.platform.intuit.com":
            return httpx.Response(
                200,
                json={"access_token": "acc-1", "refresh_token": "ref-2"},
            )
        if request.url.host == "sandbox-quickbooks.api.intuit.com":
            assert request.headers["Authorization"] == "Bearer acc-1"
            return httpx.Response(200, json={"JournalEntry": {"Id": "JE-42"}})
        raise AssertionError(f"unexpected host {request.url.host}")

    store = StaticTokenStore("ref-1")
    with QboClient(
        "https://sandbox-quickbooks.api.intuit.com",
        "cid",
        "csec",
        "9341450000",
        store,
        token_url="https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer",
        transport=httpx.MockTransport(handler),
    ) as client:
        je_id = client.post_journal_entry({"Line": []}, request_id="req-split-1")

    assert je_id == "JE-42"
    assert store.load() == "ref-2"
    assert seen == [
        ("oauth.platform.intuit.com", "/oauth2/v1/tokens/bearer"),
        ("sandbox-quickbooks.api.intuit.com", "/v3/company/9341450000/journalentry"),
    ]


def test_qbo_token_url_prod_https_guard() -> None:
    # Cleartext remote token URL refused in prod
    with pytest.raises(ValueError, match="qbo_token_url"):
        prod_settings(
            qbo_token_url="http://oauth.platform.intuit.com/oauth2/v1/tokens/bearer"
        )

    # HTTPS remote token URL accepted in prod
    ok = prod_settings(
        qbo_token_url="https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer"
    )
    assert ok.qbo_token_url == "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer"

    # Empty string accepted in prod (falls back to qbo_base_url)
    empty_ok = prod_settings(qbo_token_url="")
    assert empty_ok.qbo_token_url == ""

    # Loopback accepted in prod; cleartext remote allowed in dev
    loopback_ok = prod_settings(
        qbo_token_url="http://127.0.0.1:9200/oauth2/v1/tokens/bearer"
    )
    assert loopback_ok.qbo_token_url.startswith("http://127.0.0.1")
    dev_ok = Settings(
        env="dev",
        qbo_token_url="http://oauth.platform.intuit.com/oauth2/v1/tokens/bearer",
    )
    assert dev_ok.qbo_token_url.startswith("http://")


# ---------------------------------------------------------------------------
# 3. Zero-demo base reference seed CLI (`usali seed-base`)
# ---------------------------------------------------------------------------


def test_seed_base_cli_runs_idempotently_with_zero_orgs(
    db_url, db_session, monkeypatch
) -> None:
    monkeypatch.setenv("USALI_DB_URL", db_url)
    # Sanity: fresh empty DB with zero orgs
    assert db_session.execute(select(func.count()).select_from(Organization)).scalar_one() == 0

    runner = CliRunner()
    res1 = runner.invoke(cli_app, ["seed-base"])
    assert res1.exit_code == 0, res1.output

    db_session.expire_all()
    sched_count_1 = db_session.execute(
        select(func.count()).select_from(UsaliSchedule)
    ).scalar_one()
    map_count_1 = db_session.execute(
        select(func.count()).select_from(UsaliMappingDictionary)
    ).scalar_one()
    assert sched_count_1 > 0
    assert map_count_1 > 0

    # Zero organizations, zero properties, zero employees, zero facts
    assert db_session.execute(select(func.count()).select_from(Organization)).scalar_one() == 0
    assert db_session.execute(select(func.count()).select_from(Property)).scalar_one() == 0
    assert db_session.execute(select(func.count()).select_from(Employee)).scalar_one() == 0
    assert db_session.execute(select(func.count()).select_from(UsaliFinancialFact)).scalar_one() == 0

    # Idempotent re-run produces identical counts
    res2 = runner.invoke(cli_app, ["seed-base"])
    assert res2.exit_code == 0, res2.output
    db_session.expire_all()
    assert (
        db_session.execute(select(func.count()).select_from(UsaliSchedule)).scalar_one()
        == sched_count_1
    )
    assert (
        db_session.execute(
            select(func.count()).select_from(UsaliMappingDictionary)
        ).scalar_one()
        == map_count_1
    )
    assert db_session.execute(select(func.count()).select_from(Organization)).scalar_one() == 0
