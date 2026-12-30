"""Deterministic Mews Connector API mock transport for tests & dev/demo (Phase 1C)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import httpx


@dataclass
class MewsMockState:
    """In-memory state for `MewsMockTransport`."""

    valid_access_token: str = "mews-valid-access-token"
    valid_client_token: str = "mews-valid-client-token"
    enterprise_id: str = "ent-mews-london-01"
    enterprise_name: str = "Thames Boutique Hotel"
    currency: str = "GBP"
    timezone: str = "Europe/London"
    requests_seen: list[str] = field(default_factory=list)


class MewsMockTransport(httpx.BaseTransport):
    """Deterministic `httpx.MockTransport`-compatible Mews Connector API mock."""

    def __init__(self, state: MewsMockState | None = None) -> None:
        self.state = state or MewsMockState()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.state.requests_seen.append(path)

        try:
            body: dict[str, Any] = json.loads(request.content.decode("utf-8"))
        except ValueError:
            return httpx.Response(400, json={"Message": "Invalid JSON request body"})

        access_token = str(body.get("AccessToken") or "")
        client_token = str(body.get("ClientToken") or "")
        if (
            access_token != self.state.valid_access_token
            or (self.state.valid_client_token and client_token != self.state.valid_client_token)
        ):
            return httpx.Response(
                401,
                json={"Message": "Invalid AccessToken or ClientToken"},
            )

        if path.endswith("/configuration/get"):
            return httpx.Response(
                200,
                json={
                    "Enterprise": {
                        "Id": self.state.enterprise_id,
                        "Name": self.state.enterprise_name,
                        "DefaultCurrencyCode": self.state.currency,
                        "TimeZoneIdentifier": self.state.timezone,
                    }
                },
            )

        if path.endswith("/accountingCategories/getAll"):
            return httpx.Response(
                200,
                json={
                    "AccountingCategories": [
                        {
                            "Id": "cat-rooms",
                            "Name": "Accommodation",
                            "Classification": "Accommodation",
                            "Code": "ROOM",
                        },
                        {
                            "Id": "cat-fb",
                            "Name": "Restaurant & Breakfast",
                            "Classification": "FoodAndBeverage",
                            "Code": "FB",
                        },
                        {
                            "Id": "cat-parking",
                            "Name": "Garage Parking",
                            "Classification": "Other",
                            "Code": "PARK",
                        },
                        {
                            "Id": "cat-other",
                            "Name": "Spa & Retail",
                            "Classification": "Other",
                            "Code": "MISC",
                        },
                    ]
                },
            )

        if path.endswith("/orderItems/getAll"):
            return httpx.Response(
                200,
                json={
                    "OrderItems": [
                        {
                            "Id": "oi-1",
                            "Type": "SpaceOrder",
                            "AccountingState": "Closed",
                            "AccountingCategoryId": "cat-rooms",
                            "Name": "Deluxe King Nightly Rate",
                            "Amount": {
                                "NetValue": "12000.00",
                                "GrossValue": "13800.00",
                                "TaxValues": [
                                    {"Code": "OCC_TAX", "Name": "City Occupancy Tax", "Value": "600.00"},
                                    {"Code": "VAT_10", "Name": "Sales VAT", "Value": "1200.00"},
                                ],
                            },
                        },
                        {
                            "Id": "oi-2",
                            "Type": "ProductOrder",
                            "AccountingState": "Closed",
                            "AccountingCategoryId": "cat-fb",
                            "Name": "Breakfast & Lounge",
                            "Amount": {
                                "NetValue": "1850.00",
                                "GrossValue": "2035.00",
                                "TaxValues": [
                                    {"Code": "VAT_10", "Name": "Sales VAT", "Value": "185.00"},
                                ],
                            },
                        },
                        {
                            "Id": "oi-3",
                            "Type": "ProductOrder",
                            "AccountingState": "Closed",
                            "AccountingCategoryId": "cat-parking",
                            "Name": "Overnight Parking",
                            "Amount": {
                                "NetValue": "350.00",
                                "GrossValue": "350.00",
                                "TaxValues": [],
                            },
                        },
                        {
                            "Id": "oi-4",
                            "Type": "ServiceOrder",
                            "AccountingState": "Closed",
                            "AccountingCategoryId": "cat-other",
                            "Name": "Late Checkout & Spa",
                            "Amount": {
                                "NetValue": "400.00",
                                "GrossValue": "440.00",
                                "TaxValues": [
                                    {"Code": "VAT_10", "Name": "Sales VAT", "Value": "40.00"},
                                ],
                            },
                        },
                    ]
                },
            )

        if path.endswith("/payments/getAll"):
            # Total Revenue + Tax = 12000 + 1850 + 350 + 400 + 600 + 1425 = 16625.00
            # Payments sum to 16000.00 -> 625.00 balances cleanly to guest_ledger_clearing.
            return httpx.Response(
                200,
                json={
                    "Payments": [
                        {
                            "Id": "pay-1",
                            "Discriminator": "CreditCardPayment",
                            "State": "Charged",
                            "Amount": {"GrossValue": "12500.00"},
                        },
                        {
                            "Id": "pay-2",
                            "Discriminator": "CashPayment",
                            "State": "Charged",
                            "Amount": {"GrossValue": "900.00"},
                        },
                        {
                            "Id": "pay-3",
                            "Discriminator": "WireTransferPayment",
                            "State": "Charged",
                            "Amount": {"GrossValue": "1100.00"},
                        },
                        {
                            "Id": "pay-4",
                            "Discriminator": "InvoicePayment",
                            "State": "Charged",
                            "Amount": {"GrossValue": "1500.00"},
                        },
                    ]
                },
            )

        if path.endswith("/resources/getAll"):
            # 100 total rooms, 2 OutOfOrder => 98 available
            resources = [
                {"Id": f"room-{i}", "IsActive": True, "State": "OutOfOrder" if i <= 2 else "Inspected"}
                for i in range(1, 101)
            ]
            return httpx.Response(200, json={"Resources": resources})

        if path.endswith("/reservations/getAll"):
            window = body.get("CollidingUtc") or {}
            day_iso = str(window.get("StartUtc") or "2026-08-15T00:00:00Z")[:10]
            next_iso = str(window.get("EndUtc") or "2026-08-16T00:00:00Z")[:10]
            reservations: list[dict[str, Any]] = []
            # 75 occupied rooms (20 arrivals today, 55 stayovers), 18 departures, 2 no-shows
            for i in range(1, 76):
                reservations.append(
                    {
                        "Id": f"res-{i}",
                        "State": "Started",
                        "StartUtc": f"{day_iso}T15:00:00Z" if i <= 20 else "2026-08-10T15:00:00Z",
                        "EndUtc": f"{next_iso}T11:00:00Z",
                        "AdultCount": 2 if i <= 40 else 1,
                        "ChildCount": 0,
                    }
                )
            for i in range(1, 19):
                reservations.append(
                    {
                        "Id": f"dep-{i}",
                        "State": "Processed",
                        "StartUtc": "2026-08-10T15:00:00Z",
                        "EndUtc": f"{day_iso}T11:00:00Z",
                        "AdultCount": 1,
                        "ChildCount": 0,
                    }
                )
            for i in range(1, 3):
                reservations.append(
                    {
                        "Id": f"ns-{i}",
                        "State": "NoShow",
                        "StartUtc": f"{day_iso}T15:00:00Z",
                        "EndUtc": f"{next_iso}T11:00:00Z",
                        "AdultCount": 1,
                        "ChildCount": 0,
                    }
                )
            return httpx.Response(200, json={"Reservations": reservations})

        return httpx.Response(404, json={"Message": f"Unknown Mews mock path: {path}"})
