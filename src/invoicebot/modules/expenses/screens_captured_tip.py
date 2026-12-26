"""A tap on "Es propina": what an expense has paid above its invoice becomes its tip (R-G66, R-G59).

GA-643's button holds the expense and the amount that text named, in cents. The tap stands while the
person may change the expense and that amount is still what it has paid over; any other tap is an old
button's.
"""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Final

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.expenses import after, changes, door, names
from invoicebot.modules.expenses.screens import Seams, screen
from invoicebot.modules.expenses.screens_proof import stale

_DONE: Final = "GA-645"
#: ``<expense id>_<cents>``, as ``capture_tip.offer`` writes it. Both are bounded because a button's id
#: comes from the channel.
_ARG: Final = re.compile(r"([0-9]{1,18})_([0-9]{1,12})")
_CENT: Final = Decimal("0.01")


def _named(arg: str) -> tuple[int, Decimal] | None:
    """Return the expense and the amount a pressed button names; None when it names no amount."""
    found = _ARG.fullmatch(arg)
    if found is None or int(found[2]) == 0:
        return None
    return int(found[1]), int(found[2]) * _CENT


@screen("captip")
async def _is_tip(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """Write the amount the button names as the expense's tip and say so, GA-645 (R-G66).

    The expense's rows are rewritten after the commit. A person who may not change the expense, a
    cancelled or missing one, one that has its tip, and an amount that is no longer what it has paid
    above its invoice are answered as an old button, and nothing is written.
    """
    named = _named(arg)
    expense = None if named is None else await door.changeable(ctx.conn, ctx.areas, ctx.person, named[0])
    # ``set_tip`` refuses an expense whose invoice has no currency; the type checker is told so here.
    if named is None or expense is None or expense.invoice_currency is None:
        await stale(ctx, seams, msg)
        return
    _, tip = named
    try:
        await changes.set_tip(ctx.conn, expense.id, tip, actor=ctx.person, now=ctx.now)
    except changes.ExpenseMoved:
        await stale(ctx, seams, msg)
        return
    env = seams.env(ctx.timezone)
    ctx.after_commit(after.after_message(env, expense.id, person=ctx.person, rewrite=True))
    await ctx.reply(_DONE, number=expense.number, tip=names.money(tip, expense.invoice_currency))
