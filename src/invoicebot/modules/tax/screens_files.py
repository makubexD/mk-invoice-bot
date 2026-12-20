"""Attaching a month's guide or proof and typing the guide amount (R-TX6, E-D775).

A file is read after its message commits, so the media read and the Drive work never hold a
database transaction (R-TX6).
"""

from __future__ import annotations

from decimal import Decimal
from functools import partial

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.files import MediaRefused, kind_of
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.tax import files, records, texts_es
from invoicebot.modules.tax.screens import (
    Seams,
    allowed_month,
    button,
    month_key,
    screen,
    show_month,
    step,
)

#: The focus step that waits for the guide or proof file, and the one that waits for the amount.
FILE_STEP = "tax_file"
AMOUNT_STEP = "tax_amount"
#: The extensions a tax file may have, told by its first bytes (R-TX6).
_EXTENSIONS = frozenset({"pdf", "jpg", "png"})
_KINDS = frozenset({"guide", "proof"})


def _typed_soles(text: str) -> Decimal | None:
    """The soles amount typed, or None when it is not one: over zero, at most two decimals (R-TX2)."""
    found = expenses_api.typed_amount(text)
    if found is None or found[1] == "USD":
        return None
    return found[0]


async def _answer(task: TaskContext, msg: InboundMessage, text_id: str) -> None:
    """Reply to the file's sender in a transaction of its own."""
    async with task.transaction() as conn:
        ctx = await task.message_context(conn, msg)
        await ctx.reply(text_id)


@screen("attach")
async def _attach(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Ask what to attach to the month: the guide or the proof (R-TX6)."""
    found = allowed_month(ctx, seams, arg)
    if found is None:
        await ctx.reply("IM-030")
        return
    key = month_key(*found)
    buttons = (
        button("filekind", ctx.texts[texts_es.GUIDE], f"{key}_guide"),
        button("filekind", ctx.texts[texts_es.PROOF], f"{key}_proof"),
        button("back", ctx.texts[texts_es.BACK], key),
    )
    await ctx.reply("IM-012", buttons=buttons)


@screen("filekind")
async def _filekind(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Wait for the chosen kind's file (R-TX6)."""
    key, _, kind = arg.partition("_")
    if kind not in _KINDS:
        await ctx.reply("IM-030")
        return
    found = allowed_month(ctx, seams, key)
    if found is None:
        await ctx.reply("IM-030")
        return
    year, month = found
    await ctx.set_focus(FILE_STEP, {"year": year, "month": month, "kind": kind})
    await ctx.reply("IM-013")


@step(FILE_STEP)
async def _sent_file(ctx: ModuleContext, seams: Seams, msg: InboundMessage, _text: str) -> None:
    """Take the sent file and file it after the commit; a refused or wrong kind is not saved (R-TX6)."""
    state = ctx.focus.state if ctx.focus is not None else {}
    year, month, kind = state.get("year"), state.get("month"), state.get("kind")
    if not isinstance(year, int) or not isinstance(month, int) or kind not in _KINDS:
        await ctx.reply("IM-030")
        return
    if not msg.attachments:
        # A file the channel refused, or typed text: no bytes to check, so nothing is saved.
        await ctx.reply("IM-019" if msg.refused_file else "IM-013")
        return
    await ctx.reply("IM-016")
    ctx.after_commit(partial(_file_job, msg, seams, year, month, kind))


async def _file_job(
    msg: InboundMessage, seams: Seams, year: int, month: int, kind: str, task: TaskContext
) -> None:
    """Save the sent file in Drive and record it, then answer (R-TX6)."""
    try:
        file = await seams.media.read(msg.channel, msg.attachments[0])
    except MediaRefused:
        await _answer(task, msg, "IM-019")
        return
    if kind_of(file.data) not in _EXTENSIONS:
        await _answer(task, msg, "IM-019")
        return
    try:
        name = await files.save(
            task, seams.folders, seams.settings.folder_id, year, month, kind, file.data, msg.profile_id
        )
    except StorageUnavailable:
        await _answer(task, msg, "IM-018")
        return
    async with task.transaction() as conn:
        ctx = await task.message_context(conn, msg)
        await ctx.reply("IM-017", file=name)
        if kind == "guide":
            await ctx.set_focus(AMOUNT_STEP, {"year": year, "month": month})
            await ctx.reply("IM-014")
        else:
            await ctx.close_focus()
            await show_month(ctx, year, month)


@screen("amount")
async def _ask_amount(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Ask for the month's guide amount (R-TX2, E-D775)."""
    found = allowed_month(ctx, seams, arg)
    if found is None:
        await ctx.reply("IM-030")
        return
    year, month = found
    await ctx.set_focus(AMOUNT_STEP, {"year": year, "month": month})
    await ctx.reply("IM-014")


@step(AMOUNT_STEP)
async def _typed_amount(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, text: str) -> None:
    """Store the typed guide amount and show the card; a non-amount asks again (R-TX2, E-D775)."""
    state = ctx.focus.state if ctx.focus is not None else {}
    year, month = state.get("year"), state.get("month")
    if not isinstance(year, int) or not isinstance(month, int):
        await ctx.reply("IM-030")
        return
    amount = _typed_soles(text)
    if amount is None:
        await ctx.reply("IM-015")
        return
    await records.set_amount(ctx.conn, year, month, amount)
    await ctx.audit("tax_amount", month_key(year, month), {"amount": str(amount)})
    await ctx.close_focus()
    await show_month(ctx, year, month)
