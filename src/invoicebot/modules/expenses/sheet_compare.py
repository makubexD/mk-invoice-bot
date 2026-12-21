"""Compare sheet lines with database lines for one month; pure, no I/O."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal


@dataclass(frozen=True)
class SheetLine:
    """One row of the old ``Gastos`` or ``Movimientos RK`` sheet."""

    tab: str
    sheet_row: int
    row_date: date
    concept: str
    amount: Decimal
    currency: str


@dataclass(frozen=True)
class DbLine:
    """One database row the sheet lines are compared against."""

    id: int
    row_date: date
    concept: str
    amount: Decimal
    currency: str


@dataclass(frozen=True)
class Comparison:
    """Lines found on one side only, and pairs whose amounts differ."""

    only_in_sheet: list[SheetLine]
    only_in_db: list[DbLine]
    amount_differs: list[tuple[SheetLine, DbLine]]


def _normalize_concept(concept: str) -> str:
    return " ".join(concept.casefold().split())


def _key(row_date: date, concept: str, currency: str) -> tuple[date, str, str]:
    return (row_date, _normalize_concept(concept), currency)


def compare_lines(sheet: Sequence[SheetLine], db: Sequence[DbLine]) -> Comparison:
    """Pair sheet and db lines by (date, normalized concept, currency), one-to-one in order."""
    by_key: dict[tuple[date, str, str], deque[tuple[int, DbLine]]] = defaultdict(deque)
    for db_index, db_line in enumerate(db):
        by_key[_key(db_line.row_date, db_line.concept, db_line.currency)].append((db_index, db_line))

    only_in_sheet: list[SheetLine] = []
    amount_differs: list[tuple[SheetLine, DbLine]] = []
    used: set[int] = set()
    for sheet_line in sheet:
        candidates = by_key.get(_key(sheet_line.row_date, sheet_line.concept, sheet_line.currency))
        if not candidates:
            only_in_sheet.append(sheet_line)
            continue
        db_index, db_line = candidates.popleft()
        used.add(db_index)
        if sheet_line.amount != db_line.amount:
            amount_differs.append((sheet_line, db_line))

    only_in_db = [db_line for db_index, db_line in enumerate(db) if db_index not in used]
    return Comparison(only_in_sheet, only_in_db, amount_differs)
