"""A captured receipt's payment picked from an account of another currency (R-G67).

"Pagos en otra moneda", a row of "Elegir el pago", lists the open lines of the accounts whose currency
is not the receipt's, for the person who may use "Elegir el pago". The nearest day comes first: the
amounts are of two currencies and say nothing about which line is nearer. For the same reason no line
"fits": every pick is confirmed with the rate its two amounts imply (GA-651), and "Registrar" takes it on
the person's word. No button holds anything: a tap is read against the receipt and the lines as they are
now. The category and the name that may follow are ``screens_captured``'s.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.report_format import shown_date
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.expenses import capture_open, capture_pick, capture_task, names, reconcile
from invoicebot.modules.expenses.capture_store import Captured
from invoicebot.modules.expenses.format import account_title
from invoicebot.modules.expenses.records import ExpensesEnv
from invoicebot.modules.expenses.screens import Seams, button, screen
from invoicebot.modules.expenses.screens_captured import book_row_first, go_on, may_choose
from invoicebot.modules.expenses.screens_captured_pick import (
    MORE_ARG,
    lines_now,
    named_line,
    pick_draft,
    reach_of,
    waiting_receipt,
)
from invoicebot.modules.expenses.screens_proof import stale
from invoicebot.modules.expenses.texts_es import PIECES

_OTHER_LINES: Final = "GA-649"
_NO_OTHER_LINES: Final = "GA-650"
_CONFIRM: Final = "GA-651"


def _may_pick(ctx: ModuleContext, env: ExpensesEnv, row: Captured) -> bool:
    """Say whether this person may pick the payment of ``row`` from another currency's accounts.

    The person may choose its payment (``may_choose``), and an account has another currency than the
    receipt's.
    """
    return may_choose(ctx, row) and bool(capture_open.other_wanted_of(env, row).codes)


async def _receipt(ctx: ModuleContext, env: ExpensesEnv, invoice_id: int) -> Captured | None:
    """Return the receipt of ``invoice_id``, its row locked, while this person may pick its payment here.

    The receipt waits for this person, who may pick here (``_may_pick``).
    """
    row = await waiting_receipt(ctx, invoice_id)
    return row if row is not None and _may_pick(ctx, env, row) else None


async def _named(ctx: ModuleContext, env: ExpensesEnv, arg: str) -> tuple[Captured, bank_api.OpenLine] | None:
    """Return the receipt and the line of another currency's account that a row or a "Registrar" names.

    The receipt, its row locked, waits for this person, who may pick here (``_may_pick``), and the line
    is one the list would show now (``capture_open.other_lines_of``).
    """
    named = await named_line(ctx, arg)
    if named is None or not _may_pick(ctx, env, named[0]):
        return None
    row, key = named
    lines = capture_open.other_lines_of(env, row, *await lines_now(ctx, env))
    line = next((line for line in lines if capture_pick.key_of(line) == key), None)
    # A line of 0.00 pays nothing, and the two amounts would imply no rate.
    return (row, line) if line is not None and line.line.amount else None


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


# --- The pick: confirmed with its rate, then "Registrar" ---


@screen("capxline")
async def _picked_other_line(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """A row of GA-649: that line paid the receipt; GA-651 asks once more, with the rate (R-G67).

    The text names the receipt's total and the line's amount, each in its own currency, and the soles
    for one dollar they imply: a wrong line shows as an absurd rate, and the person reads it, with no
    limit here. Nothing is saved.
    """
    env = seams.env(ctx.timezone)
    named = await _named(ctx, env, arg)
    if named is None:
        await stale(ctx, seams, msg)
        return
    row, line = named
    account = capture_open.accounts_of(env)[line.code]
    rate = capture_pick.soles_per_dollar(row.total, row.currency, line.line.amount)
    await ctx.reply(
        _CONFIRM,
        buttons=(
            button("capcross", ctx.texts[PIECES["register"]], _line_arg(row, line)),
            button("capother", ctx.texts[PIECES["back"]], f"{row.invoice_id}_0"),
        ),
        amount=names.money(line.line.amount, account.currency),
        paid=shown_date(ctx.settings, line.line.day),
        account=account_title(account),
        rate=f"{rate:.3f}",
        **capture_task.receipt_values(ctx.settings, row),
    )


def _line_arg(row: Captured, line: bank_api.OpenLine) -> str:
    """Return ``<invoice id>_<line key>``, how a button names ``line`` as the payment of ``row``."""
    return f"{row.invoice_id}_{reconcile.line_key(*capture_pick.key_of(line))}"


@screen("capcross")
async def _register_other(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Registrar" on GA-651: the line of another currency paid the receipt, on the person's word (R-G67).

    As on GA-642's "Registrar", a book row that could already be the payment is answered with GA-627
    first. Then ask what the expense still lacks, else open it: the payment is the line's, in its
    account's currency, and the invoice keeps the receipt's.
    """
    env = seams.env(ctx.timezone)
    named = await _named(ctx, env, arg)
    if named is None:
        await stale(ctx, seams, msg)
        return
    row, line = named
    if await book_row_first(ctx, seams, msg, row):
        return
    picked = pick_draft(row, capture_pick.key_of(line))
    await go_on(ctx, seams, {**picked, "chosen": True, "hand": True, "other": True}, row)
