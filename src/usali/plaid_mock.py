"""Local mock Plaid Transactions server for offline dev & contract tests (ADR-009).

Enforces ADR-012's product-scope boundary at the mock wire: refuses any
`/link/token/create` request that asks for products outside `["transactions"]`
(e.g. `auth` or `transfer`). Tracks issued access tokens and revocations in
memory so `/item/remove` genuinely invalidates subsequent pulls.
"""

from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse


@dataclass
class _MockItem:
    item_id: str
    access_token: str
    institution_name: str
    revoked: bool = False


@dataclass
class PlaidMockState:
    client_id: str = "mock"
    secret: str = "mock"
    items_by_token: dict[str, _MockItem] = field(default_factory=dict)
    link_requests: list[dict[str, Any]] = field(default_factory=list)
    removed_tokens: list[str] = field(default_factory=list)
    fail_remove: bool = False
    transactions: list[dict[str, Any]] = field(default_factory=list)
    accounts: list[dict[str, Any]] = field(default_factory=list)
    _seq: int = 0

    def next_seq(self) -> int:
        self._seq += 1
        return self._seq


def _default_accounts() -> list[dict[str, Any]]:
    return [
        {
            "account_id": "acc-operating-01",
            "name": "Hotel Operating Checking",
            "mask": "4821",
            "subtype": "checking",
            "balances": {"current": "48250.00", "iso_currency_code": "USD"},
        },
        {
            "account_id": "acc-payroll-02",
            "name": "Hotel Payroll Checking",
            "mask": "7390",
            "subtype": "checking",
            "balances": {"current": "15400.00", "iso_currency_code": "USD"},
        },
    ]


def _default_transactions() -> list[dict[str, Any]]:
    # Plaid wire sign convention: negative = inflow (deposit), positive = outflow (debit).
    return [
        {
            "transaction_id": "plaid-txn-visa-01",
            "account_id": "acc-operating-01",
            "date": "2026-07-08",
            "authorized_date": "2026-07-07",
            "amount": "-1250.00",
            "iso_currency_code": "USD",
            "name": "MERCHANT BANKCD DEPOSIT VISA/MC",
            "merchant_name": "Merchant Card Settlement",
            "personal_finance_category": {"primary": "INCOME"},
            "pending": False,
        },
        {
            "transaction_id": "plaid-txn-ota-02",
            "account_id": "acc-operating-01",
            "date": "2026-07-09",
            "authorized_date": "2026-07-09",
            "amount": "-840.50",
            "iso_currency_code": "USD",
            "name": "EXPEDIA PARTNER PAYOUT",
            "merchant_name": "Expedia",
            "personal_finance_category": {"primary": "INCOME"},
            "pending": False,
        },
        {
            "transaction_id": "plaid-txn-payroll-03",
            "account_id": "acc-payroll-02",
            "date": "2026-07-10",
            "authorized_date": "2026-07-10",
            "amount": "4200.00",
            "iso_currency_code": "USD",
            "name": "GUSTO PAYROLL DEBIT",
            "merchant_name": "Gusto",
            "personal_finance_category": {"primary": "TRANSFER_OUT"},
            "pending": False,
        },
        {
            "transaction_id": "plaid-txn-linen-04",
            "account_id": "acc-operating-01",
            "date": "2026-07-11",
            "authorized_date": "2026-07-11",
            "amount": "315.25",
            "iso_currency_code": "USD",
            "name": "CINTAS LINEN SERVICE",
            "merchant_name": "Cintas",
            "personal_finance_category": {"primary": "GENERAL_SERVICES"},
            "pending": False,
        },
    ]


def create_plaid_mock_app(state: PlaidMockState | None = None) -> FastAPI:
    st = state if state is not None else PlaidMockState()
    if not st.accounts:
        st.accounts = _default_accounts()
    if not st.transactions:
        st.transactions = _default_transactions()

    app = FastAPI(title="Open Hospitality Plaid Mock")
    app.state.mock_state = st

    def _check_creds(body: dict[str, Any]) -> JSONResponse | None:
        if body.get("client_id") != st.client_id or body.get("secret") != st.secret:
            return JSONResponse(
                status_code=400,
                content={
                    "error_code": "INVALID_API_KEYS",
                    "error_message": "invalid client_id or secret",
                },
            )
        return None

    def _require_item(body: dict[str, Any]) -> _MockItem | JSONResponse:
        token = str(body.get("access_token") or "")
        item = st.items_by_token.get(token)
        if item is None or item.revoked:
            return JSONResponse(
                status_code=400,
                content={
                    "error_code": "ITEM_LOGIN_REQUIRED",
                    "error_message": "access token unknown or revoked",
                },
            )
        return item

    @app.post("/link/token/create")
    def link_token_create(body: dict[str, Any]) -> JSONResponse:
        err = _check_creds(body)
        if err is not None:
            return err
        products = body.get("products")
        if products != ["transactions"]:
            return JSONResponse(
                status_code=400,
                content={
                    "error_code": "INVALID_PRODUCT",
                    "error_message": "only read-only ['transactions'] product is allowed",
                },
            )
        st.link_requests.append(dict(body))
        seq = st.next_seq()
        return JSONResponse(
            {
                "link_token": f"link-mock-{seq}",
                "expiration": "2099-01-01T00:00:00Z",
            }
        )

    @app.post("/item/public_token/exchange")
    def exchange(body: dict[str, Any]) -> JSONResponse:
        err = _check_creds(body)
        if err is not None:
            return err
        pub = str(body.get("public_token") or "")
        if not pub.startswith("public-"):
            return JSONResponse(
                status_code=400,
                content={
                    "error_code": "INVALID_PUBLIC_TOKEN",
                    "error_message": "public_token must start with 'public-'",
                },
            )
        seq = st.next_seq()
        token = f"access-mock-{seq}"
        item_id = f"item-mock-{seq}"
        institution = str(body.get("institution_name") or "First Regional Bank (Mock)")
        st.items_by_token[token] = _MockItem(
            item_id=item_id, access_token=token, institution_name=institution
        )
        return JSONResponse(
            {
                "access_token": token,
                "item_id": item_id,
                "institution_name": institution,
            }
        )

    @app.post("/accounts/get")
    def accounts_get(body: dict[str, Any]) -> JSONResponse:
        err = _check_creds(body)
        if err is not None:
            return err
        item = _require_item(body)
        if isinstance(item, JSONResponse):
            return item
        return JSONResponse({"accounts": st.accounts})

    @app.post("/transactions/sync")
    def transactions_sync(body: dict[str, Any]) -> JSONResponse:
        err = _check_creds(body)
        if err is not None:
            return err
        item = _require_item(body)
        if isinstance(item, JSONResponse):
            return item
        cursor = body.get("cursor")
        if cursor == "cursor-v1":
            return JSONResponse(
                {
                    "added": [],
                    "modified": [],
                    "removed": [],
                    "next_cursor": "cursor-v1",
                    "has_more": False,
                }
            )
        return JSONResponse(
            {
                "added": st.transactions,
                "modified": [],
                "removed": [],
                "next_cursor": "cursor-v1",
                "has_more": False,
            }
        )

    @app.post("/item/remove")
    def item_remove(body: dict[str, Any]) -> JSONResponse:
        err = _check_creds(body)
        if err is not None:
            return err
        item = _require_item(body)
        if isinstance(item, JSONResponse):
            return item
        if st.fail_remove:
            return JSONResponse(
                status_code=500,
                content={
                    "error_code": "INTERNAL_SERVER_ERROR",
                    "error_message": "simulated revocation failure",
                },
            )
        item.revoked = True
        st.removed_tokens.append(item.access_token)
        return JSONResponse({"removed": True})

    return app
