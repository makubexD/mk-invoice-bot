"""What the screens that change a draft share: who may, how its lines read, and writing its file."""

from __future__ import annotations

import logging
import zlib
from collections.abc import Awaitable, Callable, Mapping, Sequence
from decimal import Decimal
from typing import Literal

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel import amounts
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.sales import drive, proforma, records, rights
from invoicebot.modules.sales.audit import By
from invoicebot.modules.sales.screens import Seams, files_of

logger = logging.getLogger(__name__)

#: A listing is cut here, so it fits a message with buttons together with its text (R-Q19).
_LISTING_MAX = 700

#: What a screen asks or shows once the file is written.
type Then = Callable[[ModuleContext, records.Quote], Awaitable[None]]
#: What writing came to: written, a hand edit taken instead, or Drive failing.
type Written = Literal["written", "edited", "failed"]


async def draft(ctx: ModuleContext, quote_id: int) -> records.Quote | None:
    """The quotation, locked, when this person may change its draft version (R-Q49, R-E20)."""
    quote = await records.get_quote(ctx.conn, quote_id, lock=True)
    if quote is None:
        return None
    visible = await rights.creators(ctx.conn, ctx.person, ctx.areas, ctx.now)
    if not rights.allowed(visible, quote.created_by):
        return None
    if await records.editable(ctx.conn, quote.id):
        return quote
    await refused_closed(ctx, quote)
    return None


async def refused_closed(ctx: ModuleContext, quote: records.Quote) -> bool:
    """VE-098 when the packing list closed the quotation's versions; False otherwise (R-E20)."""
    sale = await records.sale(ctx.conn, quote.id)
    if sale is None or not sale.versions_closed or quote.state != "accepted":
        return False
    await ctx.close_focus()
    await ctx.reply("VE-098", record=quote.number)
    return True


def token(line: records.Line) -> int:
    """What names a line in a button; positions move when a line is removed."""
    return zlib.crc32(f"{line.quantity.normalize()} {line.text}".encode())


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

    async def go_on(task: TaskContext) -> None:
        if await write(task, seams, msg, quote) is None:
            return
        async with task.transaction() as conn:
            await then(await task.message_context(conn, msg), quote)

    ctx.after_commit(go_on)


async def write(task: TaskContext, seams: Seams, msg: InboundMessage, quote: records.Quote) -> Written | None:
    """Bring the file up to date, outside any transaction, saying VE-090 or VE-093 when due.

    None means stop: the file cannot be read, or the customer is gone.
    """
    async with task.transaction() as conn:
        ctx = await task.message_context(conn, msg)
        customer = await catalog_api.get_customer(conn, ctx.areas, quote.customer_id)
        by = By(ctx.person, ctx.now)
    if customer is None:
        return None
    names = drive.Customer(customer.short_name, customer.legal_name or customer.short_name)
    edit = None
    try:
        edit = await drive.write_file(files_of(task, seams), quote.id, by, names)
    except proforma.ProformaUnreadable:
        async with task.transaction() as conn:
            ctx = await task.message_context(conn, msg)
            await ctx.reply("VE-093")
        return None
    except StorageUnavailable as err:
        logger.warning("the proforma was not written", extra={"error_type": type(err).__name__})
        return "failed"
    if edit is None:
        return "written"
    async with task.transaction() as conn:
        ctx = await task.message_context(conn, msg)
        total = money(quote.currency, edit.total)
        await ctx.reply("VE-090", lines=listing(edit.lines), total=total)
    return "edited"


def number(value: Decimal) -> str:
    """A quantity, price or percent without idle zeros."""
    return amounts.plain(value)


def money(currency: str, amount: Decimal) -> str:
    """An amount with its currency, cents shown."""
    return amounts.money(amount, currency)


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


def cut(text: str, limit: int = _LISTING_MAX) -> str:
    """``text`` cut, at a line break when there is one, to what a message with buttons takes."""
    if len(text) <= limit:
        return text
    head = text[:limit]
    return (head.rpartition("\n")[0] or head) + "\n…"


def book_line(texts: Mapping[str, str], income: expenses_api.NewIncome) -> str:
    """VE-304 or VE-305: the money-in row of the book."""
    return texts["VE-304" if income.currency == "PEN" else "VE-305"].format(
        code=income.account.sheet_code,
        date=f"{income.received_on:%d/%m/%Y}",
        concept=income.concept,
        amount=money(income.currency, income.amount),
    )
