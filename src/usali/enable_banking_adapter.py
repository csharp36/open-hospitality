"""Enable Banking (EU/DACH PSD2 + FinTS/EBICS) adapter implementing `BankFeedProvider`.

Security & Privacy Invariants (ADR-012):
- Read-only Account Information Service (AISP) consent ONLY (`/auth`, `/sessions`,
  `/accounts/{uid}/balances`, `/accounts/{uid}/transactions`) — never payment
  initiation (PISP).
- Stores ONLY opaque `uid` and last-4 `mask` of IBAN/BBAN — NEVER persists or
  returns full IBAN, BIC, or account numbers (ADR-012 §1).
- Canonical sign convention: Enable Banking reports `credit_debit_indicator`
  (`"CRDT"` = inflow/deposit, `"DBIT"` = outflow/withdrawal). This adapter maps
  `"CRDT"` -> positive `Decimal` and `"DBIT"` -> negative `Decimal`.
- `remove_item()` revokes the Enable Banking session (`DELETE /sessions/{id}`)
  before Open Hospitality deletes its `BankConnection` row (ADR-012 §2).
"""

from __future__ import annotations

import hashlib
import re
import time
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx
import jwt

from usali.bank_provider import (
    BankProviderError,
    ExchangedToken,
    LinkTokenResult,
    ProviderBankAccount,
    ProviderTransaction,
    TransactionSyncPage,
)

ENABLE_BANKING_COUNTRIES: tuple[str, ...] = (
    "DE",
    "AT",
    "CH",
    "FR",
    "ES",
    "IT",
    "NL",
    "BE",
    "IE",
    "PT",
    "FI",
    "SE",
    "DK",
    "NO",
    "PL",
    "CZ",
    "LU",
)

_IBAN_LIKE_RE = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{10,30}\b")


def _extract_last4_mask(account_raw: dict[str, Any]) -> str | None:
    """Extract ONLY the last 4 characters of an IBAN/BBAN per ADR-012 §1."""
    acct_id = account_raw.get("account_id")
    candidates: list[Any] = []
    if isinstance(acct_id, dict):
        candidates.extend(
            [
                acct_id.get("iban"),
                acct_id.get("bban"),
                (acct_id.get("other") or {}).get("identification")
                if isinstance(acct_id.get("other"), dict)
                else None,
            ]
        )
    candidates.append(account_raw.get("iban"))
    candidates.append(account_raw.get("mask"))
    for raw in candidates:
        if isinstance(raw, str):
            compact = re.sub(r"\s+", "", raw).strip()
            if compact:
                return compact[-4:]
    return None


def _sanitize_account_name(raw_name: Any, fallback: str = "EU Business Account") -> str:
    text = str(raw_name or "").strip()
    if not text:
        return fallback
    cleaned = _IBAN_LIKE_RE.sub("****", text).strip()
    return cleaned or fallback


def _normalize_currency(code: Any) -> str:
    if isinstance(code, str):
        clean = code.strip().upper()
        if len(clean) == 3 and clean.isalpha():
            return clean
    return "EUR"


def _to_decimal(raw: Any) -> Decimal:
    if raw is None or isinstance(raw, bool):
        return Decimal("0")
    try:
        return Decimal(str(raw))
    except InvalidOperation:
        return Decimal("0")


def _pick_country(country_codes: list[str] | None) -> str:
    if country_codes:
        for raw in country_codes:
            code = str(raw).strip().upper()
            if code in ENABLE_BANKING_COUNTRIES:
                return code
        first = str(country_codes[0]).strip().upper()
        if len(first) == 2 and first.isalpha():
            return first
    return "DE"


class EnableBankingAdapter:
    """Enable Banking PSD2 / FinTS / EBICS Open Banking adapter (`BankFeedProvider`)."""

    provider_name: str = "enable_banking"

    def __init__(
        self,
        *,
        base_url: str = "https://api.enablebanking.com",
        app_id: str,
        private_key: str,
        redirect_url: str = "https://app.openhospitality.local/bank",
        transport: httpx.BaseTransport | None = None,
        timeout: float = 15.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._app_id = app_id
        self._private_key = private_key
        self._redirect_url = redirect_url
        self._transport = transport
        self._timeout = timeout

    def _auth_header(self) -> str:
        """Build an RS256 JWT when configured with a PEM private key, or a Bearer
        app token for local/mock environments."""
        key = self._private_key.strip()
        if key.startswith("-----BEGIN"):
            now = int(time.time())
            token = jwt.encode(
                {
                    "iss": "enablebanking.com",
                    "aud": "api.enablebanking.com",
                    "iat": now,
                    "exp": now + 300,
                },
                key,
                algorithm="RS256",
                headers={"kid": self._app_id},
            )
            return f"Bearer {token}"
        return f"Bearer {self._app_id}:{key}" if self._app_id else f"Bearer {key}"

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            with httpx.Client(
                base_url=self._base_url,
                transport=self._transport,
                timeout=self._timeout,
            ) as client:
                resp = client.request(
                    method,
                    path,
                    params=params,
                    json=json_body,
                    headers={
                        "Authorization": self._auth_header(),
                        "Accept": "application/json",
                    },
                )
        except httpx.HTTPError as exc:
            raise BankProviderError(
                f"Enable Banking request failed ({path}): {type(exc).__name__}"
            ) from None

        if resp.status_code >= 400:
            detail = f"HTTP {resp.status_code}"
            try:
                err = resp.json()
                if isinstance(err, dict):
                    detail = str(err.get("message") or err.get("error") or detail)
            except ValueError:
                pass
            raise BankProviderError(f"Enable Banking {path} rejected: {detail}")

        if resp.status_code == 204 or not resp.content:
            return {}
        try:
            data = resp.json()
        except ValueError:
            raise BankProviderError(
                f"Enable Banking {path} returned invalid JSON"
            ) from None
        if not isinstance(data, dict):
            raise BankProviderError(
                f"Enable Banking {path} returned unexpected payload shape"
            )
        return data

    def create_link_token(
        self,
        *,
        client_user_id: str,
        country_codes: list[str] | None = None,
        language: str = "en",
    ) -> LinkTokenResult:
        country = _pick_country(country_codes)
        lang_prefix = (language or "en").strip().replace("_", "-").split("-", 1)[0].lower() or "en"
        valid_until = (datetime.now(UTC) + timedelta(days=90)).isoformat().replace("+00:00", "Z")
        data = self._request(
            "POST",
            "/auth",
            json_body={
                "access": {"valid_until": valid_until},
                "aspsp": {"country": country},
                "state": client_user_id,
                "redirect_url": self._redirect_url,
                "psu_type": "business",
                "language": lang_prefix,
            },
        )
        auth_url = str(data.get("url") or "") or None
        auth_id = str(data.get("authorization_id") or data.get("state") or client_user_id)
        expiration = str(data.get("expires_at") or data.get("expiration") or valid_until)
        return LinkTokenResult(
            link_token=auth_id,
            expiration=expiration,
            auth_url=auth_url,
        )

    def exchange_public_token(self, public_token: str) -> ExchangedToken:
        data = self._request("POST", "/sessions", json_body={"code": public_token})
        session_id = str(data.get("session_id") or "").strip()
        if not session_id:
            raise BankProviderError("Enable Banking /sessions response missing session_id")
        raw_aspsp = data.get("aspsp")
        aspsp: dict[str, Any] = raw_aspsp if isinstance(raw_aspsp, dict) else {}
        institution = str(
            aspsp.get("name") or data.get("institution_name") or "Enable Banking Institution"
        )
        # Keep the raw Enable Banking `session_id` strictly in encrypted `access_token`;
        # store a non-secret SHA-256 digest in `item_id` / `external_item_id` so the
        # live session token never appears in logs, repr(), or plaintext DB columns.
        opaque_item_id = f"eb-item-{hashlib.sha256(session_id.encode('utf-8')).hexdigest()[:24]}"
        return ExchangedToken(
            access_token=session_id,
            item_id=opaque_item_id,
            institution_name=institution,
        )

    def get_accounts(self, access_token: str) -> list[ProviderBankAccount]:
        session_data = self._request("GET", f"/sessions/{access_token}")
        raw_accounts = session_data.get("accounts") or []
        out: list[ProviderBankAccount] = []
        if not isinstance(raw_accounts, list):
            return out
        for raw in raw_accounts:
            if not isinstance(raw, dict):
                continue
            uid = str(raw.get("uid") or "").strip()
            if not uid:
                continue
            bal_data = self._request("GET", f"/accounts/{uid}/balances")
            balances = bal_data.get("balances") or []
            current_balance = Decimal("0")
            currency = _normalize_currency(raw.get("currency"))
            if isinstance(balances, list) and balances:
                chosen = next(
                    (
                        b
                        for b in balances
                        if isinstance(b, dict)
                        and str(b.get("balance_type") or "").upper() in ("CLBD", "ITBD", "XPCD")
                    ),
                    balances[0],
                )
                if isinstance(chosen, dict):
                    amt_obj = chosen.get("balance_amount")
                    if isinstance(amt_obj, dict):
                        current_balance = _to_decimal(amt_obj.get("amount"))
                        currency = _normalize_currency(amt_obj.get("currency") or currency)
            subtype_raw = raw.get("cash_account_type") or raw.get("usage")
            out.append(
                ProviderBankAccount(
                    external_account_id=uid,
                    name=_sanitize_account_name(raw.get("name") or raw.get("product")),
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
        session_data = self._request("GET", f"/sessions/{access_token}")
        raw_accounts = session_data.get("accounts") or []
        added: list[ProviderTransaction] = []
        next_cursor_parts: list[str] = []
        if isinstance(raw_accounts, list):
            for raw_acct in raw_accounts:
                if not isinstance(raw_acct, dict):
                    continue
                uid = str(raw_acct.get("uid") or "").strip()
                if not uid:
                    continue
                params: dict[str, str] = {}
                if cursor:
                    params["continuation_key"] = cursor
                tx_data = self._request("GET", f"/accounts/{uid}/transactions", params=params)
                tx_list = tx_data.get("transactions") or []
                if isinstance(tx_list, list):
                    for raw_tx in tx_list:
                        if isinstance(raw_tx, dict):
                            added.append(self._parse_txn(uid, raw_tx))
                ck = tx_data.get("continuation_key")
                if ck:
                    next_cursor_parts.append(str(ck))
        next_cursor = next_cursor_parts[-1] if next_cursor_parts else (cursor or "eb-sync-v1")
        return TransactionSyncPage(
            added=added,
            modified=[],
            removed_ids=[],
            next_cursor=next_cursor,
            has_more=False,
        )

    def remove_item(self, access_token: str) -> None:
        """Revoke the Enable Banking session at the provider (ADR-012 §2)."""
        self._request("DELETE", f"/sessions/{access_token}")

    @staticmethod
    def _parse_txn(account_uid: str, raw: dict[str, Any]) -> ProviderTransaction:
        amt_obj = raw.get("transaction_amount")
        if isinstance(amt_obj, dict):
            magnitude = abs(_to_decimal(amt_obj.get("amount")))
            currency = _normalize_currency(amt_obj.get("currency"))
        else:
            magnitude = abs(_to_decimal(raw.get("amount")))
            currency = _normalize_currency(raw.get("currency"))

        indicator = str(raw.get("credit_debit_indicator") or "").strip().upper()
        if indicator == "DBIT":
            canonical_amount = -magnitude
        elif indicator == "CRDT":
            canonical_amount = magnitude
        else:
            # Fallback if a numeric signed amount was supplied without indicator
            raw_signed = _to_decimal(
                amt_obj.get("amount") if isinstance(amt_obj, dict) else raw.get("amount")
            )
            canonical_amount = raw_signed

        booking_str = str(raw.get("booking_date") or raw.get("value_date") or date.today().isoformat())
        value_str = raw.get("transaction_date") or raw.get("value_date")
        remit = raw.get("remittance_information")
        if isinstance(remit, list) and remit:
            desc = " ".join(str(r) for r in remit if r).strip()
        elif isinstance(remit, str) and remit.strip():
            desc = remit.strip()
        else:
            desc = str(raw.get("description") or "Bank Transaction").strip()

        raw_creditor = raw.get("creditor")
        creditor: dict[str, Any] = raw_creditor if isinstance(raw_creditor, dict) else {}
        raw_debtor = raw.get("debtor")
        debtor: dict[str, Any] = raw_debtor if isinstance(raw_debtor, dict) else {}
        merchant_raw = (
            creditor.get("name")
            if indicator == "DBIT"
            else debtor.get("name") or creditor.get("name")
        )
        merchant = str(merchant_raw).strip() if merchant_raw else None
        status = str(raw.get("status") or "BOOK").strip().upper()
        ext_id = str(
            raw.get("entry_reference")
            or raw.get("transaction_id")
            or f"{account_uid}-{booking_str}-{canonical_amount}"
        )
        category_raw = raw.get("bank_transaction_code")
        category: str | None = None
        if isinstance(category_raw, dict):
            category = str(category_raw.get("description") or category_raw.get("code") or "") or None
        elif category_raw:
            category = str(category_raw)

        return ProviderTransaction(
            external_txn_id=ext_id,
            external_account_id=account_uid,
            posted_date=date.fromisoformat(booking_str[:10]),
            authorized_date=date.fromisoformat(str(value_str)[:10]) if value_str else None,
            amount=canonical_amount,
            name=desc or merchant or "Bank Transaction",
            merchant_name=merchant,
            category=category,
            pending=status == "PDNG",
            currency=currency,
        )
