"""The calculated ITF of the book (R-G41)."""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from typing import Any, Final

from psycopg import AsyncConnection
from psycopg.rows import class_row

from invoicebot.kernel.registry import TaskContext
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.expenses import book
from invoicebot.modules.expenses.records import BookRow, ExpensesEnv
from invoicebot.modules.expenses.settings import Account

logger = logging.getLogger(__name__)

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


@dataclass(frozen=True)
class _Day:
    """One day of one account and the values the pass found for it."""

    account: Account
    day: date
    concept: str
    amounts: list[Decimal]
    row: BookRow | None


async def refresh(env: ExpensesEnv, task: TaskContext) -> bool:
    """Write or correct each account's ITF rows from the start date to today (R-G41, R-G47).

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
    async with task.transaction() as conn:
        closed = _account_months(env.settings.accounts, await bank_api.closed_months(conn))
        matched = _account_months(env.settings.accounts, await bank_api.matched_months(conn))
        linked = await bank_api.linked_rows(conn)
    added = False
    for account in _distinct_accounts(env.settings.accounts):
        async with task.transaction() as conn:
            movements = await _movements(conn, account, start, today)
            existing = await _itf_rows(conn, account, start, today)
            unfinished = await book.unfinished_corrections(conn, list(existing.values()))
        pair = (account.sheet_code.casefold(), account.currency)
        for day in _days(start, today):
            month = (*pair, day.year, day.month)
            if month in matched:
                continue
            concept = book.ITF_UNVERIFIED if month in closed else book.ITF_CONCEPT
            found = _Day(account, day, concept, movements.get(day, []), existing.get(day))
            if await _refresh_day(env, task, found, linked, unfinished):
                added = True
    return added


def _account_months(
    accounts: Iterable[Account], months: set[tuple[str, int, int]]
) -> set[tuple[str, str, int, int]]:
    """Map each account's months to its sheet code and currency, inactive accounts included."""
    pairs = {account.code: (account.sheet_code.casefold(), account.currency) for account in accounts}
    found: set[tuple[str, str, int, int]] = set()
    for code, year, month in months:
        pair = pairs.get(code)
        if pair is not None:
            found.add((*pair, year, month))
    return found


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
        "AND state <> 'gone' AND kind <> 'itf' AND kind <> 'fee' AND kind <> 'transfer'",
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
    found: _Day,
    linked: set[int],
    unfinished: dict[int, BookRow],
) -> bool:
    total = day_total(found.amounts)
    row = found.row
    if row is not None:
        # An unread correction to the confirmed concept may stand in the sheet: it counts as confirmed.
        concepts = {row.concept, unfinished.get(row.id, row).concept}
        if row.state == "gone" or book.ITF_CONFIRMED in concepts or row.id in linked:
            return False
        if _amount_of(row) != total or row.concept != found.concept or row.id in unfinished:
            outcome = await book.correct_itf(
                task.transaction,
                env.sheets,
                env.settings.book,
                row.id,
                total,
                concept=found.concept,
                now=task.now(),
            )
            if outcome != "corrected":
                logger.warning("book row %s: ITF correction %s", row.id, outcome)
        return False
    if total == 0:
        return False
    now: datetime = task.now()
    async with task.transaction() as conn:
        await book.record_itf(conn, found.account, found.day, total, now, concept=found.concept)
    return True


def _amount_of(row: BookRow) -> Decimal | None:
    return row.out_pen if row.out_pen is not None else row.out_usd
