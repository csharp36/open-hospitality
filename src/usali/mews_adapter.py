"""Mews Connector API adapter (Phase 1C).

Authenticates via JSON-body `ClientToken` (app-level) + `AccessToken`
(per-enterprise/property) and pulls daily accounting items, payments, room
inventory, and reservations for USALI night-audit ingestion.

Sign convention (matching `gl_posting.py:291`):
- Revenue (`ROOM_REVENUE`, `FB_REVENUE`, `PARKING_REVENUE`, `OTHER_REVENUE`)
  and Taxes (`TAX_OCCUPANCY`, `TAX_SALES`) are emitted with POSITIVE `raw_amount`
  (Credit on GL posting).
- Settlements (`PAYMENT_CARD`, `PAYMENT_CASH`, `PAYMENT_BANK`,
  `PAYMENT_DIRECT_BILL`) are emitted with NEGATIVE `raw_amount` (Debit to
  cash/card/AR clearing on GL posting).
"""

from __future__ import annotations

import json
import logging
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

import httpx

from usali.pms_provider import (
    PmsAuthError,
    PmsError,
    PmsPropertyInfo,
    PmsSyncPayload,
    PmsUnreachable,
    scrub_error_text,
)
from usali.schemas import StagedRecord, StatisticRecord

logger = logging.getLogger("usali.mews")

_QUANT_4DP = Decimal("0.0001")
_QUANT_2DP = Decimal("0.01")
_ZERO = Decimal("0")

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
    "PAYMENT_DIRECT_BILL": ("Direct Bill / Invoice Payments", "Settlements"),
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


def _extract_error_message(resp: httpx.Response, *secrets: str) -> str:
    try:
        data = resp.json()
    except ValueError:
        return f"HTTP {resp.status_code} from Mews API"
    if isinstance(data, dict):
        msg = str(data.get("Message") or data.get("Details") or data.get("error") or "").strip()
        if msg:
            return scrub_error_text(msg, *secrets, max_len=250)
    return f"HTTP {resp.status_code} from Mews API"


def _classify_revenue_code(
    item: dict[str, Any],
    categories: dict[str, dict[str, str]],
) -> str:
    item_type = str(item.get("Type") or "").strip().lower()
    cat_id = str(item.get("AccountingCategoryId") or "")
    cat = categories.get(cat_id, {})
    haystack = " ".join(
        [
            item_type,
            str(item.get("Name") or ""),
            cat.get("classification", ""),
            cat.get("name", ""),
            cat.get("code", ""),
        ]
    ).lower()

    if item_type == "spaceorder" or "accommodation" in haystack or "room" in haystack:
        return "ROOM_REVENUE"
    if any(tok in haystack for tok in ("parking", "garage", "valet")):
        return "PARKING_REVENUE"
    if any(
        tok in haystack
        for tok in (
            "food",
            "beverage",
            "f&b",
            "restaurant",
            "breakfast",
            "bar",
            "minibar",
            "dining",
        )
    ):
        return "FB_REVENUE"
    return "OTHER_REVENUE"


def _classify_tax_code(tax_entry: dict[str, Any]) -> str:
    haystack = " ".join(
        [
            str(tax_entry.get("Code") or ""),
            str(tax_entry.get("Name") or ""),
            str(tax_entry.get("Type") or ""),
        ]
    ).lower()
    if any(
        tok in haystack
        for tok in ("occupancy", "city", "lodging", "tourist", "tourism", "tot", "hotel")
    ):
        return "TAX_OCCUPANCY"
    return "TAX_SALES"


def _classify_payment_code(payment: dict[str, Any]) -> str:
    discriminator = str(
        payment.get("Discriminator") or payment.get("Type") or ""
    ).strip().lower()
    method = str(payment.get("Method") or payment.get("Name") or "").strip().lower()
    haystack = f"{discriminator} {method}"
    if any(tok in haystack for tok in ("cash",)):
        return "PAYMENT_CASH"
    if any(tok in haystack for tok in ("wire", "bank", "sepa", "transfer", "bacs", "ach")):
        return "PAYMENT_BANK"
    if any(tok in haystack for tok in ("invoice", "direct", "cityledger", "receivable", "bill")):
        return "PAYMENT_DIRECT_BILL"
    return "PAYMENT_CARD"


class MewsAdapter:
    """Direct Mews Connector API client implementing `PmsProvider`."""

    provider_name: str = "mews"
    pms_source: str = "MEWS"

    def __init__(
        self,
        *,
        access_token: str,
        client_token: str,
        base_url: str = "https://api.mews.com",
        external_property_id: str | None = None,
        client_name: str = "OpenHospitality 1.0",
        timeout: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._access_token = access_token
        self._client_token = client_token
        self._base_url = base_url.rstrip("/")
        self._external_property_id = external_property_id
        self._client_name = client_name
        self._timeout = timeout
        self._transport = transport

    def _post(
        self,
        client: httpx.Client,
        path: str,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ClientToken": self._client_token,
            "AccessToken": self._access_token,
            "Client": self._client_name,
        }
        if extra:
            payload.update(extra)
        url = f"{self._base_url}{path}"
        try:
            resp = client.post(url, json=payload)
        except httpx.HTTPError as exc:
            raise PmsUnreachable(
                f"could not reach Mews API ({type(exc).__name__})",
                status_code=502,
                provider="Mews",
            ) from exc

        if resp.status_code in (401, 403):
            raise PmsAuthError(
                _extract_error_message(resp, self._access_token, self._client_token),
                status_code=resp.status_code,
                provider="Mews",
            )
        if resp.status_code >= 400:
            raise PmsError(
                _extract_error_message(resp, self._access_token, self._client_token),
                status_code=resp.status_code,
                provider="Mews",
            )
        try:
            body = resp.json()
        except ValueError as exc:
            raise PmsError(
                f"invalid JSON response from Mews ({path})",
                status_code=resp.status_code,
                provider="Mews",
            ) from exc
        if not isinstance(body, dict):
            raise PmsError(
                f"unexpected non-object JSON response from Mews ({path})",
                status_code=resp.status_code,
                provider="Mews",
            )
        return body

    def verify(self) -> PmsPropertyInfo:
        """Verify credentials via `POST /api/connector/v1/configuration/get`."""
        with httpx.Client(timeout=self._timeout, transport=self._transport) as client:
            data = self._post(client, "/api/connector/v1/configuration/get")

        enterprise = data.get("Enterprise")
        if not isinstance(enterprise, dict):
            raise PmsError(
                "Mews configuration response missing Enterprise object",
                provider="Mews",
            )
        ent_id = str(enterprise.get("Id") or "").strip()
        if not ent_id:
            raise PmsError(
                "Mews configuration response missing Enterprise.Id",
                provider="Mews",
            )
        name = str(enterprise.get("Name") or ent_id).strip()
        currency = enterprise.get("DefaultCurrencyCode")
        tz = enterprise.get("TimeZoneIdentifier")
        return PmsPropertyInfo(
            external_property_id=ent_id,
            name=name,
            currency=str(currency).strip().upper() if currency else None,
            timezone=str(tz).strip() if tz else None,
        )

    def fetch_night_audit(
        self, property_id: str, business_date: date
    ) -> PmsSyncPayload:
        """Pull daily revenue, taxes, settlements, and room KPIs from Mews."""
        day_iso = business_date.isoformat()
        next_iso = (business_date + timedelta(days=1)).isoformat()
        window = {
            "StartUtc": f"{day_iso}T00:00:00Z",
            "EndUtc": f"{next_iso}T00:00:00Z",
        }
        enterprise_filter: dict[str, Any] = (
            {"EnterpriseIds": [self._external_property_id]}
            if self._external_property_id
            else {}
        )

        with httpx.Client(timeout=self._timeout, transport=self._transport) as client:
            cats_resp = self._post(
                client,
                "/api/connector/v1/accountingCategories/getAll",
                {**enterprise_filter},
            )
            items_resp = self._post(
                client,
                "/api/connector/v1/orderItems/getAll",
                {"ConsumedUtc": window, **enterprise_filter},
            )
            payments_resp = self._post(
                client,
                "/api/connector/v1/payments/getAll",
                {"ChargedUtc": window, **enterprise_filter},
            )
            resources_resp = self._post(
                client,
                "/api/connector/v1/resources/getAll",
                {**enterprise_filter},
            )
            reservations_resp = self._post(
                client,
                "/api/connector/v1/reservations/getAll",
                {"CollidingUtc": window, **enterprise_filter},
            )

        categories: dict[str, dict[str, str]] = {}
        raw_cats = cats_resp.get("AccountingCategories") or []
        if isinstance(raw_cats, list):
            for cat in raw_cats:
                if isinstance(cat, dict) and cat.get("Id"):
                    categories[str(cat["Id"])] = {
                        "name": str(cat.get("Name") or ""),
                        "classification": str(cat.get("Classification") or ""),
                        "code": str(cat.get("Code") or ""),
                    }

        totals: dict[str, Decimal] = {code: _ZERO for code in _CANONICAL_CODE_ORDER}

        raw_items = items_resp.get("OrderItems") or []
        if isinstance(raw_items, list):
            for item in raw_items:
                if not isinstance(item, dict):
                    continue
                if str(item.get("AccountingState") or "").lower() == "canceled":
                    continue
                amount_obj = item.get("Amount")
                if not isinstance(amount_obj, dict):
                    continue
                tax_values = amount_obj.get("TaxValues") or []
                item_tax_total = _ZERO
                if isinstance(tax_values, list):
                    for tax_entry in tax_values:
                        if not isinstance(tax_entry, dict):
                            continue
                        tax_amt = _to_decimal(tax_entry.get("Value"))
                        if tax_amt != _ZERO:
                            tax_code = _classify_tax_code(tax_entry)
                            totals[tax_code] += tax_amt
                            item_tax_total += tax_amt
                if "NetValue" in amount_obj and amount_obj["NetValue"] is not None:
                    net_amt = _to_decimal(amount_obj.get("NetValue"))
                else:
                    net_amt = _to_decimal(amount_obj.get("GrossValue")) - item_tax_total
                if net_amt != _ZERO:
                    rev_code = _classify_revenue_code(item, categories)
                    totals[rev_code] += net_amt

        raw_payments = payments_resp.get("Payments") or []
        if isinstance(raw_payments, list):
            for payment in raw_payments:
                if not isinstance(payment, dict):
                    continue
                state = str(payment.get("State") or "Charged").lower()
                if state in ("canceled", "failed", "pending"):
                    continue
                amount_obj = payment.get("Amount")
                if not isinstance(amount_obj, dict):
                    continue
                gross = _to_decimal(
                    amount_obj.get("GrossValue")
                    if amount_obj.get("GrossValue") is not None
                    else amount_obj.get("Value")
                )
                if gross != _ZERO:
                    pay_code = _classify_payment_code(payment)
                    # Sign convention: settlements are NEGATIVE so gl_posting Debits
                    # Cash / Credit Card / AR Clearing and Credits Revenue & Taxes.
                    totals[pay_code] -= gross

        # Resources (rooms) & OOO
        total_rooms = 0
        ooo_rooms = 0
        raw_resources = resources_resp.get("Resources") or []
        if isinstance(raw_resources, list):
            for res in raw_resources:
                if not isinstance(res, dict):
                    continue
                if not res.get("IsActive", True):
                    continue
                state = str(res.get("State") or "").lower()
                total_rooms += 1
                if state in ("outoforder", "outofservice"):
                    ooo_rooms += 1
        rooms_available = max(total_rooms - ooo_rooms, 0)

        # Reservations KPIs
        rooms_occupied = 0
        arrivals = 0
        departures = 0
        no_shows = 0
        in_house_persons = 0
        raw_resvs = reservations_resp.get("Reservations") or []
        if isinstance(raw_resvs, list):
            for resv in raw_resvs:
                if not isinstance(resv, dict):
                    continue
                state = str(resv.get("State") or "").lower()
                start_str = str(resv.get("StartUtc") or "")[:10]
                end_str = str(resv.get("EndUtc") or "")[:10]
                if state == "noshow":
                    no_shows += 1
                    continue
                if state == "canceled":
                    continue
                if start_str == day_iso:
                    arrivals += 1
                if end_str == day_iso:
                    departures += 1
                if start_str <= day_iso < end_str or state == "started":
                    rooms_occupied += 1
                    adults = int(resv.get("AdultCount") or 1)
                    children = int(resv.get("ChildCount") or 0)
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

        # Canonical, deterministic, secret-free snapshot for SHA-256 idempotency.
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
        )
