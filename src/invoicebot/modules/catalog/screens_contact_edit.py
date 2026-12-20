"""Editing and removing one of a supplier's contacts (R-C9).

Editing runs the add flow again with the contact's id in the draft.
"""

from __future__ import annotations

from typing import Final

from invoicebot.channels.base import InboundMessage
from invoicebot.modules.catalog import parties, row_edit, texts_es
from invoicebot.modules.catalog.choices import stamped
from invoicebot.modules.catalog.handler import CatalogContext, screen, step
from invoicebot.modules.catalog.screens_contacts import ask, contact_line, show_contacts
from invoicebot.modules.catalog.screens_suppliers import contact_title

_CONTACTS: Final[row_edit.RowKind[parties.Contact]] = row_edit.RowKind(
    sublist="contacts",
    pick_list="conlist",
    one="conone",
    edit="conedit",
    remove="condel",
    confirmed="conyes",
    confirm_step="con_confirm",
    pick_text="CA-211",
    confirm_text="CA-213",
    removed_text="CA-214",
    rows=parties.contacts,
    title=lambda _, contact: contact_title(contact),
    line=lambda _, contact: contact_line(contact),
    hide=parties.hide_contact,
    show_sublist=show_contacts,
)


@screen(_CONTACTS.pick_list, "view_suppliers")
async def _pick(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    await row_edit.pick(ctx, msg, _CONTACTS, arg)


@screen(_CONTACTS.one, "view_suppliers")
async def _one(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    await row_edit.show_one(ctx, msg, _CONTACTS, arg)


@screen(_CONTACTS.edit, "edit_supplier")
async def _edit(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    pressed = await row_edit.pressed_row(ctx, msg, _CONTACTS, arg)
    if pressed is not None:
        party, contact = pressed
        reach = texts_es.FORMATS["detail_separator"].join(
            part for part in (contact.email, contact.phone) if part
        )
        draft = stamped({"contact_id": contact.id, "current": reach or None})
        await ask(ctx, "con_name", "CA-131", party, draft)


@screen(_CONTACTS.remove, "hide")
async def _ask_to_remove(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    await row_edit.ask_to_remove(ctx, msg, _CONTACTS, arg)


@screen(_CONTACTS.confirmed, "hide")
async def _remove(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    await row_edit.remove(ctx, msg, _CONTACTS, arg)


@step(_CONTACTS.confirm_step, "hide")
async def _typed_on_confirm(ctx: CatalogContext, msg: InboundMessage, _text: str) -> None:
    await row_edit.typed_on_confirm(ctx, msg, _CONTACTS)
