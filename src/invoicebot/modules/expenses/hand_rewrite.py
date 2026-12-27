"""Bring the label of a hand-typed row up to date once its expense has an invoice or none (R-G73, E-D868).

The row keeps its pending text until the invoice is filed or marked absent; after that its concept is
the one the expense wants, written by ``book_owner.correct_concept`` so the row's bank line stays on it.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import class_row

from invoicebot.kernel.module_control import Tx
from invoicebot.kernel.storage import SheetValues
from invoicebot.modules.expenses import book, book_owner
from invoicebot.modules.expenses.records import BookRow, Expense
from invoicebot.modules.expenses.settings import BookSettings

#: Who a periodic rewrite is recorded as.
ACTOR = "bot"

_ROWS_SQL = """
    SELECT * FROM expenses_book_rows
    WHERE expense_id = %s AND origin IN ('owner', 'backfill') AND state = 'present'
    ORDER BY id
"""
#: The adopted expenses with a present owner row, to find the ones whose label is stale.
STALE_CANDIDATES_SQL = """
    SELECT DISTINCT b.expense_id FROM expenses_book_rows b
    JOIN expenses_expenses e ON e.id = b.expense_id
    WHERE e.adopted AND e.invoice_state <> 'missing' AND e.state <> 'cancelled'
    AND b.origin IN ('owner', 'backfill') AND b.state = 'present'
"""


def wants_label(expense: Expense) -> bool:
    """Say whether an expense's rows should carry its own label: adopted, with its invoice settled."""
    return expense.adopted and expense.invoice_state != "missing" and expense.state != "cancelled"


async def owner_rows(conn: AsyncConnection[Any], expense_id: int) -> list[BookRow]:
    """Return the present owner rows an expense owns, oldest first."""
    async with conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute(_ROWS_SQL, (expense_id,))
        return await cur.fetchall()


async def rewrite(
    tx: Tx, sheets: SheetValues, settings: BookSettings, expense: Expense, *, actor: str, now: datetime
) -> list[tuple[BookRow, Sequence[int]]]:
    """Write the expense's label into each of its owner rows; return the rows with several equal sheet rows.

    A row no longer on the sheet is marked gone, for the usual notice. Unreachable storage raises
    ``StorageUnavailable``; the next sync retries.
    """
    if not wants_label(expense):
        return []
    target = book.concept_of(expense)
    ambiguous: list[tuple[BookRow, Sequence[int]]] = []
    async with tx() as conn:
        rows = await owner_rows(conn, expense.id)
    for row in rows:
        if row.concept == target:
            continue
        result = await book_owner.correct_concept(
            tx, sheets, settings, book_owner.ConceptCorrection(row.id, target), actor=actor, now=now
        )
        if result.status == "ambiguous":
            ambiguous.append((row, result.candidates))
        elif result.status == "not_found":
            async with tx() as conn:
                await conn.execute("UPDATE expenses_book_rows SET state = 'gone' WHERE id = %s", (row.id,))
    return ambiguous
