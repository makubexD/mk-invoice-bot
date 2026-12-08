""" "Enviar": the text and files for the forwarder, and "Ya los envié" (R-E26)."""

from __future__ import annotations

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.drive_links import file_url
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.exports import documents, packing_file, records
from invoicebot.modules.exports.audit import By
from invoicebot.modules.exports.screens import Seams, button, screen
from invoicebot.modules.exports.screens_card import card
from invoicebot.modules.exports.screens_place import workable
from invoicebot.modules.sales import api as sales_api

# shortcut: the newest ones, so the message stays short; every file is under "Archivos".
_LINKED = 4


async def _ready(ctx: ModuleContext, seams: Seams, arg: str) -> records.Operation | None:
    """The operation whose list and invoice are done and not yet sent; else its card, and None."""
    if (operation := await workable(ctx, arg)) is None:
        return None
    noted = await documents.get(ctx.conn, operation.id)
    if noted.packing_list_at is None or noted.invoice_ok_at is None or noted.sent_at is not None:
        await card(ctx, seams, operation.id)
        return None
    return operation


def invoice_number(filed: list[records.File]) -> str:
    """The newest invoice's number among ``filed``; empty when none was noted."""
    return next((f.doc for f in reversed(filed) if f.kind == "invoice" and f.doc is not None), "")


@screen("send")
async def _send(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """EM-053: what to send by hand."""
    if (operation := await _ready(ctx, seams, arg)) is None:
        return
    filed = await records.files_of(ctx.conn, operation.id)
    packing = [f for f in filed if f.kind == packing_file.KIND][-1:]
    issued = [f for f in filed if f.kind in ("invoice", "credit_note") and f.doc is not None]
    text = ctx.texts["EM-203"].format(doc=invoice_number(filed))
    links = "\n".join(f"{f.name}\n{file_url(f.file_id)}" for f in (*packing, *issued[-_LINKED:]))
    buttons = (
        button("sent", ctx.texts["EM-137"], operation.id),
        button("open", ctx.texts["EM-117"], operation.id),
    )
    await ctx.reply("EM-053", record=operation.number, buttons=buttons, text=text, files=links)


@screen("sent")
async def _sent(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Ya los envié": marked, and the quotation takes no more versions (R-E20)."""
    if (operation := await _ready(ctx, seams, arg)) is None:
        return
    if await sales_api.sending(ctx.conn, operation.quote_id):  # locks the quotation till commit
        sale = await sales_api.sale(ctx.conn, operation.quote_id)
        version = "" if sale is None else sale.current_version
        await ctx.reply("EM-039", record=operation.number, version=version)
        return
    changes = {"sent_at": ctx.now, "sent_by": ctx.person}
    await documents.save(ctx.conn, By(ctx.person, ctx.now), operation, changes)
    await sales_api.close_versions(ctx.conn, sales_api.By(ctx.person, ctx.now), operation.quote_id)
    await card(ctx, seams, operation.id)
