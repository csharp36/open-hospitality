"""Sprint 2: Backend passwordless auth mode (USALI_AUTH_MODE=passwordless).

Covers:
- Settings.auth_mode validation and USALI_AUTH_MODE env loading
- KeycloakAdminClient & InMemoryKeycloakAdmin create_user(passwordless=True) and
  mark_passwordless_ready() with zero /reset-password calls
- provision_tenant(..., passwordless=True) on both create and adopt paths
- GET /api/signup/invite/{token} auth_mode reporting and POST /api/signup/complete
  with omitted password in passwordless mode vs 422 in password mode
- POST /api/employees (workforce operator onboarding) honoring auth_mode=passwordless
"""

import json
import re
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from tests.authkit import make_authkit
from tests.grants import grant_role
from tests.notifiers import CapturingNotifier
from tests.orgwall import app_role_url, provisioner_role_url
from usali import invites
from usali.config import Settings
from usali.db import make_engine, make_session_factory
from usali.keycloak_admin import (
    InMemoryKeycloakAdmin,
    KeycloakAdminClient,
    KeycloakAdminError,
)
from usali.mapping.property_registry import DEFAULT_ORG_ALIAS, ensure_default_org
from usali.models import Organization, Property
from usali.onboarding import OnboardRequest, onboard_employee
from usali.photo_store import InMemoryPhotoStore
from usali.provisioning import provision_tenant
from usali.server import create_app


# ------------------------------------------------------------------ Settings


def test_settings_auth_mode_defaults_to_password_and_accepts_passwordless(monkeypatch):
    monkeypatch.delenv("USALI_AUTH_MODE", raising=False)
    assert Settings().auth_mode == "password"

    monkeypatch.setenv("USALI_AUTH_MODE", "passwordless")
    assert Settings().auth_mode == "passwordless"

    assert Settings(auth_mode="passwordless").auth_mode == "passwordless"


def test_settings_auth_mode_rejects_unknown_value():
    with pytest.raises(ValidationError):
        Settings(auth_mode="magic-link")  # type: ignore[arg-type]


# ---------------------------------------------------- KeycloakAdminClient/Fake


def _mock_kc_client() -> tuple[KeycloakAdminClient, dict[str, object]]:
    recorded: dict[str, object] = {
        "requests": [],
        "created_body": None,
        "put_bodies": [],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        requests = recorded["requests"]
        assert isinstance(requests, list)
        requests.append((request.method, request.url.path))
        p = request.url.path
        if p.endswith("/protocol/openid-connect/token"):
            return httpx.Response(200, json={"access_token": "admin-tok", "expires_in": 60})
        if p.endswith("/admin/realms/usali/users") and request.method == "POST":
            recorded["created_body"] = json.loads(request.content)
            return httpx.Response(
                201,
                headers={"Location": "http://kc/admin/realms/usali/users/sub-pwless-1"},
            )
        if p.endswith("/admin/realms/usali/roles") and request.method == "GET":
            return httpx.Response(
                200,
                json=[
                    {"id": "r1", "name": "org_admin"},
                    {"id": "r2", "name": "property_gm"},
                ],
            )
        if "/role-mappings/realm" in p and request.method == "POST":
            return httpx.Response(204)
        if p.endswith("/admin/realms/usali/users/sub-pwless-1") and request.method == "PUT":
            puts = recorded["put_bodies"]
            assert isinstance(puts, list)
            puts.append(json.loads(request.content))
            return httpx.Response(204)
        return httpx.Response(404, text=f"unexpected {request.method} {p}")

    client = KeycloakAdminClient(
        base_url="http://kc",
        realm="usali",
        client_id="usali-admin",
        client_secret="s",
        transport=httpx.MockTransport(handler),
    )
    return client, recorded


def test_real_client_create_user_passwordless_clears_actions_and_never_resets_password():
    client, recorded = _mock_kc_client()
    sub = client.create_user(
        username="owner-1",
        email="owner@hotel.test",
        full_name="Owner One",
        realm_roles=["org_admin"],
        passwordless=True,
    )
    assert sub == "sub-pwless-1"
    body = recorded["created_body"]
    assert isinstance(body, dict)
    assert body["requiredActions"] == []
    assert body["emailVerified"] is True
    assert "credentials" not in body

    requests = recorded["requests"]
    assert isinstance(requests, list)
    assert not any("/reset-password" in path for _, path in requests)


def test_real_client_create_user_default_keeps_update_password():
    client, recorded = _mock_kc_client()
    client.create_user(
        username="owner-1",
        email="owner@hotel.test",
        full_name="Owner One",
        realm_roles=["org_admin"],
    )
    body = recorded["created_body"]
    assert isinstance(body, dict)
    assert body["requiredActions"] == ["UPDATE_PASSWORD"]
    assert "emailVerified" not in body


def test_real_client_mark_passwordless_ready_puts_user_and_never_resets_password():
    client, recorded = _mock_kc_client()
    client.mark_passwordless_ready("sub-pwless-1")

    puts = recorded["put_bodies"]
    assert puts == [{"requiredActions": [], "emailVerified": True}]
    requests = recorded["requests"]
    assert isinstance(requests, list)
    assert not any("/reset-password" in path for _, path in requests)


def test_real_client_mark_passwordless_ready_raises_on_error():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/token"):
            return httpx.Response(200, json={"access_token": "t"})
        return httpx.Response(500, text="boom")

    client = KeycloakAdminClient(
        base_url="http://kc",
        realm="usali",
        client_id="a",
        client_secret="s",
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(KeycloakAdminError, match="mark passwordless ready failed"):
        client.mark_passwordless_ready("sub-1")


def test_in_memory_fake_passwordless_create_and_mark_ready():
    kc = InMemoryKeycloakAdmin()
    sub = kc.create_user(
        username="u1",
        email="u1@hotel.test",
        full_name="User One",
        realm_roles=["org_admin"],
        passwordless=True,
    )
    assert kc.users[sub]["required_actions"] == []
    assert kc.users[sub]["email_verified"] is True
    assert kc.users[sub]["password"] is None

    sub2 = kc.create_user(
        username="u2",
        email="u2@hotel.test",
        full_name="User Two",
        realm_roles=["property_gm"],
    )
    assert kc.users[sub2]["required_actions"] == ["UPDATE_PASSWORD"]
    assert kc.users[sub2]["email_verified"] is False
    kc.mark_passwordless_ready(sub2)
    assert kc.users[sub2]["required_actions"] == []
    assert kc.users[sub2]["email_verified"] is True
    assert kc.users[sub2]["password"] is None

    with pytest.raises(KeycloakAdminError, match="unknown user"):
        kc.mark_passwordless_ready("no-such-subject")


# ----------------------------------------------------------- provision_tenant


def test_provision_tenant_passwordless_create_path_stores_zero_password(db_session):
    ensure_default_org(db_session)
    db_session.commit()

    class _NoSetPasswordKc(InMemoryKeycloakAdmin):
        def set_password(self, subject_id: str, password: str) -> None:
            raise AssertionError("set_password must NEVER be called in passwordless mode")

    kc = _NoSetPasswordKc()
    result = provision_tenant(
        db_session,
        kc,
        org_name="Passkey Group",
        org_alias="passkey-group",
        admin_username="passkey-group",
        admin_email="owner@passkey.test",
        admin_full_name="Owner Passkey",
        # Even if a caller accidentally passes a password alongside passwordless=True,
        # passwordless MUST win and never call set_password.
        password="ignored-legacy-password",
        passwordless=True,
    )
    db_session.commit()

    user = kc.users[result.admin_subject]
    assert user["password"] is None
    assert user["required_actions"] == []
    assert user["email_verified"] is True


def test_provision_tenant_passwordless_adopt_path_clears_actions_with_zero_password(
    db_session,
):
    ensure_default_org(db_session)
    db_session.commit()

    kc = InMemoryKeycloakAdmin()
    orphan = kc.create_user(
        username="old-alias",
        email="owner@adopt.test",
        full_name="Owner Adopt",
        realm_roles=[],
        passwordless=False,
    )
    assert kc.users[orphan]["required_actions"] == ["UPDATE_PASSWORD"]
    assert kc.users[orphan]["email_verified"] is False

    result = provision_tenant(
        db_session,
        kc,
        org_name="Adopt Group",
        org_alias="adopt-group",
        admin_username="adopt-group",
        admin_email="owner@adopt.test",
        admin_full_name="Owner Adopt",
        password=None,
        passwordless=True,
    )
    db_session.commit()

    assert result.admin_subject == orphan
    assert kc.users[orphan]["password"] is None
    assert kc.users[orphan]["required_actions"] == []
    assert kc.users[orphan]["email_verified"] is True
    assert "org_admin" in kc.users[orphan]["realm_roles"]


# ----------------------------------------------------------------- Signup API


def _make_invite(db_url: str, email: str) -> str:
    factory = make_session_factory(make_engine(app_role_url(db_url)))
    with factory() as s:
        _, raw = invites.create_invite(s, email)
        s.commit()
    return raw


def _last_code(notifier: CapturingNotifier) -> str:
    body = notifier.emails[-1]["body"]
    match = re.search(r"\b(\d{6})\b", body)
    assert match is not None
    return match.group(1)


def _signup_client(
    db_url: str,
    tmp_path: Path,
    *,
    notifier: CapturingNotifier,
    kc: InMemoryKeycloakAdmin,
) -> TestClient:
    verifier, _ = make_authkit()
    base = make_session_factory(make_engine(app_role_url(db_url)))
    prov = make_session_factory(make_engine(provisioner_role_url(db_url)))
    app = create_app(
        inbox_dir=tmp_path / "in",
        processed_dir=tmp_path / "p",
        failed_dir=tmp_path / "f",
        session_factory=base,
        provisioner_session_factory=prov,
        token_verifier=verifier,
        keycloak_admin=kc,
        photo_store=InMemoryPhotoStore(),
        notifier=notifier,
        public_base_url="http://testserver",
    )
    return TestClient(app)


def test_signup_passwordless_validate_and_complete_without_password(
    db_url, db_session, tmp_path, monkeypatch
):
    ensure_default_org(db_session)
    db_session.commit()
    monkeypatch.setenv("USALI_AUTH_MODE", "passwordless")

    raw = _make_invite(db_url, "owner@pwless.test")
    notifier = CapturingNotifier()
    kc = InMemoryKeycloakAdmin()
    client = _signup_client(db_url, tmp_path, notifier=notifier, kc=kc)

    inv = client.get(f"/api/signup/invite/{raw}")
    assert inv.status_code == 200
    assert inv.json() == {"email": "owner@pwless.test", "auth_mode": "passwordless"}

    assert (
        client.post("/api/signup/otp", json={"token": raw, "cell": "+15550000000"}).status_code
        == 204
    )
    code = _last_code(notifier)

    done = client.post(
        "/api/signup/complete",
        json={
            "token": raw,
            "otp": code,
            "workspace_name": "Zero Password Group",
            "workspace_alias": "zero-password-group",
            "property_name": "Zero Password Inn",
            "pms_source": "opera",
            "wage_jurisdiction": "US-CA",
            "cell": "+15550000000",
        },
    )
    assert done.status_code == 201, done.text
    assert done.json() == {"org_alias": "zero-password-group", "pms_supported": True}

    assert len(kc.users) == 1
    user = next(iter(kc.users.values()))
    assert user["email"] == "owner@pwless.test"
    assert user["password"] is None
    assert user["required_actions"] == []
    assert user["email_verified"] is True


def test_signup_password_mode_reports_password_and_refuses_missing_password(
    db_url, db_session, tmp_path, monkeypatch
):
    ensure_default_org(db_session)
    db_session.commit()
    monkeypatch.delenv("USALI_AUTH_MODE", raising=False)

    raw = _make_invite(db_url, "owner@pwmode.test")
    notifier = CapturingNotifier()
    kc = InMemoryKeycloakAdmin()
    client = _signup_client(db_url, tmp_path, notifier=notifier, kc=kc)

    inv = client.get(f"/api/signup/invite/{raw}")
    assert inv.status_code == 200
    assert inv.json() == {"email": "owner@pwmode.test", "auth_mode": "password"}

    assert (
        client.post("/api/signup/otp", json={"token": raw, "cell": "+15550000000"}).status_code
        == 204
    )
    code = _last_code(notifier)

    refused = client.post(
        "/api/signup/complete",
        json={
            "token": raw,
            "otp": code,
            "workspace_name": "Password Mode Group",
            "workspace_alias": "password-mode-group",
            "property_name": "Password Mode Inn",
            "pms_source": "opera",
            "wage_jurisdiction": "US-CA",
            "cell": "+15550000000",
        },
    )
    assert refused.status_code == 422
    assert kc.users == {}
    # Invite stays pending (not burned by a 422 missing-password error).
    factory = make_session_factory(make_engine(app_role_url(db_url)))
    with factory() as s:
        assert invites.validate(s, raw) is not None


# ---------------------------------------------- Workforce operator onboarding


def test_workforce_onboard_operator_in_passwordless_mode_has_empty_required_actions(
    db_engine, db_session, tmp_path, monkeypatch
):
    db_session.add(Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Org"))
    db_session.add(
        Property(
            property_id="HISJ",
            org_id=1,
            name="HISJ",
            pms_source="OPERA",
            wage_jurisdiction="US-CA",
        )
    )
    db_session.commit()
    grant_role(db_session, "org_admin", sub="adm")

    monkeypatch.setenv("USALI_AUTH_MODE", "passwordless")
    verifier, mint = make_authkit()
    kc = InMemoryKeycloakAdmin()
    kc_org_id = kc.create_organization(name="Org", alias=DEFAULT_ORG_ALIAS)
    notifier = CapturingNotifier()
    app = create_app(
        inbox_dir=tmp_path / "in",
        processed_dir=tmp_path / "p",
        failed_dir=tmp_path / "f",
        session_factory=make_session_factory(db_engine),
        token_verifier=verifier,
        keycloak_admin=kc,
        notifier=notifier,
    )
    client = TestClient(app)

    r = client.post(
        "/api/employees",
        json={
            "full_name": "Gina Manager",
            "email": "gina@hotel.test",
            "property": "HISJ",
            "pay_type": "salary",
            "role": "property_gm",
        },
        headers={"Authorization": f"Bearer {mint(roles=['org_admin'], sub='adm')}"},
    )
    assert r.status_code == 201, r.text
    sub = r.json()["keycloak_subject"]
    assert sub is not None
    assert kc.users[sub]["required_actions"] == []
    assert kc.users[sub]["email_verified"] is True
    assert kc.users[sub]["password"] is None
    assert sub in kc.organizations[kc_org_id]["members"]
    assert any(m["to"] == "gina@hotel.test" and "6-digit" in m["body"] for m in notifier.emails)


def test_onboard_employee_adopt_path_passwordless_marks_ready(db_session):
    db_session.add(Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Org"))
    db_session.add(
        Property(
            property_id="HISJ",
            org_id=1,
            name="HISJ",
            pms_source="OPERA",
            wage_jurisdiction="US-CA",
        )
    )
    db_session.commit()

    kc = InMemoryKeycloakAdmin()
    sub = kc.create_user(
        username="gina",
        email="gina@hotel.test",
        full_name="Gina M",
        realm_roles=[],
        passwordless=False,
    )
    assert kc.users[sub]["required_actions"] == ["UPDATE_PASSWORD"]

    emp = onboard_employee(
        db_session,
        kc,
        OnboardRequest(
            full_name="Gina M",
            email="gina@hotel.test",
            property_id="HISJ",
            pay_type="salary",
            role="property_gm",
        ),
        actor_subject="adm",
        passwordless=True,
    )
    db_session.commit()
    assert emp.keycloak_subject == sub
    assert kc.users[sub]["required_actions"] == []
    assert kc.users[sub]["email_verified"] is True
    assert kc.users[sub]["password"] is None
