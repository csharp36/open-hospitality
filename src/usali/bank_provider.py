"""Provider-agnostic bank aggregator port (OH-28 / ADR-009 / ADR-012).

Canonical types the app speaks; each adapter (Plaid v1, Yodlee later) maps its
wire shape to these types at the boundary.

Security invariants (ADR-012):
- Read-only transaction and balance scope ONLY — never account/routing numbers,
  never online-banking credentials, never payment initiation.
- Money is `Decimal` dollars everywhere; canonical sign convention is
  **positive = inflow/deposit, negative = outflow/withdrawal** (adapters flip
  provider-specific inverted signs at the boundary).
- `ExchangedToken.__repr__` redacts `access_token`; `BankProviderError` never
  includes tokens or secrets.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Protocol


class BankProviderError(Exception):
    """A bank aggregator call failed. Messages must NEVER carry tokens or secrets."""


@dataclass(frozen=True)
class LinkTokenResult:
    link_token: str
    expiration: str
    auth_url: str | None = None


@dataclass(frozen=True)
class ExchangedToken:
    access_token: str
    item_id: str
    institution_name: str

    def __repr__(self) -> str:
        return (
            f"ExchangedToken(item_id={self.item_id!r}, "
            f"institution_name={self.institution_name!r}, access_token='***')"
        )


@dataclass(frozen=True)
class ProviderBankAccount:
    """One business operating account. Carries ONLY opaque external ID and
    last-4 mask — never full account or routing numbers (ADR-012 §1)."""

    external_account_id: str
    name: str
    mask: str | None
    subtype: str | None
    current_balance: Decimal
    currency: str = "USD"


@dataclass(frozen=True)
class ProviderTransaction:
    """One canonical bank transaction (positive = inflow, negative = outflow)."""

    external_txn_id: str
    external_account_id: str
    posted_date: date
    authorized_date: date | None
    amount: Decimal
    name: str
    merchant_name: str | None
    category: str | None
    pending: bool
    currency: str = "USD"


@dataclass(frozen=True)
class TransactionSyncPage:
    added: list[ProviderTransaction]
    modified: list[ProviderTransaction]
    removed_ids: list[str]
    next_cursor: str
    has_more: bool


class BankFeedProvider(Protocol):
    provider_name: str

    def create_link_token(
        self,
        *,
        client_user_id: str,
        country_codes: list[str] | None = None,
        language: str = "en",
    ) -> LinkTokenResult: ...

    def exchange_public_token(self, public_token: str) -> ExchangedToken: ...

    def get_accounts(self, access_token: str) -> list[ProviderBankAccount]: ...

    def sync_transactions(
        self, access_token: str, *, cursor: str | None = None
    ) -> TransactionSyncPage: ...

    def remove_item(self, access_token: str) -> None: ...
