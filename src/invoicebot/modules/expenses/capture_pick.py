"""Which bank line paid a captured receipt, and the texts shown with it (R-G58, R-G60, R-G64, R-G65, R-G67).

Pure functions over frozen values: no database, no clock.
"""

from __future__ import annotations

import re
import zlib
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Final

from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.expenses import matching, names
from invoicebot.modules.expenses.settings import Account

#: The answers that leave a line free to be the payment of a receipt.
_PAYABLE_ANSWERS: Final = (None, "later", "expense")
#: The answers with which a line may be taken with no question: `later` means the person wants to be asked.
_SILENT_ANSWERS: Final = (None, "expense")
_PARENTHESES: Final = re.compile(r"\([^)]*\)")
_COMPANY_FORM: Final = re.compile(
    r"(?:^|[\s,]+)(?:S\.?A\.?C\.?|S\.?A\.?A\.?|S\.?A\.?|S\.?R\.?L\.?|E\.?I\.?R\.?L\.?)\s*$", re.IGNORECASE
)
#: No legal name is this long. The two patterns above take quadratic time on a long run of spaces,
#: commas or opening parentheses, and the name comes from a file the issuer wrote.
_LEGAL_NAME_MAX: Final = 200
#: The most days between a receipt's date and a line a person may name as its payment by hand (R-G65).
#: Also how far a payment in another currency may be for a waiting expense to hold a receipt (R-G67).
HAND_DAYS: Final = 31
#: The most lines one list shows to choose a receipt's payment from (R-G64).
LIST_MAX: Final = 8
#: The decimals of the rate shown for a payment in another currency (R-G67).
_RATE_STEP: Final = Decimal("0.001")


@dataclass(frozen=True)
class Wanted:
    """What a receipt asks of its payment: the total, the date and the accounts that may have paid it."""

    total: Decimal
    issued_on: date
    codes: frozenset[str]


@dataclass(frozen=True)
class Pick:
    """The line taken as a receipt's payment; ``tip`` is 0 when the amount is the total (R-G58)."""

    line: bank_api.OpenLine
    tip: Decimal


def ceiling(total: Decimal, limit_percent: int) -> Decimal:
    """Return the most a payment of ``total`` may be with a tip of up to ``limit_percent`` (R-G58)."""
    return total * (100 + limit_percent) / 100


def key_of(line: bank_api.OpenLine) -> bank_api.LineKey:
    """Return the key that identifies ``line`` across functions (R-G45)."""
    return (line.code, line.year, line.month, line.line.nn)


def under_question(line: bank_api.OpenLine) -> bool:
    """Say whether the unknown-line question of ``line`` was sent and has no answer yet (R-G45)."""
    return line.asked and line.answer is None


def fits(line: bank_api.OpenLine, wanted: Wanted, limit_percent: int) -> Decimal | None:
    """Return the tip with which ``line`` pays ``wanted``, 0 for the exact total, or None (R-G58).

    An exact amount counts up to ``matching.MAX_DAYS`` from the receipt's date; a tip only on the date.
    """
    paid = line.line
    if not _may_pay(line, wanted):
        return None
    if paid.amount == wanted.total and matching.within_auto_window(paid.day, wanted.issued_on):
        return Decimal(0)
    if paid.day == wanted.issued_on and wanted.total < paid.amount <= ceiling(wanted.total, limit_percent):
        return paid.amount - wanted.total
    return None


def candidates(wanted: Wanted, lines: Sequence[bank_api.OpenLine], limit_percent: int) -> list[Pick]:
    """Return the lines that pay ``wanted``, the earliest day first (R-G58, R-G64).

    Every line of the exact total or, when there is none, every line that pays it with a tip.
    """
    picks = [Pick(line, tip) for line in lines if (tip := fits(line, wanted, limit_percent)) is not None]
    exact = [pick for pick in picks if pick.tip == 0]
    return sorted(exact or picks, key=lambda pick: (pick.line.line.day, key_of(pick.line)))


def offer_mark(keys: Iterable[str]) -> str:
    """Return eight hex digits that tell the list of those line keys from another list's (R-G64).

    The same whatever the order of ``keys``. It is no secret: it only says which message was answered.
    """
    return f"{zlib.crc32(','.join(sorted(keys)).encode()):08x}"


def by_hand(line: bank_api.OpenLine, wanted: Wanted) -> bool:
    """Say whether a person may name ``line`` as the payment of ``wanted`` (R-G65).

    It is free money out of one of the receipt's accounts, up to ``HAND_DAYS`` before or after its
    date. The amount is not looked at.
    """
    return _may_pay(line, wanted) and abs((line.line.day - wanted.issued_on).days) <= HAND_DAYS


def hand_order(lines: Iterable[bank_api.OpenLine], wanted: Wanted) -> list[bank_api.OpenLine]:
    """Return the lines a person may name as the payment, the nearest amount first, then day (R-G65)."""

    def distance(line: bank_api.OpenLine) -> tuple[Decimal, int, bank_api.LineKey]:
        paid = line.line
        return (abs(paid.amount - wanted.total), abs((paid.day - wanted.issued_on).days), key_of(line))

    return sorted((line for line in lines if by_hand(line, wanted)), key=distance)


def day_order(lines: Iterable[bank_api.OpenLine], wanted: Wanted) -> list[bank_api.OpenLine]:
    """Return the lines a person may name as the payment, the nearest day first (R-G67).

    Of two days equally near the earlier comes first. The amount is not looked at: the lines are of
    another currency than the receipt's, and amounts in two currencies say nothing about nearness.
    """

    def distance(line: bank_api.OpenLine) -> tuple[int, date, bank_api.LineKey]:
        day = line.line.day
        return (abs((day - wanted.issued_on).days), day, key_of(line))

    return sorted((line for line in lines if by_hand(line, wanted)), key=distance)


def soles_per_dollar(total: Decimal, currency: str | None, amount: Decimal) -> Decimal:
    """Return the rate, to three decimals, that a receipt and its payment in the other currency imply (R-G67).

    ``total`` is the receipt's, in ``currency``, and ``amount`` what was paid, in the other one of soles
    and dollars. Half a thousandth rounds up.

    Raises:
        ValueError: ``currency`` is neither PEN nor USD.
    """
    if currency == "USD":
        rate = amount / total
    elif currency == "PEN":
        rate = total / amount
    else:
        raise ValueError(f"no rate in soles for one dollar for a receipt in {currency}")
    return rate.quantize(_RATE_STEP, rounding=ROUND_HALF_UP)


def silent_line(
    pick: Pick,
    wanted: Wanted,
    lines: Sequence[bank_api.OpenLine],
    rivals: Sequence[Wanted],
    limit_percent: int,
) -> bool:
    """Say whether ``pick`` may be taken with no question (R-G60).

    True when it is exact, it is the only one of ``lines`` that pays ``wanted`` exactly, its answer does
    not ask for a question, and it pays no rival receipt.
    """
    if pick.tip != 0 or pick.line.answer not in _SILENT_ANSWERS:
        return False
    exact = [line for line in lines if fits(line, wanted, limit_percent) == 0]
    if exact != [pick.line]:
        return False
    return all(fits(pick.line, rival, limit_percent) is None for rival in rivals)


def total_text(total: Decimal, currency: str | None) -> str:
    """Return a receipt's total as ``S/ 112.80``, or as ``1,200.00`` when its currency is unknown."""
    return names.money(total, currency) if currency else f"{total:,.2f}"


def proposed_name(legal_name: str) -> str | None:
    """Return the short name proposed for an issuer's legal name, or None if nothing usable is left (R-G60).

    Text in parentheses and a trailing company form go; an all-capitals name is put in title case.
    Only the first ``_LEGAL_NAME_MAX`` characters are read, with each run of spaces as one.
    """
    read = " ".join(legal_name.split())[:_LEGAL_NAME_MAX]
    rest = _COMPANY_FORM.sub("", _PARENTHESES.sub(" ", read).strip())
    if rest.isupper():
        rest = rest.title()
    return names.clean_short_name(rest)


def codes_for(accounts: Iterable[Account], currency: str | None) -> frozenset[str]:
    """Return the codes of the accounts that may have paid a receipt of ``currency`` (R-G58).

    Only active accounts, of that currency or, when it is None, of any.
    """
    return frozenset(a.code for a in accounts if a.active and currency in (None, a.currency))


def other_codes_for(accounts: Iterable[Account], currency: str | None) -> frozenset[str]:
    """Return the codes of the active accounts of another currency than a receipt's ``currency`` (R-G67).

    Empty when it is None: a receipt of unknown currency already looks at every account.
    """
    if currency is None:
        return frozenset()
    return frozenset(a.code for a in accounts if a.active and a.currency != currency)


def covered(issued_on: date, codes: Collection[str], months_in: Collection[tuple[str, int, int]]) -> bool:
    """Say whether every month a payment of the receipt could be in is in ``months_in`` (R-G60).

    A line counts as the payment up to ``matching.MAX_DAYS`` away, so a receipt near a month's end needs
    the next month too, for every code. ``months_in`` holds ``(code, year, month)``.
    """
    days = (issued_on + timedelta(days=n) for n in range(-matching.MAX_DAYS, matching.MAX_DAYS + 1))
    months = {(day.year, day.month) for day in days}
    return all((code, year, month) in months_in for code in codes for year, month in months)


def _may_pay(line: bank_api.OpenLine, wanted: Wanted) -> bool:
    """Say whether ``line`` is free money out of one of the receipt's accounts, not an ITF or a fee.

    A line of 0.00 pays nothing: an expense takes no payment of that amount.
    """
    paid = line.line
    return (
        line.code in wanted.codes
        and paid.direction == "out"
        and paid.amount > 0
        and line.difference_row is None
        and line.answer in _PAYABLE_ANSWERS
        and matching.kind_of(matching.Line(paid.nn, paid.day, paid.description, paid.direction, paid.amount))
        == "other"
    )
