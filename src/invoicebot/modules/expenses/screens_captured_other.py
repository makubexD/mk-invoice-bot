"""A captured receipt's payment picked from an account of another currency (R-G67).

"Pagos en otra moneda", a row of "Elegir el pago", lists the open lines of the accounts whose currency
is not the receipt's, for the person who may use "Elegir el pago". The nearest day comes first: the
amounts are of two currencies and say nothing about which line is nearer. No button holds anything: a
tap is read against the receipt and the lines as they are now.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.expenses import capture_open, capture_pick, capture_task
from invoicebot.modules.expenses.capture_store import Captured
from invoicebot.modules.expenses.records import ExpensesEnv
from invoicebot.modules.expenses.screens import Seams, button, screen
from invoicebot.modules.expenses.screens_captured import book_row_first, may_choose
from invoicebot.modules.expenses.screens_captured_pick import MORE_ARG, lines_now, reach_of, waiting_receipt
from invoicebot.modules.expenses.screens_proof import stale
from invoicebot.modules.expenses.texts_es import PIECES

_OTHER_LINES: Final = "GA-649"
_NO_OTHER_LINES: Final = "GA-650"


async def _receipt(ctx: ModuleContext, env: ExpensesEnv, invoice_id: int) -> Captured | None:
    """Return the receipt of ``invoice_id``, its row locked, while this person may pick its payment here.

    The receipt waits for this person, who may choose its payment (``may_choose``), and an account has
    another currency than the receipt's.
    """
    row = await waiting_receipt(ctx, invoice_id)
    if row is None or not may_choose(ctx, row) or not capture_open.other_wanted_of(env, row).codes:
        return None
    return row


@screen("capother")
async def _other_currency(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Pagos en otra moneda", and its pages: the open lines of another currency's accounts (R-G67).

    GA-649 with ``capture_pick.LIST_MAX`` lines from the one the button names, the nearest day first,
    or GA-650 when there is none. As on "Elegir el pago", the book is looked at first, and nothing else
    is saved: the receipt stays told GA-615, and every button of the list is read as a new tap.
    """
    found = MORE_ARG.fullmatch(arg)
    env = seams.env(ctx.timezone)
    row = await _receipt(ctx, env, int(found[1])) if found else None
    if found is None or row is None:
        await stale(ctx, seams, msg)
        return
    if await book_row_first(ctx, seams, msg, row):
        return
    lines = capture_open.other_lines_of(env, row, *await lines_now(ctx, env))
    first, last = reach_of(ctx.settings, row)
    if not lines:
        await ctx.reply(_NO_OTHER_LINES, buttons=(_back(ctx, row, 0),), first=first, last=last)
        return
    # A page past the end is of a list that got shorter since: the first page.
    start = int(found[2]) if int(found[2]) < len(lines) else 0
    values = capture_task.receipt_values(ctx.settings, row)
    await ctx.reply(
        _OTHER_LINES, buttons=_page(ctx, env, row, lines, start), first=first, last=last, **values
    )


def _page(
    ctx: ModuleContext, env: ExpensesEnv, row: Captured, lines: Sequence[bank_api.OpenLine], start: int
) -> tuple[Button, ...]:
    """The rows of the page that begins at ``start``, then "Más" while lines are left, and "Volver"."""
    shown = lines[start : start + capture_pick.LIST_MAX]
    accounts = capture_open.accounts_of(env)
    rows = [
        capture_task.line_button(ctx.settings, accounts[line.code], row, line, name="capxline")
        for line in shown
    ]
    end = start + len(shown)
    if end < len(lines):
        rows.append(button("capother", ctx.texts[PIECES["more"]], f"{row.invoice_id}_{end}"))
    return (*rows, _back(ctx, row, start))


def _back(ctx: ModuleContext, row: Captured, start: int) -> Button:
    """ "Volver": to "Elegir el pago" from the first page, to the first page from the others."""
    return button("capother" if start else "capmore", ctx.texts[PIECES["back"]], f"{row.invoice_id}_0")
