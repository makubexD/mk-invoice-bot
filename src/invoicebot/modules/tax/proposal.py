"""Propose the tax payment of an open SUNAT bank line, and hold the line while it is open (R-TX16, E-D876).

A proposal is a row of ``tax_proposals``: ``open`` while the admin has not answered, ``done`` once the book
row is written, ``refused`` when the admin said it is not that (the line is never proposed again). While it
is open the line is held in the kernel's ``k_line_holds``, so no question about it is asked. Every function
takes the caller's connection and never commits.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from psycopg import AsyncConnection

from invoicebot.channels.base import Button
from invoicebot.kernel import line_holds
from invoicebot.kernel.registry import TaskContext
from invoicebot.kernel.wiring import SeamSlot
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.tax import ids, search, texts_es
from invoicebot.modules.tax.screens import Searcher, amount_text, button

logger = logging.getLogger(__name__)

Conn = AsyncConnection[Any]
LineKey = line_holds.LineKey

HOLDER = "tax"
KEY_ARG = re.compile(r"([A-Z0-9-]{1,12}):([0-9]{4})-([0-9]{2}):([0-9]{1,4})")
#: How a SUNAT payment reads in a statement: the word SUNAT, or BCP's "SUNA" glued to a 12-digit payment
#: number at the start ("SUNA005082261348 BPI ..."). Only letters around the word rule it out ("SUNATOURS").
SUNAT_TEXT = re.compile(r"(?<![A-Z])SUNAT(?![A-Z])|^\s*SUNA\d{12}")
_OUT = "out"
type State = Literal["open", "done", "refused"]


@dataclass(frozen=True)
class Proposal:
    """One proposal: the bank line and the tax month it pays."""

    key: LineKey
    year: int
    month: int


def key_text(key: LineKey) -> str:
    """The ``CODE:YYYY-MM:NN`` of a line, as a button carries it."""
    return f"{key[0]}:{key[1]}-{key[2]:02d}:{key[3]}"


def parse_key(text: str) -> LineKey | None:
    """Read a ``CODE:YYYY-MM:NN``, or None when malformed."""
    found = KEY_ARG.fullmatch(text)
    return None if found is None else (found[1], int(found[2]), int(found[3]), int(found[4]))


def is_sunat_payment(line: bank_api.OpenLine, sol_codes: frozenset[str]) -> bool:
    """Whether an unanswered line is a soles outflow that names SUNAT (R-TX16)."""
    stored = line.line
    return (
        line.code in sol_codes
        and line.answer is None
        and line.difference_row is None
        and stored.direction == _OUT
        and SUNAT_TEXT.search(stored.description.upper()) is not None
    )


async def month_fitting(conn: Conn, timezone: str, day: date, amount: Decimal) -> tuple[int, int] | None:
    """The one unpaid month of ``amount`` whose guide mail came on or before ``day``, else None."""
    cur = await conn.execute(
        """
        SELECT m.year, m.month FROM tax_months m
        WHERE m.amount = %s
          AND NOT EXISTS (SELECT 1 FROM tax_links l WHERE l.month_id = m.id)
          AND NOT EXISTS (
              SELECT 1 FROM tax_proposals p
              WHERE p.state = 'open' AND p.tax_year = m.year AND p.tax_month = m.month
          )
          AND EXISTS (
              SELECT 1 FROM tax_mail_files f
              WHERE f.kind = 'guide' AND f.done_at IS NOT NULL
                AND f.filed_year = m.year AND f.filed_month = m.month
                AND (f.received_at AT TIME ZONE %s)::date <= %s
          )
        """,
        (amount, timezone, day),
    )
    found = await cur.fetchall()
    return (int(found[0][0]), int(found[0][1])) if len(found) == 1 else None


async def _known(conn: Conn, key: LineKey) -> bool:
    cur = await conn.execute(
        "SELECT 1 FROM tax_proposals "
        "WHERE account_code = %s AND line_year = %s AND line_month = %s AND nn = %s",
        key,
    )
    return await cur.fetchone() is not None


async def open_one(conn: Conn, key: LineKey) -> Proposal | None:
    """The open proposal of a line, or None when there is none (the button is stale)."""
    cur = await conn.execute(
        "SELECT tax_year, tax_month FROM tax_proposals "
        "WHERE account_code = %s AND line_year = %s AND line_month = %s AND nn = %s AND state = 'open'",
        key,
    )
    row = await cur.fetchone()
    return None if row is None else Proposal(key, int(row[0]), int(row[1]))


async def close(conn: Conn, key: LineKey, state: State) -> bool:
    """Set the state of the line's open proposal and let the line go; False when it was not open."""
    cur = await conn.execute(
        "UPDATE tax_proposals SET state = %s "
        "WHERE account_code = %s AND line_year = %s AND line_month = %s AND nn = %s AND state = 'open'",
        (state, *key),
    )
    if cur.rowcount == 1:  # a stale answer must not free a newer proposal's hold
        await line_holds.release(conn, key, HOLDER)
    return cur.rowcount == 1


async def still_fits(conn: Conn, proposed: Proposal, amount: Decimal) -> bool:
    """Whether the proposed month is still unpaid and still reads ``amount`` (checked again at the tap)."""
    cur = await conn.execute(
        "SELECT 1 FROM tax_months m WHERE m.year = %s AND m.month = %s AND m.amount = %s "
        "AND NOT EXISTS (SELECT 1 FROM tax_links l WHERE l.month_id = m.id) FOR UPDATE",
        (proposed.year, proposed.month, amount),
    )
    return await cur.fetchone() is not None


def buttons(task: TaskContext, key: LineKey) -> tuple[Button, ...]:
    """The two answers of a proposal (IM-137, IM-138)."""
    return (
        button("prop", task.texts[texts_es.PROPOSAL_YES], f"y_{key_text(key)}"),
        button("prop", task.texts[texts_es.PROPOSAL_NO], f"n_{key_text(key)}"),
    )


async def propose(
    task: TaskContext, conn: Conn, line: bank_api.OpenLine, receipt_held: frozenset[LineKey] = frozenset()
) -> bool:
    """Propose ``line`` when it fits exactly one unpaid month; True when it was proposed (R-TX16)."""
    key = (line.code, line.year, line.month, line.line.nn)
    if key in receipt_held or await _known(conn, key):
        return False
    fit = await month_fitting(conn, task.timezone, line.line.day, line.line.amount)
    if fit is None or not await line_holds.hold(conn, key, HOLDER):
        return False
    await conn.execute(
        "INSERT INTO tax_proposals (account_code, line_year, line_month, nn, tax_year, tax_month, state) "
        "VALUES (%s, %s, %s, %s, %s, %s, 'open')",
        (*key, *fit),
    )
    await task.notify(
        conn,
        task.owner,
        texts_es.PROPOSAL,
        record=ids.NAME,
        month=f"{bank_api.month_name(fit[1])} {fit[0]}",
        amount=amount_text(line.line.amount),
        buttons=buttons(task, key),
    )
    return True


async def offer(task: TaskContext, slot: SeamSlot, searcher: Searcher | None = None) -> None:
    """Propose every open SUNAT line that fits a month; the periodic pass (R-TX16, R-TX17).

    A line that fits no month and has no search yet gets one mailbox search, once, after the transaction
    (R-TX18): what it finds is filed and proposed at once (``file_now``); the periodic passes stay the net.
    """
    sol_codes = expenses_api.sol_accounts(slot)
    lonely: list[LineKey] = []
    async with task.transaction() as conn:
        receipt_held = await expenses_api.receipt_held_lines(conn)
        for line in await bank_api.open_lines(conn):
            if not is_sunat_payment(line, sol_codes) or await propose(task, conn, line, receipt_held):
                continue
            key = (line.code, line.year, line.month, line.line.nn)
            if (
                key not in receipt_held
                and searcher is not None
                and searcher.ready
                and not await _known(conn, key)
                and await month_fitting(conn, task.timezone, line.line.day, line.line.amount) is None
                and await search.first_search(conn, key)
            ):
                lonely.append(key)
    if lonely and searcher is not None:
        try:
            await searcher.run(task, None)
        except Exception:
            async with task.transaction() as conn:  # a failed search is tried again by the next pass
                for key in lonely:
                    await search.forget_search(conn, key)
            raise
        await searcher.file_now(task)
