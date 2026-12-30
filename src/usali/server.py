import threading
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal, TypeVar

import anyio
from fastapi import Depends, FastAPI, HTTPException, Request, UploadFile
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import Response
from starlette.types import Scope

from usali import integrations
from usali.accounting_provider import QboAccountingAdapter
from usali.adaptors import autoclerk_transaction_summary, opera_trial_balance
from usali.adaptors.magic import is_xml
from usali.adaptors.pdf import extract_words_from_bytes
from usali.adaptors.reader import ACCEPTED_FORMATS, is_pdf, is_xlsx
from usali.ai_api import router as ai_router
from usali.auth import (
    TokenVerifier,
    request_session_factory,
    require_active_org,
    require_operator,
)
from usali.checklist_api import router as checklist_router
from usali.config import Settings, get_settings
from usali.crm_api import router as crm_router
from usali.crm_feed import CrmFeed
from usali.db import make_engine, make_session_factory
from usali.detect import detect_report_signature
from usali.inbox_api import router as inbox_router
from usali.inbox_store import InboxStore, inbox_store_from_settings
from usali.ingestion import ProcessingError, process_bytes, process_document_bytes
from usali.integrations_api import accounting_redirect_uri, qbo_redirect_uri
from usali.integrations_api import callback_router as integrations_callback_router
from usali.integrations_api import router as integrations_router
from usali.keycloak_admin import KeycloakAdmin, KeycloakAdminClient
from usali.face_enrollment import router as face_enrollment_router
from usali.face_match import FaceEmbedder
from usali.arap_api import router as arap_router
from usali.bank_api import router as bank_router
from usali.bank_provider import BankFeedProvider
from usali.billing_api import router as billing_router
from usali.billing_api import webhook_router as billing_webhook_router
from usali.billing_provider import BillingProvider, billing_provider_from_settings
from usali.bridge_api import router as bridge_router
from usali.budget_api import router as budget_router
from usali.daily_reports_api import router as daily_reports_router
from usali.packet_api import router as packet_router
from usali.portfolio_api import router as portfolio_router
from usali.enable_banking_adapter import EnableBankingAdapter
from usali.gl_api import router as gl_router
from usali.mapping_api import router as mapping_router
from usali.plaid_adapter import PlaidAdapter
from usali.truelayer_adapter import TrueLayerAdapter
from usali.kiosk import admin_router as kiosk_admin_router
from usali.kiosk import kiosk_router
from usali.llm_provider import LLMProvider, llm_provider_from_settings
from usali.notifications import Notifier, notifier_from_settings
from usali.opener import DisabledOpener, Opener, SoftwareOpener
from usali.otp import OtpService
from usali.payroll_run_api import router as payroll_run_router
from usali.photo_store import PhotoStore, photo_store_from_settings
from usali.pii_api import router as pii_router
from usali.pms_api import (
    build_pms_provider_from_settings,
    exchange_apaleo_code_from_settings,
    exchange_cloudbeds_code_from_settings,
    pms_callback_router,
)
from usali.pms_api import router as pms_router
from usali.pms_provider import PmsProvider, PmsTokenUpdate
from usali.preview import PreviewPayload, build_financial_preview
from usali.intake_address_api import router as intake_address_router
from usali.intake_api import router as intake_router
from usali.ratelimit import RateLimiter
from usali.recognition import display_name, recognize_vendor
from usali.redaction import redact
from usali.sick_leave_api import router as sick_leave_router
from usali.portal_api import router as portal_router
from usali.property_config_api import router as property_config_router
from usali.night_audit_api import router as night_audit_router
from usali.notifications_api import router as notifications_router
from usali.qbo_client import QboClient, exchange_authorization_code
from usali.schedule_api import router as schedule_router
from usali.signup_api import router as signup_router
from usali.str_api import router as str_router
from usali.support_api import redeem_router as support_redeem_router
from usali.support_api import router as support_router
from usali.tenancy import FOUNDING_ORG_ID, OrgBoundSessionFactory, SessionFactory
from usali.timecard_api import router as timecard_router
from usali.workforce import router as workforce_router
from usali.xero_adapter import exchange_xero_code as exchange_xero_authorization_code


_DEFAULT_DIST = Path(__file__).parent.parent.parent / "frontend" / "dist"

# PMS reports are normally well under 1 MiB. 25 MiB leaves ample room for
# unusually image-heavy exports while keeping one authenticated request from
# consuming an unbounded amount of worker memory.
_MAX_UPLOAD_BYTES = 25 * 1024 * 1024

_T = TypeVar("_T")

_MAX_PREVIEW_BYTES = 10 * 1024 * 1024
_MAX_PREVIEW_PAGES = 80
_PREVIEW_ADAPTERS = {
    ("OPERA", "trial_balance"): (
        opera_trial_balance.parse_trial_balance,
        opera_trial_balance.extract_business_date,
    ),
    ("AUTOCLERK", "transaction_summary"): (
        autoclerk_transaction_summary.parse_transaction_summary,
        autoclerk_transaction_summary.extract_business_date,
    ),
}
_UNREADABLE_HINTS = [
    "Is it a night-audit / trial-balance report (not a single folio or a photo)?",
    "Is it the original PDF your PMS emailed, not a scan?",
]


def _payload_json(p: PreviewPayload) -> dict[str, object]:
    d = asdict(p)
    d["business_date"] = p.business_date.isoformat()
    # net_total is documented as never-a-balance-signal (D8) — it stays on the
    # server-side PreviewPayload dataclass but is deliberately NOT serialized to
    # the client, so nothing downstream can rebuild the dishonest signal from it.
    d.pop("net_total", None)
    for line in d["pnl_lines"]:
        line["amount"] = str(line["amount"])
    for kpi in d["kpis"]:
        kpi["value"] = str(kpi["value"])
    return d


def _parse_preview_sync(data: bytes) -> dict[str, object]:
    """Runs in a worker thread (anyio.to_thread) — all blocking CPU parse work
    lives here so the async event loop is never held during a preview."""
    try:
        words = extract_words_from_bytes(data, max_pages=_MAX_PREVIEW_PAGES)
    except Exception:
        return {"status": "unreadable", "hints": _UNREADABLE_HINTS}
    sig = detect_report_signature(words)
    if sig in _PREVIEW_ADAPTERS:
        parse_fn, date_fn = _PREVIEW_ADAPTERS[sig]
        try:
            business_date = date_fn(words)
            records = parse_fn(words, property_id="PREVIEW", business_date=business_date)
        except Exception:
            return {"status": "unreadable", "hints": _UNREADABLE_HINTS}
        payload = redact(
            build_financial_preview(
                source=sig[0], report_type=sig[1], business_date=business_date, records=records
            )
        )
        return {"status": "ok", "payload": _payload_json(payload)}
    if sig is not None:
        return {"status": "unsupported", "vendor": display_name(sig[0]), "reason": "no_preview_for_report"}
    vendor = recognize_vendor(words)
    if vendor is not None:
        return {"status": "unsupported", "vendor": vendor, "reason": "vendor_not_supported"}
    return {"status": "unreadable", "hints": _UNREADABLE_HINTS}


def _exchange_qbo_code_from_settings(code: str) -> str:
    """The default QBO code-exchange seam (OH-17 Task 11): trade Intuit's
    single-use authorization code for the tenant's refresh token.

    Settings and NOT the credential row, unlike every other integration seam
    in `create_app`: `client_id`/`client_secret` here are OUR Intuit
    APPLICATION's, deployment config shared by every tenant, and the whole
    point of this call is that the tenant has no credential row yet — the
    token it returns is what creates one.

    `redirect_uri` comes from the same `qbo_redirect_uri` the consent URL
    used, because Intuit compares the two byte-for-byte.
    """
    settings = get_settings()
    return exchange_authorization_code(
        code,
        base_url=settings.qbo_base_url,
        client_id=settings.qbo_client_id,
        client_secret=settings.qbo_client_secret,
        redirect_uri=qbo_redirect_uri(settings),
        token_url=settings.qbo_token_url,
    )


def _exchange_xero_code_from_settings(code: str) -> tuple[str, str]:
    """The default Xero code-exchange seam (Phase 0C): trade Xero's
    single-use authorization code for `(tenant_id, refresh_token)`."""
    settings = get_settings()
    return exchange_xero_authorization_code(
        code,
        base_url=settings.xero_base_url,
        client_id=settings.xero_client_id,
        client_secret=settings.xero_client_secret,
        redirect_uri=accounting_redirect_uri(settings),
        token_url=settings.xero_token_url,
        connections_url=settings.xero_connections_url,
    )


def _shared(build: Callable[[], _T]) -> Callable[[], _T]:
    """Memoize a factory: build lazily ONCE, return that instance forever.

    The FACE ENGINE is the only user left, and its reason is weight, not
    identity: OnnxFaceEngine holds two onnxruntime sessions, which belong to
    the process and not to a request. The lock guards construction only — two
    concurrent first-calls from the threadpool must not each load the models.

    It used to wrap the QBO, payroll and demand-feed seams too, and that is
    gone for good (D-OH17.6). Those are per-TENANT connections: one memoized
    instance is one tenant's credentials answering every tenant's request.
    The QBO half also had a second, narrower justification — one client
    instance was one refresh-token rotation lineage, because the rotated token
    lived in client memory — and `integrations.DbTokenStore` retired it by
    moving the lineage onto the tenant's credential row. Do NOT reintroduce
    memoization for an integration adapter on either ground.
    """
    lock = threading.Lock()
    holder: list[_T] = []

    def get() -> _T:
        with lock:
            if not holder:
                holder.append(build())
            return holder[0]

    return get


def _face_engine_from_settings() -> FaceEmbedder:
    # Imported lazily: OnnxFaceEngine's dependencies are the optional `face`
    # extra, and an install without it must still serve everything else —
    # construction raises FaceModelsMissing, which the enrollment/kiosk
    # routes surface as 503, only when a face route is actually hit.
    from usali.face_match import OnnxFaceEngine

    return OnnxFaceEngine(get_settings().face_model_dir)


def _opener_from_settings(settings: Settings) -> Opener:
    # Accounting-only / non-payroll production deployments explicitly opt into
    # DisabledOpener (zero keys loaded; every PII call fails closed loudly).
    if settings.pii_opener_mode == "disabled":
        return DisabledOpener()
    # Production requires an HSM-backed Opener; C1 does not build one (a deploy-
    # time drop-in against the Protocol, like S3PhotoStore). Refuse to fall back
    # to an in-process private key in prod.
    if settings.is_production:
        raise RuntimeError(
            "production requires an HSM-backed Opener; none is configured "
            "(C1 ships SoftwareOpener for dev/test only)"
        )
    return SoftwareOpener.from_settings(settings)


def _provisioner_session_factory_from_settings(settings: Settings) -> SessionFactory:
    """The least-privilege provisioner session factory (D-B7): an UNBOUND base
    factory connected as usali_provisioner. Unbound on purpose — provision_tenant
    refuses an org-instrumented session; the role's permissive RLS policy lets its
    cross-org writes land without BYPASSRLS."""
    from sqlalchemy.engine import make_url

    prov_url = make_url(settings.db_url).set(
        username=settings.provisioner_db_role,
        password=settings.provisioner_db_password,
    ).render_as_string(hide_password=False)
    return make_session_factory(make_engine(prov_url))


class _SpaStaticFiles(StaticFiles):
    """StaticFiles with an SPA history fallback.

    Client-side routes (`/coverage`, `/upload`, ...) have no file on disk, so a
    browser refresh or bookmark would 404 under plain `StaticFiles(html=True)`.
    A 404 for a non-API path serves `index.html` instead and lets the router in
    the SPA take over. API paths (`api/...`, `ingest`) keep their real 404s —
    matched API routes never reach this mount anyway (it is registered last),
    but *unknown* API paths must not be shadowed by the fallback.

    A path that NAMES A FILE is also excluded, and gets its real 404. Answering
    `/wp-config.php` with a 200 and a page of HTML is not a vulnerability, but
    it is a lie: every automated scanner records the probe as a hit, so a scan
    report reads as a list of successful PHP exploits against a service that
    runs no PHP. Seen live on 2026-08-26, when a scanner got 200s for
    `/wp-content/plugins/hellopress/wp_filemanager.php` and
    `/this_is_a_new_hello_world.php`.
    """

    @staticmethod
    def _is_api_path(path: str) -> bool:
        # `path` is relative to the mount root (no leading slash).
        return path in ("api", "ingest") or path.startswith("api/")

    @staticmethod
    def _names_a_file(path: str) -> bool:
        """True when the path looks like it is asking for a file on disk.

        Two shapes, because scanners use both:

        * a dot in the LAST segment -- `vpn.php`, `backup.sql`, `.env`;
        * a dot-prefixed SEGMENT anywhere -- `.git/HEAD`, `.ssh/id_rsa`,
          `.aws/credentials`, where the filename itself is perfectly ordinary.
          The first version of this checked only the last segment and let
          `/.git/HEAD` through, which is one of the most probed paths there is.

        CONSTRAINT THIS PLACES ON ROUTING: no client-side route may contain a
        dot in its final segment or a dot-prefixed segment, or a refresh of it
        will 404 instead of reaching the router. Every route today is dot-free
        (`/coverage`, `/night-audit`, `/kiosk-devices`), and search params live
        in the query string, which never reaches here. Real assets
        (`/assets/index-abc.js`) DO have a dot, but they exist on disk and are
        served before the fallback is consulted -- only a MISSING file-shaped
        path lands here.
        """
        segments = path.split("/")
        return "." in segments[-1] or any(seg.startswith(".") for seg in segments)

    def _should_fall_back(self, path: str) -> bool:
        return not self._is_api_path(path) and not self._names_a_file(path)

    async def get_response(self, path: str, scope: Scope) -> Response:
        try:
            response = await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            if exc.status_code != 404 or not self._should_fall_back(path):
                raise
            return await super().get_response("index.html", scope)
        if response.status_code == 404 and self._should_fall_back(path):
            return await super().get_response("index.html", scope)
        return response


def create_app(
    *,
    inbox_dir: Path | None = None,
    processed_dir: Path | None = None,
    failed_dir: Path | None = None,
    session_factory: SessionFactory | None = None,
    dist_dir: Path | None = None,
    qbo_client_factory: Callable[[SessionFactory], QboClient | None] | None = None,
    accounting_provider_factory: (
        Callable[[SessionFactory], integrations.ResolvedAccounting | None] | None
    ) = None,
    token_verifier: TokenVerifier | None = None,
    keycloak_admin: KeycloakAdmin | None = None,
    photo_store: PhotoStore | None = None,
    inbox_store: InboxStore | None = None,
    opener: Opener | None = None,
    payroll_provider_factory: (
        Callable[[SessionFactory], integrations.ResolvedPayroll | None] | None
    ) = None,
    face_engine_factory: Callable[[], FaceEmbedder] | None = None,
    crm_feed_factory: Callable[[SessionFactory], CrmFeed | None] | None = None,
    notifier: Notifier | None = None,
    provisioner_session_factory: SessionFactory | None = None,
    admin_notify_email: str | None = None,
    public_base_url: str | None = None,
    verify_integration: (
        Callable[[str, str, dict[str, Any], str | None], None] | None
    ) = None,
    exchange_qbo_code: Callable[[str], str] | None = None,
    exchange_xero_code: Callable[[str], tuple[str, str]] | None = None,
    pms_provider_factory: Callable[..., PmsProvider] | None = None,
    exchange_cloudbeds_code: Callable[[str], PmsTokenUpdate] | None = None,
    exchange_apaleo_code: Callable[[str], PmsTokenUpdate] | None = None,
    bank_provider: BankFeedProvider | None = None,
    bank_providers: dict[str, BankFeedProvider] | None = None,
    billing_provider: BillingProvider | None = None,
    llm_provider: LLMProvider | None = None,
    auth_mode: Literal["password", "passwordless"] | None = None,
) -> FastAPI:
    settings = get_settings()
    # There is NO provider-name fail-fast here any more (OH-17). Two used to
    # live at this spot, refusing to boot on a misspelled USALI_PAYROLL_PROVIDER
    # or USALI_CRM_PROVIDER. Neither string is a runtime switch now — the
    # provider is the active org's `org_integration_credential` row — so those
    # checks would refuse to boot the whole service over a value no request
    # path reads. The names are still VALIDATED where they now matter: at seed
    # time by `property_registry._seed_credential_fields` (which refuses an
    # unknown pair by name), by the DB CHECK the row must satisfy, and by
    # `integrations.resolve_*`, which raises on a provider it cannot build
    # rather than degrading to "not connected".
    inbox = inbox_dir or settings.inbox_dir
    processed = processed_dir or settings.processed_dir
    failed = failed_dir or settings.failed_dir
    app = FastAPI(
        title="Open Hospitality", docs_url=None, redoc_url=None, openapi_url=None
    )
    # The night-audit upload files its artifacts exactly where /ingest does;
    # the router reads the dirs from app.state. `inbox` stays in the triple as
    # the drop directory `usali watch` polls (cli.py::watch); both upload
    # endpoints process from memory and leave it empty, which
    # tests/test_ingestion_boundary.py asserts after each of them:
    # test_ingest_endpoint_leaves_no_raw_bytes_anywhere,
    # test_night_audit_single_upload_leaves_no_raw_bytes_anywhere,
    # test_night_audit_pack_upload_leaves_no_raw_bytes_anywhere.
    app.state.ingest_dirs = (inbox, processed, failed)
    # Per-request sessions (tests inject a factory bound to their engine;
    # the default reads settings once here — the engine connects lazily,
    # so an unused default costs nothing). L3 (decision 3): the OPERATOR
    # surfaces no longer share one app-level factory — require_active_org
    # resolves the token's validated active org per request and stashes
    # an org-bound factory as `request.state.session_factory`, which is
    # what the routers read. Only two app-level factories remain:
    #  - db_session_factory: the UNBOUND base — require_active_org builds
    #    the per-request binding from it, and resolve_org_id's narrow
    #    alias lookup runs on it. Never handed to a handler directly.
    #  - device_session_factory: the kiosk DEVICE surface (X-Kiosk-Token,
    #    no OIDC claim to resolve an org from) stays founding-org-bound —
    #    kiosk multi-org is deferred alongside provisioning (L6+).
    base_factory: SessionFactory = (
        session_factory or make_session_factory(make_engine(settings.db_url))
    )
    app.state.db_session_factory = base_factory
    app.state.device_session_factory = OrgBoundSessionFactory(
        base_factory, FOUNDING_ORG_ID
    )
    # The OIDC resource-server verifier. Tests inject one wired to a local
    # keypair (tests/authkit); the default fetches the realm JWKS lazily.
    app.state.token_verifier = token_verifier or TokenVerifier.from_settings(settings)
    # The Keycloak admin client for operator provisioning (A2.3). Tests inject
    # InMemoryKeycloakAdmin; the default builds the real REST client lazily.
    app.state.keycloak_admin = keycloak_admin or KeycloakAdminClient.from_settings(settings)
    # Operator authentication mode (Sprint 2 passwordless auth). Defaults to
    # settings.auth_mode ("password" in dev/demo/test; "passwordless" in PROD).
    app.state.auth_mode = auth_mode if auth_mode is not None else settings.auth_mode
    # Punch-photo store (B1). Tests inject InMemoryPhotoStore; the default is
    # config-selected (K1): a GCS bucket name picks the cloud store (lazy
    # client, app-side ciphertext), else AES-GCM-encrypted local files under
    # settings.photo_store_dir. Selection lives in photo_store_from_settings —
    # the demo seed uses the same function (one predicate, one function).
    app.state.photo_store = photo_store or photo_store_from_settings(settings)
    # Admin Night-Audit Inbox 90-day encrypted archive (mirrors photo_store).
    app.state.inbox_store = inbox_store or inbox_store_from_settings(settings)
    # Notification seam (B1/D-B6). Tests inject a capturing fake; the default is
    # config-selected (console-only in B1). One instance for the app's lifetime.
    app.state.notifier = notifier or notifier_from_settings(settings)
    # Admin routing address for unsupported-PMS signup demand (B1/Task 6). Tests
    # inject a specific address via _signup_client; the default reads settings.
    app.state.admin_notify_email = (
        admin_notify_email if admin_notify_email is not None
        else settings.admin_notify_email
    )
    # Where the self-serve signup link points (POST /api/signup/request). The
    # request has no trustworthy origin behind a proxy, so the public host is
    # configured, never derived from the request -- an attacker-controlled Host
    # header would otherwise put its own domain in an email we sent.
    app.state.public_base_url = (
        public_base_url if public_base_url is not None else settings.public_base_url
    )
    # Provisioner seam (D-B7): the confined signup-completion path's ONLY
    # elevated credential. Tests inject a factory on the provisioner role; the
    # default builds one from settings. Unbound — provision_tenant refuses an
    # instrumented session.
    app.state.provisioner_session_factory = (
        provisioner_session_factory
        or _provisioner_session_factory_from_settings(settings)
    )
    # OTP + rate-limit singletons for the public signup surface.
    app.state.otp_service = OtpService()
    app.state.signup_rate_limiter = RateLimiter(
        max_events=settings.signup_otp_max_per_window,
        window_seconds=settings.signup_rate_window_seconds,
    )
    # Sealed-PII Opener seam (C1). Tests inject a SoftwareOpener; the default
    # builds one from settings, but env=prod refuses the in-process key entirely
    # (an HSM-backed Opener is a deploy-time drop-in, not shipped in C1).
    app.state.opener = opener or _opener_from_settings(settings)
    # Integration seams (OH-17). All three resolve from the ACTIVE ORG's
    # credential row, so each takes the REQUEST's org-bound session factory
    # (`auth.request_session_factory`) rather than being memoized per process.
    # Handing them the app-level `base_factory` instead would be a cross-tenant
    # bug, not a shortcut: it is unbound, so it would read whatever row the
    # connection can see — and the DB wall is bypassed by a superuser
    # connection, so nothing downstream would catch it.
    #
    # `_shared` is deliberately absent here. It wrapped all three before
    # D-OH17.6, on two rationales that are now both dead: one instance per
    # process is one TENANT's credentials serving every tenant, and QBO's
    # refresh-token rotation lineage moved from client memory onto the
    # credential row (`integrations.DbTokenStore`). Returning None is an
    # ordinary "not connected"; each consumer refuses on its own terms.
    #
    # Tests inject a factory returning a fake: `lambda _factory: fake`.
    app.state.get_qbo_client = qbo_client_factory or integrations.resolve_qbo
    if accounting_provider_factory is not None:
        app.state.get_accounting_provider = accounting_provider_factory
    elif qbo_client_factory is not None:

        def _wrap_qbo_factory(
            factory: SessionFactory,
        ) -> integrations.ResolvedAccounting | None:
            qbo_client = qbo_client_factory(factory)
            if qbo_client is None:
                return None
            return integrations.ResolvedAccounting("qbo", QboAccountingAdapter(qbo_client))

        app.state.get_accounting_provider = _wrap_qbo_factory
    else:
        app.state.get_accounting_provider = integrations.resolve_accounting
    app.state.get_payroll_provider = (
        payroll_provider_factory or integrations.resolve_payroll
    )
    app.state.get_crm_feed = crm_feed_factory or integrations.resolve_crm_feed
    resolved_bank_providers: dict[str, BankFeedProvider] = {}
    default_bank_provider: BankFeedProvider = (
        bank_provider
        if bank_provider is not None
        else PlaidAdapter(
            base_url=settings.plaid_base_url,
            client_id=settings.plaid_client_id,
            secret=settings.plaid_secret,
        )
    )
    resolved_bank_providers[default_bank_provider.provider_name] = default_bank_provider
    _pub_base_bank = str(app.state.public_base_url).rstrip("/")
    if settings.enable_banking_app_id and settings.enable_banking_private_key:
        resolved_bank_providers["enable_banking"] = EnableBankingAdapter(
            base_url=settings.enable_banking_base_url,
            app_id=settings.enable_banking_app_id,
            private_key=settings.enable_banking_private_key,
            redirect_url=f"{_pub_base_bank}/bank",
        )
    if settings.truelayer_client_id and settings.truelayer_client_secret:
        resolved_bank_providers["truelayer"] = TrueLayerAdapter(
            base_url=settings.truelayer_base_url,
            auth_url=settings.truelayer_auth_url,
            client_id=settings.truelayer_client_id,
            client_secret=settings.truelayer_client_secret,
            redirect_uri=f"{_pub_base_bank}/bank",
        )
    if bank_providers is not None:
        resolved_bank_providers.update(bank_providers)
    app.state.bank_providers = resolved_bank_providers
    app.state.bank_provider = (
        bank_provider
        if bank_provider is not None
        else resolved_bank_providers.get("plaid", default_bank_provider)
    )
    # The CONNECT-TIME verification call (D-OH17.8), and the one seam here
    # that is not a resolution: one live provider call made before a
    # credential is stored, so a key that cannot authenticate never becomes a
    # row the checklist would read as `done`. Tests inject a fake that raises
    # or passes; wiring this to a no-op would make D-OH17.8 false in
    # production with the whole suite still green, which is why the default is
    # pinned by a test of its own.
    app.state.verify_integration = (
        verify_integration or integrations.verify_credentials
    )
    # The QBO consent-flow code exchange (OH-17 Task 11). The second seam here
    # that is not a resolution, and the one that CREATES a credential row:
    # `connect` refuses a pasted refresh token (D-OH17.10), so this is the
    # only path by which `accounting` is ever connected. Tests inject a spy;
    # wiring the default to a stub returning a constant would make the whole
    # OAuth flow false in production with the suite green, which is why the
    # default is pinned by a test of its own — the same hole
    # `verify_integration` above closes for D-OH17.8.
    app.state.exchange_qbo_code = exchange_qbo_code or _exchange_qbo_code_from_settings
    app.state.exchange_xero_code = exchange_xero_code or _exchange_xero_code_from_settings
    app.state.build_pms_provider = pms_provider_factory or build_pms_provider_from_settings
    if exchange_cloudbeds_code is not None:
        app.state.exchange_cloudbeds_code = exchange_cloudbeds_code
    else:
        _pub_base = str(app.state.public_base_url)
        app.state.exchange_cloudbeds_code = (
            lambda code, _base=_pub_base: exchange_cloudbeds_code_from_settings(
                code, public_base_url=_base
            )
        )
    if exchange_apaleo_code is not None:
        app.state.exchange_apaleo_code = exchange_apaleo_code
    else:
        _pub_base_apaleo = str(app.state.public_base_url)
        app.state.exchange_apaleo_code = (
            lambda code, _base=_pub_base_apaleo: exchange_apaleo_code_from_settings(
                code, public_base_url=_base
            )
        )
    # Face engine seam (F3). Tests inject a fake; the default loads the ONNX
    # models lazily on the first face route and is SHARED for the app's
    # lifetime (two onnxruntime sessions per process, not per request).
    app.state.get_face_engine = _shared(
        face_engine_factory or _face_engine_from_settings
    )
    # AI Owner Copilot & Morning Briefing LLM provider seam (OH-21).
    # Defaults to deterministic mode unless USALI_LLM_PROVIDER=gemini with a
    # configured API key; tests inject a deterministic or mocked provider.
    app.state.llm_provider = llm_provider or llm_provider_from_settings(settings)
    # Self-serve subscription billing provider seam (OH-19, Sprint 4).
    # Defaults to DisabledBillingProvider ("none") unless configured via
    # USALI_BILLING_PROVIDER=mock|stripe.
    app.state.billing_provider = (
        billing_provider
        if billing_provider is not None
        else billing_provider_from_settings(settings)
    )
    # Every operator router: authentication+role gate first, then the
    # active-org resolution (L3) — its 400/403 refusals fire before any
    # handler, and it stashes the request's org-bound session factory.
    operator_gates = [Depends(require_operator), Depends(require_active_org)]
    app.include_router(portal_router, dependencies=operator_gates)
    app.include_router(ai_router, dependencies=operator_gates)
    app.include_router(workforce_router, dependencies=operator_gates)
    app.include_router(property_config_router, dependencies=operator_gates)
    # The night-audit email address and its event log (D-OH23.8): the same
    # prefix and the same gates as the property-config routes above.
    app.include_router(intake_address_router, dependencies=operator_gates)
    app.include_router(night_audit_router, dependencies=operator_gates)
    app.include_router(notifications_router, dependencies=operator_gates)
    app.include_router(daily_reports_router, dependencies=operator_gates)
    app.include_router(budget_router, dependencies=operator_gates)
    app.include_router(bridge_router, dependencies=operator_gates)
    app.include_router(arap_router, dependencies=operator_gates)
    app.include_router(packet_router, dependencies=operator_gates)
    app.include_router(portfolio_router, dependencies=operator_gates)
    app.include_router(checklist_router, dependencies=operator_gates)
    # The per-tenant connect surface (OH-17). EVERY route inside narrows to
    # org_admin through its own `require_integration_admin` — the read too,
    # unlike the checklist — so the outer gate here is only authentication.
    app.include_router(integrations_router, dependencies=operator_gates)
    # The GL surface (OH-27). Reads ride these gates; every mutation inside
    # narrows to org_admin through its own `require_gl_admin`.
    app.include_router(gl_router, dependencies=operator_gates)
    # The mapping editor surface (OH-20 / ADR-013). Reads ride operator gates;
    # override mutations and open-period re-apply narrow to org_admin.
    app.include_router(mapping_router, dependencies=operator_gates)
    # Bank feeds and reconciliation (OH-28 / ADR-012). Reads ride operator
    # gates; connection management narrows to org_admin, sync/match to
    # org_admin | accountant.
    app.include_router(bank_router, dependencies=operator_gates)
    # The Intuit OAuth callback, and it is included with NO dependencies on
    # purpose (D-OH17.11): it arrives as a top-level browser navigation with
    # no bearer token and no active-org header, so both gates above would
    # refuse it. Its ONLY authorization is the HMAC-signed `state` it verifies
    # itself, which is why it is a separate router — "ungated" is then a fact
    # about this line rather than a comment somebody can quietly falsify by
    # adding `dependencies=` here. Do not merge it back into
    # `integrations_router`; do not add gates to it.
    app.include_router(integrations_callback_router)
    # Direct Cloud PMS API connectors (Phase 1C — Mews & Cloudbeds):
    # authenticated management/sync rides operator_gates; Cloudbeds OAuth2
    # callback is mounted ungated and verifies domain-tagged `pms_cloudbeds:` HMAC state.
    app.include_router(pms_router, dependencies=operator_gates)
    app.include_router(pms_callback_router)
    # Face-template enrollment (F3). Route-level require_onboarder narrows to
    # org_admin/property_gm — require_operator is only the outer gate.
    app.include_router(face_enrollment_router, dependencies=operator_gates)
    app.include_router(kiosk_admin_router, dependencies=operator_gates)
    # Timecard review/approval. The router's own require_approver narrows this
    # further to org_admin/property_gm — require_operator is only the outer gate.
    app.include_router(timecard_router, dependencies=operator_gates)
    # Schedule builder (D1). The router's own require_scheduler narrows every
    # route to org_admin/property_gm — require_operator is only the outer gate.
    app.include_router(schedule_router, dependencies=operator_gates)
    # CRM pull (J4). The router's require_crm_scheduler narrows to
    # org_admin/property_gm (demand is a manager surface) — the outer
    # gate is only authentication, like the schedule router.
    app.include_router(crm_router, dependencies=operator_gates)
    # Sealed-PII vault (C1). The public-key route needs only an authenticated
    # operator; the profile write/status routes (Task 6) add require_payroll_admin
    # on top of this outer gate.
    app.include_router(pii_router, dependencies=operator_gates)
    # E4: sick-leave balance/usage/adjustments -- payroll-admin-gated inside
    # the router, operator-authenticated at the door like the vault.
    app.include_router(sick_leave_router, dependencies=operator_gates)
    # Pay-run execution/results (C2). Route-level require_payroll_admin composes
    # on top of this outer operator gate (same pattern as the vault routes).
    app.include_router(payroll_run_router, dependencies=operator_gates)
    # Consent-gated support access (Sprint 3): tenant owner grant management
    # rides operator_gates (and support sessions are permanently blocked from it),
    # while support redemption/session-end live on a separate router gated only
    # on platform_support (no standing org membership).
    app.include_router(support_router, dependencies=operator_gates)
    app.include_router(support_redeem_router)
    # Self-serve Stripe billing (OH-19, Sprint 4): status/checkout/portal ride
    # operator_gates (mutations narrowed to org_admin inside billing_api);
    # the Stripe webhook router is ungated and authenticates via HMAC-SHA256.
    app.include_router(billing_router, dependencies=operator_gates)
    app.include_router(billing_webhook_router)
    # Admin Night-Audit Inbox: org_admin-only archive, safe preview, and reprocess.
    app.include_router(inbox_router, dependencies=operator_gates)
    # STR / Weekly STAR competitive benchmarking (OH-13): reads ride property access,
    # direct upload narrows to org_admin | property_gm (blocked on support sessions).
    app.include_router(str_router, dependencies=operator_gates)
    # Device-authenticated (X-Kiosk-Token), NOT an operator session — so this
    # router is deliberately included without require_operator.
    app.include_router(kiosk_router)
    # Public, UNGATED signup surface (Track B/B1) — like kiosk_router, mounted
    # without operator_gates. Its own invite + OTP checks are the gate.
    app.include_router(signup_router)
    # The emailed night-audit webhook (OH-23, D-OH23.2). The third non-OIDC
    # surface, and mounted without operator_gates for the same reason as the
    # two above: its authentication is the HMAC over the posted body, checked
    # inside the route. Unlike the kiosk it is multi-org by construction — the
    # intake address row is what resolves the tenant.
    app.include_router(intake_router)
    # A ceiling on the route, keyed globally rather than per client IP: one
    # worker posts here (D-OH23.1), so there is no per-client budget to hand
    # out. A 429 is non-2xx, which is what makes the worker forward to the
    # fallback mailbox rather than drop the message under a flood.
    app.state.intake_rate_limiter = RateLimiter(max_events=120, window_seconds=60.0)

    @app.post("/ingest", dependencies=operator_gates)
    async def ingest(request: Request, file: UploadFile) -> dict[str, object]:
        # The request's org-bound factory (L3): the upload lands inside
        # the caller's validated active org — require_active_org stashed
        # the factory, and both walls confine every row process_bytes
        # writes. The session opens FIRST: opening it is what fires the
        # deferred alias -> org_id resolution, so a token whose org has
        # no DB row refuses (403) before any processing, and the failed
        # IngestBatch and error record a refusable upload produces land
        # in the caller's own org rather than under whatever org a later
        # session would resolve.
        factory = request_session_factory(request)
        with factory() as session:
            upload_name = file.filename or "upload"
            # Multipart filenames are attacker-controlled. Keep them as a
            # display name only: path components (including Windows separators
            # on a Linux server) must never influence where the API writes.
            if (
                upload_name in {".", ".."}
                or "/" in upload_name
                or "\\" in upload_name
                or "\x00" in upload_name
            ):
                raise HTTPException(status_code=422, detail="unsafe upload filename")

            payload = await file.read(_MAX_UPLOAD_BYTES + 1)
            if len(payload) > _MAX_UPLOAD_BYTES:
                raise HTTPException(status_code=413, detail="upload too large")
            # Magic bytes, never the suffix: the is_pdf/is_xlsx pair that
            # usali.adaptors.reader.read_words_from_bytes dispatches on, and
            # ingestion.process_bytes reads through, so this boundary and the
            # reader decide a format the same way.
            if not (is_pdf(payload) or is_xlsx(payload) or is_xml(payload)):
                raise HTTPException(
                    status_code=422, detail=f"upload must be a {ACCEPTED_FORMATS}"
                )

            try:
                # From memory (design D1): the payload is never written
                # anywhere. `upload_name` is the display name process_bytes
                # records as source_file and uses as the artifact stem, which
                # is why the scrub above still matters.
                if is_xml(payload):
                    results = process_document_bytes(
                        session, payload, upload_name,
                        processed_dir=processed, failed_dir=failed,
                    )
                    r = results[0]
                else:
                    r = process_bytes(
                        session, payload, upload_name,
                        processed_dir=processed, failed_dir=failed,
                    )
            except ProcessingError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {
            "pms_source": r.pms_source,
            "report_type": r.report_type,
            "property_id": r.property_id,
            "business_date": r.business_date.isoformat(),
            "staged": r.staged,
            "mapped": r.mapped,
            "unmapped": r.unmapped,
            "skipped": r.skipped,
        }

    app.state.preview_rate_limiter = RateLimiter(max_events=20, window_seconds=60.0)
    # Hard ceiling across ALL callers, independent of the per-IP key: the global
    # limiter is the cap that holds even if the per-IP host is spoofable.
    app.state.preview_global_limiter = RateLimiter(max_events=300, window_seconds=60.0)

    @app.post("/api/preview")  # PUBLIC: no operator_gates, no session, persists nothing
    async def preview(request: Request) -> dict[str, object]:
        # Per-IP limiter FIRST, then the global ceiling — so a single abusive IP
        # is rejected on its own budget BEFORE it can consume a token from the
        # shared 300/min global budget and 429 every other caller. Per-IP trusts
        # request.client.host, which behind a proxy is only trustworthy if
        # uvicorn's forwarded_allow_ips is restricted to the proxy CIDR (deploy-
        # side follow-up, tracked); the global ceiling below is the hard cap that
        # holds regardless of any per-IP spoofing.
        limiter: RateLimiter = request.app.state.preview_rate_limiter
        client_ip = request.client.host if request.client else "unknown"
        if not limiter.allow(client_ip):
            raise HTTPException(
                status_code=429,
                detail="too many previews; try again shortly",
                headers={"Retry-After": "60"},
            )
        # Hard ceiling across ALL callers — a single constant key caps total
        # preview volume regardless of how many distinct (possibly spoofed)
        # client IPs appear.
        global_limiter: RateLimiter = request.app.state.preview_global_limiter
        if not global_limiter.allow("global"):
            raise HTTPException(
                status_code=429,
                detail="the preview is busy; try again shortly",
                headers={"Retry-After": "60"},
            )
        if "application/pdf" not in request.headers.get("content-type", ""):
            raise HTTPException(status_code=415, detail="please upload a PDF")
        # Early Content-Length reject: refuse an over-large upload before we
        # stream a single byte (the streamed cap below still enforces the true
        # size, since Content-Length can lie or be absent under chunked).
        cl = request.headers.get("content-length")
        if cl and cl.isdigit() and int(cl) > _MAX_PREVIEW_BYTES:
            raise HTTPException(status_code=413, detail="file too large")
        # Stream the raw PDF body with a hard cap — never spool guest PII / card
        # PANs to an on-disk SpooledTemporaryFile (which multipart would do).
        # NOTE: this read is bounded in SIZE (10 MB) but not in TIME — a slow-
        # trickle upload can hold the stream open. The pilot relies on the Cloud
        # Run request timeout as the wall-clock bound; if we outgrow that, the
        # alternative is an in-process concurrency semaphore around the
        # stream+parse (deploy-side, no behavior change here).
        buf = bytearray()
        async for chunk in request.stream():
            buf.extend(chunk)
            if len(buf) > _MAX_PREVIEW_BYTES:
                raise HTTPException(status_code=413, detail="file too large")
        data = bytes(buf)
        if data[:5] != b"%PDF-":
            raise HTTPException(status_code=415, detail="please upload a PDF")
        # The whole detect -> parse -> build -> redact phase is synchronous CPU
        # work that would otherwise block the entire async event loop (stalling
        # ALL routes) for the parse duration, anonymously triggerable. Run it in
        # a worker thread so the loop stays free. Fail-closed to "unreadable" on
        # an over-long PDF (page ceiling) lives inside the helper; a wall-clock/
        # CPU timeout for a small-but-pathological (decompression-bomb) PDF is a
        # documented residual for the pilot — bounded for now by the 10MB size
        # cap + the page ceiling; tracked as a follow-up.
        return await anyio.to_thread.run_sync(_parse_preview_sync, data)

    # Serve the built portal SPA when a frontend build exists. Mounted LAST so
    # the /api/* and /ingest routes above always win; without a build the app
    # is API-only (backend tests and CLI users never need node).
    if (dist := dist_dir or _DEFAULT_DIST).is_dir():
        app.mount("/", _SpaStaticFiles(directory=dist, html=True), name="spa")

    return app
