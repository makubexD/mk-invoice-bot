"""Editing and removing one of a supplier's contacts (R-C9).

Editing runs the add flow again with the contact's id in the draft; removing asks first. Every
id names the supplier and the contact, so an older button still means the same row.
"""

from __future__ import annotations

from typing import Final

from invoicebot.channels.base import InboundMessage
from invoicebot.modules.catalog import ids, parties, texts_es
from invoicebot.modules.catalog.handler import CatalogContext, focus_state, screen, step
from invoicebot.modules.catalog.rights import allowed
from invoicebot.modules.catalog.screens_contacts import contact_line, pressed_supplier, show_contacts
from invoicebot.modules.catalog.screens_suppliers import ask, contact_title, supplier_of
from invoicebot.modules.catalog.view import back, button, show

#: With "Más" and "Volver" a page of contacts fills the list's 10 rows (R-C22).
_PAGE_ROWS: Final = 8
_CONFIRM: Final = "con_confirm"


async def _pressed_contact(
    ctx: CatalogContext, msg: InboundMessage, arg: str
) -> tuple[parties.Party, parties.Contact] | None:
    """Return the supplier and contact of ``<party>_<contact>``; else show what is left and return None."""
    party_id, _, number = arg.partition("_")
    party = await pressed_supplier(ctx, msg, party_id)
    if party is None:
        return None
    contacts = await parties.contacts(ctx.conn, party.id)
    contact = next((contact for contact in contacts if str(contact.id) == number), None)
    if contact is None:
        # Removed since the button was sent.
        await show_contacts(ctx, party)
        return None
    return party, contact


@screen("conlist", "view_suppliers")
async def _pick(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    """Show a page of contacts to choose from: ``<party>``, or ``p<page>_<party>``."""
    first, _, party_id = arg.rpartition("_")
    party = await pressed_supplier(ctx, msg, party_id)
    if party is None:
        return
    contacts = await parties.contacts(ctx.conn, party.id)
    if not contacts:
        await show_contacts(ctx, party)
        return
    page = int(first[1:]) if first[1:].isdecimal() else 0
    if page * _PAGE_ROWS >= len(contacts):
        page = 0
    rows = [
        button(ids.button_id("conone", str(party.id), contact.id), contact_title(contact))
        for contact in contacts[page * _PAGE_ROWS : (page + 1) * _PAGE_ROWS]
    ]
    if len(contacts) > _PAGE_ROWS:
        # "Más" goes round, back to the first page after the last.
        rows.append(button(ids.button_id("conlist", f"p{page + 1}", party.id), texts_es.MORE))
    rows.append(back(ids.button_id("contacts", record=party.id)))
    # Typing here goes back to the card, as on the sub-list.
    await ctx.set_focus("sup_card", focus_state("supplier", record=party.id))
    await show(ctx, "CA-211", rows, record=party.short_name)


@screen("conone", "view_suppliers")
async def _one(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    pressed = await _pressed_contact(ctx, msg, arg)
    if pressed is None:
        return
    party, contact = pressed
    rows = []
    if allowed(ctx.areas, "edit_supplier"):
        rows.append(button(ids.button_id("conedit", str(party.id), contact.id), texts_es.CARD_EDIT))
    if allowed(ctx.areas, "hide"):
        rows.append(button(ids.button_id("condel", str(party.id), contact.id), texts_es.REMOVE))
    rows.append(back(ids.button_id("conlist", record=party.id)))
    await ctx.set_focus("sup_card", focus_state("supplier", record=party.id))
    await show(ctx, "CA-212", rows, record=party.short_name, line=contact_line(contact))


@screen("conedit", "edit_supplier")
async def _edit(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    pressed = await _pressed_contact(ctx, msg, arg)
    if pressed is None:
        return
    party, contact = pressed
    await ask(ctx, "con_name", "CA-131", party, {"contact_id": contact.id})


@screen("condel", "hide")
async def _ask_to_remove(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    pressed = await _pressed_contact(ctx, msg, arg)
    if pressed is not None:
        await _confirm(ctx, *pressed)


async def _confirm(ctx: CatalogContext, party: parties.Party, contact: parties.Contact) -> None:
    await ctx.set_focus(_CONFIRM, focus_state("supplier", record=party.id, draft={"contact_id": contact.id}))
    rows = [
        button(ids.button_id("conyes", str(party.id), contact.id), texts_es.REMOVE),
        button(ids.button_id("contacts", record=party.id), texts_es.CANCEL),
    ]
    await show(ctx, "CA-213", rows, record=party.short_name, name=contact.name)


@screen("conyes", "hide")
async def _remove(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    pressed = await _pressed_contact(ctx, msg, arg)
    if pressed is None:
        return
    party, contact = pressed
    focus = ctx.focus
    asked = None if focus is None or focus.step != _CONFIRM else focus.state["draft"]["contact_id"]
    if asked != contact.id:
        # An old "Quitar" removes nothing: only the question on screen does.
        await _confirm(ctx, party, contact)
        return
    await parties.hide_contact(ctx.conn, party.id, contact.id, actor=ctx.person, now=ctx.now)
    await show(ctx, "CA-214", record=party.short_name, name=contact.name)
    await show_contacts(ctx, party)


@step(_CONFIRM, "hide")
async def _typed_on_confirm(ctx: CatalogContext, msg: InboundMessage, _text: str) -> None:
    focus = ctx.focus
    if focus is None:
        return
    party = await supplier_of(ctx, focus.state["record"])
    if party is None:
        await ctx.open("suppliers", msg)
        return
    await _ask_to_remove(ctx, msg, f"{party.id}_{focus.state['draft']['contact_id']}")
