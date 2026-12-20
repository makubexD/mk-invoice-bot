""" "Archivos": what an operation has filed, and a file step for one kind (R-E10)."""

from __future__ import annotations

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.drive_links import file_url
from invoicebot.kernel.files import FileText, MediaFile, MediaRefused, MediaUnavailable, agrees, kind_of
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.sale_folder import MAX_BYTES, XML_EXTENSIONS
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.exports import checks, drive, invoice, records, rights
from invoicebot.modules.exports.audit import By
from invoicebot.modules.exports.screens import (
    FILED,
    Seams,
    Upload,
    back_button,
    button,
    screen,
    step,
)
from invoicebot.modules.exports.screens_home import home
from invoicebot.modules.exports.screens_issue import waits
from invoicebot.modules.exports.screens_place import workable
from invoicebot.modules.sales import api as sales_api

#: The focus step that takes a file.
FILE_STEP = "file"
#: The kinds of file by hand and their labels, in the order "Subir" lists them.
KINDS = {
    "booking": "EM-161",
    "guide": "EM-162",
    "ticket": "EM-163",
    "invoice": "EM-164",
    "credit_note": "EM-165",
    "bl_draft": "EM-166",
    "bl_final": "EM-167",
    "dam": "EM-168",
    "other": "EM-169",
}
#: A photo or a PDF; anything else is refused before it is read.
_EXTENSIONS = {"application/pdf": "pdf", "image/jpeg": "jpg", "image/png": "png"}
#: An invoice may also be its XML (R-E24).
_INVOICE_EXTENSIONS = _EXTENSIONS | XML_EXTENSIONS
#: Files of one "Archivos" message, so it stays under P1's 1024 characters.
_LISTED = 6
#: Filed without being compared, so never read (E-D410).
_UNREAD = ("dam",)


async def show_files(ctx: ModuleContext, operation: records.Operation, newer: int = 0) -> None:
    """The filed documents with their links, "Subir", "Más" when older ones follow, and "Volver".

    ``newer`` is how many of the newest files earlier messages showed.
    """
    every = await records.files_of(ctx.conn, operation.id)
    older = max(len(every) - newer, 0)
    filed = every[max(older - _LISTED, 0) : older]
    more: tuple[Button, ...] = ()
    if older > _LISTED:
        more = (button("files", ctx.texts["EM-109"], f"{operation.id}_{newer + _LISTED}"),)
    buttons: tuple[Button, ...] = (
        button("upload", ctx.texts["EM-118"], operation.id),
        *more,
        button("open", ctx.texts["EM-117"], operation.id),
    )
    if not filed:
        await ctx.reply("EM-038", record=operation.number, buttons=buttons)
        return
    lines = "\n".join(f"{file.name}\n{file_url(file.file_id)}" for file in filed)
    await ctx.reply("EM-037", record=operation.number, buttons=buttons, files=lines)


@screen("files")
async def _files(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    operation_id, _, newer = arg.partition("_")
    operation = None
    if operation_id.isdecimal() and rights.allowed(ctx.areas, "work"):
        operation = await records.get_operation(ctx.conn, int(operation_id))
    if operation is None or operation.state == "cancelled":
        await home(ctx)
        return
    await show_files(ctx, operation, int(newer) if newer.isdecimal() else 0)


async def fileable(ctx: ModuleContext, arg: str) -> records.Operation | None:
    """The operation that takes a file: one that is workable, or closed (R-E30)."""
    if arg.isdecimal() and rights.allowed(ctx.areas, "work"):
        operation = await records.get_operation(ctx.conn, int(arg), lock=True)
        if operation is not None and operation.state == "closed":
            return operation
    return await workable(ctx, arg)


@screen("upload")
async def _upload(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Which kind of file."""
    if (operation := await fileable(ctx, arg)) is None:
        return
    rows = tuple(button("kind", ctx.texts[label], f"{operation.id}_{kind}") for kind, label in KINDS.items())
    back = button("files", ctx.texts["EM-117"], operation.id)
    await ctx.reply("EM-118", record=operation.number, buttons=(*rows, back))


@screen("kind")
async def _kind(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    operation_id, _, kind = arg.partition("_")
    if kind not in KINDS or (operation := await fileable(ctx, operation_id)) is None:
        return
    await ask_file(ctx, operation, kind)


async def ask_file(ctx: ModuleContext, operation: records.Operation, kind: str) -> None:
    """Open the file step for ``kind`` of this operation (R-E10); not while an attempt of it waits (R-E46)."""
    if await waits(ctx, operation, (kind,)):
        return
    await ctx.set_focus(FILE_STEP, {"operation": operation.id, "kind": kind})
    await _ask(ctx, operation, kind)


async def _ask(ctx: ModuleContext, operation: records.Operation, kind: str) -> None:
    await ctx.reply(
        "EM-017",
        record=operation.number,
        buttons=(back_button(ctx.texts, operation.id),),
        kind=ctx.texts[KINDS[kind]],
    )


@step(FILE_STEP)
async def _file(ctx: ModuleContext, seams: Seams, msg: InboundMessage, _text: str) -> None:
    """The file belongs to the operation and kind the step was opened for."""
    state = ctx.focus.state if ctx.focus is not None else {}
    kind = str(state.get("kind"))
    operation = await fileable(ctx, str(state.get("operation", "")))
    if operation is None or kind not in KINDS:
        await ctx.close_focus()
        return
    if not msg.attachments:
        await _ask(ctx, operation, kind)
        return
    sent = msg.attachments[0]
    if sent.mime not in _extensions(kind) or sent.size > MAX_BYTES:
        await ctx.reply(
            "EM-064",
            record=operation.number,
            buttons=(back_button(ctx.texts, operation.id),),
        )
        return
    try:
        async with seams.slots.hold():
            media = await seams.media.read(msg.channel, sent)
            await take(ctx, seams, operation, kind, media, msg.external_id)
    except (MediaUnavailable, MediaRefused, StorageUnavailable):
        await ctx.reply(
            "EM-064",
            record=operation.number,
            buttons=(back_button(ctx.texts, operation.id),),
        )  # nothing is recorded; the step stays


async def take(
    ctx: ModuleContext,
    seams: Seams,
    operation: records.Operation,
    kind: str,
    media: MediaFile,
    source: str,
) -> None:
    """Save ``media`` as ``kind``, record it and answer as that kind does (R-E10); EM-098 and nothing
    saved while an attempt of that kind waits (R-E46).

    Raises:
        MediaRefused: what was read is not a type this kind takes; nothing is recorded.
        StorageUnavailable: Drive cannot be used now; nothing is recorded.
    """
    if await waits(ctx, operation, (kind,)):  # R-E46: the mail's "Usar" and a step opened before the tap
        return
    follow = None if operation.state == "closed" else FILED.get(kind)
    read = FileText("")
    if follow is not None and kind not in _UNREAD:
        read = await _read(seams, media)
    file_id, name = await _save(ctx, seams, operation, kind, media, _number(kind, read))
    new = records.NewFile(kind, file_id, name, source_message_id=source)
    added = await records.add_file(ctx.conn, By(ctx.person, ctx.now), operation, new)
    at_step = (  # the step opened for this very filing, not another one a mail's "Usar" met
        ctx.focus is not None
        and ctx.focus.step == FILE_STEP
        and ctx.focus.state.get("operation") == operation.id
        and ctx.focus.state.get("kind") == kind
    )
    await ctx.close_focus()
    if follow is None:
        await show_files(ctx, operation)
        if at_step:  # an album's next file belongs here too; it is not capture's (R-E10)
            await ctx.set_focus(FILE_STEP, {"operation": operation.id, "kind": kind})
        return
    await follow(ctx, seams, operation, Upload(added, read))


def _extensions(kind: str) -> dict[str, str]:
    return _INVOICE_EXTENSIONS if kind == "invoice" else _EXTENSIONS


async def _read(seams: Seams, media: MediaFile) -> FileText:
    """What the file says; empty when it cannot be read, since the file is filed all the same (R-E16)."""
    if seams.reader is None:
        return FileText("")
    try:
        return await seams.reader.read(media)
    except (MediaUnavailable, MediaRefused):
        return FileText("")


def _number(kind: str, read: FileText) -> str | None:
    """The document number ``read`` states, for the kinds whose file name carries it (R-E9)."""
    if kind in ("invoice", "credit_note"):
        return invoice.number_read(read)
    return checks.guide_number(read.text) if kind == "guide" else None


async def _save(
    ctx: ModuleContext,
    seams: Seams,
    operation: records.Operation,
    kind: str,
    media: MediaFile,
    document: str | None,
) -> tuple[str, str]:
    """Put the file in Drive; its type is the one that was read, not the one announced.

    Raises:
        MediaRefused: what was read is not a type this kind takes.
        StorageUnavailable: Drive cannot be used now.
    """
    if (ext := _extensions(kind).get(media.mime)) is None or len(media.data) > MAX_BYTES:
        raise MediaRefused("not a type or size this kind of file takes")
    # The declared type is the sender's word; the bytes are the proof (an XML by its first tag).
    if (ext == "xml" and not agrees(media.data, ext)) or (ext != "xml" and kind_of(media.data) != ext):
        raise MediaRefused("the bytes are not the declared type")
    sale = await sales_api.sale(ctx.conn, operation.quote_id)
    if sale is None:
        raise RuntimeError("an operation without its quotation")
    customer = await catalog_api.get_customer(ctx.conn, ctx.areas, operation.customer_id)
    filing = drive.Filing(
        sale=sale,
        customer="" if customer is None else customer.short_name,
        kind=kind,
        word=ctx.texts[KINDS[kind]],
        ext=ext,
        mime=media.mime,
        document=document,
    )
    return await drive.save(seams.folders, seams.operations_folder_id, filing, media.data)
