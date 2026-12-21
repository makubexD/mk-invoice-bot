"""The partner module as the kernel registers it (R-PD13). It needs the catalog's read API."""

from __future__ import annotations

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import MenuEntry, Module, ModuleContext, ModuleOff
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.partner import ids, screens, texts_es

NAME = ids.NAME


async def handle(ctx: ModuleContext, msg: InboundMessage) -> None:
    """Open the pressed screen, the command or the home (R-PD13)."""
    await screens.TABLE.dispatch(ctx, None, msg, ids.COMMAND)


def build(erp: ErpConfig, _roles: Roles, _deps: ModuleDeps | None) -> Module:
    """Return the partner module.

    Raises:
        ModuleOff: ``catalog`` is not enabled, so the read-only catalog list cannot be shown.
    """
    if "catalog" not in erp.enabled:
        raise ModuleOff("catalog is not enabled", "needs", ("catalog",))
    return Module(
        name=NAME,
        area=ids.AREA,
        title=texts_es.PARTNER.title,
        commands=(MenuEntry(ids.COMMAND, texts_es.MENU),),
        button_prefix=ids.PREFIX,
        handle=handle,
        catalog=texts_es.PARTNER,
    )
