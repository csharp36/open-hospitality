"""Deterministic Apaleo Headless PMS API & OAuth2 mock transport for tests & dev (Phase 2A)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from urllib.parse import parse_qs

import httpx


@dataclass
class ApaleoMockState:
    """In-memory state for `ApaleoMockTransport` supporting OAuth2 rotation."""

    valid_access_tokens: set[str] = field(
        default_factory=lambda: {"apaleo-access-token-1"}
    )
    valid_refresh_tokens: set[str] = field(
        default_factory=lambda: {"apaleo-refresh-token-1"}
    )
    valid_auth_codes: set[str] = field(default_factory=lambda: {"apaleo-auth-code-1"})
    external_property_id: str = "MUC1"
    property_name: str = "Alpenblick Hotel München"
    currency: str = "EUR"
    timezone: str = "Europe/Berlin"
    rotation_count: int = 0
    requests_seen: list[str] = field(default_factory=list)


class ApaleoMockTransport(httpx.BaseTransport):
    """Deterministic `httpx.BaseTransport` emulating Apaleo Identity + Inventory/Finance/Booking."""

    def __init__(self, state: ApaleoMockState | None = None) -> None:
        self.state = state or ApaleoMockState()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.state.requests_seen.append(path)

        # OAuth2 token endpoint (authorization_code & refresh_token with rotation)
        if path.endswith("/connect/token"):
            form = {
                k: v[0]
                for k, v in parse_qs(request.content.decode("utf-8")).items()
                if v
            }
            grant_type = form.get("grant_type")
            if grant_type == "authorization_code":
                code = form.get("code", "")
                if code not in self.state.valid_auth_codes:
                    return httpx.Response(
                        400,
                        json={
                            "error": "invalid_grant",
                            "error_description": "Invalid Apaleo authorization code",
                        },
                    )
                self.state.valid_auth_codes.discard(code)
                self.state.rotation_count += 1
                new_access = f"apaleo-oauth-access-{self.state.rotation_count}"
                new_refresh = f"apaleo-oauth-refresh-{self.state.rotation_count}"
                self.state.valid_access_tokens.add(new_access)
                self.state.valid_refresh_tokens.add(new_refresh)
                return httpx.Response(
                    200,
                    json={
                        "access_token": new_access,
                        "refresh_token": new_refresh,
                        "token_type": "Bearer",
                        "expires_in": 3600,
                    },
                )
            if grant_type == "refresh_token":
                rt = form.get("refresh_token", "")
                if rt not in self.state.valid_refresh_tokens:
                    return httpx.Response(
                        401,
                        json={
                            "error": "invalid_grant",
                            "error_description": "Expired or revoked refresh token",
                        },
                    )
                self.state.valid_refresh_tokens.discard(rt)
                self.state.rotation_count += 1
                new_access = f"apaleo-rotated-access-{self.state.rotation_count}"
                new_refresh = f"apaleo-rotated-refresh-{self.state.rotation_count}"
                self.state.valid_access_tokens.add(new_access)
                self.state.valid_refresh_tokens.add(new_refresh)
                return httpx.Response(
                    200,
                    json={
                        "access_token": new_access,
                        "refresh_token": new_refresh,
                        "token_type": "Bearer",
                        "expires_in": 3600,
                    },
                )
            return httpx.Response(400, json={"error": "unsupported_grant_type"})

        # Bearer authentication check
        auth_header = request.headers.get("Authorization", "")
        token = (
            auth_header.removeprefix("Bearer ").strip()
            if auth_header.startswith("Bearer ")
            else ""
        )
        if token not in self.state.valid_access_tokens:
            return httpx.Response(
                401,
                json={"title": "Unauthorized", "messages": ["Invalid or expired Bearer token"]},
            )

        prop_payload = {
            "id": self.state.external_property_id,
            "code": self.state.external_property_id,
            "name": self.state.property_name,
            "currencyCode": self.state.currency,
            "timeZone": self.state.timezone,
        }

        if path.endswith("/inventory/v1/properties"):
            return httpx.Response(200, json={"properties": [prop_payload], "count": 1})

        if f"/inventory/v1/properties/{self.state.external_property_id}" in path:
            return httpx.Response(200, json=prop_payload)

        if "/inventory/v1/properties/" in path:
            return httpx.Response(
                404,
                json={"title": "Not Found", "messages": ["Property not found"]},
            )

        if path.endswith("/inventory/v1/units"):
            units = [
                {
                    "id": f"u-{i:03d}",
                    "name": f"{100 + i}",
                    "status": {"condition": "Clean"},
                }
                for i in range(1, 51)
            ]
            return httpx.Response(200, json={"units": units, "count": len(units)})

        if path.endswith("/finance/v1/accounts/aggregate-daily"):
            # Revenues + Taxes = 9600 + 1400 + 300 + 200 + 480 + 1020 = 13000.00 EUR
            # Settlements = 10100 + 850 + 1150 + 900 = 13000.00 EUR (exact zero clearing delta!)
            return httpx.Response(
                200,
                json={
                    "aggregates": [
                        {
                            "account": {
                                "number": "4000",
                                "name": "Accommodation Room Revenue",
                                "type": "Revenues",
                            },
                            "creditedAmount": {"amount": "9600.00", "currency": "EUR"},
                            "debitedAmount": {"amount": "0.00", "currency": "EUR"},
                        },
                        {
                            "account": {
                                "number": "4100",
                                "name": "Restaurant & Breakfast F&B Revenue",
                                "type": "Revenues",
                            },
                            "creditedAmount": {"amount": "1400.00", "currency": "EUR"},
                            "debitedAmount": {"amount": "0.00", "currency": "EUR"},
                        },
                        {
                            "account": {
                                "number": "4200",
                                "name": "Tiefgarage Parking Revenue",
                                "type": "Revenues",
                            },
                            "creditedAmount": {"amount": "300.00", "currency": "EUR"},
                            "debitedAmount": {"amount": "0.00", "currency": "EUR"},
                        },
                        {
                            "account": {
                                "number": "4300",
                                "name": "Spa & Ancillary Services",
                                "type": "Revenues",
                            },
                            "creditedAmount": {"amount": "200.00", "currency": "EUR"},
                            "debitedAmount": {"amount": "0.00", "currency": "EUR"},
                        },
                        {
                            "account": {
                                "number": "2110",
                                "name": "City Tax / Kurtaxe",
                                "type": "Liabilities",
                            },
                            "creditedAmount": {"amount": "480.00", "currency": "EUR"},
                            "debitedAmount": {"amount": "0.00", "currency": "EUR"},
                        },
                        {
                            "account": {
                                "number": "2100",
                                "name": "MwSt / VAT 7% & 19%",
                                "type": "Liabilities",
                            },
                            "creditedAmount": {"amount": "1020.00", "currency": "EUR"},
                            "debitedAmount": {"amount": "0.00", "currency": "EUR"},
                        },
                        {
                            "account": {
                                "number": "1100",
                                "name": "Credit Card / Girocard Payments",
                                "type": "Payments",
                            },
                            "creditedAmount": {"amount": "0.00", "currency": "EUR"},
                            "debitedAmount": {"amount": "10100.00", "currency": "EUR"},
                        },
                        {
                            "account": {
                                "number": "1000",
                                "name": "Cash / Bargeld Payments",
                                "type": "Payments",
                            },
                            "creditedAmount": {"amount": "0.00", "currency": "EUR"},
                            "debitedAmount": {"amount": "850.00", "currency": "EUR"},
                        },
                        {
                            "account": {
                                "number": "1010",
                                "name": "SEPA Bank Transfer Payments",
                                "type": "Payments",
                            },
                            "creditedAmount": {"amount": "0.00", "currency": "EUR"},
                            "debitedAmount": {"amount": "1150.00", "currency": "EUR"},
                        },
                        {
                            "account": {
                                "number": "1200",
                                "name": "Direct Bill Corporate Receivable",
                                "type": "Receivables",
                            },
                            "creditedAmount": {"amount": "0.00", "currency": "EUR"},
                            "debitedAmount": {"amount": "900.00", "currency": "EUR"},
                        },
                        {
                            "account": {
                                "number": "1999",
                                "name": "Guest Ledger Control",
                                "type": "GuestLedger",
                            },
                            "creditedAmount": {"amount": "13000.00", "currency": "EUR"},
                            "debitedAmount": {"amount": "13000.00", "currency": "EUR"},
                        },
                    ]
                },
            )

        if path.endswith("/booking/v1/reservations"):
            day_str = request.url.params.get("from", "2026-08-15")
            bdate = date.fromisoformat(day_str[:10])
            prev_day = (bdate - timedelta(days=1)).isoformat()
            next_day = (bdate + timedelta(days=1)).isoformat()

            reservations: list[dict[str, object]] = []
            # 12 arrivals staying through next_day (2 adults each = 24 guests)
            for i in range(12):
                reservations.append(
                    {
                        "id": f"res-arr-{i}",
                        "status": "InHouse",
                        "arrival": day_str,
                        "departure": next_day,
                        "adults": 2,
                    }
                )
            # 28 stayovers (prev_day -> next_day, 1 adult each = 28 guests -> 40 total occupied)
            for i in range(28):
                reservations.append(
                    {
                        "id": f"res-stay-{i}",
                        "status": "InHouse",
                        "arrival": prev_day,
                        "departure": next_day,
                        "adults": 1,
                    }
                )
            # 10 departures (checked out on bdate, not staying tonight)
            for i in range(10):
                reservations.append(
                    {
                        "id": f"res-dep-{i}",
                        "status": "CheckedOut",
                        "arrival": prev_day,
                        "departure": day_str,
                        "adults": 1,
                    }
                )
            # 1 no-show
            reservations.append(
                {
                    "id": "res-ns-1",
                    "status": "NoShow",
                    "arrival": day_str,
                    "departure": next_day,
                    "adults": 1,
                }
            )
            return httpx.Response(200, json={"reservations": reservations, "count": len(reservations)})

        return httpx.Response(
            404,
            json={"title": "Not Found", "messages": [f"Unknown Apaleo mock path: {path}"]},
        )
