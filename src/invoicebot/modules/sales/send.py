""" "Enviar" (R-Q33): claim the version, bring its file and PDF up to date and hand the mail over.

The claim is a stamp taken under the quotation's lock. The job runs after the commit, and what
became of the mail comes back to :mod:`~invoicebot.modules.sales.mail_events`.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from functools import partial
from zoneinfo import ZoneInfo

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.files import MediaFile
from invoicebot.kernel.mail import ReadMail
from invoicebot.kernel.mail_address import is_mail_address
from invoicebot.kernel.mail_send import is_sending
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.sales import (
    approval,
    drafts,
    drive,
    ids,
    mail_draft,
    mail_events,
    mail_records,
    proforma,
    records,
    screens_send,
)
from invoicebot.modules.sales.audit import By
from invoicebot.modules.sales.screens import SCREENS, Seams, button, files_of, screen, step
from invoicebot.sunat.port import SunatPortError

logger = logging.getLogger(__name__)

#: The send job's deadline, well inside :data:`mail_records.STALE`.
_JOB_SECONDS = 300
_PDF_MIME = "application/pdf"
#: The focus step: the customer's right address, after a bounce.
_ADDRESS = "send_address"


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
    if (quote := await drafts.draft_or_card(ctx, seams, msg, arg)) is None:
        return
    await ctx.close_focus()
    if await screens_send.blocked(ctx, quote):
        return
    if await screens_send.awaiting_owner(ctx, quote):
        await ctx.reply("VE-544")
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


@screen("readdr")
async def _ask_address(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Corregir correo" (R-Q46)."""
    if (quote := await drafts.draft_or_card(ctx, seams, msg, arg, for_edit=True)) is None:
        return
    customer = await catalog_api.get_customer(ctx.conn, ctx.areas, quote.customer_id)
    if customer is None:
        return
    await ctx.set_focus(_ADDRESS, {"quote": quote.id})
    await ctx.reply(
        "VE-087",
        customer=customer.short_name,
        buttons=(button("open", ctx.texts["VE-139"], quote.id),),
    )


@step(_ADDRESS)
async def _typed_address(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    """Replace the customer's only address if it bounced, else add to the others; show the send card."""
    if (quote := await drafts.focused(ctx, seams, msg, for_edit=True)) is None:
        return
    if not is_mail_address(text):
        customer = await catalog_api.get_customer(ctx.conn, ctx.areas, quote.customer_id)
        await ctx.reply(
            "VE-087",
            customer="" if customer is None else customer.short_name,
            buttons=(button("open", ctx.texts["VE-139"], quote.id),),
        )
        return
    bounced = await mail_records.last_bounced_to(ctx.conn, quote.id)
    await catalog_api.correct_customer_email(
        ctx.conn,
        ctx.areas,
        quote.customer_id,
        catalog_api.AddressFix(text, bounced),
        actor=ctx.person,
        now=ctx.now,
    )
    await ctx.close_focus()
    await SCREENS["card"](ctx, seams, msg, str(quote.id))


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
    saved = await _approved_snapshot(task, quote.id)
    edit = await drive.write_file(files, quote.id, claim.by, names)
    if edit is not None:
        await _show_edit(task, seams, msg, claim, edit, saved)
        return
    pdf = await drive.save_pdf(files, quote.id)
    async with seams.mail_turns.of(quote.id):
        gone = await _hand_over(task, seams, claim, MediaFile(pdf.data, _PDF_MIME, pdf.name))
    if gone is not None:
        await _already_left(task, seams, msg, claim, gone)


async def _approved_snapshot(task: TaskContext, quote_id: int) -> approval.ApprovedSnapshot | None:
    """The guarded approved version before a hand edit could touch it (R-PD10)."""
    async with task.transaction() as conn:
        return await approval.snapshot_approved(conn, quote_id)


async def _already_left(
    task: TaskContext, seams: Seams, msg: InboundMessage, claim: _Claim, mail: ReadMail
) -> None:
    """The draft left from Gmail: send nothing, note it and show the card if that was this version."""
    async with task.transaction() as conn:
        ctx = await task.message_context(conn, msg)
        if await mail_events.sent_from_gmail(task, conn, claim.quote.id, mail):
            await SCREENS["open"](ctx, seams, msg, str(claim.quote.id))
            return
        await mail_records.release(conn, claim.quote.id, claim.quote.current_version)
        await ctx.reply("VE-041")


async def _show_edit(
    task: TaskContext,
    seams: Seams,
    msg: InboundMessage,
    claim: _Claim,
    edit: proforma.HandEdit,
    saved: approval.ApprovedSnapshot | None,
) -> None:
    """VE-040: the record took the file's edit; a guarded approval drops to a pending version (R-PD10)."""
    quote = claim.quote
    partner = task.as_module("partner") if saved is not None else None
    rate = None if partner is None else await _today_rate(seams, task)
    async with task.transaction() as conn:
        ctx = await task.message_context(conn, msg)
        locked = await records.get_quote(conn, quote.id, lock=True)
        await mail_records.release(conn, quote.id, quote.current_version)
        if saved is not None and locked is not None and locked.current_version == saved.version:
            new_id = await approval.new_pending_version(conn, By(ctx.person, ctx.now), locked, saved)
            if partner is not None:
                notice = await approval.owner_notice(conn, quote.id, rate)
                await partner.notify(
                    conn,
                    seams.roles.owner_profile,
                    approval.APPROVAL_TEXT,
                    buttons=approval.owner_buttons(partner.texts, new_id),
                    person=notice.person,
                    company=notice.company,
                    number=notice.number,
                    cost=notice.cost,
                    margin=notice.margin,
                    total=notice.total,
                )
            offer = (
                button("pdf", ctx.texts["VE-133"], quote.id),
                button("card", ctx.texts["VE-143"], quote.id),
            )
            total = drafts.money(quote.currency, edit.total)
            await ctx.reply("VE-040", buttons=offer, lines=drafts.listing(edit.lines), total=total)
            return
        buttons = (
            button("send", ctx.texts["VE-142"], quote.id),
            button("pdf", ctx.texts["VE-133"], quote.id),
            button("card", ctx.texts["VE-143"], quote.id),
        )
        total = drafts.money(quote.currency, edit.total)
        await ctx.reply("VE-040", buttons=buttons, lines=drafts.listing(edit.lines), total=total)


async def _today_rate(seams: Seams, task: TaskContext) -> Decimal | None:
    """Today's SUNAT rate for the owner's notice; None when it cannot be read (R-PD10)."""
    today = task.now().astimezone(ZoneInfo(task.timezone)).date()
    try:
        return await seams.sunat.exchange_rate(today)
    except SunatPortError:
        return None


async def _hand_over(task: TaskContext, seams: Seams, claim: _Claim, pdf: MediaFile) -> ReadMail | None:
    """Write the mail over the version's draft and give it to the kernel while the claim holds.

    Returns the mail that already left, when the draft was sent from Gmail.
    """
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
        return saved
    subject = await _thread_subject(seams, saved.thread_id)
    async with task.transaction() as conn:
        await records.get_quote(conn, quote.id, lock=True)
        if not await mail_records.stamp_is_current(conn, quote.id, claim.stamped):
            return None
        version = await records.current_version(conn, quote)
        await mail_records.set_ready(conn, quote, drive.valid_until(version, today), subject)
    mail = replace(draft, files=(pdf,), thread_id=saved.thread_id, replaces=saved.id)
    await sender.send(task, ids.NAME, claim.record, mail, claim.by.actor)
    return None


async def _thread_subject(seams: Seams, thread_id: str) -> str | None:
    """The subject of the customer's thread, or None when the thread is one the company started."""
    held = await seams.mail.thread_messages(thread_id)
    first = await seams.mail.read(held[0]) if held else None
    return None if first is None or first.sent else first.subject
