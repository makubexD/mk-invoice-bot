"""The purchases module's entry point: which screen answers a message, and the home (R-Q51)."""

from __future__ import annotations

from dataclasses import dataclass

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.registry import AREA_TITLES, ModuleContext
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.purchases import (
    ids,
    order,  # noqa: F401  registers its screens
    owing,
    records,
    replace,  # noqa: F401  registers its screens
    replies,  # noqa: F401  registers its screens
    rights,
    screens_cancel,  # noqa: F401  registers its screens
    screens_card,  # noqa: F401  registers its screens
    screens_invoice,  # noqa: F401  registers its screens
    screens_new,  # noqa: F401  registers its screens
    screens_owed,  # noqa: F401  registers its screens
    screens_pay,  # noqa: F401  registers its screens
    screens_place,  # noqa: F401  registers its screens
    screens_prices,  # noqa: F401  registers its screens
    screens_supplier,  # noqa: F401  registers its screens
    send,  # noqa: F401  registers its screens
)
from invoicebot.modules.purchases.screens import SCREENS, STEPS, Seams, button, screen

HOME = "home"


@dataclass(frozen=True)
class PurchasesHandler:
    """Answers the ``com_`` buttons and what a person types while purchases has the focus."""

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
            function, arg = SCREENS[HOME], ""
        await function(ctx, self.seams, msg, arg)


@screen(HOME)
async def _home(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, _arg: str) -> None:
    """CP-001 with its list; a row whose screen is not built yet opens this again (R-Q51)."""
    visible = await rights.creators(ctx.conn, ctx.person, ctx.areas, ctx.now)
    total = await records.count(ctx.conn, visible)
    to_pay = len(await owing.listing(ctx.conn, visible))
    name = (await records.people_names(ctx.conn)).get(ctx.person, "")
    buttons = [
        button("list", ctx.texts["CP-102" if "admin" in ctx.areas else "CP-101"].format(n=total)),
        button("byproduct", ctx.texts["CP-103"]),
        button("bycategory", ctx.texts["CP-104"]),
        button("previous", ctx.texts["CP-105"]),
        button("owed", ctx.texts["CP-106"].format(n=to_pay)),
    ]
    if (catalog := catalog_api.open_catalog(ctx.areas)) is not None:
        buttons.append(catalog.model_copy(update={"title": ctx.texts["CP-107"]}))
    buttons.append(button("exit", ctx.texts["CP-108"]))
    await ctx.set_focus(HOME, {})
    await ctx.reply("CP-001", buttons=tuple(buttons), name=name)


@screen("exit")
async def _exit(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, _arg: str) -> None:
    """Leave the area: confirm with K-004 and close the focus."""
    await ctx.close_focus()
    await ctx.reply("K-004", area=AREA_TITLES[ids.AREA])
