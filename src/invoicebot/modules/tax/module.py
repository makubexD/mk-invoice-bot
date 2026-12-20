"""The tax module as the kernel registers it (R-TX1). Only the admin is answered."""

from __future__ import annotations

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.live_settings import FILES, SCHEDULES, FolderKind, LiveSection, Setting, TextKind
from invoicebot.kernel.registry import MenuEntry, Module, ModuleContext, ModuleOff
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.tax import ids, screens, texts_es
from invoicebot.modules.tax.settings import TaxSettings

NAME = ids.NAME


async def handle(ctx: ModuleContext, msg: InboundMessage) -> None:
    """Open the pressed screen, or give what was typed to the focus step; else open the home."""
    await screens.TABLE.dispatch(ctx, None, msg, ids.COMMAND)


def build(erp: ErpConfig, _roles: Roles, deps: ModuleDeps | None) -> Module:
    """Return the tax module, needing ``expenses`` and Drive.

    Raises:
        ModuleOff: ``expenses`` is not enabled, or the server lacks Drive or the media seam.
        ValueError: ``modules.tax`` is missing or bad.
    """
    if "expenses" not in erp.enabled:
        raise ModuleOff("expenses is not enabled", "needs", ("expenses",))
    if deps is None or deps.folders is None or deps.media is None:
        raise ModuleOff("tax needs Drive folders and the media seam")
    TaxSettings.from_erp(erp)
    folders = deps.folders
    settings = LiveSection(
        erp.modules["tax"],
        TaxSettings.model_validate,
        (
            Setting("tax.folder_id", FILES, "IM-060", FolderKind(folders.look)),
            Setting("tax.first_month", SCHEDULES, "IM-061", TextKind(max_chars=7), "IM-062"),
        ),
    )
    return Module(
        name=NAME,
        area=ids.AREA,
        title=texts_es.TAX.title,
        commands=(MenuEntry(ids.COMMAND, "IM-101"),),
        button_prefix=ids.PREFIX,
        handle=handle,
        catalog=texts_es.TAX,
        settings=settings,
    )
