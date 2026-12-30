"""Direct Cloud PMS API connector protocol, payload types, and security helpers (Phase 1C).

Defines the vendor-neutral contract implemented by `MewsAdapter` and
`CloudbedsAdapter` so `pms_sync.py` and `pms_api.py` orchestrate direct
night-audit pulls without vendor-specific branching.
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Protocol
from urllib.parse import urlsplit

from usali.redaction import mask_pans
from usali.schemas import LedgerRecord, SegmentRecord, StagedRecord, StatisticRecord

_METADATA_HOSTS = frozenset(
    {
        "169.254.169.254",
        "169.254.170.2",
        "metadata.google.internal",
        "metadata.goog",
        "metadata",
        "fd00:ec2::254",
    }
)
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0"})
_BEARER_RE = re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]{6,}")
_TOKEN_KV_RE = re.compile(
    r"""(?i)\b(access_?token|refresh_?token|client_?token|client_?secret|api_?key|authorization)\b(\s*[:=]\s*["']?)([^\s"',;}{]+)""",
)


class PmsError(Exception):
    """Base error raised by a Cloud PMS API connector."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        provider: str = "PMS",
    ) -> None:
        self.status_code = status_code
        self.message = message
        self.provider = provider
        super().__init__(f"{provider}: {message}" if provider else message)


class PmsAuthError(PmsError):
    """Credentials were rejected, expired, or revoked by the PMS."""


class PmsUnreachable(PmsError):
    """Transient network/transport error reaching the PMS API."""


@dataclass(frozen=True)
class PmsPropertyInfo:
    """Verified remote property identity returned by `PmsProvider.verify()`."""

    external_property_id: str
    name: str
    currency: str | None = None
    timezone: str | None = None


@dataclass(frozen=True)
class PmsTokenUpdate:
    """OAuth2 token pair returned on authorization-code exchange or refresh rotation."""

    access_token: str
    refresh_token: str | None = None
    token_expires_at: datetime | None = None


@dataclass(frozen=True)
class PmsSyncPayload:
    """Normalized daily night-audit snapshot fetched from a Cloud PMS API."""

    pms_source: str  # "MEWS" | "CLOUDBEDS"
    property_id: str
    business_date: date
    financials: list[StagedRecord]
    statistics: list[StatisticRecord]
    ledgers: list[LedgerRecord] = field(default_factory=list)
    segments: list[SegmentRecord] = field(default_factory=list)
    raw_snapshot_json: str = "{}"
    token_update: PmsTokenUpdate | None = None


class PmsProvider(Protocol):
    """Contract implemented by direct Cloud PMS API adapters."""

    provider_name: str  # "mews" | "cloudbeds"
    pms_source: str  # "MEWS" | "CLOUDBEDS"

    def verify(self) -> PmsPropertyInfo:
        """Verify credentials with one live PMS call before persisting."""
        ...

    def fetch_night_audit(self, property_id: str, business_date: date) -> PmsSyncPayload:
        """Pull normalized daily financials and KPIs for `(property_id, business_date)`."""
        ...


def validate_api_base_url(url: str, *, is_production: bool) -> str:
    """Validate an optional per-connection `api_base_url` override against SSRF.

    - Requires `http://` or `https://` (`https://` ONLY in production).
    - Rejects embedded credentials (`user:pass@host`) and cloud metadata endpoints.
    - In production, rejects loopback, private, link-local, and reserved IPs.
    """
    cleaned = url.strip()
    if not cleaned:
        raise ValueError("api_base_url must not be blank")
    if len(cleaned) > 255:
        raise ValueError("api_base_url must be at most 255 characters")
    parts = urlsplit(cleaned)
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError("api_base_url must use http:// or https://")
    if is_production and scheme != "https":
        raise ValueError("api_base_url must use https:// in production")
    if parts.username is not None or parts.password is not None:
        raise ValueError("api_base_url must not contain embedded credentials")
    host = (parts.hostname or "").strip().lower()
    if not host:
        raise ValueError("api_base_url must include a valid hostname")
    if host in _METADATA_HOSTS or host.endswith(".internal"):
        raise ValueError("api_base_url points to a disallowed internal/metadata host")
    if is_production:
        if host in _LOOPBACK_HOSTS or host.endswith(".local"):
            raise ValueError("api_base_url must not target loopback or local hosts in production")
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            ip = None
        if ip is not None and (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        ):
            raise ValueError("api_base_url must not target private or reserved IP addresses in production")
    return cleaned.rstrip("/")


def scrub_error_text(text: str, *secrets: str | None, max_len: int = 500) -> str:
    """Strip any known secret tokens, Bearer headers, and card PANs before
    storing in `PmsConnection.last_sync_error` or returning to operators."""
    cleaned = text.strip()
    for secret in secrets:
        if secret and len(secret) >= 4:
            cleaned = cleaned.replace(secret, "[REDACTED]")
    cleaned = _BEARER_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _TOKEN_KV_RE.sub(r"\1\2[REDACTED]", cleaned)
    cleaned = mask_pans(cleaned)
    return cleaned[:max_len]
