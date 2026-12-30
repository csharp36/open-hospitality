"""Pure locale- and currency-aware money formatting utilities (Phase 0A).

Zero external dependencies, zero I/O, deterministic Decimal rounding (`ROUND_HALF_UP`).
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP

CURRENCY_SYMBOLS: dict[str, str] = {
    "USD": "$",
    "CAD": "CA$",
    "GBP": "£",
    "EUR": "€",
    "AUD": "A$",
    "NZD": "NZ$",
    "CHF": "CHF ",
    "INR": "₹",
    "AED": "AED ",
}

_HEADER_UNITS: dict[str, str] = {
    "USD": "$",
    "GBP": "£",
    "EUR": "€",
}

_ZERO = Decimal("0")


def currency_symbol(currency: str = "USD") -> str:
    """Return the display symbol (or spaced ISO prefix) for an ISO-4217 currency code."""
    code = (currency or "USD").strip().upper()
    return CURRENCY_SYMBOLS.get(code, f"{code} ")


def currency_header_unit(currency: str = "USD") -> str:
    """Return a concise unit label for report table headers (`Amount ($)`, `Amount (£)`, `Amount (CAD)`)."""
    code = (currency or "USD").strip().upper()
    return _HEADER_UNITS.get(code, code)


def _group_thousands_3(int_part: str, sep: str) -> str:
    if len(int_part) <= 3:
        return int_part
    chunks: list[str] = []
    i = len(int_part)
    while i > 0:
        start = max(0, i - 3)
        chunks.append(int_part[start:i])
        i = start
    return sep.join(reversed(chunks))


def _group_thousands_indian(int_part: str, sep: str = ",") -> str:
    """Indian lakh/crore grouping: last 3 digits, then groups of 2 (`12,34,567`)."""
    if len(int_part) <= 3:
        return int_part
    tail = int_part[-3:]
    head = int_part[:-3]
    chunks: list[str] = []
    i = len(head)
    while i > 0:
        start = max(0, i - 2)
        chunks.append(head[start:i])
        i = start
    return f"{sep.join(reversed(chunks))}{sep}{tail}"


def fmt_money(
    value: Decimal | int | float | str,
    *,
    currency: str = "USD",
    locale: str = "en-US",
    decimals: int = 2,
) -> str:
    """Format a monetary amount cleanly for `(currency, locale)` with exact Decimal rounding."""
    dec = value if isinstance(value, Decimal) else Decimal(str(value))
    dp = max(0, decimals)
    quant = Decimal("1") if dp == 0 else Decimal("1").scaleb(-dp)
    rounded = dec.quantize(quant, rounding=ROUND_HALF_UP)
    negative = rounded < _ZERO
    mag = abs(rounded)

    fixed = f"{mag:.{dp}f}"
    if "." in fixed:
        int_part, frac_part = fixed.split(".", 1)
    else:
        int_part, frac_part = fixed, ""

    code = (currency or "USD").strip().upper()
    sym = currency_symbol(code)
    loc = (locale or "en-US").strip().replace("_", "-").lower()
    sign = "-" if negative else ""

    # 1. Switzerland (de-CH / fr-CH / it-CH): apostrophe thousands, dot decimal, prefix symbol
    if loc.endswith("-ch"):
        grouped = _group_thousands_3(int_part, "'")
        num = f"{grouped}.{frac_part}" if frac_part else grouped
        return f"{sign}{sym}{num}"

    # 2. French Canada (fr-CA): space thousands, comma decimal, trailing $ (or currency symbol)
    if loc == "fr-ca":
        grouped = _group_thousands_3(int_part, " ")
        num = f"{grouped},{frac_part}" if frac_part else grouped
        trail = "$" if code in ("CAD", "USD") else sym.strip()
        return f"{sign}{num} {trail}"

    # 3. Continental Europe (de-DE / de-AT / fr-FR / es-ES / it-IT): trailing symbol, comma decimal
    if loc.startswith(("de-", "fr-", "es-", "it-")):
        t_sep = " " if loc.startswith("fr-") else "."
        grouped = _group_thousands_3(int_part, t_sep)
        num = f"{grouped},{frac_part}" if frac_part else grouped
        return f"{sign}{num} {sym.strip()}"

    # 4. Indian English (en-IN / *-IN): lakh/crore grouping, dot decimal, prefix symbol
    if loc == "en-in" or loc.endswith("-in"):
        grouped = _group_thousands_indian(int_part, ",")
        num = f"{grouped}.{frac_part}" if frac_part else grouped
        return f"{sign}{sym}{num}"

    # 5. Default (en-US, en-GB, en-CA, en-AU, en-NZ, en-IE, en-AE, ...): comma thousands, dot decimal, prefix symbol
    grouped = _group_thousands_3(int_part, ",")
    num = f"{grouped}.{frac_part}" if frac_part else grouped
    return f"{sign}{sym}{num}"


fmt_currency = fmt_money
