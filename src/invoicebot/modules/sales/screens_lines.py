"""The lines of a draft: take what is typed and settle each line's product (R-Q25).

A line without a product stays on the record, so the questions about it survive a focus that
timed out. Each question's buttons name the draft and the line, so a late press is safe.
"""

from __future__ import annotations

import logging
import zlib
from collections.abc import Sequence
from dataclasses import replace
from decimal import Decimal

from invoicebot.channels.base import BUTTONS_LABEL_MAX_CHARS, Button, InboundMessage
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.sales import drive, lines, proforma, records, rights
from invoicebot.modules.sales.audit import By
from invoicebot.modules.sales.screens import Seams, button, files_of, screen, step
from invoicebot.modules.sales.screens_new import LINES

logger = logging.getLogger(__name__)

#: The focus steps while a product is being created.
NAME, CATEGORY = "product_name", "product_category"
#: A list shows this many categories, then "Más" (R-Q19).
_PAGE = 9
#: A listing is cut here, so it fits a message with buttons together with its text (R-Q19).
_LISTING_MAX = 900


@step(LINES)
async def _typed(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    quote = await _draft(ctx, int(str(ctx.focus.state["quote"]))) if ctx.focus else None
    if quote is None:
        return
    typed = lines.parse("\n".join(msg.text_lines) or text)
    version = await records.current_version(ctx.conn, quote)
    kept = await records.version_lines(ctx.conn, version.id)
    if typed.over or len(kept) + len(typed.lines) > proforma.LINE_ROWS:
        await ctx.reply("VE-091", n=proforma.LINE_ROWS)
        return
    for line in typed.unread:
        await ctx.reply("VE-008", line=line)
    if not typed.lines:
        return
    matches = await catalog_api.match_names(
        ctx.conn, ctx.areas, [line.product for line in typed.lines], seams.matching
    )
    added = [
        records.Line(line.product, line.quantity)
        if found.product is None
        else _with_product(records.Line(line.product, line.quantity), found.product)
        for line, found in zip(typed.lines, matches, strict=True)
    ]
    await _save(ctx, seams, msg, quote, [*kept, *added])


@screen("prod")
async def _chosen(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    quote_and_line, _, product_id = arg.rpartition("_")
    target = await _target(ctx, seams, quote_and_line)
    if target is None or not product_id.isdecimal():
        return
    quote, kept, index = target
    product = await catalog_api.get_product(ctx.conn, ctx.areas, int(product_id))
    if product is None:
        await _ask_next(ctx, seams, quote)
        return
    await _save(ctx, seams, msg, quote, _settled(kept, index, product))


@screen("drop")
async def _drop(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if (target := await _target(ctx, seams, arg)) is None:
        return
    quote, kept, index = target
    await _save(ctx, seams, msg, quote, [*kept[:index], *kept[index + 1 :]])


@screen("near")
async def _near(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    if (target := await _target(ctx, seams, arg)) is None:
        return
    quote, kept, index = target
    found = await catalog_api.similar_products(ctx.conn, ctx.areas, kept[index].text)
    await _offer(ctx, quote, kept[index], found)


@screen("make")
async def _make(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    if (target := await _target(ctx, seams, arg)) is None:
        return
    quote, kept, index = target
    await ctx.set_focus(NAME, {"quote": quote.id, "line": _token(kept[index])})
    await ctx.reply("VE-010")


@step(NAME)
async def _named(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, text: str) -> None:
    name = " ".join(text.split())
    if ctx.focus is None or not catalog_api.NAME_MIN <= len(name) <= catalog_api.NAME_MAX:
        await ctx.reply("VE-010")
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
    target = await _target(ctx, seams, f"{focus.state['quote']}_{focus.state['line']}")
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
    await _save(ctx, seams, msg, quote, _settled(kept, index, product))


async def _categories(ctx: ModuleContext, offset: int) -> None:
    found = await catalog_api.product_categories(ctx.conn, ctx.areas)
    rows = [
        button("cat", category.name[:BUTTONS_LABEL_MAX_CHARS], category.id, category.name)
        for category in found[offset : offset + _PAGE]
    ]
    if len(found) > offset + _PAGE:
        rows.append(button("cats", ctx.texts["VE-177"], offset + _PAGE))
    await ctx.reply("VE-011", buttons=tuple(rows))


async def _draft(ctx: ModuleContext, quote_id: int) -> records.Quote | None:
    """The quotation, locked, when it is a draft this person may change."""
    quote = await records.get_quote(ctx.conn, quote_id, lock=True)
    if quote is None or quote.state != "draft":
        return None
    visible = await rights.creators(ctx.conn, ctx.person, ctx.areas, ctx.now)
    return quote if visible is None or quote.created_by in visible else None


async def _target(
    ctx: ModuleContext, seams: Seams, arg: str
) -> tuple[records.Quote, list[records.Line], int] | None:
    """The draft, its lines and the line ``<quote>_<token>`` names.

    None when the draft cannot be changed; also when the line is settled or gone, after asking
    what is still open.
    """
    quote_id, _, token = arg.partition("_")
    if not (quote_id.isdecimal() and token.isdecimal()):
        return None
    quote = await _draft(ctx, int(quote_id))
    if quote is None:
        return None
    version = await records.current_version(ctx.conn, quote)
    kept = await records.version_lines(ctx.conn, version.id)
    for index, line in enumerate(kept):
        if line.product_id is None and _token(line) == int(token):
            return quote, kept, index
    await _ask_next(ctx, seams, quote)
    return None


def _token(line: records.Line) -> int:
    """What names a line in a button; positions move when a line is removed."""
    return zlib.crc32(f"{line.quantity.normalize()} {line.text}".encode())


def _with_product(line: records.Line, product: catalog_api.Product) -> records.Line:
    return replace(line, text=product.name, product_id=product.id, unit=product.export_unit)


def _settled(kept: Sequence[records.Line], index: int, product: catalog_api.Product) -> list[records.Line]:
    """The lines with ``product`` on every open line that has the same text."""
    typed = kept[index].text
    return [
        _with_product(line, product) if line.product_id is None and line.text == typed else line
        for line in kept
    ]


async def _save(
    ctx: ModuleContext,
    seams: Seams,
    msg: InboundMessage,
    quote: records.Quote,
    changed: Sequence[records.Line],
) -> None:
    """Keep the lines; after the commit write the file and ask what is still open (R-Q31)."""
    await records.replace_lines(ctx.conn, By(ctx.person, ctx.now), quote, changed)

    async def write(task: TaskContext) -> None:
        await _write(task, seams, msg, quote)

    ctx.after_commit(write)


async def _write(task: TaskContext, seams: Seams, msg: InboundMessage, quote: records.Quote) -> None:
    async with task.transaction() as conn:
        ctx = await task.message_context(conn, msg)
        customer = await catalog_api.get_customer(conn, ctx.areas, quote.customer_id)
        by = By(ctx.person, ctx.now)
    if customer is None:
        return
    names = drive.Customer(customer.short_name, customer.legal_name or customer.short_name)
    edit = None
    try:
        edit = await drive.write_file(files_of(task, seams), quote.id, by, names)
    except proforma.ProformaUnreadable:
        async with task.transaction() as conn:
            ctx = await task.message_context(conn, msg)
            await ctx.reply("VE-093")
        return
    except StorageUnavailable as err:
        logger.warning("the proforma was not written", extra={"error_type": type(err).__name__})
    async with task.transaction() as conn:
        ctx = await task.message_context(conn, msg)
        if edit is not None:
            total = f"{quote.currency} {edit.total:,.2f}"
            await ctx.reply("VE-090", lines=_listing(edit.lines), total=total)
        await _ask_next(ctx, seams, quote)


async def _ask_next(ctx: ModuleContext, seams: Seams, quote: records.Quote) -> None:
    """Ask about the first line without a product; with none, show the lines (VE-007)."""
    version = await records.current_version(ctx.conn, quote)
    kept = await records.version_lines(ctx.conn, version.id)
    open_line = next((line for line in kept if line.product_id is None), None)
    if open_line is not None:
        [found] = await catalog_api.match_names(ctx.conn, ctx.areas, [open_line.text], seams.matching)
        candidates = found.candidates if found.product is None else (found.product,)
        if candidates:
            await _offer(ctx, quote, open_line, candidates)
            return
        arg = f"{quote.id}_{_token(open_line)}"
        buttons = (
            button("make", ctx.texts["VE-115"], arg),
            button("near", ctx.texts["VE-116"], arg),
            button("drop", ctx.texts["VE-117"], arg),
        )
        await ctx.reply("VE-009", buttons=buttons, text=open_line.text)
        return
    if not kept:
        await ctx.reply("VE-006", record=quote.number)
        return
    ready = (
        button("price", ctx.texts["VE-113"], quote.id),
        button("exit", ctx.texts["VE-114"]),
    )
    await ctx.reply("VE-007", buttons=ready, lines=_listing(kept))


async def _offer(
    ctx: ModuleContext,
    quote: records.Quote,
    line: records.Line,
    candidates: Sequence[catalog_api.Product],
) -> None:
    """VE-013: the products the line may be, with "Crear producto" and "Quitar línea"."""
    arg = f"{quote.id}_{_token(line)}"
    rows: list[Button] = [
        button("prod", found.name[:BUTTONS_LABEL_MAX_CHARS], f"{arg}_{found.id}", found.name)
        for found in candidates
    ]
    rows.append(button("make", ctx.texts["VE-115"], arg))
    rows.append(button("drop", ctx.texts["VE-117"], arg))
    await ctx.reply("VE-013", buttons=tuple(rows), text=line.text)


def _listing(shown: Sequence[records.Line]) -> str:
    text = "\n".join(
        " ".join(part for part in (_number(line.quantity), line.unit, line.text, _priced(line.price)) if part)
        for line in shown
    )
    if len(text) <= _LISTING_MAX:
        return text
    return text[:_LISTING_MAX].rpartition("\n")[0] + "\n…"


def _number(value: Decimal) -> str:
    return f"{value.normalize():,f}"


def _priced(price: Decimal | None) -> str:
    return "" if price is None else f"× {_number(price)}"
