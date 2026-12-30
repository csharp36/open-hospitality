from datetime import date
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEV_DEFAULT_FIELD_ENCRYPTION_KEY = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAEE="
_DEV_DEFAULT_EMAIL_INTAKE_SECRET = "dev-intake-secret"

# field name -> (its committed dev default, what to do about it). Every value
# here is a secret whose plaintext is in the repository, so in production none
# of them may still be in effect. `_refuse_dev_secrets_in_prod` below is where
# that is enforced.
_DEV_DEFAULT_SECRETS: dict[str, tuple[str, str]] = {
    "field_encryption_key": (
        _DEV_DEFAULT_FIELD_ENCRYPTION_KEY,
        "set USALI_FIELD_ENCRYPTION_KEY to a real 32-byte key (Secrets Manager)",
    ),
    "email_intake_secret": (
        _DEV_DEFAULT_EMAIL_INTAKE_SECRET,
        "set USALI_EMAIL_INTAKE_SECRET to the secret the mail worker signs with",
    ),
}

# URLs that must be HTTPS for a non-loopback host in production (see
# _refuse_dev_secrets_in_prod). Mostly clients that transmit API credentials;
# `qbo_authorize_url` is here for the mirror-image reason (OH-17, D-OH17.11) —
# nothing is sent TO it by us, but the operator's browser carries the signed
# `state` there, and a state read off the wire is a cross-tenant
# credential-injection primitive for as long as its TTL runs.
_CREDENTIAL_URL_FIELDS = (
    "qbo_base_url",
    "qbo_authorize_url",
    "xero_base_url",
    "xero_authorize_url",
    # The MIRROR of qbo_authorize_url, and it was missing until 2026-08-31.
    # The browser carries the signed `state` OUT to the authorize URL and the
    # authorization CODE back to this one (it is what `qbo_redirect_uri` is
    # built from), so a cleartext value here registers a cleartext redirect
    # URI with Intuit and puts the code on the wire. Guarding one direction
    # and not the other was an asymmetry, not a decision.
    "public_base_url",
    "gusto_base_url",
    "adp_base_url",
    "delphi_base_url",
    "tripleseat_base_url",
    "plaid_base_url",
    "kc_admin_base_url",
    "llm_base_url",
    "stripe_base_url",
    "mews_base_url",
    "cloudbeds_base_url",
    "cloudbeds_authorize_url",
    "cloudbeds_token_url",
    "apaleo_base_url",
    "apaleo_authorize_url",
    "apaleo_token_url",
    "enable_banking_base_url",
    "truelayer_base_url",
    "truelayer_auth_url",
)
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="USALI_", env_file=".env")

    # Deployment environment. "prod" turns on fail-fast guards that refuse to run
    # under committed dev-default secrets. Set via USALI_ENV.
    env: str = "dev"

    db_url: str = "postgresql+psycopg://usali:usali@localhost:5433/usali"
    inbox_dir: Path = Path("inbox")
    processed_dir: Path = Path("processed")
    failed_dir: Path = Path("failed")

    # QuickBooks Online (P8). Defaults target the local mock (`usali qbo-mock`);
    # pointing at real Intuit is a base-URL + credentials change via USALI_QBO_* env.
    qbo_base_url: str = "http://127.0.0.1:9200"
    qbo_client_id: str = "mock"
    qbo_client_secret: str = "mock"
    qbo_realm_id: str = "mock"
    qbo_refresh_token: str = "mock"
    # Intuit's CONSENT host — a DIFFERENT host from the API base URL above
    # (appcenter.intuit.com vs quickbooks.api.intuit.com), which is why it is
    # its own setting and not a path appended to `qbo_base_url`.
    #
    # UNLIKE every other default here, this one points at NOTHING: `qbo-mock`
    # serves no /connect/oauth2, so the default is a loopback placeholder, not
    # a working local mock. GO-LIVE MUST SET IT — every deployment talking to
    # real Intuit needs USALI_QBO_AUTHORIZE_URL=
    # https://appcenter.intuit.com/connect/oauth2, and setting only
    # USALI_QBO_BASE_URL hands operators a consent URL pointing at their own
    # laptop. `_refuse_dev_secrets_in_prod` will NOT catch that: it exempts
    # loopback hosts as development mocks, and this value is loopback.
    # There is no companion redirect-URI setting: that is derived from
    # `public_base_url` (see `integrations_api.qbo_redirect_uri`).
    qbo_authorize_url: str = "http://127.0.0.1:9200/connect/oauth2"
    # Intuit's OAuth2 TOKEN host — a third host distinct from BOTH the consent
    # UI (`appcenter.intuit.com/connect/oauth2`) AND the Accounting v3 API host
    # (`sandbox-quickbooks.api.intuit.com` or `quickbooks.api.intuit.com`):
    # real Intuit exchanges authorization codes and refreshes tokens at
    # `https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer`.
    #
    # Empty by default so `usali qbo-mock` and tests keep posting token grants
    # to `qbo_base_url + "/oauth2/v1/tokens/bearer"`. When set to a non-empty
    # non-loopback URL in production, `_refuse_dev_secrets_in_prod` enforces
    # HTTPS because HTTP Basic client credentials and refresh tokens ride on
    # every request to this endpoint.
    qbo_token_url: str = ""

    # Xero Accounting API (Phase 0C). Defaults target the local mock; go-live
    # sets USALI_XERO_* to https://api.xero.com,
    # https://login.xero.com/identity/connect/authorize,
    # https://identity.xero.com/connect/token, and https://api.xero.com/connections.
    xero_base_url: str = "http://127.0.0.1:9201"
    xero_authorize_url: str = "http://127.0.0.1:9201/identity/connect/authorize"
    xero_token_url: str = ""
    xero_connections_url: str = ""
    xero_client_id: str = "mock"
    xero_client_secret: str = "mock"

    # Payroll provider (Pillar C2). Which adapter the app uses; defaults target
    # the local mocks (`usali gusto-mock` / `usali adp-mock`). Go-live points
    # these at the real sandbox/production endpoints via USALI_* env.
    payroll_provider: str = "gusto"  # "gusto" | "adp"
    gusto_base_url: str = "http://127.0.0.1:9300"
    gusto_api_token: str = "mock"
    gusto_company_id: str = "mock"
    adp_base_url: str = "http://127.0.0.1:9301"
    adp_client_id: str = "mock"
    adp_client_secret: str = "mock"

    # CRM demand feed (Pillar J). Which adapter serves forward-looking
    # demand; EMPTY means the feature is off (the feed factory returns
    # None and the pull surface refuses loudly). Defaults target the
    # local mocks (`usali delphi-mock` / `usali tripleseat-mock`);
    # go-live points these at real endpoints via USALI_* env.
    crm_provider: str = ""  # "delphi" | "tripleseat" | "" = off
    delphi_base_url: str = "http://127.0.0.1:9400"
    delphi_subscription_key: str = "mock"
    tripleseat_base_url: str = "http://127.0.0.1:9401"
    tripleseat_api_key: str = "mock"

    # Bank aggregator (OH-28 / ADR-012). Defaults target the local mock
    # (`usali plaid-mock`, port 9500). Go-live points at Plaid sandbox/prod
    # with real client_id/secret via USALI_PLAID_* env.
    plaid_base_url: str = "http://127.0.0.1:9500"
    plaid_client_id: str = "mock"
    plaid_secret: str = "mock"

    # A labor-variance line is flagged when |actual - estimate| exceeds this
    # percentage of the estimate (Pillar C3). A flag on the statement, not a
    # notification pipeline.
    labor_variance_alert_pct: int = 10

    # Scheduling (Pillar D1). A shift longer than the threshold projects with an
    # assumed unpaid meal (mirroring how such a day actually punches); rest
    # between consecutive shifts under the floor raises a clopening warning.
    schedule_meal_threshold_hours: int = 6
    schedule_meal_deduction_minutes: int = 30
    schedule_min_rest_hours: int = 10

    # Adherence (Pillar D3): the |punched - scheduled| threshold, in minutes,
    # at or above which an elapsed day flags a `deviation` exception.
    schedule_adherence_deviation_minutes: int = 60

    # OIDC / Keycloak (Pillar A1). Defaults target the local `docker compose`
    # Keycloak realm; production points these at the deployed issuer via
    # USALI_OIDC_* env. `oidc_audience` is the JWT `aud` the resource server
    # requires. It is a DEDICATED audience emitted by the operator-portal
    # client's `usali-api-audience` protocol mapper (keycloak/realm-usali.json).
    # Do NOT assume Keycloak supplies "account" — a realm client with no
    # audience mapper issues tokens with NO `aud` claim at all, which the
    # verifier rejects (401) and the SPA turns into a login loop.
    # tests/test_oidc_realm_contract.py pins realm mapper == this value.
    oidc_issuer: str = "http://localhost:9080/realms/usali"
    oidc_jwks_url: str = (
        "http://localhost:9080/realms/usali/protocol/openid-connect/certs"
    )
    oidc_audience: str = "usali-api"
    # Operator authentication mode (Sprint 2 passwordless auth).
    # "password" (default) preserves all dev/demo/test password flows;
    # "passwordless" (set via USALI_AUTH_MODE=passwordless in PROD) provisions
    # Keycloak accounts with zero password credential and empty requiredActions
    # so operators sign in via Email OTP + WebAuthn Passkeys.
    auth_mode: Literal["password", "passwordless"] = "password"

    # Field-level encryption (A2.2). AES-256-GCM key as base64(32 bytes). The
    # default is DEV/TEST ONLY — production MUST set USALI_FIELD_ENCRYPTION_KEY
    # (AWS Secrets Manager). Rotating the key makes existing ciphertext
    # undecryptable (no envelope/versioning yet — that is a Pillar C concern).
    field_encryption_key: str = _DEV_DEFAULT_FIELD_ENCRYPTION_KEY

    # Keycloak admin API (Pillar A2.3 onboarding). The app provisions/disables
    # operator users via a confidential service-account client (`usali-admin`).
    # Dev defaults target local Keycloak; prod overrides via USALI_KC_ADMIN_*.
    kc_admin_base_url: str = "http://localhost:9080"
    kc_admin_realm: str = "usali"
    kc_admin_client_id: str = "usali-admin"
    kc_admin_client_secret: str = "dev-admin-secret"

    # Time & attendance (Pillar B1). A punch before this hour (property-local)
    # is attributed to the PRIOR business date, matching the PMS night audit.
    punch_business_day_cutoff_hour: int = 4

    # Punch photos: encrypted on disk in dev; S3 + SSE-KMS in prod. Purged this
    # many days after the timecard is approved (the purge job lands in B2).
    photo_store_dir: Path = Path("punch-photos")
    punch_photo_retention_days: int = 90
    # Cloud demo (K1): a non-empty bucket name selects the GCS-backed
    # store (app-side ciphertext; Cloud Run disks are ephemeral). Empty
    # keeps the local encrypted-file store — the dev/pilot default.
    photo_store_gcs_bucket: str = ""
    # Admin night-audit inbox archive: encrypted local directory fallback
    # (separate from `inbox_dir` so ingestion boundary tests stay untouched).
    # When `photo_store_gcs_bucket` is set, inbox blobs live in that CMEK
    # bucket under `inbox/org-{org_id}/...` with a 90-day lifecycle rule.
    inbox_store_dir: Path = Path("data/inbox_archive")

    # Face-verified clock-in (Pillar F). Ships DARK: matching is off until
    # explicitly enabled, and the kiosk falls back to the search-only flow.
    # Thresholds are model-calibrated BEFORE enabling (plan decision 8):
    # `verified` requires score >= threshold AND a top1-top2 margin — a close
    # second-best is grey, never a guess. Model files live outside the repo
    # (sha256-pinned fetch script, F2); the dir is where they land.
    biometric_matching_enabled: bool = False
    face_model_dir: Path = Path("models/face")
    face_match_threshold: float = 0.60
    face_match_margin: float = 0.10
    # The version label of the employee notice-at-collection document in
    # force. Enrollment stamps it on the template row — the compliance
    # artifact is the data model. Empty is allowed only outside production.
    biometric_notice_version: str = ""

    # Biweekly payroll periods are derived deterministically from this anchor
    # (a Monday). period_index = (business_date - anchor).days // 14.
    payroll_period_anchor: date = date(2026, 1, 5)

    # Client-side-sealed PII (Pillar C1). The recipient PRIVATE key lives in an
    # HSM in prod (HsmOpener, a deploy-time drop-in) — these dev settings feed the
    # SoftwareOpener for local/test only. `pii_hpke_private_key` is base64(PKCS8).
    pii_hpke_key_id: str = "dev-1"
    pii_hpke_private_key: str = ""  # set by the test/dev bootstrap; empty in prod
    # Production deployments without payroll/sealed PII enabled set
    # USALI_PII_OPENER_MODE=disabled to install a fail-closed DisabledOpener
    # (zero private keys loaded; refuses all PII seal/open calls). Default
    # "required" keeps the startup fail-fast refusal in prod until an HSM exists.
    pii_opener_mode: Literal["required", "disabled"] = "required"

    # Notification/OTP delivery seam (Track B/B1, D-B6). "console" logs the
    # link/code and sends nothing (dev default); "smtp" is the B2 email adapter
    # that makes self-serve signup actually reachable by a stranger. There is
    # still NO SMS vendor -- SmtpNotifier.send_sms raises rather than pretend.
    notifier: str = "console"

    # SMTP delivery (notifier="smtp"). Deliberately vendor-neutral: SendGrid,
    # Mailgun, Postmark, SES and a self-hosted MTA all speak this, so the vendor
    # choice is a deploy-time credential, not a code change. `smtp_from` is the
    # envelope/header From and must be an address the relay is allowed to send
    # for (SPF/DKIM), which is why a blank one fails fast instead of bouncing
    # silently. Username/password may be empty for a network-authorised relay.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    # STARTTLS on the standard submission port. Off only for a local test relay.
    smtp_starttls: bool = True
    smtp_timeout_seconds: float = 15.0

    # Serving-process log level (see logging_setup.configure_logging). INFO so
    # the app's own usali.* records — including the console notifier's OTP line
    # — reach stdout / Cloud Run; nothing configured logging before, so they
    # were dropped below the root logger's WARNING default.
    log_level: str = "INFO"

    # Public base URL the invite/signup links point at (usali invite CLI).
    public_base_url: str = "http://localhost:8100"

    # Provisioner DB role (D-B7): the signup-completion path connects as this
    # least-privilege role to write ONLY organization + role_assignment. In dev
    # these match scripts/dev_pg_init.sql; prod overrides via USALI_PROVISIONER_*.
    provisioner_db_role: str = "usali_provisioner"
    provisioner_db_password: str = "usali_provisioner"

    # Signup abuse guards (Track B/B1). Per-target OTP request ceiling and the
    # per-invite completion attempt ceiling, each over the sliding window below.
    signup_otp_max_per_window: int = 5
    signup_rate_window_seconds: int = 3600

    # Where unsupported-PMS demand requests are routed (Track B/B1 Part-2).
    # Empty in dev -> the ConsoleNotifier just logs it; a real address in prod.
    admin_notify_email: str = ""

    # Emailed night-audit intake (OH-23). The mail worker that receives a
    # message for an intake address signs `timestamp + "\n" + body` with
    # `email_intake_secret` under HMAC-SHA256 and posts it to the webhook;
    # `usali.intake.verify_signature` is where that is checked, and the dev
    # default above is refused in production. `email_intake_domain` is the
    # domain the per-property addresses are minted under and is what the
    # property page shows the operator. `email_intake_max_bytes` caps the
    # webhook body; D-OH23.2 is where the 25 MB figure and its reasoning are
    # recorded.
    # `email_intake_window_seconds` is how far a signed timestamp may sit from
    # now, in either direction, before the call is refused as a replay.
    email_intake_secret: str = _DEV_DEFAULT_EMAIL_INTAKE_SECRET
    email_intake_domain: str = "intake.example.test"
    email_intake_max_bytes: int = 25 * 1024 * 1024
    email_intake_window_seconds: int = 300

    # AI Owner Copilot & Morning Briefing LLM provider (OH-21).
    # "deterministic" (default) synthesizes prose locally from computed Python
    # facts with zero outbound HTTP calls; "gemini" sends compact, disclosure-safe
    # JSON facts to Google's Generative Language API via the `x-goog-api-key`
    # header. `llm_base_url` is guarded by `_CREDENTIAL_URL_FIELDS` (HTTPS in prod).
    llm_provider: str = "deterministic"  # "deterministic" | "gemini"
    llm_model: str = "gemini-3.5-flash-lite"
    llm_api_key: str = ""
    llm_base_url: str = "https://generativelanguage.googleapis.com"

    # Self-serve subscription billing (OH-19, Sprint 4).
    # "none" (default) keeps self-hosted installs free of billing requirements;
    # "mock" selects LocalMockBillingProvider for local dev/CI; "stripe" talks
    # to Stripe REST v1 over httpx and verifies HMAC-SHA256 webhooks.
    billing_provider: Literal["none", "mock", "stripe"] = "none"
    stripe_secret_key: str = ""
    stripe_webhook_secret: str = ""
    stripe_price_id: str = ""
    stripe_core_price_id: str = ""
    stripe_base_url: str = "https://api.stripe.com"
    billing_trial_days: int = 30
    billing_price_display: str = "$149 / property / month"
    billing_core_price_display: str = "$49 / property / month"
    # Phase 0D: Multi-currency Stripe pricing, automatic tax, VAT/GST ID
    # collection, and regional Local Payment Methods (all opt-in, default off
    # so existing US PROD/DEMO behavior is 100% unchanged).
    stripe_price_ids_by_currency: str = ""
    stripe_core_price_ids_by_currency: str = ""
    stripe_automatic_tax_enabled: bool = False
    stripe_tax_id_collection_enabled: bool = False
    stripe_local_payment_methods_enabled: bool = False

    # Direct Cloud PMS API connectors (Phase 1C / 2A — Mews, Cloudbeds & Apaleo).
    # All optional with safe HTTPS defaults; credential URLs are enforced
    # HTTPS-only for non-loopback hosts in production via _CREDENTIAL_URL_FIELDS.
    mews_base_url: str = "https://api.mews.com"
    mews_client_token: str = ""
    cloudbeds_base_url: str = "https://api.cloudbeds.com/api/v1.2"
    cloudbeds_authorize_url: str = "https://hotels.cloudbeds.com/api/v1.1/oauth"
    cloudbeds_token_url: str = "https://hotels.cloudbeds.com/api/v1.1/access_token"
    cloudbeds_client_id: str = ""
    cloudbeds_client_secret: str = ""
    apaleo_base_url: str = "https://api.apaleo.com"
    apaleo_authorize_url: str = "https://identity.apaleo.com/connect/authorize"
    apaleo_token_url: str = "https://identity.apaleo.com/connect/token"
    apaleo_client_id: str = ""
    apaleo_client_secret: str = ""

    # EU/DACH & UK Open Banking aggregators (Phase 2A — Enable Banking & TrueLayer).
    enable_banking_base_url: str = "https://api.enablebanking.com"
    enable_banking_app_id: str = ""
    enable_banking_private_key: str = ""
    truelayer_base_url: str = "https://api.truelayer.com"
    truelayer_auth_url: str = "https://auth.truelayer.com"
    truelayer_client_id: str = ""
    truelayer_client_secret: str = ""

    @property
    def is_production(self) -> bool:
        # Fail closed: anything not explicitly a known non-prod env is treated as
        # production, so a typo like USALI_ENV=production still trips the guards.
        return self.env.strip().lower() not in {"dev", "test", "local"}

    @model_validator(mode="after")
    def _refuse_dev_secrets_in_prod(self) -> "Settings":
        # In production no committed dev-default secret may be in effect. The
        # field key would make every PII column decryptable by anyone with the
        # repo; the intake secret would let anyone with the repo sign a mail
        # webhook call. Fail closed at construction so nothing can run under one.
        if self.is_production:
            for field_name, (dev_default, remedy) in _DEV_DEFAULT_SECRETS.items():
                if getattr(self, field_name) == dev_default:
                    raise ValueError(
                        f"{field_name} is the dev default but env=prod; {remedy}"
                    )
        # These clients transmit API credentials and, for payroll, opened PII.
        # Match the JWKS client's fail-closed transport posture: cleartext is
        # acceptable only for a loopback development mock, never a remote host.
        if self.is_production:
            for field_name in _CREDENTIAL_URL_FIELDS:
                value = str(getattr(self, field_name))
                parts = urlsplit(value)
                if parts.scheme.lower() != "https" and parts.hostname not in _LOOPBACK_HOSTS:
                    raise ValueError(
                        f"{field_name} must use HTTPS for a non-loopback host in production"
                    )
            for opt_url_field in ("qbo_token_url", "xero_token_url", "xero_connections_url"):
                opt_url = str(getattr(self, opt_url_field)).strip()
                if opt_url:
                    parts = urlsplit(opt_url)
                    if (
                        parts.scheme.lower() != "https"
                        and parts.hostname not in _LOOPBACK_HOSTS
                    ):
                        raise ValueError(
                            f"{opt_url_field} must use HTTPS for a non-loopback host in production"
                        )
        # Production may not compute face templates without a versioned
        # notice-at-collection in force (Civ. Code §1798.100; plan decision
        # 7). Fail at construction so the gap surfaces at deploy, not at the
        # first enrollment.
        if (
            self.is_production
            and self.biometric_matching_enabled
            and not self.biometric_notice_version.strip()
        ):
            raise ValueError(
                "biometric_notice_version is empty but matching is enabled in "
                "production; set USALI_BIOMETRIC_NOTICE_VERSION to the employee "
                "notice-at-collection document version in force "
                "(docs/reference/biometric-attendance.md, checklist item 2)"
            )
        return self


def get_settings() -> Settings:
    return Settings()
