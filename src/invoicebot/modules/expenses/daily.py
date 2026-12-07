"""The daily read of the owner's book and the search for invoices and the reminder (R-G17, R-G20, R-G21)."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence

from invoicebot.kernel.registry import TaskContext
from invoicebot.kernel.storage import StorageRefused, StorageUnavailable
from invoicebot.modules.expenses import after, book_owner, invoices, queries, rights, screens
from invoicebot.modules.expenses.format import cut, document_word
from invoicebot.modules.expenses.records import ExpensesEnv
from invoicebot.modules.expenses.texts_es import PIECES

logger = logging.getLogger(__name__)

_MAX_LINES = 10


async def run(env: ExpensesEnv, task: TaskContext) -> bool:
    """Read the owner's rows, file what arrived, then remind; no unreachable service stops the reminder.

    Returns whether the database now holds the book's rows: False when the book could not be read or the
    read waited for an unfinished append.
    """
    read = False
    async with env.lock:
        try:
            synced = await book_owner.sync_owner_rows(
                task.transaction, env.sheets, env.settings.book, task.now()
            )
            read = not synced.skipped
            if synced.skipped:
                logger.warning("expenses daily: an append is unfinished; the month check waits")
        except (StorageRefused, StorageUnavailable):
            logger.warning("expenses daily: the book could not be read")
        await after.report_gone(task)
    await invoices.run(env, task)
    await _remind(task)
    return read


async def _remind(task: TaskContext) -> None:
    """Send GA-018 to each creator with their own expenses and to the owner with all of them."""
    async with task.transaction() as conn:
        by_creator = await queries.missing_by_creator(conn)
        if not by_creator:
            return
        holders = await task.holders(conn, rights.AREA)
        lists = {person: rows for person, rows in by_creator.items() if person in holders}
        lists[task.owner] = sorted(
            (row for rows in by_creator.values() for row in rows),
            key=lambda row: (row.created_at, row.expense_id),
        )
        see_pending = (screens.button("pending", task.texts[PIECES["see_pending"]]),)
        for person, rows in lists.items():
            await task.notify(
                conn, person, "GA-018", buttons=see_pending, n=len(rows), lines=_lines(rows, task.texts)
            )


def _lines(rows: Sequence[queries.PendingRow], texts: Mapping[str, str]) -> str:
    lines = [
        texts[PIECES["missing_line"]].format(
            number=row.number,
            vendor=cut(row.short_name),
            documents=", ".join(cut(document_word(name, texts)) for name in row.missing),
        )
        for row in rows[:_MAX_LINES]
    ]
    if len(rows) > _MAX_LINES:
        lines.append(texts[PIECES["and_more"]].format(n=len(rows) - _MAX_LINES))
    return "\n".join(lines)
