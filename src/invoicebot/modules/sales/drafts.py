"""What the screens that change a draft share: who may, how its lines read, and writing its file."""

from __future__ import annotations

import logging
import zlib
from collections.abc import Awaitable, Callable, Mapping, Sequence
from decimal import Decimal
from typing import Literal
from zoneinfo import ZoneInfo

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel import amounts
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.sales import approval, drive, mail_draft, mail_records, proforma, records, rights
from invoicebot.modules.sales.audit import By
from invoicebot.modules.sales.screens import SCREENS, Seams, files_of
from invoicebot.sunat.port import SunatPortError

logger = logging.getLogger(__name__)

#: A listing is cut here, so it fits a message with buttons together with its text (R-Q19).
_LISTING_MAX = 700

#: The approval states that lock a guarded quotation's editing (R-PD4, R-PD8).
_LOCKED_STATES = frozenset({"pending_approval", "approved", "rejected"})

#: What a screen asks or shows once the file is written.
type Then = Callable[[ModuleContext, records.Quote], Awaitable[None]]
#: What writing came to: written, a hand edit taken instead, or Drive failing.
type Written = Literal["written", "edited", "failed"]


async def draft(ctx: ModuleContext, quote_id: int, *, for_edit: bool = False) -> records.Quote | None:
    """The quotation, locked, when this person may change its draft version now (R-Q49, R-E20).

    While its mail is on its way nothing may change it, and VE-015 says so. For an editing screen
    (``for_edit``), a guarded quotation whose version is pending, approved or rejected is locked,
    and VE-545 says so (R-PD4, R-PD8).
    """
    quote = await records.get_quote(ctx.conn, quote_id, lock=True)
    if quote is None:
        return None
    visible = await rights.creators(ctx.conn, ctx.person, ctx.areas, ctx.now)
    if not rights.allowed(visible, quote.created_by):
        return None
    if not await records.editable(ctx.conn, quote.id):
        await refused_closed(ctx, quote)
        return None
    if await mail_records.pending(ctx.conn, quote):
        await ctx.reply("VE-015", number=quote.number)
        return None
    if for_edit and await _locked_by_approval(ctx, quote):
        await ctx.reply("VE-545")
        return None
    return quote


async def _locked_by_approval(ctx: ModuleContext, quote: records.Quote) -> bool:
    """Whether the guarded quotation's current version waits for or received the owner's decision."""
    if not await approval.guarded(ctx.conn, quote.id):
        return False
    return await approval.current_state(ctx.conn, quote.id) in _LOCKED_STATES


async def draft_or_card(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str, *, for_edit: bool = False
) -> records.Quote | None:
    """``draft`` for a button's argument; a press on a quotation no longer a draft shows its card (R-Q38)."""
    if not arg.isdecimal():
        return None
    quote = await draft(ctx, int(arg), for_edit=for_edit)
    if quote is None and await _left_draft(ctx, int(arg)):
        await SCREENS["open"](ctx, seams, msg, arg)
    return quote


async def focused(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, *, for_edit: bool = False
) -> records.Quote | None:
    """The draft the open focus names; one that left draft shows its card, which ends the focus."""
    if ctx.focus is None:
        return None
    return await draft_or_card(ctx, seams, msg, str(ctx.focus.state.get("quote")), for_edit=for_edit)


async def _left_draft(ctx: ModuleContext, quote_id: int) -> bool:
    """Whether this person sees a quotation that ``draft`` turned away only for not being a draft."""
    quote = await records.get_quote(ctx.conn, quote_id)
    if quote is None:
        return False
    visible = await rights.creators(ctx.conn, ctx.person, ctx.areas, ctx.now)
    if not rights.allowed(visible, quote.created_by) or await records.editable(ctx.conn, quote_id):
        return False
    return not await _versions_closed(ctx, quote)


async def _versions_closed(ctx: ModuleContext, quote: records.Quote) -> bool:
    """Whether the packing list closed this accepted quotation's versions (R-E20)."""
    sale = await records.sale(ctx.conn, quote.id)
    return sale is not None and sale.versions_closed and quote.state == "accepted"


async def refused_closed(ctx: ModuleContext, quote: records.Quote) -> bool:
    """VE-178 when the packing list closed the quotation's versions; False otherwise (R-E20)."""
    if not await _versions_closed(ctx, quote):
        return False
    await ctx.close_focus()
    await ctx.reply("VE-178", record=quote.number)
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
    try:
        brought = await drive.write(files_of(task, seams), quote.id, by, names)
    except proforma.ProformaUnreadable:
        async with task.transaction() as conn:
            ctx = await task.message_context(conn, msg)
            await ctx.reply("VE-093")
        return None
    except StorageUnavailable as err:
        logger.warning("the proforma was not written", extra={"error_type": type(err).__name__})
        return "failed"
    edit = brought.edit
    if edit is None:
        await keep_draft(task, seams, quote.id, customer, by)
        return "written"
    if await notify_owner_split(task, seams, msg, quote, brought.split):
        return "edited"
    async with task.transaction() as conn:
        ctx = await task.message_context(conn, msg)
        total = money(quote.currency, edit.total)
        await ctx.reply("VE-090", lines=listing(edit.lines), total=total)
    return "edited"


async def notify_owner_split(
    task: TaskContext, seams: Seams, msg: InboundMessage, quote: records.Quote, split: bool
) -> bool:
    """Ask the owner about a split approval, or tell the person the version waits (R-PD10).

    ``drive.write`` reports ``split`` when a hand edit on an approved guarded version made a new
    pending one. The owner gets PD-041 once; without the partner module there is no owner to ask,
    and the person is told VE-545. True means that happened and the caller must not answer further.
    """
    if not split:
        return False
    partner = task.as_module("partner")
    if partner is None:
        async with task.transaction() as conn:
            ctx = await task.message_context(conn, msg)
            await ctx.reply("VE-545")
        return True
    rate = await _today_rate(seams, task)
    async with task.transaction() as conn:
        locked = await records.get_quote(conn, quote.id, lock=True)
        if locked is None:
            return False
        version = await records.current_version(conn, locked)
        notice = await approval.owner_notice(conn, quote.id, rate)
        await partner.notify(
            conn,
            seams.roles.owner_profile,
            approval.APPROVAL_TEXT,
            buttons=approval.owner_buttons(partner.texts, version.id),
            person=notice.person,
            company=notice.company,
            number=notice.number,
            cost=notice.cost,
            margin=notice.margin,
            total=notice.total,
        )
    return False


async def _today_rate(seams: Seams, task: TaskContext) -> Decimal | None:
    """Today's SUNAT rate for the owner's notice; None when it cannot be read (R-PD10)."""
    today = task.now().astimezone(ZoneInfo(task.timezone)).date()
    try:
        return await seams.sunat.exchange_rate(today)
    except SunatPortError:
        return None


async def keep_draft(
    task: TaskContext, seams: Seams, quote_id: int, customer: catalog_api.Party, by: By
) -> None:
    """Give the version its Gmail draft when it has none (E-D136).

    Without an address or with Gmail down the record stays usable: "Enviar" makes the draft.
    """
    if not customer.emails:
        return
    async with seams.mail_turns.of(quote_id):
        async with task.transaction() as conn:
            quote = await records.get_quote(conn, quote_id)
            if quote is None or not await records.editable(conn, quote_id):
                return
            if await mail_records.pending(conn, quote):
                return
            if (await records.mail_state(conn, quote_id)).draft_id is not None:
                return
            sender = (await records.people_names(conn)).get(by.actor, "")
        today = by.at.astimezone(ZoneInfo(task.timezone)).date()
        letter = mail_draft.Letter(customer, sender, today)
        try:
            draft = await mail_draft.compose(task, quote_id, letter)
            await mail_draft.save(task, seams.mail, quote_id, draft)
        except (StorageUnavailable, ValueError) as err:
            logger.warning("the Gmail draft was not made", extra={"error_type": type(err).__name__})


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
