import re
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

# Order multi-char currency prefixes/codes BEFORE single-char symbols so stripping
# "CA$" does not leave a stray "CA" behind.
_CURRENCY_MARKERS: tuple[str, ...] = (
    "CA$",
    "NZ$",
    "US$",
    "A$",
    "CHF",
    "AED",
    "USD",
    "CAD",
    "GBP",
    "EUR",
    "AUD",
    "NZD",
    "INR",
    "$",
    "£",
    "€",
    "₹",
)

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_DATE_FORMATS: dict[str, tuple[str, ...]] = {
    "MDY": ("%m/%d/%Y", "%m/%d/%y", "%m-%d-%Y", "%m-%d-%y", "%m.%d.%Y", "%m.%d.%y"),
    "DMY": ("%d/%m/%Y", "%d/%m/%y", "%d.%m.%Y", "%d.%m.%y", "%d-%m-%Y", "%d-%m-%y"),
    "YMD": ("%Y/%m/%d", "%Y.%m.%d", "%Y-%m-%d", "%y/%m/%d", "%y.%m.%d", "%y-%m-%d"),
}


def parse_amount(
    text: str,
    *,
    decimal_sep: str = ".",
    thousands_sep: str = ",",
) -> Decimal:
    cleaned = text.replace("\u00a0", " ").replace("\u202f", " ").strip()
    for marker in _CURRENCY_MARKERS:
        if marker in cleaned:
            cleaned = cleaned.replace(marker, "")
    if thousands_sep in ("'", "’"):
        cleaned = cleaned.replace("'", "").replace("’", "")
    elif thousands_sep and thousands_sep != " ":
        cleaned = cleaned.replace(thousands_sep, "")
    cleaned = cleaned.replace(" ", "").replace("\t", "")
    if decimal_sep != ".":
        cleaned = cleaned.replace(decimal_sep, ".")
    if cleaned in ("", "-"):
        return Decimal("0.00")
    return Decimal(cleaned)


def parse_opera_date(text: str) -> date:
    return datetime.strptime(text.strip(), "%m-%d-%y").date()


def parse_autoclerk_date(text: str) -> date:
    return datetime.strptime(text.strip(), "%m/%d/%Y").date()


def parse_localized_date(
    text: str,
    *,
    date_order: Literal["MDY", "DMY", "YMD"] = "MDY",
) -> date:
    """Parse an ISO `YYYY-MM-DD` date or a `/`, `.`, or `-` separated date in `date_order`."""
    cleaned = text.strip()
    if _ISO_DATE_RE.match(cleaned):
        return date.fromisoformat(cleaned)
    formats = _DATE_FORMATS.get(date_order)
    if formats is None:
        raise ValueError(f"unsupported date_order: {date_order!r}")
    for fmt in formats:
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"unparseable date {text!r} for date_order={date_order!r}")


# Accepts EITHER a paren-wrapped positive magnitude ``(nnn.nn)`` (an accounting
# negative) OR a bare signed amount ``-?nnn.nn``. Anything else — an unbalanced paren,
# a minus INSIDE the parens ``(-nnn.nn)``, a missing 2-dp fraction — fails the match and
# is rejected, so a malformed token can never be coerced into a wrong-signed number.
_PAREN_AMOUNT_RE = re.compile(r"^\((\d[\d,]*\.\d{2})\)$|^(-?[\d,]+\.\d{2})$")


def parse_paren_amount(
    text: str,
    *,
    decimal_sep: str = ".",
    thousands_sep: str = ",",
) -> Decimal:
    if decimal_sep == "." and thousands_sep == ",":
        m = _PAREN_AMOUNT_RE.match(text.strip())
        if m is None:
            raise ValueError(f"unparseable paren amount: {text!r}")
        if m.group(1) is not None:  # (nnn.nn) -> a negative
            return -Decimal(m.group(1).replace(",", ""))
        return Decimal(m.group(2).replace(",", ""))

    normalized = text.replace("\u00a0", " ").replace("\u202f", " ").strip()
    d_pat = re.escape(decimal_sep)
    if thousands_sep in ("'", "’"):
        t_pat = "'’"
    elif thousands_sep == " ":
        t_pat = " "
    else:
        t_pat = re.escape(thousands_sep)
    pattern = re.compile(
        rf"^\((\d[\d{t_pat}]*{d_pat}\d{{2}})\)$|^(-?\d[\d{t_pat}]*{d_pat}\d{{2}})$"
    )
    m = pattern.match(normalized)
    if m is None:
        raise ValueError(f"unparseable paren amount: {text!r}")
    raw = m.group(1) if m.group(1) is not None else m.group(2)
    is_neg_paren = m.group(1) is not None
    if thousands_sep in ("'", "’"):
        raw = raw.replace("'", "").replace("’", "")
    elif thousands_sep:
        raw = raw.replace(thousands_sep, "")
    if decimal_sep != ".":
        raw = raw.replace(decimal_sep, ".")
    dec = Decimal(raw)
    return -dec if is_neg_paren else dec


def parse_choiceadvantage_date(text: str) -> date:
    return datetime.strptime(text.strip(), "%m/%d/%Y").date()


def parse_hotelkey_date(text: str) -> date:
    # "Aug 13, 2026" on report headers, "Aug 14 2026" on the run stamp.
    return datetime.strptime(text.replace(",", "").strip(), "%b %d %Y").date()
