"""Cloudbeds REST API v1.2/v1.3 adapter & OAuth2 code/refresh exchange (Phase 1C).

Supports both:
- OAuth2 authorization-code flow with rotating `refresh_token` persistence, AND
- Direct API key / personal access token authentication.

Sign convention (matching `gl_posting.py:291`):
- Revenue & Taxes carry POSITIVE `raw_amount` (Credit on GL posting).
- Payments / Settlements carry NEGATIVE `raw_amount` (Debit to Cash/Card/AR
  Clearing on GL posting).
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

import httpx

from usali.pms_provider import (
    PmsAuthError,
    PmsError,
    PmsPropertyInfo,
    PmsSyncPayload,
    PmsTokenUpdate,
    PmsUnreachable,
    scrub_error_text,
)
from usali.schemas import StagedRecord, StatisticRecord

logger = logging.getLogger("usali.cloudbeds")

_QUANT_4DP = Decimal("0.0001")
_QUANT_2DP = Decimal("0.01")
_ZERO = Decimal("0")
_REFRESH_LEEWAY = timedelta(seconds=120)

_CODE_DESCRIPTIONS: dict[str, tuple[str, str]] = {
    "ROOM_REVENUE": ("Room Revenue", "Revenue"),
    "FB_REVENUE": ("Food & Beverage Revenue", "Revenue"),
    "PARKING_REVENUE": ("Parking Revenue", "Revenue"),
    "OTHER_REVENUE": ("Other Operated Revenue", "Revenue"),
    "TAX_OCCUPANCY": ("Occupancy / City Tax", "Taxes"),
    "TAX_SALES": ("Sales Tax / VAT", "Taxes"),
    "PAYMENT_CARD": ("Credit Card Payments", "Settlements"),
    "PAYMENT_CASH": ("Cash Payments", "Settlements"),
    "PAYMENT_BANK": ("Bank Transfer Payments", "Settlements"),
    "PAYMENT_DIRECT_BILL": ("Direct Bill / City Ledger Payments", "Settlements"),
}

_CANONICAL_CODE_ORDER: tuple[str, ...] = (
    "ROOM_REVENUE",
    "FB_REVENUE",
    "PARKING_REVENUE",
    "OTHER_REVENUE",
    "TAX_OCCUPANCY",
    "TAX_SALES",
    "PAYMENT_CARD",
    "PAYMENT_CASH",
    "PAYMENT_BANK",
    "PAYMENT_DIRECT_BILL",
)


def _to_decimal(value: Any) -> Decimal:
    if value is None or isinstance(value, bool):
        return _ZERO
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return _ZERO


def _extract_error(resp: httpx.Response, *secrets: str | None) -> str:
    try:
        data = resp.json()
    except ValueError:
        return f"HTTP {resp.status_code} from Cloudbeds API"
    if isinstance(data, dict):
        msg = str(
            data.get("message")
            or data.get("error_description")
            or data.get("error")
            or ""
        ).strip()
        if msg:
            return scrub_error_text(msg, *secrets, max_len=250)
    return f"HTTP {resp.status_code} from Cloudbeds API"


def _parse_token_response(
    resp: httpx.Response, *secrets: str | None
) -> PmsTokenUpdate:
    if resp.status_code in (401, 403):
        raise PmsAuthError(
            _extract_error(resp, *secrets),
            status_code=resp.status_code,
            provider="Cloudbeds",
        )
    if resp.status_code >= 400:
        raise PmsError(
            _extract_error(resp, *secrets),
            status_code=resp.status_code,
            provider="Cloudbeds",
        )
    try:
        data = resp.json()
    except ValueError as exc:
        raise PmsError(
            "invalid JSON response from Cloudbeds token endpoint",
            status_code=resp.status_code,
            provider="Cloudbeds",
        ) from exc
    if not isinstance(data, dict) or not data.get("access_token"):
        raise PmsError(
            "Cloudbeds token response missing access_token",
            status_code=resp.status_code,
            provider="Cloudbeds",
        )
    access_token = str(data["access_token"])
    refresh_raw = data.get("refresh_token")
    refresh_token = str(refresh_raw) if refresh_raw else None
    expires_in = data.get("expires_in")
    expires_at: datetime | None = None
    if expires_in is not None:
        try:
            expires_at = datetime.now(UTC) + timedelta(seconds=int(expires_in))
        except (TypeError, ValueError):
            expires_at = None
    return PmsTokenUpdate(
        access_token=access_token,
        refresh_token=refresh_token,
        token_expires_at=expires_at,
    )


def exchange_cloudbeds_code(
    code: str,
    *,
    token_url: str,
    client_id: str,
    client_secret: str,
    redirect_uri: str,
    timeout: float = 30.0,
    transport: httpx.BaseTransport | None = None,
) -> PmsTokenUpdate:
    """Exchange a Cloudbeds OAuth2 authorization code for tokens."""
    with httpx.Client(timeout=timeout, transport=transport) as client:
        try:
            resp = client.post(
                token_url,
                data={
                    "grant_type": "authorization_code",
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "redirect_uri": redirect_uri,
                    "code": code,
                },
            )
        except httpx.HTTPError as exc:
            raise PmsUnreachable(
                f"could not reach Cloudbeds token endpoint ({type(exc).__name__})",
                status_code=502,
                provider="Cloudbeds",
            ) from exc
    return _parse_token_response(resp, client_secret)


def _classify_transaction(txn: dict[str, Any]) -> tuple[str, bool]:
    """Return `(canonical_code, is_settlement)` for a Cloudbeds transaction row."""
    txn_type = str(txn.get("transactionType") or "").strip().lower()
    category = str(txn.get("transactionCategory") or "").strip().lower()
    code_str = str(txn.get("transactionCode") or "").strip().lower()
    desc = str(txn.get("description") or "").strip().lower()
    haystack = f"{txn_type} {category} {code_str} {desc}"

    if txn_type == "credit" or "payment" in category or "payment" in code_str:
        if "cash" in haystack:
            return "PAYMENT_CASH", True
        if any(tok in haystack for tok in ("bank", "wire", "transfer", "eft", "sepa")):
            return "PAYMENT_BANK", True
        if any(tok in haystack for tok in ("direct", "city", "invoice", "receivable")):
            return "PAYMENT_DIRECT_BILL", True
        return "PAYMENT_CARD", True

    if "tax" in category or "tax" in code_str or "vat" in haystack or "gst" in haystack:
        if any(tok in haystack for tok in ("occupancy", "city", "lodging", "tourist", "tot")):
            return "TAX_OCCUPANCY", False
        return "TAX_SALES", False

    if any(tok in haystack for tok in ("room", "accommodation", "lodging")):
        return "ROOM_REVENUE", False
    if any(tok in haystack for tok in ("parking", "garage", "valet")):
        return "PARKING_REVENUE", False
    if any(tok in haystack for tok in ("food", "beverage", "f&b", "restaurant", "breakfast", "bar")):
        return "FB_REVENUE", False
    return "OTHER_REVENUE", False


class CloudbedsAdapter:
    """Direct Cloudbeds REST API v1.2/v1.3 client implementing `PmsProvider`."""

    provider_name: str = "cloudbeds"
    pms_source: str = "CLOUDBEDS"

    def __init__(
        self,
        *,
        access_token: str,
        refresh_token: str | None = None,
        token_expires_at: datetime | None = None,
        external_property_id: str | None = None,
        base_url: str = "https://api.cloudbeds.com/api/v1.2",
        token_url: str = "https://hotels.cloudbeds.com/api/v1.1/access_token",
        client_id: str = "",
        client_secret: str = "",
        timeout: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._access_token = access_token
        self._refresh_token = refresh_token
        self._token_expires_at = token_expires_at
        self._external_property_id = external_property_id
        self._base_url = base_url.rstrip("/")
        self._token_url = token_url
        self._client_id = client_id
        self._client_secret = client_secret
        self._timeout = timeout
        self._transport = transport
        self._rotated_tokens: PmsTokenUpdate | None = None

    @property
    def rotated_tokens(self) -> PmsTokenUpdate | None:
        return self._rotated_tokens

    def _refresh_access_token(self, client: httpx.Client) -> None:
        if not self._refresh_token:
            raise PmsAuthError(
                "Cloudbeds access token expired and no refresh_token is stored",
                status_code=401,
                provider="Cloudbeds",
            )
        try:
            resp = client.post(
                self._token_url,
                data={
                    "grant_type": "refresh_token",
                    "client_id": self._client_id,
                    "client_secret": self._client_secret,
                    "refresh_token": self._refresh_token,
                },
            )
        except httpx.HTTPError as exc:
            raise PmsUnreachable(
                f"could not reach Cloudbeds token endpoint ({type(exc).__name__})",
                status_code=502,
                provider="Cloudbeds",
            ) from exc
        updated = _parse_token_response(
            resp, self._access_token, self._refresh_token, self._client_secret
        )
        self._access_token = updated.access_token
        if updated.refresh_token:
            self._refresh_token = updated.refresh_token
        self._token_expires_at = updated.token_expires_at
        self._rotated_tokens = PmsTokenUpdate(
            access_token=self._access_token,
            refresh_token=self._refresh_token,
            token_expires_at=self._token_expires_at,
        )

    def _ensure_fresh_token(self, client: httpx.Client) -> None:
        if (
            self._refresh_token
            and self._token_expires_at is not None
            and self._token_expires_at <= datetime.now(UTC) + _REFRESH_LEEWAY
        ):
            self._refresh_access_token(client)

    def _get(
        self,
        client: httpx.Client,
        path: str,
        params: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        self._ensure_fresh_token(client)
        query: dict[str, str] = dict(params or {})
        if self._external_property_id and "propertyID" not in query:
            query["propertyID"] = self._external_property_id
        url = f"{self._base_url}{path}"

        for attempt in range(2):
            try:
                resp = client.get(
                    url,
                    params=query,
                    headers={
                        "Authorization": f"Bearer {self._access_token}",
                        "Accept": "application/json",
                    },
                )
            except httpx.HTTPError as exc:
                raise PmsUnreachable(
                    f"could not reach Cloudbeds API ({type(exc).__name__})",
                    status_code=502,
                    provider="Cloudbeds",
                ) from exc

            if resp.status_code == 401 and attempt == 0 and self._refresh_token:
                self._refresh_access_token(client)
                continue

            if resp.status_code in (401, 403):
                raise PmsAuthError(
                    _extract_error(resp, self._access_token, self._refresh_token),
                    status_code=resp.status_code,
                    provider="Cloudbeds",
                )
            if resp.status_code >= 400:
                raise PmsError(
                    _extract_error(resp, self._access_token, self._refresh_token),
                    status_code=resp.status_code,
                    provider="Cloudbeds",
                )
            try:
                body = resp.json()
            except ValueError as exc:
                raise PmsError(
                    f"invalid JSON response from Cloudbeds ({path})",
                    status_code=resp.status_code,
                    provider="Cloudbeds",
                ) from exc
            if not isinstance(body, dict):
                raise PmsError(
                    f"unexpected non-object JSON response from Cloudbeds ({path})",
                    status_code=resp.status_code,
                    provider="Cloudbeds",
                )
            if body.get("success") is False:
                msg = scrub_error_text(
                    str(body.get("message") or "Cloudbeds returned success=false"),
                    self._access_token,
                    self._refresh_token,
                    max_len=250,
                )
                raise PmsError(msg, status_code=resp.status_code, provider="Cloudbeds")
            return body

        raise PmsAuthError("Cloudbeds authentication failed after token refresh", status_code=401, provider="Cloudbeds")

    def verify(self) -> PmsPropertyInfo:
        """Verify credentials via `GET /getHotelDetails`."""
        with httpx.Client(timeout=self._timeout, transport=self._transport) as client:
            body = self._get(client, "/getHotelDetails")

        data = body.get("data")
        if not isinstance(data, dict):
            raise PmsError(
                "Cloudbeds getHotelDetails response missing data object",
                provider="Cloudbeds",
            )
        ext_id = str(data.get("propertyID") or self._external_property_id or "").strip()
        if not ext_id:
            raise PmsError(
                "Cloudbeds getHotelDetails response missing propertyID",
                provider="Cloudbeds",
            )
        name = str(data.get("propertyName") or ext_id).strip()
        curr_obj = data.get("propertyCurrency")
        currency = (
            str(curr_obj.get("currencyCode")).strip().upper()
            if isinstance(curr_obj, dict) and curr_obj.get("currencyCode")
            else None
        )
        tz = data.get("propertyTimezone")
        return PmsPropertyInfo(
            external_property_id=ext_id,
            name=name,
            currency=currency,
            timezone=str(tz).strip() if tz else None,
        )

    def fetch_night_audit(
        self, property_id: str, business_date: date
    ) -> PmsSyncPayload:
        """Pull daily transactions and dashboard KPIs from Cloudbeds."""
        day_iso = business_date.isoformat()
        with httpx.Client(timeout=self._timeout, transport=self._transport) as client:
            txns_resp = self._get(
                client,
                "/getTransactions",
                {
                    "resultsFrom": f"{day_iso} 00:00:00",
                    "resultsTo": f"{day_iso} 23:59:59",
                },
            )
            dash_resp = self._get(
                client,
                "/getDashboard",
                {"date": day_iso},
            )

        totals: dict[str, Decimal] = {code: _ZERO for code in _CANONICAL_CODE_ORDER}
        raw_txns = txns_resp.get("data") or []
        if isinstance(raw_txns, list):
            for txn in raw_txns:
                if not isinstance(txn, dict):
                    continue
                if bool(txn.get("isDeleted")):
                    continue
                amount = _to_decimal(txn.get("amount"))
                if amount == _ZERO:
                    continue
                code, is_settlement = _classify_transaction(txn)
                if is_settlement:
                    # Sign convention: settlements are NEGATIVE so gl_posting Debits
                    # Cash / Credit Card / AR Clearing and Credits Revenue & Taxes.
                    totals[code] -= abs(amount) if amount > _ZERO else amount
                else:
                    totals[code] += amount

        dash = dash_resp.get("data")
        if not isinstance(dash, dict):
            dash = {}

        total_rooms = int(_to_decimal(dash.get("totalRooms") or dash.get("roomsTotal") or 0))
        rooms_available = int(
            _to_decimal(dash.get("roomsAvailable") or dash.get("availableRooms") or total_rooms)
        )
        rooms_occupied = int(
            _to_decimal(dash.get("roomsOccupied") or dash.get("occupiedRooms") or 0)
        )
        arrivals = int(_to_decimal(dash.get("arrivals") or dash.get("checkIns") or 0))
        departures = int(_to_decimal(dash.get("departures") or dash.get("checkOuts") or 0))
        no_shows = int(_to_decimal(dash.get("noShows") or 0))
        in_house_persons = int(
            _to_decimal(dash.get("inHouseGuests") or dash.get("guestsInHouse") or 0)
        )

        financials: list[StagedRecord] = []
        for code in _CANONICAL_CODE_ORDER:
            amt = totals[code].quantize(_QUANT_4DP, rounding=ROUND_HALF_UP)
            if amt == _ZERO:
                continue
            desc, section = _CODE_DESCRIPTIONS[code]
            financials.append(
                StagedRecord(
                    property_id=property_id,
                    pms_source=self.pms_source,
                    report_type="pms_api_sync",
                    business_date=business_date,
                    pms_trx_code=code,
                    pms_trx_desc=desc,
                    raw_amount=amt,
                    room_count=rooms_occupied if code == "ROOM_REVENUE" else 0,
                    section=section,
                )
            )

        room_rev = totals["ROOM_REVENUE"]
        fb_rev = totals["FB_REVENUE"]
        other_rev = totals["OTHER_REVENUE"] + totals["PARKING_REVENUE"]
        total_rev = room_rev + fb_rev + other_rev

        occ_raw = dash.get("percentageOccupied")
        if occ_raw is not None:
            occ_pct = _to_decimal(occ_raw).quantize(_QUANT_2DP, rounding=ROUND_HALF_UP)
        elif rooms_available > 0:
            occ_pct = (
                Decimal(rooms_occupied) / Decimal(rooms_available) * Decimal("100")
            ).quantize(_QUANT_2DP, rounding=ROUND_HALF_UP)
        else:
            occ_pct = _ZERO

        adr = (
            (room_rev / Decimal(rooms_occupied)).quantize(_QUANT_2DP, rounding=ROUND_HALF_UP)
            if rooms_occupied > 0
            else _ZERO
        )
        revpar = (
            (room_rev / Decimal(rooms_available)).quantize(_QUANT_2DP, rounding=ROUND_HALF_UP)
            if rooms_available > 0
            else _ZERO
        )

        kpi_pairs: list[tuple[str, Decimal]] = [
            ("Total Rooms", Decimal(total_rooms)),
            ("Rooms Available", Decimal(rooms_available)),
            ("Rooms Occupied", Decimal(rooms_occupied)),
            ("Occupancy %", occ_pct),
            ("ADR", adr),
            ("RevPAR", revpar),
            ("Room Revenue", room_rev.quantize(_QUANT_4DP, rounding=ROUND_HALF_UP)),
            ("F&B Revenue", fb_rev.quantize(_QUANT_4DP, rounding=ROUND_HALF_UP)),
            ("Other Revenue", other_rev.quantize(_QUANT_4DP, rounding=ROUND_HALF_UP)),
            ("Total Revenue", total_rev.quantize(_QUANT_4DP, rounding=ROUND_HALF_UP)),
            ("Arrivals", Decimal(arrivals)),
            ("Departures", Decimal(departures)),
            ("No Shows", Decimal(no_shows)),
            ("In-House Guests", Decimal(in_house_persons)),
        ]
        statistics = [
            StatisticRecord(
                property_id=property_id,
                pms_source=self.pms_source,
                report_type="pms_api_sync",
                business_date=business_date,
                metric_label=label,
                period_label="DAY",
                is_prior_year=False,
                value=val,
            )
            for label, val in kpi_pairs
        ]

        snapshot = {
            "provider": self.provider_name,
            "property_id": property_id,
            "business_date": day_iso,
            "financials": [
                {"code": r.pms_trx_code, "amount": str(r.raw_amount)}
                for r in financials
            ],
            "statistics": [
                {"label": s.metric_label, "value": str(s.value)}
                for s in statistics
            ],
        }
        raw_snapshot_json = json.dumps(snapshot, sort_keys=True, separators=(",", ":"))
        return PmsSyncPayload(
            pms_source=self.pms_source,
            property_id=property_id,
            business_date=business_date,
            financials=financials,
            statistics=statistics,
            raw_snapshot_json=raw_snapshot_json,
            token_update=self._rotated_tokens,
        )
