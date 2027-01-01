"""What the registration message of a receipt from abroad does: "Anular" and "Corregir" (R-G81, E-D894).

Both ask first, and both take the expense back out of the book (:mod:`mail_annul`). "Anular" records that the
mail was refused, so it stays linked to the annulled expense and is never registered by itself again.
"Corregir" puts the mail back on the list and opens R-G80's question on it, where the person types the right
amount, day, account and category; their answer is the amount the next receipts are compared with.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import NamedTuple

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.screens import today
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.expenses import after, expenses, mail_annul, queries, rights
from invoicebot.modules.expenses.book import BOOK_LOCK
from invoicebot.modules.expenses.changes import ExpenseMoved
from invoicebot.modules.expenses.mail_auto import AUTO_ACTOR
from invoicebot.modules.expenses.records import Expense
from invoicebot.modules.expenses.screens import Seams, button, screen
from invoicebot.modules.expenses.screens_card import row_id
from invoicebot.modules.expenses.texts_es import PIECES


async def _gone(ctx: ModuleContext) -> None:
    await ctx.reply("GA-767", buttons=(button("home", ctx.texts[PIECES["back"]]),))


class _Found(NamedTuple):
    """The standing expense a mail registered by itself, that mail's id and its sender's address."""

    expense: Expense
    entry_id: int
    sender: str


async def _registered(ctx: ModuleContext, seams: Seams, arg: str) -> _Found | None:
    """Return the standing expense the mail registered by itself, else say why not.

    Only the admin may take one back. The mail row is held until the turn commits, so two presses at once
    annul it once.
    """
    expense_id = row_id(arg)
    door = seams.mail_door
    if door is None or expense_id is None or not rights.allowed(ctx.areas, "cancel", person=ctx.person):
        await _gone(ctx)
        return None
    mail = await door.registered_mail(ctx.conn, expense_id)
    expense = await expenses.get(ctx.conn, expense_id)
    if mail is None or expense is None or expense.state == "cancelled" or expense.created_by != AUTO_ACTOR:
        await _gone(ctx)
        return None
    return _Found(expense, mail[0], mail[1])


async def _ask(
    ctx: ModuleContext, seams: Seams, arg: str, text_id: str, yes: Callable[[int], Button]
) -> None:
    """Ask once more: ``yes`` makes the button that does it, "Volver" is the other choice."""
    found = await _registered(ctx, seams, arg)
    if found is None:
        return
    expense = found.expense
    vendor, _ = await queries.labels(ctx.conn, expense)
    rows = (yes(expense.id), button("home", ctx.texts[PIECES["back"]]))
    await ctx.reply(
        text_id,
        buttons=rows,
        record=expense.number,
        number=expense.number,
        address=found.sender,
        vendor=vendor,
    )


async def _annul(ctx: ModuleContext, seams: Seams, expense: Expense) -> bool:
    """Take the expense back out of the book; False, after telling why, when it cannot be.

    The book lock is held while the rows are decided, so no sync places a row between the look and the
    delete; the sheet is brought up to date once the turn commits.
    """
    env = seams.env(ctx.timezone)
    try:
        async with BOOK_LOCK:
            await mail_annul.annul(ctx.conn, env, expense.id, actor=ctx.person, now=ctx.now, today=today(ctx))
    except mail_annul.CannotAnnul as err:
        back = (button("home", ctx.texts[PIECES["back"]]),)
        if err.reason == "bank":
            await ctx.reply("GA-784", buttons=back, record=expense.number, number=expense.number)
        else:
            await _gone(ctx)
        return False
    except ExpenseMoved:
        await _gone(ctx)
        return False
    ctx.after_commit(after.after_message(env, expense.id, person=ctx.person, rewrite=False))
    return True


@screen("autovoid")
async def _ask_void(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Ask whether to annul, and to take the address off the vendor's list (GA-766)."""
    await _ask(
        ctx, seams, arg, "GA-766", lambda id_: button("autovoidok", ctx.texts[PIECES["void_mail_ok"]], id_)
    )


@screen("autovoidok")
async def _void(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Annul the expense, refuse its mail for good and take its address off the vendor's list (GA-768)."""
    found = await _registered(ctx, seams, arg)
    if found is None or seams.mail_door is None:
        return
    expense = found.expense
    vendor, _ = await queries.labels(ctx.conn, expense)
    if not await _annul(ctx, seams, expense):
        return
    await seams.mail_door.refuse(ctx.conn, found.entry_id, expense.id)
    back = (button("home", ctx.texts[PIECES["back"]]),)
    try:
        removed = await catalog_api.remove_vendor_email(
            ctx.conn, ctx.areas, expense.party_id, found.sender, actor=ctx.person, now=ctx.now
        )
    except (
        catalog_api.CatalogDenied,
        ValueError,
    ):  # may not edit the vendor, or it is hidden: the list stays
        removed = False
    if not removed:
        await ctx.reply("GA-787", buttons=back, record=expense.number, number=expense.number)
        return
    await ctx.reply(
        "GA-768",
        buttons=back,
        record=expense.number,
        number=expense.number,
        address=found.sender,
        vendor=vendor,
    )


@screen("autofix")
async def _ask_fix(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Ask whether to correct (GA-769)."""
    await _ask(
        ctx, seams, arg, "GA-769", lambda id_: button("autofixok", ctx.texts[PIECES["fix_mail_ok"]], id_)
    )


@screen("autofixok")
async def _fix(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Annul the expense and put its mail back on the list, the address still listed (GA-789).

    R-G80's question is opened by the button of the reply, in the next turn: the mailbox is read there, not
    while this turn holds the book lock and its rows.
    """
    found = await _registered(ctx, seams, arg)
    if found is None or seams.mail_door is None:
        return
    expense = found.expense
    if not await _annul(ctx, seams, expense):
        return
    await seams.mail_door.reopen(ctx.conn, found.entry_id, expense.id)
    review = button("abroadmail", ctx.texts[PIECES["review_mail"]], found.entry_id)
    await ctx.reply(
        "GA-789",
        buttons=(review, button("home", ctx.texts[PIECES["back"]])),
        record=expense.number,
        number=expense.number,
    )
