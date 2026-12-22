"""Pure parsing of bank statement files and missing-month computation (R-9.16).

Recognises the bank from a file's folder path and name, parses the statement period from the
file name alone, and lists the months in a range with no parsed statement.
"""

from __future__ import annotations

import re
import unicodedata

_YEAR_MIN = 2000
_YEAR_MAX = 2100

_NUMERIC_PERIODS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?<!\d)(?P<year>\d{4})[-_](?P<month>\d{2})(?!\d)"),
    re.compile(r"(?<!\d)(?P<month>\d{2})-(?P<year>\d{4})(?!\d)"),
)

# Old bank-export names (see docs/bank-legacy-patterns.md). They win over the generic patterns, because the
# account's last digits (``..._IBK_2050_04_...``) can look like a period.
_LEGACY_PERIODS: tuple[re.Pattern[str], ...] = (
    # ``2025_EECC_BCP_01_SOL``: year, bank, month.
    re.compile(r"(?<!\d)(?P<year>\d{4})_[a-z]+_bcp_(?P<month>\d{2})(?!\d)", re.IGNORECASE),
    # ``2025_EC_IBK_<account>_01_012025_SOL``: month and year run together as MMYYYY;
    # the separate month field before it is ignored.
    re.compile(r"ibk_\d+_\d{2}_(?P<month>\d{2})(?P<year>\d{4})(?!\d)", re.IGNORECASE),
)

_MONTHS: dict[str, int] = {
    "enero": 1,
    "febrero": 2,
    "marzo": 3,
    "abril": 4,
    "mayo": 5,
    "junio": 6,
    "julio": 7,
    "agosto": 8,
    "septiembre": 9,
    "octubre": 10,
    "noviembre": 11,
    "diciembre": 12,
    "ene": 1,
    "feb": 2,
    "mar": 3,
    "abr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "ago": 8,
    "set": 9,
    "setiembre": 9,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dic": 12,
}

_MONTH_TOKEN = "|".join(sorted(_MONTHS, key=len, reverse=True))
_MONTH_PERIOD = re.compile(
    rf"(?<![a-z])(?P<month>{_MONTH_TOKEN})(?![a-z])[\s._-]*(?<!\d)(?P<year>\d{{4}})(?!\d)"
    rf"|(?<!\d)(?P<year_first>\d{{4}})(?!\d)[\s._-]*(?<![a-z])(?P<month_first>{_MONTH_TOKEN})(?![a-z])"
)

_MONTH_KEY = re.compile(r"^(\d{4})-(\d{2})$")


def _fold(text: str) -> str:
    """Case-fold and strip accents so month names and bank names compare plainly."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def bank_of(folder_path: str, name: str) -> str | None:
    """Return ``"bcp"`` or ``"ibk"`` for a statement file, or None when unclear."""
    text = _fold(f"{folder_path}/{name}")
    has_bcp = "bcp" in text
    has_ibk = "ibk" in text or "interbank" in text
    if has_bcp == has_ibk:
        return None
    return "bcp" if has_bcp else "ibk"


def period_of(name: str) -> tuple[int, int] | None:
    """Parse ``(year, month)`` from a statement file name, or None when unparseable."""
    for pattern in _LEGACY_PERIODS:
        legacy_match = pattern.search(name)
        if legacy_match is not None:
            return _checked_period(int(legacy_match.group("year")), int(legacy_match.group("month")))
    numeric = {
        period
        for pattern in _NUMERIC_PERIODS
        for match in pattern.finditer(name)
        if (period := _checked_period(int(match.group("year")), int(match.group("month")))) is not None
    }
    if len(numeric) > 1:
        return None  # two readings (an account number may look like a period): do not guess
    if numeric:
        return numeric.pop()
    folded = _fold(name)
    match = _MONTH_PERIOD.search(folded)
    if match is None:
        return None
    year_text = match.group("year") or match.group("year_first")
    month_text = match.group("month") or match.group("month_first")
    return _checked_period(int(year_text), _MONTHS[month_text])


def _checked_period(year: int, month: int) -> tuple[int, int] | None:
    if not (_YEAR_MIN <= year <= _YEAR_MAX and 1 <= month <= 12):
        return None
    return (year, month)


def missing_months(first: str, last: str, present: set[tuple[int, int]]) -> list[str]:
    """Return the ``YYYY-MM`` months from ``first`` to ``last`` absent from ``present``.

    Raises:
        ValueError: When either bound is not ``YYYY-MM`` or ``first`` is after ``last``.
    """
    first_period = _parse_bound(first)
    last_period = _parse_bound(last)
    if first_period > last_period:
        raise ValueError(f"first month {first} is after last month {last}")
    missing: list[str] = []
    year, month = first_period
    while (year, month) <= last_period:
        if (year, month) not in present:
            missing.append(f"{year:04d}-{month:02d}")
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return missing


def _parse_bound(value: str) -> tuple[int, int]:
    match = _MONTH_KEY.fullmatch(value)
    if match is None:
        raise ValueError(f"month must be YYYY-MM: {value!r}")
    year, month = int(match.group(1)), int(match.group(2))
    if not 1 <= month <= 12:
        raise ValueError(f"month out of range: {value!r}")
    return (year, month)
