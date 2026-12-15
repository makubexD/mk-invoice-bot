"""The exports module's entry point: which screen answers a message, and the home (R-E7)."""

from __future__ import annotations

from dataclasses import dataclass

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.exports import (
    ids,
    screens_bl,  # noqa: F401  registers its screens
    screens_card,  # noqa: F401  registers its screens
    screens_close,  # noqa: F401  registers its screens
    screens_files,  # noqa: F401  registers its screens
    screens_gate,  # noqa: F401  registers its screens
    screens_guide,  # noqa: F401  registers its screens
    screens_home,  # noqa: F401  registers its screens
    screens_invoice,  # noqa: F401  registers its screens
    screens_issue,  # noqa: F401  registers its screens
    screens_load,  # noqa: F401  registers its screens
    screens_mail,  # noqa: F401  registers its screens
    screens_packing,  # noqa: F401  registers its screens
    screens_place,  # noqa: F401  registers its screens
    screens_send,  # noqa: F401  registers its screens
    screens_ticket,  # noqa: F401  registers its screens
    screens_unit,  # noqa: F401  registers its screens
    screens_version,  # noqa: F401  registers its screens
)
from invoicebot.modules.exports.screens import TABLE, Seams


@dataclass(frozen=True)
class ExportsHandler:
    """Answers the ``emb_`` buttons and what a person writes to exports."""

    seams: Seams

    async def __call__(self, ctx: ModuleContext, msg: InboundMessage) -> None:
        """Open the pressed screen, or give what was typed to the focus step; else open the home."""
        await TABLE.dispatch(ctx, self.seams, msg, ids.COMMAND, files_are_answers=True)
