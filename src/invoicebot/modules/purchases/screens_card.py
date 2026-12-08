""" "Mis compras" and the card of a request (R-Q74, R-Q77), E-D287."""

from __future__ import annotations

from decimal import Decimal

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.amounts import money
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.purchases import records, rights
from invoicebot.modules.purchases.screens import SCREENS, Seams, button, listing, screen

#: No list is longer, its "Más" row included (R-Q19).
_ROWS = 10
_STATE_TEXTS = {
    "draft": "CP-501",
    "sent": "CP-502",
    "accepted": "CP-506",
    "rejected": "CP-507",
    "cancelled": "CP-508",
}
#: The states that can still take prices; without mail a request only reaches "Borrador".
_OPEN = ("draft", "sent")


@screen("list")
async def _list(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """CP-089, the admin CP-090: the requests this person may see, newest first."""
    offset = int(arg) if arg.isdecimal() else 0
    visible = await rights.creators(ctx.conn, ctx.person, ctx.areas, ctx.now)
    found = await records.recent(ctx.conn, visible, offset=offset, limit=_ROWS + 1)
    shown = found if len(found) <= _ROWS else found[: _ROWS - 1]
    rows = []
    for request in shown:
        described = ctx.texts["CP-503"].format(
            supplier=await _supplier(ctx, request.supplier_id), state=ctx.texts[_STATE_TEXTS[request.state]]
        )
        rows.append(button("card", request.number, request.id, described))
    if len(shown) < len(found):
        rows.append(button("list", ctx.texts["CP-163"], offset + len(shown)))
    if not rows:
        rows.append(button("home", ctx.texts["CP-112"]))
    await ctx.reply("CP-090" if "admin" in ctx.areas else "CP-089", buttons=tuple(rows))


@screen("card")
async def _card(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """The card, for a request this person may see; anything else opens the home."""
    request = await records.get_request(ctx.conn, int(arg)) if arg.isdecimal() else None
    visible = await rights.creators(ctx.conn, ctx.person, ctx.areas, ctx.now)
    if request is None or not rights.allowed(visible, request.created_by):
        await SCREENS["home"](ctx, seams, msg, "")
        return
    await _show(ctx, request)


# shortcut: paying and cancelling are part 2's; until then their rows show the card again.
screen("pay")(_card)
screen("cancel")(_card)


async def _show(ctx: ModuleContext, request: records.Request) -> None:
    """CP-093 for an order, CP-169 for prices with no order, CP-168 with no price yet."""
    supplier = await _supplier(ctx, request.supplier_id)
    number = request.number
    sale = " · " + ctx.texts["CP-524"].format(number=number) if request.from_sale else ""
    values = {"supplier": supplier, "state": ctx.texts[_STATE_TEXTS[request.state]], "sale": sale}
    version = await records.shown_version(ctx.conn, request)
    paid = await records.paid(ctx.conn, request.id)
    owed = Decimal(0)
    if version is None or version.total_net is None or version.total_gross is None:
        asked = await records.get_version(ctx.conn, request.id, 0)
        lines = [] if asked is None else await records.version_lines(ctx.conn, asked.id)
        text, values["lines"] = "CP-168", await listing(ctx, lines)
    else:
        values["reference"] = version.reference or ctx.texts["CP-523"]
        values["net"] = money(version.total_net, request.currency)
        if request.state == "accepted":
            owed = max(version.total_gross - paid, Decimal(0))
            text = "CP-093"
            values["paid"] = money(paid, request.currency)
            values["owed"] = money(owed, request.currency)
        else:
            text = "CP-169"
    await ctx.reply(text, buttons=_rows(ctx, request, owed), record=f"{number} · {supplier}", **values)


def _rows(ctx: ModuleContext, request: records.Request, owed: Decimal) -> tuple[Button, ...]:
    """What fits the state and the person's rights (R-Q74, R-Q77)."""
    rows = []
    if request.state in _OPEN:
        rows.append(button("price", ctx.texts["CP-120"], request.id))
    visible_pay = "gastos" in ctx.areas
    if owed and visible_pay:
        rows.append(button("pay", ctx.texts["CP-130"], request.id))
    if request.expense_id is not None and visible_pay:
        rows.append(expenses_api.open_expense(request.expense_id, ctx.texts["CP-141"]))
    if request.state not in ("rejected", "cancelled"):
        rows.append(button("cancel", ctx.texts["CP-159"], request.id))
    rows.append(button("list", ctx.texts["CP-112"]))
    return tuple(rows)


async def _supplier(ctx: ModuleContext, party_id: int) -> str:
    party = await catalog_api.get_supplier(ctx.conn, ctx.areas, party_id)
    return "" if party is None else party.short_name
