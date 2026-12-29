"""The admin's answers about a taken tax mail: its month, replacing a guide, which amount stays (R-TX14).

Each button names the row of ``tax_mail_files`` and the question it answers; a button whose question is
no longer open answers as stale and changes nothing.
"""

from __future__ import annotations

import re

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.mail_send import register_thread
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.tax import ids, mail, mail_store, texts_es
from invoicebot.modules.tax.screens import Seams, allowed_month, screen

_MONTH_ARG = re.compile(r"([0-9]{1,18})_([0-9]{6})")
_CHOICE_ARG = re.compile(r"([0-9]{1,18})_([a-z])")
_STALE = "IM-030"


async def _take(ctx: ModuleContext, seams: Seams, asked: str, row_id: int, decision: str) -> None:
    """Record the answer in the caller's transaction and say so, or say the button is stale."""
    if await mail_store.answer(ctx.conn, row_id, asked, decision):
        await ctx.reply(texts_es.MAIL_ANSWERED)
        _file_after(ctx, seams)
    else:
        await ctx.reply(_STALE)


def _file_after(ctx: ModuleContext, seams: Seams) -> None:
    """File the answered mail right after the commit; the periodic pass stays the safety net (R-TX14)."""
    if seams.search is not None:
        ctx.after_commit(seams.search.file_now)


@screen("mailmonth")
async def _month(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """The admin picked the month of a parked mail (IM-120); only a closed month is taken."""
    found = _MONTH_ARG.fullmatch(arg)
    month = None if found is None else allowed_month(ctx, seams, found[2])
    if found is None or month is None:
        await ctx.reply(_STALE)
        return
    await _take(ctx, seams, mail.ASK_MONTH, int(found[1]), f"{mail.MONTH_PREFIX}{month[0]:04d}{month[1]:02d}")


@screen("mailrep")
async def _replace(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Replace the month's guide with the mailed one, or keep the current (IM-125)."""
    found = _CHOICE_ARG.fullmatch(arg)
    if found is None or found[2] not in {"y", "n"}:
        await ctx.reply(_STALE)
        return
    await _take(ctx, seams, mail.ASK_REPLACE, int(found[1]), mail.REPLACE if found[2] == "y" else mail.KEEP)


@screen("mailamt")
async def _amount(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Use the guide's amount or keep the typed one (IM-126)."""
    found = _CHOICE_ARG.fullmatch(arg)
    if found is None or found[2] not in {"g", "t"}:
        await ctx.reply(_STALE)
        return
    await _take(
        ctx, seams, mail.ASK_AMOUNT, int(found[1]), mail.USE_GUIDE if found[2] == "g" else mail.KEEP_TYPED
    )


@screen("mailsender")
async def _sender(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """The admin says whether an unverified mail is the accountant's (IM-141): yes files it, no drops it."""
    found = _CHOICE_ARG.fullmatch(arg)
    if found is None or found[2] not in {"y", "n"}:
        await ctx.reply(_STALE)
        return
    row_id = int(found[1])
    if found[2] == "n":
        await ctx.reply(
            texts_es.SENDER_DROPPED if await mail_store.decline(ctx.conn, row_id, mail.ASK_SENDER) else _STALE
        )
        return
    row = await mail_store.get(ctx.conn, row_id)
    if row is None or not await mail_store.answer(ctx.conn, row_id, mail.ASK_SENDER, mail.VOUCHED):
        await ctx.reply(_STALE)
        return
    await register_thread(ctx.conn, row.thread_id, ids.NAME, row.thread_id)
    await ctx.reply(texts_es.MAIL_ANSWERED)
    _file_after(ctx, seams)
