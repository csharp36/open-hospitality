"""Local mock Enable Banking (EU/DACH PSD2 & FinTS) server for tests & dev (Phase 2A)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse


@dataclass
class _MockSession:
    session_id: str
    institution_name: str
    revoked: bool = False


@dataclass
class EnableBankingMockState:
    app_id: str = "eb-app-mock"
    private_key: str = "eb-key-mock"
    sessions: dict[str, _MockSession] = field(default_factory=dict)
    auth_requests: list[dict[str, Any]] = field(default_factory=list)
    revoked_sessions: list[str] = field(default_factory=list)
    fail_remove: bool = False
    accounts: list[dict[str, Any]] = field(default_factory=list)
    balances_by_uid: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    transactions_by_uid: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    _seq: int = 0

    def next_seq(self) -> int:
        self._seq += 1
        return self._seq


def _default_accounts() -> list[dict[str, Any]]:
    # Full IBANs appear on the upstream Enable Banking wire; EnableBankingAdapter
    # MUST extract ONLY last-4 `mask` and NEVER store full IBANs (ADR-012 §1).
    return [
        {
            "uid": "eb-acct-de-01",
            "name": "Deutsche Bank Geschäftskonto",
            "account_id": {"iban": "DE89370400440532013000"},
            "cash_account_type": "CACC",
            "currency": "EUR",
        },
        {
            "uid": "eb-acct-de-02",
            "name": "Sparkasse Lohnkonto",
            "account_id": {"iban": "DE12500105170648489890"},
            "cash_account_type": "CACC",
            "currency": "EUR",
        },
    ]


def _default_balances() -> dict[str, list[dict[str, Any]]]:
    return {
        "eb-acct-de-01": [
            {
                "balance_type": "CLBD",
                "balance_amount": {"amount": "62450.00", "currency": "EUR"},
            }
        ],
        "eb-acct-de-02": [
            {
                "balance_type": "CLBD",
                "balance_amount": {"amount": "18900.00", "currency": "EUR"},
            }
        ],
    }


def _default_transactions() -> dict[str, list[dict[str, Any]]]:
    # Enable Banking wire convention: CRDT = inflow (positive), DBIT = outflow (negative).
    return {
        "eb-acct-de-01": [
            {
                "entry_reference": "eb-txn-card-01",
                "booking_date": "2026-08-15",
                "value_date": "2026-08-15",
                "transaction_amount": {"amount": "2450.00", "currency": "EUR"},
                "credit_debit_indicator": "CRDT",
                "status": "BOOK",
                "debtor": {"name": "Concardis Card Settlement"},
                "remittance_information": ["GIROCARD / VISA SETTLEMENT"],
            },
            {
                "entry_reference": "eb-txn-ota-02",
                "booking_date": "2026-08-16",
                "value_date": "2026-08-16",
                "transaction_amount": {"amount": "1320.50", "currency": "EUR"},
                "credit_debit_indicator": "CRDT",
                "status": "BOOK",
                "debtor": {"name": "Booking.com B.V."},
                "remittance_information": ["SEPA PAYOUT BOOKING.COM"],
            },
            {
                "entry_reference": "eb-txn-linen-03",
                "booking_date": "2026-08-17",
                "value_date": "2026-08-17",
                "transaction_amount": {"amount": "410.25", "currency": "EUR"},
                "credit_debit_indicator": "DBIT",
                "status": "BOOK",
                "creditor": {"name": "Alpen Wäscherei GmbH"},
                "remittance_information": ["RECHNUNG WAESCHESERVICE"],
            },
        ],
        "eb-acct-de-02": [
            {
                "entry_reference": "eb-txn-payroll-04",
                "booking_date": "2026-08-17",
                "value_date": "2026-08-17",
                "transaction_amount": {"amount": "5800.00", "currency": "EUR"},
                "credit_debit_indicator": "DBIT",
                "status": "BOOK",
                "creditor": {"name": "DATEV Lohn & Gehalt"},
                "remittance_information": ["SEPA SAMMELUEBERWEISUNG LOHN"],
            },
        ],
    }


def create_enable_banking_mock_app(
    state: EnableBankingMockState | None = None,
) -> FastAPI:
    st = state if state is not None else EnableBankingMockState()
    if not st.accounts:
        st.accounts = _default_accounts()
    if not st.balances_by_uid:
        st.balances_by_uid = _default_balances()
    if not st.transactions_by_uid:
        st.transactions_by_uid = _default_transactions()

    app = FastAPI(title="Open Hospitality Enable Banking Mock")
    app.state.mock_state = st

    def _check_auth(request: Request) -> JSONResponse | None:
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Bearer ") or len(auth) < 10:
            return JSONResponse(status_code=401, content={"message": "Unauthorized"})
        return None

    def _require_session(session_id: str) -> _MockSession | JSONResponse:
        sess = st.sessions.get(session_id)
        if sess is None or sess.revoked:
            return JSONResponse(
                status_code=401,
                content={"message": "Enable Banking session unknown or revoked"},
            )
        return sess

    @app.post("/auth")
    def start_auth(body: dict[str, Any], request: Request) -> JSONResponse:
        err = _check_auth(request)
        if err is not None:
            return err
        st.auth_requests.append(dict(body))
        seq = st.next_seq()
        country = (body.get("aspsp") or {}).get("country", "DE")
        return JSONResponse(
            {
                "url": f"https://tilisy.enablebanking.mock/auth/{seq}?country={country}",
                "authorization_id": f"eb-auth-{seq}",
                "expires_at": "2099-01-01T00:00:00Z",
            }
        )

    @app.post("/sessions")
    def create_session(body: dict[str, Any], request: Request) -> JSONResponse:
        err = _check_auth(request)
        if err is not None:
            return err
        code = str(body.get("code") or "")
        if not code.startswith("eb-code-"):
            return JSONResponse(
                status_code=400,
                content={"message": "authorization code must start with 'eb-code-'"},
            )
        seq = st.next_seq()
        sid = f"eb-sess-{seq}"
        inst = "Deutsche Bank Business (Mock)"
        st.sessions[sid] = _MockSession(session_id=sid, institution_name=inst)
        return JSONResponse(
            {
                "session_id": sid,
                "aspsp": {"name": inst, "country": "DE"},
                "accounts": st.accounts,
            }
        )

    @app.get("/sessions/{session_id}")
    def get_session(session_id: str, request: Request) -> JSONResponse:
        err = _check_auth(request)
        if err is not None:
            return err
        sess = _require_session(session_id)
        if isinstance(sess, JSONResponse):
            return sess
        return JSONResponse(
            {
                "session_id": sess.session_id,
                "aspsp": {"name": sess.institution_name, "country": "DE"},
                "accounts": st.accounts,
            }
        )

    @app.delete("/sessions/{session_id}")
    def delete_session(session_id: str, request: Request) -> JSONResponse:
        err = _check_auth(request)
        if err is not None:
            return err
        sess = _require_session(session_id)
        if isinstance(sess, JSONResponse):
            return sess
        if st.fail_remove:
            return JSONResponse(
                status_code=500,
                content={"message": "simulated Enable Banking revocation failure"},
            )
        sess.revoked = True
        st.revoked_sessions.append(session_id)
        return JSONResponse({"revoked": True})

    @app.get("/accounts/{uid}/balances")
    def get_balances(uid: str, request: Request) -> JSONResponse:
        err = _check_auth(request)
        if err is not None:
            return err
        return JSONResponse({"balances": st.balances_by_uid.get(uid, [])})

    @app.get("/accounts/{uid}/transactions")
    def get_transactions(
        uid: str, request: Request, continuation_key: str | None = None
    ) -> JSONResponse:
        err = _check_auth(request)
        if err is not None:
            return err
        if continuation_key == "eb-cursor-v1":
            return JSONResponse({"transactions": [], "continuation_key": "eb-cursor-v1"})
        return JSONResponse(
            {
                "transactions": st.transactions_by_uid.get(uid, []),
                "continuation_key": "eb-cursor-v1",
            }
        )

    return app
