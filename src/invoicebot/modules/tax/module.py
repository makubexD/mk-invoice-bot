"""The tax module as the kernel registers it (R-TX1). Only the admin is answered."""

from __future__ import annotations

from dataclasses import dataclass

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.live_settings import FILES, SCHEDULES, FolderKind, LiveSection, Setting, TextKind
from invoicebot.kernel.registry import FileSteps, Focus, MenuEntry, Module, ModuleContext, ModuleOff
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.tax import (  # noqa: F401  imports register their screens
    api,
    ids,
    screens,
    screens_files,
    screens_pay,
    screens_refunds,
    texts_es,
)
from invoicebot.modules.tax.settings import TaxSettings
from invoicebot.modules.tax.summary import TaxSummary

NAME = ids.NAME


def _no_record(_focus: Focus) -> str | None:
    """A tax file joins no record: the month and its kind live in the focus state."""
    return None


@dataclass(frozen=True)
class Handler:
    """The tax module's handler, holding the seams its screens need."""

    seams: screens.Seams

    async def __call__(self, ctx: ModuleContext, msg: InboundMessage) -> None:
        """Open the pressed screen, or open the home."""
        await screens.TABLE.dispatch(ctx, self.seams, msg, ids.COMMAND)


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
    media = deps.media
    settings = LiveSection(
        erp.modules["tax"],
        TaxSettings.model_validate,
        (
            Setting("tax.folder_id", FILES, "IM-060", FolderKind(folders.look)),
            Setting("tax.first_month", SCHEDULES, "IM-061", TextKind(max_chars=7), "IM-062"),
        ),
    )
    if isinstance(deps, ModuleDeps):
        deps.tax_seams.held = api.Seams(settings, folders)
    return Module(
        name=NAME,
        area=ids.AREA,
        title=texts_es.TAX.title,
        commands=(MenuEntry(ids.COMMAND, "IM-101"),),
        button_prefix=ids.PREFIX,
        handle=Handler(screens.Seams(settings, folders, media)),
        catalog=texts_es.TAX,
        settings=settings,
        summary=TaxSummary(),
        files=FileSteps(frozenset({screens_files.FILE_STEP}), _no_record, screens_files.FILE_STEP),
        text_steps=frozenset({screens_files.AMOUNT_STEP, screens_refunds.REFUND_STEP}),
        ask_steps=frozenset(
            {screens_files.FILE_STEP, screens_files.AMOUNT_STEP, screens_refunds.REFUND_STEP}
        ),
    )
