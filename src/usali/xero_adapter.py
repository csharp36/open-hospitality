"""Xero Accounting API adapter & OAuth2 code exchange (Phase 0C).

Targets Xero's `POST /api.xro/2.0/ManualJournals` endpoint (available on
Starter/Core/Plus tiers) and OAuth2 token/connections endpoints:
- Refresh-token rotation via HTTP Basic auth (`client_id:client_secret`)
  persisted through the shared `TokenStore` port (`DbTokenStore` in prod).
- Every API call sends `Authorization: Bearer <access>`,
  `Xero-tenant-id: <tenant_id>`, `Idempotency-Key: <idempotency_key>`, and
  `Accept: application/json`.
- 401 triggers ONE refresh + retry; 429 honors `Retry-After` up to
  `_MAX_ATTEMPTS` total attempts.
- Unparseable upstream bodies (proxy/WAF HTML) are NEVER echoed into
  `AccountingError` (the unauthenticated OAuth callback renders error text).
"""

from __future__ import annotations

import base64
import logging
import threading
import time
from typing import Any

import httpx

from usali.accounting_provider import AccountingError, AccountingUnreachable
from usali.gl_posting import JePlan
from usali.qbo_client import TokenStore

_MAX_ATTEMPTS = 3  # total POST attempts when throttled (429)
_TOKEN_PATH = "/connect/token"
_CONNECTIONS_PATH = "/connections"
_MANUAL_JOURNALS_PATH = "/api.xro/2.0/ManualJournals"

# Module-level sleep hook so tests can stub throttle backoff cleanly.
_sleep = time.sleep

logger = logging.getLogger("usali.xero")


def _retry_after_seconds(resp: httpx.Response) -> float:
    try:
        return float(resp.headers.get("Retry-After", "1"))
    except ValueError:
        return 1.0


def _unparseable(resp: httpx.Response, context: str = "Xero") -> str:
    """Safe stand-in for non-JSON / unexpected upstream error bodies."""
    logger.warning(
        "unparseable %s response: status=%s content_type=%s body=%r",
        context,
        resp.status_code,
        resp.headers.get("content-type"),
        resp.text[:500],
    )
    return f"unparseable {resp.status_code} response from {context}"


def _json_object(resp: httpx.Response, what: str) -> dict[str, Any]:
    try:
        payload = resp.json()
    except ValueError:
        raise AccountingError(
            resp.status_code, f"{what}: {_unparseable(resp)}", prefix="Xero"
        ) from None
    if not isinstance(payload, dict):
        raise AccountingError(
            resp.status_code, f"{what}: {_unparseable(resp)}", prefix="Xero"
        )
    return payload


def _error_message(resp: httpx.Response) -> str:
    """Extract safe structured error text from Xero OAuth or Accounting API responses."""
    try:
        payload = resp.json()
    except ValueError:
        return _unparseable(resp)
    if not isinstance(payload, dict):
        return _unparseable(resp)
    # Xero ValidationException: Elements[0].ValidationErrors[0].Message
    elements = payload.get("Elements")
    if isinstance(elements, list) and elements and isinstance(elements[0], dict):
        val_errors = elements[0].get("ValidationErrors")
        if isinstance(val_errors, list) and val_errors and isinstance(val_errors[0], dict):
            msg = str(val_errors[0].get("Message") or "").strip()
            if msg:
                return msg
    # Xero API Message or RFC 7807 ProblemDetails (Title / Detail)
    message = str(payload.get("Message") or "").strip()
    detail = str(payload.get("Detail") or payload.get("error_description") or "").strip()
    title = str(payload.get("Title") or "").strip()
    if message and detail:
        return f"{message}: {detail}"
    if message:
        return message
    if title and detail:
        return f"{title}: {detail}"
    if title or detail:
        return title or detail
    if isinstance(payload.get("error"), str) and payload["error"].strip():
        return str(payload["error"]).strip()
    return _unparseable(resp)


def _resolve_url(base_url: str, override: str, default_path: str) -> str:
    cleaned = override.strip()
    if cleaned:
        return cleaned
    return f"{base_url.rstrip('/')}{default_path}"


def xero_manual_journal_body(plan: JePlan) -> dict[str, Any]:
    """Map a balanced `JePlan` to Xero's `POST /api.xro/2.0/ManualJournals` body.

    Xero represents debits as positive `LineAmount` values and credits as
    negative `LineAmount` values; serialized as exact `Decimal` strings.
    """
    return {
        "Narration": f"USALI daily push {plan.property_id} {plan.business_date.isoformat()}",
        "Date": plan.business_date.isoformat(),
        "Status": "POSTED",
        "LineAmountTypes": "NoTax",
        "JournalLines": [
            {
                "LineAmount": (
                    str(line.amount) if line.posting == "Debit" else str(-line.amount)
                ),
                "AccountCode": line.gl_account_code,
                "Description": line.memo,
                "TaxType": "NONE",
            }
            for line in plan.lines
        ],
    }


def exchange_xero_code(
    code: str,
    *,
    base_url: str,
    client_id: str,
    client_secret: str,
    redirect_uri: str,
    token_url: str = "",
    connections_url: str = "",
    transport: httpx.BaseTransport | None = None,
) -> tuple[str, str]:
    """Exchange a Xero OAuth2 authorization code and discover the connected `tenantId`.

    Returns `(tenant_id, refresh_token)`. Raises `AccountingUnreachable` on
    transport errors and `AccountingError` on HTTP or payload failures.
    """
    basic = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode("ascii")
    resolved_token_url = _resolve_url(base_url, token_url, _TOKEN_PATH)
    resolved_connections_url = _resolve_url(base_url, connections_url, _CONNECTIONS_PATH)

    with httpx.Client(
        transport=transport, headers={"Accept": "application/json"}
    ) as http:
        try:
            token_resp = http.post(
                resolved_token_url,
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": redirect_uri,
                },
                headers={"Authorization": f"Basic {basic}"},
            )
        except httpx.HTTPError as exc:
            raise AccountingUnreachable(
                502,
                f"could not reach the Xero token endpoint: {type(exc).__name__}",
                prefix="Xero",
            ) from exc
        if token_resp.status_code != 200:
            raise AccountingError(
                token_resp.status_code,
                f"authorization-code grant failed: {_error_message(token_resp)}",
                prefix="Xero",
            )
        token_payload = _json_object(token_resp, "authorization-code grant")
        access_token = token_payload.get("access_token")
        refresh_token = token_payload.get("refresh_token")
        if not isinstance(access_token, str) or not access_token:
            raise AccountingError(
                200, "authorization-code grant returned no access_token", prefix="Xero"
            )
        if not isinstance(refresh_token, str) or not refresh_token:
            raise AccountingError(
                200, "authorization-code grant returned no refresh_token", prefix="Xero"
            )

        try:
            conn_resp = http.get(
                resolved_connections_url,
                headers={"Authorization": f"Bearer {access_token}"},
            )
        except httpx.HTTPError as exc:
            raise AccountingUnreachable(
                502,
                f"could not reach the Xero connections endpoint: {type(exc).__name__}",
                prefix="Xero",
            ) from exc
        if conn_resp.status_code != 200:
            raise AccountingError(
                conn_resp.status_code,
                f"tenant discovery failed: {_error_message(conn_resp)}",
                prefix="Xero",
            )
        try:
            connections = conn_resp.json()
        except ValueError:
            raise AccountingError(
                conn_resp.status_code,
                f"tenant discovery: {_unparseable(conn_resp, 'Xero connections')}",
                prefix="Xero",
            ) from None
        if not isinstance(connections, list) or not connections:
            raise AccountingError(
                200, "Xero returned no connected organisations", prefix="Xero"
            )
        first = connections[0]
        tenant_id = first.get("tenantId") if isinstance(first, dict) else None
        if not isinstance(tenant_id, str) or not tenant_id:
            raise AccountingError(
                200, "Xero connection entry returned no tenantId", prefix="Xero"
            )
    return tenant_id, refresh_token


class XeroAdapter:
    """`AccountingProvider` implementation posting to Xero ManualJournals."""

    def __init__(
        self,
        base_url: str,
        client_id: str,
        client_secret: str,
        tenant_id: str,
        token_store: TokenStore,
        *,
        token_url: str = "",
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._tenant_id = tenant_id
        self._tokens = token_store
        self._resolved_token_url = _resolve_url(base_url, token_url, _TOKEN_PATH)
        basic = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode("ascii")
        self._basic_auth = f"Basic {basic}"
        self._access_token: str | None = None
        self._lock = threading.Lock()
        self._http = httpx.Client(
            base_url=base_url,
            transport=transport,
            headers={"Accept": "application/json"},
        )

    @property
    def provider_name(self) -> str:
        return "xero"

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> XeroAdapter:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def _refresh(self) -> None:
        try:
            resp = self._http.post(
                self._resolved_token_url,
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": self._tokens.load(),
                },
                headers={"Authorization": self._basic_auth},
            )
        except httpx.HTTPError as exc:
            raise AccountingUnreachable(
                502,
                f"could not reach the Xero token endpoint: {type(exc).__name__}",
                prefix="Xero",
            ) from exc
        if resp.status_code != 200:
            raise AccountingError(
                resp.status_code,
                f"token refresh failed: {_error_message(resp)}",
                prefix="Xero",
            )
        payload = _json_object(resp, "token refresh")
        access = payload.get("access_token")
        rotated = payload.get("refresh_token")
        if not isinstance(access, str) or not access:
            raise AccountingError(
                200, "token refresh returned no access_token", prefix="Xero"
            )
        if not isinstance(rotated, str) or not rotated:
            raise AccountingError(
                200, "token refresh returned no refresh_token", prefix="Xero"
            )
        self._access_token = access
        self._tokens.store(rotated)

    def post_journal_entry(self, plan: JePlan, *, idempotency_key: str) -> str:
        body = xero_manual_journal_body(plan)
        with self._lock:
            throttled = 0
            refreshed_after_401 = False
            while True:
                if self._access_token is None:
                    self._refresh()
                try:
                    resp = self._http.post(
                        _MANUAL_JOURNALS_PATH,
                        json=body,
                        headers={
                            "Authorization": f"Bearer {self._access_token}",
                            "Xero-tenant-id": self._tenant_id,
                            "Idempotency-Key": idempotency_key,
                            "Accept": "application/json",
                        },
                    )
                except httpx.HTTPError as exc:
                    raise AccountingUnreachable(
                        502,
                        f"could not reach Xero: {type(exc).__name__}",
                        prefix="Xero",
                    ) from exc
                if resp.status_code == 200:
                    payload = _json_object(resp, "manual journal create")
                    journals = payload.get("ManualJournals")
                    if (
                        isinstance(journals, list)
                        and journals
                        and isinstance(journals[0], dict)
                    ):
                        mj_id = journals[0].get("ManualJournalID")
                        if isinstance(mj_id, str) and mj_id:
                            return mj_id
                    raise AccountingError(
                        200,
                        "manual journal response missing ManualJournalID",
                        prefix="Xero",
                    )
                if resp.status_code == 401 and not refreshed_after_401:
                    refreshed_after_401 = True
                    self._access_token = None
                    continue
                if resp.status_code == 429:
                    throttled += 1
                    if throttled < _MAX_ATTEMPTS:
                        _sleep(_retry_after_seconds(resp))
                        continue
                raise AccountingError(
                    resp.status_code, _error_message(resp), prefix="Xero"
                )
