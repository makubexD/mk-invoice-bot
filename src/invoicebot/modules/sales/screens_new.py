""" "Nueva cotización": find the customer, confirm, create the draft (R-Q23)."""

from __future__ import annotations

import logging

from invoicebot.channels.base import BUTTONS_LABEL_MAX_CHARS, Button, InboundMessage
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.sales import drive, records
from invoicebot.modules.sales.audit import By
from invoicebot.modules.sales.screens import Seams, button, screen, step
from invoicebot.modules.sales.settings import DEFAULT_LANGUAGE

logger = logging.getLogger(__name__)

#: The focus steps: asking the name, waiting for "Es este", creating, and asking the lines (VE-006).
ASK, CONFIRM, CREATING, LINES = "new_customer", "new_confirm", "new_creating", "lines"
#: A list shows this many customers, then "Más" (R-Q19).
_PAGE = 9


@screen("new")
async def _new(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, _arg: str) -> None:
    await ctx.set_focus(ASK, {})
    await ctx.reply("VE-002")


@step(ASK)
async def _search(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, text: str) -> None:
    await _show_hits(ctx, text, 0)


@screen("more")
async def _more(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if ctx.focus is None or "text" not in ctx.focus.state or not arg.isdecimal():
        await _new(ctx, seams, msg, "")
        return
    await _show_hits(ctx, str(ctx.focus.state["text"]), int(arg))


async def _show_hits(ctx: ModuleContext, text: str, offset: int) -> None:
    hits = await catalog_api.search_customers(ctx.conn, ctx.areas, text, offset=offset, limit=_PAGE + 1)
    if not hits:
        await ctx.set_focus(ASK, {})
        await ctx.reply("VE-005", text=text)
        return
    if len(hits) == 1 and offset == 0:
        await _confirm(ctx, hits[0].id)
        return
    rows = [
        button("cust", hit.title[:BUTTONS_LABEL_MAX_CHARS], hit.id, hit.detail or None)
        for hit in hits[:_PAGE]
    ]
    if len(hits) > _PAGE:
        rows.append(button("more", ctx.texts["VE-177"], offset + _PAGE))
    await ctx.set_focus(ASK, {"text": text})
    await ctx.reply("VE-004", buttons=tuple(rows), text=text)


@screen("cust")
async def _picked(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if not arg.isdecimal():
        await _new(ctx, seams, msg, "")
        return
    await _confirm(ctx, int(arg))


async def _confirm(ctx: ModuleContext, customer_id: int) -> None:
    """VE-003 with the currency and the terms the quotation will start with."""
    customer = await catalog_api.get_customer(ctx.conn, ctx.areas, customer_id)
    if customer is None:
        await ctx.set_focus(ASK, {})
        await ctx.reply("VE-002")
        return
    buttons: tuple[Button, ...] = (
        button("pick", ctx.texts["VE-110"], customer.id),
        button("new", ctx.texts["VE-111"]),
    )
    await ctx.set_focus(CONFIRM, {"customer": customer.id})
    await ctx.reply(
        "VE-003",
        buttons=buttons,
        customer=customer.short_name,
        country=customer.country or ("Perú" if customer.ruc else "—"),
        currency=customer.currency,
        terms=ctx.texts["VE-303"],
    )


@screen("pick")
async def _pick(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Es este": leave the step now, so a second press finds nothing to confirm; create after."""
    focus = ctx.focus
    if focus is None or focus.step != CONFIRM or str(focus.state.get("customer")) != arg:
        if focus is None or focus.step != CREATING:
            await _new(ctx, seams, msg, "")
        return
    await ctx.set_focus(CREATING, {})

    async def create(task: TaskContext) -> None:
        await create_draft(task, seams, msg, int(arg))

    ctx.after_commit(create)


async def create_draft(task: TaskContext, seams: Seams, msg: InboundMessage, customer_id: int) -> None:
    """Create the draft with its number and file, then ask for the lines (R-Q22, R-Q23).

    Runs after the message's commit. Without the operations folder's names there is no record and no
    number (VE-092). A Drive failure after that keeps the record: the next write makes what is missing.
    """
    try:
        names = [item.name for item in await seams.folders.children(seams.operations_folder_id)]
    except StorageUnavailable:
        async with task.transaction() as conn:
            ctx = await task.message_context(conn, msg)
            await ctx.reply("VE-092")
        return
    settings = seams.settings.current
    async with task.transaction() as conn:
        ctx = await task.message_context(conn, msg)
        customer = await catalog_api.get_customer(conn, ctx.areas, customer_id)
        if customer is None:
            return
        by = By(ctx.person, ctx.now)
        new = records.NewQuote(
            customer.id, customer.currency, DEFAULT_LANGUAGE, ctx.texts["VE-303"], settings.validity_days
        )
        series = records.Series(settings.number_prefix, task.timezone, names)
        quote = await records.create_quote(conn, by, new, series)
    files = drive.Files(
        task.transaction, seams.folders, seams.sheets, settings, seams.operations_folder_id, task.timezone
    )
    names_in_file = drive.Customer(customer.short_name, customer.legal_name or customer.short_name)
    try:
        await drive.write_file(files, quote.id, by, names_in_file)
    except StorageUnavailable as err:
        logger.warning("the proforma was not written", extra={"error_type": type(err).__name__})
    async with task.transaction() as conn:
        ctx = await task.message_context(conn, msg)
        if ctx.focus is not None and ctx.focus.step == CREATING:
            await ctx.set_focus(LINES, {"quote": quote.id})
        await ctx.reply("VE-006", record=quote.number)
