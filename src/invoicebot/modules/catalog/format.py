"""How the catalog's screens write titles, money, dates and lists. Plain text on both channels (D180)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import Final

#: A button or list row title is at most 20 characters (R-C22).
TITLE_MAX_CHARS: Final = 20
_ELLIPSIS: Final = "…"
_STRIKE: Final = "̶"

# Symbol and Spanish word of each currency a price can be in.
_CURRENCIES: Final[dict[str, tuple[str, str]]] = {
    "PEN": ("S/", "soles"),
    "USD": ("US$", "dólares"),
    "EUR": ("€", "euros"),
}
#: The codes, in the order a screen offers them.
CURRENCY_CODES: Final = tuple(_CURRENCIES)


def row_title(text: str) -> str:
    """Return ``text``, cut with "…" when it does not fit a button or list row."""
    if len(text) <= TITLE_MAX_CHARS:
        return text
    return text[: TITLE_MAX_CHARS - 1].rstrip() + _ELLIPSIS


def money(amount: Decimal, currency: str) -> str:
    """Return the amount with its symbol, two decimals and thousands commas: ``US$ 1,234.50``."""
    return f"{_CURRENCIES[currency][0]} {amount:,.2f}"


def currency_word(code: str) -> str:
    """Return the currency's Spanish plural: ``soles``."""
    return _CURRENCIES[code][1]


def month(when: date) -> str:
    """Return ``09/2026``."""
    return f"{when:%m/%Y}"


def day(when: date) -> str:
    """Return ``28/11``."""
    return f"{when:%d/%m}"


def strike(text: str) -> str:
    """Return ``text`` struck through with combining marks, which plain text can carry."""
    return "".join(character + _STRIKE for character in text)


def numbered(lines: Sequence[str]) -> str:
    """Return the lines numbered from 1, one per line."""
    return "\n".join(f"{number}. {line}" for number, line in enumerate(lines, start=1))
