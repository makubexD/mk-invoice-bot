""" "Factura o guía": our own invoice and dispatch guide, made by hand in SOL, on a sale (R-Q79).

For a sale without a shipment; one with a shipment files them in ``exports``. The file is kept,
not read or checked.
"""

from __future__ import annotations

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel import sale_folder
from invoicebot.kernel.drive_links import file_url
from invoicebot.kernel.files import MediaFile, MediaRefused, MediaUnavailable, agrees
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.sales import documents, records
from invoicebot.modules.sales.audit import By
from invoicebot.modules.sales.screens import Seams, button, screen, step
from invoicebot.modules.sales.screens_card import attachable, show_card, visible_quote

#: The focus step that takes the file.
ATTACH = "attach"
#: Each kind's label and the folder it goes to, the same as a shipment's (R-E9).
_KINDS = {"invoice": ("VE-181", sale_folder.DOCUMENTS), "guide": ("VE-182", sale_folder.LOADING)}
_EXTENSIONS = {"application/pdf": "pdf"} | sale_folder.XML_EXTENSIONS


async def _open_sale(ctx: ModuleContext, arg: str) -> records.Quote | None:
    """The sale that takes a file; for an older button its card is shown instead."""
    if (quote := await visible_quote(ctx, arg)) is None:
        return None
    if not await attachable(ctx, quote):
        await show_card(ctx, quote)
        return None
    return quote


@screen("attach")
async def _which(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """VE-183: the invoice or the guide."""
    if (quote := await _open_sale(ctx, arg)) is None:
        return
    rows: list[Button] = [
        button("attachkind", ctx.texts[label], f"{quote.id}_{kind}") for kind, (label, _) in _KINDS.items()
    ]
    rows.append(button("open", ctx.texts["VE-139"], quote.id))
    await ctx.close_focus()
    await ctx.reply("VE-183", record=quote.number, buttons=tuple(rows))


@screen("attachkind")
async def _kind(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    quote_id, _, kind = arg.partition("_")
    if kind not in _KINDS or (quote := await _open_sale(ctx, quote_id)) is None:
        return
    await ctx.set_focus(ATTACH, {"quote": quote.id, "kind": kind})
    await _ask(ctx, quote, kind)


async def _ask(ctx: ModuleContext, quote: records.Quote, kind: str) -> None:
    back = (button("open", ctx.texts["VE-139"], quote.id),)
    await ctx.reply("VE-184", record=quote.number, buttons=back, kind=ctx.texts[_KINDS[kind][0]])


@step(ATTACH)
async def _file(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    """The file belongs to the sale and kind the step was opened for."""
    state = ctx.focus.state if ctx.focus is not None else {}
    kind, quote_id = str(state.get("kind")), str(state.get("quote", ""))
    # Locked, so a shipment or a cancellation under way is waited for, and a later one waits.
    if quote_id.isdecimal():
        await records.get_quote(ctx.conn, int(quote_id), lock=True)
    quote = await visible_quote(ctx, quote_id)
    if quote is None or kind not in _KINDS or not await attachable(ctx, quote):
        await ctx.close_focus()
        if quote is not None:
            await ctx.reply("VE-188", record=quote.number)
            await show_card(ctx, quote)
        return
    if not msg.attachments and text:
        await _ask(ctx, quote, kind)
        return
    # A file the channel does not take at all arrives with neither attachment nor text.
    sent = msg.attachments[0] if msg.attachments else None
    if sent is None or sent.mime not in _EXTENSIONS or sent.size > sale_folder.MAX_BYTES:
        await ctx.reply("VE-185", record=quote.number)
        return
    try:
        async with seams.slots.hold():
            media = await seams.media.read(msg.channel, sent)
            file_id, name = await _save(ctx, seams, quote, kind, media)
    except MediaRefused:
        await ctx.reply("VE-185", record=quote.number)  # nothing is recorded; the step stays
        return
    except (MediaUnavailable, StorageUnavailable):
        await ctx.reply("VE-187", record=quote.number)
        return
    by = By(ctx.person, ctx.now)
    await documents.record(ctx.conn, by, quote.number, documents.Document(kind, file_id, name))
    await ctx.close_focus()
    back = (button("open", ctx.texts["VE-139"], quote.id),)
    await ctx.reply("VE-186", record=quote.number, buttons=back, name=name, link=file_url(file_id))


async def _save(
    ctx: ModuleContext, seams: Seams, quote: records.Quote, kind: str, media: MediaFile
) -> tuple[str, str]:
    """Put the file in Drive; its type is checked against its bytes, not taken from the one announced.

    Raises:
        MediaRefused: what was read is not a PDF or an XML, or is too large.
        StorageUnavailable: Drive cannot be used now.
    """
    ext = _EXTENSIONS.get(media.mime)
    # WhatsApp announces no size, so the bytes are measured too.
    if ext is None or len(media.data) > sale_folder.MAX_BYTES or not agrees(media.data, ext):
        raise MediaRefused("not a PDF or an XML of a size that is kept")
    label, subfolder = _KINDS[kind]
    customer = await catalog_api.get_customer(ctx.conn, ctx.areas, quote.customer_id)
    filing = sale_folder.Filing(
        number=quote.number,
        folder_id=quote.folder_id,
        customer="" if customer is None else customer.short_name,
        subfolder=subfolder,
        word=ctx.texts[label],
        ext=ext,
        mime=media.mime,
    )
    return await sale_folder.save(seams.folders, seams.operations_folder_id, filing, media.data)
