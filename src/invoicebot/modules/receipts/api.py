"""The receipts module: area ``recibos``, its settings and its tab's header (R-U2).

The module has no command and no screen: a receipt user's messages go to capture through the kernel's
front door and capture does the reading and filing. Here is only where their receipts are filed,
editable in ``/admin`` "Ajustes", and the header an empty tab needs before its first row.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.live_settings import FILES, FolderKind, LiveSection, Setting, SheetKind
from invoicebot.kernel.registry import (
    AREA_TITLES,
    RECEIPTS_AREA,
    Module,
    ModuleContext,
    ModuleOff,
    PeriodicTask,
    TaskContext,
)
from invoicebot.kernel.storage import SheetValues, StorageRefused, StorageUnavailable
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.receipts import settings as receipt_settings
from invoicebot.modules.receipts.settings import HEADER, ReceiptSettings, ReceiptSheet
from invoicebot.modules.receipts.texts_es import FOLDER_LABEL, RECEIPTS, SHEET_LABEL

NAME = receipt_settings.NAME
PREFIX = "rc_"
_HEADER_EVERY = timedelta(minutes=1)

logger = logging.getLogger(__name__)


async def _handle(ctx: ModuleContext, msg: InboundMessage) -> None:
    """The module sends no button, so there is nothing a press could mean."""


def _warn(error: StorageUnavailable) -> None:
    logger.warning("receipts header not checked: %s", type(error).__name__)


class _HeaderWriter:
    """Write the header on the receipts tab while it is empty, once per tab the settings point at."""

    def __init__(self, live: LiveSection[ReceiptSettings], sheets: SheetValues) -> None:
        self._live = live
        self._sheets = sheets
        self._settled: ReceiptSheet | None = None
        self._lock = asyncio.Lock()  # a row must not be filed between the empty check and the write

    async def tick(self, _task: TaskContext) -> None:
        """Run the check on the timer, so a new tab gets its header before any receipt."""
        try:
            await self.check()
        except StorageUnavailable as error:
            _warn(error)

    async def check(self) -> None:
        """Check the tab the settings point at now; after a Google failure, again on the next call.

        Raises:
            StorageUnavailable: Google did not answer: no row may be filed yet. A refusal that no retry
                fixes is only logged, so the delivery fails on it and records why.
        """
        async with self._lock:
            await self._check()

    async def _check(self) -> None:
        target = self._live.current.sheet
        if target == self._settled:
            return
        try:
            if await self._sheets.is_empty(target.spreadsheet_id, target.tab):
                await self._sheets.write(target.spreadsheet_id, target.tab, 1, "A", HEADER)
        except StorageRefused as error:
            _warn(error)
            return
        self._settled = target


def build(erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:  # noqa: ARG001  # ModuleFactory
    """Return the receipts module.

    Raises:
        ValueError: Drive or Sheets is not wired, or ``modules.receipts`` is missing or bad.
    """
    ReceiptSettings.from_erp(erp)  # a bad section is named before what the server lacks
    if deps is None or deps.receipt_folders is None or deps.receipt_sheets is None:
        raise ModuleOff("receipts needs Drive folders and Sheets")
    items = (
        Setting("receipts.folder_id", FILES, FOLDER_LABEL, FolderKind(deps.receipt_folders.look)),
        Setting(
            "receipts.sheet",
            FILES,
            SHEET_LABEL,
            SheetKind(deps.receipt_sheets.tabs, deps.receipt_folders.look),
        ),
    )
    live = LiveSection(erp.modules[NAME], ReceiptSettings.model_validate, items)
    header = _HeaderWriter(live, deps.receipt_sheets)
    return Module(
        name=NAME,
        area=RECEIPTS_AREA,
        title=AREA_TITLES[RECEIPTS_AREA],
        commands=(),
        button_prefix=PREFIX,
        handle=_handle,
        catalog=RECEIPTS,
        settings=live,
        periodic=(PeriodicTask("header", _HEADER_EVERY, header.tick),),
        before_filing=header.check,
    )
