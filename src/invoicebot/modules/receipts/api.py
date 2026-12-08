"""The receipts module: area ``recibos`` and its settings; capture does the reading and filing (R-U2).

The module has no command and no screen: a receipt user's messages go to capture through the kernel's
front door, so the only thing here is where their receipts are filed, editable in ``/admin`` "Ajustes".
"""

from __future__ import annotations

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.live_settings import FILES, FolderKind, LiveSection, Setting, SheetKind
from invoicebot.kernel.registry import AREA_TITLES, RECEIPTS_AREA, Module, ModuleContext
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.receipts import settings as receipt_settings
from invoicebot.modules.receipts.settings import ReceiptSettings
from invoicebot.modules.receipts.texts_es import FOLDER_LABEL, RECEIPTS, SHEET_LABEL

NAME = receipt_settings.NAME
PREFIX = "rc_"


async def _handle(ctx: ModuleContext, msg: InboundMessage) -> None:
    """The module sends no button, so there is nothing a press could mean."""


def build(erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:  # noqa: ARG001  # ModuleFactory
    """Return the receipts module.

    Raises:
        ValueError: Drive or Sheets is not wired, or ``modules.receipts`` is missing or bad.
    """
    if deps is None or deps.receipt_folders is None or deps.receipt_sheets is None:
        raise ValueError("receipts needs Drive folders and Sheets")
    ReceiptSettings.from_erp(erp)  # says so when the section is missing
    items = (
        Setting("receipts.folder_id", FILES, FOLDER_LABEL, FolderKind(deps.receipt_folders.look)),
        Setting(
            "receipts.sheet",
            FILES,
            SHEET_LABEL,
            SheetKind(deps.receipt_sheets.tabs, deps.receipt_folders.look),
        ),
    )
    return Module(
        name=NAME,
        area=RECEIPTS_AREA,
        title=AREA_TITLES[RECEIPTS_AREA],
        commands=(),
        button_prefix=PREFIX,
        handle=_handle,
        catalog=RECEIPTS,
        settings=LiveSection(erp.modules[NAME], ReceiptSettings.model_validate, items),
    )
