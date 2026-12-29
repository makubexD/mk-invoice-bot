"""Read the month and the amount of an accountant's tax guide (R-TX14). Pure functions, no I/O.

Everything read here comes from untrusted mail and PDFs: a value is returned only when it is unambiguous,
and the caller asks the admin otherwise. An amount is never computed, only read.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

#: Spanish month names (lower case, without accents) by month number.
_MONTHS = (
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
_ALIASES = {"septiembre": 9}
_FIRST_YEAR = 2000
_LAST_YEAR = 2099
_LABELS = r"(?:total\s+a\s+pagar|importe\s+a\s+pagar|monto\s+a\s+pagar|total\s+deuda|total)"
#: A label, then within a short gap an amount like 1,723.00 or 1723.00 (S/ and spaces allowed between).
_AMOUNT = re.compile(
    rf"(?<![a-z]){_LABELS}\s{{0,10}}(?:[:.\-]\s{{0,10}})?(?:s/\.?\s{{0,10}})?(\d{{1,3}}(?:,\d{{3}})*(?:\.\d{{2}})|\d+\.\d{{2}})(?![\d,])",
    re.IGNORECASE,
)
_YEAR = re.compile(r"(?<!\d)(20\d\d)(?!\d)")
_MAX_TEXT_CHARS = 200_000
#: ``tax_months.amount`` is numeric(14,2): a larger value is not an amount the bot can store.
_MAX_AMOUNT = Decimal("999999999999.99")


def _plain(text: str) -> str:
    table = str.maketrans("áéíóúü", "aeiouu")
    return text.lower().translate(table)


def _month_number(word: str) -> int | None:
    if word in _ALIASES:
        return _ALIASES[word]
    return _MONTHS.index(word) + 1 if word in _MONTHS else None


def _months_in(text: str) -> set[tuple[int, int]]:
    """Return every ``(year, month)`` named as a month word followed within a few words by a year."""
    plain = _plain(text)[:_MAX_TEXT_CHARS]
    found: set[tuple[int, int]] = set()
    names = "|".join((*_MONTHS, *_ALIASES))
    for match in re.finditer(rf"({names})(?![a-z])", plain):
        month = _month_number(match.group(1))
        year = _YEAR.search(plain[match.end() : match.end() + 12])
        if month is not None and year is not None:
            found.add((int(year.group(1)), month))
    return found


def month_of_subject(subject: str) -> tuple[int, int] | None:
    """Return the one ``(year, month)`` a mail subject names, or None (none, or more than one).

    A subject that names another month without a year of its own ("Octubre y Noviembre 2026") is a range
    or a doubt, not one month: it returns None and the admin is asked.
    """
    plain = _plain(subject)
    words = {_month_number(w) for w in re.findall(rf"({'|'.join((*_MONTHS, *_ALIASES))})(?![a-z])", plain)}
    found = _months_in(subject)
    if len(words) > len({month for _, month in found}):
        return None
    return next(iter(found)) if len(found) == 1 else None


def month_of_text(text: str, name: str) -> tuple[int, int] | None:
    """Return the one ``(year, month)`` the guide's text or its file name names, or None."""
    found = _months_in(f"{name}\n{text}")
    return next(iter(found)) if len(found) == 1 else None


def month_in_numbers(name: str) -> tuple[int, int] | None:
    """Return ``(year, month)`` from a file name like ``IGV 102026`` (MMYYYY), or None."""
    found = {
        (int(match.group(2)), int(match.group(1)))
        for match in re.finditer(r"(?<!\d)(0[1-9]|1[0-2])(20\d\d)(?!\d)", name)
    }
    return next(iter(found)) if len(found) == 1 else None


def amount_of_text(text: str) -> Decimal | None:
    """Return the guide's amount when exactly one distinct value follows a total label, else None."""
    values: set[Decimal] = set()
    for match in _AMOUNT.finditer(re.sub(r"\s+", " ", text[:_MAX_TEXT_CHARS])):
        try:
            values.add(Decimal(match.group(1).replace(",", "")))
        except InvalidOperation:
            return None
    values.discard(Decimal(0))
    if any(value > _MAX_AMOUNT for value in values):
        return None
    return next(iter(values)) if len(values) == 1 else None
