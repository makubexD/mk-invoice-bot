"""The bank module's chat screens: what is missing, the folder and the step that waits for statements."""

from __future__ import annotations

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.storage import Folders
from invoicebot.modules.bank import coverage, ids
from invoicebot.modules.bank.reminder import status_message
from invoicebot.modules.bank.settings import BankSettings
from invoicebot.modules.bank.texts_es import FOLDER

_FOLDER_LINK = "https://drive.google.com/drive/folders/{folder_id}"


class BankHandler:
    """Answers the ``ban_`` buttons and what a person sends while the bank waits for statements."""

    def __init__(self, settings: BankSettings, folders: Folders) -> None:
        self._settings = settings
        self._folders = folders

    async def __call__(self, ctx: ModuleContext, msg: InboundMessage) -> None:
        """Handle one claimed message; anything not named here shows the status (R-G29, D8).

        Raises:
            StorageUnavailable: Drive failed while reading which statements are filed (R-K14).
        """
        if msg.button_id == ids.LATER:
            await _close_own_focus(ctx)  # D7: nothing is sent
        elif msg.button_id == ids.FOLDER:
            link = _FOLDER_LINK.format(folder_id=self._settings.statements_folder_id)
            await ctx.reply("BA-010", record=ids.RECORD, link=link)
        elif msg.button_id is None and msg.attachments:
            # shortcut: the statement intake is the plan's Step 15; until then no file is read.
            await ctx.reply("BA-006", record=ids.RECORD)
        else:
            await self._status(ctx)

    async def _status(self, ctx: ModuleContext) -> None:
        """Say what is missing and, if anything is, wait for the PDFs (D8)."""
        last = coverage.last_closed(ctx.now, ctx.timezone)
        gaps = await coverage.missing(ctx.conn, self._folders, self._settings, last)
        status = status_message(gaps, last, self._settings)
        if gaps:
            await ctx.set_focus(ids.WAITING, {})
        else:
            await _close_own_focus(ctx)
        buttons = (Button(id=ids.FOLDER, title=FOLDER),)
        await ctx.reply(status.text_id, buttons=buttons, record=status.record, **status.values)


async def _close_own_focus(ctx: ModuleContext) -> None:
    """End the focus only when it is the bank's; another module's conversation stays (D7)."""
    if ctx.focus is not None and ctx.focus.module == ids.NAME:
        await ctx.close_focus()
