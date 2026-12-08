"""What the screens that change a draft share: who may, how its lines read, and writing its file."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Sequence
from decimal import Decimal

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.sales import drive, proforma, records, rights
from invoicebot.modules.sales.audit import By
from invoicebot.modules.sales.screens import Seams, files_of

logger = logging.getLogger(__name__)

#: A listing is cut here, so it fits a message with buttons together with its text (R-Q19).
_LISTING_MAX = 700

#: What a screen asks or shows once the file is written.
type Then = Callable[[ModuleContext, records.Quote], Awaitable[None]]


async def draft(ctx: ModuleContext, quote_id: int) -> records.Quote | None:
    """The quotation, locked, when it is a draft this person may change (R-Q49)."""
    quote = await records.get_quote(ctx.conn, quote_id, lock=True)
    if quote is None or quote.state != "draft":
        return None
    visible = await rights.creators(ctx.conn, ctx.person, ctx.areas, ctx.now)
    return quote if rights.allowed(visible, quote.created_by) else None


async def lines_of(ctx: ModuleContext, quote: records.Quote) -> list[records.Line]:
    """The lines of the version the chat works on."""
    version = await records.current_version(ctx.conn, quote)
    return await records.version_lines(ctx.conn, version.id)


def write_then(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, quote: records.Quote, then: Then
) -> None:
    """After the commit, bring the file up to date and go on with ``then`` (R-Q31).

    A file edited by hand is taken instead (VE-090); one that cannot be read stops here (VE-093).
    A Drive failure is logged and the chat goes on: the next write makes what is missing.
    """

    async def write(task: TaskContext) -> None:
        await _write(task, seams, msg, quote, then)

    ctx.after_commit(write)


async def _write(
    task: TaskContext, seams: Seams, msg: InboundMessage, quote: records.Quote, then: Then
) -> None:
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
            total = money(quote.currency, edit.total)
            await ctx.reply("VE-090", lines=listing(edit.lines), total=total)
        await then(ctx, quote)


def number(value: Decimal) -> str:
    """A quantity, price or percent without idle zeros."""
    return f"{value.normalize():,f}"


def money(currency: str, amount: Decimal) -> str:
    """An amount with its currency, cents shown."""
    mark = "S/" if currency == "PEN" else currency
    return f"{mark} {amount:,.2f}"


def listing(shown: Sequence[records.Line]) -> str:
    """The lines one under the other: quantity, unit, product and price."""
    return cut(
        "\n".join(
            " ".join(
                part
                for part in (
                    number(line.quantity),
                    line.unit,
                    line.text,
                    None if line.price is None else f"× {number(line.price)}",
                )
                if part
            )
            for line in shown
        )
    )


def cut(text: str) -> str:
    """``text`` cut at a line break to what a message with buttons takes."""
    if len(text) <= _LISTING_MAX:
        return text
    return text[:_LISTING_MAX].rpartition("\n")[0] + "\n…"
