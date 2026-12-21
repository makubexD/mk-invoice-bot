"""The owner's thread picker: No es este hilo, Elegir hilo, Correo nuevo (R-PD10).

The screens live in ``screens_owner.py``; this module reads the customer's registered threads,
stores the owner's choice and rewrites the approved draft through the draft slot after commit.
"""

from __future__ import annotations

import hashlib
from zoneinfo import ZoneInfo

from invoicebot.channels.base import Button
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.modules.partner import ids, store, texts_es
from invoicebot.modules.partner.approve import DraftWriterSlot, owner_button, write_draft_and_notify
from invoicebot.modules.sales import api as sales_api


def _thread_hash(thread_id: str) -> str:
    """A short stable id of a thread for its button, so a moved list cannot pick another (R-PD10)."""
    return hashlib.sha1(thread_id.encode("utf-8"), usedforsecurity=False).hexdigest()[:8]


def _setthread_button(quote_id: int, index: int, thread_id: str) -> Button:
    """One customer thread's button: titled with its number, carrying quote and thread hash (R-PD10)."""
    base = owner_button("setthread", quote_id, str(index))
    return base.model_copy(update={"id": f"{ids.OWNER_PREFIX}setthread_{quote_id}-{_thread_hash(thread_id)}"})


async def _live_quote(ctx: ModuleContext, quote_id: int) -> tuple[sales_api.Quote, store.Operation] | None:
    """The quotation and its operation when it is approved and not sent; else None (R-PD10)."""
    quote = await sales_api.get_quote(ctx.conn, quote_id)
    if quote is None or quote.state != "draft":
        return None
    operation_id = await sales_api.quote_operation(ctx.conn, quote_id)
    version = await sales_api.current_version(ctx.conn, quote_id)
    if operation_id is None or version is None or version.state != "approved":
        return None
    operation = await store.get_operation(ctx.conn, operation_id)
    return None if operation is None else (quote, operation)


def _after_rewrite(ctx: ModuleContext, slot: DraftWriterSlot, quote_id: int, thread: str | None) -> None:
    """Register the draft rewrite in ``thread`` after this message commits (R-PD10)."""
    approver, areas = ctx.person, ctx.areas

    async def job(task: TaskContext) -> None:
        await write_draft_and_notify(task, quote_id, approver, areas, slot, thread)

    ctx.after_commit(job)


async def nothread(ctx: ModuleContext, _slot: DraftWriterSlot, quote_id: int) -> None:
    """No es este hilo: offer another thread or a new mail, clearing nothing (R-PD10)."""
    if await _live_quote(ctx, quote_id) is None:
        await ctx.reply(texts_es.ALREADY_DECIDED)
        return
    buttons = (
        owner_button("pickthread", quote_id, ctx.texts[texts_es.PICK_THREAD]),
        owner_button("newmail", quote_id, ctx.texts[texts_es.NEW_MAIL]),
    )
    await ctx.reply(texts_es.NOT_THIS_THREAD, buttons=buttons)


async def pickthread(ctx: ModuleContext, _slot: DraftWriterSlot, quote_id: int) -> None:
    """Elegir hilo: list the customer's registered threads or say there are none (R-PD10)."""
    live = await _live_quote(ctx, quote_id)
    if live is None:
        await ctx.reply(texts_es.ALREADY_DECIDED)
        return
    quote, operation = live
    threads = await sales_api.customer_thread_lines(ctx.conn, quote.customer_id)
    new_mail = owner_button("newmail", quote_id, ctx.texts[texts_es.NEW_MAIL])
    if not threads:
        await ctx.reply(texts_es.NO_CUSTOMER_THREADS, buttons=(new_mail,))
        return
    zone = ZoneInfo(ctx.timezone)
    lines: list[str] = []
    buttons: list[Button] = []
    for index, thread in enumerate(threads, start=1):
        date = thread.created_at.astimezone(zone).strftime("%d/%m/%Y")
        lines.append(ctx.texts[texts_es.THREAD_LINE].format(n=index, contact=thread.contact, date=date))
        buttons.append(_setthread_button(quote_id, index, thread.thread_id))
    await ctx.reply(
        texts_es.PICK_MAIL_THREAD,
        buttons=(*buttons, new_mail),
        operation=operation.number,
        threads="\n".join(lines),
    )


async def setthread(ctx: ModuleContext, slot: DraftWriterSlot, quote_id: int, thread_ref: str | None) -> None:
    """Set the operation's thread to the one whose hash is ``thread_ref`` and rewrite there (R-PD10)."""
    live = await _live_quote(ctx, quote_id)
    if live is None:
        await ctx.reply(texts_es.ALREADY_DECIDED)
        return
    quote, operation = live
    threads = await sales_api.customer_thread_lines(ctx.conn, quote.customer_id)
    chosen = next((one.thread_id for one in threads if _thread_hash(one.thread_id) == thread_ref), None)
    if chosen is None:
        await ctx.reply(texts_es.THREAD_REFUSED)
        return
    if operation.thread_id != chosen:
        await store.set_thread(ctx.conn, operation.id, chosen)
        _after_rewrite(ctx, slot, quote_id, chosen)
    await ctx.reply(texts_es.THREAD_SET, operation=operation.number)


async def newmail(ctx: ModuleContext, slot: DraftWriterSlot, quote_id: int) -> None:
    """Correo nuevo: rewrite the approved draft with no thread; the job sends PD-051 (R-PD10)."""
    if await _live_quote(ctx, quote_id) is None:
        await ctx.reply(texts_es.ALREADY_DECIDED)
        return
    _after_rewrite(ctx, slot, quote_id, None)
