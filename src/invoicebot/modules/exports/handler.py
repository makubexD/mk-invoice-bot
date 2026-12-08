"""The exports module's entry point: which screen answers a message, and the home (R-E7)."""

from __future__ import annotations

from dataclasses import dataclass

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.exports import (
    ids,
    screens_gate,  # noqa: F401  registers its screens
    screens_place,  # noqa: F401  registers its screens
)
from invoicebot.modules.exports.screens import SCREENS, Seams


@dataclass(frozen=True)
class ExportsHandler:
    """Answers the ``emb_`` buttons and what a person writes to exports."""

    seams: Seams

    async def __call__(self, ctx: ModuleContext, msg: InboundMessage) -> None:
        """Open the pressed screen; anything else opens the home."""
        name, _, arg = (msg.button_id or "").removeprefix(ids.PREFIX).partition("_")
        function = SCREENS.get(name, _home)
        await function(ctx, self.seams, msg, arg)


async def _home(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, _arg: str) -> None:
    """EM-001; the operations under it come with the next steps of the plan."""
    await ctx.reply("EM-001")
