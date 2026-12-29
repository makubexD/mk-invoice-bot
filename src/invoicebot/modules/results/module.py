"""The results module as the kernel registers it (R-W1, R-W2). Only the owner is answered."""

from __future__ import annotations

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import MenuEntry, Module, ModuleContext, ModuleOff
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.results import (
    api,
    ids,
    screens,
    screens_costs,  # noqa: F401  registers its screens
    screens_list,  # noqa: F401  registers its screens
    screens_month,  # noqa: F401  registers its screens
    texts_es,
)
from invoicebot.modules.results.way import WAY_BACK

NAME = ids.NAME


async def handle(ctx: ModuleContext, msg: InboundMessage) -> None:
    """Open the pressed screen, or give what was typed to the focus step; else open the home."""
    if not api.sees_results(ctx):
        await ctx.close_focus()
        await ctx.reply("RS-009")
        return
    await screens.TABLE.dispatch(ctx, None, msg, ids.COMMAND)


def build(erp: ErpConfig, _roles: Roles, _deps: ModuleDeps | None) -> Module:
    """Return the results module.

    Raises:
        ModuleOff: ``sales`` is not enabled, so there are no containers.
    """
    if "sales" not in erp.enabled:
        raise ModuleOff("sales is not enabled", "needs", ("sales",))
    return Module(
        name=NAME,
        area=ids.AREA,
        title=texts_es.RESULTS.title,
        commands=(MenuEntry(ids.COMMAND, "RS-101"),),
        button_prefix=ids.PREFIX,
        handle=handle,
        catalog=texts_es.RESULTS,
        way_back=WAY_BACK,
    )
