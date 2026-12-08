""" "Enviar" (R-Q33): claim the version, bring its file and PDF up to date and hand the mail over.

The claim is a stamp taken under the quotation's lock. The job runs after the commit, and what
became of the mail comes back to :mod:`~invoicebot.modules.sales.mail_events`.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, replace
from datetime import datetime
from functools import partial
from zoneinfo import ZoneInfo

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.files import MediaFile
from invoicebot.kernel.mail import ReadMail
from invoicebot.kernel.mail_send import is_sending
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.sales import (
    drafts,
    drive,
    ids,
    mail_draft,
    mail_records,
    proforma,
    records,
    screens_send,
)
from invoicebot.modules.sales.audit import By
from invoicebot.modules.sales.screens import Seams, button, files_of, screen

logger = logging.getLogger(__name__)

#: The send job's deadline, well inside :data:`mail_records.STALE`.
_JOB_SECONDS = 300
_PDF_MIME = "application/pdf"


@dataclass(frozen=True)
class _Claim:
    """One press of "Enviar": the version it claimed, for whom and by whom."""

    quote: records.Quote
    customer: catalog_api.Party
    by: By
    stamped: datetime

    @property
    def record(self) -> str:
        return mail_records.record_of(self.quote.id, self.quote.current_version)


@screen("send")
async def _send(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """Claim the send and leave it to run after the commit; a second press sends nothing."""
    if not arg.isdecimal() or (quote := await drafts.draft(ctx, int(arg))) is None:
        return
    await ctx.close_focus()
    if await screens_send.blocked(ctx, quote):
        return
    customer = await catalog_api.get_customer(ctx.conn, ctx.areas, quote.customer_id)
    if customer is None:
        return
    if not customer.emails:
        await ctx.reply("VE-039", customer=customer.short_name)
        return
    if (stamped := await mail_records.stamp(ctx.conn, quote.id)) is None:
        return
    claim = _Claim(quote, customer, By(ctx.person, ctx.now), stamped)
    ctx.after_commit(partial(_leave, seams=seams, msg=msg, claim=claim))


async def _leave(task: TaskContext, *, seams: Seams, msg: InboundMessage, claim: _Claim) -> None:
    try:
        async with asyncio.timeout(_JOB_SECONDS):
            await _prepare(task, seams, msg, claim)
    except proforma.ProformaUnreadable:
        await _give_up(task, msg, claim, "VE-093")
    except (StorageUnavailable, LookupError, ValueError, TimeoutError) as err:
        logger.warning("the quotation was not sent", extra={"error_type": type(err).__name__})
        await _give_up(task, msg, claim, "VE-041")


async def _give_up(task: TaskContext, msg: InboundMessage, claim: _Claim, text_id: str) -> None:
    """Free the version and say why, unless the kernel has the mail and goes on trying."""
    async with task.transaction() as conn:
        ctx = await task.message_context(conn, msg)
        await records.get_quote(conn, claim.quote.id, lock=True)
        if await is_sending(conn, ids.NAME, claim.record):
            return
        if not await mail_records.stamp_is_current(conn, claim.quote.id, claim.stamped):
            return
        await mail_records.release(conn, claim.quote.id, claim.quote.current_version)
        await ctx.reply(text_id)


async def _prepare(task: TaskContext, seams: Seams, msg: InboundMessage, claim: _Claim) -> None:
    """Date the file, export its PDF and send it; a hand edit stops here to be looked at (R-Q31)."""
    quote, customer = claim.quote, claim.customer
    files = files_of(task, seams)
    names = drive.Customer(customer.short_name, customer.legal_name or customer.short_name)
    edit = await drive.write_file(files, quote.id, claim.by, names)
    if edit is not None:
        await _show_edit(task, msg, claim, edit)
        return
    pdf = await drive.save_pdf(files, quote.id)
    async with seams.mail_turns.of(quote.id):
        await _hand_over(task, seams, claim, MediaFile(pdf.data, _PDF_MIME, pdf.name))


async def _show_edit(task: TaskContext, msg: InboundMessage, claim: _Claim, edit: proforma.HandEdit) -> None:
    """VE-040: the record took what the file says, and nothing leaves until it is pressed again."""
    quote = claim.quote
    async with task.transaction() as conn:
        ctx = await task.message_context(conn, msg)
        await records.get_quote(conn, quote.id, lock=True)
        await mail_records.release(conn, quote.id, quote.current_version)
        buttons = (
            button("send", ctx.texts["VE-142"], quote.id),
            button("pdf", ctx.texts["VE-133"], quote.id),
            button("card", ctx.texts["VE-143"], quote.id),
        )
        total = drafts.money(quote.currency, edit.total)
        await ctx.reply("VE-040", buttons=buttons, lines=drafts.listing(edit.lines), total=total)


async def _hand_over(task: TaskContext, seams: Seams, claim: _Claim, pdf: MediaFile) -> None:
    """Write the mail over the version's draft and give it to the kernel while the claim holds."""
    sender = seams.mail_sender.held
    if sender is None:
        raise RuntimeError("sales is on without the company mail")
    quote = claim.quote
    async with task.transaction() as conn:
        signature = (await records.people_names(conn)).get(claim.by.actor, "")
    today = claim.by.at.astimezone(ZoneInfo(task.timezone)).date()
    letter = mail_draft.Letter(claim.customer, signature, today)
    draft = await mail_draft.compose(task, quote.id, letter)
    saved = await mail_draft.save(task, seams.mail, quote.id, draft)
    if isinstance(saved, ReadMail):
        raise LookupError("the draft already left from Gmail")
    subject = await _thread_subject(seams, saved.thread_id)
    async with task.transaction() as conn:
        await records.get_quote(conn, quote.id, lock=True)
        if not await mail_records.stamp_is_current(conn, quote.id, claim.stamped):
            return
        version = await records.current_version(conn, quote)
        await mail_records.set_ready(conn, quote, drive.valid_until(version, today), subject)
    mail = replace(draft, files=(pdf,), thread_id=saved.thread_id, replaces=saved.id)
    await sender.send(task, ids.NAME, claim.record, mail, claim.by.actor, quote.created_by)


async def _thread_subject(seams: Seams, thread_id: str) -> str | None:
    """The subject of the mail the thread already holds, or None when it holds only the draft."""
    held = await seams.mail.thread_messages(thread_id)
    first = await seams.mail.read(held[0]) if held else None
    return None if first is None else first.subject
