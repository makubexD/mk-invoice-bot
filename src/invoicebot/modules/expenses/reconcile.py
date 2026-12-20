"""Match each read statement's lines to the book and send the summary (R-G43)."""

from __future__ import annotations

import logging
from calendar import monthrange
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import class_row

from invoicebot.kernel.registry import TaskContext
from invoicebot.kernel.storage import StorageRefused
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.expenses import book, matching, names
from invoicebot.modules.expenses.records import BookRow, ExpensesEnv
from invoicebot.modules.expenses.settings import Account

logger = logging.getLogger(__name__)

Conn = AsyncConnection[Any]

#: How many days before and after the statement's month a book row may be dated to match.
_DAYS = 3
_HEADER = "GA-561"
_ITF_ONE = "GA-562"
_ITF_MANY = "GA-563"
_FEES = "GA-564"
_LEFT = "GA-565"
#: The generic body holder of the summary's optional lines.
_BODY = "GA-037"


class _NotSaved(Exception):
    """The statement was already matched or gone; the transaction is rolled back."""


@dataclass(frozen=True)
class _Summary:
    """What the summary message of one statement says."""

    account: Account
    year: int
    month: int
    lines: int
    matched: int
    fees: tuple[matching.Line, ...]
    confirmed: int
    left: int


async def run(env: ExpensesEnv, task: TaskContext) -> bool:
    """Match every read, unmatched statement of an expenses account; return whether a row was added.

    Raises:
        StorageRefused: one statement was refused, after the others were still matched.
    """
    async with task.transaction() as conn:
        statements = await bank_api.unmatched_statements(conn)
    accounts = {account.code: account for account in env.settings.accounts}
    added = False
    refused: StorageRefused | None = None
    for code, year, month in statements:
        account = accounts.get(code)
        if account is None:
            continue
        try:
            if await _reconcile(env, task, account, year, month):
                added = True
        except StorageRefused as err:
            if refused is None:
                refused = err
    if refused is not None:
        raise refused
    return added


async def _reconcile(env: ExpensesEnv, task: TaskContext, account: Account, year: int, month: int) -> bool:
    async with task.transaction() as conn:
        stored = await bank_api.statement_lines(conn, account.code, year, month)
        linked = await bank_api.linked_rows(conn)
        candidates, rows = await _rows(conn, account, year, month, linked)
    lines = [
        matching.Line(line.nn, line.day, line.description, line.direction, line.amount) for line in stored
    ]
    matched = matching.match(lines, candidates)
    confirmed = await _confirm_itf(env, task, account.currency, matched.values(), rows)
    unmatched = [line for line in lines if line.nn not in matched]
    fees = tuple(line for line in unmatched if matching.kind_of(line) == "fee")
    summary = _Summary(
        account, year, month, len(lines), len(matched), fees, confirmed, len(unmatched) - len(fees)
    )
    saved = await _save(task, summary, matched)
    return bool(fees) and saved


async def _rows(
    conn: Conn, account: Account, year: int, month: int, linked: set[int]
) -> tuple[list[matching.Row], dict[int, BookRow]]:
    first = date(year, month, 1)
    last = date(year, month, monthrange(year, month)[1])
    async with conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute(
            "SELECT * FROM expenses_book_rows "
            "WHERE lower(sheet_code) = lower(%s) AND state <> 'gone' AND row_date BETWEEN %s AND %s "
            "ORDER BY id",
            (account.sheet_code, first - timedelta(days=_DAYS), last + timedelta(days=_DAYS)),
        )
        found = await cur.fetchall()
    candidates: list[matching.Row] = []
    rows: dict[int, BookRow] = {}
    for row in found:
        if row.id in linked or row.row_date is None:
            continue
        money_in, money_out = _columns(row, account.currency)
        if money_in is None and money_out is None:
            continue
        rows[row.id] = row
        is_itf = row.kind == "itf"
        if money_in is not None:
            candidates.append(matching.Row(row.id, row.row_date, "in", money_in, is_itf))
        if money_out is not None:
            candidates.append(matching.Row(row.id, row.row_date, "out", money_out, is_itf))
    return candidates, rows


def _columns(row: BookRow, currency: str) -> tuple[Decimal | None, Decimal | None]:
    if currency == "PEN":
        return row.in_pen, row.out_pen
    return row.in_usd, row.out_usd


async def _confirm_itf(
    env: ExpensesEnv,
    task: TaskContext,
    currency: str,
    row_ids: Iterable[int],
    rows: dict[int, BookRow],
) -> int:
    confirmed = 0
    for row_id in dict.fromkeys(row_ids):
        row = rows[row_id]
        if row.kind != "itf":
            continue
        if row.concept == book.ITF_CONFIRMED:
            confirmed += 1
            continue
        outcome = await book.correct_itf(
            task.transaction,
            env.sheets,
            env.settings.book,
            row.id,
            _out_amount(row, currency),
            concept=book.ITF_CONFIRMED,
            now=task.now(),
        )
        if outcome == "corrected":
            confirmed += 1
        else:
            logger.warning("book row %s: ITF correction %s", row.id, outcome)
    return confirmed


def _out_amount(row: BookRow, currency: str) -> Decimal:
    _, out = _columns(row, currency)
    if out is None:
        raise ValueError(f"book row {row.id} has no out amount in {currency}")
    return out


async def _save(task: TaskContext, summary: _Summary, matched: dict[int, int]) -> bool:
    account = summary.account
    try:
        async with task.transaction() as conn:
            links = dict(matched)
            now = task.now()
            for line in summary.fees:
                key = _line_key(account.code, summary.year, summary.month, line.nn)
                links[line.nn] = await book.record_fee(conn, account, key, line.day, line.amount, now)
            if not await bank_api.save_matches(conn, account.code, summary.year, summary.month, links):
                raise _NotSaved
            record = _header(task, summary)
            body = _body(task, summary)
            for person in await task.holders(conn, bank_api.AREA):
                await task.notify(conn, person, _BODY, record=record, lines=body)
    except _NotSaved:
        return False
    return True


def _line_key(code: str, year: int, month: int, nn: int) -> str:
    return f"{code}:{year}-{month:02d}:{nn}"


def _header(task: TaskContext, summary: _Summary) -> str:
    return task.texts[_HEADER].format(
        account=summary.account.name,
        currency=summary.account.currency,
        month=bank_api.month_name(summary.month),
        year=summary.year,
        lines=summary.lines,
        matched=summary.matched,
    )


def _body(task: TaskContext, summary: _Summary) -> str:
    texts = task.texts
    parts: list[str] = []
    if summary.confirmed:
        parts.append(texts[_ITF_ONE if summary.confirmed == 1 else _ITF_MANY].format(days=summary.confirmed))
    if summary.fees:
        total = sum((line.amount for line in summary.fees), Decimal("0.00"))
        parts.append(
            texts[_FEES].format(count=len(summary.fees), total=names.money(total, summary.account.currency))
        )
    if summary.left:
        parts.append(texts[_LEFT].format(left=summary.left))
    return "\n".join(parts)
