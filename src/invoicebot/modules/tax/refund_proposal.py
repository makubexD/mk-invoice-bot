"""Propose the credit of an open refund request on an open soles inflow (R-TX20).

A proposal is a row of ``tax_refund_proposals``: ``open`` while the admin has not answered, ``done`` once the
book row is written and the request is paid, ``refused`` when the admin said it is not that (the line is never
proposed again). While it is open the line is held in the kernel's ``k_line_holds``. Every function takes the
caller's connection and never commits.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import Button
from invoicebot.kernel import line_holds
from invoicebot.kernel.registry import TaskContext
from invoicebot.kernel.wiring import SeamSlot
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.tax import ids, texts_es
from invoicebot.modules.tax.proposal import HOLDER, State, key_text
from invoicebot.modules.tax.screens import amount_text, button

Conn = AsyncConnection[Any]
LineKey = line_holds.LineKey

#: The name the credit row takes in the book, as the owner's own answer for the first refund was.
BOOK_NAME = "Devolución SUNAT"
_IN = "in"
_OPEN_STATES = ("filed", "approved")


@dataclass(frozen=True)
class RefundProposal:
    """One open proposal: the bank line and the refund request it credits."""

    key: LineKey
    refund_id: int


def is_inflow(line: bank_api.OpenLine, sol_codes: frozenset[str]) -> bool:
    """Whether an unanswered line is a soles inflow (R-TX20)."""
    stored = line.line
    return (
        line.code in sol_codes
        and line.answer is None
        and line.difference_row is None
        and stored.direction == _IN
    )


async def refund_fitting(conn: Conn, amount: Decimal, day: date) -> tuple[int, int, int] | None:
    """The one open request of ``amount`` with no open proposal, as ``(id, year, month)``, else None."""
    cur = await conn.execute(
        """
        SELECT r.id, r.year, r.month FROM tax_refunds r
        WHERE r.amount = %s AND r.state = ANY(%s) AND make_date(r.year, r.month, 1) <= %s
          AND NOT EXISTS (
              SELECT 1 FROM tax_refund_proposals p WHERE p.state = 'open' AND p.refund_id = r.id
          )
        """,
        (amount, list(_OPEN_STATES), day),
    )
    found = await cur.fetchall()
    return (int(found[0][0]), int(found[0][1]), int(found[0][2])) if len(found) == 1 else None


async def _known(conn: Conn, key: LineKey) -> bool:
    cur = await conn.execute(
        "SELECT 1 FROM tax_refund_proposals "
        "WHERE account_code = %s AND line_year = %s AND line_month = %s AND nn = %s",
        key,
    )
    return await cur.fetchone() is not None


async def open_one(conn: Conn, key: LineKey) -> RefundProposal | None:
    """The open proposal of a line, or None when there is none (the button is stale)."""
    cur = await conn.execute(
        "SELECT refund_id FROM tax_refund_proposals "
        "WHERE account_code = %s AND line_year = %s AND line_month = %s AND nn = %s AND state = 'open'",
        key,
    )
    row = await cur.fetchone()
    return None if row is None else RefundProposal(key, int(row[0]))


async def close(conn: Conn, key: LineKey, state: State) -> bool:
    """Set the state of the line's open proposal and let the line go; False when it was not open."""
    cur = await conn.execute(
        "UPDATE tax_refund_proposals SET state = %s "
        "WHERE account_code = %s AND line_year = %s AND line_month = %s AND nn = %s AND state = 'open'",
        (state, *key),
    )
    if cur.rowcount == 1:  # a stale answer must not free a newer proposal's hold
        await line_holds.release(conn, key, HOLDER)
    return cur.rowcount == 1


async def still_fits(conn: Conn, proposed: RefundProposal, amount: Decimal) -> bool:
    """Whether the proposed request is still open and still reads ``amount`` (checked again at the tap)."""
    cur = await conn.execute(
        "SELECT 1 FROM tax_refunds WHERE id = %s AND amount = %s AND state = ANY(%s) FOR UPDATE",
        (proposed.refund_id, amount, list(_OPEN_STATES)),
    )
    return await cur.fetchone() is not None


def buttons(task: TaskContext, key: LineKey) -> tuple[Button, ...]:
    """The two answers of a proposal."""
    return (
        button("rprop", task.texts[texts_es.PROPOSAL_YES], f"y_{key_text(key)}"),
        button("rprop", task.texts[texts_es.PROPOSAL_NO], f"n_{key_text(key)}"),
    )


async def propose(
    task: TaskContext, conn: Conn, line: bank_api.OpenLine, receipt_held: frozenset[LineKey] = frozenset()
) -> bool:
    """Propose ``line`` when it fits exactly one open request; True when it was proposed (R-TX20)."""
    key = (line.code, line.year, line.month, line.line.nn)
    if key in receipt_held or await _known(conn, key):
        return False
    fit = await refund_fitting(conn, line.line.amount, line.line.day)
    if fit is None or not await line_holds.hold(conn, key, HOLDER):
        return False
    refund_id, year, month = fit
    await conn.execute(
        "INSERT INTO tax_refund_proposals (account_code, line_year, line_month, nn, refund_id, state) "
        "VALUES (%s, %s, %s, %s, %s, 'open')",
        (*key, refund_id),
    )
    await task.notify(
        conn,
        task.owner,
        texts_es.REFUND_PROPOSAL,
        record=ids.NAME,
        month=f"{bank_api.month_name(month)} {year}",
        amount=amount_text(line.line.amount),
        buttons=buttons(task, key),
    )
    return True


async def offer(task: TaskContext, slot: SeamSlot) -> None:
    """Propose every open soles inflow that fits one open request; the periodic pass (R-TX20)."""
    sol_codes = expenses_api.sol_accounts(slot)
    async with task.transaction() as conn:
        receipt_held = await expenses_api.receipt_held_lines(conn)
        for line in await bank_api.open_lines(conn):
            if is_inflow(line, sol_codes):
                await propose(task, conn, line, receipt_held)
