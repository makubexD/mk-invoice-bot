"""A person's word that a captured receipt, or every receipt of its vendor, is not a company expense (R-G68).

"No es un gasto" carries the receipt alone, so its tap is read against the row as it is then: it stands
while the receipt has no expense yet, whatever text was told last. Only the receipt's row is written:
no expense, book row or Drive file is made or removed.
"""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Final

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.expenses import capture_pick, capture_store, capture_task, rights, screens_captured
from invoicebot.modules.expenses.capture_store import Captured
from invoicebot.modules.expenses.screens import Seams, button, screen
from invoicebot.modules.expenses.screens_proof import stale
from invoicebot.modules.expenses.texts_es import PIECES

_ALREADY: Final = "GA-626"
_DROPPED: Final = "GA-654"
#: GA-654 with the button that says the same of every receipt of the vendor: an admin's answer.
_DROPPED_OFFER: Final = "GA-655"
#: The receipt's id, bounded because a button's id comes from the channel.
_ARG: Final = re.compile(r"[0-9]{1,18}")
#: A receipt in one of these states has no expense yet, so it may still be dropped.
_NO_EXPENSE_YET: Final = ("waiting", "asked")


async def _droppable(ctx: ModuleContext, arg: str) -> Captured | None:
    """Return the receipt a pressed "No es un gasto" names, its row locked, while this person may drop it.

    The receipt has no expense yet, and the person is its sender, still holding the area, or an admin.
    """
    if _ARG.fullmatch(arg) is None:
        return None
    row = await capture_store.get(ctx.conn, int(arg), lock=True)
    if row is None or row.state not in _NO_EXPENSE_YET:
        return None
    # "change" is the creator's right, or an admin's: the creator here is who sent the receipt.
    if not rights.allowed(ctx.areas, "change", person=ctx.person, created_by=row.sender):
        return None
    return row


@screen("capdrop")
async def _not_an_expense(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "No es un gasto": the receipt is dropped in the person's name and is not asked about again (R-G68).

    It loses its bank line and its tap, and the person's category or name question about it ends. A
    receipt Gastos has by then is closed as known instead, GA-626: a filing or "/gastos" got there
    first. An admin is answered GA-655, which offers the same for every receipt of the vendor; anyone
    else GA-654. Any other tap is an old button's.
    """
    row = await _droppable(ctx, arg)
    if row is None:
        await stale(ctx, seams, msg)
        return
    ceiling = capture_pick.ceiling(row.total, seams.env(ctx.timezone).settings.tip_limit_percent)
    if await capture_store.in_gastos(ctx.conn, row.ruc, row.doc, row.currency, row.total, ceiling):
        await capture_store.save(ctx.conn, replace(row, state="known", line=None, tapped=False))
        await screens_captured.close_flow(ctx, row.invoice_id)
        await ctx.reply(_ALREADY, kind=row.kind, doc=row.doc)
        return
    dropped = replace(row, state="dropped", person=ctx.person, line=None, tapped=False)
    await capture_store.save(ctx.conn, dropped)
    await screens_captured.close_flow(ctx, row.invoice_id)
    values = capture_task.receipt_values(ctx.settings, row)
    if ctx.areas >= rights.OWNER_AREAS:
        every = button("capnever", ctx.texts[PIECES["capture_drop_vendor"]], str(row.invoice_id))
        await ctx.reply(_DROPPED_OFFER, buttons=(every,), **values)
    else:
        await ctx.reply(_DROPPED, **values)
