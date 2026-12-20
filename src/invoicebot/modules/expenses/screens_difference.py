"""Answer a difference between the statement and the book: "Está bien" or "Corregir" (R-G44)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from psycopg import AsyncConnection
from psycopg.rows import class_row

from invoicebot.kernel import store
from invoicebot.kernel.registry import TaskContext
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.expenses import book, book_owner, names, reconcile
from invoicebot.modules.expenses.after import Job
from invoicebot.modules.expenses.records import BookRow, ExpensesEnv
from invoicebot.modules.expenses.settings import Account, ExpenseSettings

_FIXED = "GA-569"
_KEPT = "GA-570"
_STALE = "GA-571"
_RETRY = "GA-572"
_GONE = "GA-576"
_ANSWERED = "difference_answered"


@dataclass(frozen=True)
class _Done:
    """The answer to store for one question and the text that follows it."""

    key: reconcile.DifferenceKey
    row_id: int
    answer: Literal["keep", "fix", "gone"]
    text_id: str
    amount: str | None = None


@dataclass(frozen=True)
class _Target:
    """The open question's line and the book row it was paired with."""

    line: bank_api.StatementLine
    row_id: int
    row: BookRow


def find_account(settings: ExpenseSettings, code: str) -> Account | None:
    """Return the account ``code`` names, or None when it is no longer in the settings (R-G44)."""
    return next((account for account in settings.accounts if account.code == code), None)


def answer(env: ExpensesEnv, key: reconcile.DifferenceKey, *, fix: bool, person: str) -> Job:
    """Return the after-commit job that answers one difference question (R-G44)."""

    async def job(task: TaskContext) -> None:
        async with env.lock:
            await _answer(task, env, key, fix=fix, person=person)

    return job


async def _answer(
    task: TaskContext, env: ExpensesEnv, key: reconcile.DifferenceKey, *, fix: bool, person: str
) -> None:
    code, year, month, nn = key
    async with task.transaction() as conn:
        question = await bank_api.open_difference(conn, code, year, month, nn)
        row = None if question is None else await _book_row(conn, question.row_id)
    if question is None:
        await _reply(task, person, _STALE)
        return
    account = find_account(env.settings, code)
    if account is None:
        await _reply(task, person, _STALE)
        return
    if (
        row is None
        or row.state == "gone"
        # The amount asked about moved to another column since the question was sent.
        or not reconcile.has_side_amount(row, account.currency, question.line.direction)
    ):
        await _finish(task, person, _Done(key, question.row_id, "gone", _GONE))
        return
    target = _Target(question.line, question.row_id, row)
    try:
        outcome, amount = await _change(task, env, account.currency, target, fix=fix, person=person)
    except StorageUnavailable:
        await _reply(task, person, _RETRY)
        return
    if outcome == "not_found":
        await _finish(task, person, _Done(key, question.row_id, "gone", _GONE))
    elif outcome == "corrected":
        answered_fix = fix or amount == question.line.amount
        answer: Literal["keep", "fix"] = "fix" if answered_fix else "keep"
        text_id = _FIXED if answered_fix else _KEPT
        done = _Done(key, question.row_id, answer, text_id, names.money(amount, account.currency))
        await _finish(task, person, done)
    else:
        await _reply(task, person, _RETRY)


async def _change(
    task: TaskContext,
    env: ExpensesEnv,
    currency: str,
    target: _Target,
    *,
    fix: bool,
    person: str,
) -> tuple[book.Correction, Decimal]:
    row, line, now = target.row, target.line, task.now()
    if row.kind == "itf":
        amount = line.amount if fix else reconcile.side_amount(row, currency, line.direction)
        outcome = await book.correct_itf(
            task.transaction,
            env.sheets,
            env.settings.book,
            row.id,
            amount,
            concept=book.ITF_CONFIRMED,
            now=now,
        )
        return outcome, amount
    if not fix:
        return "corrected", reconcile.side_amount(row, currency, line.direction)
    correction = book_owner.AmountCorrection(row.id, line.direction, currency, line.amount)
    outcome = await book_owner.correct_amount(
        task.transaction, env.sheets, env.settings.book, correction, actor=person, now=now
    )
    return outcome, line.amount


async def _finish(task: TaskContext, person: str, done: _Done) -> None:
    code, year, month, nn = done.key
    async with task.transaction() as conn:
        if not await bank_api.answer_difference(conn, code, year, month, nn, done.answer):
            await task.notify(conn, person, _STALE)
            return
        await _audit(conn, task.now(), person, done)
        if done.amount is None:
            await task.notify(conn, person, done.text_id)
        else:
            await task.notify(conn, person, done.text_id, amount=done.amount)


async def _audit(conn: AsyncConnection[Any], now: datetime, person: str, done: _Done) -> None:
    code, year, month, nn = done.key
    detail = {
        "code": code,
        "year": year,
        "month": month,
        "nn": nn,
        "book_row": done.row_id,
        "answer": done.answer,
    }
    entry = store.AuditEntry(person, "expenses", _ANSWERED, f"book:{done.row_id}", detail)
    await store.audit(conn, now, entry)


async def _book_row(conn: AsyncConnection[Any], row_id: int) -> BookRow | None:
    async with conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute("SELECT * FROM expenses_book_rows WHERE id = %s", (row_id,))
        return await cur.fetchone()


async def _reply(task: TaskContext, person: str, text_id: str) -> None:
    async with task.transaction() as conn:
        await task.notify(conn, person, text_id)
