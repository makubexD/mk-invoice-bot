"""The how-to cards per role: one command each, answered from texts the admin can reword (R-K41)."""

from __future__ import annotations

from dataclasses import dataclass

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.registry import Handler, MenuEntry, ModuleContext, command_word


@dataclass(frozen=True)
class Guide:
    """A card: the command that opens it, the text it answers with and its Menú description."""

    command: str
    card: str
    menu: str


ADMIN = Guide("guia_admin", "K-021", "K-024")
PURCHASES = Guide("guia_compras", "K-022", "K-025")
EXPORTS = Guide("guia_embarques", "K-023", "K-026")
RECEIPTS = Guide("guia_recibos", "K-027", "K-030")
EXPENSES = Guide("guia_gastos", "K-028", "K-031")
SALES = Guide("guia_ventas", "K-029", "K-032")
GUIDES = (ADMIN, PURCHASES, EXPORTS, RECEIPTS, EXPENSES, SALES)


def entry(guide: Guide) -> MenuEntry:
    """The guide's line of its module's Menú."""
    return MenuEntry(guide.command, guide.menu)


class WithGuide:
    """A module's handler that also answers ``guide``'s command, and gives the rest to ``handle``."""

    def __init__(self, handle: Handler, guide: Guide) -> None:
        self._handle = handle
        self._guide = guide

    async def __call__(self, ctx: ModuleContext, msg: InboundMessage) -> None:
        if (
            msg.button_id is None
            and not msg.attachments
            and command_word(msg.text or "") == self._guide.command
        ):
            await ctx.reply(self._guide.card)
            return
        await self._handle(ctx, msg)
