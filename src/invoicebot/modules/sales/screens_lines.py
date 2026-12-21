"""The lines of a draft: take what is typed and settle each line's product (R-Q25).

A line without a product stays on the record, so the questions about it survive a focus that
timed out. Each question's buttons name the draft and the line, so a late press is safe.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

from invoicebot.channels.base import BUTTONS_LABEL_MAX_CHARS, Button, InboundMessage
from invoicebot.kernel import typed_lines
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.screens import page_turns
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.purchases import api as purchases_api
from invoicebot.modules.sales import drafts, records
from invoicebot.modules.sales.audit import By
from invoicebot.modules.sales.screens import Seams, button, buy_buttons, screen, step
from invoicebot.modules.sales.screens_new import LINES

#: The focus steps while a product is being created.
NAME, CATEGORY = "product_name", "product_category"
#: A list shows this many categories, then "Más" (R-Q19, R-K45).
_PAGE = 8
#: Candidates in VE-013, with "Crear", "Quitar" and "Volver" still under a list's 10 rows (R-K46).
# shortcut: an 8th candidate is not listed; typing its exact name still matches it.
_OFFER_ROWS = 7


@screen("lines")
async def _lines(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """Ask for the lines again; a press on what is no longer a draft shows its card (R-Q38, R-K46)."""
    if (quote := await drafts.draft_or_card(ctx, seams, msg, arg, for_edit=True)) is not None:
        await ask_lines(ctx, quote)


async def ask_lines(ctx: ModuleContext, quote: records.Quote) -> None:
    """VE-006 with "Volver" to the menu, the focus on the draft's lines (R-Q23, R-K46)."""
    await ctx.set_focus(LINES, {"quote": quote.id})
    await ctx.reply("VE-006", record=quote.number, buttons=(button("home", ctx.texts["VE-139"]),))


@screen("buy")
async def _buy(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """Hand the draft's lines to Compras; a press on what is no longer a draft shows its card."""
    if (quote := await drafts.draft_or_card(ctx, seams, msg, arg)) is None:
        return
    if ctx.module_on("purchases"):
        wanted = [(line.product_id, line.quantity) for line in await drafts.lines_of(ctx, quote)]
        if await purchases_api.start_request(ctx, quote.number, quote.folder_id, wanted):
            return
    await ask_next(ctx, seams, quote)


@step(LINES)
async def _typed(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    quote = await drafts.focused(ctx, seams, msg, for_edit=True)
    if quote is None:
        return
    typed = typed_lines.parse("\n".join(msg.text_lines) or text)
    kept = await drafts.lines_of(ctx, quote)
    if typed.over or len(kept) + len(typed.lines) > typed_lines.LINE_ROWS:
        await ctx.reply("VE-091", n=typed_lines.LINE_ROWS)
        return
    for index, line in enumerate(typed.unread):
        last = not typed.lines and index == len(typed.unread) - 1
        buttons = (button("lines", ctx.texts["VE-139"], quote.id),) if last else ()
        await ctx.reply("VE-008", line=line, buttons=buttons)
    if not typed.lines:
        return
    await save(ctx, seams, msg, quote, [*kept, *await matched(ctx, seams, typed.lines)])


async def matched(
    ctx: ModuleContext, seams: Seams, typed: Sequence[typed_lines.TypedLine]
) -> list[records.Line]:
    """The typed lines, each with its product when the catalog is sure of it (R-Q25)."""
    matches = await catalog_api.match_names(
        ctx.conn, ctx.areas, [line.product for line in typed], seams.matching
    )
    return [
        records.Line(line.product, line.quantity)
        if found.product is None
        else _with_product(records.Line(line.product, line.quantity), found.product)
        for line, found in zip(typed, matches, strict=True)
    ]


@screen("prod")
async def _chosen(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    quote_and_line, _, product_id = arg.rpartition("_")
    target = await _target(ctx, seams, msg, quote_and_line)
    if target is None or not product_id.isdecimal():
        return
    quote, kept, index = target
    product = await catalog_api.get_product(ctx.conn, ctx.areas, int(product_id))
    if product is None:
        await ask_next(ctx, seams, quote)
        return
    await save(ctx, seams, msg, quote, _settled(kept, index, product))


@screen("drop")
async def _drop(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if (target := await _target(ctx, seams, msg, arg)) is None:
        return
    quote, kept, index = target
    await save(ctx, seams, msg, quote, [*kept[:index], *kept[index + 1 :]])


@screen("near")
async def _near(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if (target := await _target(ctx, seams, msg, arg)) is None:
        return
    quote, kept, index = target
    found = await catalog_api.similar_products(ctx.conn, ctx.areas, kept[index].text)
    await _offer(ctx, quote, kept[index], found)


@screen("make")
async def _make(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if (target := await _target(ctx, seams, msg, arg)) is None:
        return
    quote, kept, index = target
    await ctx.set_focus(NAME, {"quote": quote.id, "line": drafts.token(kept[index])})
    await ctx.reply("VE-010", buttons=(button("lines", ctx.texts["VE-139"], quote.id),))


@step(NAME)
async def _named(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, text: str) -> None:
    if ctx.focus is None:
        await ctx.reply("VE-010")
        return
    quote_id = ctx.focus.state["quote"]
    name = " ".join(text.split())
    if not catalog_api.NAME_MIN <= len(name) <= catalog_api.NAME_MAX:
        await ctx.reply("VE-010", buttons=(button("lines", ctx.texts["VE-139"], quote_id),))
        return
    await ctx.set_focus(CATEGORY, {**ctx.focus.state, "name": name})
    await _categories(ctx, 0)


@step(CATEGORY)
async def _category_typed(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, _text: str) -> None:
    await _categories(ctx, 0)


@screen("cats")
async def _more_categories(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    if ctx.focus is not None and ctx.focus.step == CATEGORY and arg.isdecimal():
        await _categories(ctx, int(arg))


@screen("cat")
async def _create(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """Create the product in the picked category and give it to the line (R-Q25, R-C14)."""
    focus = ctx.focus
    if focus is None or focus.step != CATEGORY or not arg.isdecimal():
        return
    target = await _target(ctx, seams, msg, f"{focus.state['quote']}_{focus.state['line']}")
    if target is None:
        return
    quote, kept, index = target
    request = catalog_api.ProductRequest(str(focus.state["name"]), int(arg), None, None, 1, "typed", None)
    try:
        product, found = await catalog_api.create_product(
            ctx.conn, ctx.areas, request, matching=seams.matching, actor=ctx.person, now=ctx.now
        )
    except ValueError:  # the category was hidden since the list was shown
        await _categories(ctx, 0)
        return
    if found.kind == "new":
        await ctx.reply("VE-012")
    await ctx.set_focus(LINES, {"quote": quote.id})
    await save(ctx, seams, msg, quote, _settled(kept, index, product))


async def _categories(ctx: ModuleContext, offset: int) -> None:
    found = await catalog_api.product_categories(ctx.conn, ctx.areas)
    rows = [
        button("cat", category.name[:BUTTONS_LABEL_MAX_CHARS], category.id, category.name)
        for category in found[offset : offset + _PAGE]
    ]
    turns = page_turns(
        offset,
        len(found) > offset + _PAGE,
        button("cats", ctx.texts["VE-177"], offset + _PAGE),
        button("cats", ctx.texts["VE-139"], 0),
    )
    if offset == 0 and ctx.focus is not None:
        turns = (*turns, button("lines", ctx.texts["VE-139"], ctx.focus.state["quote"]))
    await ctx.reply("VE-011", buttons=(*rows, *turns))


async def _target(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str
) -> tuple[records.Quote, list[records.Line], int] | None:
    """The draft, its lines and the line ``<quote>_<token>`` names.

    None when the draft cannot be changed; also when the line is settled or gone, after asking
    what is still open.
    """
    quote_id, _, token = arg.partition("_")
    if not (quote_id.isdecimal() and token.isdecimal()):
        return None
    quote = await drafts.draft_or_card(ctx, seams, msg, quote_id, for_edit=True)
    if quote is None:
        return None
    kept = await drafts.lines_of(ctx, quote)
    for index, line in enumerate(kept):
        if line.product_id is None and drafts.token(line) == int(token):
            return quote, kept, index
    await ask_next(ctx, seams, quote)
    return None


def _with_product(line: records.Line, product: catalog_api.Product) -> records.Line:
    return replace(line, text=product.name, product_id=product.id, unit=product.export_unit)


def _settled(kept: Sequence[records.Line], index: int, product: catalog_api.Product) -> list[records.Line]:
    """The lines with ``product`` on every open line that has the same text."""
    typed = kept[index].text
    return [
        _with_product(line, product) if line.product_id is None and line.text == typed else line
        for line in kept
    ]


async def save(
    ctx: ModuleContext,
    seams: Seams,
    msg: InboundMessage,
    quote: records.Quote,
    changed: Sequence[records.Line],
) -> None:
    """Keep the lines; after the commit write the file and ask what is still open."""
    await records.replace_lines(ctx.conn, By(ctx.person, ctx.now), quote, changed)

    async def ask(after: ModuleContext, written: records.Quote) -> None:
        await ask_next(after, seams, written)

    drafts.write_then(ctx, seams, msg, quote, ask)


async def ask_next(ctx: ModuleContext, seams: Seams, quote: records.Quote) -> None:
    """Ask about the first line without a product; with none, show the lines (VE-007)."""
    kept = await drafts.lines_of(ctx, quote)
    open_line = next((line for line in kept if line.product_id is None), None)
    if open_line is not None:
        [found] = await catalog_api.match_names(ctx.conn, ctx.areas, [open_line.text], seams.matching)
        candidates = found.candidates if found.product is None else (found.product,)
        if candidates:
            await _offer(ctx, quote, open_line, candidates)
            return
        arg = f"{quote.id}_{drafts.token(open_line)}"
        buttons = (
            button("make", ctx.texts["VE-115"], arg),
            button("near", ctx.texts["VE-116"], arg),
            button("drop", ctx.texts["VE-117"], arg),
            button("lines", ctx.texts["VE-139"], quote.id),
        )
        await ctx.reply("VE-009", buttons=buttons, text=open_line.text)
        return
    if not kept:
        if ctx.focus is None or ctx.focus.module == ctx.module.name:
            await ask_lines(ctx, quote)
        else:
            await ctx.reply("VE-006", record=quote.number)
        return
    ready = (
        button("price", ctx.texts["VE-113"], quote.id),
        *buy_buttons(ctx, quote.id),
        button("exit", ctx.texts["VE-114"]),
        button("lines", ctx.texts["VE-139"], quote.id),
    )
    await ctx.reply("VE-007", buttons=ready, lines=drafts.listing(kept))


async def _offer(
    ctx: ModuleContext,
    quote: records.Quote,
    line: records.Line,
    candidates: Sequence[catalog_api.Product],
) -> None:
    """VE-013: the products the line may be, with "Crear producto", "Quitar línea" and "Volver"."""
    arg = f"{quote.id}_{drafts.token(line)}"
    rows: list[Button] = [
        button("prod", found.name[:BUTTONS_LABEL_MAX_CHARS], f"{arg}_{found.id}", found.name)
        for found in candidates[:_OFFER_ROWS]
    ]
    rows.append(button("make", ctx.texts["VE-115"], arg))
    rows.append(button("drop", ctx.texts["VE-117"], arg))
    rows.append(button("lines", ctx.texts["VE-139"], quote.id))
    await ctx.reply("VE-013", buttons=tuple(rows), text=line.text)
