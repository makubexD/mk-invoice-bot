"""``/impuestos``: tax months and export IGV refunds (R-TX3)."""

from __future__ import annotations

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel import screens as kernel_screens
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.tax import ids

#: The ``imp_`` screens; none needs more than the context.
TABLE: kernel_screens.ScreenTable[None] = kernel_screens.ScreenTable(ids.PREFIX)
screen, step, button = TABLE.screen, TABLE.step, TABLE.button


@screen(kernel_screens.HOME)
async def _home(ctx: ModuleContext, _seams: None, _msg: InboundMessage, _arg: str) -> None:
    """The tax home; until the month list is built, no month has data yet."""
    await ctx.close_focus()
    await ctx.reply("IM-002", year=kernel_screens.today(ctx).year)
