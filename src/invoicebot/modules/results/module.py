"""The results module as the kernel registers it (R-W1, R-W2). Only the owner is answered."""

from __future__ import annotations

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import MenuEntry, Module, ModuleContext, ModuleOff
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.results import (
    ids,
    screens,
    screens_costs,  # noqa: F401  registers its screens
    screens_list,  # noqa: F401  registers its screens
    screens_month,  # noqa: F401  registers its screens
    texts_es,
)

NAME = ids.NAME


async def handle(ctx: ModuleContext, msg: InboundMessage) -> None:
    """Open the pressed screen, or give what was typed to the focus step; else open the home."""
    if ctx.role != "owner":
        await ctx.close_focus()
        await ctx.reply("RS-009")
        return
    if msg.button_id is not None:
        name, _, arg = msg.button_id.removeprefix(ids.PREFIX).partition("_")
        function = screens.SCREENS.get(name)
    else:
        arg = (msg.text or "").strip()
        asked = arg.startswith("/") or arg.lower() == ids.COMMAND
        function = None if asked or ctx.focus is None else screens.STEPS.get(ctx.focus.step)
    if function is None:
        await screens.home(ctx)
        return
    await function(ctx, msg, arg)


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
    )
