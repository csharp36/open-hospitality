"""In-process mock Xero OAuth2 + Accounting API server (Phase 0C).

Endpoints mirrored faithfully for unit and integration testing:
- `POST /connect/token` — OAuth2 `authorization_code` and rotating `refresh_token`
  grants requiring HTTP Basic auth.
- `GET /connections` — Bearer-authenticated tenant discovery returning `tenantId`.
- `POST /api.xro/2.0/ManualJournals` — Bearer + `Xero-tenant-id` authenticated
  ManualJournal creation with `Idempotency-Key` replay, balanced signed
  `LineAmount` validation, and `X-Mock-Fault` fault injection
  (`throttle-once:<nonce>` -> 429, `expired-once:<nonce>` -> 401).
- `GET /mock/manualjournals` — mock-only introspection returning posted entries.
"""

from __future__ import annotations

import secrets
import time
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any

from fastapi import FastAPI, Form, Request
from fastapi.responses import JSONResponse

_FAULT_HEADER = "X-Mock-Fault"


@dataclass
class _State:
    access_tokens: dict[str, float] = field(default_factory=dict)
    refresh_tokens: set[str] = field(default_factory=set)
    manual_journals: list[dict[str, Any]] = field(default_factory=list)
    replay_responses: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    faults_seen: set[str] = field(default_factory=set)
    next_id: int = 1


def _oauth_error(status: int, error: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": error})


def _auth_error(detail: str = "AuthenticationUnsuccessful") -> JSONResponse:
    return JSONResponse(
        status_code=401,
        content={"Title": "Unauthorized", "Status": 401, "Detail": detail},
    )


def _validation_error(message: str) -> JSONResponse:
    return JSONResponse(
        status_code=400,
        content={
            "ErrorNumber": 10,
            "Type": "ValidationException",
            "Message": "A validation exception occurred",
            "Elements": [{"ValidationErrors": [{"Message": message}]}],
        },
    )


def _validate_manual_journal(body: dict[str, Any]) -> JSONResponse | None:
    lines = body.get("JournalLines")
    if not isinstance(lines, list) or len(lines) < 2:
        return _validation_error("ManualJournal must contain at least two JournalLines")
    total = Decimal(0)
    for i, line in enumerate(lines):
        if not isinstance(line, dict):
            return _validation_error(f"JournalLines[{i}] must be an object")
        code = line.get("AccountCode")
        if not isinstance(code, str) or not code.strip():
            return _validation_error(f"JournalLines[{i}] missing AccountCode")
        raw_amount = line.get("LineAmount")
        if raw_amount is None or isinstance(raw_amount, bool):
            return _validation_error(f"JournalLines[{i}] missing LineAmount")
        try:
            amount = Decimal(str(raw_amount))
        except InvalidOperation:
            return _validation_error(f"JournalLines[{i}] invalid LineAmount {raw_amount!r}")
        if not amount.is_finite() or amount == 0:
            return _validation_error(
                f"JournalLines[{i}] LineAmount must be finite and non-zero"
            )
        total += amount
    if total != Decimal(0):
        return _validation_error(
            f"ManualJournal lines are out of balance (sum={total})"
        )
    return None


def create_mock_xero(
    *,
    tenant_id: str = "xero-tenant-mock-1",
    token_ttl_seconds: float = 1800.0,
) -> FastAPI:
    """Build an in-process mock Xero FastAPI app with isolated state."""
    state = _State()
    state.refresh_tokens.add("mock")
    app = FastAPI(title="mock-xero", docs_url=None, redoc_url=None)

    def _mint_tokens() -> dict[str, object]:
        access = secrets.token_urlsafe(32)
        refresh = secrets.token_urlsafe(32)
        state.access_tokens[access] = time.monotonic() + token_ttl_seconds
        state.refresh_tokens.add(refresh)
        return {
            "access_token": access,
            "refresh_token": refresh,
            "expires_in": int(token_ttl_seconds),
            "token_type": "Bearer",
            "scope": "openid profile email accounting.journals.read accounting.transactions offline_access",
        }

    def _check_bearer(request: Request, *, check_fault: bool = True) -> JSONResponse | None:
        accept = request.headers.get("Accept", "")
        if "application/json" not in accept and "*/*" not in accept:
            return JSONResponse(
                status_code=400,
                content={"Message": "mock requires Accept: application/json"},
            )
        if check_fault:
            fault = request.headers.get(_FAULT_HEADER)
            if fault and fault not in state.faults_seen:
                if fault.startswith("throttle-once"):
                    state.faults_seen.add(fault)
                    return JSONResponse(
                        status_code=429,
                        headers={"Retry-After": "1"},
                        content={
                            "Title": "Too Many Requests",
                            "Status": 429,
                            "Detail": "Rate limit exceeded",
                        },
                    )
                if fault.startswith("expired-once"):
                    state.faults_seen.add(fault)
                    return _auth_error("TokenExpired")
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            return _auth_error()
        deadline = state.access_tokens.get(auth.removeprefix("Bearer "))
        if deadline is None or time.monotonic() >= deadline:
            return _auth_error("TokenExpired")
        return None

    @app.post("/connect/token")
    async def token(
        request: Request,
        grant_type: Annotated[str, Form()],
        code: Annotated[str | None, Form()] = None,
        refresh_token: Annotated[str | None, Form()] = None,
    ) -> JSONResponse:
        if not request.headers.get("Authorization", "").startswith("Basic "):
            return _oauth_error(401, "invalid_client")
        if grant_type == "authorization_code":
            if not code:
                return _oauth_error(400, "invalid_request")
            return JSONResponse(content=_mint_tokens())
        if grant_type == "refresh_token":
            if refresh_token not in state.refresh_tokens:
                return _oauth_error(400, "invalid_grant")
            state.refresh_tokens.discard(refresh_token)
            return JSONResponse(content=_mint_tokens())
        return _oauth_error(400, "unsupported_grant_type")

    @app.get("/connections")
    async def connections(request: Request) -> JSONResponse:
        if (denied := _check_bearer(request, check_fault=False)) is not None:
            return denied
        return JSONResponse(
            content=[
                {
                    "id": "xero-conn-1",
                    "tenantId": tenant_id,
                    "tenantType": "ORGANISATION",
                    "tenantName": "Mock Hospitality Ltd",
                }
            ]
        )

    @app.post("/api.xro/2.0/ManualJournals")
    async def create_manual_journal(
        body: dict[str, Any],
        request: Request,
    ) -> JSONResponse:
        if (denied := _check_bearer(request)) is not None:
            return denied
        req_tenant = request.headers.get("Xero-tenant-id", "")
        if not req_tenant or req_tenant != tenant_id:
            return JSONResponse(
                status_code=403,
                content={
                    "Title": "Forbidden",
                    "Status": 403,
                    "Detail": "Xero-tenant-id missing or unauthorized",
                },
            )
        idem_key = request.headers.get("Idempotency-Key")
        if idem_key:
            replayed = state.replay_responses.get((req_tenant, idem_key))
            if replayed is not None:
                return JSONResponse(content=replayed)

        # Accept either a single ManualJournal object or {"ManualJournals": [obj]}.
        journal_obj = body
        if "ManualJournals" in body and isinstance(body["ManualJournals"], list) and body["ManualJournals"]:
            first = body["ManualJournals"][0]
            if isinstance(first, dict):
                journal_obj = first

        if (invalid := _validate_manual_journal(journal_obj)) is not None:
            return invalid

        mj_id = f"xero-mj-{state.next_id}"
        state.next_id += 1
        entry = {**journal_obj, "ManualJournalID": mj_id}
        state.manual_journals.append(entry)
        response = {"ManualJournals": [entry]}
        if idem_key:
            state.replay_responses[(req_tenant, idem_key)] = response
        return JSONResponse(content=response)

    @app.get("/mock/manualjournals")
    async def list_manual_journals() -> JSONResponse:
        """Mock-only introspection endpoint."""
        return JSONResponse(content=state.manual_journals)

    return app
