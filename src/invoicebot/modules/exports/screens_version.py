"""A new proforma version for a container already confirmed: make, use or discard it (R-E20)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal
from itertools import zip_longest

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.amounts import money, plain
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.exports import documents, records
from invoicebot.modules.exports.audit import By
from invoicebot.modules.exports.screens import Seams, back_button, button, screen
from invoicebot.modules.exports.screens_card import (
    card,
    may_change_versions,
    open_one,
    waiting_version,
)
from invoicebot.modules.exports.screens_home import home
from invoicebot.modules.exports.screens_invoice import (
    INVOICING,
    agreed_proforma,
    invoiced_net,
    recheck_invoice,
)
from invoicebot.modules.exports.screens_issue import waits
from invoicebot.modules.exports.screens_packing import new_lines
from invoicebot.modules.exports.screens_send import send_button
from invoicebot.modules.sales import api as sales_api

#: The changed lines EM-031 shows; the PDF has them all.
_CHANGES_MAX = 9


async def _changeable(
    ctx: ModuleContext, seams: Seams, arg: str
) -> tuple[records.Operation, sales_api.Sale] | None:
    """The open operation and its sale for who may change its versions; else answers and None."""
    if (operation := await open_one(ctx, arg)) is None:
        await home(ctx)
        return None
    sale = await sales_api.sale(ctx.conn, operation.quote_id)
    if sale is None or sale.state == "cancelled" or sale.versions_closed:
        await card(ctx, seams, operation.id)
        return None
    if not await may_change_versions(ctx, sale):
        await ctx.reply(
            "EM-034",
            record=operation.number,
            buttons=(back_button(ctx.texts, operation.id),),
        )
        return None
    return operation, sale


async def _settled(
    ctx: ModuleContext, seams: Seams, arg: str
) -> tuple[records.Operation, sales_api.Sale] | None:
    """As :func:`_changeable`, and EM-039 while the version's mail is on its way, or EM-098 while an
    invoice or credit note attempt waits (R-E46)."""
    if (found := await _changeable(ctx, seams, arg)) is None:
        return None
    if await waits(ctx, found[0], INVOICING):
        return None
    if await sales_api.sending(ctx.conn, found[1].id):
        await ctx.reply("EM-039", record=found[0].number, version=found[1].current_version)
        return None
    return found


@screen("change")
async def _change(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """EM-030: "Crear v{n}" is Ventas' own "Nueva versión"."""
    if (found := await _changeable(ctx, seams, arg)) is None:
        return
    operation, sale = found
    following = await sales_api.next_version(ctx.conn, sale.id)
    create = ctx.texts["EM-175"].format(version=following)
    buttons = (
        sales_api.new_version_button(sale.id, create),
        button("open", ctx.texts["EM-174"], operation.id),
        back_button(ctx.texts, operation.id),
    )
    values = {"version": sale.agreed_version, "next": following}
    await ctx.reply("EM-030", record=operation.number, buttons=buttons, **values)


@screen("use")
async def _use(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """EM-031: the lines that changed and both totals, before the version is used."""
    if (found := await _changeable(ctx, seams, arg)) is None:
        return
    operation, sale = found
    newer = await waiting_version(ctx, sale)
    if newer is None or sale.agreed_version is None:
        await card(ctx, seams, operation.id)
        return
    totals = {v.version: v.total for v in await sales_api.sale_versions(ctx.conn, sale.id)}
    before = await sales_api.sale_lines(ctx.conn, sale.id, sale.agreed_version)
    after = await sales_api.sale_lines(ctx.conn, sale.id, newer)
    values = {
        "version": newer,
        "cases": plain(sum((line.quantity for line in after), Decimal(0))),
        "total": money(totals[newer], sale.currency),
        "old_total": money(totals[sale.agreed_version], sale.currency),
        "changes": _changes(ctx.texts, before, after, sale.currency),
    }
    buttons = (
        button("adopt", ctx.texts["EM-181"], f"{operation.id}_{newer}"),
        button("open", ctx.texts["EM-117"], operation.id),
    )
    await ctx.reply("EM-031", record=operation.number, buttons=buttons, **values)


def _changes(
    texts: Mapping[str, str],
    before: Sequence[sales_api.SaleLine],
    after: Sequence[sales_api.SaleLine],
    currency: str,
) -> str:
    """One row per line added (+), removed (-) or changed (old → new)."""
    old, new = _by_item(before), _by_item(after)
    rows: list[str] = []
    for item in dict.fromkeys((*old, *new)):  # the old order, then what is new
        for was, now in zip_longest(old.get(item, []), new.get(item, [])):
            if was is None:
                rows.append(f"+ {now.text}: {_amount(now, currency)}")
            elif now is None:
                rows.append(f"- {was.text}: {_amount(was, currency)}")
            elif (was.quantity, was.price) != (now.quantity, now.price):
                rows.append(f"{now.text}: {_amount(was, currency)} → {_amount(now, currency)}")
    hidden = len(rows) - _CHANGES_MAX
    more = [texts["EM-528"].format(n=hidden)] if hidden > 0 else []
    return "\n".join(rows[:_CHANGES_MAX] + more)


def _by_item(
    lines: Sequence[sales_api.SaleLine],
) -> dict[tuple[int | None, str, str | None], list[sales_api.SaleLine]]:
    items: dict[tuple[int | None, str, str | None], list[sales_api.SaleLine]] = {}
    for line in lines:
        items.setdefault((line.product_id, line.text, line.unit), []).append(line)
    return items


def _amount(line: sales_api.SaleLine, currency: str) -> str:
    price = "—" if line.price is None else money(line.price, currency)
    return f"{plain(line.quantity)} × {price}"


@screen("adopt")
async def _adopt(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """EM-032 with the forwarder's text; a second press only opens the card."""
    operation_id, _, version = arg.partition("_")
    if (found := await _settled(ctx, seams, operation_id)) is None:
        return
    operation, sale = found
    by = sales_api.By(ctx.person, ctx.now)
    old_total = (await agreed_proforma(ctx, operation)).total
    if not version.isdecimal() or not await sales_api.adopt(ctx.conn, by, sale.id, int(version)):
        await card(ctx, seams, operation.id)
        return
    await documents.drop_weights(ctx.conn, operation.id)
    versions = await sales_api.sale_versions(ctx.conn, sale.id)
    pdf = next(v.pdf_file_id for v in versions if v.version == int(version))
    if pdf is None:
        raise RuntimeError(f"{operation.number}: the adopted version has no PDF")
    text = f"{ctx.texts['EM-202'].format(version=version)}\n{sales_api.pdf_link(pdf)}"
    send = await send_button(ctx, operation, "version")
    buttons = (*send, button("open", ctx.texts["EM-117"], operation.id))
    values = {"version": version, "text": text}
    await ctx.reply("EM-032", record=operation.number, buttons=buttons, **values)
    # What was made for the old version is not done any more; nothing was sent, or versions were closed.
    # The check of a filed invoice compares the total only (E-D469): an accepted one stands at the same
    # total, or at the one that was invoiced.
    accepted = (await documents.get(ctx.conn, operation.id)).invoice_ok_at is not None
    new_total = (await agreed_proforma(ctx, operation)).total
    stands = accepted and new_total in (old_total, await invoiced_net(ctx, operation))
    changes: dict[str, object] = dict(documents.LIST_UNDONE)
    if not stands:
        changes |= {"invoice_ok_at": None, "invoice_ok_by": None}
    await documents.save(ctx.conn, By(ctx.person, ctx.now), operation, changes)
    if not stands:
        await recheck_invoice(ctx, operation)
    await new_lines(ctx, seams, operation)


@screen("discard")
async def _discard(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Drop the draft never adopted: the agreed version is the current one again.

    The press names the draft it was shown for; an older message never discards a newer draft.
    """
    operation_id, _, version = arg.partition("_")
    if (found := await _settled(ctx, seams, operation_id)) is None:
        return
    operation, sale = found
    if version.isdecimal():
        await sales_api.discard(ctx.conn, sales_api.By(ctx.person, ctx.now), sale.id, only=int(version))
    await card(ctx, seams, operation.id)
