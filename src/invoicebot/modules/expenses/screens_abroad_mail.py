"""A receipt from abroad taken from a listed mail: the press that opens its draft (R-G80)."""

from __future__ import annotations

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.files import MediaFile, agrees
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.screens import today
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.expenses import drive, mail_receipt, reading
from invoicebot.modules.expenses.screens import Seams, button, screen
from invoicebot.modules.expenses.screens_proof import (
    advance,
    fields_of,
    mail_proof,
    new_draft,
)
from invoicebot.modules.expenses.texts_es import PIECES

#: The most ASCII digits of a listed mail's id in a button.
_ID_DIGITS = 17


async def _say(ctx: ModuleContext, text_id: str) -> None:
    """Answer with ``text_id`` and a way home; the mail stays on the list."""
    await ctx.reply(text_id, buttons=(button("home", ctx.texts[PIECES["back"]]),))


async def _read_all(
    ctx: ModuleContext, seams: Seams, files: tuple[MediaFile, ...]
) -> list[tuple[MediaFile, reading.ProofReading]]:
    """Read every PDF of the mail; a file the reader cannot read is left out."""
    done: list[tuple[MediaFile, reading.ProofReading]] = []
    if seams.reader is None:
        return done
    for file in files:
        if file.mime != drive.mime_of("pdf") or not agrees(file.data, "pdf"):
            continue
        text = (await seams.reader.read(file)).text
        done.append((file, reading.read_proof(text, today(ctx))))
    return done


@screen("abroadmail")
async def open_mail(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Read the mail's files after the tap and open GA-744 for the paid receipt, else say why not (R-G80)."""
    entry_id = int(arg) if arg.isascii() and arg.isdecimal() and len(arg) <= _ID_DIGITS else -1
    if seams.mail_door is None or seams.company_mail is None or "admin" not in ctx.areas:
        await _say(ctx, "GA-761")
        return
    ref = await seams.mail_door.pending(ctx.conn, entry_id)
    if ref is None or not ref.verified:
        await _say(ctx, "GA-761")
        return
    async with seams.slots.hold():
        try:
            files = await seams.company_mail.attachments(ref.message_id)
        except StorageUnavailable:
            await _say(ctx, "GA-759")
            return
        picked = mail_receipt.choose(await _read_all(ctx, seams, files))
    if picked.kind == mail_receipt.UNPAID:
        await _say(ctx, "GA-760")
        return
    if picked.file is None or picked.found is None:
        await _say(ctx, "GA-759")
        return
    draft = {
        **new_draft("new"),
        "proof": mail_proof(entry_id, ref.message_id, picked.file, ref.sender),
        **fields_of(picked.found),
    }
    await advance(ctx, seams, draft)
