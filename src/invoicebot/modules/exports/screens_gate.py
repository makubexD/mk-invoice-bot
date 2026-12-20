"""The gate's screens: "Confirmar", "Aún no" and "Quién confirma" (R-E4 to R-E6)."""

from __future__ import annotations

from zoneinfo import ZoneInfo

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel import store
from invoicebot.kernel.button_ids import number_in
from invoicebot.kernel.daily import holders_of
from invoicebot.kernel.registry import CONTAINER_AREA, ModuleContext
from invoicebot.kernel.report_format import shown_date
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.exports import gate, records, rights, screens_place
from invoicebot.modules.exports.audit import By
from invoicebot.modules.exports.screens import Seams, button, screen
from invoicebot.modules.exports.screens_home import home
from invoicebot.modules.sales import api as sales_api

#: The rows a WhatsApp list holds.
_PEOPLE_MAX = 10


async def _asked_sale(ctx: ModuleContext, arg: str) -> sales_api.Sale | None:
    """The quotation an answer button names, for the admin or its representative; else None."""
    quote_id = number_in(arg)
    if quote_id is None:
        return None
    allowed = rights.allowed(ctx.areas, "confirm") or (
        CONTAINER_AREA in ctx.areas and await gate.represents(ctx.conn, ctx.person, quote_id)
    )
    return await sales_api.sale(ctx.conn, quote_id) if allowed else None


@screen("ok")
async def _confirm(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    sale = await _asked_sale(ctx, arg)
    if sale is None:
        await home(ctx)
        return
    operation = await gate.confirm(ctx.conn, By(ctx.person, ctx.now), sale.id)
    if operation is None:
        await refused(ctx, sale.id)
        return
    await tell_confirmed(ctx, seams, operation)


async def tell_confirmed(ctx: ModuleContext, seams: Seams, operation: records.Operation) -> None:
    """EM-007 to the representative and EM-008 to the admin, whoever of them confirmed (R-E6)."""
    thanked = await gate.active_representative(ctx.conn, operation.customer_id)
    if thanked == ctx.person:
        await ctx.reply("EM-007", record=operation.number)
    elif thanked is not None:
        await ctx.notify(thanked, "EM-007", record=operation.number)
    # The branches are read as the admin the question is for, whoever confirmed.
    buttons = await screens_place.places(ctx.conn, ctx.texts, frozenset({"admin"}), operation.id)
    values = await screens_place.question(ctx.conn, operation)
    if rights.allowed(ctx.areas, "confirm"):
        await ctx.reply("EM-008", record=operation.number, buttons=buttons, **values)
        return
    for admin in await holders_of(ctx.conn, seams.roles, "admin"):
        await ctx.notify(admin, "EM-008", record=operation.number, buttons=buttons, **values)


async def refused(ctx: ModuleContext, quote_id: int) -> None:
    """Say why: already confirmed, naming no one, or cancelled; else the home.

    A representative may be told only the first (R-E5), so any other refusal says nothing to them.
    """
    if (operation := await records.live_operation(ctx.conn, quote_id)) is not None:
        day = operation.confirmed_at.astimezone(ZoneInfo(ctx.timezone))
        await ctx.reply("EM-004", record=operation.number, date=shown_date(ctx.settings, day))
        return
    if not rights.allowed(ctx.areas, "confirm"):
        return
    sale = await sales_api.sale(ctx.conn, quote_id)  # read again: a cancellation may have just landed
    if sale is not None and sale.state == "cancelled":
        await ctx.reply("EM-033", record=sale.number)
        return
    await home(ctx)


@screen("later")
async def _later(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """EM-005: nothing changes, and the quotation stays listed as unconfirmed."""
    sale = await _asked_sale(ctx, arg)
    if sale is None:
        await home(ctx)
        return
    operation = await records.live_operation(ctx.conn, sale.id)
    if operation is not None or sale.state == "cancelled":  # answered since the question
        await refused(ctx, sale.id)
        return
    await ctx.reply("EM-005", record=sale.number)


async def _linkable(ctx: ModuleContext, arg: str) -> tuple[sales_api.Sale, list[store.DbPerson]] | None:
    """The quotation and who may be linked to its customer, for the admin; else None."""
    if not arg.isdecimal() or not rights.allowed(ctx.areas, "confirm"):
        return None
    sale = await sales_api.sale(ctx.conn, int(arg))
    people = await gate.candidates(ctx.conn)
    return None if sale is None or not people else (sale, people)


@screen("who")
async def _who(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """EM-006: the people who may confirm for this quotation's customer."""
    if (found := await _linkable(ctx, arg)) is None:
        await home(ctx)
        return
    sale, people = found
    customer = await catalog_api.get_customer(ctx.conn, ctx.areas, sale.customer_id)
    buttons = tuple(
        button("pick", person.display_name, f"{sale.id}_{person.profile_id}")
        # shortcut: no "Ver más"; a company has far fewer representatives than a list holds.
        for person in people[:_PEOPLE_MAX]
    )
    name = "" if customer is None else customer.short_name
    await ctx.reply("EM-006", record=sale.number, buttons=buttons, customer=name)


@screen("pick")
async def _pick(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Link the person, ask them if the container still waits, and ask the admin again."""
    quote_id, _, profile_id = arg.partition("_")
    found = await _linkable(ctx, quote_id)
    if found is None or all(person.profile_id != profile_id for person in found[1]):
        await home(ctx)
        return
    sale = found[0]
    by = By(ctx.person, ctx.now)
    await records.set_representative(ctx.conn, by, sale.number, sale.customer_id, profile_id)
    if sale.state != "accepted" or sale.agreed_version is not None:
        await home(ctx)
        return
    await records.ask_again(ctx.conn, sale.id)
    values = await gate.proforma(ctx.conn, sale)
    answers = gate.answers(ctx.texts, sale.id)
    await ctx.notify(profile_id, "EM-003", record=sale.number, buttons=answers, **values)
    buttons = gate.admin_buttons(ctx.texts, sale.id, linkable=True)
    await ctx.reply("EM-002", record=sale.number, buttons=buttons, **values)
