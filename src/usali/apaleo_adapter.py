"""Apaleo Headless Cloud PMS REST API v1 adapter & OAuth2 exchange (Phase 2A).

Supports both:
- OAuth2 authorization-code flow (`https://identity.apaleo.com/connect/authorize`
  + `/connect/token`) with automatic rotating `refresh_token` persistence, AND
- Direct Bearer token authentication.

Sign convention (matching `gl_posting.py:291`):
- Revenue & Taxes carry POSITIVE `raw_amount` (Credit on GL posting).
- Payments / Settlements carry NEGATIVE `raw_amount` (Debit to Cash/Card/AR
  Clearing on GL posting).
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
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

logger = logging.getLogger("usali.apaleo")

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
    if isinstance(value, dict):
        return _to_decimal(value.get("amount"))
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return _ZERO


def _extract_error(resp: httpx.Response, *secrets: str | None) -> str:
    try:
        data = resp.json()
    except ValueError:
        return f"HTTP {resp.status_code} from Apaleo API"
    if isinstance(data, dict):
        messages = data.get("messages")
        if isinstance(messages, list) and messages:
            joined = "; ".join(str(m) for m in messages if m)
            if joined:
                return scrub_error_text(joined, *secrets, max_len=250)
        msg = str(
            data.get("title")
            or data.get("message")
            or data.get("error_description")
            or data.get("error")
            or ""
        ).strip()
        if msg:
            return scrub_error_text(msg, *secrets, max_len=250)
    return f"HTTP {resp.status_code} from Apaleo API"


def _parse_token_response(
    resp: httpx.Response, *secrets: str | None
) -> PmsTokenUpdate:
    if resp.status_code in (401, 403):
        raise PmsAuthError(
            _extract_error(resp, *secrets),
            status_code=resp.status_code,
            provider="Apaleo",
        )
    if resp.status_code >= 400:
        raise PmsError(
            _extract_error(resp, *secrets),
            status_code=resp.status_code,
            provider="Apaleo",
        )
    try:
        data = resp.json()
    except ValueError as exc:
        raise PmsError(
            "invalid JSON response from Apaleo token endpoint",
            status_code=resp.status_code,
            provider="Apaleo",
        ) from exc
    if not isinstance(data, dict) or not data.get("access_token"):
        raise PmsError(
            "Apaleo token response missing access_token",
            status_code=resp.status_code,
            provider="Apaleo",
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


def exchange_apaleo_code(
    code: str,
    *,
    token_url: str,
    client_id: str,
    client_secret: str,
    redirect_uri: str,
    timeout: float = 30.0,
    transport: httpx.BaseTransport | None = None,
) -> PmsTokenUpdate:
    """Exchange an Apaleo OAuth2 authorization code for access + refresh tokens."""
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
                f"could not reach Apaleo token endpoint ({type(exc).__name__})",
                status_code=502,
                provider="Apaleo",
            ) from exc
    return _parse_token_response(resp, client_secret)


def _classify_account_aggregate(row: dict[str, Any]) -> tuple[str, bool] | None:
    """Return `(canonical_code, is_settlement)` for an Apaleo daily account aggregate.

    Returns `None` for balance-sheet control accounts (e.g. GuestLedger) that
    should not double-count daily revenue/settlement postings.
    """
    raw_acct = row.get("account")
    acct: dict[str, Any] = raw_acct if isinstance(raw_acct, dict) else {}
    acct_type = str(acct.get("type") or row.get("accountType") or "").strip().lower()
    sub_type = str(acct.get("subType") or row.get("subType") or "").strip().lower()
    number = str(acct.get("number") or row.get("accountNumber") or "").strip().lower()
    name = str(acct.get("name") or row.get("accountName") or "").strip().lower()
    haystack = f"{acct_type} {sub_type} {number} {name}"

    if acct_type in ("guestledger", "guest_ledger", "external"):
        return None

    # Payments & receivables (settlements -> negative raw_amount -> GL Debit)
    if (
        acct_type in ("payments", "payment", "receivables", "receivable")
        or "payment" in haystack
        or "zahlung" in haystack
    ):
        if any(tok in haystack for tok in ("cash", "barzahlung", "bargeld")):
            return "PAYMENT_CASH", True
        if any(tok in haystack for tok in ("bank", "wire", "sepa", "transfer", "überweisung")):
            return "PAYMENT_BANK", True
        if any(
            tok in haystack
            for tok in (
                "direct",
                "city",
                "invoice",
                "receivable",
                "debitor",
                "rechnung",
                "ar_",
            )
        ):
            return "PAYMENT_DIRECT_BILL", True
        return "PAYMENT_CARD", True

    # Pass-through taxes (VAT / MwSt / USt / City Tax / Kurtaxe -> positive -> GL Credit)
    if (
        acct_type in ("taxes", "tax", "vat", "liabilities", "liability")
        or any(
            tok in haystack
            for tok in ("tax", "vat", "mwst", "ust", "kurtaxe", "bettensteuer", "steuer")
        )
    ):
        if any(
            tok in haystack
            for tok in ("occupancy", "city", "lodging", "tourist", "kurtaxe", "bettensteuer")
        ):
            return "TAX_OCCUPANCY", False
        return "TAX_SALES", False

    # Operated department & ancillary revenues (-> positive -> GL Credit)
    if any(tok in haystack for tok in ("room", "accommodation", "lodging", "logis", "zimmer")):
        return "ROOM_REVENUE", False
    if any(tok in haystack for tok in ("parking", "garage", "valet", "parkplatz", "tiefgarage")):
        return "PARKING_REVENUE", False
    if any(
        tok in haystack
        for tok in (
            "food",
            "beverage",
            "f&b",
            "restaurant",
            "breakfast",
            "frühstück",
            "bar",
            "gastronomy",
            "minibar",
        )
    ):
        return "FB_REVENUE", False
    return "OTHER_REVENUE", False


def _parse_iso_date(raw: Any) -> date | None:
    if not raw:
        return None
    text = str(raw).strip()
    if len(text) >= 10:
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None
    return None


class ApaleoAdapter:
    """Direct Apaleo Headless PMS API v1 client implementing `PmsProvider`."""

    provider_name: str = "apaleo"
    pms_source: str = "APALEO"

    def __init__(
        self,
        *,
        access_token: str,
        refresh_token: str | None = None,
        token_expires_at: datetime | None = None,
        external_property_id: str | None = None,
        base_url: str = "https://api.apaleo.com",
        token_url: str = "https://identity.apaleo.com/connect/token",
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
                "Apaleo access token expired and no refresh_token is stored",
                status_code=401,
                provider="Apaleo",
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
                f"could not reach Apaleo token endpoint ({type(exc).__name__})",
                status_code=502,
                provider="Apaleo",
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

    def _request(
        self,
        client: httpx.Client,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self._ensure_fresh_token(client)
        url = f"{self._base_url}{path}"

        for attempt in range(2):
            try:
                resp = client.request(
                    method,
                    url,
                    params=params,
                    json=json_body,
                    headers={
                        "Authorization": f"Bearer {self._access_token}",
                        "Accept": "application/json",
                    },
                )
            except httpx.HTTPError as exc:
                raise PmsUnreachable(
                    f"could not reach Apaleo API ({type(exc).__name__})",
                    status_code=502,
                    provider="Apaleo",
                ) from exc

            if resp.status_code == 401 and attempt == 0 and self._refresh_token:
                self._refresh_access_token(client)
                continue

            if resp.status_code in (401, 403):
                raise PmsAuthError(
                    _extract_error(resp, self._access_token, self._refresh_token),
                    status_code=resp.status_code,
                    provider="Apaleo",
                )
            if resp.status_code >= 400:
                raise PmsError(
                    _extract_error(resp, self._access_token, self._refresh_token),
                    status_code=resp.status_code,
                    provider="Apaleo",
                )
            if resp.status_code == 204 or not resp.content:
                return {}
            try:
                body = resp.json()
            except ValueError as exc:
                raise PmsError(
                    f"invalid JSON response from Apaleo ({path})",
                    status_code=resp.status_code,
                    provider="Apaleo",
                ) from exc
            if not isinstance(body, dict):
                raise PmsError(
                    f"unexpected non-object JSON response from Apaleo ({path})",
                    status_code=resp.status_code,
                    provider="Apaleo",
                )
            return body

        raise PmsAuthError(
            "Apaleo authentication failed after token refresh",
            status_code=401,
            provider="Apaleo",
        )

    def _resolve_property_obj(self, client: httpx.Client) -> dict[str, Any]:
        if self._external_property_id:
            return self._request(
                client,
                "GET",
                f"/inventory/v1/properties/{self._external_property_id}",
            )
        listing = self._request(client, "GET", "/inventory/v1/properties")
        props = listing.get("properties")
        if isinstance(props, list) and props and isinstance(props[0], dict):
            return props[0]
        if listing.get("id"):
            return listing
        raise PmsError(
            "Apaleo returned no accessible properties",
            provider="Apaleo",
        )

    def verify(self) -> PmsPropertyInfo:
        """Verify credentials via `/inventory/v1/properties`."""
        with httpx.Client(timeout=self._timeout, transport=self._transport) as client:
            prop = self._resolve_property_obj(client)

        ext_id = str(prop.get("id") or self._external_property_id or "").strip()
        if not ext_id:
            raise PmsError(
                "Apaleo property response missing id",
                provider="Apaleo",
            )
        self._external_property_id = ext_id
        name = str(prop.get("name") or ext_id).strip()
        currency_raw = prop.get("currencyCode") or prop.get("currency")
        currency = str(currency_raw).strip().upper() if currency_raw else None
        tz_raw = prop.get("timeZone") or prop.get("timezone")
        timezone = str(tz_raw).strip() if tz_raw else None
        return PmsPropertyInfo(
            external_property_id=ext_id,
            name=name,
            currency=currency,
            timezone=timezone,
        )

    def fetch_night_audit(
        self, property_id: str, business_date: date
    ) -> PmsSyncPayload:
        """Pull daily finance aggregates, unit inventory, and reservations from Apaleo."""
        day_iso = business_date.isoformat()
        with httpx.Client(timeout=self._timeout, transport=self._transport) as client:
            if not self._external_property_id:
                prop = self._resolve_property_obj(client)
                self._external_property_id = str(prop.get("id") or property_id).strip()
            ext_id = self._external_property_id

            finance_resp = self._request(
                client,
                "POST",
                "/finance/v1/accounts/aggregate-daily",
                json_body={
                    "propertyId": ext_id,
                    "from": day_iso,
                    "to": day_iso,
                },
            )
            units_resp = self._request(
                client,
                "GET",
                "/inventory/v1/units",
                params={"propertyId": ext_id, "pageSize": "1000"},
            )
            res_resp = self._request(
                client,
                "GET",
                "/booking/v1/reservations",
                params={
                    "propertyIds": ext_id,
                    "from": day_iso,
                    "to": day_iso,
                    "pageSize": "1000",
                },
            )

        totals: dict[str, Decimal] = {code: _ZERO for code in _CANONICAL_CODE_ORDER}
        raw_aggregates = (
            finance_resp.get("aggregates")
            or finance_resp.get("accountAggregates")
            or finance_resp.get("accounts")
            or []
        )
        if isinstance(raw_aggregates, list):
            for row in raw_aggregates:
                if not isinstance(row, dict):
                    continue
                classified = _classify_account_aggregate(row)
                if classified is None:
                    continue
                code, is_settlement = classified
                has_split = "creditedAmount" in row or "debitedAmount" in row
                if has_split:
                    credited = _to_decimal(row.get("creditedAmount"))
                    debited = _to_decimal(row.get("debitedAmount"))
                    if is_settlement:
                        # Settlements are NEGATIVE (GL Debit to Cash/Card/AR Clearing).
                        net_settlement = debited - credited
                        if net_settlement == _ZERO:
                            continue
                        totals[code] -= net_settlement
                    else:
                        # Revenues & taxes are POSITIVE (GL Credit).
                        net_rev = credited - debited
                        if net_rev == _ZERO:
                            continue
                        totals[code] += net_rev
                else:
                    amt = _to_decimal(row.get("amount"))
                    if amt == _ZERO:
                        continue
                    if is_settlement:
                        totals[code] -= abs(amt) if amt > _ZERO else amt
                    else:
                        totals[code] += amt

        units = units_resp.get("units") or []
        if isinstance(units, list) and units:
            total_rooms = len(units)
            ooo_rooms = sum(
                1
                for u in units
                if isinstance(u, dict)
                and (
                    str((u.get("status") or {}).get("condition") or u.get("status") or "")
                    .strip()
                    .lower()
                    in ("outoforder", "out_of_order", "ooo")
                    or (
                        isinstance(u.get("maintenance"), dict)
                        and str(u["maintenance"].get("type") or "").strip().lower()
                        == "outoforder"
                    )
                )
            )
            rooms_available = max(0, total_rooms - ooo_rooms)
        else:
            total_rooms = int(_to_decimal(units_resp.get("count") or 0))
            rooms_available = total_rooms

        reservations = res_resp.get("reservations") or []
        rooms_occupied = 0
        arrivals = 0
        departures = 0
        no_shows = 0
        in_house_persons = 0
        if isinstance(reservations, list):
            for res in reservations:
                if not isinstance(res, dict):
                    continue
                status = str(res.get("status") or "").strip().lower()
                arr = _parse_iso_date(res.get("arrival"))
                dep = _parse_iso_date(res.get("departure"))
                if status == "canceled":
                    continue
                if status == "noshow":
                    if arr == business_date or arr is None:
                        no_shows += 1
                    continue
                if arr == business_date:
                    arrivals += 1
                if dep == business_date:
                    departures += 1
                staying = (
                    (arr is not None and dep is not None and arr <= business_date < dep)
                    or (arr is None and dep is None and status in ("inhouse", "confirmed"))
                )
                if staying:
                    rooms_occupied += 1
                    adults = int(_to_decimal(res.get("adults") or 0))
                    children_ages = res.get("childrenAges")
                    children = (
                        len(children_ages)
                        if isinstance(children_ages, list)
                        else int(_to_decimal(res.get("children") or 0))
                    )
                    in_house_persons += adults + children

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

        occ_pct = (
            (Decimal(rooms_occupied) / Decimal(rooms_available) * Decimal("100")).quantize(
                _QUANT_2DP, rounding=ROUND_HALF_UP
            )
            if rooms_available > 0
            else _ZERO
        )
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
