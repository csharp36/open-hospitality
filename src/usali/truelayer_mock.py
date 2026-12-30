"""Local mock TrueLayer (UK FCA & EU Open Banking) server for tests & dev (Phase 2A)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse


@dataclass
class _MockGrant:
    access_token: str
    credentials_id: str
    institution_name: str
    revoked: bool = False


@dataclass
class TrueLayerMockState:
    client_id: str = "tl-client-mock"
    client_secret: str = "tl-secret-mock"
    grants_by_token: dict[str, _MockGrant] = field(default_factory=dict)
    revoked_tokens: list[str] = field(default_factory=list)
    fail_remove: bool = False
    accounts: list[dict[str, Any]] = field(default_factory=list)
    balances_by_id: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    transactions_by_id: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    _seq: int = 0

    def next_seq(self) -> int:
        self._seq += 1
        return self._seq


def _default_accounts() -> list[dict[str, Any]]:
    # Full UK account number, sort code, and IBAN appear on the upstream wire;
    # TrueLayerAdapter MUST extract ONLY last-4 `mask` (ADR-012 §1).
    return [
        {
            "account_id": "tl-acct-uk-01",
            "account_type": "BUSINESS_TRANSACTION",
            "display_name": "Barclays Business Current",
            "currency": "GBP",
            "account_number": {
                "number": "12345678",
                "sort_code": "20-00-00",
                "iban": "GB29NWBK60161331926819",
            },
        },
    ]


def _default_balances() -> dict[str, list[dict[str, Any]]]:
    return {
        "tl-acct-uk-01": [
            {
                "currency": "GBP",
                "current": 34800.00,
                "available": 34800.00,
            }
        ]
    }


def _default_transactions() -> dict[str, list[dict[str, Any]]]:
    # TrueLayer wire convention: CREDIT = inflow (positive), DEBIT = outflow (negative).
    return {
        "tl-acct-uk-01": [
            {
                "transaction_id": "tl-txn-card-01",
                "timestamp": "2026-08-15T10:15:00Z",
                "description": "WORLDPAY MERCHANT SETTLEMENT",
                "merchant_name": "Worldpay UK",
                "transaction_type": "CREDIT",
                "transaction_category": "TRANSFER",
                "amount": 1890.00,
                "currency": "GBP",
            },
            {
                "transaction_id": "tl-txn-ota-02",
                "timestamp": "2026-08-16T08:00:00Z",
                "description": "BOOKING.COM UK PAYOUT",
                "merchant_name": "Booking.com",
                "transaction_type": "CREDIT",
                "transaction_category": "TRANSFER",
                "amount": 960.00,
                "currency": "GBP",
            },
            {
                "transaction_id": "tl-txn-paye-03",
                "timestamp": "2026-08-17T09:00:00Z",
                "description": "HMRC PAYE DIRECT DEBIT",
                "merchant_name": "HMRC",
                "transaction_type": "DEBIT",
                "transaction_category": "DIRECT_DEBIT",
                "amount": -3150.00,
                "currency": "GBP",
            },
            {
                "transaction_id": "tl-txn-linen-04",
                "timestamp": "2026-08-17T14:30:00Z",
                "description": "JOHNSONS HOTEL LINEN LTD",
                "merchant_name": "Johnsons Linen",
                "transaction_type": "DEBIT",
                "transaction_category": "PURCHASE",
                "amount": 285.50,
                "currency": "GBP",
            },
        ]
    }


def create_truelayer_mock_app(state: TrueLayerMockState | None = None) -> FastAPI:
    st = state if state is not None else TrueLayerMockState()
    if not st.accounts:
        st.accounts = _default_accounts()
    if not st.balances_by_id:
        st.balances_by_id = _default_balances()
    if not st.transactions_by_id:
        st.transactions_by_id = _default_transactions()

    app = FastAPI(title="Open Hospitality TrueLayer Mock")
    app.state.mock_state = st

    def _require_grant(request: Request) -> _MockGrant | JSONResponse:
        auth = request.headers.get("Authorization", "")
        token = auth.removeprefix("Bearer ").strip() if auth.startswith("Bearer ") else ""
        grant = st.grants_by_token.get(token)
        if grant is None or grant.revoked:
            return JSONResponse(
                status_code=401,
                content={"error": "invalid_token", "error_description": "token unknown or revoked"},
            )
        return grant

    @app.post("/connect/token")
    async def connect_token(request: Request) -> JSONResponse:
        raw_body = (await request.body()).decode("utf-8")
        form = {k: v[0] for k, v in parse_qs(raw_body).items() if v}
        if (
            form.get("client_id") != st.client_id
            or form.get("client_secret") != st.client_secret
        ):
            return JSONResponse(
                status_code=401,
                content={"error": "invalid_client", "error_description": "bad client credentials"},
            )
        code = form.get("code", "")
        if not code.startswith("tl-code-"):
            return JSONResponse(
                status_code=400,
                content={
                    "error": "invalid_grant",
                    "error_description": "code must start with 'tl-code-'",
                },
            )
        seq = st.next_seq()
        token = f"tl-access-{seq}"
        cred_id = f"tl-cred-{seq}"
        st.grants_by_token[token] = _MockGrant(
            access_token=token,
            credentials_id=cred_id,
            institution_name="Barclays Business UK (Mock)",
        )
        return JSONResponse(
            {
                "access_token": token,
                "refresh_token": f"tl-refresh-{seq}",
                "token_type": "Bearer",
                "expires_in": 3600,
            }
        )

    @app.get("/data/v1/me")
    def data_me(request: Request) -> JSONResponse:
        grant = _require_grant(request)
        if isinstance(grant, JSONResponse):
            return grant
        return JSONResponse(
            {
                "results": [
                    {
                        "credentials_id": grant.credentials_id,
                        "provider": {
                            "display_name": grant.institution_name,
                            "provider_id": "uk-ob-barclays",
                        },
                    }
                ]
            }
        )

    @app.get("/data/v1/accounts")
    def data_accounts(request: Request) -> JSONResponse:
        grant = _require_grant(request)
        if isinstance(grant, JSONResponse):
            return grant
        return JSONResponse({"results": st.accounts})

    @app.get("/data/v1/accounts/{account_id}/balance")
    def data_balance(account_id: str, request: Request) -> JSONResponse:
        grant = _require_grant(request)
        if isinstance(grant, JSONResponse):
            return grant
        return JSONResponse({"results": st.balances_by_id.get(account_id, [])})

    @app.get("/data/v1/accounts/{account_id}/transactions")
    def data_transactions(account_id: str, request: Request) -> JSONResponse:
        grant = _require_grant(request)
        if isinstance(grant, JSONResponse):
            return grant
        from_cursor = request.query_params.get("from")
        if from_cursor == "2026-08-17":
            return JSONResponse({"results": []})
        return JSONResponse({"results": st.transactions_by_id.get(account_id, [])})

    @app.delete("/api/delete")
    def revoke_consent(request: Request) -> JSONResponse:
        grant = _require_grant(request)
        if isinstance(grant, JSONResponse):
            return grant
        if st.fail_remove:
            return JSONResponse(
                status_code=500,
                content={"error": "server_error", "error_description": "simulated failure"},
            )
        grant.revoked = True
        st.revoked_tokens.append(grant.access_token)
        return JSONResponse({"deleted": True})

    return app
