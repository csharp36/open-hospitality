"""Derive the CLOUD Keycloak realm from the dev realm (Pillar K3).

The dev realm (keycloak/realm-usali.json) is the source of truth for
clients, roles, personas, and mappers — but it carries dev credentials
(`devpass` logins, a hardcoded `usali-admin` client secret) and
localhost redirect URIs. The cloud realm is the SAME realm with:

  - every user `credentials` block STRIPPED (persona passwords are set
    post-deploy via the admin API, from Secret Manager — never baked
    into an image a registry could leak),
  - every confidential client secret replaced with the sentinel
    `ROTATED-AT-DEPLOY` (set post-deploy the same way),
  - the public clients' redirectUris/webOrigins swapped to the ONE
    public app hostname,
  - when `--prod` is passed: ALL `dev-*` demo users and demo organizations
    are stripped while preserving `organizationsEnabled: true` and any
    service-account users (such as `service-account-usali-admin`).

Usage:
    uv run python scripts/cloud/make_cloud_realm.py \
        --app-host https://demo.example.com --out <path>
    uv run python scripts/cloud/make_cloud_realm.py \
        --app-host https://app.mandati.ai --prod --out <path>
"""

import argparse
import copy
import json
import urllib.parse
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEV_REALM = REPO_ROOT / "keycloak" / "realm-usali.json"

SECRET_SENTINEL = "ROTATED-AT-DEPLOY"

LOGIN_THEME = "open-hospitality"
DISPLAY_NAME = "Open Hospitality"

PASSWORDLESS_BROWSER_FLOW = "oh-passwordless-browser"
PASSWORDLESS_FORMS_FLOW = "oh-passwordless-forms"
PASSWORDLESS_METHODS_FLOW = "oh-passwordless-methods"
EMAIL_OTP_AUTHENTICATOR = "oh-email-otp-authenticator"


def _extract_hostname(host_or_url: str) -> str:
    parsed = urllib.parse.urlparse(host_or_url)
    if parsed.hostname:
        return parsed.hostname
    parsed = urllib.parse.urlparse(f"https://{host_or_url}")
    return parsed.hostname or host_or_url


def _passwordless_flows() -> list[dict]:
    return [
        {
            "alias": PASSWORDLESS_BROWSER_FLOW,
            "description": "Open Hospitality passwordless browser flow (Passkeys + Email OTP)",
            "providerId": "basic-flow",
            "topLevel": True,
            "builtIn": False,
            "authenticationExecutions": [
                {
                    "authenticator": "auth-cookie",
                    "authenticatorFlow": False,
                    "requirement": "ALTERNATIVE",
                    "priority": 10,
                    "userSetupAllowed": False,
                },
                {
                    "authenticatorFlow": True,
                    "requirement": "ALTERNATIVE",
                    "priority": 20,
                    "flowAlias": PASSWORDLESS_FORMS_FLOW,
                    "userSetupAllowed": False,
                },
            ],
        },
        {
            "alias": PASSWORDLESS_FORMS_FLOW,
            "description": "Email identification followed by Passkey or Email OTP",
            "providerId": "basic-flow",
            "topLevel": False,
            "builtIn": False,
            "authenticationExecutions": [
                {
                    "authenticator": "auth-username-form",
                    "authenticatorFlow": False,
                    "requirement": "REQUIRED",
                    "priority": 10,
                    "userSetupAllowed": False,
                },
                {
                    "authenticatorFlow": True,
                    "requirement": "REQUIRED",
                    "priority": 20,
                    "flowAlias": PASSWORDLESS_METHODS_FLOW,
                    "userSetupAllowed": False,
                },
            ],
        },
        {
            "alias": PASSWORDLESS_METHODS_FLOW,
            "description": "Passwordless authentication methods (Passkey or Email OTP)",
            "providerId": "basic-flow",
            "topLevel": False,
            "builtIn": False,
            "authenticationExecutions": [
                {
                    "authenticator": "webauthn-authenticator-passwordless",
                    "authenticatorFlow": False,
                    "requirement": "ALTERNATIVE",
                    "priority": 10,
                    "userSetupAllowed": False,
                },
                {
                    "authenticator": EMAIL_OTP_AUTHENTICATOR,
                    "authenticatorFlow": False,
                    "requirement": "ALTERNATIVE",
                    "priority": 20,
                    "userSetupAllowed": False,
                },
            ],
        },
    ]


def _ensure_passkey_required_action(existing: list[dict] | None) -> list[dict]:
    actions = [
        copy.deepcopy(action)
        for action in (existing or [])
        if action.get("alias") != "webauthn-register-passwordless"
    ]
    actions.append(
        {
            "alias": "webauthn-register-passwordless",
            "name": "Webauthn Register Passwordless",
            "providerId": "webauthn-register-passwordless",
            "enabled": True,
            "defaultAction": False,
            "priority": 80,
            "config": {},
        }
    )
    return actions


def transform(
    realm: dict,
    *,
    app_host: str,
    prod: bool = False,
    auth_host: str | None = None,
) -> dict:
    cloud = copy.deepcopy(realm)
    if prod:
        cloud["users"] = [
            user
            for user in cloud.get("users", [])
            if not str(user.get("username", "")).startswith("dev-")
        ]
        cloud["organizations"] = []

        # 100% passwordless PROD browser flow (WebAuthn Passkeys + Email OTP)
        cloud["browserFlow"] = PASSWORDLESS_BROWSER_FLOW
        new_flows = _passwordless_flows()
        new_aliases = {flow["alias"] for flow in new_flows}
        existing_flows = [
            flow
            for flow in cloud.get("authenticationFlows", [])
            if flow.get("alias") not in new_aliases
        ]
        cloud["authenticationFlows"] = existing_flows + new_flows

        rp_id = _extract_hostname(auth_host if auth_host else app_host)
        cloud["webAuthnPolicyPasswordlessRpEntityName"] = DISPLAY_NAME
        cloud["webAuthnPolicyPasswordlessRpId"] = rp_id
        cloud["webAuthnPolicyPasswordlessSignatureAlgorithms"] = ["ES256", "RS256"]
        cloud["webAuthnPolicyPasswordlessUserVerificationRequirement"] = "required"
        cloud["webAuthnPolicyPasswordlessRequireResidentKey"] = "Yes"
        cloud["webAuthnPolicyPasswordlessPasskeysEnabled"] = True

        cloud["requiredActions"] = _ensure_passkey_required_action(
            cloud.get("requiredActions")
        )
        cloud["loginWithEmailAllowed"] = True
        cloud["duplicateEmailsAllowed"] = False
        cloud["resetPasswordAllowed"] = False
    for user in cloud.get("users", []):
        user.pop("credentials", None)
    for client in cloud.get("clients", []):
        if client.get("publicClient", False):
            client["redirectUris"] = [f"{app_host}/*"]
            client["webOrigins"] = [app_host]
        elif "secret" in client:
            client["secret"] = SECRET_SENTINEL
    # The Open Hospitality login skin (branding). Set here for a
    # first-boot import; configure_auth re-applies it to an already
    # imported realm, since --import-realm is first-boot-only.
    cloud["loginTheme"] = LOGIN_THEME
    cloud["displayName"] = DISPLAY_NAME
    cloud["displayNameHtml"] = DISPLAY_NAME
    return cloud


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app-host", required=True,
                        help="https://demo.example.com — no trailing slash")
    parser.add_argument(
        "--auth-host",
        default=None,
        help="https://auth.example.com — used as WebAuthn passwordless RP ID in --prod",
    )
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument(
        "--prod",
        action="store_true",
        help="strip all dev-* demo users and demo organizations and enable passwordless auth",
    )
    args = parser.parse_args()

    cloud = transform(
        json.loads(DEV_REALM.read_text()),
        app_host=args.app_host.rstrip("/"),
        prod=args.prod,
        auth_host=args.auth_host.rstrip("/") if args.auth_host else None,
    )
    args.out.write_text(json.dumps(cloud, indent=2) + "\n")
    mode = "prod: passwordless flow + dev-* users/demo orgs stripped, " if args.prod else ""
    print(f"cloud realm written: {args.out} "
          f"({mode}credentials stripped, client secrets ROTATED-AT-DEPLOY)")


if __name__ == "__main__":
    main()
