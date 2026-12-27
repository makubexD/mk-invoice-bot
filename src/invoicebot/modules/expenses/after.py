"""What follows a person's write once it commits: Drive, the book, and the book's questions (D5, D12)."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import class_row

from invoicebot.channels.base import Button
from invoicebot.kernel import store
from invoicebot.kernel.registry import TaskContext
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.expenses import book, book_owner, drive, expenses, hand_rewrite, names
from invoicebot.modules.expenses.audit import audit_change
from invoicebot.modules.expenses.records import BookRow, ExpensesEnv
from invoicebot.modules.expenses.screens import later_button
from invoicebot.modules.expenses.texts_es import PIECES

logger = logging.getLogger(__name__)

type Job = Callable[[TaskContext], Awaitable[None]]

#: A press of ``gas_row_<book row id>_<sheet row>`` (D12).
ROW_BUTTON = "gas_row_{book_row}_{sheet_row}"
_MAX_ROW_BUTTONS = 9
_ASKED = "book_row_asked"
_REPORTED = "book_row_gone_reported"
_HELD_REPORTED = "book_row_held_reported"
_ACTOR = "bot"

_UNREPORTED_SQL = """
    SELECT * FROM expenses_book_rows b
    WHERE b.state = 'gone' AND NOT EXISTS (
        SELECT 1 FROM k_audit a
        WHERE a.module = 'expenses' AND a.action = %s AND a.detail->>'book_row' = b.id::text
    )
    ORDER BY b.id
"""

_UNREPORTED_HELD_SQL = """
    SELECT * FROM expenses_book_rows b
    WHERE b.origin = 'bot' AND b.state = 'pending' AND EXISTS (
        SELECT 1 FROM k_audit h
        WHERE h.module = 'expenses' AND h.action = %s AND h.detail->>'book_row' = b.id::text
    ) AND NOT EXISTS (
        SELECT 1 FROM k_audit a
        WHERE a.module = 'expenses' AND a.action = %s AND a.detail->>'book_row' = b.id::text
    )
    ORDER BY b.id
"""


def after_message(env: ExpensesEnv, expense_id: int, *, person: str, rewrite: bool) -> Job:
    """Return the job that files the staged files and brings the book up to date (R-G9, R-G15 to R-G17).

    ``person`` is whose message it follows: a row found more than once is asked to them. With ``rewrite``
    the expense's rows are rewritten to its new concept. Unreachable storage ends the job with a warning.
    """

    async def job(task: TaskContext) -> None:
        async with env.lock:
            try:
                await drive.sync_files(task.transaction, env, expense_id)
                await _sync_book(task, env)
                if rewrite:
                    await _rewrite(task, env, expense_id, person)
            except StorageUnavailable:
                logger.warning("expense %s: Drive or the sheet is unavailable; left unfinished", expense_id)
            await report_gone(task)
            await report_held(task)

    return job


def pick_row(env: ExpensesEnv, book_row_id: int, sheet_row: int, *, person: str) -> Job:
    """Return the job that rewrites the sheet row ``person`` picked among identical ones (D12).

    A row already rewritten is left alone, so a second press of the question writes nothing.
    """

    async def job(task: TaskContext) -> None:
        async with env.lock:
            await _pick(task, env, book_row_id, sheet_row, person)

    return job


async def _pick(task: TaskContext, env: ExpensesEnv, book_row_id: int, sheet_row: int, person: str) -> None:
    async with task.transaction() as conn:
        row = await _present_row(conn, book_row_id)
        if row is None or row.expense_id is None:
            return
        target = await book.target_concept(conn, row)
        expense = await expenses.get(conn, row.expense_id)
    if expense is None or row.concept == target:
        return
    try:
        if row.origin == "bot":
            done = await book.rewrite_at(
                task.transaction, env.sheets, env.settings.book, row.id, sheet_row, task.now()
            )
        else:
            done = await _pick_owner(task, env, row, target, sheet_row, person)
    except StorageUnavailable:
        logger.warning("book row %s: the sheet is unavailable; not rewritten", row.id)
        return
    if not done:
        # shortcut: the button keeps the row number it was sent with. A bot row inserted above since then
        # (R-G15) moves the row one down, so a press reports a row that is still in the book as gone, or,
        # of two equal rows, rewrites the twin. Nothing wrong is written: ``rewrite_at`` compares the values.
        async with task.transaction() as conn:
            await _tell_gone(task, conn, row)
        return
    async with task.transaction() as conn:
        if expense.invoice_state == "filed":
            await task.notify(conn, person, "GA-014", doc=expense.invoice_doc, concept=target)
        elif expense.invoice_state == "not_applicable":
            await task.notify(conn, person, "GA-024", concept=target)


async def was_asked(conn: AsyncConnection[Any], book_row_id: int, person: str) -> bool:
    """Say whether GA-022 about this book row was sent to ``person``."""
    cur = await conn.execute(
        "SELECT EXISTS (SELECT 1 FROM k_audit WHERE module = 'expenses' AND action = %s "
        "AND detail->>'book_row' = %s AND detail->>'asked' = %s)",
        (_ASKED, str(book_row_id), person),
    )
    found = await cur.fetchone()
    return bool(found and found[0])


async def _pick_owner(  # one question's answer: the row, its target, the picked row, the asker
    task: TaskContext, env: ExpensesEnv, row: BookRow, target: str, sheet_row: int, person: str
) -> bool:
    """Write the label of an adopted expense's owner row at the sheet row the person picked (R-G73)."""
    result = await book_owner.correct_concept(
        task.transaction,
        env.sheets,
        env.settings.book,
        book_owner.ConceptCorrection(row.id, target, sheet_row),
        actor=person,
        now=task.now(),
    )
    return result.status == "corrected"


async def _present_row(conn: AsyncConnection[Any], book_row_id: int) -> BookRow | None:
    """Return a present row the bot rewrites: its own, or an owner row an adopted expense owns."""
    async with conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute(
            "SELECT b.* FROM expenses_book_rows b LEFT JOIN expenses_expenses e ON e.id = b.expense_id "
            "WHERE b.id = %s AND b.state = 'present' "
            "AND (b.origin = 'bot' OR (b.origin IN ('owner', 'backfill') AND e.adopted))",
            (book_row_id,),
        )
        return await cur.fetchone()


async def _sync_book(task: TaskContext, env: ExpensesEnv) -> None:
    settings = env.settings.book
    await book.append_pending(task.transaction, env.sheets, settings, task.now())
    await book_owner.sync_owner_rows(task.transaction, env.sheets, settings, task.now())


async def _rewrite(task: TaskContext, env: ExpensesEnv, expense_id: int, person: str) -> None:
    result = await book.rewrite_expense(
        task.transaction, env.sheets, env.settings.book, expense_id, task.now()
    )
    for row, found in result.ambiguous:
        await ask_which(task, row, found, person)
    async with task.transaction() as conn:
        expense = await expenses.get(conn, expense_id)
    if expense is not None:
        for row, candidates in await hand_rewrite.rewrite(
            task.transaction, env.sheets, env.settings.book, expense, actor=person, now=task.now()
        ):
            await ask_which(task, row, candidates, person)


def _amount_text(row: BookRow) -> str:
    amounts = ((row.in_pen, "PEN"), (row.out_pen, "PEN"), (row.in_usd, "USD"), (row.out_usd, "USD"))
    return next((names.money(value, code) for value, code in amounts if value is not None), "")


async def _tell_gone(task: TaskContext, conn: AsyncConnection[Any], row: BookRow) -> None:
    await task.notify(
        conn, task.owner, "GA-021", date=row.date_text, concept=row.concept, amount=_amount_text(row)
    )


async def report_gone(task: TaskContext) -> None:
    """Tell the owner once of each row no longer in the book (GA-021).

    The rows come from the database, so one marked gone by a run that then failed is still reported.
    """
    async with task.transaction() as conn:
        async with conn.cursor(row_factory=class_row(BookRow)) as cur:
            await cur.execute(_UNREPORTED_SQL, (_REPORTED,))
            rows = await cur.fetchall()
        for row in rows:
            await _tell_gone(task, conn, row)
            entry = store.AuditEntry(_ACTOR, "expenses", _REPORTED, f"book:{row.id}", {"book_row": row.id})
            await store.audit(conn, task.now(), entry)


def _amount_column(row: BookRow) -> str:
    """Return the sheet column, D to G, that holds the row's amount."""
    amounts = ((row.in_pen, "D"), (row.out_pen, "E"), (row.in_usd, "F"), (row.out_usd, "G"))
    return next((column for value, column in amounts if value is not None), "")


async def report_held(task: TaskContext) -> None:
    """Tell the owner once of each row held after the sheet changed it before its confirmation (GA-056).

    The rows come from the database, so one held by a run that then failed is still reported.
    """
    async with task.transaction() as conn:
        async with conn.cursor(row_factory=class_row(BookRow)) as cur:
            await cur.execute(_UNREPORTED_HELD_SQL, (book.HELD, _HELD_REPORTED))
            rows = await cur.fetchall()
        for row in rows:
            await task.notify(
                conn,
                task.owner,
                "GA-056",
                row=row.sheet_row,
                tab=row.tab,
                code=row.sheet_code,
                column=_amount_column(row),
                date=row.date_text,
                concept=row.concept,
                amount=_amount_text(row),
            )
            entry = store.AuditEntry(
                _ACTOR, "expenses", _HELD_REPORTED, f"book:{row.id}", {"book_row": row.id}
            )
            await store.audit(conn, task.now(), entry)


async def ask_which(task: TaskContext, row: BookRow, found: Sequence[int], person: str) -> None:
    """Ask ``person`` which of the identical rows to rewrite, and record that they were asked (GA-022)."""
    buttons = (
        *(
            Button(
                id=ROW_BUTTON.format(book_row=row.id, sheet_row=number),
                title=task.texts[PIECES["sheet_row"]].format(n=number),
            )
            for number in found[:_MAX_ROW_BUTTONS]
        ),
        later_button(task.texts),
    )
    async with task.transaction() as conn:
        if row.expense_id is None:
            return
        expense = await expenses.get(conn, row.expense_id)
        if expense is None:
            return
        detail = {"book_row": row.id, "asked": person}
        await audit_change(conn, task.now(), _ACTOR, _ASKED, expense.number, detail)
        await task.notify(
            conn,
            person,
            "GA-022",
            buttons=buttons,
            n=len(found),
            date=row.date_text,
            concept=row.concept,
        )
