"""Plaid Transactions adapter implementing `BankFeedProvider` (OH-28 / ADR-012).

Product-scope wall (ADR-012 §1): `PLAID_PRODUCTS` is fixed to `("transactions",)`.
Products that return account/routing numbers (`auth`) or initiate money movement
(`transfer`, `payment_initiation`) are NEVER requested. Pinned by
`tests/test_bank_reconciliation.py::test_plaid_adapter_requests_transactions_product_only`.

Sign convention: Plaid reports outflows as positive and inflows as negative.
`_parse_transaction` negates Plaid's amount at the boundary so the rest of Open
Hospitality uses positive = inflow / negative = outflow consistently.
"""

from datetime import date
from decimal import Decimal
from typing import Any

import httpx

from usali.bank_provider import (
    BankProviderError,
    ExchangedToken,
    LinkTokenResult,
    ProviderBankAccount,
    ProviderTransaction,
    TransactionSyncPage,
)

# ADR-012 §1: read-only transactions/balances only. Never add `auth` or `transfer`.
PLAID_PRODUCTS: tuple[str, ...] = ("transactions",)
PLAID_SUPPORTED_COUNTRIES: frozenset[str] = frozenset(
    {"US", "CA", "GB", "IE", "FR", "DE", "ES", "IT", "NL"}
)
PLAID_SUPPORTED_LANGUAGES: frozenset[str] = frozenset(
    {"en", "fr", "es", "de", "it", "nl"}
)


def _normalize_country_codes(country_codes: list[str] | None) -> list[str]:
    if not country_codes:
        return ["US"]
    seen: set[str] = set()
    out: list[str] = []
    for raw in country_codes:
        code = str(raw).strip().upper()
        if code in PLAID_SUPPORTED_COUNTRIES and code not in seen:
            seen.add(code)
            out.append(code)
    return out or ["US"]


def _normalize_language(language: str | None) -> str:
    if not language:
        return "en"
    prefix = str(language).strip().replace("_", "-").split("-", 1)[0].lower()
    return prefix if prefix in PLAID_SUPPORTED_LANGUAGES else "en"


def _normalize_currency(iso_code: Any, unofficial_code: Any = None) -> str:
    for candidate in (iso_code, unofficial_code):
        if isinstance(candidate, str):
            code = candidate.strip().upper()
            if len(code) == 3 and code.isalpha():
                return code
    return "USD"


class PlaidAdapter:
    provider_name: str = "plaid"

    def __init__(
        self,
        *,
        base_url: str,
        client_id: str,
        secret: str,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 15.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._client_id = client_id
        self._secret = secret
        self._transport = transport
        self._timeout = timeout

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        body = {"client_id": self._client_id, "secret": self._secret, **payload}
        try:
            with httpx.Client(
                base_url=self._base_url,
                transport=self._transport,
                timeout=self._timeout,
            ) as client:
                resp = client.post(path, json=body)
        except httpx.HTTPError as exc:
            raise BankProviderError(f"Plaid request failed ({path}): {type(exc).__name__}") from None
        if resp.status_code >= 400:
            code = "unknown"
            msg = f"HTTP {resp.status_code}"
            try:
                err = resp.json()
                if isinstance(err, dict):
                    code = str(err.get("error_code", code))
                    msg = str(err.get("error_message", msg))
            except ValueError:
                pass
            raise BankProviderError(f"Plaid {path} rejected ({code}): {msg}")
        data = resp.json()
        if not isinstance(data, dict):
            raise BankProviderError(f"Plaid {path} returned unexpected payload shape")
        return data

    def create_link_token(
        self,
        *,
        client_user_id: str,
        country_codes: list[str] | None = None,
        language: str = "en",
    ) -> LinkTokenResult:
        data = self._post(
            "/link/token/create",
            {
                "user": {"client_user_id": client_user_id},
                "client_name": "Open Hospitality",
                "products": list(PLAID_PRODUCTS),
                "country_codes": _normalize_country_codes(country_codes),
                "language": _normalize_language(language),
            },
        )
        return LinkTokenResult(
            link_token=str(data["link_token"]),
            expiration=str(data["expiration"]),
        )

    def exchange_public_token(self, public_token: str) -> ExchangedToken:
        data = self._post(
            "/item/public_token/exchange",
            {"public_token": public_token},
        )
        return ExchangedToken(
            access_token=str(data["access_token"]),
            item_id=str(data["item_id"]),
            institution_name=str(data.get("institution_name") or "Connected Bank"),
        )

    def get_accounts(self, access_token: str) -> list[ProviderBankAccount]:
        data = self._post("/accounts/get", {"access_token": access_token})
        out: list[ProviderBankAccount] = []
        for raw in data.get("accounts", []):
            balances = raw.get("balances") or {}
            current = balances.get("current")
            currency = _normalize_currency(
                balances.get("iso_currency_code"),
                balances.get("unofficial_currency_code"),
            )
            mask_raw = raw.get("mask")
            mask = str(mask_raw)[-4:] if mask_raw else None
            out.append(
                ProviderBankAccount(
                    external_account_id=str(raw["account_id"]),
                    name=str(raw["name"]),
                    mask=mask,
                    subtype=str(raw["subtype"]) if raw.get("subtype") else None,
                    current_balance=Decimal(str(current)) if current is not None else Decimal("0"),
                    currency=currency,
                )
            )
        return out

    def sync_transactions(
        self, access_token: str, *, cursor: str | None = None
    ) -> TransactionSyncPage:
        payload: dict[str, Any] = {"access_token": access_token}
        if cursor is not None:
            payload["cursor"] = cursor
        data = self._post("/transactions/sync", payload)
        return TransactionSyncPage(
            added=[self._parse_txn(t) for t in data.get("added", [])],
            modified=[self._parse_txn(t) for t in data.get("modified", [])],
            removed_ids=[str(r["transaction_id"]) for r in data.get("removed", [])],
            next_cursor=str(data["next_cursor"]),
            has_more=bool(data.get("has_more", False)),
        )

    def remove_item(self, access_token: str) -> None:
        self._post("/item/remove", {"access_token": access_token})

    @staticmethod
    def _parse_txn(raw: dict[str, Any]) -> ProviderTransaction:
        # Plaid sign convention: positive = outflow, negative = inflow.
        # Negate at the boundary so canonical OH amounts are positive = inflow.
        canonical_amount = -Decimal(str(raw["amount"]))
        auth_date_raw = raw.get("authorized_date")
        pfc = raw.get("personal_finance_category")
        category: str | None = None
        if isinstance(pfc, dict) and pfc.get("primary"):
            category = str(pfc["primary"])
        elif raw.get("category") and isinstance(raw["category"], list):
            category = str(raw["category"][0])
        currency = _normalize_currency(
            raw.get("iso_currency_code"),
            raw.get("unofficial_currency_code"),
        )
        return ProviderTransaction(
            external_txn_id=str(raw["transaction_id"]),
            external_account_id=str(raw["account_id"]),
            posted_date=date.fromisoformat(str(raw["date"])),
            authorized_date=date.fromisoformat(str(auth_date_raw)) if auth_date_raw else None,
            amount=canonical_amount,
            name=str(raw["name"]),
            merchant_name=str(raw["merchant_name"]) if raw.get("merchant_name") else None,
            category=category,
            pending=bool(raw.get("pending", False)),
            currency=currency,
        )
