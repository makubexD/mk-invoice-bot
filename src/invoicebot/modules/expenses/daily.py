"""The daily work: the owner's book, the invoices that arrived and what is missing (R-G17, R-G20, R-G21)."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel.log import error_where
from invoicebot.kernel.notices import SUMMARY, route_of, send_notice
from invoicebot.kernel.registry import PendingItem, SummaryLine, SummaryScope, TaskContext
from invoicebot.kernel.storage import StorageRefused, StorageUnavailable
from invoicebot.modules.expenses import after, book_owner, invoices, queries, rights, screens
from invoicebot.modules.expenses.format import cut, document_word
from invoicebot.modules.expenses.records import ExpensesEnv
from invoicebot.modules.expenses.texts_es import PIECES

logger = logging.getLogger(__name__)

_MAX_LINES = 10
#: The kernel's notice type of the reminder; its route says how it goes out (R-Q3).
_NOTICE = "expenses_missing"


@dataclass(frozen=True)
class DailyRun:
    """How the daily run went: whether the book was read, and whether nothing was left undone."""

    read: bool
    complete: bool


async def read_book(env: ExpensesEnv, task: TaskContext) -> DailyRun:
    """Read the owner's book rows into the database, holding the folder lock; say if the read was usable."""
    read = False
    complete = True
    async with env.lock:
        try:
            synced = await book_owner.sync_owner_rows(
                task.transaction, env.sheets, env.settings.book, task.now()
            )
            read = not synced.skipped
            if synced.skipped:
                logger.warning("expenses daily: an append is unfinished; the month check waits")
        except (StorageRefused, StorageUnavailable) as err:
            logger.warning(
                "expenses daily: the book could not be read (%s at %s)", type(err).__name__, error_where(err)
            )
            complete = False
        await after.report_gone(task)
    return DailyRun(read, complete)


async def run(env: ExpensesEnv, task: TaskContext) -> DailyRun:
    """Read the owner's rows, file what arrived, then remind; no unreachable service stops the reminder.

    ``read`` is False when the book could not be read or the read waited for an unfinished append; only
    the first of those, like an unreachable mailbox or Drive, leaves the run incomplete.
    """
    outcome = await read_book(env, task)
    searched = await invoices.run(env, task)
    await _remind(task)
    return DailyRun(outcome.read, outcome.complete and searched)


async def _remind(task: TaskContext) -> None:
    """Send GA-018 on the ``now`` route: each creator their own expenses, the owner all of them."""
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

        async def queue(person: str) -> None:
            rows = lists[person]
            await task.notify(
                conn, person, "GA-018", buttons=see_pending, n=len(rows), lines=_lines(rows, task.texts)
            )

        await send_notice(task.settings, _NOTICE, lists, queue)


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


async def _summarised(conn: AsyncConnection[Any], scope: SummaryScope) -> list[queries.PendingRow]:
    """Return what the daily summary covers: nothing unless the route is ``summary`` (R-Q3, R-Q5)."""
    if route_of(scope.settings, _NOTICE) != SUMMARY:
        return []
    # R-Q5: only what the person created, unlike the lists of the module, which add what they cover.
    own = queries.Scope(scope.everyone, frozenset({scope.person}))
    return await queries.pending(conn, own, limit=None)


class MissingSummary:
    """The expenses that lack a document, as the kernel's summary source (R-Q5)."""

    async def lines(self, conn: AsyncConnection[Any], scope: SummaryScope) -> Sequence[SummaryLine]:
        """Return GA-039, GA-040 for a single expense, or nothing."""
        count = len(await _summarised(conn, scope))
        if not count:
            return ()
        return (SummaryLine("GA-040") if count == 1 else SummaryLine("GA-039", {"n": count}),)

    async def pending(self, conn: AsyncConnection[Any], scope: SummaryScope) -> Sequence[PendingItem]:
        """Return one row per expense, opening its card."""
        return [
            PendingItem(row.number, screens.button(f"card_{row.expense_id}", row.number).id)
            for row in await _summarised(conn, scope)
        ]
