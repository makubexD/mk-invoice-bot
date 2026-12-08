"""The receipts module: a receipt user's document becomes a claim the admin approves and repays.

Capture reads the document (the kernel's front door and the wiring send it there); from then on the
claim is this module's. An approved claim is an ordinary expense, so the module needs ``expenses``.
"""

from __future__ import annotations

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import AREA_TITLES, RECEIPTS_AREA, Module, ModuleContext, ModuleOff
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.receipts import claims
from invoicebot.modules.receipts.texts_es import RECEIPTS

NAME = "receipts"
PREFIX = "rc_"


async def _handle(ctx: ModuleContext, msg: InboundMessage) -> None:
    """Nothing is sent yet that a press could answer."""


def build(erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:  # noqa: ARG001  # ModuleFactory
    """Return the receipts module.

    Raises:
        ModuleOff: ``expenses`` is not enabled (R-U2).
    """
    if "expenses" not in erp.enabled:
        raise ModuleOff("expenses is not enabled")
    return Module(
        name=NAME,
        area=RECEIPTS_AREA,
        title=AREA_TITLES[RECEIPTS_AREA],
        commands=(),
        button_prefix=PREFIX,
        handle=_handle,
        catalog=RECEIPTS,
        take_claim=claims.add,
    )
