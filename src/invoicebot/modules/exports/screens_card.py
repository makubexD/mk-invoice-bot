"""An operation's card, its "Más" list and "Anular embarque" (R-E7, R-E8)."""

from __future__ import annotations

from datetime import timedelta

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel import store
from invoicebot.kernel.amounts import money
from invoicebot.kernel.daily import holders_of
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.exports import documents, ids, invoice, issues, records, rights, steps
from invoicebot.modules.exports.audit import By
from invoicebot.modules.exports.screens import WAIT, Seams, button, screen
from invoicebot.modules.exports.screens_home import home
from invoicebot.modules.results import api as results_api
from invoicebot.modules.sales import api as sales_api

#: Each step's line on the card.
_LINES = {
    "proforma": "EM-512",
    "load": "EM-513",
    "unit": "EM-514",
    "guide": "EM-515",
    "ticket": "EM-516",
    "packing": "EM-517",
    "bl": "EM-518",
    "sailing": "EM-519",
}
#: The button that does the next step: its screen and label.
_DOES = {
    "load": ("load", "EM-119"),
    "unit": ("unit", "EM-120"),
    "guide": ("guide", "EM-125"),
    "ticket": ("ticket", "EM-159"),
    "packing": ("packing", "EM-130"),
    "bl": ("bl", "EM-138"),
    "sailing": ("sail", "EM-115"),
}


#: "Posponer 2 h".
_SNOOZE = timedelta(hours=2)
#: The people "Encargado de carga" lists; one more row is "Volver" (P1).
_PEOPLE_MAX = 9


async def card(ctx: ModuleContext, seams: Seams, operation_id: int) -> None:
    """EM-011: the steps, what was collected (the admin's) and what can be done now."""
    if (found := await _found(ctx, operation_id)) is None:
        await home(ctx)
        return
    operation, sale = found
    if sale.state == "cancelled":  # R-E8: no step is offered
        await ctx.reply("EM-033", record=operation.number, buttons=_cancel_button(ctx, operation))
        return
    unit = await records.get_unit(ctx.conn, operation.id)
    noted = await documents.get(ctx.conn, operation.id)
    customer = await catalog_api.get_customer(ctx.conn, ctx.areas, operation.customer_id)
    lines = [
        f"{step.mark} {ctx.texts[_LINES[step.name]].format(version=sale.agreed_version)}"
        for step in steps.steps(operation, unit, noted)
    ]
    values = {
        "customer": "" if customer is None else customer.short_name,
        "booking": operation.booking or "—",
        "steps": "\n".join(lines),
        "paid": await collected(ctx, seams, sale),
    }
    buttons = await _buttons(ctx, operation, unit, sale)
    await ctx.reply("EM-011", record=operation.number, buttons=buttons, **values)


async def _found(
    ctx: ModuleContext, operation_id: int, *, lock: bool = False
) -> tuple[records.Operation, sales_api.Sale] | None:
    """The operation that is not cancelled and its sale, for who may work on it; else None."""
    if not rights.allowed(ctx.areas, "work"):
        return None
    operation = await records.get_operation(ctx.conn, operation_id, lock=lock)
    if operation is None or operation.state == "cancelled":
        return None
    sale = await sales_api.sale(ctx.conn, operation.quote_id)
    return None if sale is None else (operation, sale)


async def collected(ctx: ModuleContext, seams: Seams, sale: sales_api.Sale) -> str:
    """EM-520 for who may see it, else nothing (E-D419)."""
    if not rights.sees_collected(ctx.areas, seams.settings.current.collected_visible_to):
        return ""
    versions = await sales_api.sale_versions(ctx.conn, sale.id)
    total = next(v.total for v in versions if v.version == sale.agreed_version)
    paid = money(sale.collected, sale.currency)
    return ctx.texts["EM-520"].format(paid=paid, total=money(total, sale.currency))


async def may_change_versions(ctx: ModuleContext, sale: sales_api.Sale) -> bool:
    """Whether this person may change the quotation's versions from here (R-E2, R-E20)."""
    if sale.versions_closed:
        return False
    return await sales_api.may_change(ctx.conn, ctx.person, ctx.areas, ctx.now, sale.id)


async def _buttons(
    ctx: ModuleContext,
    operation: records.Operation,
    unit: records.Unit | None,
    sale: sales_api.Sale,
) -> tuple[Button, ...]:
    """The next step ("Usar v{n}" in its place while a newer version waits), "Archivos", "Más"."""
    files = button("files", ctx.texts["EM-108"], operation.id)
    if operation.state != "open":
        return (files, *await _result_button(ctx, operation))
    does: tuple[Button, ...] = ()
    noted = await documents.get(ctx.conn, operation.id)
    found = _DOES.get(steps.next_step(operation, unit, noted))
    if found == _DOES["packing"] and noted.packing_list_at is not None:
        found = ("invoice", "EM-133")  # the list is done; the step still waits for the invoice
    if found == _DOES["bl"] and noted.bl_checks is not None:
        found = ("blsee", "EM-177")
    arg = str(operation.id)
    if noted.sailed_on is not None:
        found, arg = ("kind", "EM-144"), f"{operation.id}_dam"  # sailed: the DAM closes it
    if noted.invoice_ok_at is not None and noted.packing_list_at is not None and noted.unsent:
        found, arg = ("send", "EM-145"), str(operation.id)
    if await _totals_wait(ctx, operation, noted, sale):
        found, arg = ("totals", "EM-535"), str(operation.id)
    if found is not None:
        does = (button(found[0], ctx.texts[found[1]], arg),)
    if (newer := await waiting_version(ctx, sale)) is not None and await may_change_versions(ctx, sale):
        does = (button("use", ctx.texts["EM-129"].format(version=newer), operation.id),)
    return (*does, files, button("more", ctx.texts["EM-109"], operation.id))


async def _result_button(ctx: ModuleContext, operation: records.Operation) -> tuple[Button, ...]:
    """[Resultado], once the shipment has sailed, for who may see results (E-D464)."""
    if (await documents.get(ctx.conn, operation.id)).sailed_on is None:
        return ()
    found = results_api.card_button(ctx, operation.quote_id, ctx.texts["EM-565"])
    return () if found is None else (found,)


async def _totals_wait(
    ctx: ModuleContext, operation: records.Operation, noted: documents.Documents, sale: sales_api.Sale
) -> bool:
    """Whether typed totals wait for this person to confirm them (R-E25)."""
    if noted.invoice_ok_at is not None or not rights.allowed(ctx.areas, "accept"):
        return False
    agreed = sale.agreed_version or sale.current_version
    total = next(v.total for v in await sales_api.sale_versions(ctx.conn, sale.id) if v.version == agreed)
    return bool(invoice.waiting_totals(await records.files_of(ctx.conn, operation.id), total))


async def waiting_version(ctx: ModuleContext, sale: sales_api.Sale) -> int | None:
    """The current version when it is after the agreed one and has its PDF, or None.

    Only the current version can be adopted, so an older one with a PDF is not offered once a newer draft
    exists.
    """
    agreed = sale.agreed_version or sale.current_version
    newer = [
        v.version
        for v in await sales_api.sale_versions(ctx.conn, sale.id)
        if v.version == sale.current_version and v.version > agreed and v.pdf_file_id is not None
    ]
    return max(newer, default=None)


def _cancel_button(ctx: ModuleContext, operation: records.Operation) -> tuple[Button, ...]:
    """ "Anular embarque", for who may cancel an open operation."""
    if operation.state != "open" or not rights.allowed(ctx.areas, "cancel"):
        return ()
    return (button("cancel", ctx.texts["EM-116"], operation.id),)


@screen("open")
async def _open(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    if not arg.isdecimal():
        await home(ctx)
        return
    await card(ctx, seams, int(arg))


@screen("back")
async def _back(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Volver": the card, and the question left behind no longer takes what is typed (R-K46).

    A stale "Volver" of another operation leaves the question now open untouched.
    """
    state = ctx.focus.state if ctx.focus is not None else {}
    # the mail steps keep "<operation>_<kind>" under "arg"; the others keep "operation"
    asked = state.get("operation") or str(state.get("arg", "")).partition("_")[0] or None
    if asked is None or str(asked) == arg:
        await ctx.close_focus()
    await _open(ctx, seams, _msg, arg)


@screen("more")
async def _more(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Más": only what applies."""
    found = await _found(ctx, int(arg)) if arg.isdecimal() else None
    if found is None:
        await home(ctx)
        return
    operation, sale = found
    if operation.state != "open" or sale.state == "cancelled":
        await card(ctx, seams, operation.id)
        return
    rows: list[Button] = []
    if await may_change_versions(ctx, sale):
        if sale.agreed_version is not None and sale.current_version > sale.agreed_version:
            # The draft is already there: it is changed in Ventas.
            rows.append(sales_api.card_button(sale.id, ctx.texts["EM-110"]))
            rows.append(button("discard", ctx.texts["EM-179"], f"{operation.id}_{sale.current_version}"))
        else:
            rows.append(button("change", ctx.texts["EM-110"], operation.id))
    rows.append(button("reload", ctx.texts["EM-111"], operation.id))
    rows.append(button("boss", ctx.texts["EM-112"], operation.id))
    if any(f.kind == "invoice" for f in await records.files_of(ctx.conn, operation.id)):
        rows.append(button("correct", ctx.texts["EM-113"], operation.id))
    rows += await _late_rows(ctx, operation)
    if await records.booking_thread(ctx.conn, operation.id) is not None:
        rows.append(button("mails", ctx.texts["EM-180"], operation.id))
    rows += _cancel_button(ctx, operation)
    rows += await _result_button(ctx, operation)
    rows.append(button("open", ctx.texts["EM-117"], operation.id))
    await ctx.reply("EM-109", record=operation.number, buttons=tuple(rows))


@screen("mails")
async def _mails(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Correos": the booking thread in the company's Gmail (R-E7)."""
    found = await _found(ctx, int(arg)) if arg.isdecimal() else None
    if found is None:
        await home(ctx)
        return
    operation = found[0]
    if (thread_id := await records.booking_thread(ctx.conn, operation.id)) is None:
        await card(ctx, seams, operation.id)
        return
    back = (button("open", ctx.texts["EM-117"], operation.id),)
    link = sales_api.thread_link(seams.company_address, thread_id)
    await ctx.reply("EM-542", record=operation.number, buttons=back, link=link)


async def _late_rows(ctx: ModuleContext, operation: records.Operation) -> list[Button]:
    """ "Cambió precinto" once a seal is noted and "Zarpó" once weighed, both until it sails."""
    noted = await documents.get(ctx.conn, operation.id)
    if noted.sailed_on is not None:
        return []
    rows = []
    unit = await records.get_unit(ctx.conn, operation.id)
    if unit is not None and (unit.seal_customs or unit.seal_line):
        rows.append(button("seal", ctx.texts["EM-114"], operation.id))
    if noted.ticket_at is not None:
        rows.append(button("sail", ctx.texts["EM-115"], operation.id))
    return rows


async def _cancellable(ctx: ModuleContext, arg: str) -> records.Operation | None:
    """The open operation, locked, for who may cancel it; else None."""
    if not arg.isdecimal() or not rights.allowed(ctx.areas, "cancel"):
        return None
    found = await _found(ctx, int(arg), lock=True)
    return None if found is None or found[0].state != "open" else found[0]


@screen("cancel")
async def _cancel(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """EM-012: asked once; EM-098 while an attempt of any kind waits (R-E46)."""
    if (operation := await _cancellable(ctx, arg)) is None:
        await home(ctx)
        return
    if await WAIT["issue"](ctx, operation, issues.KINDS):
        return
    buttons = (
        button("drop", ctx.texts["EM-116"], operation.id),
        button("open", ctx.texts["EM-117"], operation.id),
    )
    await ctx.reply("EM-012", record=operation.number, buttons=buttons)


@screen("drop")
async def _drop(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Cancel the operation, keep its files and let the quotation go (R-E8, R-E20)."""
    if (operation := await _cancellable(ctx, arg)) is not None:
        if await WAIT["issue"](ctx, operation, issues.KINDS):
            return
        await records.cancel_operation(ctx.conn, By(ctx.person, ctx.now), operation)
        await sales_api.release(ctx.conn, sales_api.By(ctx.person, ctx.now), operation.quote_id)
    await home(ctx)


async def open_one(ctx: ModuleContext, arg: str) -> records.Operation | None:
    """The open operation, locked, for who may work on it; else None."""
    if not arg.isdecimal():
        return None
    found = await _found(ctx, int(arg), lock=True)
    return None if found is None or found[0].state != "open" else found[0]


@screen("boss")
async def _boss(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Encargado de carga": who holds ``embarques`` (R-E19)."""
    if (operation := await open_one(ctx, arg)) is None:
        await home(ctx)
        return
    names = {p.profile_id: p.display_name for p in await store.list_people(ctx.conn)}
    holders = await holders_of(ctx.conn, seams.roles, ids.AREA)
    # shortcut: the first nine by name; a team that large would need "Ver más".
    people = sorted(holders, key=lambda person: names.get(person, person))[:_PEOPLE_MAX]
    rows = tuple(button("take", names.get(p, p), f"{operation.id}_{p}") for p in people)
    back = button("open", ctx.texts["EM-117"], operation.id)
    await ctx.reply("EM-029", record=operation.number, buttons=(*rows, back))


@screen("take")
async def _take(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    operation_id, _, person = arg.partition("_")
    if (operation := await open_one(ctx, operation_id)) is None:
        await home(ctx)
        return
    if person in await holders_of(ctx.conn, seams.roles, ids.AREA):
        changes = {"load_owner": person}
        await records.update_operation(ctx.conn, By(ctx.person, ctx.now), operation, changes)
    await card(ctx, seams, operation.id)


@screen("snooze")
async def _snooze(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Posponer 2 h" on a loading reminder (R-E18)."""
    if (operation := await open_one(ctx, arg)) is None:
        await home(ctx)
        return
    await records.snooze_reminder(ctx.conn, operation.id, "guide", _SNOOZE)
    await card(ctx, seams, operation.id)
