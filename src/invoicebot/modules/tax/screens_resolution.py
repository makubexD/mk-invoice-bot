"""A refund resolution sent as a photo or PDF is read and proposed as the record (R-TX22).

The page is read after its message commits, so the media read, the OCR and the Drive work never hold a
database transaction. Its text is untrusted: ``refund_read`` returns a value only when the page is one clear,
coherent resolution, and the proposal waits for the admin's Sí.
"""

from __future__ import annotations

import logging
from datetime import date
from decimal import Decimal, InvalidOperation
from functools import partial
from typing import Any
from zoneinfo import ZoneInfo

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel import screens as kernel_screens
from invoicebot.kernel.files import MediaRefused, MediaUnavailable, kind_of
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.tax import files, records, refund_read, texts_es
from invoicebot.modules.tax.screens import Seams, amount_text, button, closed, month_key, screen, step
from invoicebot.modules.tax.screens_refunds import RESOLUTION_STEP, ask_month, month_buttons, show_refund

logger = logging.getLogger(__name__)

#: The focus step that waits for the Sí or No (the one for the page itself is ``RESOLUTION_STEP``).
CONFIRM_STEP = "tax_resolution_ok"
_EXTENSIONS = frozenset({"pdf", "jpg", "png"})


def _day(value: object) -> date | None:
    """A day kept in the focus state as ``yyyy-mm-dd``, or None."""
    try:
        return date.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


async def _unread(task: TaskContext, seams: Seams, msg: InboundMessage) -> None:
    """The page could not be read: say so with the month buttons, so the typed request goes on as before."""
    today = task.now().astimezone(ZoneInfo(task.timezone)).date()
    async with task.transaction() as conn:
        ctx = await task.message_context(conn, msg)
        await ctx.reply(texts_es.RESOLUTION_UNREAD, buttons=month_buttons(seams, today))


async def _answer(task: TaskContext, msg: InboundMessage, text_id: str, **values: Any) -> None:
    async with task.transaction() as conn:
        ctx = await task.message_context(conn, msg)
        await ctx.reply(text_id, **values)


@step(RESOLUTION_STEP)
async def _sent_resolution(ctx: ModuleContext, seams: Seams, msg: InboundMessage, _text: str) -> None:
    """Take the sent page and read it after the commit; typed text asks for the month again (R-TX22)."""
    if not msg.attachments:
        await ctx.reply("IM-019" if msg.refused_file else texts_es.RESOLUTION_ASK)
        return
    await ctx.reply("IM-016")
    ctx.after_commit(partial(_read_job, msg, seams))


async def _read_job(  # noqa: PLR0911 - one early answer for each way the page cannot be read
    msg: InboundMessage, seams: Seams, task: TaskContext
) -> None:
    """Read the page, put it in Drive and propose the record, or fall back to the typed request."""
    try:
        file = await seams.media.read(msg.channel, msg.attachments[0])
    except MediaRefused:
        await _answer(task, msg, "IM-019")
        return
    except MediaUnavailable:
        await _answer(task, msg, "IM-018")
        return
    if kind_of(file.data) not in _EXTENSIONS:
        await _answer(task, msg, "IM-019")
        return
    if seams.reader is None:
        await _unread(task, seams, msg)
        return
    today = task.now().astimezone(ZoneInfo(task.timezone)).date()
    read = refund_read.read_resolution((await seams.reader.read(file)).text, today)
    if read is None or (read.year, read.month) not in closed(seams, today):
        await _unread(task, seams, msg)
        return
    try:
        async with task.transaction() as conn:
            taken = await records.recorded_drive_ids(conn)
        # An earlier unrecorded attempt (a No, a second tap) left this very page there: reuse it.
        uploaded = await files.find_same(
            seams.folders, seams.settings.folder_id, read.year, read.month, "refund", file.data, taken
        ) or await files.upload(
            seams.folders, seams.settings.folder_id, read.year, read.month, "refund", file.data
        )
    except StorageUnavailable:
        await _answer(task, msg, "IM-018")
        return
    state = {
        "year": read.year,
        "month": read.month,
        "amount": str(read.amount),
        "filed_on": read.filed_on.isoformat(),
        "resolved_on": read.resolved_on.isoformat(),
        "drive_id": uploaded.drive_id,
        "name": uploaded.name,
    }
    async with task.transaction() as conn:
        ctx = await task.message_context(conn, msg)
        if ctx.focus is not None and ctx.focus.step == CONFIRM_STEP:
            # Another page was proposed while this one was read: say so, and drop this page if it is another.
            waiting = ctx.focus.state.get("drive_id")
            await _remind(ctx)
        elif ctx.focus is None or ctx.focus.step != RESOLUTION_STEP:
            return
        else:
            waiting = None
            await ctx.set_focus(CONFIRM_STEP, state)
            await _propose(ctx, read, uploaded)
    if waiting is not None and waiting != uploaded.drive_id:
        await _bin_page(seams, uploaded.drive_id, task)


async def _propose(ctx: ModuleContext, read: refund_read.Resolution, uploaded: files.Uploaded) -> None:
    """Ask the admin to confirm the record read from the page (R-TX22)."""
    await ctx.reply(
        texts_es.RESOLUTION_PROPOSAL,
        month=bank_api.month_name(read.month),
        year=read.year,
        amount=amount_text(read.amount),
        filed=f"{read.filed_on:%d/%m/%Y}",
        resolved=f"{read.resolved_on:%d/%m/%Y}",
        buttons=(
            button("resolutionyes", ctx.texts[texts_es.PROPOSAL_YES], uploaded.drive_id),
            button("resolutionno", ctx.texts[texts_es.PROPOSAL_NO], uploaded.drive_id),
        ),
    )


async def _remind(ctx: ModuleContext) -> None:
    """Say a proposal already waits for its Sí or No, and offer its two buttons again (R-TX22)."""
    held = ctx.focus.state if ctx.focus is not None else {}
    drive_id = held.get("drive_id")
    if not isinstance(drive_id, str):
        await ctx.reply(texts_es.RESOLUTION_WAITING)
        return
    await ctx.reply(
        texts_es.RESOLUTION_WAITING,
        buttons=(
            button("resolutionyes", ctx.texts[texts_es.PROPOSAL_YES], drive_id),
            button("resolutionno", ctx.texts[texts_es.PROPOSAL_NO], drive_id),
        ),
    )


@step(CONFIRM_STEP)
async def _waiting_for_answer(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, _text: str) -> None:
    """A page or text sent while a proposal waits gets the reminder, not silence (R-TX22)."""
    await _remind(ctx)


@screen("resolutionyes")
async def _yes(  # noqa: C901 - one early answer for each refusal
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str
) -> None:
    """File the proposed request as approved on the resolution's day and record its page (R-TX22)."""
    held = ctx.focus.state if ctx.focus is not None and ctx.focus.step == CONFIRM_STEP else None
    if held is None or held.get("drive_id") != arg:
        await ctx.reply("IM-030")
        return
    year, month = held.get("year"), held.get("month")
    filed_on, resolved_on = _day(held.get("filed_on")), _day(held.get("resolved_on"))
    drive_id, name = held.get("drive_id"), held.get("name")
    try:
        amount = Decimal(str(held.get("amount")))
    except InvalidOperation:
        amount = None
    if (
        not isinstance(year, int)
        or not isinstance(month, int)
        or amount is None
        or filed_on is None
        or resolved_on is None
        or not isinstance(drive_id, str)
        or not isinstance(name, str)
    ):
        await ctx.close_focus()
        await ctx.reply("IM-030")
        return
    await ctx.close_focus()
    if (year, month) not in closed(seams, kernel_screens.today(ctx)):
        await ctx.reply("IM-030")
        return
    added = await records.add_refund(ctx.conn, year, month, amount, filed_on)
    typed_before = added is None
    refund_id: int
    if added is not None:
        refund_id = added
    else:
        # The request was typed when it was filed: this resolution approves it when it is the same one.
        live = next((r for r in await records.refunds(ctx.conn) if (r.year, r.month) == (year, month)), None)
        if live is None or live.state != "filed" or live.amount != amount:
            await ctx.reply("IM-028")
            return
        if resolved_on < live.filed_on:
            await ctx.reply("IM-030")
            return
        refund_id = live.id
    if not await records.decide_refund(ctx.conn, refund_id, "approved", resolved_on):
        if not typed_before:
            raise RuntimeError("a refund just added could not be approved")
        await ctx.reply("IM-030")
        return
    uploaded = files.Uploaded("refund", drive_id, name)
    await files.record(ctx.conn, uploaded, msg.profile_id, year=year, month=month, refund_id=refund_id)
    if not typed_before:
        await ctx.audit(
            "tax_refund",
            month_key(year, month),
            {"amount": str(amount), "filed_on": filed_on.isoformat(), "resolved_on": resolved_on.isoformat()},
        )
    await ctx.audit("tax_refund_approved", str(refund_id), {"decided_on": resolved_on.isoformat()})
    await show_refund(ctx, refund_id)


@screen("resolutionno")
async def _no(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Drop the proposal and ask for the month as before (R-TX22)."""
    held = ctx.focus.state if ctx.focus is not None and ctx.focus.step == CONFIRM_STEP else None
    if held is None or held.get("drive_id") != arg:
        await ctx.reply("IM-030")
        return
    await ctx.close_focus()
    ctx.after_commit(partial(_bin_page, seams, arg))
    await ask_month(ctx, seams, kernel_screens.today(ctx))


async def _bin_page(seams: Seams, drive_id: str, task: TaskContext) -> None:
    """Put the page of a refused proposal in the Drive bin, where it can still be got back (R-TX22).

    The bot filed it before the Sí or No; a No leaves it recorded nowhere. A page some record holds is never
    binned. A Drive failure leaves the page where it is: the next send of it reuses it (``files.find_same``).
    """
    try:
        async with task.transaction() as conn:
            if drive_id in await records.recorded_drive_ids(conn):
                return
            # Another admin may hold a proposal of the very same page (``find_same`` reuses it): keep it.
            cur = await conn.execute(
                "SELECT 1 FROM k_focus WHERE module = 'tax' AND step = %s AND state ->> 'drive_id' = %s",
                (CONFIRM_STEP, drive_id),
            )
            if await cur.fetchone() is not None:
                return
        await seams.folders.trash_file(drive_id)
    except StorageUnavailable as exc:
        logger.warning("the page of a refused refund resolution stays in Drive (%s)", type(exc).__name__)
