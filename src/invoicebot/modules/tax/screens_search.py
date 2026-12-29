"""The month card's "Buscar en el correo": one search of the mailbox for that month (R-TX18)."""

from __future__ import annotations

from functools import partial

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.modules.tax import texts_es
from invoicebot.modules.tax.screens import Seams, allowed_month, screen

_STALE = "IM-030"


@screen("find")
async def _find(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Say the search began and run it after the commit; what it finds is filed right after it (R-TX18)."""
    found = allowed_month(ctx, seams, arg)
    if found is None or seams.search is None or not seams.search.ready:
        await ctx.reply(_STALE)
        return
    await ctx.reply(texts_es.SEARCHING)
    ctx.after_commit(partial(_run, seams, found))


async def _run(seams: Seams, target: tuple[int, int], task: TaskContext) -> None:
    if seams.search is not None:
        await seams.search.run(task, target)
        await seams.search.file_now(task)
