"""Propose a statement inflow as the refund of the one expense paid above its invoice (R-G77, E-D886).

An unknown inflow whose amount is what exactly one open expense of the account's currency is paid above its
invoice is asked in one question, "¿Es la devolución de <vendor> por <number>?", before the plain unknown-line
question. While it stands the line is held in the kernel's ``k_line_holds``, so no other question takes its
place. Yes writes the refund with ``add_refund`` and links the line to its book row; No lets the line go and
sends the plain question. Every function takes the caller's connection and never commits.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import Button
from invoicebot.kernel import line_holds
from invoicebot.kernel.registry import TaskContext
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.expenses import changes, expenses, names, reconcile
from invoicebot.modules.expenses.records import Expense
from invoicebot.modules.expenses.settings import Account
from invoicebot.modules.expenses.texts_es import PIECES

Conn = AsyncConnection[Any]

HOLDER = "expenses_refund"
_PROPOSAL = "GA-741"
_PREFIX = "gas_lin_"
_ANSWER_ARG = re.compile(rf"rf([yn]):{reconcile.KEY_ARG.pattern}:([0-9]{{1,18}})")


def answer_id(yes: bool, key: bank_api.LineKey, expense_id: int) -> str:
    """Return the button id that answers the proposal of ``key`` for ``expense_id``."""
    return f"{_PREFIX}rf{'y' if yes else 'n'}:{reconcile.line_key(*key)}:{expense_id}"


def parse_answer(arg: str) -> tuple[bool, bank_api.LineKey, int] | None:
    """Read the ``rfy|rfn:CODE:YYYY-MM:NN:EXPENSE`` of a proposal button, or None."""
    found = _ANSWER_ARG.fullmatch(arg)
    if found is None:
        return None
    return found[1] == "y", (found[2], int(found[3]), int(found[4]), int(found[5])), int(found[6])


async def candidate(conn: Conn, currency: str, amount: Decimal) -> Expense | None:
    """The one expense of ``currency`` paid exactly ``amount`` above its invoice; None for none or several."""
    cur = await conn.execute(
        "SELECT e.id FROM expenses_expenses e "
        "WHERE e.state <> 'cancelled' AND e.invoice_currency = %s AND e.invoice_total IS NOT NULL "
        "AND e.invoice_total < (SELECT COALESCE(SUM(p.amount), 0) FROM expenses_payments p "
        "WHERE p.expense_id = e.id AND p.currency = e.invoice_currency AND p.direction = 'out') "
        "ORDER BY e.id",
        (currency,),
    )
    found: list[Expense] = []
    for (expense_id,) in await cur.fetchall():
        expense = await expenses.get(conn, int(expense_id))
        if expense is not None and await changes.paid_over(conn, expense) == amount:
            found.append(expense)
    return found[0] if len(found) == 1 else None


async def _vendor(conn: Conn, expense: Expense) -> str:
    cur = await conn.execute("SELECT short_name FROM catalog_parties WHERE id = %s", (expense.party_id,))
    row = await cur.fetchone()
    return str(row[0]) if row is not None else expense.folder_name


async def propose(
    task: TaskContext,
    conn: Conn,
    account: Account,
    open_line: bank_api.OpenLine,
    people: Sequence[str],
) -> bool:
    """Send the proposal of ``open_line`` when one expense fits it; True when it was sent (R-G77)."""
    line = open_line.line
    if line.direction != "in" or not people:
        return False
    expense = await candidate(conn, account.currency, line.amount)
    key = (open_line.code, open_line.year, open_line.month, line.nn)
    if expense is None or not await line_holds.hold(conn, key, HOLDER):
        return False
    buttons = (
        Button(id=answer_id(True, key, expense.id), title=task.texts[PIECES["refund_yes"]]),
        Button(id=answer_id(False, key, expense.id), title=task.texts[PIECES["not_that"]]),
    )
    vendor = await _vendor(conn, expense)
    for person in people:
        await task.notify(
            conn,
            person,
            _PROPOSAL,
            buttons=buttons,
            description=line.description,
            amount=names.money(line.amount, account.currency),
            date=names.date_text(line.day),
            vendor=vendor,
            number=expense.number,
        )
    return True
