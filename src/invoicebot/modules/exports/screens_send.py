""" "Enviar": by hand with the text to copy (R-E26), or as a reply to everyone from here (R-E32)."""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel import store
from invoicebot.kernel.drive_links import file_url
from invoicebot.kernel.files import MediaFile, kind_of
from invoicebot.kernel.mail import MailDraft
from invoicebot.kernel.mail_send import MailSender
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.sale_folder import MAX_BYTES
from invoicebot.kernel.shown import ADDRESS_WHOLE, address, file_name
from invoicebot.kernel.storage import StorageRefused, StorageUnavailable
from invoicebot.modules.exports import documents, ids, letters, mail_out, records, rights
from invoicebot.modules.exports.audit import By
from invoicebot.modules.exports.screens import Seams, back_button, button, mark, screen, step
from invoicebot.modules.exports.screens_card import card, may_change_versions
from invoicebot.modules.exports.screens_home import home
from invoicebot.modules.exports.screens_place import workable
from invoicebot.modules.sales import api as sales_api

#: The focus steps of a reply: shown and waiting for "Enviar", or waiting for another text.
_SHOWN, _EDIT = "mail_shown", "mail_text"
#: A stranger's file name is shown cut to this, with its links broken (R-I5).
_NAME_SHOWN = 60
#: What "Editar texto" takes, and what one message holds (R-E32, P1).
_TEXT_MAX = 600
_SCREEN_MAX = 1024
_MIMES = {"pdf": "application/pdf", "jpg": "image/jpeg", "png": "image/png", "xml": "application/xml"}


async def _ready(ctx: ModuleContext, seams: Seams, arg: str) -> records.Operation | None:
    """The operation whose list and invoice are done and not yet sent; else its card, and None."""
    if (operation := await workable(ctx, arg)) is None:
        return None
    noted = await documents.get(ctx.conn, operation.id)
    if noted.packing_list_at is None or noted.invoice_ok_at is None or not noted.unsent:
        await card(ctx, seams, operation.id)
        return None
    return operation


def _to_send(noted: documents.Documents) -> str:
    """Of the list and the invoice the person was told to send."""
    return mark(f"{noted.packing_list_at} {noted.invoice_ok_at}")


def sent_button(ctx: ModuleContext, operation_id: int, noted: documents.Documents) -> Button:
    """ "Ya los envié" for the documents as they are now."""
    return button("sent", ctx.texts["EM-137"], f"{operation_id}_{_to_send(noted)}")


async def send_button(ctx: ModuleContext, operation: records.Operation, kind: str) -> tuple[Button, ...]:
    """ "Enviar" for the mail ``kind``; none without a booking thread or while it is not due."""
    if await records.booking_thread(ctx.conn, operation.id) is None:
        return ()
    if await letters.letter(ctx.conn, ctx.texts, ctx.areas, operation, kind, ctx.settings) is None:
        return ()
    return (button("msend", ctx.texts["EM-145"], f"{operation.id}_{kind}"),)


def _links(files: tuple[letters.Attached, ...]) -> str:
    return "\n".join(f"{f.name}\n{file_url(f.file_id)}" for f in files)


async def offer_confirmation(ctx: ModuleContext, operation: records.Operation) -> None:
    """The loading confirmation for the forwarder (EM-207), where its booking thread is known."""
    if not (send := await send_button(ctx, operation, "load")):
        return
    letter = await letters.letter(ctx.conn, ctx.texts, ctx.areas, operation, "load", ctx.settings)
    if letter is None:
        return
    buttons = (*send, button("open", ctx.texts["EM-117"], operation.id))
    values = {"text": letter.text, "files": _links(letter.files)}
    await ctx.reply("EM-053", record=operation.number, buttons=buttons, **values)


@screen("send")
async def _send(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """EM-053: what to send by hand."""
    if (operation := await _ready(ctx, seams, arg)) is None:
        return
    filed = await records.files_of(ctx.conn, operation.id)
    text = ctx.texts["EM-203"].format(doc=letters.invoice_number(filed))
    links = _links(letters.outgoing(filed))
    buttons = (
        *await send_button(ctx, operation, "documents"),
        sent_button(ctx, operation.id, await documents.get(ctx.conn, operation.id)),
        button("open", ctx.texts["EM-117"], operation.id),
    )
    await ctx.reply("EM-053", record=operation.number, buttons=buttons, text=text, files=links)


@screen("sent")
async def _sent(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Ya los envié": marked, and the quotation takes no more versions (R-E20)."""
    operation_id, _, shown = arg.partition("_")
    if (operation := await _ready(ctx, seams, operation_id)) is None:
        return
    if shown != _to_send(await documents.get(ctx.conn, operation.id)):  # redone since
        await card(ctx, seams, operation.id)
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


@dataclass(frozen=True, slots=True)
class _Ready:
    """A reply as it would leave now."""

    operation: records.Operation
    kind: str
    letter: letters.Letter
    thread_id: str
    addressed: mail_out.Addressed


async def _may_send(ctx: ModuleContext, operation: records.Operation, kind: str) -> bool:
    """The same right as the screen that offers the mail: the buttons' arguments are not trusted."""
    if kind == "bl_ok":
        return rights.allowed(ctx.areas, "approve")
    if kind != "version":
        return True
    sale = await sales_api.sale(ctx.conn, operation.quote_id)
    if sale is None:
        return False
    return await may_change_versions(ctx, sale)


async def _addressed_now(
    ctx: ModuleContext, seams: Seams, operation_id: str
) -> tuple[str, mail_out.Addressed | None] | None:
    """The booking thread and who a reply on it goes to now (None: unreadable); None without a thread.

    The mailbox is slow, so it is read before :func:`workable` locks the operation.
    """
    if seams.mail is None or not operation_id.isdecimal() or not rights.allowed(ctx.areas, "work"):
        return None
    thread_id = await records.booking_thread(ctx.conn, int(operation_id))
    if thread_id is None:
        return None
    try:
        addressed = await mail_out.addressed(
            seams.mail,
            thread_id,
            seams.company_address,
            await store.people_emails(ctx.conn),
            seams.settings.current.forwarders,
        )
    except StorageUnavailable:
        addressed = None
    return thread_id, addressed


async def _reply_now(ctx: ModuleContext, seams: Seams, arg: str) -> _Ready | None:
    """The reply ``<operation>_<kind>`` names; else answered, and None."""
    operation_id, _, kind = arg.partition("_")
    if kind not in letters.KINDS:
        return None
    read = await _addressed_now(ctx, seams, operation_id)
    if (operation := await workable(ctx, operation_id)) is None:
        return None
    if not await _may_send(ctx, operation, kind):
        await home(ctx)
        return None
    letter = await letters.letter(ctx.conn, ctx.texts, ctx.areas, operation, kind, ctx.settings)
    thread_id = await records.booking_thread(ctx.conn, operation.id)
    if letter is None or thread_id is None or seams.mail is None:
        await card(ctx, seams, operation.id)
        return None
    # A thread linked since the read has other people: as unreadable, and the next press reads it.
    addressed = None if read is None or read[0] != thread_id else read[1]
    if addressed is None:
        await ctx.reply("EM-079", record=operation.number)
        return None
    return _Ready(operation, kind, letter, thread_id, addressed)


def _shown_state(ready: _Ready, arg: str, text: str) -> dict[str, object]:
    files = [f.file_id for f in ready.letter.files]
    return {"arg": arg, "to": list(ready.addressed.to), "files": files, "text": text}


async def _show(ctx: ModuleContext, ready: _Ready, arg: str, text: str) -> None:
    """EM-077: every address, the new ones marked, the text and the files, before "Enviar"."""
    await ctx.set_focus(_SHOWN, _shown_state(ready, arg, text))
    new = ready.addressed.new
    # Shown so that no client links or formats it, and whole: this is where the mail goes.
    recipients = "\n".join(
        f"⚠ {address(a, ADDRESS_WHOLE)}" if a in new else address(a, ADDRESS_WHOLE)
        for a in ready.addressed.to
    )
    files = "\n".join(file_name(f.name, _NAME_SHOWN) for f in ready.letter.files)
    buttons = (
        button("mgo", ctx.texts["EM-145"], arg),
        button("medit", ctx.texts["EM-146"], arg),
        button("open", ctx.texts["EM-117"], ready.operation.id),
    )
    number = ready.operation.number
    text = await mail_out.signed(ctx.conn, ctx.texts, ctx.person, text)
    whole = ctx.texts["EM-077"].format(recipients=recipients, text=text, files=files)
    if len(whole) > _SCREEN_MAX:
        await ctx.reply("EM-086", record=number, text=text)
        text = "↑"
        if len(ctx.texts["EM-077"].format(recipients=recipients, text=text, files=files)) > _SCREEN_MAX:
            await ctx.reply("EM-086", record=number, text=recipients)
            recipients = "↑"
    if not ready.addressed.verified:
        await ctx.reply("EM-081")
    await ctx.reply("EM-077", record=number, buttons=buttons, recipients=recipients, text=text, files=files)


def _state(ctx: ModuleContext, step_name: str, arg: str) -> dict[str, object] | None:
    focus = ctx.focus
    if focus is None or focus.step != step_name or focus.state.get("arg") != arg:
        return None
    return dict(focus.state)


@screen("msend")
async def _open_reply(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    if (ready := await _reply_now(ctx, seams, arg)) is not None:
        await _show(ctx, ready, arg, ready.letter.text)


@screen("medit")
async def _edit_reply(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    if (ready := await _reply_now(ctx, seams, arg)) is not None:
        await ctx.set_focus(_EDIT, {"arg": arg})
        await ctx.reply(
            "EM-080",
            record=ready.operation.number,
            buttons=(back_button(ctx.texts, ready.operation.id),),
        )


@step(_EDIT)
async def _new_text(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    arg = str(ctx.focus.state.get("arg", "")) if ctx.focus is not None else ""
    if (ready := await _reply_now(ctx, seams, arg)) is None:
        await ctx.close_focus()
        return
    # ``text`` has the lines joined by spaces (E-D273).
    body = "\n".join(msg.text_lines).strip() or text
    if not 0 < len(body) <= _TEXT_MAX:
        await ctx.reply(
            "EM-066",
            record=ready.operation.number,
            buttons=(back_button(ctx.texts, ready.operation.id),),
            hint=ctx.texts["EM-080"],
        )
        return
    await _show(ctx, ready, arg, body)


@screen("mgo")
async def _leave(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Enviar": only what the screen showed; anything changed since shows it again."""
    state = _state(ctx, _SHOWN, arg)
    if (ready := await _reply_now(ctx, seams, arg)) is None:
        return
    text = ready.letter.text if state is None else str(state["text"])
    if state != _shown_state(ready, arg, text):
        await _show(ctx, ready, arg, text)
        return
    sender = None if seams.mail_sender is None else seams.mail_sender.held
    operation = ready.operation
    if sender is None:
        await ctx.reply("EM-079", record=operation.number)
        return
    if ready.letter.documents and await sales_api.sending(ctx.conn, operation.quote_id):
        sale = await sales_api.sale(ctx.conn, operation.quote_id)
        version = "" if sale is None else sale.current_version
        await ctx.reply("EM-039", record=operation.number, version=version)
        return
    await ctx.close_focus()
    body = await mail_out.signed(ctx.conn, ctx.texts, ctx.person, text)
    ctx.after_commit(partial(_send_mail, seams=seams, sender=sender, ready=ready, by=(ctx.person, body)))


async def _send_mail(
    task: TaskContext, seams: Seams, sender: MailSender, ready: _Ready, by: tuple[str, str]
) -> None:
    """Fetch the files and give the mail to the kernel, with nobody in copy beyond what was shown."""
    person, text = by
    operation = ready.operation
    try:
        files = tuple([await _attachment(seams, f) for f in ready.letter.files])
    except (StorageUnavailable, StorageRefused):
        async with task.transaction() as conn:
            await task.notify(conn, person, "EM-079", record=operation.number)
        return
    draft = MailDraft(ready.addressed.to, text, files=files, thread_id=ready.thread_id)
    # Every mail carrying the documents shares one record, so two of them never leave at once.
    kind = "documents" if ready.letter.documents else ready.kind
    record = mail_out.record_of(operation.id, kind, ready.letter.documents)
    await sender.send(task, ids.NAME, record, draft, person)


async def _attachment(seams: Seams, filed: letters.Attached) -> MediaFile:
    data = await seams.folders.read_file(filed.file_id, MAX_BYTES)
    # Only an XML has no signature to read; a PDF or photo is told by its bytes, never by its name.
    ext = kind_of(data) or ("xml" if filed.name.lower().endswith(".xml") else "")
    if len(data) > MAX_BYTES or ext not in _MIMES:
        raise StorageRefused("not a file that can be attached")
    return MediaFile(data, _MIMES[ext], filed.name)
