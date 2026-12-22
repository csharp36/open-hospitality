"""Sprint 1 PROD foundation tests: clean Keycloak realm strip, configure_auth
--prod mode, zero-mock PROD entrypoints, CMEK bootstrap, deploy_prod.sh, and
parameterized Cloudflare email-intake workflow.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parent.parent
CLOUD = REPO / "scripts" / "cloud"
WORKFLOWS = REPO / ".github" / "workflows"
DEV_REALM_PATH = REPO / "keycloak" / "realm-usali.json"


def _load_script(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ------------------------------------------------------ make_cloud_realm.py


def test_make_cloud_realm_prod_strips_demo_users_and_orgs() -> None:
    mod = _load_script("make_cloud_realm", CLOUD / "make_cloud_realm.py")
    dev_realm = json.loads(DEV_REALM_PATH.read_text())

    prod_realm = mod.transform(
        dev_realm, app_host="https://app.mandati.ai", prod=True
    )

    usernames = [u["username"] for u in prod_realm["users"]]
    assert not any(name.startswith("dev-") for name in usernames), (
        f"dev-* demo users leaked into prod realm: {usernames}"
    )
    assert "service-account-usali-admin" in usernames
    for user in prod_realm["users"]:
        assert "credentials" not in user

    # Demo organizations are stripped, while organizations feature remains ON.
    assert prod_realm["organizationsEnabled"] is True
    assert prod_realm["organizations"] == []

    # Roles, branding, clients, redirect URIs, and audience/org config survive.
    role_names = {r["name"] for r in prod_realm["roles"]["realm"]}
    assert {
        "org_admin",
        "accountant",
        "property_gm",
        "department_manager",
        "payroll_admin",
        "employee",
    } <= role_names
    assert prod_realm["loginTheme"] == "open-hospitality"
    assert prod_realm["displayName"] == "Open Hospitality"
    assert prod_realm["displayNameHtml"] == "Open Hospitality"

    clients = {c["clientId"]: c for c in prod_realm["clients"]}
    assert set(clients) >= {"operator-portal", "employee-portal", "usali-admin"}
    for public_id in ("operator-portal", "employee-portal"):
        assert clients[public_id]["redirectUris"] == ["https://app.mandati.ai/*"]
        assert clients[public_id]["webOrigins"] == ["https://app.mandati.ai"]
    assert "organization" in clients["operator-portal"]["defaultClientScopes"]
    assert clients["usali-admin"]["secret"] == mod.SECRET_SENTINEL


def test_make_cloud_realm_prod_passwordless_flow_and_passkey_policy() -> None:
    mod = _load_script("make_cloud_realm", CLOUD / "make_cloud_realm.py")
    dev_realm = json.loads(DEV_REALM_PATH.read_text())

    prod_realm = mod.transform(
        dev_realm,
        app_host="https://app.mandati.ai",
        auth_host="https://auth.mandati.ai",
        prod=True,
    )

    assert prod_realm["browserFlow"] == "oh-passwordless-browser"
    flows = {f["alias"]: f for f in prod_realm["authenticationFlows"]}
    assert {
        "oh-passwordless-browser",
        "oh-passwordless-forms",
        "oh-passwordless-methods",
    } <= set(flows)

    all_authenticators = [
        ex.get("authenticator")
        for f in prod_realm["authenticationFlows"]
        for ex in f.get("authenticationExecutions", [])
        if ex.get("authenticator")
    ]
    assert "auth-cookie" in all_authenticators
    assert "auth-username-form" in all_authenticators
    assert "webauthn-authenticator-passwordless" in all_authenticators
    assert "oh-email-otp-authenticator" in all_authenticators
    assert "auth-username-password-form" not in all_authenticators

    # WebAuthn passwordless policy pinned to auth host with user verification.
    assert prod_realm["webAuthnPolicyPasswordlessRpEntityName"] == "Open Hospitality"
    assert prod_realm["webAuthnPolicyPasswordlessRpId"] == "auth.mandati.ai"
    assert prod_realm["webAuthnPolicyPasswordlessSignatureAlgorithms"] == [
        "ES256",
        "RS256",
    ]
    assert prod_realm["webAuthnPolicyPasswordlessUserVerificationRequirement"] == "required"
    assert prod_realm["webAuthnPolicyPasswordlessRequireResidentKey"] == "Yes"
    # Keycloak 26.0 rejects unknown RealmRepresentation fields on import.
    assert "webAuthnPolicyPasswordlessPasskeysEnabled" not in prod_realm

    # Required action enables passkey registration without forcing on first login.
    actions = {a["alias"]: a for a in prod_realm["requiredActions"]}
    assert actions["webauthn-register-passwordless"]["enabled"] is True
    assert actions["webauthn-register-passwordless"]["defaultAction"] is False

    # Email login enabled, duplicate emails & password resets disabled.
    assert prod_realm["loginWithEmailAllowed"] is True
    assert prod_realm["duplicateEmailsAllowed"] is False
    assert prod_realm["resetPasswordAllowed"] is False


def test_make_cloud_realm_demo_default_preserves_demo_users_and_org() -> None:
    mod = _load_script("make_cloud_realm", CLOUD / "make_cloud_realm.py")
    dev_realm = json.loads(DEV_REALM_PATH.read_text())

    demo_realm = mod.transform(dev_realm, app_host="https://demo.mandati.ai")

    usernames = {u["username"] for u in demo_realm["users"]}
    assert {
        "service-account-usali-admin",
        "dev-gm",
        "dev-payroll",
        "dev-admin",
        "dev-accountant",
    } <= usernames
    for user in demo_realm["users"]:
        assert "credentials" not in user

    org_aliases = [o["alias"] for o in demo_realm["organizations"]]
    assert "pilot-hotel-group" in org_aliases
    assert demo_realm["organizationsEnabled"] is True

    clients = {c["clientId"]: c for c in demo_realm["clients"]}
    assert clients["operator-portal"]["redirectUris"] == [
        "https://demo.mandati.ai/*"
    ]
    assert clients["usali-admin"]["secret"] == mod.SECRET_SENTINEL
    assert demo_realm.get("browserFlow") != "oh-passwordless-browser"


# -------------------------------------------------------- configure_auth.py


def test_configure_auth_prod_skips_demo_passwords_and_demo_org(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_script("configure_auth", CLOUD / "configure_auth.py")

    secrets_read: list[str] = []
    requests_made: list[tuple[str, str, Any]] = []

    def fake_secret(project: str, name: str) -> str:
        secrets_read.append(name)
        return f"secret-{name}"

    def fake_request(
        method: str,
        url: str,
        *,
        token: str | None = None,
        form: dict[str, str] | None = None,
        body: object = None,
    ) -> bytes:
        requests_made.append((method, url, body))
        if url.endswith("/protocol/openid-connect/token"):
            return json.dumps({"access_token": "tok"}).encode()
        if url.endswith("/clients?clientId=usali-admin"):
            return json.dumps([{"id": "cid-admin", "clientId": "usali-admin"}]).encode()
        if url.endswith("/clients/cid-admin/service-account-user"):
            return json.dumps({"id": "uid-sa"}).encode()
        if url.endswith("/clients?clientId=realm-management"):
            return json.dumps([{"id": "cid-rm"}]).encode()
        if url.endswith("/clients/cid-rm/roles"):
            return json.dumps([
                {"id": f"r-{n}", "name": n} for n in mod._RUNTIME_RM_ROLES
            ]).encode()
        if url.endswith("/admin/realms/usali") and method == "GET":
            return json.dumps({"realm": "usali"}).encode()
        if url.endswith("/clients?clientId=operator-portal"):
            return json.dumps([{"id": "cid-portal"}]).encode()
        if url.endswith("/client-scopes"):
            return json.dumps([{"id": "sc-org", "name": "organization"}]).encode()
        if url.endswith("/default-client-scopes"):
            return json.dumps([{"id": "sc-org", "name": "organization"}]).encode()
        return b""

    monkeypatch.setattr(mod, "_secret", fake_secret)
    monkeypatch.setattr(mod, "_request", fake_request)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "configure_auth.py",
            "--project",
            "mandati-prod",
            "--auth-url",
            "https://auth.mandati.ai",
            "--prod",
        ],
    )

    mod.main()

    assert "usali-demo-persona-passwords" not in secrets_read
    assert "usali-admin-client-secret" in secrets_read
    assert not any("/organizations" in url for _, url, _ in requests_made)
    assert not any("reset-password" in url for _, url, _ in requests_made)
    # Runtime roles, client secret, and branding PUT still executed.
    assert any(
        m == "PUT" and url.endswith("/clients/cid-admin")
        for m, url, _ in requests_made
    )
    assert any(
        m == "POST" and url.endswith("/users/uid-sa/role-mappings/clients/cid-rm")
        for m, url, _ in requests_made
    )
    realm_puts = [
        body
        for m, url, body in requests_made
        if m == "PUT" and url.endswith("/admin/realms/usali")
    ]
    assert len(realm_puts) == 1
    assert realm_puts[0]["loginTheme"] == "open-hospitality"
    assert realm_puts[0]["organizationsEnabled"] is True
    assert realm_puts[0]["loginWithEmailAllowed"] is True
    assert realm_puts[0]["resetPasswordAllowed"] is False


def test_configure_auth_prod_wires_smtp_server_without_leaking_secrets(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mod = _load_script("configure_auth", CLOUD / "configure_auth.py")

    secrets_read: list[str] = []
    requests_made: list[tuple[str, str, Any]] = []
    fake_postmark_token = "pm-server-token-super-secret-value"

    def fake_secret(project: str, name: str) -> str:
        secrets_read.append(name)
        if name == "usali-smtp-password":
            return fake_postmark_token
        return f"secret-{name}"

    def fake_request(
        method: str,
        url: str,
        *,
        token: str | None = None,
        form: dict[str, str] | None = None,
        body: object = None,
    ) -> bytes:
        requests_made.append((method, url, body))
        if url.endswith("/protocol/openid-connect/token"):
            return json.dumps({"access_token": "tok"}).encode()
        if url.endswith("/clients?clientId=usali-admin"):
            return json.dumps([{"id": "cid-admin", "clientId": "usali-admin"}]).encode()
        if url.endswith("/clients/cid-admin/service-account-user"):
            return json.dumps({"id": "uid-sa"}).encode()
        if url.endswith("/clients?clientId=realm-management"):
            return json.dumps([{"id": "cid-rm"}]).encode()
        if url.endswith("/clients/cid-rm/roles"):
            return json.dumps([
                {"id": f"r-{n}", "name": n} for n in mod._RUNTIME_RM_ROLES
            ]).encode()
        if url.endswith("/admin/realms/usali") and method == "GET":
            return json.dumps({"realm": "usali"}).encode()
        if url.endswith("/clients?clientId=operator-portal"):
            return json.dumps([{"id": "cid-portal"}]).encode()
        if url.endswith("/client-scopes"):
            return json.dumps([{"id": "sc-org", "name": "organization"}]).encode()
        if url.endswith("/default-client-scopes"):
            return json.dumps([{"id": "sc-org", "name": "organization"}]).encode()
        return b""

    monkeypatch.setattr(mod, "_secret", fake_secret)
    monkeypatch.setattr(mod, "_request", fake_request)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "configure_auth.py",
            "--project",
            "mandati-prod",
            "--auth-url",
            "https://auth.mandati.ai",
            "--prod",
            "--smtp-host",
            "smtp.postmarkapp.com",
            "--smtp-from",
            "Open Hospitality <no-reply@mandati.ai>",
            "--smtp-username-from-secret",
        ],
    )

    mod.main()

    captured = capsys.readouterr()
    assert fake_postmark_token not in captured.out
    assert fake_postmark_token not in captured.err
    assert "usali-smtp-password" in secrets_read

    realm_puts = [
        body
        for m, url, body in requests_made
        if m == "PUT" and url.endswith("/admin/realms/usali")
    ]
    assert len(realm_puts) == 1
    smtp = realm_puts[0]["smtpServer"]
    assert smtp["host"] == "smtp.postmarkapp.com"
    assert smtp["port"] == "587"
    assert smtp["from"] == "no-reply@mandati.ai"
    assert smtp["fromDisplayName"] == "Open Hospitality"
    assert smtp["auth"] == "true"
    assert smtp["starttls"] == "true"
    assert smtp["user"] == fake_postmark_token
    assert smtp["password"] == fake_postmark_token


# -------------------------------------------------- PROD shell & workflows


@pytest.mark.parametrize(
    "script_name",
    [
        "entrypoint.prod.sh",
        "job.prod.sh",
        "bootstrap.sh",
        "deploy_auth.sh",
        "deploy_prod.sh",
    ],
)
def test_prod_scripts_parse_and_are_executable(script_name: str) -> None:
    path = CLOUD / script_name
    assert path.is_file(), f"missing {path}"
    assert os.access(path, os.X_OK), f"{path} is not executable"
    subprocess.run(["bash", "-n", str(path)], check=True)


def test_entrypoint_prod_has_zero_mocks_or_demo_seed() -> None:
    text = (CLOUD / "entrypoint.prod.sh").read_text()
    lowered = text.lower()
    assert "mock" not in lowered
    assert "demo_seed" not in lowered
    assert "env.sh" in text
    assert (
        'exec usali serve --host 0.0.0.0 --port "${PORT:-8080}" --proxy-headers'
        in text
    )


def test_job_prod_has_zero_mocks_or_demo_seed() -> None:
    text = (CLOUD / "job.prod.sh").read_text()
    lowered = text.lower()
    assert "mock" not in lowered
    assert "demo_seed" not in lowered
    assert "env.sh" in text
    assert "alembic upgrade head" in text
    assert "usali seed-base" in text
    assert text.index("alembic upgrade head") < text.index("usali seed-base")


def test_deploy_prod_hardening_invariants() -> None:
    text = (CLOUD / "deploy_prod.sh").read_text()
    assert "USALI_ENV=prod" in text
    assert "USALI_AUTH_MODE=passwordless" in text
    assert "USALI_BIOMETRIC_MATCHING_ENABLED=false" in text
    assert "USALI_CRM_PROVIDER=" in text
    assert 'USALI_EMAIL_INTAKE_DOMAIN=${INTAKE_HOST}' in text
    assert "/app/scripts/cloud/job.prod.sh" in text
    assert "/app/scripts/cloud/entrypoint.prod.sh" in text
    assert "USALI_DB_USER=usali_app" in text
    assert "USALI_QBO_TOKEN_URL=" in text
    assert "usali-qbo-client-secret:latest" in text
    assert "SMTP_HOST is required in prod" in text


def test_bootstrap_supports_prod_cmek_backups_and_intake_secret() -> None:
    text = (CLOUD / "bootstrap.sh").read_text()
    assert 'ENV_MODE="${ENV_MODE:-demo}"' in text
    assert "cloudkms.googleapis.com" in text
    assert "usali-data-key" in text
    assert "--rotation-period=90d" in text
    assert "roles/cloudkms.cryptoKeyEncrypterDecrypter" in text
    assert "--disk-encryption-key=" in text
    assert "--default-encryption-key=" in text
    assert "--backup-start-time=09:00" in text
    assert "--retained-backups-count=14" in text
    assert "usali-email-intake-secret" in text


def test_deploy_email_intake_workflow_parameterizes_intake_url() -> None:
    text = (WORKFLOWS / "deploy-email-intake.yml").read_text()
    assert "vars.EMAIL_INTAKE_URL" in text
    assert "https://app.mandati.ai/api/intake/email" in text
    assert '--var "INTAKE_URL:${INTAKE_URL}"' in text


def test_deploy_prod_workflow_wires_prod_environment_and_script() -> None:
    text = (WORKFLOWS / "deploy-prod.yml").read_text()
    assert "workflow_dispatch:" in text
    assert "group: deploy-prod" in text
    assert "url: https://app.mandati.ai" in text
    assert "scripts/cloud/deploy_prod.sh" in text
    for var_name in (
        "PROD_GCP_PROJECT",
        "PROD_GCP_WIF_PROVIDER",
        "PROD_GCP_DEPLOY_SA",
        "PROD_AUTH_HOST",
        "PROD_APP_HOST",
        "PROD_INTAKE_HOST",
        "PROD_SMTP_HOST",
        "PROD_QBO_BASE_URL",
        "PROD_QBO_TOKEN_URL",
        "PROD_QBO_CLIENT_ID",
    ):
        assert var_name in text, f"missing {var_name} in deploy-prod.yml"
