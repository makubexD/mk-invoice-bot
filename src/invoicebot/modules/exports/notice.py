"""The load notice for the supplier's contact: to copy (R-E12), or sent by mail (R-E33)."""

from __future__ import annotations

from dataclasses import dataclass

from invoicebot.channels.base import Button
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.report_format import shown_date
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.exports import records
from invoicebot.modules.exports.screens import Seams, button, mark
from invoicebot.modules.exports.screens_card import card


@dataclass(frozen=True, slots=True)
class Notice:
    """The notice that is due: who it is for, what it says and the address on the card, if any."""

    contact: str
    supplier: str
    text: str
    email: str | None

    @property
    def mark(self) -> str:
        """Of the address and text, so a button answers only the notice that was shown."""
        return mark(f"{self.email}\n{self.text}")


async def offer_notice(ctx: ModuleContext, seams: Seams, operation_id: int) -> None:
    """EM-018 while the notice is due; else the card.

    Due once the date, the hour, a branch and its contact are known and nobody answered it; never
    for "Va al puerto", which has neither branch nor contact.
    """
    operation = await records.get_operation(ctx.conn, operation_id)
    if operation is None or (notice := await due_notice(ctx, operation)) is None:
        await card(ctx, seams, operation_id)
        return
    contact = notice.contact
    buttons: tuple[Button, ...] = (
        button("told", ctx.texts["EM-121"], f"{operation.id}_{notice.mark}"),
        button("untold", ctx.texts["EM-122"], f"{operation.id}_{notice.mark}"),
    )
    can_send = seams.mail_sender is not None and seams.mail_sender.held is not None
    if can_send and notice.email:
        contact = f"{contact} <{notice.email}>"
        buttons = (button("ntell", ctx.texts["EM-145"], f"{operation.id}_{notice.mark}"), *buttons)
    values = {"contact": contact, "supplier": notice.supplier, "text": notice.text}
    await ctx.reply("EM-018", record=operation.number, buttons=buttons, **values)


async def due_notice(ctx: ModuleContext, operation: records.Operation) -> Notice | None:
    """The notice, or None while it is not due."""
    day, hour, branch_id = operation.load_date, operation.load_time, operation.branch_id
    if operation.noticed_at is not None or day is None or hour is None or branch_id is None:
        return None
    branch = await catalog_api.get_branch(ctx.conn, ctx.areas, branch_id)
    if branch is None:
        return None
    contacts = await catalog_api.supplier_contacts(ctx.conn, ctx.areas, branch.party_id)
    contact = next((c for c in contacts if c.id == operation.contact_id), None)
    if contact is None:
        return None
    supplier = await catalog_api.get_supplier(ctx.conn, ctx.areas, branch.party_id)
    text = ctx.texts["EM-201"].format(
        contact=contact.name,
        date=shown_date(ctx.settings, day),
        time=f"{hour:%H:%M}",
        place=branch.address or branch.name,
        type=operation.container_type or "—",
        booking=operation.booking or "—",
    )
    name = "" if supplier is None else supplier.short_name
    return Notice(contact.name, name, text, contact.email)
