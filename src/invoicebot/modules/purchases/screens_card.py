""" "Mis compras" and the card of a request (R-Q74, R-Q77), E-D287."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.amounts import money
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.screens import page_turns
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.purchases import money as purchase_money
from invoicebot.modules.purchases import records, reminders, rights, thread_mail
from invoicebot.modules.purchases.screens import (
    CLOSED_STATES,
    OPEN_STATES,
    PRICEABLE_STATES,
    ROWS,
    SCREENS,
    Seams,
    button,
    listing,
    may_pay,
    number_in,
    screen,
    supplier_name,
    visible_request,
)

_STATE_TEXTS = {
    "draft": "CP-501",
    "sent": "CP-502",
    "accepted": "CP-506",
    "rejected": "CP-507",
    "cancelled": "CP-508",
}


@screen("list")
async def _list(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """CP-089, the admin CP-090: the requests this person may see, newest first (R-K46, CP-230 when empty)."""
    offset = number_in(arg)
    visible = await rights.creators(ctx.conn, ctx.person, ctx.areas, ctx.now)
    room = ROWS - 1
    found = await records.recent(ctx.conn, visible, offset=offset, limit=room + 1)
    if not found and not offset:
        await ctx.reply("CP-230", buttons=(button("home", ctx.texts["CP-112"]),))
        return
    has_more = len(found) > room
    shown = found[: room - 1] if has_more else found
    rows = []
    for request in shown:
        described = ctx.texts["CP-503"].format(
            supplier=await supplier_name(ctx, request.supplier_id),
            state=ctx.texts[_STATE_TEXTS[request.state]],
        )
        rows.append(button("card", request.number, request.id, described))
    rows.extend(
        page_turns(
            offset,
            has_more,
            button("list", ctx.texts["CP-163"], offset + len(shown)),
            button("list", ctx.texts["CP-112"], 0),
        )
    )
    if not offset:
        rows.append(button("home", ctx.texts["CP-112"]))
    await ctx.reply("CP-090" if "admin" in ctx.areas else "CP-089", buttons=tuple(rows))


@screen("card")
async def _card(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """The card, for a request this person may see; anything else opens the home."""
    if (request := await visible_request(ctx, arg)) is None:
        await SCREENS["home"](ctx, seams, msg, "")
        return
    await _show(ctx, request)


# "Más tarde" shows the card again.
screen("later")(_card)


async def _show(ctx: ModuleContext, request: records.Request) -> None:
    """CP-189 cancelled after paying, CP-093 an order, CP-169 prices and no order, CP-168 neither."""
    supplier = await supplier_name(ctx, request.supplier_id)
    number = request.number
    sale = " · " + ctx.texts["CP-524"].format(number=number) if request.from_sale else ""
    values = {"supplier": supplier, "state": ctx.texts[_STATE_TEXTS[request.state]], "sale": sale}
    version = await records.shown_version(ctx.conn, request)
    paid, refunded, noted = await records.moved(ctx.conn, request.id)
    owed = Decimal(0)
    note = await records.cancel_note(ctx.conn, request.id)
    if note is not None:
        text, values["paid"], values["note"] = "CP-189", money(paid, request.currency), note
    elif version is None or version.total_net is None or version.total_gross is None:
        asked = await records.get_version(ctx.conn, request.id, 0)
        lines = [] if asked is None else await records.version_lines(ctx.conn, asked.id)
        text, values["lines"] = "CP-168", await listing(ctx, lines)
    else:
        values["reference"] = version.shown_reference(ctx.texts["CP-523"])
        values["net"] = money(version.total_net, request.currency)
        if request.state == "accepted":
            owed = max(purchase_money.owed(version.total_gross, paid, refunded, noted), Decimal(0))
            text = "CP-093"
            values["paid"] = money(paid, request.currency)
            values["owed"] = money(owed, request.currency)
        else:
            text = "CP-169"
    back = purchase_money.returnable(paid, refunded)
    invoiced = await records.invoice_of(ctx.conn, request.id) is not None
    priced = version is not None and bool(version.total_net)
    may_write = (
        request.expense_id is None
        or not may_pay(ctx)
        or await expenses_api.may_change(ctx.conn, ctx.areas, ctx.person, request.expense_id)
    )
    fits = _Fits(owed, back, invoiced, request.state in OPEN_STATES and priced, may_write)
    buttons = _rows(ctx, request, fits, await _mail_rows(ctx, request))
    await ctx.reply(text, buttons=buttons, record=f"{number} · {supplier}", **values)


async def _mail_rows(ctx: ModuleContext, request: records.Request) -> list[Button]:
    """ "Ver hilo" with a thread, and "Recordar proveedor" while something is awaited."""
    if await thread_mail.of(ctx, request) is None:
        return []
    rows = [button("thread", ctx.texts["CP-158"], request.id)]
    if await reminders.offered(ctx, request):
        rows.append(button("remind", ctx.texts["CP-148"], request.id))
    return rows


@dataclass(frozen=True)
class _Fits:
    """What the request's money and prices allow on its card."""

    owed: Decimal
    back: Decimal
    invoiced: bool
    orderable: bool
    #: The request's expense, if any, is one this person may change (E-D301).
    may_write: bool


def _rows(
    ctx: ModuleContext, request: records.Request, fits: _Fits, mail_rows: list[Button]
) -> tuple[Button, ...]:
    """What fits the state and the person's rights (R-Q74, R-Q77)."""
    rows = []
    if request.state == "draft":
        rows.append(button("send", ctx.texts["CP-115"], request.id))
    if request.state in PRICEABLE_STATES:
        rows.append(button("price", ctx.texts["CP-120"], request.id))
    if fits.orderable:
        rows.append(button("toorder", ctx.texts["CP-128"], request.id))
    visible_pay = may_pay(ctx)
    # E-D301 (question 41): a buyer who may not change the expense is not offered a payment that would refuse.
    if fits.owed and visible_pay and fits.may_write:
        rows.append(button("pay", ctx.texts["CP-130"], request.id))
    if fits.back and visible_pay:
        rows.append(button("refund", ctx.texts["CP-135"], request.id))
    if fits.invoiced and visible_pay:
        rows.append(button("creditnote", ctx.texts["CP-136"], request.id))
    rows += mail_rows
    if request.expense_id is not None and visible_pay:
        rows.append(expenses_api.open_expense(request.expense_id, ctx.texts["CP-141"]))
    if request.state not in CLOSED_STATES:
        rows.append(button("cancel", ctx.texts["CP-159"], request.id))
    rows.append(button("list", ctx.texts["CP-112"]))
    return tuple(rows)
