"""TrueLayer (UK FCA & EU Open Banking) adapter implementing `BankFeedProvider`.

Security & Privacy Invariants (ADR-012):
- Read-only Data API scopes ONLY (`TRUELAYER_SCOPES`) — NEVER `payments` or
  payment-initiation scopes.
- Stores ONLY opaque `account_id` and last-4 `mask` — NEVER persists or returns
  full UK account number, sort code, or IBAN (ADR-012 §1).
- Canonical sign convention: TrueLayer reports `transaction_type` (`"CREDIT"` =
  inflow/deposit, `"DEBIT"` = outflow/withdrawal). This adapter maps `"CREDIT"`
  -> positive `Decimal` and `"DEBIT"` -> negative `Decimal`.
- `remove_item()` revokes consent at TrueLayer (`DELETE /api/delete`) before
  Open Hospitality deletes its `BankConnection` row (ADR-012 §2).
"""

from __future__ import annotations

import re
import secrets
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlencode

import httpx

from usali.bank_provider import (
    BankProviderError,
    ExchangedToken,
    LinkTokenResult,
    ProviderBankAccount,
    ProviderTransaction,
    TransactionSyncPage,
)

# ADR-012 §1: read-only data scopes only — never add `payments`.
TRUELAYER_SCOPES: tuple[str, ...] = (
    "info",
    "accounts",
    "balance",
    "transactions",
    "offline_access",
)

TRUELAYER_COUNTRIES: tuple[str, ...] = (
    "GB",
    "IE",
    "DE",
    "FR",
    "ES",
    "IT",
    "NL",
    "BE",
    "AT",
    "LT",
    "PL",
    "PT",
    "FI",
)

_COUNTRY_TO_PROVIDERS: dict[str, str] = {
    "GB": "uk-ob-all",
    "IE": "ie-ob-all",
    "DE": "de-xs2a-all",
    "FR": "fr-stet-all",
    "ES": "es-xs2a-all",
    "IT": "it-xs2a-all",
    "NL": "nl-xs2a-all",
    "BE": "be-xs2a-all",
    "AT": "at-xs2a-all",
}


def _extract_last4_mask(acct: dict[str, Any]) -> str | None:
    """Extract ONLY last 4 digits of account number / IBAN per ADR-012 §1."""
    acct_num = acct.get("account_number")
    candidates: list[Any] = []
    if isinstance(acct_num, dict):
        candidates.extend([acct_num.get("number"), acct_num.get("iban")])
    candidates.append(acct.get("mask"))
    for raw in candidates:
        if isinstance(raw, str):
            compact = re.sub(r"\s+", "", raw).strip()
            if compact:
                return compact[-4:]
    return None


def _normalize_currency(code: Any) -> str:
    if isinstance(code, str):
        clean = code.strip().upper()
        if len(clean) == 3 and clean.isalpha():
            return clean
    return "GBP"


def _to_decimal(raw: Any) -> Decimal:
    if raw is None or isinstance(raw, bool):
        return Decimal("0")
    try:
        return Decimal(str(raw))
    except InvalidOperation:
        return Decimal("0")


class TrueLayerAdapter:
    """TrueLayer UK FCA & EU Open Banking Data API adapter (`BankFeedProvider`)."""

    provider_name: str = "truelayer"

    def __init__(
        self,
        *,
        base_url: str = "https://api.truelayer.com",
        auth_url: str = "https://auth.truelayer.com",
        client_id: str,
        client_secret: str,
        redirect_uri: str = "https://app.openhospitality.local/bank",
        transport: httpx.BaseTransport | None = None,
        timeout: float = 15.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._auth_url = auth_url.rstrip("/")
        self._client_id = client_id
        self._client_secret = client_secret
        self._redirect_uri = redirect_uri
        self._transport = transport
        self._timeout = timeout

    def _get_data(
        self,
        access_token: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        try:
            with httpx.Client(
                base_url=self._base_url,
                transport=self._transport,
                timeout=self._timeout,
            ) as client:
                resp = client.get(
                    path,
                    params=params,
                    headers={
                        "Authorization": f"Bearer {access_token}",
                        "Accept": "application/json",
                    },
                )
        except httpx.HTTPError as exc:
            raise BankProviderError(
                f"TrueLayer request failed ({path}): {type(exc).__name__}"
            ) from None

        if resp.status_code >= 400:
            detail = f"HTTP {resp.status_code}"
            try:
                err = resp.json()
                if isinstance(err, dict):
                    detail = str(err.get("error_description") or err.get("error") or detail)
            except ValueError:
                pass
            raise BankProviderError(f"TrueLayer {path} rejected: {detail}")
        try:
            data = resp.json()
        except ValueError:
            raise BankProviderError(f"TrueLayer {path} returned invalid JSON") from None
        if not isinstance(data, dict):
            raise BankProviderError(f"TrueLayer {path} returned unexpected payload shape")
        return data

    def create_link_token(
        self,
        *,
        client_user_id: str,
        country_codes: list[str] | None = None,
        language: str = "en",
    ) -> LinkTokenResult:
        provider_tokens: list[str] = []
        seen: set[str] = set()
        for raw in country_codes or ["GB"]:
            code = str(raw).strip().upper()
            mapped = _COUNTRY_TO_PROVIDERS.get(code)
            if mapped and mapped not in seen:
                seen.add(mapped)
                provider_tokens.append(mapped)
        if not provider_tokens:
            provider_tokens = ["uk-ob-all"]

        link_token = f"tl-link-{secrets.token_urlsafe(12)}"
        expires_at = (datetime.now(UTC) + timedelta(minutes=30)).isoformat().replace("+00:00", "Z")
        qs = urlencode(
            {
                "response_type": "code",
                "client_id": self._client_id,
                "scope": " ".join(TRUELAYER_SCOPES),
                "redirect_uri": self._redirect_uri,
                "providers": " ".join(provider_tokens),
                "state": link_token,
            }
        )
        return LinkTokenResult(
            link_token=link_token,
            expiration=expires_at,
            auth_url=f"{self._auth_url}/?{qs}",
        )

    def exchange_public_token(self, public_token: str) -> ExchangedToken:
        try:
            with httpx.Client(
                base_url=self._auth_url,
                transport=self._transport,
                timeout=self._timeout,
            ) as client:
                resp = client.post(
                    "/connect/token",
                    data={
                        "grant_type": "authorization_code",
                        "client_id": self._client_id,
                        "client_secret": self._client_secret,
                        "redirect_uri": self._redirect_uri,
                        "code": public_token,
                    },
                )
        except httpx.HTTPError as exc:
            raise BankProviderError(
                f"TrueLayer token exchange failed: {type(exc).__name__}"
            ) from None

        if resp.status_code >= 400:
            detail = f"HTTP {resp.status_code}"
            try:
                err = resp.json()
                if isinstance(err, dict):
                    detail = str(err.get("error_description") or err.get("error") or detail)
            except ValueError:
                pass
            raise BankProviderError(f"TrueLayer token exchange rejected: {detail}")

        try:
            tok_data = resp.json()
        except ValueError:
            raise BankProviderError("TrueLayer token endpoint returned invalid JSON") from None
        access_token = str(tok_data.get("access_token") or "").strip()
        if not access_token:
            raise BankProviderError("TrueLayer token response missing access_token")

        item_id = f"tl-item-{secrets.token_hex(6)}"
        institution_name = "TrueLayer Connected Bank"
        try:
            me_data = self._get_data(access_token, "/data/v1/me")
            results = me_data.get("results") or []
            if isinstance(results, list) and results and isinstance(results[0], dict):
                first = results[0]
                if first.get("credentials_id"):
                    item_id = str(first["credentials_id"])
                prov = first.get("provider")
                if isinstance(prov, dict) and prov.get("display_name"):
                    institution_name = str(prov["display_name"])
        except BankProviderError:
            pass

        return ExchangedToken(
            access_token=access_token,
            item_id=item_id,
            institution_name=institution_name,
        )

    def get_accounts(self, access_token: str) -> list[ProviderBankAccount]:
        data = self._get_data(access_token, "/data/v1/accounts")
        results = data.get("results") or []
        out: list[ProviderBankAccount] = []
        if not isinstance(results, list):
            return out
        for raw in results:
            if not isinstance(raw, dict):
                continue
            acct_id = str(raw.get("account_id") or "").strip()
            if not acct_id:
                continue
            bal_data = self._get_data(access_token, f"/data/v1/accounts/{acct_id}/balance")
            bal_results = bal_data.get("results") or []
            current_balance = Decimal("0")
            currency = _normalize_currency(raw.get("currency"))
            if isinstance(bal_results, list) and bal_results and isinstance(bal_results[0], dict):
                current_balance = _to_decimal(bal_results[0].get("current"))
                currency = _normalize_currency(bal_results[0].get("currency") or currency)
            subtype_raw = raw.get("account_type")
            out.append(
                ProviderBankAccount(
                    external_account_id=acct_id,
                    name=str(raw.get("display_name") or "UK Business Account"),
                    mask=_extract_last4_mask(raw),
                    subtype=str(subtype_raw).lower() if subtype_raw else "checking",
                    current_balance=current_balance,
                    currency=currency,
                )
            )
        return out

    def sync_transactions(
        self, access_token: str, *, cursor: str | None = None
    ) -> TransactionSyncPage:
        acct_data = self._get_data(access_token, "/data/v1/accounts")
        results = acct_data.get("results") or []
        added: list[ProviderTransaction] = []
        latest_date: date | None = None
        if isinstance(results, list):
            for raw_acct in results:
                if not isinstance(raw_acct, dict):
                    continue
                acct_id = str(raw_acct.get("account_id") or "").strip()
                if not acct_id:
                    continue
                params: dict[str, str] = {}
                if cursor:
                    params["from"] = cursor
                tx_data = self._get_data(
                    access_token,
                    f"/data/v1/accounts/{acct_id}/transactions",
                    params=params,
                )
                tx_rows = tx_data.get("results") or []
                if isinstance(tx_rows, list):
                    for raw_tx in tx_rows:
                        if isinstance(raw_tx, dict):
                            parsed = self._parse_txn(acct_id, raw_tx)
                            added.append(parsed)
                            if latest_date is None or parsed.posted_date > latest_date:
                                latest_date = parsed.posted_date
        next_cursor = (
            latest_date.isoformat() if latest_date is not None else (cursor or "tl-sync-v1")
        )
        return TransactionSyncPage(
            added=added,
            modified=[],
            removed_ids=[],
            next_cursor=next_cursor,
            has_more=False,
        )

    def remove_item(self, access_token: str) -> None:
        """Revoke the TrueLayer consent at the provider (ADR-012 §2)."""
        try:
            with httpx.Client(
                base_url=self._auth_url,
                transport=self._transport,
                timeout=self._timeout,
            ) as client:
                resp = client.delete(
                    "/api/delete",
                    headers={"Authorization": f"Bearer {access_token}"},
                )
        except httpx.HTTPError as exc:
            raise BankProviderError(
                f"TrueLayer consent revocation failed: {type(exc).__name__}"
            ) from None
        if resp.status_code >= 400:
            raise BankProviderError(
                f"TrueLayer consent revocation rejected (HTTP {resp.status_code})"
            )

    @staticmethod
    def _parse_txn(account_id: str, raw: dict[str, Any]) -> ProviderTransaction:
        magnitude = abs(_to_decimal(raw.get("amount")))
        tx_type = str(raw.get("transaction_type") or "").strip().upper()
        if tx_type == "DEBIT":
            canonical_amount = -magnitude
        elif tx_type == "CREDIT":
            canonical_amount = magnitude
        else:
            canonical_amount = _to_decimal(raw.get("amount"))

        ts_raw = str(raw.get("timestamp") or date.today().isoformat())
        posted = date.fromisoformat(ts_raw[:10])
        category_raw = raw.get("transaction_category")
        category = str(category_raw) if category_raw else None
        merchant_raw = raw.get("merchant_name")
        merchant = str(merchant_raw) if merchant_raw else None
        return ProviderTransaction(
            external_txn_id=str(raw.get("transaction_id") or f"{account_id}-{ts_raw}"),
            external_account_id=account_id,
            posted_date=posted,
            authorized_date=posted,
            amount=canonical_amount,
            name=str(raw.get("description") or merchant or "Bank Transaction"),
            merchant_name=merchant,
            category=category,
            pending=bool(raw.get("pending", False)),
            currency=_normalize_currency(raw.get("currency")),
        )
