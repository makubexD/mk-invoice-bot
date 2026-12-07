"""Reviewing the matcher's doubts one by one: merge, keep apart, skip or leave (R-C15)."""

from __future__ import annotations

from typing import Any, Final
from zoneinfo import ZoneInfo

from invoicebot.channels.base import InboundMessage
from invoicebot.modules.catalog import doubts, ids, prices, products, texts_es
from invoicebot.modules.catalog.format import month
from invoicebot.modules.catalog.handler import CatalogContext, focus_state, screen, step
from invoicebot.modules.catalog.view import button, clip, show

_STEP: Final = "doubts"
#: The rows under a doubt, in the order shown.
_CHOICES: Final = (
    ("merge", texts_es.SAME_PRODUCT),
    ("distinct", texts_es.DISTINCT_PRODUCTS),
    ("skip", texts_es.SKIP),
    ("later", texts_es.LATER),
)


@screen(_STEP, "doubts")
async def _doubts_press(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    """Start a review, or take the answer to the doubt on screen (``<choice>_<doubt id>``)."""
    choice, _, number = arg.partition("_")
    review = _review(ctx)
    if choice == "later":
        # Stopping is right for any doubt's button; with no review on, an old one only goes home.
        if review is None:
            await ctx.open(ids.HOME, msg)
        else:
            await _stop(ctx, msg, review)
        return
    if not choice or review is None:
        await _start(ctx, msg)
        return
    doubt = await doubts.next_doubt(ctx.conn, skip=review["skipped"])
    if doubt is None or str(doubt.id) != number:
        # An older doubt's button: show the one that is asked now.
        await _ask(ctx, msg, review, doubt)
        return
    if choice == "merge":
        review = await _merge(ctx, review, doubt)
    elif choice == "distinct":
        await doubts.answer(ctx.conn, doubt.id, "distinct", actor=ctx.person, now=ctx.now)
        review = {**review, "done": review["done"] + 1}
    elif choice == "skip":
        review = {**review, "skipped": [*review["skipped"], doubt.id]}
    await _ask_next(ctx, msg, review)


@step(_STEP, "doubts")
async def _typed_on_doubt(ctx: CatalogContext, msg: InboundMessage, _text: str) -> None:
    review = _review(ctx)
    if review is None:
        await _start(ctx, msg)
        return
    await _ask_next(ctx, msg, review)


def _review(ctx: CatalogContext) -> dict[str, Any] | None:
    """Return the review the person is in, if they are still on it."""
    if ctx.focus is None or ctx.focus.step != _STEP:
        return None
    review: dict[str, Any] = ctx.focus.state["draft"]
    return review


async def _start(ctx: CatalogContext, msg: InboundMessage) -> None:
    review = {"total": await doubts.count_open(ctx.conn), "done": 0, "skipped": [], "doubt": None}
    await _ask_next(ctx, msg, review)


async def _ask_next(ctx: CatalogContext, msg: InboundMessage, review: dict[str, Any]) -> None:
    doubt = await doubts.next_doubt(ctx.conn, skip=review["skipped"])
    await _ask(ctx, msg, review, doubt)


async def _ask(
    ctx: CatalogContext, msg: InboundMessage, review: dict[str, Any], doubt: doubts.Doubt | None
) -> None:
    """Show a doubt (CA-020), or end the review when none is left to ask."""
    if doubt is None:
        await _finish(ctx, msg, review)
        return
    await ctx.set_focus(_STEP, focus_state(_STEP, draft={**review, "doubt": doubt.id}))
    a, a_source = await _first_name(ctx, doubt.product_a)
    b, b_source = await _first_name(ctx, doubt.product_b)
    # A merge can close other doubts too, so the count never runs past the total.
    position = min(review["done"] + len(review["skipped"]) + 1, review["total"])
    rows = [button(ids.button_id(_STEP, choice, doubt.id), ctx.texts[title]) for choice, title in _CHOICES]
    await show(
        ctx,
        "CA-020",
        rows,
        record=ctx.texts[texts_es.PIECES["doubt_heading"]].format(position=position, total=review["total"]),
        a=clip(a),
        a_source=a_source,
        b=clip(b),
        b_source=b_source,
    )


async def _first_name(ctx: CatalogContext, product_id: int) -> tuple[str, str]:
    """Return the text a product was first known by, and where and when it came from."""
    first = (await products.aliases(ctx.conn, product_id))[0]
    seen = first.created_at.astimezone(ZoneInfo(ctx.timezone))
    source = texts_es.FORMATS["alias_source"].format(
        label=ctx.texts[texts_es.ALIAS_SOURCES[first.source]], month=month(seen)
    )
    return first.raw, source


async def _merge(ctx: CatalogContext, review: dict[str, Any], doubt: doubts.Doubt) -> dict[str, Any]:
    """Merge the pair into the product with more prices, the lower id on a tie."""
    first = await prices.count_prices(ctx.conn, doubt.product_a)
    second = await prices.count_prices(ctx.conn, doubt.product_b)
    kept, other = doubt.product_a, doubt.product_b
    if second > first:
        kept, other = other, kept
    # The answer first: the merge closes the pair, and a closed doubt records no answer.
    await doubts.answer(ctx.conn, doubt.id, "merged", actor=ctx.person, now=ctx.now)
    await products.merge_products(ctx.conn, kept, other, actor=ctx.person, now=ctx.now)
    product = await products.get_product(ctx.conn, kept)
    if product is None:
        raise LookupError(f"no product {kept}")
    await show(ctx, "CA-021", kept=clip(product.name))
    return {**review, "done": review["done"] + 1}


async def _finish(ctx: CatalogContext, msg: InboundMessage, review: dict[str, Any]) -> None:
    """End a review with nothing left to ask: the skipped doubts are still open."""
    if await doubts.count_open(ctx.conn):
        await _stop(ctx, msg, review)
        return
    await show(ctx, "CA-197")
    await ctx.open(ids.HOME, msg)


async def _stop(ctx: CatalogContext, msg: InboundMessage, review: dict[str, Any]) -> None:
    """Say what was answered and what stays apart (CA-022), and show the home."""
    await show(
        ctx,
        "CA-022",
        done=review["done"],
        total=review["total"],
        left=await doubts.count_open(ctx.conn),
    )
    await ctx.open(ids.HOME, msg)
