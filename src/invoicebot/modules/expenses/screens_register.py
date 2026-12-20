"""Offer to register in "Mi empresa" an invoice found in the mail, once and only on a press (R-W19).

The offer goes to whoever chose the invoice. Its answer is kept in the audit trail, so a second
press does nothing. The PDF is read back from Drive after the press's transaction has closed.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import Button, ChannelName, InboundMessage
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.kernel.wiring import InvoiceRefused
from invoicebot.modules.expenses import after, api, expenses
from invoicebot.modules.expenses.audit import audit_change
from invoicebot.modules.expenses.records import Expense
from invoicebot.modules.expenses.screens import PREFIX, Seams, screen
from invoicebot.modules.expenses.screens_card import row_id
from invoicebot.modules.expenses.screens_proof import stale
from invoicebot.modules.expenses.texts_es import PIECES

logger = logging.getLogger(__name__)

Offer = Callable[[TaskContext, int], Awaitable[None]]

_ASKED = "register_asked"
_CLOSED = "register_closed"


def offer_for(ctx: ModuleContext, seams: Seams) -> Offer | None:
    """Return how to ask this person after a filing, or None when there is nothing to ask."""
    registrar = seams.registrar
    person = ctx.person
    if registrar is None or not ctx.module_on("results") or not registrar.can_register(person):
        return None

    async def ask(task: TaskContext, expense_id: int) -> None:
        async with task.transaction() as conn:
            expense = await expenses.get(conn, expense_id)
            if expense is None or expense.invoice_doc is None:
                return
            await audit_change(conn, task.now(), person, _ASKED, expense.number, {})
            buttons = (
                Button(id=f"{PREFIX}reg_{expense.id}", title=task.texts[PIECES["register"]]),
                Button(id=f"{PREFIX}regno_{expense.id}", title=task.texts[PIECES["register_no"]]),
                Button(id=f"{PREFIX}later", title=task.texts[PIECES["later"]]),
            )
            await task.notify(
                conn, person, "GA-044", record=expense.number, buttons=buttons, doc=expense.invoice_doc
            )

    return ask


async def _open_for(conn: AsyncConnection[Any], expense: Expense, person: str) -> bool:
    """Whether ``person`` was asked about this invoice and nobody has answered yet."""
    cur = await conn.execute(
        "SELECT bool_or(action = %s AND actor_profile_id = %s), bool_or(action = %s) FROM k_audit "
        "WHERE module = 'expenses' AND subject = %s",
        (_ASKED, person, _CLOSED, f"expense:{expense.number}"),
    )
    row = await cur.fetchone()
    return row is not None and bool(row[0]) and not row[1]


async def _asked_expense(ctx: ModuleContext, arg: str) -> Expense | None:
    expense_id = row_id(arg)
    if expense_id is None or not ctx.module_on("results"):
        return None
    expense = await api.get_expense(ctx.conn, ctx.areas, person=ctx.person, expense_id=expense_id)
    if expense is None or not await _open_for(ctx.conn, expense, ctx.person):
        return None
    return expense


@screen("regno")
async def _declined(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if seams.registrar is not None:
        # A "Registrar" job already running finishes first, so "No" never denies what it did.
        await seams.registrar.lock(ctx.conn, ctx.person)
    expense = await _asked_expense(ctx, arg)
    if expense is None:
        await stale(ctx, seams, msg)
        return
    await audit_change(ctx.conn, ctx.now, ctx.person, _CLOSED, expense.number, {})
    await ctx.reply("GA-045", record=expense.number)


@screen("reg")
async def _accepted(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    expense = await _asked_expense(ctx, arg)
    if expense is None or expense.invoice_file_id is None:
        await stale(ctx, seams, msg)
        return
    ctx.after_commit(_register(seams, expense, ctx.person, msg.channel))


def _register(seams: Seams, expense: Expense, person: str, channel: ChannelName) -> after.Job:
    async def job(task: TaskContext) -> None:
        registrar = seams.registrar
        if registrar is None or expense.invoice_file_id is None:
            return
        # One PDF in memory at a time; a second press finds the offer closed and reads nothing.
        async with seams.search_lock:
            async with task.transaction() as conn:
                if not await _open_for(conn, expense, person):
                    return
            try:
                pdf = await seams.folders.read_file(expense.invoice_file_id, registrar.max_pdf_bytes)
            except StorageUnavailable:
                logger.warning("expenses register: the PDF could not be read from Drive")
                async with task.transaction() as conn:
                    await task.notify(conn, person, "GA-046", record=expense.number)
                return
            async with task.transaction() as conn:
                await registrar.lock(conn, person)
                if not await _open_for(conn, expense, person):
                    return
                try:
                    # Capture's own acknowledgement answers the press.
                    await registrar.register(conn, person, channel, pdf)
                except InvoiceRefused:
                    await task.notify(conn, person, "GA-047", record=expense.number)
                await audit_change(conn, task.now(), person, _CLOSED, expense.number, {})

    return job
