"""Where a container is loaded: a branch or the port, then the supplier's contact (R-E6)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel import store
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.screens import page_turns
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.exports import records, rights
from invoicebot.modules.exports.audit import By
from invoicebot.modules.exports.notice import offer_notice
from invoicebot.modules.exports.screens import Seams, back_button, button, screen
from invoicebot.modules.exports.screens_card import card
from invoicebot.modules.exports.screens_home import home
from invoicebot.modules.sales import api as sales_api

#: The rows a WhatsApp list holds (P1).
_ROWS_MAX = 10


async def places(
    conn: AsyncConnection[Any],
    texts: Mapping[str, str],
    areas: frozenset[str],
    operation_id: int,
    offset: int = 0,
    *,
    with_back: bool = False,
) -> tuple[Button, ...]:
    """The loading branches from ``offset``, the one last used first, "Va al puerto" and the turns (R-K45)."""
    branches = await catalog_api.loading_branches(conn, areas)
    last = await records.last_branch(conn)
    rest = sorted(branches, key=lambda branch: branch.id != last)[offset:]
    # One row is the port's, on a later page another is "Volver", and EM-008's own "Volver" one more.
    room = _ROWS_MAX - 1 - (offset > 0) - with_back
    has_more = len(rest) > room
    shown = rest[: room - 1 if has_more else room]
    rows = tuple(button("at", branch.name, f"{operation_id}_{branch.id}") for branch in shown)
    turns = page_turns(
        offset,
        has_more,
        button("places", texts["EM-171"], f"{operation_id}_{offset + len(shown)}"),
        button("places", texts["EM-117"], f"{operation_id}_0"),
    )
    return (*rows, *turns, button("port", texts["EM-104"], operation_id))


async def question(conn: AsyncConnection[Any], operation: records.Operation) -> dict[str, object]:
    """Who confirmed and the frozen version, as EM-008 says them."""
    names = {p.profile_id: p.display_name for p in await store.list_people(conn)}
    sale = await sales_api.sale(conn, operation.quote_id)
    person = names.get(operation.confirmed_by, operation.confirmed_by)
    return {"person": person, "version": None if sale is None else sale.agreed_version}


async def workable(ctx: ModuleContext, arg: str) -> records.Operation | None:
    """The open operation a button names, for who may work on it; else say why and None."""
    if not arg.isdecimal() or not rights.allowed(ctx.areas, "work"):
        await home(ctx)
        return None
    operation = await records.get_operation(ctx.conn, int(arg), lock=True)
    if operation is None or operation.state != "open":
        await home(ctx)
        return None
    sale = await sales_api.sale(ctx.conn, operation.quote_id)
    if sale is not None and sale.state == "cancelled":  # R-E8: no step is offered
        await ctx.reply("EM-033", record=operation.number)
        return None
    return operation


async def _chosen(ctx: ModuleContext, arg: str) -> tuple[records.Operation, catalog_api.Branch] | None:
    """The operation and the loading branch of ``<operation>_<branch>``; else answered and None."""
    operation_id, _, branch_id = arg.partition("_")
    if (operation := await workable(ctx, operation_id)) is None:
        return None
    for branch in await catalog_api.loading_branches(ctx.conn, ctx.areas):
        if str(branch.id) == branch_id:
            return operation, branch
    await home(ctx)
    return None


@screen("places")
async def _places(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """EM-008's list again: "Ver más" and "Elegir otra"."""
    operation_id, _, offset = arg.partition("_")
    if (operation := await workable(ctx, operation_id)) is None:
        return
    await show_places(ctx, operation, int(offset) if offset.isdecimal() else 0)


async def show_places(ctx: ModuleContext, operation: records.Operation, offset: int = 0) -> None:
    """EM-008 with the places from ``offset``."""
    first = offset == 0  # a later page already has "Volver" to the first
    buttons = await places(ctx.conn, ctx.texts, ctx.areas, operation.id, offset, with_back=first)
    if first:
        buttons += (back_button(ctx.texts, operation.id),)
    values = await question(ctx.conn, operation)
    await ctx.reply("EM-008", record=operation.number, buttons=buttons, **values)


async def refuse_origin(
    ctx: ModuleContext, seams: Seams, operation: records.Operation, branch: catalog_api.Branch
) -> bool:
    """Answer EM-009 when the branch cannot be a guide's origin (R-E6)."""
    if branch.anexo_code in {anexo.code for anexo in seams.settings.current.company_anexos}:
        return False
    buttons = (
        button("places", ctx.texts["EM-105"], f"{operation.id}_0"),
        button("keep", ctx.texts["EM-106"], f"{operation.id}_{branch.id}"),
    )
    await ctx.reply("EM-009", record=operation.number, buttons=buttons, branch=branch.name)
    return True


@screen("at")
async def _at(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Take a branch; one that cannot be a guide's origin asks first (EM-009)."""
    if (found := await _chosen(ctx, arg)) is None:
        return
    operation, branch = found
    if await refuse_origin(ctx, seams, operation, branch):
        return
    await load_at(ctx, seams, operation, branch)


@screen("keep")
async def _keep(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "La registraré": the branch stays; the guide waits for its code."""
    if (found := await _chosen(ctx, arg)) is not None:
        await load_at(ctx, seams, *found)


async def load_at(
    ctx: ModuleContext, seams: Seams, operation: records.Operation, branch: catalog_api.Branch
) -> None:
    """Save the branch and ask who the supplier's load contact is (EM-010)."""
    if operation.branch_id != branch.id:  # another place has another contact
        changes = {"load_mode": "branch", "branch_id": branch.id, "contact_id": None}
        await records.update_operation(ctx.conn, By(ctx.person, ctx.now), operation, changes)
    contacts = await catalog_api.supplier_contacts(ctx.conn, ctx.areas, branch.party_id)
    supplier = None
    if contacts:  # only a supplier has any here
        supplier = await catalog_api.get_supplier(ctx.conn, ctx.areas, branch.party_id)
    if supplier is None:
        await offer_notice(ctx, seams, operation.id)
        return
    buttons = (
        *(
            button("contact", contact.name, f"{operation.id}_{contact.id}")
            # shortcut: no "Ver más"; a supplier has far fewer load contacts than a list holds.
            for contact in contacts[: _ROWS_MAX - 1]
        ),
        button("places", ctx.texts["EM-117"], f"{operation.id}_0"),
    )
    values = {"supplier": supplier.short_name}
    await ctx.reply("EM-010", record=operation.number, buttons=buttons, **values)


@screen("port")
async def _port(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Va al puerto": the supplier takes the goods there, so there is no contact to ask."""
    if (operation := await workable(ctx, arg)) is None:
        return
    changes = {"load_mode": "port", "branch_id": None, "contact_id": None}
    await records.update_operation(ctx.conn, By(ctx.person, ctx.now), operation, changes)
    await card(ctx, seams, operation.id)


@screen("contact")
async def _contact(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Keep the load contact, one of the supplier of the chosen branch."""
    operation_id, _, contact_id = arg.partition("_")
    if (operation := await workable(ctx, operation_id)) is None:
        return
    branch = None
    if operation.branch_id is not None:
        branch = await catalog_api.get_branch(ctx.conn, ctx.areas, operation.branch_id)
    contacts = (
        [] if branch is None else await catalog_api.supplier_contacts(ctx.conn, ctx.areas, branch.party_id)
    )
    for contact in contacts:
        if str(contact.id) == contact_id:
            changes = {"contact_id": contact.id}
            await records.update_operation(ctx.conn, By(ctx.person, ctx.now), operation, changes)
    await offer_notice(ctx, seams, operation.id)
