"""Match a statement's lines to the book's rows (R-G43).

Pure functions over frozen values: no database, no clocks. A line is matched to a row of the same
direction and amount, nearest day first, one row per line and one line per row.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

Direction = Literal["in", "out"]
Kind = Literal["itf", "fee", "other"]

_ITF_WORDS = ("IMPUESTO ITF", "ITF OPERACION")
_FEE_WORDS = ("COMISION", "COM.", "MANT TD", "ENVIO.EST.CTA")
_FEE_ANYWHERE = "MANTENIM"
#: How many days a line may be from the row, or the receipt, it pays (E-D740).
MAX_DAYS = 3
_ITF_MAX_DAYS = 1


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
    plain: bool = True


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


def offer(line: Line, rows: Sequence[Row], days: int) -> list[Row]:
    """E-D824: return the plain non-ITF rows of the line's direction and amount within ``days``.

    Rows are sorted by distance from the line's day, then day, then id.
    """
    candidates = [
        row
        for row in rows
        if not row.itf
        and row.plain
        and row.direction == line.direction
        and row.amount == line.amount
        and abs((line.day - row.day).days) <= days
    ]
    return sorted(candidates, key=lambda row: (abs((line.day - row.day).days), row.day, row.id))


#: How many days after its receipt the bank may charge one that registered by itself (R-G81).
BANK_DAYS = 4


def bank_day_links(lines: Sequence[Line], rows: Sequence[Row], registered: Collection[int]) -> dict[int, int]:
    """R-G81: return ``{line nn: row id}`` for each automatic receipt's row with one line and no rival.

    ``registered`` holds the ids of the rows of expenses a receipt from abroad registered by itself. A row
    of those pairs with a money-out line of its amount that is 0 to ``BANK_DAYS`` days after it, when that
    is the only such line and the line has no other row of its amount within that many days of it, before or
    after (a row dated after the line could be the one it pays). A line one day BEFORE the row is a
    second candidate too (the receipt's day may be the UTC day after the local charge), so it pairs nothing.
    Two candidates on either side pair nothing here: R-G43's ordinary pass and R-G44's question handle
    them as they do today.
    """
    chosen: dict[int, int] = {}
    for row in rows:
        if row.id not in registered or row.itf or not row.plain or row.direction != "out":
            continue
        # A line a day BEFORE the row counts too: the receipt's day may be the UTC day after the local charge.
        near = [line for line in lines if _charged_after(line, row, before=1)]
        if len(near) != 1 or not _charged_after(near[0], row):
            continue
        rivals = [other for other in rows if not other.itf and other.plain and _in_window(near[0], other)]
        if len(rivals) == 1:
            chosen[near[0].nn] = row.id
    return chosen


def _in_window(line: Line, row: Row) -> bool:
    """Tell whether ``row`` has the line's direction and amount and is within 4 days of it, on either side."""
    return (
        row.direction == line.direction
        and row.amount == line.amount
        and abs((line.day - row.day).days) <= BANK_DAYS
    )


def _charged_after(line: Line, row: Row, *, before: int = 0) -> bool:
    """Tell whether ``line`` is an ordinary line of the row's direction and amount, 0 to 4 days after it.

    With ``before`` the window starts that many days earlier, to count a line that could be the row's too.
    """
    return (
        kind_of(line) == "other"
        and line.direction == row.direction
        and line.amount == row.amount
        and -before <= (line.day - row.day).days <= BANK_DAYS
    )


def within_auto_window(a: date, b: date) -> bool:
    """E-D824: tell whether two days are within the 3-day automatic-link window (E-D740)."""
    return abs((a - b).days) <= MAX_DAYS


type _Pair = tuple[tuple[int, date, int, int], int, int]


def _pair(line: Line, row: Row) -> _Pair | None:
    """Return the candidate pair for ``line`` and ``row``, or None when they cannot match."""
    if line.direction != row.direction or line.amount != row.amount:
        return None
    apart = abs((line.day - row.day).days)
    if row.itf:
        if kind_of(line) != "itf" or not 0 <= (line.day - row.day).days <= 1:
            return None
    elif apart > MAX_DAYS:
        return None
    return (apart, line.day, line.nn, row.id), line.nn, row.id


def _assign(pair: _Pair, chosen: dict[int, int], taken_rows: set[int]) -> None:
    """Assign ``pair`` when its line and row are still free."""
    _, nn, row_id = pair
    if nn in chosen or row_id in taken_rows:
        return
    chosen[nn] = row_id
    taken_rows.add(row_id)


def differences(lines: Sequence[Line], rows: Sequence[Row], matched: Mapping[int, int]) -> dict[int, int]:
    """Return ``{line nn: row id}`` for the unmatched lines and rows that differ (R-G44)."""
    taken_lines = set(matched)
    taken_rows = set(matched.values())
    chosen = _pair_itf(lines, rows, taken_lines, taken_rows)
    chosen.update(_pair_others(lines, rows, taken_lines, taken_rows))
    return chosen


def _pair_itf(
    lines: Sequence[Line],
    rows: Sequence[Row],
    taken_lines: set[int],
    taken_rows: set[int],
) -> dict[int, int]:
    """Pair each ITF row with its unique nearest ITF line, then resolve lines to rows."""
    free_lines = [line for line in lines if line.nn not in taken_lines and kind_of(line) == "itf"]
    picks: dict[int, tuple[int, int]] = {}
    for row in rows:
        if row.id in taken_rows or not row.itf:
            continue
        nearest = _nearest_itf(row, free_lines)
        if nearest is None:
            continue
        distance, nn = nearest
        candidate = (distance, row.id)
        if nn not in picks or candidate < picks[nn]:
            picks[nn] = candidate
    chosen: dict[int, int] = {}
    for nn, (_, row_id) in picks.items():
        chosen[nn] = row_id
        taken_rows.add(row_id)
    return chosen


def _nearest_itf(row: Row, lines: Sequence[Line]) -> tuple[int, int] | None:
    """Return ``(distance, nn)`` of the unique nearest line, or None when absent or tied."""
    matches: list[tuple[int, int]] = []
    for line in lines:
        distance = (line.day - row.day).days
        if line.direction == row.direction and 0 <= distance <= _ITF_MAX_DAYS:
            matches.append((distance, line.nn))
    if not matches:
        return None
    nearest = min(distance for distance, _ in matches)
    closest = [(distance, nn) for distance, nn in matches if distance == nearest]
    return closest[0] if len(closest) == 1 else None


def _group_by_day_direction(
    lines: Sequence[Line], taken: set[int]
) -> dict[tuple[date, Direction], list[Line]]:
    """Group the free other lines by day and direction."""
    groups: dict[tuple[date, Direction], list[Line]] = {}
    for line in lines:
        if line.nn not in taken and kind_of(line) == "other":
            groups.setdefault((line.day, line.direction), []).append(line)
    return groups


def _group_rows_by_day_direction(
    rows: Sequence[Row], taken: set[int]
) -> dict[tuple[date, Direction], list[Row]]:
    """Group the free plain non-ITF rows by day and direction."""
    groups: dict[tuple[date, Direction], list[Row]] = {}
    for row in rows:
        if row.id not in taken and not row.itf and row.plain:
            groups.setdefault((row.day, row.direction), []).append(row)
    return groups


def _pair_others(
    lines: Sequence[Line],
    rows: Sequence[Row],
    taken_lines: set[int],
    taken_rows: set[int],
) -> dict[int, int]:
    """Pair a lone other line with a lone plain non-ITF row of the same day and direction."""
    line_groups = _group_by_day_direction(lines, taken_lines)
    row_groups = _group_rows_by_day_direction(rows, taken_rows)
    chosen: dict[int, int] = {}
    for key in sorted(line_groups):
        group_lines = line_groups[key]
        candidates = [row for row in row_groups.get(key, ()) if row.id not in taken_rows]
        if len(group_lines) != 1 or len(candidates) != 1:
            continue
        row = candidates[0]
        chosen[group_lines[0].nn] = row.id
        taken_rows.add(row.id)
    return chosen
