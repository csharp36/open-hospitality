"""The /api/bank surface (OH-28 / ADR-012): bank connections, account linking,
audited transaction sync, matching queue, and derived period reconciliation.

Authorization split:
- Reads (`GET /connections`, `GET /transactions`, `GET /reconciliation`): any
  operator (router-level `operator_gates`).
- Connection & account administration (`POST /link-token`, `POST /connections`,
  `DELETE /connections/{id}`, `PUT /accounts/{id}/link`): `org_admin` only.
- Day-to-day reconciliation (`POST /connections/{id}/sync`,
  `POST /transactions/{id}/match|unmatch|exclude`): `org_admin | accountant`.

`access_token` is NEVER returned on any wire model (ADR-012 §2).
"""

from datetime import date, datetime
from decimal import Decimal
from typing import cast

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from usali import bank_reconciliation, fiscal
from usali.auth import (
    ACCOUNTANT,
    ORG_ADMIN,
    Principal,
    request_session_factory,
    require_grants,
)
from usali.bank_provider import BankFeedProvider, BankProviderError
from usali.enable_banking_adapter import ENABLE_BANKING_COUNTRIES
from usali.models import BankAccount, BankConnection, BankMatch, BankTransaction, Property
from usali.plaid_adapter import PLAID_SUPPORTED_COUNTRIES, PLAID_SUPPORTED_LANGUAGES
from usali.truelayer_adapter import TRUELAYER_COUNTRIES

router = APIRouter(prefix="/api/bank")

require_bank_admin = require_grants(ORG_ADMIN)
require_reconciler = require_grants(ORG_ADMIN, ACCOUNTANT)

_BANK_PROVIDER_CATALOG: tuple[tuple[str, str, list[str], list[str]], ...] = (
    (
        "plaid",
        "Plaid (US / Canada / UK / EU)",
        ["US", "CA", "UK", "EU"],
        sorted(PLAID_SUPPORTED_COUNTRIES),
    ),
    (
        "enable_banking",
        "Enable Banking (EU / DACH PSD2 & FinTS)",
        ["DACH", "EU", "EEA"],
        list(ENABLE_BANKING_COUNTRIES),
    ),
    (
        "truelayer",
        "TrueLayer (UK FCA & EU Open Banking)",
        ["UK", "EU"],
        list(TRUELAYER_COUNTRIES),
    ),
)
_KNOWN_BANK_PROVIDERS: frozenset[str] = frozenset(p[0] for p in _BANK_PROVIDER_CATALOG)


def _session(request: Request) -> Session:
    return request_session_factory(request)()


def _configured_providers(request: Request) -> dict[str, BankFeedProvider]:
    providers: dict[str, BankFeedProvider] = {}
    raw_map = getattr(request.app.state, "bank_providers", None)
    if isinstance(raw_map, dict):
        for name, prov in raw_map.items():
            if prov is not None:
                providers[str(name)] = cast(BankFeedProvider, prov)
    single = getattr(request.app.state, "bank_provider", None)
    if single is not None:
        prov_obj = cast(BankFeedProvider, single)
        providers.setdefault(prov_obj.provider_name, prov_obj)
    return providers


def _resolve_provider(
    request: Request, provider_name: str | None = None
) -> BankFeedProvider:
    configured = _configured_providers(request)
    target = (provider_name or "").strip().lower()
    if not target:
        single = getattr(request.app.state, "bank_provider", None)
        if single is not None:
            return cast(BankFeedProvider, single)
        target = "plaid"
    if target not in _KNOWN_BANK_PROVIDERS and target not in configured:
        raise HTTPException(
            status_code=422, detail=f"unsupported bank feed provider: {target!r}"
        )
    resolved = configured.get(target)
    if resolved is None:
        raise HTTPException(
            status_code=503,
            detail=f"bank feed provider {target!r} is not configured",
        )
    return resolved


# --- Wire models -------------------------------------------------------------


class BankProviderInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str
    label: str
    regions: list[str]
    countries: list[str]
    configured: bool


class BankProvidersResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    providers: list[BankProviderInfo]


class LinkTokenResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    link_token: str
    expiration: str
    provider: str
    auth_url: str | None = None


class ConnectBankBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    public_token: str = Field(min_length=1, max_length=200)
    institution_name: str | None = Field(default=None, max_length=120)
    provider: str | None = Field(default=None, max_length=32)


class BankAccountModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bank_account_id: int
    connection_id: int
    name: str
    mask: str | None
    subtype: str | None
    currency: str = "USD"
    property_id: str | None
    gl_account_code: str | None
    current_balance: str
    balance_as_of: datetime | None


class BankConnectionModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connection_id: int
    provider: str
    institution_name: str
    connected_at: datetime
    connected_by: str
    last_synced_at: datetime | None
    accounts: list[BankAccountModel]


class ConnectionsListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connections: list[BankConnectionModel]


class LinkAccountBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    property_id: str | None = Field(default=None, max_length=50)
    gl_account_code: str | None = Field(default=None, max_length=50)


class SyncResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connection_id: int
    added: int
    modified: int
    removed: int
    auto_matched: int
    cursor: str


class MatchModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    match_id: int
    match_kind: str
    target_ref: str
    matched_amount: str
    confidence: str
    matched_by: str
    matched_at: datetime
    notes: str | None


class CandidateModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    match_kind: str
    target_ref: str
    label: str
    business_date: date
    amount: str


class BankTransactionModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bank_txn_id: int
    bank_account_id: int
    posted_date: date
    authorized_date: date | None
    amount: str
    currency: str = "USD"
    name: str
    merchant_name: str | None
    category: str | None
    pending: bool
    status: str
    excluded_reason: str | None
    match: MatchModel | None
    candidates: list[CandidateModel]


class TransactionsListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    transactions: list[BankTransactionModel]


class ManualMatchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    match_kind: str
    target_ref: str = Field(min_length=1, max_length=200)
    notes: str | None = Field(default=None, max_length=300)


class ExcludeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1, max_length=300)


class ReconciliationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bank_account_id: int
    property_id: str
    gl_account_code: str
    period_key: str
    period_start: date
    period_end: date
    bank_balance: str
    gl_book_balance: str
    variance: str
    matched_count: int
    matched_net: str
    unmatched_count: int
    unmatched_net: str
    excluded_count: int
    pending_count: int
    reconciled: bool


def _acct_model(a: BankAccount) -> BankAccountModel:
    return BankAccountModel(
        bank_account_id=a.bank_account_id,
        connection_id=a.connection_id,
        name=a.name,
        mask=a.mask,
        subtype=a.subtype,
        currency=a.currency,
        property_id=a.property_id,
        gl_account_code=a.gl_account_code,
        current_balance=str(Decimal(str(a.current_balance)).quantize(Decimal("0.01"))),
        balance_as_of=a.balance_as_of,
    )


def _match_model(m: BankMatch) -> MatchModel:
    return MatchModel(
        match_id=m.match_id,
        match_kind=m.match_kind,
        target_ref=m.target_ref,
        matched_amount=str(Decimal(str(m.matched_amount)).quantize(Decimal("0.01"))),
        confidence=m.confidence,
        matched_by=m.matched_by,
        matched_at=m.matched_at,
        notes=m.notes,
    )


# --- Endpoints ---------------------------------------------------------------


@router.get("/providers")
def list_providers(request: Request) -> BankProvidersResponse:
    configured = _configured_providers(request)
    return BankProvidersResponse(
        providers=[
            BankProviderInfo(
                provider=prov_key,
                label=label,
                regions=list(regions),
                countries=list(countries),
                configured=prov_key in configured,
            )
            for prov_key, label, regions, countries in _BANK_PROVIDER_CATALOG
        ]
    )


@router.post("/link-token")
def create_link_token(
    request: Request,
    provider: str | None = Query(default=None),
    principal: Principal = Depends(require_bank_admin),
) -> LinkTokenResponse:
    resolved = _resolve_provider(request, provider)
    is_plaid = resolved.provider_name == "plaid"
    country_codes: list[str] = []
    seen_countries: set[str] = set()
    language = "en"
    with _session(request) as session:
        prop_rows = session.execute(
            select(Property.country_code, Property.locale).order_by(
                Property.created_at, Property.property_id
            )
        ).all()
        for idx, (raw_country, raw_locale) in enumerate(prop_rows):
            code = (raw_country or "").strip().upper()
            if code and code not in seen_countries:
                if not is_plaid or code in PLAID_SUPPORTED_COUNTRIES:
                    seen_countries.add(code)
                    country_codes.append(code)
            if idx == 0 and raw_locale:
                prefix = raw_locale.strip().replace("_", "-").split("-", 1)[0].lower()
                if prefix and (not is_plaid or prefix in PLAID_SUPPORTED_LANGUAGES):
                    language = prefix
    effective_countries = country_codes or (["US"] if is_plaid else None)
    try:
        res = resolved.create_link_token(
            client_user_id=principal.subject,
            country_codes=effective_countries,
            language=language,
        )
    except BankProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    return LinkTokenResponse(
        link_token=res.link_token,
        expiration=res.expiration,
        provider=resolved.provider_name,
        auth_url=res.auth_url,
    )


@router.post("/connections", status_code=201)
def create_connection(
    body: ConnectBankBody,
    request: Request,
    principal: Principal = Depends(require_bank_admin),
) -> BankConnectionModel:
    resolved = _resolve_provider(request, body.provider)
    with _session(request) as session:
        try:
            conn, accounts = bank_reconciliation.connect_bank(
                session,
                resolved,
                public_token=body.public_token,
                institution_name=body.institution_name,
                actor=principal.subject,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except BankProviderError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from None
        session.commit()
        return BankConnectionModel(
            connection_id=conn.connection_id,
            provider=conn.provider,
            institution_name=conn.institution_name,
            connected_at=conn.connected_at,
            connected_by=conn.connected_by,
            last_synced_at=conn.last_synced_at,
            accounts=[_acct_model(a) for a in accounts],
        )


@router.get("/connections")
def list_connections(request: Request) -> ConnectionsListResponse:
    with _session(request) as session:
        conns = (
            session.execute(
                select(BankConnection).order_by(BankConnection.connection_id)
            )
            .scalars()
            .all()
        )
        accts = (
            session.execute(
                select(BankAccount).order_by(BankAccount.bank_account_id)
            )
            .scalars()
            .all()
        )
        by_conn: dict[int, list[BankAccountModel]] = {}
        for a in accts:
            by_conn.setdefault(a.connection_id, []).append(_acct_model(a))
        return ConnectionsListResponse(
            connections=[
                BankConnectionModel(
                    connection_id=c.connection_id,
                    provider=c.provider,
                    institution_name=c.institution_name,
                    connected_at=c.connected_at,
                    connected_by=c.connected_by,
                    last_synced_at=c.last_synced_at,
                    accounts=by_conn.get(c.connection_id, []),
                )
                for c in conns
            ]
        )


@router.delete("/connections/{connection_id}", status_code=204)
def remove_connection(
    connection_id: int,
    request: Request,
    principal: Principal = Depends(require_bank_admin),
) -> None:
    with _session(request) as session:
        conn = session.get(BankConnection, connection_id)
        if conn is None:
            raise HTTPException(
                status_code=404, detail=f"bank connection {connection_id} not found"
            )
        resolved = _resolve_provider(request, conn.provider)
        try:
            bank_reconciliation.disconnect_bank(
                session, resolved, connection_id=connection_id, actor=principal.subject
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except BankProviderError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from None
        session.commit()


@router.put("/accounts/{bank_account_id}/link")
def link_account(
    bank_account_id: int,
    body: LinkAccountBody,
    request: Request,
    principal: Principal = Depends(require_bank_admin),
) -> BankAccountModel:
    with _session(request) as session:
        try:
            acct = bank_reconciliation.link_bank_account(
                session,
                bank_account_id=bank_account_id,
                property_id=body.property_id,
                gl_account_code=body.gl_account_code,
                actor=principal.subject,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        session.commit()
        return _acct_model(acct)


@router.post("/connections/{connection_id}/sync")
def sync_bank_connection(
    connection_id: int,
    request: Request,
    principal: Principal = Depends(require_reconciler),
) -> SyncResponse:
    with _session(request) as session:
        conn = session.get(BankConnection, connection_id)
        if conn is None:
            raise HTTPException(
                status_code=404, detail=f"bank connection {connection_id} not found"
            )
        resolved = _resolve_provider(request, conn.provider)
        try:
            res = bank_reconciliation.sync_connection(
                session, resolved, connection_id=connection_id, actor=principal.subject
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except BankProviderError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from None
        session.commit()
        return SyncResponse(
            connection_id=res.connection_id,
            added=res.added,
            modified=res.modified,
            removed=res.removed,
            auto_matched=res.auto_matched,
            cursor=res.cursor,
        )


@router.get("/transactions")
def list_transactions(
    request: Request,
    bank_account_id: int | None = Query(default=None),
    status: str | None = Query(default=None),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
) -> TransactionsListResponse:
    with _session(request) as session:
        stmt = select(BankTransaction)
        if bank_account_id is not None:
            stmt = stmt.where(BankTransaction.bank_account_id == bank_account_id)
        if status is not None:
            stmt = stmt.where(BankTransaction.status == status)
        if date_from is not None:
            stmt = stmt.where(BankTransaction.posted_date >= date_from)
        if date_to is not None:
            stmt = stmt.where(BankTransaction.posted_date <= date_to)
        txns = (
            session.execute(
                stmt.order_by(BankTransaction.posted_date.desc(), BankTransaction.bank_txn_id.desc())
            )
            .scalars()
            .all()
        )
        accts_by_id = {
            a.bank_account_id: a
            for a in session.execute(select(BankAccount)).scalars()
        }
        matches_by_txn = {
            m.bank_txn_id: m
            for m in session.execute(select(BankMatch)).scalars()
        }
        used_refs = {m.target_ref for m in matches_by_txn.values()}
        out: list[BankTransactionModel] = []
        for t in txns:
            m = matches_by_txn.get(t.bank_txn_id)
            acct = accts_by_id.get(t.bank_account_id)
            cands = (
                bank_reconciliation.suggest_candidates(
                    session, acct=acct, txn=t, used_refs=used_refs
                )
                if t.status == "unmatched" and not t.pending and acct is not None
                else []
            )
            out.append(
                BankTransactionModel(
                    bank_txn_id=t.bank_txn_id,
                    bank_account_id=t.bank_account_id,
                    posted_date=t.posted_date,
                    authorized_date=t.authorized_date,
                    amount=str(Decimal(str(t.amount)).quantize(Decimal("0.01"))),
                    currency=t.currency,
                    name=t.name,
                    merchant_name=t.merchant_name,
                    category=t.category,
                    pending=t.pending,
                    status=t.status,
                    excluded_reason=t.excluded_reason,
                    match=None if m is None else _match_model(m),
                    candidates=[
                        CandidateModel(
                            match_kind=c.match_kind,
                            target_ref=c.target_ref,
                            label=c.label,
                            business_date=c.business_date,
                            amount=str(c.amount),
                        )
                        for c in cands
                    ],
                )
            )
        return TransactionsListResponse(transactions=out)


@router.post("/transactions/{bank_txn_id}/match")
def match_txn(
    bank_txn_id: int,
    body: ManualMatchBody,
    request: Request,
    principal: Principal = Depends(require_reconciler),
) -> MatchModel:
    with _session(request) as session:
        try:
            m = bank_reconciliation.match_transaction(
                session,
                bank_txn_id=bank_txn_id,
                match_kind=body.match_kind,
                target_ref=body.target_ref,
                notes=body.notes,
                actor=principal.subject,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except bank_reconciliation.BankStateConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        session.commit()
        return _match_model(m)


@router.post("/transactions/{bank_txn_id}/unmatch")
def unmatch_txn(
    bank_txn_id: int,
    request: Request,
    principal: Principal = Depends(require_reconciler),
) -> dict[str, str]:
    with _session(request) as session:
        try:
            bank_reconciliation.unmatch_transaction(
                session, bank_txn_id=bank_txn_id, actor=principal.subject
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        session.commit()
        return {"status": "unmatched"}


@router.post("/transactions/{bank_txn_id}/exclude")
def exclude_txn(
    bank_txn_id: int,
    body: ExcludeBody,
    request: Request,
    principal: Principal = Depends(require_reconciler),
) -> dict[str, str]:
    with _session(request) as session:
        try:
            bank_reconciliation.exclude_transaction(
                session,
                bank_txn_id=bank_txn_id,
                reason=body.reason,
                actor=principal.subject,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except bank_reconciliation.BankStateConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        session.commit()
        return {"status": "excluded"}


@router.get("/reconciliation")
def get_reconciliation(
    request: Request,
    bank_account_id: int = Query(...),
    period: str = Query(..., min_length=1),
) -> ReconciliationResponse:
    with _session(request) as session:
        try:
            s = bank_reconciliation.reconciliation_status(
                session, bank_account_id=bank_account_id, period_key=period
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except (bank_reconciliation.BankStateConflict, fiscal.FiscalCalendarNotConfigured) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        return ReconciliationResponse(
            bank_account_id=s.bank_account_id,
            property_id=s.property_id,
            gl_account_code=s.gl_account_code,
            period_key=s.period_key,
            period_start=s.period_start,
            period_end=s.period_end,
            bank_balance=str(s.bank_balance),
            gl_book_balance=str(s.gl_book_balance),
            variance=str(s.variance),
            matched_count=s.matched_count,
            matched_net=str(s.matched_net),
            unmatched_count=s.unmatched_count,
            unmatched_net=str(s.unmatched_net),
            excluded_count=s.excluded_count,
            pending_count=s.pending_count,
            reconciled=s.reconciled,
        )
