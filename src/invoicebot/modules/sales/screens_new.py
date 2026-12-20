""" "Nueva cotización": find the customer, confirm, create the draft (R-Q23)."""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import Any, Protocol

from psycopg import AsyncConnection

from invoicebot.channels.base import BUTTONS_LABEL_MAX_CHARS, Button, InboundMessage
from invoicebot.kernel import numbers
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.screens import page_turns
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.sales import drive, records
from invoicebot.modules.sales.audit import By
from invoicebot.modules.sales.drafts import keep_draft
from invoicebot.modules.sales.screens import Seams, button, files_of, screen, step
from invoicebot.modules.sales.settings import DEFAULT_LANGUAGE

logger = logging.getLogger(__name__)

#: The focus steps: asking the name, waiting for "Es este", creating, and asking the lines (VE-006).
ASK, CONFIRM, CREATING, LINES = "new_customer", "new_confirm", "new_creating", "lines"
#: A list shows this many customers, then "Más" (R-Q19, R-K45).
_PAGE = 8


@screen("new")
async def _new(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Ask for the customer; ``arg`` is the quotation being copied, if any."""
    await ask_customer(ctx, int(arg) if arg.isdecimal() else None)


async def ask_customer(ctx: ModuleContext, source: int | None) -> None:
    """VE-002; ``source`` is the quotation to copy for that customer (R-Q36, R-K46)."""
    await ctx.set_focus(ASK, {} if source is None else {"from": source})
    await ctx.reply("VE-002", buttons=(button("home", ctx.texts["VE-139"]),))


def _source(ctx: ModuleContext) -> int | None:
    found = None if ctx.focus is None else ctx.focus.state.get("from")
    return None if found is None else int(str(found))


def _copying(ctx: ModuleContext) -> dict[str, int]:
    source = _source(ctx)
    return {} if source is None else {"from": source}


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
        await ctx.set_focus(ASK, _copying(ctx))
        await ctx.reply("VE-005", text=text, buttons=(button("home", ctx.texts["VE-139"]),))
        return
    if len(hits) == 1 and offset == 0:
        await _confirm(ctx, hits[0].id)
        return
    source = _source(ctx)
    rows = [
        button("cust", hit.title[:BUTTONS_LABEL_MAX_CHARS], hit.id, hit.detail or None)
        for hit in hits[:_PAGE]
    ]
    turns = page_turns(
        offset,
        len(hits) > _PAGE,
        button("more", ctx.texts["VE-177"], offset + _PAGE),
        button("more", ctx.texts["VE-139"], 0),
    )
    back = () if offset else (button("new", ctx.texts["VE-139"], "" if source is None else source),)
    await ctx.set_focus(ASK, {"text": text, **_copying(ctx)})
    await ctx.reply("VE-004", buttons=(*rows, *turns, *back), text=text)


@screen("cust")
async def _picked(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if not arg.isdecimal():
        await _new(ctx, seams, msg, "")
        return
    await _confirm(ctx, int(arg))


async def _confirm(ctx: ModuleContext, customer_id: int) -> None:
    """VE-003 with the currency and the terms the quotation will start with."""
    customer = await catalog_api.get_customer(ctx.conn, ctx.areas, customer_id)
    source = _source(ctx)
    if customer is None:
        await ask_customer(ctx, source)
        return
    buttons: tuple[Button, ...] = (
        button("pick" if source is None else "paste", ctx.texts["VE-110"], customer.id),
        button("new", ctx.texts["VE-111"], "" if source is None else source),
    )
    await ctx.set_focus(CONFIRM, {"customer": customer.id, **_copying(ctx)})
    await ctx.reply(
        "VE-003",
        buttons=buttons,
        customer=customer.short_name,
        country=customer.country or ("Perú" if customer.ruc else "—"),
        currency=customer.currency,
        terms=ctx.texts["VE-303"],
    )


async def confirmed(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> bool:
    """ "Es este": leave the step now, so a second press finds nothing to confirm.

    A press that comes after the draft was made finds the lines step: it is ignored too, not
    answered by a new customer search that would read the typed lines as a name.
    """
    focus = ctx.focus
    if focus is None or focus.step != CONFIRM or str(focus.state.get("customer")) != arg:
        if focus is None or focus.step not in (CREATING, LINES):
            await _new(ctx, seams, msg, "")
        return False
    await ctx.set_focus(CREATING, {})
    return True


async def leave_creating(ctx: ModuleContext) -> None:
    """Nothing was made, so the next "Es este" starts over instead of being ignored."""
    if ctx.focus is not None and ctx.focus.step == CREATING:
        await ctx.close_focus()


@screen("pick")
async def _pick(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if not await confirmed(ctx, seams, msg, arg):
        return

    async def create(task: TaskContext) -> None:
        await create_draft(task, seams, msg, int(arg))

    ctx.after_commit(create)


async def create_draft(task: TaskContext, seams: Seams, msg: InboundMessage, customer_id: int) -> None:
    """Create the draft with its number, file and Gmail draft, then ask for the lines (R-Q22, R-Q23)."""
    quote = await new_quote(task, seams, msg, customer_id, None)
    if quote is None:
        return
    async with task.transaction() as conn:
        ctx = await task.message_context(conn, msg)
        if ctx.focus is not None and ctx.focus.step == CREATING:
            await ctx.set_focus(LINES, {"quote": quote.id})
        await ctx.reply("VE-006", record=quote.number, buttons=(button("home", ctx.texts["VE-139"]),))


class Origin(Protocol):
    """What a draft is made from when it may give only one, such as a customer's mail (R-Q24)."""

    async def still_open(self, conn: AsyncConnection[Any]) -> bool:
        """Hold it to the commit and say whether it has no quotation yet; asked before the number."""
        ...

    async def started(self, ctx: ModuleContext, quote: records.Quote) -> None:
        """Fill the new draft in the transaction that made it."""
        ...


async def new_quote(
    task: TaskContext,
    seams: Seams,
    msg: InboundMessage,
    customer_id: int,
    source: records.Quote | None,
    origin: Origin | None = None,
) -> records.Quote | None:
    """The new draft, empty or copied from ``source``, with file and Gmail draft; None when none was made.

    Runs after the message's commit. Without the operations folder's names there is no record and no
    number (VE-092). A Drive failure after that keeps the record: the next write makes what is missing.
    """
    try:
        names = [item.name for item in await seams.folders.children(seams.operations_folder_id)]
    except StorageUnavailable:
        async with task.transaction() as conn:
            ctx = await task.message_context(conn, msg)
            await leave_creating(ctx)
            await ctx.reply("VE-092")
        return None
    settings = seams.settings.current
    async with task.transaction() as conn:
        ctx = await task.message_context(conn, msg)
        customer = await catalog_api.get_customer(conn, ctx.areas, customer_id)
        if customer is None:
            await leave_creating(ctx)
            return None
        if origin is not None and not await origin.still_open(conn):
            return None
        by = By(ctx.person, ctx.now)
        new = records.NewQuote(
            customer.id, customer.currency, DEFAULT_LANGUAGE, ctx.texts["VE-303"], settings.validity_days
        )
        if source is not None:
            old = await records.current_version(conn, source)
            new = replace(new, language=old.language, terms=old.terms, validity_days=old.validity_days)
        series = numbers.Series(settings.number_prefix, task.timezone, names)
        quote = await records.create_quote(conn, by, new, series)
        if source is not None:
            await records.copy_content(conn, by, source, quote)
        if origin is not None:
            await origin.started(ctx, quote)
    names_in_file = drive.Customer(customer.short_name, customer.legal_name or customer.short_name)
    try:
        await drive.write_file(files_of(task, seams), quote.id, by, names_in_file)
    except StorageUnavailable as err:
        logger.warning("the proforma was not written", extra={"error_type": type(err).__name__})
    else:
        await keep_draft(task, seams, quote.id, customer, by)
    return quote
