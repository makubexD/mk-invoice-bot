"""The bank module's chat screens: what is missing, the folder and the step that waits for statements."""

from __future__ import annotations

import asyncio

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.live_settings import LiveSection
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.bank import coverage, ids, intake
from invoicebot.modules.bank.reminder import status_message
from invoicebot.modules.bank.settings import BankSettings
from invoicebot.modules.bank.texts_es import FOLDER

_FOLDER_LINK = "https://drive.google.com/drive/folders/{folder_id}"


class BankHandler:
    """Answers the ``ban_`` buttons and what a person sends while the bank waits for statements."""

    def __init__(self, settings: LiveSection[BankSettings], seams: intake.Seams) -> None:
        self._settings = settings
        self._seams = seams
        self._reading = asyncio.Lock()

    async def __call__(self, ctx: ModuleContext, msg: InboundMessage) -> None:
        """Handle one claimed message; anything not named here shows the status (R-G29, D8).

        Raises:
            StorageUnavailable: Drive failed while listing; the kernel answers K-001 (R-K14). A
                statement's own Drive failure is answered by its after-commit job (D10).
        """
        settings = self._settings.current  # E-D204: one message, one set of values
        if msg.button_id == ids.LATER:
            await intake.close_own_focus(ctx)  # D7: nothing is sent
        elif msg.button_id == ids.FOLDER:
            link = _FOLDER_LINK.format(folder_id=settings.statements_folder_id)
            await ctx.reply("BA-010", record=ids.RECORD, link=link)
        elif msg.button_id is None and msg.attachments:
            await intake.take_statement(ctx, msg, settings, self._seams, self._reading)
        else:
            await self._status(ctx, settings)

    async def _status(self, ctx: ModuleContext, settings: BankSettings) -> None:
        """Say what is missing and, if anything is missing or unrecorded, wait for the PDFs (D8)."""
        last = coverage.last_closed(ctx.now, ctx.timezone)
        gaps = await coverage.missing(ctx.conn, self._seams.folders, settings, last)
        status = status_message(ctx.texts, gaps, last, settings)
        # E-D670: a month only in Drive has no totals yet; its PDF is still taken, so the step stays open.
        unrecorded = await coverage.missing(ctx.conn, self._seams.folders, settings, last, drive_counts=False)
        if gaps or unrecorded:
            await ctx.set_focus(ids.WAITING, {})
        else:
            await intake.close_own_focus(ctx)
        buttons = (Button(id=ids.FOLDER, title=ctx.texts[FOLDER]),)
        await ctx.reply(status.text_id, buttons=buttons, record=status.record, **status.values)
