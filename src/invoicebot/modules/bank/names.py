"""File names, month names and display labels of bank statements (R-G33, D2, D4)."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from decimal import Decimal

from invoicebot.modules.bank.settings import BankAccount
from invoicebot.modules.bank.texts_es import CURRENCY_WORDS, MORE_LINES

MONTHS = (
    "enero",
    "febrero",
    "marzo",
    "abril",
    "mayo",
    "junio",
    "julio",
    "agosto",
    "setiembre",
    "octubre",
    "noviembre",
    "diciembre",
)
MONTH_ABBR = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "set", "oct", "nov", "dic")

_SEPTEMBER = 9
_ALIASES = {"septiembre": _SEPTEMBER, "sep": _SEPTEMBER}
_BY_NAME = {name: number for number, name in enumerate(MONTHS, start=1)} | {
    abbr: number for number, abbr in enumerate(MONTH_ABBR, start=1)
}
_BY_NAME |= _ALIASES

_TITLE_NAME_MAX = 14
_LIST_NAME_MAX = 20
_RUN_MIN = 4
_CENTURY = 2000
_STANDARD = re.compile(r"(\d{4})-(\d{2})_([A-Z0-9-]+)_(PEN|USD)_(\d{4})\.pdf", re.IGNORECASE | re.ASCII)
_MONEY_PREFIX = {"PEN": "S/ ", "USD": "USD "}


def month_name(month: int) -> str:
    """The Spanish name of a month, 1 to 12."""
    return MONTHS[month - 1]


def fold(text: str) -> str:
    """Lower case, no accents, no outer spaces."""
    decomposed = unicodedata.normalize("NFKD", text.strip().lower())
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def month_of_name(text: str) -> int | None:
    """The month a name or abbreviation stands for, ignoring case and accents; ``None`` if unknown."""
    return _BY_NAME.get(fold(text))


def statement_file_name(account: BankAccount, year: int, month: int) -> str:
    """The standard file name, ``YYYY-MM_<code>_<currency>_<last4>.pdf`` (R-G33, D2)."""
    return f"{year:04d}-{month:02d}_{account.code}_{account.currency}_{account.last4}.pdf"


def _legacy_month(text: str) -> int | None:
    if text.isascii() and text.isdigit() and len(text) <= 2:
        return int(text)
    return month_of_name(text)


def _legacy_year(text: str) -> int | None:
    if not (text.isascii() and text.isdigit()):
        return None
    if len(text) == 4:
        return int(text)
    if len(text) == 2:
        return _CENTURY + int(text)
    return None


def _standard_match(name: str, accounts: Sequence[BankAccount]) -> tuple[str, int, int] | None:
    found = _STANDARD.fullmatch(name)
    if found is None:
        return None
    year, month = int(found[1]), int(found[2])
    code, currency, last4 = found[3].upper(), found[4].upper(), found[5]
    configured = any(a.code == code and a.currency == currency and a.last4 == last4 for a in accounts)
    if not configured or not 1 <= month <= len(MONTHS):
        return None
    return code, year, month


def _legacy_match(name: str, accounts: Sequence[BankAccount]) -> tuple[str, int, int] | None:
    for account in accounts:
        if account.legacy_pattern is None:
            continue
        found = re.fullmatch(account.legacy_pattern, name)
        if found is None or found["month"] is None or found["year"] is None:
            continue
        month, year = _legacy_month(found["month"]), _legacy_year(found["year"])
        if month is not None and year is not None and 1 <= month <= len(MONTHS):
            return account.code, year, month
    return None


def parse_file_name(name: str, accounts: Sequence[BankAccount]) -> tuple[str, int, int] | None:
    """Read ``(code, year, month)`` from a statement's file name; ``None`` when it matches no account.

    The standard name of a configured account wins; otherwise the first account whose
    ``legacy_pattern`` matches the whole name. A month outside 1 to 12 gives ``None``.
    """
    return _standard_match(name, accounts) or _legacy_match(name, accounts)


def currency_word(texts: Mapping[str, str], currency: str) -> str:
    """``soles`` or ``dólares`` for ``PEN`` or ``USD``, from the effective ``texts``."""
    return texts[CURRENCY_WORDS[currency]]


def account_label(texts: Mapping[str, str], account: BankAccount) -> str:
    """``Banco A · soles``, as the texts show an account (BA texts)."""
    return f"{account.name} · {currency_word(texts, account.currency)}"


def account_list_label(texts: Mapping[str, str], account: BankAccount) -> str:
    """``account_label`` for a list line, the name cut to 20 characters (spec §4)."""
    return f"{account.name[:_LIST_NAME_MAX]} · {currency_word(texts, account.currency)}"


def account_title(account: BankAccount) -> str:
    """The name cut to 14 characters, then the currency code: ``Banco A · PEN`` (at most 20 characters)."""
    return f"{account.name[:_TITLE_NAME_MAX]} · {account.currency}"


def money(amount: Decimal, currency: str) -> str:
    """``S/ 1,200.00`` or ``USD 1,200.00``."""
    return f"{_MONEY_PREFIX[currency]}{amount:,.2f}"


def _month_text(year: int, month: int, last_year: int) -> str:
    abbr = MONTH_ABBR[month - 1]
    return abbr if year == last_year else f"{abbr} {year}"


def _consecutive_runs(months: list[tuple[int, int]]) -> list[list[tuple[int, int]]]:
    runs: list[list[tuple[int, int]]] = []
    for year, month in months:
        if runs and runs[-1][-1][0] * len(MONTHS) + runs[-1][-1][1] + 1 == year * len(MONTHS) + month:
            runs[-1].append((year, month))
        else:
            runs.append([(year, month)])
    return runs


def month_runs(months: Iterable[tuple[int, int]], last_year: int) -> str:
    """List ``(year, month)`` pairs: four or more in a row read ``jul a oct``, fewer ``ago, set, oct`` (D4).

    A month outside ``last_year`` carries its year (``dic 2025``).
    """
    parts: list[str] = []
    for run in _consecutive_runs(sorted(set(months))):
        if len(run) >= _RUN_MIN:
            first, last = run[0], run[-1]
            parts.append(f"{_month_text(*first, last_year)} a {_month_text(*last, last_year)}")
        else:
            parts.extend(_month_text(year, month, last_year) for year, month in run)
    return ", ".join(parts)


def capped(texts: Mapping[str, str], lines: Sequence[str], limit: int = 9) -> list[str]:
    """At most ``limit`` lines, then ``y {n} más`` for the rest (spec §4)."""
    if len(lines) <= limit:
        return list(lines)
    return [*lines[:limit], texts[MORE_LINES].format(n=len(lines) - limit)]
