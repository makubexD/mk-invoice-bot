"""The exports module's entry point: which screen answers a message, and the home (R-E7)."""

from __future__ import annotations

from dataclasses import dataclass

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.exports import (
    ids,
    screens_card,  # noqa: F401  registers its screens
    screens_files,  # noqa: F401  registers its screens
    screens_gate,  # noqa: F401  registers its screens
    screens_guide,  # noqa: F401  registers its screens
    screens_load,  # noqa: F401  registers its screens
    screens_place,  # noqa: F401  registers its screens
    screens_unit,  # noqa: F401  registers its screens
    screens_version,  # noqa: F401  registers its screens
)
from invoicebot.modules.exports.screens import SCREENS, STEPS, Seams
from invoicebot.modules.exports.screens_home import home


@dataclass(frozen=True)
class ExportsHandler:
    """Answers the ``emb_`` buttons and what a person writes to exports."""

    seams: Seams

    async def __call__(self, ctx: ModuleContext, msg: InboundMessage) -> None:
        """Open the pressed screen, or give what was typed to the focus step; else open the home."""
        if msg.button_id is not None:
            name, _, arg = msg.button_id.removeprefix(ids.PREFIX).partition("_")
            function = SCREENS.get(name)
        else:
            arg = (msg.text or "").strip()
            # The Menú command, with or without its slash, opens the home whatever is being asked.
            asked = arg.startswith("/") or arg.lower() == ids.COMMAND
            function = None if asked or ctx.focus is None else STEPS.get(ctx.focus.step)
        if function is None:
            await home(ctx)
            return
        await function(ctx, self.seams, msg, arg)
