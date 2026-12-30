"""Deterministic Cloudbeds REST API & OAuth2 mock transport for tests & dev/demo (Phase 1C)."""

from __future__ import annotations

from dataclasses import dataclass, field
from urllib.parse import parse_qs

import httpx


@dataclass
class CloudbedsMockState:
    """In-memory state for `CloudbedsMockTransport` supporting OAuth2 rotation."""

    valid_access_tokens: set[str] = field(
        default_factory=lambda: {"cb-access-token-1"}
    )
    valid_refresh_tokens: set[str] = field(
        default_factory=lambda: {"cb-refresh-token-1"}
    )
    valid_auth_codes: set[str] = field(default_factory=lambda: {"cb-auth-code-1"})
    external_property_id: str = "cb-prop-4412"
    property_name: str = "Harbour View Boutique Inn"
    currency: str = "CAD"
    timezone: str = "America/Toronto"
    rotation_count: int = 0
    requests_seen: list[str] = field(default_factory=list)


class CloudbedsMockTransport(httpx.BaseTransport):
    """Deterministic `httpx.BaseTransport` emulating Cloudbeds OAuth2 + REST API v1.2."""

    def __init__(self, state: CloudbedsMockState | None = None) -> None:
        self.state = state or CloudbedsMockState()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.state.requests_seen.append(path)

        # OAuth2 token endpoint (authorization_code & refresh_token with rotation)
        if path.endswith("/access_token"):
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
                            "error_description": "Invalid authorization code",
                        },
                    )
                self.state.valid_auth_codes.discard(code)
                self.state.rotation_count += 1
                new_access = f"cb-oauth-access-{self.state.rotation_count}"
                new_refresh = f"cb-oauth-refresh-{self.state.rotation_count}"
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
                new_access = f"cb-rotated-access-{self.state.rotation_count}"
                new_refresh = f"cb-rotated-refresh-{self.state.rotation_count}"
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

        # Authenticated REST API endpoints
        auth_header = request.headers.get("Authorization", "")
        token = auth_header.removeprefix("Bearer ").strip() if auth_header.startswith("Bearer ") else ""
        if token not in self.state.valid_access_tokens:
            return httpx.Response(
                401,
                json={"success": False, "message": "Invalid or expired access token"},
            )

        if path.endswith("/getHotelDetails"):
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {
                        "propertyID": self.state.external_property_id,
                        "propertyName": self.state.property_name,
                        "propertyCurrency": {"currencyCode": self.state.currency},
                        "propertyTimezone": self.state.timezone,
                    },
                },
            )

        if path.endswith("/getTransactions"):
            # Revenue + Tax = 8400 + 1150 + 250 + 300 + 420 + 985 = 11505.00
            # Payments = 9200 + 605 + 800 + 900 = 11505.00 (exact zero clearing delta!)
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": [
                        {
                            "transactionID": "tx-1",
                            "transactionType": "debit",
                            "transactionCategory": "Room Revenue",
                            "transactionCode": "ROOM",
                            "description": "Room Charge",
                            "amount": "8400.00",
                            "isDeleted": False,
                        },
                        {
                            "transactionID": "tx-2",
                            "transactionType": "debit",
                            "transactionCategory": "Food & Beverage",
                            "transactionCode": "FB",
                            "description": "Restaurant Dinner",
                            "amount": "1150.00",
                            "isDeleted": False,
                        },
                        {
                            "transactionID": "tx-3",
                            "transactionType": "debit",
                            "transactionCategory": "Parking",
                            "transactionCode": "PARK",
                            "description": "Parking Fee",
                            "amount": "250.00",
                            "isDeleted": False,
                        },
                        {
                            "transactionID": "tx-4",
                            "transactionType": "debit",
                            "transactionCategory": "Other",
                            "transactionCode": "MISC",
                            "description": "Boutique Sundries",
                            "amount": "300.00",
                            "isDeleted": False,
                        },
                        {
                            "transactionID": "tx-5",
                            "transactionType": "debit",
                            "transactionCategory": "Taxes",
                            "transactionCode": "OCC_TAX",
                            "description": "Municipal Occupancy Tax",
                            "amount": "420.00",
                            "isDeleted": False,
                        },
                        {
                            "transactionID": "tx-6",
                            "transactionType": "debit",
                            "transactionCategory": "Taxes",
                            "transactionCode": "HST",
                            "description": "Sales Tax / VAT",
                            "amount": "985.00",
                            "isDeleted": False,
                        },
                        {
                            "transactionID": "tx-7",
                            "transactionType": "credit",
                            "transactionCategory": "Payment",
                            "transactionCode": "CC_VISA",
                            "description": "Visa Credit Card Payment",
                            "amount": "9200.00",
                            "isDeleted": False,
                        },
                        {
                            "transactionID": "tx-8",
                            "transactionType": "credit",
                            "transactionCategory": "Payment",
                            "transactionCode": "CASH",
                            "description": "Cash Payment",
                            "amount": "605.00",
                            "isDeleted": False,
                        },
                        {
                            "transactionID": "tx-9",
                            "transactionType": "credit",
                            "transactionCategory": "Payment",
                            "transactionCode": "WIRE",
                            "description": "Bank Transfer Payment",
                            "amount": "800.00",
                            "isDeleted": False,
                        },
                        {
                            "transactionID": "tx-10",
                            "transactionType": "credit",
                            "transactionCategory": "Payment",
                            "transactionCode": "DIRECT_BILL",
                            "description": "Direct Bill Corporate Invoice",
                            "amount": "900.00",
                            "isDeleted": False,
                        },
                    ],
                },
            )

        if path.endswith("/getDashboard"):
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {
                        "totalRooms": 60,
                        "roomsAvailable": 60,
                        "roomsOccupied": 48,
                        "percentageOccupied": 80.0,
                        "arrivals": 14,
                        "departures": 11,
                        "noShows": 1,
                        "inHouseGuests": 76,
                    },
                },
            )

        return httpx.Response(
            404,
            json={"success": False, "message": f"Unknown Cloudbeds mock path: {path}"},
        )
