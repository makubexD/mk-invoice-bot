"""The partner quotation builder: start choice, operation picker and blank line entry (R-PD2, R-PD5)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from decimal import Decimal
from typing import Any, Final

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.amounts import money
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.screens import page_turns
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.partner import ids, screens_markup, store, texts_es
from invoicebot.modules.partner.screens import TABLE, Seams, button
from invoicebot.modules.sales import api as sales_api

screen, step = TABLE.screen, TABLE.step

#: Operations at a time; "Más" takes the next page (R-K45).
_PAGE = 5
#: A number in a button is an id or an offset; more digits than this overflows the database's bigint.
_DIGITS_MAX = 18
#: What a stale or foreign operation tap refuses (PD-070).
_VIEW_ACTION: Final = "ver eso"
#: The catalog's read-only view of the collaborator area (R-PD3).
_AREAS: Final[frozenset[str]] = frozenset({ids.AREA})
#: The focus step that reads one blank line at a time (R-PD5).
LINE_STEP = "partner_build_line"
#: One line's limits: description 1..120, quantity > 0 with 4 decimals, cost >= 0 with 2 decimals.
_DESC_MAX = 120
_QUANTITY = re.compile(r"[0-9]{1,10}(?:[.,][0-9]{1,4})?")
_COST = re.compile(r"[0-9]{1,8}(?:[.,][0-9]{1,2})?")
_CENT = Decimal("0.01")
#: The words for each approval state on the quotation list and card.
_STATE_TEXTS: Final[Mapping[str, str]] = {
    "draft": texts_es.STATE_DRAFT,
    "pending_approval": texts_es.STATE_PENDING,
    "approved": texts_es.STATE_APPROVED,
    "rejected": texts_es.STATE_REJECTED,
}


async def _company(ctx: ModuleContext) -> int | None:
    """The person's active company; when there is none, answer K-006 and return None (R-PD12)."""
    company = await store.company_of(ctx.conn, ctx.person)
    if company is None:
        await ctx.reply("K-006")
    return company


async def _customer_name(ctx: ModuleContext, customer_id: int) -> str:
    """The customer's name through the catalog api, or "Cliente <id>" when the area cannot read it."""
    try:
        party = await catalog_api.get_customer(ctx.conn, _AREAS, customer_id)
    except catalog_api.CatalogDenied:
        return f"Cliente {customer_id}"
    return party.short_name if party is not None else f"Cliente {customer_id}"


async def _checked_operation(ctx: ModuleContext, operation_id: int | None) -> tuple[int, int] | None:
    """The person's company and the operation when it belongs there; else reply PD-070 and return None."""
    company = await _company(ctx)
    if company is None:
        return None
    if operation_id is None or not await store.operation_in_company(ctx.conn, operation_id, company):
        await ctx.reply(texts_es.OWNER_ONLY, action=_VIEW_ACTION)
        return None
    return company, operation_id


def _back(ctx: ModuleContext) -> Button:
    return button("menu", ctx.texts[texts_es.BACK], 0)


def _turns(ctx: ModuleContext, offset: int, has_more: bool) -> tuple[Button, ...]:
    """The picker's "Más" and "Volver" buttons; "Volver" leads to the menu on every page."""
    back = _back(ctx)
    more = button("new", ctx.texts[texts_es.MORE], offset + _PAGE)
    turns = page_turns(offset, has_more, more, back)
    return turns if offset else (*turns, back)


def _copy_turns(ctx: ModuleContext, operation_id: int, offset: int, has_more: bool) -> tuple[Button, ...]:
    """The past quotations' "Más" and "Volver" buttons, keeping the chosen operation (R-PD5)."""
    back = _back(ctx)
    more = button("copy", ctx.texts[texts_es.MORE], f"{operation_id}_{offset + _PAGE}")
    turns = page_turns(offset, has_more, more, back)
    return turns if offset else (*turns, back)


def _mine_turns(ctx: ModuleContext, offset: int, has_more: bool) -> tuple[Button, ...]:
    """Mis cotizaciones' "Más" and "Volver" buttons (R-PD2)."""
    back = _back(ctx)
    more = button("mine", ctx.texts[texts_es.MORE], offset + _PAGE)
    turns = page_turns(offset, has_more, more, back)
    return turns if offset else (*turns, back)


def _state_text(ctx: ModuleContext, state: str) -> str:
    """The approval state in words (R-PD4)."""
    text_id = _STATE_TEXTS.get(state)
    return ctx.texts[text_id] if text_id is not None else state


def _copy_arg(arg: str) -> tuple[int | None, int]:
    """The chosen operation id and page offset of a copy button; the offset defaults to the first page."""
    operation_text, _, offset_text = arg.partition("_")
    offset = _number(offset_text) if offset_text else 0
    return _number(operation_text), offset or 0


def _done_button(ctx: ModuleContext, operation_id: int) -> Button:
    return button("done", ctx.texts[texts_es.DONE_BUTTON], operation_id)


def _offset(arg: str) -> int:
    """The page offset in a button; anything else is the first page."""
    value = _number(arg)
    return value if value is not None else 0


def _number(arg: str) -> int | None:
    """The id in a button; None when it is not one."""
    if not (arg.isascii() and arg.isdecimal() and len(arg) <= _DIGITS_MAX):
        return None
    return int(arg)


def _state_int(state: Mapping[str, Any], key: str) -> int | None:
    value = state.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _parse_line(text: str) -> tuple[str, Decimal, Decimal] | None:
    """Read ``descripción; cantidad; costo`` with the blank-line rules, or None when it is not one (R-PD5)."""
    parts = text.split(";")
    if len(parts) != 3:
        return None
    description = parts[0].strip()
    quantity_text = parts[1].strip()
    cost_text = parts[2].strip()
    if not 1 <= len(description) <= _DESC_MAX:
        return None
    if not _QUANTITY.fullmatch(quantity_text) or not _COST.fullmatch(cost_text):
        return None
    quantity = Decimal(quantity_text.replace(",", "."))
    cost = Decimal(cost_text.replace(",", ".")).quantize(_CENT)
    if quantity <= 0 or cost < 0:
        return None
    return description, quantity, cost


async def _show_start(ctx: ModuleContext, operation_id: int) -> None:
    """PD-020: the three ways to start, copy first (R-PD5)."""
    buttons = (
        button("copy", ctx.texts[texts_es.COPY_BUTTON], operation_id),
        button("blank", ctx.texts[texts_es.BLANK_BUTTON], operation_id),
        button("supplier", ctx.texts[texts_es.SUPPLIER_BUTTON], operation_id),
    )
    await ctx.reply(texts_es.HOW_TO_START, buttons=buttons)


@screen("new")
async def _new(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Nueva cotización: pick the operation, or skip the picker when the company has one (PD-029)."""
    company = await _company(ctx)
    if company is None:
        return
    await ctx.close_focus()
    offset = _offset(arg)
    found = await store.operations_of(ctx.conn, company, _PAGE + 1, offset)
    if not found and offset:
        offset, found = 0, await store.operations_of(ctx.conn, company, _PAGE + 1, 0)
    page = found[:_PAGE]
    if not page:
        await ctx.reply(texts_es.NO_OPERATIONS, buttons=(_back(ctx),))
        return
    if len(found) == 1 and offset == 0:
        await _show_start(ctx, page[0].id)
        return
    lines = []
    buttons = []
    for one in page:
        customer = await _customer_name(ctx, one.customer_id)
        lines.append(f"{one.number} · {customer}")
        buttons.append(button("pick", one.number, one.id))
    turns = _turns(ctx, offset, len(found) > _PAGE)
    await ctx.reply(texts_es.PICK_OPERATION, buttons=(*buttons, *turns), lines="\n".join(lines))


@screen("pick")
async def _pick(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """The picked operation's start screen; a foreign or stale operation answers PD-070 (PD-020, R-PD2)."""
    checked = await _checked_operation(ctx, _number(arg))
    if checked is None:
        return
    _, operation_id = checked
    await ctx.close_focus()
    await _show_start(ctx, operation_id)


@screen("copy")
async def _copy(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Copy a past quotation: list the company's past quotations, five to a page (PD-021, R-PD5)."""
    operation_id, offset = _copy_arg(arg)
    checked = await _checked_operation(ctx, operation_id)
    if checked is None:
        return
    company, operation_id = checked
    await ctx.close_focus()
    found = await store.past_quotes(ctx.conn, company, _PAGE + 1, offset)
    if not found and offset:
        offset, found = 0, await store.past_quotes(ctx.conn, company, _PAGE + 1, 0)
    page = found[:_PAGE]
    if not page:
        await ctx.reply(texts_es.NOTHING_TO_COPY, buttons=(_back(ctx),))
        return
    lines = []
    buttons = []
    for one in page:
        customer = await _customer_name(ctx, one.customer_id)
        lines.append(f"{one.number} · {customer} · {money(one.total, one.currency)}")
        buttons.append(button("pastpick", one.number, f"{operation_id}_{one.id}"))
    turns = _copy_turns(ctx, operation_id, offset, len(found) > _PAGE)
    await ctx.reply(texts_es.PICK_PAST, buttons=(*buttons, *turns), lines="\n".join(lines))


def _copied_line(old: sales_api.QuoteLine, cost: Decimal | None) -> sales_api.Line:
    """A new line from a past one: text, quantity and product stay; the cost is re-read or kept old."""
    if cost is None:
        return sales_api.Line(
            old.text,
            old.quantity,
            product_id=old.product_id,
            unit=old.unit,
            cost_pen=old.cost_pen,
            cost_old=True,
        )
    return sales_api.Line(
        old.text,
        old.quantity,
        product_id=old.product_id,
        unit=old.unit,
        cost_pen=cost,
    )


@screen("pastpick")
async def _pastpick(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Copy the picked quotation into a new draft for the chosen operation (PD-026, R-PD5)."""
    operation_text, _, quote_text = arg.partition("_")
    checked = await _checked_operation(ctx, _number(operation_text))
    if checked is None:
        return
    company, operation_id = checked
    quote_id = _number(quote_text)
    if quote_id is None or not await store.quote_in_company(ctx.conn, quote_id, company):
        await ctx.reply(texts_es.OWNER_ONLY, action=_VIEW_ACTION)
        return
    await ctx.close_focus()
    customer_id = await store.operation_customer(ctx.conn, operation_id, company)
    if customer_id is None:
        await ctx.reply(texts_es.OWNER_ONLY, action=_VIEW_ACTION)
        return
    old_lines = await sales_api.quote_lines(ctx.conn, quote_id)
    lines = []
    kept = []
    for old in old_lines:
        cost = None
        if old.product_id is not None:
            cost = await sales_api.reread_cost(ctx.conn, old.product_id, old.text)
        copied = _copied_line(old, cost)
        lines.append(copied)
        if copied.cost_old:
            kept.append(old.text)
    quote = await sales_api.start_quote(
        ctx.conn,
        ctx.person,
        ctx.now,
        seams.series(ctx.timezone),
        customer_id=customer_id,
        operation_id=operation_id,
        lines=lines,
    )
    if kept:
        await ctx.reply(texts_es.KEPT_COSTS, lines="\n".join(kept))
    await screens_markup.ask_method(ctx, quote)


@screen("mine")
async def _mine(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Mis cotizaciones: the company's quotations, five to a page (PD-037, R-PD2)."""
    company = await _company(ctx)
    if company is None:
        return
    await ctx.close_focus()
    offset = _offset(arg)
    found = await store.past_quotes(ctx.conn, company, _PAGE + 1, offset)
    if not found and offset:
        offset, found = 0, await store.past_quotes(ctx.conn, company, _PAGE + 1, 0)
    page = found[:_PAGE]
    if not page:
        await ctx.reply(texts_es.NO_QUOTES, buttons=(_back(ctx),))
        return
    lines = []
    buttons = []
    for one in page:
        customer = await _customer_name(ctx, one.customer_id)
        state = _state_text(ctx, one.state)
        lines.append(f"{one.number} · {customer} · {state} · {money(one.total, one.currency)}")
        buttons.append(button("open", one.number, one.id))
    turns = _mine_turns(ctx, offset, len(found) > _PAGE)
    await ctx.reply(texts_es.MINE, buttons=(*buttons, *turns), lines="\n".join(lines))


@screen("open")
async def _open(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Open one of the company's quotations: card, then markup for a draft (PD-039, R-PD4)."""
    company = await _company(ctx)
    if company is None:
        return
    quote_id = _number(arg)
    if quote_id is None or not await store.quote_in_company(ctx.conn, quote_id, company):
        await ctx.reply(texts_es.OWNER_ONLY, action=_VIEW_ACTION)
        return
    await ctx.close_focus()
    found = await store.company_quote(ctx.conn, quote_id, company)
    quote = await sales_api.get_quote(ctx.conn, quote_id)
    if found is None or quote is None:
        await ctx.reply(texts_es.OWNER_ONLY, action=_VIEW_ACTION)
        return
    customer = await _customer_name(ctx, found.customer_id)
    note = (
        f"\nNota: {found.returned_note}" if found.state == "draft" and found.returned_note is not None else ""
    )
    await ctx.reply(
        texts_es.QUOTE_CARD,
        buttons=(button("mine", ctx.texts[texts_es.BACK], 0),),
        number=found.number,
        customer=customer,
        state=_state_text(ctx, found.state),
        note=note,
    )
    if found.state == "draft":
        await screens_markup.ask_method(ctx, quote)


@screen("supplier")
async def _supplier(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Start from the supplier quote: placeholder until step 10 answers PD-027 (R-PD5)."""
    checked = await _checked_operation(ctx, _number(arg))
    if checked is None:
        return
    await ctx.close_focus()
    await ctx.reply(texts_es.NOTHING_TO_COPY)


@screen("blank")
async def _blank(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Start blank: open the line-entry step and ask for the first line (PD-023, R-PD5)."""
    checked = await _checked_operation(ctx, _number(arg))
    if checked is None:
        return
    _, operation_id = checked
    await ctx.set_focus(LINE_STEP, {"operation_id": operation_id})
    await ctx.reply(texts_es.ASK_LINE, buttons=(_done_button(ctx, operation_id),))


@screen("done")
async def _done(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Listo: close the step and go to markup, or answer PD-028 when no line was added yet (R-PD5)."""
    checked = await _checked_operation(ctx, _number(arg))
    if checked is None:
        return
    _, operation_id = checked
    state: Mapping[str, Any] = {} if ctx.focus is None else ctx.focus.state
    same_operation = _state_int(state, "operation_id") == operation_id
    quote_id = _state_int(state, "quote_id")
    await ctx.close_focus()
    if not same_operation or quote_id is None:
        await ctx.reply(texts_es.NOTHING_TO_SUBMIT)
        return
    quote = await sales_api.get_quote(ctx.conn, quote_id)
    if quote is None:
        await ctx.reply(texts_es.NOTHING_TO_SUBMIT)
        return
    await screens_markup.ask_method(ctx, quote)


@step(LINE_STEP)
async def _typed_line(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    """Read one line; the first creates the quotation and later ones append to it (PD-024, R-PD5)."""
    state: Mapping[str, Any] = {} if ctx.focus is None else ctx.focus.state
    checked = await _checked_operation(ctx, _state_int(state, "operation_id"))
    if checked is None:
        await ctx.close_focus()
        return
    company, operation_id = checked
    parsed = _parse_line(text)
    if parsed is None:
        await ctx.reply(texts_es.BAD_LINE, buttons=(_done_button(ctx, operation_id),))
        return
    description, quantity, cost = parsed
    line = sales_api.Line(description, quantity, cost_pen=cost)
    quote_id = _state_int(state, "quote_id")
    if quote_id is None:
        customer_id = await store.operation_customer(ctx.conn, operation_id, company)
        if customer_id is None:
            await ctx.close_focus()
            await ctx.reply(texts_es.OWNER_ONLY, action=_VIEW_ACTION)
            return
        quote = await sales_api.start_quote(
            ctx.conn,
            ctx.person,
            ctx.now,
            seams.series(ctx.timezone),
            customer_id=customer_id,
            operation_id=operation_id,
            lines=[line],
        )
        quote_id = quote.id
    else:
        if not await sales_api.append_line(ctx.conn, ctx.person, ctx.now, quote_id, line):
            await ctx.close_focus()
            await ctx.reply(texts_es.ALREADY_DECIDED)
            return
    lines = (_state_int(state, "lines") or 0) + 1
    await ctx.set_focus(LINE_STEP, {"operation_id": operation_id, "quote_id": quote_id, "lines": lines})
    await ctx.reply(
        texts_es.LINE_ADDED,
        buttons=(_done_button(ctx, operation_id),),
        n=lines,
        text=description,
    )
