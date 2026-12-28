"""Compare sheet lines with database lines for one month; pure, no I/O."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from invoicebot.modules.expenses.names import doc_key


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


@dataclass(frozen=True)
class InventoryFile:
    """One inventory file whose document key can be matched against a row."""

    drive_id: str
    serie_numero: str | None
    year: int
    month: int


@dataclass(frozen=True)
class DocRow:
    """One database row that may cite a file's document key."""

    id: int
    parsed_doc: str | None


@dataclass(frozen=True)
class Orphans:
    """Files with no matching row, and rows with no matching file."""

    files_without_row: list[InventoryFile]
    rows_without_file: list[DocRow]


def compare_files(
    files: Sequence[InventoryFile],
    rows: Sequence[DocRow],
    *,
    other_files: Sequence[InventoryFile] = (),
    other_rows: Sequence[DocRow] = (),
) -> Orphans:
    """Match files to rows by ``serie_numero``; files without one are ignored.

    ``files`` and ``rows`` are the month under check; ``other_files`` and ``other_rows`` are those of every
    other month, used only to find a match: an order is often filed or paid in a later month (R-9.16).
    """
    keyed_files = [(file, doc_key(file.serie_numero)) for file in files if file.serie_numero is not None]
    # shortcut: two suppliers sharing a number share a key
    row_docs = {doc_key(row.parsed_doc) for row in (*rows, *other_rows) if row.parsed_doc is not None}
    file_docs = {key for _, key in keyed_files}
    file_docs.update(doc_key(file.serie_numero) for file in other_files if file.serie_numero is not None)

    files_without_row = [file for file, key in keyed_files if key not in row_docs]
    rows_without_file = [
        row for row in rows if row.parsed_doc is not None and doc_key(row.parsed_doc) not in file_docs
    ]
    return Orphans(files_without_row, rows_without_file)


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
