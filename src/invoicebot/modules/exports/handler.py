"""The exports module's entry point: which screen answers a message, and the home (R-E7)."""

from __future__ import annotations

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.exports import (
    ids,
    screens_gate,  # noqa: F401  registers its screens
)
from invoicebot.modules.exports.screens import SCREENS


async def handle(ctx: ModuleContext, msg: InboundMessage) -> None:
    """Open the pressed screen; anything else opens the home."""
    name, _, arg = (msg.button_id or "").removeprefix(ids.PREFIX).partition("_")
    function = SCREENS.get(name, home)
    await function(ctx, msg, arg)


async def home(ctx: ModuleContext, _msg: InboundMessage, _arg: str) -> None:
    """EM-001; the operations under it come with the next steps of the plan."""
    await ctx.reply("EM-001")
