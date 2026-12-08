"""The load notice to copy for the supplier's contact (R-E12)."""

from __future__ import annotations

from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.exports import records
from invoicebot.modules.exports.screens import Seams, button
from invoicebot.modules.exports.screens_card import card


async def offer_notice(ctx: ModuleContext, seams: Seams, operation_id: int) -> None:
    """EM-018 while the notice is due; else the card.

    Due once the date, the hour, a branch and its contact are known and nobody answered it; never
    for "Va al puerto", which has neither branch nor contact.
    """
    operation = await records.get_operation(ctx.conn, operation_id)
    if operation is None or (values := await _values(ctx, operation)) is None:
        await card(ctx, seams, operation_id)
        return
    buttons = (
        button("told", ctx.texts["EM-121"], operation.id),
        button("untold", ctx.texts["EM-122"], operation.id),
    )
    await ctx.reply("EM-018", record=operation.number, buttons=buttons, **values)


async def _values(ctx: ModuleContext, operation: records.Operation) -> dict[str, object] | None:
    """What EM-018 says, or None while the notice is not due."""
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
        date=f"{day:%d/%m/%Y}",
        time=f"{hour:%H:%M}",
        place=branch.address,
        type=operation.container_type or "—",
        booking=operation.booking or "—",
    )
    name = "" if supplier is None else supplier.short_name
    return {"contact": contact.name, "supplier": name, "text": text}
