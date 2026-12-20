"""Match a statement's lines to the book's rows (R-G43).

Pure functions over frozen values: no database, no clocks. A line is matched to a row of the same
direction and amount, nearest day first, one row per line and one line per row.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

Direction = Literal["in", "out"]
Kind = Literal["itf", "fee", "other"]

_ITF_WORDS = ("IMPUESTO ITF", "ITF OPERACION")
_FEE_WORDS = ("COMISION", "COM.", "MANT TD", "ENVIO.EST.CTA")
_FEE_ANYWHERE = "MANTENIM"
_MAX_DAYS = 3


@dataclass(frozen=True)
class Line:
    """One statement movement, as read from the file."""

    nn: int
    day: date
    description: str
    direction: Direction
    amount: Decimal


@dataclass(frozen=True)
class Row:
    """One book row a line may match; ``itf`` marks a calculated ITF row."""

    id: int
    day: date
    direction: Direction
    amount: Decimal
    itf: bool


def kind_of(line: Line) -> Kind:
    """Return ``"itf"``, ``"fee"`` or ``"other"`` from the line's wording; only money out counts."""
    if line.direction != "out":
        return "other"
    text = line.description.strip().upper()
    if text.startswith(_ITF_WORDS):
        return "itf"
    if text.startswith(_FEE_WORDS) or _FEE_ANYWHERE in text:
        return "fee"
    return "other"


def match(lines: Sequence[Line], rows: Sequence[Row]) -> dict[int, int]:
    """Return ``{line nn: row id}`` for the pairs assigned greedily, ITF-row pairs first."""
    itf_pairs: list[_Pair] = []
    other_pairs: list[_Pair] = []
    for line in lines:
        for row in rows:
            pair = _pair(line, row)
            if pair is None:
                continue
            target = itf_pairs if row.itf else other_pairs
            target.append(pair)
    chosen: dict[int, int] = {}
    taken_rows: set[int] = set()
    for pair in sorted(itf_pairs) + sorted(other_pairs):
        _assign(pair, chosen, taken_rows)
    return chosen


type _Pair = tuple[tuple[int, date, int, int], int, int]


def _pair(line: Line, row: Row) -> _Pair | None:
    """Return the candidate pair for ``line`` and ``row``, or None when they cannot match."""
    if line.direction != row.direction or line.amount != row.amount:
        return None
    apart = abs((line.day - row.day).days)
    if row.itf:
        if kind_of(line) != "itf" or not 0 <= (line.day - row.day).days <= 1:
            return None
    elif apart > _MAX_DAYS:
        return None
    return (apart, line.day, line.nn, row.id), line.nn, row.id


def _assign(pair: _Pair, chosen: dict[int, int], taken_rows: set[int]) -> None:
    """Assign ``pair`` when its line and row are still free."""
    _, nn, row_id = pair
    if nn in chosen or row_id in taken_rows:
        return
    chosen[nn] = row_id
    taken_rows.add(row_id)
