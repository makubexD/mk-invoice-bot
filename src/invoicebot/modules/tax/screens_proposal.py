"""The admin's answer to a proposed tax payment: "Sí, registrar" or "No es eso" (R-TX16)."""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.tax import proposal, records
from invoicebot.modules.tax.screens import Seams, screen

_STALE = "IM-030"
_ARG_LENGTH = 2


@screen("prop")
async def _answer(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Take ``y_<line>``: write the book row, link the month, answer the line; ``n_<line>``: ask plainly.

    A refused line is never proposed again.
    """
    key = proposal.parse_key(arg[_ARG_LENGTH:])
    proposed = (
        None
        if key is None or arg[:_ARG_LENGTH] not in {"y_", "n_"}
        else await proposal.open_one(ctx.conn, key)
    )
    if key is None or proposed is None:
        await ctx.reply(_STALE)
        return
    if arg.startswith("n_"):
        if await proposal.close(ctx.conn, key, "refused"):
            expenses_api.ask_line_again(ctx, seams.expenses, key)
        else:
            await ctx.reply(_STALE)
        return
    line = await bank_api.open_line(ctx.conn, key)
    if line is None or not await proposal.still_fits(ctx.conn, proposed, line.line.amount):
        # The month was paid or its amount changed since the proposal: the plain question instead.
        await proposal.close(ctx.conn, key, "refused")
        await ctx.reply(_STALE)
        expenses_api.ask_line_again(ctx, seams.expenses, key)
        return

    async def on_row(conn: AsyncConnection[Any], row_id: int) -> None:
        if not await proposal.close(conn, key, "done"):
            raise RuntimeError("the proposal was answered meanwhile")
        await records.link_month(conn, row_id, proposed.year, proposed.month)

    expenses_api.answer_line_by_name(ctx, seams.expenses, key, seams.settings.payment_name, on_row)
