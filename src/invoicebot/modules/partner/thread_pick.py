"""The owner's thread picker: No es este hilo, Elegir hilo, Correo nuevo (R-PD10).

The screens live in ``screens_owner.py``; this module reads the customer's registered threads,
stores the owner's choice and rewrites the approved draft through the draft slot after commit.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any
from zoneinfo import ZoneInfo

from invoicebot.channels.base import Button
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.wiring import CallableSlot
from invoicebot.modules.partner import ids, store, texts_es
from invoicebot.modules.partner.approve import _customer_name as customer_name
from invoicebot.modules.partner.approve import _notice_buttons as notice_buttons
from invoicebot.modules.partner.approve import _owner_button as owner_button
from invoicebot.modules.sales import api as sales_api

type DraftWriterSlot = CallableSlot[Callable[..., Awaitable[Any]]] | None


def _setthread_button(quote_id: int, index: int) -> Button:
    """One customer thread's button: titled with its number, carrying quote and index (R-PD10)."""
    base = owner_button("setthread", quote_id, str(index))
    return base.model_copy(update={"id": f"{ids.OWNER_PREFIX}setthread_{quote_id}-{index}"})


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


async def _rewrite_draft(
    task: TaskContext,
    quote_id: int,
    thread: str | None,
    approver: str,
    areas: frozenset[str],
    slot: DraftWriterSlot,
) -> None:
    """Write the approved draft in ``thread`` and tell the owner PD-050 or PD-051 (R-PD10)."""
    async with task.transaction() as conn:
        quote = await sales_api.get_quote(conn, quote_id)
        operation_id = await sales_api.quote_operation(conn, quote_id)
        operation = None if operation_id is None else await store.get_operation(conn, operation_id)
        if quote is None or operation is None:
            return
        customer = await customer_name(conn, areas, quote.customer_id)
    writer = None if slot is None else slot.held
    if writer is None:
        return
    result = await writer(task, quote_id, thread, sales_api.By(approver, task.now()))
    if result is None:
        return
    values: dict[str, Any] = {"operation": operation.number, "link": result.link}
    if thread is not None:
        values.update(
            subject=result.subject,
            customer=customer,
            count=result.count,
            file=result.file_name,
        )
    text_id = texts_es.NO_THREAD if thread is None else texts_es.THREAD_FOUND
    async with task.transaction() as conn:
        await task.notify(conn, approver, text_id, buttons=notice_buttons(task, quote_id, thread), **values)


def _after_rewrite(ctx: ModuleContext, slot: DraftWriterSlot, quote_id: int, thread: str | None) -> None:
    """Register the draft rewrite in ``thread`` after this message commits (R-PD10)."""
    approver, areas = ctx.person, ctx.areas

    async def job(task: TaskContext) -> None:
        await _rewrite_draft(task, quote_id, thread, approver, areas, slot)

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
        buttons.append(_setthread_button(quote_id, index))
    await ctx.reply(
        texts_es.PICK_MAIL_THREAD,
        buttons=(*buttons, new_mail),
        operation=operation.number,
        threads="\n".join(lines),
    )


async def setthread(ctx: ModuleContext, slot: DraftWriterSlot, quote_id: int, index: int | None) -> None:
    """Set the operation's thread to the picked one and rewrite the draft there (R-PD10)."""
    live = await _live_quote(ctx, quote_id)
    if live is None:
        await ctx.reply(texts_es.ALREADY_DECIDED)
        return
    quote, operation = live
    threads = await sales_api.customer_thread_lines(ctx.conn, quote.customer_id)
    if index is None or not 1 <= index <= len(threads):
        await ctx.reply(texts_es.THREAD_REFUSED)
        return
    chosen = threads[index - 1].thread_id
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
