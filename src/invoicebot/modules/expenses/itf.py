"""The calculated ITF of the book (R-G41)."""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Iterable, Iterator
from datetime import date, datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from typing import Any, Final

from psycopg import AsyncConnection
from psycopg.rows import class_row

from invoicebot.kernel.registry import TaskContext
from invoicebot.modules.expenses import book
from invoicebot.modules.expenses.records import BookRow, ExpensesEnv
from invoicebot.modules.expenses.settings import Account

logger = logging.getLogger(__name__)

ITF_CONCEPT: Final = "ITF -- calculado"
_STEP: Final = Decimal("1000")
_RATE: Final = Decimal("0.05")
_CENTS: Final = Decimal("0.01")

Conn = AsyncConnection[Any]


def charge(amount: Decimal) -> Decimal:
    """The ITF of one movement: 0.05 per full 1,000, in either direction."""
    return ((abs(amount) // _STEP) * _RATE).quantize(_CENTS, rounding=ROUND_DOWN)


def day_total(amounts: Iterable[Decimal]) -> Decimal:
    """The ITF of a day: the sum of each movement's charge, never of the sum."""
    return sum((charge(amount) for amount in amounts), Decimal("0.00")).quantize(_CENTS)


async def refresh(env: ExpensesEnv, task: TaskContext) -> bool:
    """Write or correct each account's ITF rows from the start date to today (R-G41).

    Returns:
        Whether a row was added.
    """
    start = env.settings.itf_start
    if start is None:
        return False
    now = task.now()
    today = now.astimezone(env.tz).date()
    if today < start:
        return False
    added = False
    for account in _distinct_accounts(env.settings.accounts):
        async with task.transaction() as conn:
            movements = await _movements(conn, account, start, today)
            existing = await _itf_rows(conn, account, start, today)
        for day in _days(start, today):
            if await _refresh_day(env, task, account, day, movements.get(day, []), existing.get(day)):
                added = True
    return added


def _distinct_accounts(accounts: Iterable[Account]) -> Iterator[Account]:
    """Return the first account of each sheet code (without case) and currency pair."""
    seen: set[tuple[str, str]] = set()
    for account in accounts:
        pair = (account.sheet_code.casefold(), account.currency)
        if pair not in seen:
            seen.add(pair)
            yield account


def _days(start: date, today: date) -> Iterator[date]:
    day = start
    while day <= today:
        yield day
        day += timedelta(days=1)


async def _movements(conn: Conn, account: Account, start: date, today: date) -> dict[date, list[Decimal]]:
    cur = await conn.execute(
        "SELECT row_date, in_pen, out_pen, in_usd, out_usd FROM expenses_book_rows "
        "WHERE lower(sheet_code) = lower(%s) AND row_date BETWEEN %s AND %s "
        "AND state <> 'gone' AND kind <> 'itf'",
        (account.sheet_code, start, today),
    )
    found: dict[date, list[Decimal]] = defaultdict(list)
    for row_date, in_pen, out_pen, in_usd, out_usd in await cur.fetchall():
        amounts = (in_pen, out_pen) if account.currency == "PEN" else (in_usd, out_usd)
        found[row_date].extend(amount for amount in amounts if amount is not None)
    return found


async def _itf_rows(conn: Conn, account: Account, start: date, today: date) -> dict[date, BookRow]:
    async with conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute(
            "SELECT * FROM expenses_book_rows WHERE kind = 'itf' AND starts_with(idem_key, %s) "
            "AND row_date BETWEEN %s AND %s ORDER BY id",
            (f"itf:{account.sheet_code.casefold()}:{account.currency}:", start, today),
        )
        return {row.row_date: row for row in await cur.fetchall() if row.row_date is not None}


async def _refresh_day(
    env: ExpensesEnv,
    task: TaskContext,
    account: Account,
    day: date,
    amounts: list[Decimal],
    row: BookRow | None,
) -> bool:
    total = day_total(amounts)
    if row is not None:
        if row.state == "gone":
            return False
        if _amount_of(row) != total:
            outcome = await book.correct_itf(
                task.transaction, env.sheets, env.settings.book, row.id, total, now=task.now()
            )
            if outcome != "corrected":
                logger.warning("book row %s: ITF correction %s", row.id, outcome)
        return False
    if total == 0:
        return False
    now: datetime = task.now()
    async with task.transaction() as conn:
        await book.record_itf(conn, account, day, total, now, concept=ITF_CONCEPT)
    return True


def _amount_of(row: BookRow) -> Decimal | None:
    return row.out_pen if row.out_pen is not None else row.out_usd
