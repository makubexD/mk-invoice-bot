"""Por cobrar: what customers still owe, and one quotation of it (R-Q45)."""

from __future__ import annotations

import logging
from dataclasses import replace
from uuid import uuid4

from invoicebot.channels.base import BUTTONS_LABEL_MAX_CHARS, Button, InboundMessage
from invoicebot.kernel.mail import MailDraft
from invoicebot.kernel.mail_send import register_thread
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.sales import drafts, ids, payments, records, replies, rights
from invoicebot.modules.sales.screens import SCREENS, Seams, button, screen
from invoicebot.modules.sales.screens_card import (
    LAST_PAGE,
    PAGE,
    customer_name,
    payable,
    visible_quote,
)

logger = logging.getLogger(__name__)


@screen("owed")
async def _owed(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """VE-071 oldest first, by the rights of R-Q49; VE-072 when nothing is owed."""
    offset = int(arg) if arg.isdecimal() else 0
    visible = await rights.creators(ctx.conn, ctx.person, ctx.areas, ctx.now)
    found = await records.list_owed(ctx.conn, visible, offset, LAST_PAGE + 1)
    shown = found if len(found) <= LAST_PAGE else found[:PAGE]
    rows = [await _row(ctx, quote) for quote in shown]
    if len(shown) < len(found):
        rows.append(button("owed", ctx.texts["VE-177"], offset + PAGE))
    rows.append(button("home", ctx.texts["VE-139"]))
    await ctx.close_focus()
    await ctx.reply("VE-071" if shown else "VE-072", buttons=tuple(rows))


async def _row(ctx: ModuleContext, quote: records.Quote) -> Button:
    still = drafts.money(quote.currency, await payments.owed(ctx.conn, quote))
    description = ctx.texts["VE-522"].format(customer=await customer_name(ctx, quote), owed=still)
    return button("owing", quote.number[:BUTTONS_LABEL_MAX_CHARS], quote.id, description)


@screen("owing")
async def _owing(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """VE-073 with "Registrar pago"; one that owes nothing any more shows its card."""
    quote = await visible_quote(ctx, arg)
    if quote is None:
        return
    paid = await payments.received(ctx.conn, quote.id)
    still = await payments.owed(ctx.conn, quote)
    if quote.state == "cancelled" or quote.pay_state not in ("pending", "partial") or still <= 0:
        await SCREENS["open"](ctx, seams, msg, arg)
        return
    rows = [button("pay", ctx.texts["VE-154"], quote.id)] if await payable(ctx, quote) else []
    rows.append(button("remind", ctx.texts["VE-167"], quote.id))
    rows.append(button("owed", ctx.texts["VE-139"]))
    await ctx.close_focus()
    await ctx.reply(
        "VE-073",
        record=quote.number,
        buttons=tuple(rows),
        customer=await customer_name(ctx, quote),
        total=drafts.money(quote.currency, paid + still),
        paid=drafts.money(quote.currency, paid),
        owed=drafts.money(quote.currency, still),
    )


@screen("remind")
async def _remind(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Recordar cliente": a Gmail draft in the customer's thread; the bot sends nothing (E-D153)."""
    if (quote := await visible_quote(ctx, arg)) is None:
        return
    still = await payments.owed(ctx.conn, quote)
    if quote.state == "cancelled" or still <= 0:
        await SCREENS["open"](ctx, seams, msg, arg)
        return
    customer = await catalog_api.get_customer(ctx.conn, ctx.areas, quote.customer_id)
    if customer is None or not customer.emails:
        await ctx.reply("VE-039", customer="" if customer is None else customer.short_name)
        return
    sender = (await records.people_names(ctx.conn)).get(ctx.person, "")
    body = ctx.texts["VE-205"].format(
        contact=await records.contact_who_wrote(ctx.conn, quote.id) or customer.short_name,
        owed=drafts.money(quote.currency, still),
        number=quote.number,
    )
    draft = MailDraft(
        customer.emails,
        f"{body}\n\n{ctx.texts['VE-204'].format(sender=sender)}",
        subject=ctx.texts["VE-201"].format(number=quote.number, customer=customer.short_name),
        thread_id=(await records.mail_state(ctx.conn, quote.id)).thread_id,
    )

    async def leave(task: TaskContext) -> None:
        link = await _leave_draft(task, seams, quote.id, draft)
        async with task.transaction() as conn:
            after = await task.message_context(conn, msg)
            if link is None:
                await after.reply("VE-092", record=quote.number)
            else:
                await after.reply("VE-074", record=quote.number, link=link)

    ctx.after_commit(leave)


async def _leave_draft(task: TaskContext, seams: Seams, quote_id: int, draft: MailDraft) -> str | None:
    """Save the draft and watch its thread; its link, or None when Gmail took none."""
    try:
        # A thread that held only a draft is gone with it.
        if draft.thread_id is not None and not await seams.mail.thread_messages(draft.thread_id):
            draft = replace(draft, thread_id=None)
        saved = await seams.mail.save_draft(draft, uuid4().hex)
    except (StorageUnavailable, ValueError) as err:
        logger.warning("the reminder draft was not saved: %s", type(err).__name__)
        return None
    async with task.transaction() as conn:
        await register_thread(conn, saved.thread_id, ids.NAME, str(quote_id))
    return replies.thread_link(seams.account, saved.thread_id)
