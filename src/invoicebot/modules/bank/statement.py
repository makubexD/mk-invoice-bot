"""Reads a statement's header from the text of its PDF: account, currency, month and totals (D14, R-G33).

Pure functions over text; the PDF itself is opened elsewhere.
"""

from __future__ import annotations

import calendar
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from invoicebot.modules.bank.lines import AMOUNT_LIMIT
from invoicebot.modules.bank.names import MONTHS, fold, month_name
from invoicebot.modules.bank.settings import BankAccount

Currency = Literal["PEN", "USD"]

_HEAD_LINES = 15
_MIN_ACCOUNT_CHARS = 4
_MIN_UNMASKED_CHARS = 8
_ACCOUNT_TOKEN = re.compile(r"[\d*][\d*\- ]*")
_RANGE = re.compile(
    r"(\d{2})/(\d{2})/(\d{4})\s*(?:al|a|-|–|—|hasta)\s*(\d{2})/(\d{2})/(\d{4})", re.IGNORECASE
)
#: "del" starts a period even when a date follows directly ("DEL01/06/2026AL30/06/2026").
_DEL_WORD = re.compile(r"\bdel(?![a-z])")
#: A currency word right before a full, bounded account number, without a "cuenta" label.
_CURRENCY_ACCOUNT = re.compile(r"\b(?:soles|dolares)\s+(\d{3}-\d{7,10}-\d-\d{2})(?![\d-])")
#: A 20xx year, as ``first_month``: 0206 or 1999 is not a statement year.
_YEAR = re.compile(r"\b(20\d{2})\b")
_YEAR_FROM, _YEAR_TO = 2000, 2099
_WORD = re.compile(r"[a-z]+")
#: A figure with its sign marks (``-250.00``, ``(250.00)``, ``250.00-``); bounded, so a long run stays linear.
_MINUS = frozenset({"-", "−"})
_FIGURE = re.compile(r"([-−(]?)(\d[\d.,]{0,19})([)−-]?)(%?)")
#: More digits, points and commas in a row than a figure may hold (:data:`_FIGURE` reads at most 20).
#: A plain run of digits is a reference number, not a figure.
#: Starts only at the start of a run, so a long run is scanned once, not from every position.
_LONG_RUN = re.compile(r"(?<![\d.,])(?=[\d.,]*[.,])[\d.,]{21}")
#: The only way a statement writes an amount: comma thousands, point decimals (R-G33).
_AMOUNT = re.compile(r"\d{1,3}(?:,\d{3})*\.\d{2}|\d+\.\d{2}")
#: ``12 345.00``: three digits after one to three more across a space end one amount, not start one.
_SPLIT_THOUSANDS = re.compile(r"(?<![\d/.,:-])\d{1,3}[ \u00a0\u2007\u2009\u202f']$")
#: "S/N" is an address without number, not soles.
_PEN_WORDS = re.compile(r"\bSOLES\b|(?<![A-Z])S/(?!N\b)|\bPEN\b")
_USD_WORDS = re.compile(r"\bDOL(?:A|LA)R(?:ES)?S?\b|\bUS ?\$|\bUSD\b")
#: A movement's first column: 05/11, 05-11, 2026-11-05 or 05NOV.
_MONTH_ABBR = "ENE|FEB|MAR|ABR|MAY|JUN|JUL|AGO|SET|SEP|OCT|NOV|DIC"
_MOVEMENT_DATE = rf"\d{{2}}[/-]\d{{2}}|\d{{4}}-\d{{2}}-\d{{2}}|\d{{2}} ?(?:{_MONTH_ABBR})\b"
_MOVEMENT = re.compile(rf"\s*(?:{_MOVEMENT_DATE})", re.IGNORECASE)
_FULL_MONTHS = {name: number for number, name in enumerate(MONTHS, start=1)} | {"septiembre": 9}

_IN_LABELS = ("total abonos", "total depositos", "abonos", "depositos", "entradas", "creditos")
_OUT_LABELS = ("total cargos", "total retiros", "cargos", "retiros", "salidas", "debitos")
#: A bare label also starts a movement line ("Cargos por mantenimiento 15.00"): read only with no words after.
_GENERIC_LABELS = frozenset(
    {"abonos", "depositos", "entradas", "creditos", "cargos", "retiros", "salidas", "debitos"}
)
_CLOSING_LABELS = ("saldo final", "saldo al cierre")
_FIRST_FIGURE = re.compile(r"[0-9][0-9.,]*")
#: Another label with a figure of its own: the line holds two totals side by side.
#: A bare "saldo" counts too: "total abonos 1,234.50 saldo actual 900.00" has a figure not the total's.
_LABEL_WORD = re.compile(
    r"\b(?:" + "|".join((*_IN_LABELS, *_OUT_LABELS, *_CLOSING_LABELS, "saldos?")) + r")\b"
)
_DIGIT = re.compile(r"[0-9]")


def _other_label_with_figure(text: str, start: int) -> bool:
    """True when a later label has a digit after it; the leftmost label settles it (linear)."""
    other = _LABEL_WORD.search(text, start)
    return other is not None and _DIGIT.search(text, other.end()) is not None


@dataclass(frozen=True)
class Matched:
    """A statement of one account for one calendar month; a total is ``None`` when unreadable."""

    account: BankAccount
    year: int
    month: int
    total_in: Decimal | None
    total_out: Decimal | None
    closing: Decimal | None


@dataclass(frozen=True)
class NotStatement:
    """The text is not a statement of any active account."""


@dataclass(frozen=True)
class WrongCurrency:
    """The account's last four digits match, but no account with them has the currency read."""

    account: BankAccount
    currency: Currency


@dataclass(frozen=True)
class NotOneMonth:
    """The statement covers something other than one calendar month; ``period_text`` is the period read."""

    account: BankAccount
    period_text: str


Result = Matched | NotStatement | WrongCurrency | NotOneMonth


def _lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.strip()]


def _is_account_alone(part: str) -> bool:
    return "*" in part or len(part.replace("-", "")) >= _MIN_UNMASKED_CHARS


_INTERBANK = re.compile(r"interbancari|\bcci\b")


def _is_interbank(folded: str) -> bool:
    return _INTERBANK.search(folded) is not None


def _names_account(run: str) -> bool:
    """True when a digit run names an account: masked, or long enough without spaces and dashes."""
    return "*" in run or len(re.sub(r"[\s-]", "", run)) >= _MIN_UNMASKED_CHARS


def _account_runs(found: str) -> list[str]:
    """The tokens one digit run gives: the run joined and each part that is an account alone."""
    tokens: list[str] = []
    parts = [part for part in found.split() if _is_account_alone(part)]
    for run in (found, *parts):
        token = re.sub(r"[\s-]", "", run)
        if len(token) >= _MIN_ACCOUNT_CHARS:
            tokens.append(token)
    return tokens


def _account_tokens(lines: Sequence[str]) -> list[str]:
    """Account numbers of ``cuenta`` lines, plus the first header match after a currency word (D14, R-G33).

    A ``cuenta`` line gives each run of digits, joined, and each of its parts that is an account alone.
    A currency word followed by a full account number is a fallback, taken from the header lines only, and
    only its first match. It is skipped when a ``cuenta`` line that is not interbank (or CCI) names an
    account: a run masked with ``*`` or of at least ``_MIN_UNMASKED_CHARS`` without spaces and dashes.
    """
    tokens: list[str] = []
    named = False
    for line in lines:
        folded = fold(line)
        if "cuenta" not in folded:
            continue
        runs = _ACCOUNT_TOKEN.findall(line)
        for run in runs:
            tokens.extend(_account_runs(run))
        if not _is_interbank(folded) and any(_names_account(run) for run in runs):
            named = True
    if named:
        return tokens
    for line in _header(lines):
        found = _CURRENCY_ACCOUNT.search(fold(line))
        if found is not None:
            return [*tokens, found.group(1).replace("-", "")]
    return tokens


def _candidates(lines: Sequence[str], accounts: Sequence[BankAccount]) -> list[BankAccount]:
    tokens = _account_tokens(lines[:_HEAD_LINES])  # further down, "cuenta" lines are other people's
    return [a for a in accounts if a.active and any(token.endswith(a.last4) for token in tokens)]


def _read_currency(lines: Sequence[str]) -> Currency | None:
    """The currency the header names: on its "moneda" line, else on the line under it, else anywhere in it."""
    head = lines[:_HEAD_LINES]  # further down, a "moneda" is a movement's
    at = next((i for i, line in enumerate(head) if "moneda" in fold(line)), None)
    scopes = [head] if at is None else [head[at : at + 1], head[at + 1 : at + 2], head]
    for scope in scopes:
        text = fold("\n".join(scope)).upper()
        pen, usd = _PEN_WORDS.search(text) is not None, _USD_WORDS.search(text) is not None
        if pen or usd:  # the first that names a currency decides; one naming both decides nothing
            return None if pen and usd else "PEN" if pen else "USD"
    return None


def _header(lines: Sequence[str]) -> list[str]:
    """The top lines that can name the period: a line that starts with a date is a movement."""
    return [line for line in lines[:_HEAD_LINES] if not _MOVEMENT.match(line)]


def _range_period(lines: Sequence[str]) -> tuple[int, int, str] | tuple[None, None, str] | None:
    """``(year, month, text)`` for one calendar month, ``(None, None, text)`` for another range."""
    for line in lines:
        folded = fold(line)
        if folded.startswith("saldo") and "periodo" not in folded:
            continue
        found = _RANGE.search(line)
        if found is None or not ("periodo" in folded or _DEL_WORD.search(folded)):
            continue
        d1, m1, y1, d2, m2, y2 = (int(part) for part in found.groups())
        if not _YEAR_FROM <= y1 <= _YEAR_TO:
            continue  # 0206 or 1999 is not a statement year, as for a month format
        try:
            start, end = date(y1, m1, d1), date(y2, m2, d2)
        except ValueError:
            return None, None, found.group(0)
        last_day = calendar.monthrange(start.year, start.month)[1]
        if start.day == 1 and end == date(start.year, start.month, last_day):
            return start.year, start.month, found.group(0)
        return None, None, found.group(0)
    return None


_PERIOD_WORD = re.compile(r"\bmes\b|periodo")
#: ``01 al 15 de noviembre``: a span of days inside the month named.
_DAY_SPAN = re.compile(r"\b(\d{1,2})\s*(?:al|a|-)\s*(\d{1,2})\s+(?:de\s+)?([a-z]+)")
_ISSUE_WORD = re.compile(r"fecha de (?:emisi|corte|impresi)|emisi|emitid")


def _from_period_word(folded: str, named: list[tuple[int, int]]) -> tuple[str, list[tuple[int, int]], bool]:
    """The line from its period word on when an issue date in words comes first ("Fecha de emision: ...")."""
    early = _ISSUE_WORD.search(folded)
    if early is None or early.start() >= named[0][0]:
        return folded, named, False
    lead = _PERIOD_WORD.search(folded, early.end())
    if lead is None:
        return folded, named, False
    shifted = [(end - lead.start(), number) for end, number in named if end > lead.start()]
    return folded[lead.start() :], shifted, True


def _day_marks(period: str, month: int) -> list[int]:
    """The days written with the month's name: ``15 de noviembre`` or ``noviembre 1 al 15``."""
    names = "|".join(name for name, number in _FULL_MONTHS.items() if number == month)
    before = re.finditer(rf"\b(\d{{1,2}})\s+de\s+(?:{names})\b", period)
    after = re.finditer(rf"\b(?:{names})\s+(?:del\s+)?(\d{{1,2}})\s*(?:al|a|-|–)\s*(\d{{1,2}})\b", period)
    return [int(day) for found in (*before, *after) for day in found.groups() if day]


def _is_cut(period: str, month: int, year: int) -> bool:
    """True when the period names a span of days that is not the whole of ``month``."""
    span = _DAY_SPAN.search(period)
    if span is not None and _FULL_MONTHS.get(span[3]) == month:
        return not (int(span[1]) == 1 and int(span[2]) == calendar.monthrange(year, month)[1])
    last = calendar.monthrange(year, month)[1]
    return any(day not in (1, last) for day in _day_marks(period, month))


def _month_period(lines: Sequence[str]) -> tuple[int, int, str] | tuple[None, None, str] | None:
    for line in lines:
        folded = fold(line)
        if not re.search(r"\bmes\b|periodo", folded):
            continue
        named = [
            (w.end(), _FULL_MONTHS[w.group()]) for w in _WORD.finditer(folded) if w.group() in _FULL_MONTHS
        ]
        if not named:
            continue
        folded, named, lead = _from_period_word(folded, named)
        if not named:
            continue
        # An issue date in words after the period ("Fecha de emision: 02 de diciembre") is not part of it.
        issued = _ISSUE_WORD.search(folded, named[0][0])
        if issued is not None:
            named = [(end, number) for end, number in named if end <= issued.start()]
        months = {number for _, number in named}
        # The year after the month: an issue date written before the period is not the statement's year.
        # With an issue date on the line, only the text before it counts: its year is not the period's.
        period = folded if issued is None else folded[: issued.start()]
        year = _YEAR.search(period, named[0][0]) or _YEAR.search(period)
        if year is None:
            if not lead:
                continue
            return None, None, " y ".join(month_name(number) for number in sorted(months))  # no year to trust
        # Built from what was read, never the line itself: BA-007 sends it back and the outbox keeps it.
        words = f"{' y '.join(month_name(number) for number in sorted(months))} {year.group(1)}"
        if len(months) != 1:
            return None, None, words
        month, year_number = months.pop(), int(year.group(1))
        if _is_cut(period, month, year_number):
            return None, None, words  # a cut inside the month is not the month
        return year_number, month, words
    return None


def _read_amount(line: str, *, signed: bool) -> Decimal | None:
    """The line's last figure with a decimal part, a percentage apart; None when not written ``1,234.50``.

    A balance may be negative (``signed``); a total of movements is read as its size.
    """
    line = re.sub(r"\.{3,}", " ", line)  # dot leaders between a label and its figure
    if _LONG_RUN.search(line):
        return None  # a figure this long is no amount, and reading its tail would give a wrong one
    figures = [f for f in _FIGURE.finditer(line) if ("." in f[2] or "," in f[2]) and not f[4]]
    if not figures:
        return None
    last = figures[-1]
    before, digits, after, _ = last.groups()
    if _SPLIT_THOUSANDS.search(line[: last.start()]) and re.fullmatch(r"\d{3}\.\d{2}", digits):
        return None  # written with a space for thousands: the part read would be a wrong amount
    digits = digits.rstrip(".,")
    if not _AMOUNT.fullmatch(digits):
        return None
    amount = Decimal(digits.replace(",", ""))
    if amount >= AMOUNT_LIMIT:
        return None
    negative = (before, after) == ("(", ")") or before in _MINUS or after in _MINUS
    return -amount if signed and negative else amount


def _bare(line: str, label: str) -> bool:
    """True when only a currency word or a figure stands between the label and its figure."""
    first = _FIRST_FIGURE.search(line, len(label))
    between = line[len(label) : first.start() if first else len(line)]
    return re.search(r"(?!pen\b|usd\b|soles\b|dolares\b)[a-z]{3,}", between) is None


def _read_total(lines: Sequence[str], labels: tuple[str, ...], *, signed: bool = False) -> Decimal | None:
    """The amount on the first line of the first label that has one: "total cargos" before "cargos por"."""
    folded = [fold(line) for line in lines]
    summary = next((i for i, line in enumerate(lines) if _MOVEMENT.match(line)), len(lines))
    for label in labels:
        for at, (line, text) in enumerate(zip(lines, folded, strict=True)):
            squeezed = " ".join(text.split())
            if squeezed.startswith(label) and (
                label not in _GENERIC_LABELS or at < summary or _bare(squeezed, label)
            ):
                first = _FIRST_FIGURE.search(squeezed, len(label))
                if first is not None and _other_label_with_figure(squeezed, first.end()):
                    return None  # two labelled figures on one line: the last would belong to the other label
                return _read_amount(line, signed=signed)  # the label's first line decides, as before
    return None


def _unformatted_period(
    lines: Sequence[str],
) -> tuple[int, int, str] | tuple[None, None, str] | None:
    """The period when the format is unknown: a range, else a month, but not both disagreeing."""
    by_range = _range_period(lines)
    by_month = _month_period(lines)
    if (
        by_range is not None
        and by_month is not None
        and by_range[0] is not None
        and by_range[1] is not None
        and by_month[0] is not None
        and by_month[1] is not None
        and (by_range[0], by_range[1]) != (by_month[0], by_month[1])
    ):
        return None
    return by_range if by_range is not None else by_month


def match(text: str, accounts: Sequence[BankAccount]) -> Result:
    """Decide which account and month a statement's text belongs to (D14)."""
    lines = _lines(text)
    candidates = _candidates(lines, accounts)
    currency = _read_currency(lines)
    if not candidates or currency is None:
        return NotStatement()
    same_currency = [a for a in candidates if a.currency == currency]
    if not same_currency:
        return WrongCurrency(candidates[0], currency)
    if len(same_currency) > 1:
        return NotStatement()  # two accounts named in the header: filing under either could be wrong
    account = same_currency[0]
    header = _header(lines)
    if account.format == "month":
        period = _month_period(header)
    elif account.format == "range":
        period = _range_period(header)
    else:
        period = _unformatted_period(header)
    if period is None:
        return NotStatement()
    year, month, period_text = period
    if year is None or month is None:
        return NotOneMonth(account, period_text)
    return Matched(
        account,
        year,
        month,
        _read_total(lines, _IN_LABELS),
        _read_total(lines, _OUT_LABELS),
        _read_total(lines, _CLOSING_LABELS, signed=True),
    )
