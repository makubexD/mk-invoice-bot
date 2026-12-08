"""The exports module's entry point: which screen answers a message, and the home (R-E7)."""

from __future__ import annotations

from dataclasses import dataclass

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.exports import (
    ids,
    screens_card,  # noqa: F401  registers its screens
    screens_gate,  # noqa: F401  registers its screens
    screens_place,  # noqa: F401  registers its screens
)
from invoicebot.modules.exports.screens import SCREENS, Seams
from invoicebot.modules.exports.screens_home import home


@dataclass(frozen=True)
class ExportsHandler:
    """Answers the ``emb_`` buttons and what a person writes to exports."""

    seams: Seams

    async def __call__(self, ctx: ModuleContext, msg: InboundMessage) -> None:
        """Open the pressed screen; anything else opens the home."""
        name, _, arg = (msg.button_id or "").removeprefix(ids.PREFIX).partition("_")
        if (function := SCREENS.get(name)) is None:
            await home(ctx)
            return
        await function(ctx, self.seams, msg, arg)
