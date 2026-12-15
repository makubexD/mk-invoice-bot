"""What is still open: ``/reembolsos``, the repayment watch, the summary and the file clean-up.

R-U6, R-U15, R-U16, R-U20. Registers its screens on
:data:`~invoicebot.modules.receipts.screens.TABLE`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import timedelta
from functools import partial
from pathlib import Path
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel import screens as kernel_screens
from invoicebot.kernel import store
from invoicebot.kernel.button_ids import number_in
from invoicebot.kernel.registry import (
    RECEIPTS_FOLDER,
    ModuleContext,
    PendingItem,
    SummaryLine,
    SummaryScope,
    TaskContext,
)
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.receipts import claims
from invoicebot.modules.receipts import texts_es as t
from invoicebot.modules.receipts.screens import (
    TABLE,
    Seams,
    admin_values,
    document_of,
    for_each_claim,
    paid_buttons,
    send_card,
    values_of,
)

#: How often the approved claims' expenses are looked at.
WATCH_EVERY = timedelta(minutes=1)
PURGE_EVERY = timedelta(hours=1)
# shortcut: one list shows the oldest ten (a WhatsApp list holds no more); the rest follow as these end.
_ROWS = 10
_ROW_TITLE_MAX = 24
_ADMIN_STATES = {claims.PENDING: t.ROW_TO_APPROVE, claims.APPROVED: t.ROW_TO_REPAY}
_SENDER_STATES = {
    claims.ASKING: t.ROW_ASKING,
    claims.PENDING: t.ROW_PENDING,
    claims.APPROVED: t.ROW_TO_REPAY,
}


@TABLE.screen(kernel_screens.HOME)
async def _home(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, _arg: str) -> None:
    """List what is open: everyone's for an admin, only their own for a sender (R-U6, R-U15)."""
    admin = ctx.person in seams.admins
    labels = _ADMIN_STATES if admin else _SENDER_STATES
    found = await claims.listed(ctx.conn, labels, None if admin else ctx.person)
    if not found:
        await ctx.reply(t.NOTHING_OPEN)
        return
    rows = tuple(
        TABLE.button("show", document_of(claim)[:_ROW_TITLE_MAX], claim.id, ctx.texts[labels[claim.state]])
        for claim in found[:_ROWS]
    )
    await ctx.reply(t.ADMIN_LIST if admin else t.YOUR_LIST, buttons=rows)


async def _show_to_repay(ctx: ModuleContext, claim: claims.Claim) -> None:
    """Say who is owed, with the button to the expense where the payment is registered (E-D492)."""
    assert claim.expense_id is not None  # noqa: S101  # nosec B101  # an approved claim has its expense
    names = await store.person_names(ctx.conn)
    await ctx.reply(
        t.TO_REPAY,
        buttons=(expenses_api.open_expense(claim.expense_id, ctx.texts[t.BUTTON_PAY]),),
        persona=names.get(claim.sender, claim.sender),
        **admin_values(claim),
    )


@TABLE.screen("show")
async def _show(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Open one row of the list as whoever presses it sees it (R-U6, R-U10)."""
    number = number_in(arg)
    claim = await claims.get(ctx.conn, number) if number is not None else None
    admin = ctx.person in seams.admins
    own = claim is not None and claim.sender == ctx.person
    if claim is None or not (admin or own):
        await ctx.reply(t.SETTLED)
    elif admin and claim.state == claims.PENDING:
        await send_card(ctx, seams, claim, (ctx.person,))
    elif admin and claim.state == claims.APPROVED:
        await _show_to_repay(ctx, claim)
    elif own and claim.state == claims.ASKING:
        await ctx.reply(t.ASK_PAID, buttons=paid_buttons(ctx.texts, claim.id), **values_of(claim))
    elif own and claim.state == claims.PENDING:
        await ctx.reply(t.SENT)
    elif own and claim.state == claims.APPROVED:
        await ctx.reply(t.YOURS_APPROVED_TO_REPAY, **values_of(claim))
    else:
        await ctx.reply(t.SETTLED)


async def watch(ctx: TaskContext, *, release: Callable[[AsyncConnection[Any], int], Awaitable[None]]) -> None:
    """Close a repaid claim, or reject one whose expense was annulled, and tell the sender (R-U16)."""

    async def one(conn: AsyncConnection[Any], claim: claims.Claim) -> None:
        assert claim.expense_id is not None  # noqa: S101  # nosec B101  # an approved claim has its expense
        state = await expenses_api.repayment(conn, claim.expense_id)
        if state == "paid" and await claims.close(conn, claim.id):
            await ctx.notify(conn, claim.sender, t.REPAID, **values_of(claim))
        elif state == "cancelled" and await claims.reject(conn, claim.id, claims.APPROVED):
            if claim.invoice_id is not None:
                await release(conn, claim.invoice_id)
            await ctx.notify(conn, claim.sender, t.YOURS_REJECTED, documento=document_of(claim), motivo="")

    await for_each_claim(ctx, partial(claims.listed, states=(claims.APPROVED,)), one)


async def purge(ctx: TaskContext, *, data_dir: Path) -> None:
    """Delete the files of claims finished 30 days ago (R-U20)."""

    async def one(conn: AsyncConnection[Any], claim: claims.Claim) -> None:
        path = data_dir / RECEIPTS_FOLDER / claim.file_name
        await asyncio.to_thread(path.unlink, missing_ok=True)
        await claims.mark_purged(conn, claim.id)

    await for_each_claim(ctx, claims.purgeable, one)


@dataclass(frozen=True)
class OpenClaims:
    """The two counts of the morning summary, for the owner and config admins only (E-D496)."""

    admins: tuple[str, ...]

    async def _open(self, conn: AsyncConnection[Any], scope: SummaryScope) -> list[claims.Claim]:
        if scope.person not in self.admins:
            return []
        return await claims.listed(conn, _ADMIN_STATES)

    async def lines(self, conn: AsyncConnection[Any], scope: SummaryScope) -> Sequence[SummaryLine]:
        """Return how many wait for approval and how many for repayment, each when there is any."""
        states = [claim.state for claim in await self._open(conn, scope)]
        counts = ((t.SUMMARY_TO_APPROVE, claims.PENDING), (t.SUMMARY_TO_REPAY, claims.APPROVED))
        return [SummaryLine(text, {"n": states.count(state)}) for text, state in counts if state in states]

    async def pending(self, conn: AsyncConnection[Any], scope: SummaryScope) -> Sequence[PendingItem]:
        """Return a row per open claim."""
        return [
            PendingItem(document_of(claim), TABLE.button("show", document_of(claim), claim.id).id)
            for claim in await self._open(conn, scope)
        ]
