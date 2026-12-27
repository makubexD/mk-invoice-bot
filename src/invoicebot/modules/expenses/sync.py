"""The periodic retry of what a message's own job could not finish (R-G9, R-G15 to R-G18, R-G37).

Each function it calls commits step by step and skips what is already done, so a run writes nothing twice.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel import store
from invoicebot.kernel.log import error_where
from invoicebot.kernel.registry import TaskContext, TaskDegraded
from invoicebot.kernel.storage import StorageRefused, StorageUnavailable
from invoicebot.modules.expenses import (
    after,
    book,
    book_owner,
    copy,
    drive,
    expenses,
    generated,
    hand_rewrite,
    itf,
    reconcile,
    rights,
    unknown,
)
from invoicebot.modules.expenses.records import BookRow, Expense, ExpensesEnv

logger = logging.getLogger(__name__)

_UNFILED_SQL = """
    SELECT id, number FROM expenses_expenses e
    WHERE e.folder_id IS NULL OR EXISTS (
        SELECT 1 FROM expenses_documents d
        WHERE d.expense_id = e.id AND d.file_id IS NULL AND d.file_name IS NOT NULL
    ) OR (e.folder_suffixed AND e.invoice_state <> 'missing')
    ORDER BY id
"""

_PRESENT_SQL = """
    SELECT expense_id, concept FROM expenses_book_rows
    WHERE origin = 'bot' AND state = 'present' AND expense_id IS NOT NULL
    ORDER BY id
"""

_ARCHIVE_ACTION = "old_book_archive_started"
_ARCHIVE_SUBJECT = "old_book"

_ARCHIVE_STARTED_SQL = """
    SELECT 1 FROM k_audit
    WHERE module = 'expenses' AND action = %s AND subject = %s
    LIMIT 1
"""

_LAST_CHECK_SQL = """
    SELECT result->'books'->>'match' FROM expenses_checks
    ORDER BY ran_at DESC, id DESC LIMIT 1
"""


async def run(env: ExpensesEnv, task: TaskContext, *, itf_on: bool = False) -> None:
    """File what is staged, bring the book and its copy up to date and send the questions that follow.

    With ``itf_on`` and the owner sync done, the calculated ITF rows are also written or corrected
    (R-G41). Stale rows are rewritten only once the owner sync has run, since a rewrite writes at
    stored places. Unreachable storage leaves the rest for the next run; a refusal skips only what was
    refused.

    Raises:
        TaskDegraded: storage was unavailable or refused something, after everything else was done.
    """
    refused: list[str] = []
    unavailable = False
    async with env.lock:
        if env.settings.book.old_book_archived and not await _archive_allowed(task):
            logger.error(
                "expenses sync: old_book_archived is on but the last monthly check that compared the "
                "books did not match; set it to false until a check matches. Nothing was synced"
            )
            raise TaskDegraded("old book archived without a matched check")
        try:
            await _file_staged(env, task, refused)
            synced = await _sync_book(env, task, refused)
            if synced:
                if itf_on:
                    await _sync_itf(env, task, refused)
                    await _match_statements(env, task, refused)
                await _rewrite_stale(env, task, refused)
            await _copy_book(env, task, refused)
            await _generate_book(env, task, refused)
        except StorageUnavailable as err:
            unavailable = True
            logger.warning(
                "expenses sync: Drive or the sheet is unavailable (%s at %s); left for the next run",
                type(err).__name__,
                error_where(err),
            )
        await after.report_gone(task)
        await after.report_held(task)
    if unavailable or refused:
        raise TaskDegraded("storage unavailable" if unavailable else f"{len(refused)} step(s) refused")


async def _archive_allowed(task: TaskContext) -> bool:
    """Return whether the old book archive may start, writing its audit once (E-D800).

    Once the "old_book_archive_started" audit row exists the old book is archived and GA-030 is no
    longer computed, so later checks carry no "books" key and the run is allowed without reading
    them. Before that row exists, the newest monthly check must be one that compared the books and
    matched; a newer check that skipped the comparison does not count. The audit is written in the
    same transaction as the check, so only the first allowed run records it.
    """
    async with task.transaction() as conn:
        if await _archive_started(conn):
            return True
        if not await _books_check_matched(conn):
            return False
        await store.audit(
            conn,
            task.now(),
            store.AuditEntry("bot", "expenses", _ARCHIVE_ACTION, _ARCHIVE_SUBJECT, {}),
        )
    return True


async def _archive_started(conn: AsyncConnection[Any]) -> bool:
    cur = await conn.execute(_ARCHIVE_STARTED_SQL, (_ARCHIVE_ACTION, _ARCHIVE_SUBJECT))
    return await cur.fetchone() is not None


async def _books_check_matched(conn: AsyncConnection[Any]) -> bool:
    cur = await conn.execute(_LAST_CHECK_SQL)
    row = await cur.fetchone()
    return row is not None and row[0] == "true"


@contextmanager
def _skipping_refused(what: str, refused: list[str]) -> Iterator[None]:
    try:
        yield
    except StorageRefused as err:
        refused.append(what)
        logger.warning(
            "expenses sync: %s refused (%s at %s); skipped", what, type(err).__name__, error_where(err)
        )


async def _file_staged(env: ExpensesEnv, task: TaskContext, refused: list[str]) -> None:
    async with task.transaction() as conn:
        unfiled = await (await conn.execute(_UNFILED_SQL)).fetchall()
    for expense_id, number in unfiled:
        with _skipping_refused(number, refused):
            await drive.sync_files(task.transaction, env, expense_id)


async def _sync_book(env: ExpensesEnv, task: TaskContext, refused: list[str]) -> bool:
    with _skipping_refused("the book append", refused):
        await book.append_pending(task.transaction, env.sheets, env.settings.book, task.now())
    owner_sync: book_owner.OwnerSync | None = None
    with _skipping_refused("the book read", refused):
        owner_sync = await book_owner.sync_owner_rows(
            task.transaction, env.sheets, env.settings.book, task.now()
        )
    return owner_sync is not None and not owner_sync.skipped


async def _sync_itf(env: ExpensesEnv, task: TaskContext, refused: list[str]) -> None:
    with _skipping_refused("the ITF rows", refused):
        if await itf.refresh(env, task):
            await book.append_pending(task.transaction, env.sheets, env.settings.book, task.now())


async def _match_statements(env: ExpensesEnv, task: TaskContext, refused: list[str]) -> None:
    with _skipping_refused("the statement matching", refused):
        await reconcile.run(env, task)
    with _skipping_refused("the fee rows append", refused):
        await book.append_pending(task.transaction, env.sheets, env.settings.book, task.now())
    with _skipping_refused("the unknown lines", refused):
        await unknown.run(env, task)


async def _copy_book(env: ExpensesEnv, task: TaskContext, refused: list[str]) -> None:
    with _skipping_refused("the accountants' copy", refused):
        await copy.refresh(
            task.transaction,
            env.sheets,
            env.settings.book,
            env.settings.book_totals,
            env.settings.accountants_copy,
            task.now(),
        )


async def _generate_book(env: ExpensesEnv, task: TaskContext, refused: list[str]) -> None:
    if env.settings.generated_book is None:
        return
    with _skipping_refused("the generated book", refused):
        await generated.refresh(task.transaction, env.sheets, env.settings.generated_book, task.now())


async def _stale(task: TaskContext) -> list[Expense]:
    """Return the expenses with a present row whose concept is no longer theirs."""
    stale: dict[int, Expense] = {}
    async with task.transaction() as conn:
        for expense_id, concept in await (await conn.execute(_PRESENT_SQL)).fetchall():
            expense = await expenses.get(conn, expense_id)
            if expense is not None and concept != book.concept_of(expense):
                stale[expense_id] = expense
        for (expense_id,) in await (await conn.execute(hand_rewrite.STALE_CANDIDATES_SQL)).fetchall():
            expense = await expenses.get(conn, expense_id)
            rows = [] if expense is None else await hand_rewrite.owner_rows(conn, expense_id)
            if expense is not None and any(row.concept != book.concept_of(expense) for row in rows):
                stale[expense_id] = expense
    return list(stale.values())


async def _rewrite_stale(env: ExpensesEnv, task: TaskContext, refused: list[str]) -> None:
    for expense in await _stale(task):
        with _skipping_refused(expense.number, refused):
            result = await book.rewrite_expense(
                task.transaction, env.sheets, env.settings.book, expense.id, task.now()
            )
            for row, found in result.ambiguous:
                await _ask_creator(task, expense, row, found)
            for row, candidates in await hand_rewrite.rewrite(
                task.transaction,
                env.sheets,
                env.settings.book,
                expense,
                actor=hand_rewrite.ACTOR,
                now=task.now(),
            ):
                await _ask_creator(task, expense, row, candidates)


async def _ask_creator(task: TaskContext, expense: Expense, row: BookRow, found: Sequence[int]) -> None:
    """Ask the creator, else the owner, once per book row and person (D3)."""
    async with task.transaction() as conn:
        holders = await task.holders(conn, rights.AREA)
        person = expense.created_by if expense.created_by in holders else task.owner
        asked = await after.was_asked(conn, row.id, person)
    if not asked:
        await after.ask_which(task, row, found, person)
