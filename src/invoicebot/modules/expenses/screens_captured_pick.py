"""A captured receipt's payment picked from a list: the lines that fit, or any open line (R-G64, R-G65).

A row of a list carries the receipt and its bank line, and "Ninguno de esos" the receipt and a mark of
the lines its message showed. "Elegir el pago" lists the bank's open lines near the receipt's date, for a
person who sees the bank; a line that is not of the receipt's exact total is confirmed once more
before it is taken (GA-642). Its first page leads to the lines of another currency's accounts, which
are ``screens_captured_other``'s (R-G67). No button holds anything: a tap is read against the receipt
and the lines as they are now. The category and the name that may follow are ``screens_captured``'s.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from dataclasses import replace
from datetime import timedelta
from typing import Final

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.live_settings import LiveSettings
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.report_format import shown_date
from invoicebot.kernel.screens import page_turns
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.expenses import (
    capture_open,
    capture_pick,
    capture_store,
    capture_task,
    names,
    reconcile,
)
from invoicebot.modules.expenses.capture_store import Captured
from invoicebot.modules.expenses.format import account_title
from invoicebot.modules.expenses.records import ExpensesEnv
from invoicebot.modules.expenses.screens import Seams, button, screen
from invoicebot.modules.expenses.screens_captured import (
    ARG,
    FLOW,
    book_row_first,
    go_on,
    may_choose,
    pickable,
    wait,
    waits_for,
)
from invoicebot.modules.expenses.screens_proof import Draft, new_draft, stale
from invoicebot.modules.expenses.texts_es import PIECES

_NONE_OF_THOSE: Final = "GA-646"
_OPEN_LINES: Final = "GA-640"
_NO_OPEN_LINES: Final = "GA-641"
_CONFIRM: Final = "GA-642"
#: ``<invoice id>_<start>`` of "Elegir el pago" and of its pages, both bounded as in ``_NONE_ARG``.
#: "Pagos en otra moneda" and its pages are named the same way (R-G67).
MORE_ARG: Final = re.compile(r"([0-9]{1,18})_([0-9]{1,4})")
#: ``<invoice id>_<mark>`` of "Ninguno de esos", the mark as ``capture_pick.offer_mark`` gives it. Both
#: are bounded because a button's id comes from the channel.
_NONE_ARG: Final = re.compile(r"([0-9]{1,18})_([0-9a-f]{8})")


async def waiting_receipt(ctx: ModuleContext, invoice_id: int) -> Captured | None:
    """Return the receipt of ``invoice_id``, its row locked, while it waits for a payment from this person."""
    row = await capture_store.get(ctx.conn, invoice_id, lock=True)
    return row if row is not None and waits_for(ctx, row) else None


async def named_line(ctx: ModuleContext, arg: str) -> tuple[Captured, bank_api.LineKey] | None:
    """Return the receipt and the bank line a pressed row names, while the receipt waits for this person.

    The receipt's row is locked.
    """
    found = ARG.fullmatch(arg)
    key = reconcile.parse_difference(found[2]) if found else None
    if found is None or key is None:
        return None
    row = await waiting_receipt(ctx, int(found[1]))
    return None if row is None else (row, key)


async def lines_now(
    ctx: ModuleContext, env: ExpensesEnv
) -> tuple[list[bank_api.OpenLine], frozenset[bank_api.LineKey]]:
    """Return the bank lines not yet in the book, and those a receipt holds as its payment."""
    unwritten = await capture_store.unwritten_lines(ctx.conn, capture_open.accounts_of(env))
    return unwritten, await capture_store.held_lines(ctx.conn)


@screen("capline")
async def _picked_line(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """A row of a list: that line paid the receipt; ask what the expense still lacks, else open it (R-G64).

    It is the "Registrar" of GA-612 for that line. A listed line that no longer fits the receipt, or
    that another receipt or question took meanwhile, is answered with GA-625, and the receipt waits on.
    A row of the bank's open lines, under GA-615, is ``_picked_open_line``'s (R-G65).
    """
    named = await named_line(ctx, arg)
    if named is None or not _row_stands(ctx, *named):
        await stale(ctx, seams, msg)
        return
    row, key = named
    env = seams.env(ctx.timezone)
    unwritten, held = await lines_now(ctx, env)
    if row.told not in capture_store.LISTS:
        await _picked_open_line(ctx, seams, msg, row, _hand_line(env, row, unwritten, held, key))
    elif pickable(env, row, unwritten, held, key, how="fits"):
        await go_on(ctx, seams, pick_draft(row, key), row)
    else:
        await wait(ctx, row, capture_store.TAKEN)


def _row_stands(ctx: ModuleContext, row: Captured, key: bank_api.LineKey) -> bool:
    """Say whether a row that names the line of ``key`` is of the last text ``row`` was told.

    A list's row stands for a line that list showed. GA-615 leads to the bank's open lines, so a row
    under it may name any line, for a person who may choose the payment (R-G65).
    """
    if row.told in capture_store.LISTS:
        return reconcile.line_key(*key) in row.offered
    return may_choose(ctx, row)


def pick_draft(row: Captured, key: bank_api.LineKey) -> Draft:
    """Return the draft of a person who picked the line of ``key`` as the payment of ``row``.

    A pick under GA-615 adds ``"chosen"``: it stands only while that text does (R-G65).
    """
    return {**new_draft(FLOW), "invoice_id": row.invoice_id, "pick": reconcile.line_key(*key)}


async def _picked_open_line(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, row: Captured, line: bank_api.OpenLine | None
) -> None:
    """A row of "Elegir el pago": ``line`` paid the receipt, on the person's word (R-G65).

    A line of the receipt's exact total goes on as a list's row does, once the book was looked at, as
    on "Elegir el pago" itself. Any other is confirmed first, GA-642, and so is one that would fit with
    a tip: nobody said the difference is one, so it opens by hand and the tip is offered (R-G66).
    """
    env = seams.env(ctx.timezone)
    if line is None:
        await stale(ctx, seams, msg)
    elif capture_pick.fits(line, capture_open.wanted_of(env, row), env.settings.tip_limit_percent) != 0:
        await _confirm(ctx, env, row, line)
    elif not await book_row_first(ctx, seams, msg, row):
        await go_on(ctx, seams, {**pick_draft(row, capture_pick.key_of(line)), "chosen": True}, row)


def _hand_line(
    env: ExpensesEnv,
    row: Captured,
    unwritten: Sequence[bank_api.OpenLine],
    held: Collection[bank_api.LineKey],
    key: bank_api.LineKey,
) -> bank_api.OpenLine | None:
    """Return the line of ``key`` when a person may name it as the payment of ``row``, else None (R-G65)."""
    lines = capture_open.hand_lines_of(env, row, unwritten, held)
    return next((line for line in lines if capture_pick.key_of(line) == key), None)


async def _confirm(ctx: ModuleContext, env: ExpensesEnv, row: Captured, line: bank_api.OpenLine) -> None:
    """GA-642: the line does not fit the receipt; "Registrar" takes it on the person's word (R-G65).

    The amount is named in the currency of the line's account: with the receipt's unknown, that tap
    is also the person's word for the currency. Nothing is saved.
    """
    account = capture_open.accounts_of(env)[line.code]
    arg = f"{row.invoice_id}_{reconcile.line_key(*capture_pick.key_of(line))}"
    await ctx.reply(
        _CONFIRM,
        buttons=(
            button("caphand", ctx.texts[PIECES["register"]], arg),
            button("capmore", ctx.texts[PIECES["back"]], f"{row.invoice_id}_0"),
        ),
        amount=names.money(line.line.amount, account.currency),
        paid=shown_date(ctx.settings, line.line.day),
        account=account_title(account),
        **capture_task.receipt_values(ctx.settings, row),
    )


@screen("capnone")
async def _none_of_those(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Ninguno de esos": no line the list showed is proposed again for this receipt, which waits (R-G64).

    The button of a message whose list was said again since carries another mark: it is an old one, so
    it never refuses a line the person did not see.
    """
    found = _NONE_ARG.fullmatch(arg)
    row = await waiting_receipt(ctx, int(found[1])) if found else None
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


# --- "Elegir el pago": the bank's open lines, whatever their amount or day (R-G65) ---


@screen("capmore")
async def _choose_payment(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Elegir el pago", and its pages: the open lines a person may name as the payment (R-G65).

    GA-640 with ``capture_pick.LIST_MAX`` lines from the one the button names, the nearest amount
    first, or GA-641 when there is none. GA-615 is not said again once told, so the book is looked at
    first: a row typed since that could be the payment is answered with GA-627. Nothing else is saved:
    the receipt stays told GA-615, and every button of the list is read as a new tap.

    When an account has another currency than the receipt's, GA-641 and the first page of GA-640 end
    with "Pagos en otra moneda" (R-G67). The other pages are full: they do not carry it.
    """
    found = MORE_ARG.fullmatch(arg)
    row = await waiting_receipt(ctx, int(found[1])) if found else None
    if found is None or row is None or not may_choose(ctx, row):
        await stale(ctx, seams, msg)
        return
    if await book_row_first(ctx, seams, msg, row):
        return
    env = seams.env(ctx.timezone)
    lines = capture_open.hand_lines_of(env, row, *await lines_now(ctx, env))
    first, last = reach_of(ctx.settings, row)
    if not lines:
        await ctx.reply(_NO_OPEN_LINES, buttons=_other_currency(ctx, env, row), first=first, last=last)
        return
    # A page past the end is of a list that got shorter since: the first page.
    start = int(found[2]) if int(found[2]) < len(lines) else 0
    shown = lines[start : start + capture_pick.LIST_MAX]
    accounts = capture_open.accounts_of(env)
    rows = [capture_task.line_button(ctx.settings, accounts[line.code], row, line) for line in shown]
    turns = page_turns(
        start,
        start + len(shown) < len(lines),
        button("capmore", ctx.texts[PIECES["more"]], f"{row.invoice_id}_{start + len(shown)}"),
        button("capmore", ctx.texts[PIECES["back"]], f"{row.invoice_id}_0"),
    )
    other = _other_currency(ctx, env, row) if start == 0 else ()
    values = capture_task.receipt_values(ctx.settings, row)
    await ctx.reply(_OPEN_LINES, buttons=(*rows, *turns, *other), first=first, last=last, **values)


def reach_of(settings: LiveSettings, row: Captured) -> tuple[str, str]:
    """Return, as shown, the first and the last day a pick by hand reaches for ``row`` (R-G65)."""
    reach = timedelta(days=capture_pick.HAND_DAYS)
    return shown_date(settings, row.issued_on - reach), shown_date(settings, row.issued_on + reach)


def _other_currency(ctx: ModuleContext, env: ExpensesEnv, row: Captured) -> tuple[Button, ...]:
    """The row "Pagos en otra moneda", when an account has another currency than the receipt's (R-G67)."""
    if not capture_open.other_wanted_of(env, row).codes:
        return ()
    return (button("capother", ctx.texts[PIECES["capture_currency"]], f"{row.invoice_id}_0"),)


@screen("caphand")
async def _register_by_hand(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Registrar" on GA-642: the line paid the receipt, on the person's word (R-G65).

    Ask what the expense still lacks, else open it with that line's amount on that line's day. As on
    "Elegir el pago", a book row that could already be the payment is answered with GA-627 first.
    """
    named = await named_line(ctx, arg)
    if named is None or not may_choose(ctx, named[0]):
        await stale(ctx, seams, msg)
        return
    row, key = named
    env = seams.env(ctx.timezone)
    if not pickable(env, row, *await lines_now(ctx, env), key, how="hand"):
        await stale(ctx, seams, msg)
        return
    if await book_row_first(ctx, seams, msg, row):
        return
    await go_on(ctx, seams, {**pick_draft(row, key), "chosen": True, "hand": True}, row)
