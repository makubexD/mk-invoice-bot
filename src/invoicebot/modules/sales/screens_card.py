"""A quotation's card and the list of quotations (R-Q19, R-Q48, R-Q49).

``ven_open_<id>`` opens a card from anywhere.
"""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import BUTTONS_LABEL_MAX_CHARS, Button, InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.report_format import shown_date
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.sales import drafts, drive, lapse, payments, records, rights, screens_lines
from invoicebot.modules.sales.screens import Seams, button, screen
from invoicebot.modules.sales.screens_new import LINES

_STATES = {
    "draft": "VE-501",
    "sent": "VE-502",
    "accepted": "VE-503",
    "lapsed": "VE-505",
    "cancelled": "VE-506",
}
_PAY_STATES = {"pending": "VE-507", "partial": "VE-508", "paid": "VE-509", "closed": "VE-510"}
# A list takes 10 rows, "Volver" and "Más" counted first (R-Q19).
LAST_PAGE = 9
PAGE = 8
_NAME_MAX = 40


@screen("list")
async def _list(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """VE-052: the person's quotations, the admin everyone's, newest first."""
    offset = int(arg) if arg.isdecimal() else 0
    visible = await rights.creators(ctx.conn, ctx.person, ctx.areas, ctx.now)
    found = await records.list_quotes(ctx.conn, visible, offset, LAST_PAGE + 1)
    shown = found if len(found) <= LAST_PAGE else found[:PAGE]
    names = await records.people_names(ctx.conn) if visible is None else {}
    rows = [await _row(ctx, quote, names.get(quote.created_by)) for quote in shown]
    if len(shown) < len(found):
        rows.append(button("list", ctx.texts["VE-177"], offset + PAGE))
    rows.append(button("home", ctx.texts["VE-139"]))
    await ctx.close_focus()
    await ctx.reply("VE-052", buttons=tuple(rows))


async def _row(ctx: ModuleContext, quote: records.Quote, creator: str | None) -> Button:
    """The number, with customer, state, validity while sent, and for the admin the creator."""
    state = ctx.texts[_STATES[quote.state]]
    parts = [ctx.texts["VE-520"].format(customer=await customer_name(ctx, quote), state=state)]
    if until := await _until(ctx, quote):
        parts.append(until)
    if creator:
        parts.append(creator)
    return button("open", quote.number[:BUTTONS_LABEL_MAX_CHARS], quote.id, " · ".join(parts))


async def customer_name(ctx: ModuleContext, quote: records.Quote) -> str:
    customer = await catalog_api.get_customer(ctx.conn, ctx.areas, quote.customer_id)
    return "" if customer is None else customer.short_name[:_NAME_MAX]


async def _until(ctx: ModuleContext, quote: records.Quote) -> str:
    """VE-521 while it may still lapse, else nothing."""
    if not lapse.may_lapse(quote):
        return ""
    version = await records.current_version(ctx.conn, quote)
    if version.valid_until is None:
        return ""
    return ctx.texts["VE-521"].format(date=shown_date(ctx.settings, version.valid_until))


async def visible_quote(ctx: ModuleContext, arg: str) -> records.Quote | None:
    """The quotation, when this person may see it (R-Q49)."""
    quote = await records.get_quote(ctx.conn, int(arg)) if arg.isdecimal() else None
    if quote is None:
        return None
    visible = await rights.creators(ctx.conn, ctx.person, ctx.areas, ctx.now)
    return quote if rights.allowed(visible, quote.created_by) else None


async def attachable(ctx: ModuleContext, quote: records.Quote) -> bool:
    """Whether "Factura o guía" is offered: an accepted sale without a shipment (R-Q79)."""
    if quote.state != "accepted":
        return False
    sale = await records.sale(ctx.conn, quote.id)
    # Only a shipment holds a quotation, and only a held one has an agreed version (R-E20).
    return sale is not None and sale.agreed_version is None


async def payable(ctx: ModuleContext, quote: records.Quote, *, fixing: int | None = None) -> bool:
    """Whether "Registrar pago" is offered: never a gate on the state but "Anulada" (R-Q35).

    It needs the expenses module, whose book takes the row, and a price on every line. ``fixing``
    is a receipt being corrected (R-Q44): it does not count, and the payment state does not matter.
    """
    return ctx.module_on("expenses") and await owing(ctx.conn, quote, fixing=fixing)


async def owing(conn: AsyncConnection[Any], quote: records.Quote, *, fixing: int | None = None) -> bool:
    """Whether there is something a payment would cover, apart from where it would be booked."""
    if quote.state == "cancelled":
        return False
    if fixing is None and quote.pay_state not in ("pending", "partial"):
        return False
    sale = await records.sale(conn, quote.id)
    if sale is None:
        return False
    # A held quotation's draft never hides the payment of what was agreed (R-E20).
    lines = await records.sale_lines(conn, quote.id, sale.agreed_version or sale.current_version)
    if not lines or any(line.price is None for line in lines):
        return False
    return await payments.owed(conn, quote, without=fixing) > 0


@screen("open")
async def _open(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """VE-051 with what fits the quotation's state (R-Q48); a lapsed one asks first (R-Q37)."""
    if (quote := await visible_quote(ctx, arg)) is None:
        return
    if quote.state == "lapsed":
        await _lapsed(ctx, quote)
        return
    await show_card(ctx, quote)


@screen("lapsed")
async def _leave_lapsed(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Dejar vencida": nothing changes, and the card gives the rest of what fits it."""
    if (quote := await visible_quote(ctx, arg)) is not None:
        await show_card(ctx, quote)


async def _lapsed(ctx: ModuleContext, quote: records.Quote) -> None:
    """VE-053 with "Nueva versión" and "Dejar vencida"."""
    version = await records.current_version(ctx.conn, quote)
    await ctx.close_focus()
    await ctx.reply(
        "VE-053",
        record=quote.number,
        buttons=(
            button("newver", ctx.texts["VE-147"], quote.id),
            button("lapsed", ctx.texts["VE-156"], quote.id),
        ),
        valid_until="" if version.valid_until is None else shown_date(ctx.settings, version.valid_until),
        customer=await customer_name(ctx, quote),
        total=drafts.money(quote.currency, version.total),
    )


async def show_card(ctx: ModuleContext, quote: records.Quote) -> None:
    """VE-051."""
    version = await records.current_version(ctx.conn, quote)
    until = await _until(ctx, quote)
    await ctx.close_focus()
    await ctx.reply(
        "VE-051",
        buttons=await _choices(ctx, quote, version),
        customer=await customer_name(ctx, quote),
        state=ctx.texts[_STATES[quote.state]],
        valid=f" · {until}" if until else "",
        total=drafts.money(quote.currency, await records.money_total(ctx.conn, quote.id)),
        pay=ctx.texts[_PAY_STATES[quote.pay_state]],
        version=version.version,
        creator=(await records.people_names(ctx.conn)).get(quote.created_by, ""),
    )


async def _choices(ctx: ModuleContext, quote: records.Quote, version: records.Version) -> tuple[Button, ...]:
    rows: list[Button] = []
    editable = await records.editable(ctx.conn, quote.id)
    if editable:
        kept = await records.version_lines(ctx.conn, version.id)
        unnamed = not kept or any(line.product_id is None for line in kept)
        priced = bool(kept) and all(line.price is not None for line in kept)
        if priced:  # "Enviar" shows the send card, with the PDF, first (R-Q29, R-Q34)
            rows.append(button("card", ctx.texts["VE-131"], quote.id))
        rows.append(button("resume" if unnamed else "edit", ctx.texts["VE-132"], quote.id))
        if priced:
            rows.append(button("pdf", ctx.texts["VE-133"], quote.id))
    elif version.pdf_file_id is not None:
        rows.append(button("seepdf", ctx.texts["VE-133"], quote.id))
    if quote.state in records.REOPENS and not editable:
        rows.append(button("newver", ctx.texts["VE-147"], quote.id))
    if await payable(ctx, quote):
        rows.append(button("pay", ctx.texts["VE-154"], quote.id))
    if await attachable(ctx, quote):
        rows.append(button("attach", ctx.texts["VE-180"], quote.id))
    rows.append(button("copy", ctx.texts["VE-153"], quote.id))
    if (await records.mail_state(ctx.conn, quote.id)).thread_id is not None:
        rows.append(button("rthread", ctx.texts["VE-150"], quote.id))
    if quote.state != "cancelled":
        rows.append(button("cancel", ctx.texts["VE-155"], quote.id))
    rows.append(button("list", ctx.texts["VE-139"]))
    return tuple(rows)


@screen("resume")
async def _resume(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """A draft left with a line still without its product goes on from that question."""
    if (quote := await drafts.draft_or_card(ctx, seams, msg, arg, for_edit=True)) is None:
        return
    await ctx.set_focus(LINES, {"quote": quote.id})
    await screens_lines.ask_next(ctx, seams, quote)


@screen("seepdf")
async def _see_pdf(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """VE-043 for a version that is no longer a draft: its PDF as it was made."""
    if (quote := await visible_quote(ctx, arg)) is None or quote.state == "draft":
        return
    version = await records.current_version(ctx.conn, quote)
    if version.pdf_file_id is not None:
        await ctx.reply("VE-043", link=drive.pdf_link(version.pdf_file_id))
