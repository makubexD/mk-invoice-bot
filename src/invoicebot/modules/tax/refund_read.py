"""Read a SUNAT refund resolution from the text of its page (R-TX22). Pure functions, no I/O.

The text comes from a phone photo (the receipt reader's local Tesseract) or a PDF's text layer, so it is
untrusted and may be misread: a field is returned only when exactly one distinct value fits a strict pattern,
and the whole read is refused when any field is missing or does not hold together. The caller then asks the
admin to type the request as before. Nothing here is computed: the amount and both days are read as printed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation

from invoicebot.modules.tax import guide_read

_MAX_TEXT_CHARS = 20_000
#: ``tax_refunds.amount`` is numeric(14,2): a larger value is not an amount the bot can store.
_MAX_AMOUNT = Decimal("999999999999.99")
_AMOUNT = re.compile(r"s/\.?\s{0,3}(\d{1,3}(?:,\d{3})+\.\d{2}|\d{1,12}\.\d{2})(?![\d,])", re.IGNORECASE)
_PERIOD_LABEL = re.compile(r"per[ií]odo(?: tributario)?\s*:?\s*(?=(.{0,30}))", re.IGNORECASE)
_PERIOD_DIGITS = re.compile(r"(?<!\d)(?:(20\d\d)(0[1-9]|1[0-2])|(0[1-9]|1[0-2])/(20\d\d))(?![\d/])")
_YEAR = re.compile(r"(?<!\d)20\d\d(?!\d)")
_DATE = re.compile(r"(?<![\d/])(\d{2})/(\d{2})/(20\d\d)(?![\d/])")


@dataclass(frozen=True)
class Resolution:
    """What a refund resolution prints: the period, the amount and the day filed and the day resolved."""

    year: int
    month: int
    amount: Decimal
    filed_on: date
    resolved_on: date


def _amount_of(text: str) -> Decimal | None:
    """The one distinct soles amount on the page, or None."""
    values: set[Decimal] = set()
    for match in _AMOUNT.finditer(text):
        try:
            values.add(Decimal(match.group(1).replace(",", "")))
        except InvalidOperation:
            return None
    values.discard(Decimal(0))
    if len(values) != 1:
        return None
    (value,) = values
    return value if value <= _MAX_AMOUNT else None


def _days_of(text: str) -> set[date]:
    """Every valid ``dd/mm/yyyy`` on the page."""
    days: set[date] = set()
    for match in _DATE.finditer(text):
        try:
            days.add(date(int(match.group(3)), int(match.group(2)), int(match.group(1))))
        except ValueError:
            return set()
    return days


def _to_first_year(window: str) -> str:
    """The window after a label, cut just after the first year in it, so what follows is never read."""
    year = _YEAR.search(window)
    return window[: year.end()] if year else window


def _period_of(text: str) -> tuple[int, int] | None:
    """The one period printed after a "Periodo" label (month word and year, ``YYYYMM`` or ``MM/YYYY``).

    A date written in words elsewhere on the page ("25 de noviembre de 2026") is never taken for it.
    """
    found: set[tuple[int, int]] = set()
    for label in _PERIOD_LABEL.finditer(text):
        after = _to_first_year(label.group(1))
        digits = _PERIOD_DIGITS.match(after)
        if digits:
            year, month = digits.group(1) or digits.group(4), digits.group(2) or digits.group(3)
            found.add((int(year), int(month)))
            continue
        words = guide_read.month_of_text(after, "")
        if words is not None:
            found.add(words)
    return next(iter(found)) if len(found) == 1 else None


def read_resolution(text: str, today: date) -> Resolution | None:
    """The resolution the page prints, or None when it is not one clear, coherent page.

    A page prints two days, the day filed and the day resolved: the earlier is the filing. A third day
    (a print date) or a day in the future makes the read doubtful, and so does a filing before its period.
    """
    clean = re.sub(r"\s+", " ", text[:_MAX_TEXT_CHARS])
    period = _period_of(clean)
    amount = _amount_of(clean)
    days = sorted(_days_of(clean))
    if period is None or amount is None or len(days) != 2:
        return None
    filed_on, resolved_on = days
    year, month = period
    if resolved_on > today or filed_on < date(year, month, 1):
        return None
    return Resolution(year, month, amount, filed_on, resolved_on)
