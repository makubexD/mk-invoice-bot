"""A captured receipt's payment picked from a list: the lines that fit, or any open line (R-G64, R-G65).

A row of a list carries the receipt and its bank line, and "Ninguno de esos" the receipt and a mark of
the lines its message showed. Neither holds anything: a tap is read against the receipt and the lines
as they are now. The category and the name that may follow are ``screens_captured``'s.
"""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Final

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.expenses import capture_open, capture_pick, capture_store, capture_task, reconcile
from invoicebot.modules.expenses.capture_store import Captured
from invoicebot.modules.expenses.screens import Seams, screen
from invoicebot.modules.expenses.screens_captured import ARG, FLOW, go_on, pickable, wait, waits_for
from invoicebot.modules.expenses.screens_proof import new_draft, stale

_TAKEN: Final = "GA-625"
_NONE_OF_THOSE: Final = "GA-646"
#: ``<invoice id>_<mark>`` of "Ninguno de esos", the mark as ``capture_pick.offer_mark`` gives it. Both
#: are bounded because a button's id comes from the channel.
_NONE_ARG: Final = re.compile(r"([0-9]{1,18})_([0-9a-f]{8})")


async def _waiting(ctx: ModuleContext, invoice_id: int) -> Captured | None:
    """Return the receipt of ``invoice_id``, its row locked, while it waits for a payment from this person."""
    row = await capture_store.get(ctx.conn, invoice_id, lock=True)
    return row if row is not None and waits_for(ctx, row) else None


@screen("capline")
async def _picked_line(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """A row of a list: that line paid the receipt; ask what the expense still lacks, else open it (R-G64).

    It is the "Registrar" of GA-612 for that line. A line that no longer fits the receipt, or that
    another receipt or question took meanwhile, is answered with GA-625, and the receipt waits on.
    """
    found = ARG.fullmatch(arg)
    key = reconcile.parse_difference(found[2]) if found else None
    row = await _waiting(ctx, int(found[1])) if found and key else None
    if row is None or key is None or not _row_stands(row, key):
        await stale(ctx, seams, msg)
        return
    env = seams.env(ctx.timezone)
    unwritten = await capture_store.unwritten_lines(ctx.conn, capture_open.accounts_of(env))
    held = await capture_store.held_lines(ctx.conn)
    if pickable(env, row, unwritten, held, key, hand=False):
        draft = {**new_draft(FLOW), "invoice_id": row.invoice_id, "pick": reconcile.line_key(*key)}
        await go_on(ctx, seams, draft, row)
    elif row.told in capture_store.LISTS:
        await wait(ctx, row, _TAKEN)
    else:
        await stale(ctx, seams, msg)


def _row_stands(row: Captured, key: bank_api.LineKey) -> bool:
    """Say whether a row that names the line of ``key`` is of the last text ``row`` was told.

    A list's row stands for a line that list showed. GA-615 leads to the bank's open lines, so a row
    under it may name any line (R-G65).
    """
    if row.told in capture_store.LISTS:
        return reconcile.line_key(*key) in row.offered
    return row.told == capture_task.NO_PAYMENT


@screen("capnone")
async def _none_of_those(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Ninguno de esos": no line the list showed is proposed again for this receipt, which waits (R-G64).

    The button of a message whose list was said again since carries another mark: it is an old one, so
    it never refuses a line the person did not see.
    """
    found = _NONE_ARG.fullmatch(arg)
    row = await _waiting(ctx, int(found[1])) if found else None
    if (
        found is None
        or row is None
        or row.told not in capture_store.LISTS
        or found[2] != capture_pick.offer_mark(row.offered)
    ):
        await stale(ctx, seams, msg)
        return
    refused = (*row.refused, *(key for key in row.offered if key not in row.refused))
    await wait(ctx, replace(row, refused=refused), _NONE_OF_THOSE)
