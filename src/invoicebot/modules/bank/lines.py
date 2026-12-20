"""Reads a statement's movement lines and checks them against its summary totals (R-G42).

Pure functions over the statement's text; the PDF itself is opened elsewhere.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Literal

AMOUNT_LIMIT = Decimal(10**12)  # what numeric(14,2) columns hold (R-G42)

Direction = Literal["in", "out"]
Figure = Literal["in", "out", "closing", "movements"]


@dataclass(frozen=True)
class Line:
    """One movement: a day, a description, a direction and a positive amount."""

    day: date
    description: str = field(repr=False)
    direction: Direction
    amount: Decimal = field(repr=False)


@dataclass(frozen=True)
class Read:
    """The lines read and the totals they were checked against; ``closing`` is signed."""

    lines: tuple[Line, ...] = field(repr=False)
    total_in: Decimal
    total_out: Decimal
    closing: Decimal


@dataclass(frozen=True)
class Mismatch:
    """The lines do not add up to the statement's summary figure."""

    figure: Figure
    lines_sum: Decimal
    statement_sum: Decimal


@dataclass(frozen=True)
class Unreadable:
    """No trustworthy summary and set of movement lines could be read."""


_AMOUNT = r"(?:(?:\d{1,3}(?:,\d{3})*)?\.\d{2}|\d+\.\d{2})"
_MAX_CHARS = 500
_MAX_LINES = 5000
_DESCRIPTION_MAX = 200
_ZERO = Decimal("0")

_MOVE_A = re.compile(
    r"^\s*(?P<day>\d{2})-(?P<month>\d{2})\s+(?P<description>\S(?:.*?\S)?)\s+"
    rf"(?P<amount>{_AMOUNT})(?P<dash>-?)\s+(?:{_AMOUNT})-?\s*$"
)
_MOVE_B = re.compile(
    r"^\s*(?P<day>\d{2})/(?P<month>\d{2})\s+\d{2}/\d{2}\s+(?P<description>\S(?:.*?\S)?)\s+"
    rf"(?P<sign>-?)(?P<amount>{_AMOUNT})\s+-?(?:{_AMOUNT})\s*$"
)
_TOKEN_A = re.compile(rf"{_AMOUNT}-?")
_TOKEN_B = re.compile(rf"-?{_AMOUNT}")
_SUMMARY_A = 9
_SUMMARY_B = 10

Movement = Callable[[str, int, int], Line | None]


def _amount(digits: str) -> Decimal:
    return Decimal(digits.replace(",", ""))


def _signed_figure(token: str, *, trailing: bool) -> Decimal:
    if trailing:
        negative, digits = token.endswith("-"), token.removesuffix("-")
    else:
        negative, digits = token.startswith("-"), token.removeprefix("-")
    value = _amount(digits)
    return -value if negative else value


def _description(text: str) -> str:
    spaced = "".join(" " if char.isspace() else char for char in text)
    printable = "".join(char for char in spaced if char.isprintable())
    return " ".join(printable.split())[:_DESCRIPTION_MAX]


def _bounded(value: Decimal) -> Decimal:
    """Raise ``ValueError`` when a total cannot fit the ``numeric(14,2)`` columns."""
    if abs(value) >= AMOUNT_LIMIT:
        raise ValueError("total beyond numeric(14,2)")
    return value


def _resolve_date(day: int, line_month: int, year: int, statement_month: int) -> date:
    previous = 12 if statement_month == 1 else statement_month - 1
    if line_month not in (statement_month, previous):
        raise ValueError("movement month outside the statement's period")
    line_year = year - 1 if statement_month == 1 and line_month == 12 else year
    return date(line_year, line_month, day)


def _line_a(line: str, year: int, month: int) -> Line | None:
    match = _MOVE_A.match(line)
    if match is None:
        return None
    day = _resolve_date(int(match["day"]), int(match["month"]), year, month)
    direction: Direction = "out" if match["dash"] else "in"
    return Line(day, _description(match["description"]), direction, _amount(match["amount"]))


def _line_b(line: str, year: int, month: int) -> Line | None:
    match = _MOVE_B.match(line)
    if match is None:
        return None
    day = _resolve_date(int(match["day"]), int(match["month"]), year, month)
    direction: Direction = "out" if match["sign"] else "in"
    return Line(day, _description(match["description"]), direction, _amount(match["amount"]))


def _movements(lines: Sequence[str], parse: Movement, year: int, month: int) -> tuple[Line, ...] | None:
    found: list[Line] = []
    for line in lines:
        parsed = parse(line, year, month)
        if parsed is None:
            continue
        if abs(parsed.amount) >= AMOUNT_LIMIT or len(found) >= _MAX_LINES:
            return None
        found.append(parsed)
    return tuple(found)


def _figures(line: str, count: int, *, trailing: bool) -> list[Decimal] | None:
    tokens = line.split()
    if len(tokens) != count:
        return None
    token_pattern = _TOKEN_A if trailing else _TOKEN_B
    if not all(token_pattern.fullmatch(token) for token in tokens):
        return None
    return [_signed_figure(token, trailing=trailing) for token in tokens]


def _summary(lines: Sequence[str]) -> tuple[str, list[Decimal]] | None:
    seen_a: dict[tuple[Decimal, ...], list[Decimal]] = {}
    seen_b: dict[tuple[Decimal, ...], list[Decimal]] = {}
    for line in lines:
        figures_a = _figures(line, _SUMMARY_A, trailing=True)
        if figures_a is not None:
            seen_a.setdefault(tuple(figures_a), figures_a)
            continue
        figures_b = _figures(line, _SUMMARY_B, trailing=False)
        if figures_b is not None:
            seen_b.setdefault(tuple(figures_b), figures_b)
    if bool(seen_a) == bool(seen_b):
        return None
    if len(seen_a) + len(seen_b) != 1:
        return None
    if seen_a:
        return "a", next(iter(seen_a.values()))
    return "b", next(iter(seen_b.values()))


def _result_a(lines: tuple[Line, ...], figures: list[Decimal]) -> Read | Mismatch:
    total_in = _bounded(abs(figures[1]) + abs(figures[2]) + abs(figures[5]))
    total_out = _bounded(abs(figures[3]) + abs(figures[4]) + abs(figures[6]))
    lines_in = _bounded(sum((line.amount for line in lines if line.direction == "in"), _ZERO))
    if lines_in != total_in:
        return Mismatch("in", lines_in, total_in)
    lines_out = _bounded(sum((line.amount for line in lines if line.direction == "out"), _ZERO))
    if lines_out != total_out:
        return Mismatch("out", lines_out, total_out)
    return Read(lines, total_in, total_out, figures[7])


def _result_b(lines: tuple[Line, ...], figures: list[Decimal]) -> Read | Mismatch:
    total_in = _bounded(sum((line.amount for line in lines if line.direction == "in"), _ZERO))
    total_out = _bounded(sum((line.amount for line in lines if line.direction == "out"), _ZERO))
    closing = _bounded(figures[0] + total_in - total_out)
    if closing != figures[9]:
        return Mismatch("closing", closing, figures[9])
    columns = _bounded(sum((abs(figure) for figure in figures[1:9]), _ZERO))
    if columns != total_in + total_out:
        return Mismatch("movements", total_in + total_out, columns)
    return Read(lines, total_in, total_out, figures[9])


def read(text: str, year: int, month: int) -> Read | Mismatch | Unreadable:
    """Read the movement lines and check them against the summary line (R-G42)."""
    try:
        kept = [line for line in text.splitlines() if len(line) <= _MAX_CHARS]
        summary = _summary(kept)
        if summary is None:
            return Unreadable()
        layout, figures = summary
        if any(abs(figure) >= AMOUNT_LIMIT for figure in figures):
            return Unreadable()
        parse = _line_a if layout == "a" else _line_b
        found = _movements(kept, parse, year, month)
        if found is None:
            return Unreadable()
        return _result_a(found, figures) if layout == "a" else _result_b(found, figures)
    except (ValueError, InvalidOperation):
        return Unreadable()
