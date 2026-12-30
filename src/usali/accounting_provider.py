"""Provider-agnostic accounting export port (Phase 0C).

Decouples journal-entry posting from QuickBooks Online so Wave 1 (Xero) and
Wave 2 (DATEV EXTF) accounting targets share one orchestration path (`qbo_push`)
while keeping existing QBO exceptions and callers 100% backwards-compatible.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, runtime_checkable

from usali.gl_posting import JePlan

if TYPE_CHECKING:
    from usali.qbo_client import QboClient


class AccountingError(Exception):
    """An accounting provider call failed after exhausting retries (or was refused)."""

    def __init__(self, status: int, message: str, *, prefix: str = "Accounting") -> None:
        super().__init__(f"{prefix} {status}: {message}")
        self.status = status
        self.message = message


class AccountingUnreachable(AccountingError):
    """Transport/network failure reaching the accounting provider (DNS, TCP, TLS, timeout).

    Distinct from `AccountingError` so per-date batch push loops abort rather
    than recording N identical `failed` ledger rows for one outage.
    """


@runtime_checkable
class AccountingProvider(Protocol):
    """Minimal contract for pushing one balanced daily USALI journal entry."""

    @property
    def provider_name(self) -> str: ...

    def post_journal_entry(self, plan: JePlan, *, idempotency_key: str) -> str: ...


class QboAccountingAdapter:
    """Thin `AccountingProvider` adapter over `QboClient`."""

    def __init__(self, client: QboClient) -> None:
        self._client = client

    @property
    def provider_name(self) -> str:
        return "qbo"

    def post_journal_entry(self, plan: JePlan, *, idempotency_key: str) -> str:
        from usali.qbo_push import journal_entry_body

        return self._client.post_journal_entry(
            journal_entry_body(plan), request_id=idempotency_key[:50]
        )

    def close(self) -> None:
        self._client.close()


class DatevExtfAdapter:
    """Accounting provider stub for DATEV EXTF (batch CSV/EXTF file export)."""

    def __init__(self, company_id: str) -> None:
        self._company_id = company_id

    @property
    def provider_name(self) -> str:
        return "datev_extf"

    def post_journal_entry(self, plan: JePlan, *, idempotency_key: str) -> str:
        del plan, idempotency_key
        raise AccountingError(
            409,
            "DATEV EXTF uses batch file export rather than live API push",
            prefix="DATEV",
        )
