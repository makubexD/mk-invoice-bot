"""The bank module's chat screens: what is missing, the folder, closing a month and the step that waits."""

from __future__ import annotations

import asyncio

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.live_settings import LiveSection
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.bank import closing, coverage, ids, intake, store
from invoicebot.modules.bank.reminder import status_message
from invoicebot.modules.bank.settings import BankSettings
from invoicebot.modules.bank.texts_es import EXIT, FOLDER
from invoicebot.modules.bank.texts_es import PENDING as PENDING_TEXT

_FOLDER_LINK = "https://drive.google.com/drive/folders/{folder_id}"


class BankHandler:
    """Answers the ``ban_`` buttons and what a person sends while the bank waits for statements."""

    def __init__(
        self,
        settings: LiveSection[BankSettings],
        seams: intake.Seams,
        reading: asyncio.Lock,
        mail_wired: bool,
    ) -> None:
        self._settings = settings
        self._seams = seams
        self._reading = reading
        self._mail_wired = mail_wired

    @property
    def reading(self) -> asyncio.Lock:
        """The lock intake, the backfill and the mail share, so one PDF is read at a time (R-G42)."""
        return self._reading

    async def __call__(self, ctx: ModuleContext, msg: InboundMessage) -> None:
        """Handle one claimed message; anything not named here shows the status (R-G29, D8).

        Raises:
            StorageUnavailable: Drive failed while listing; the kernel answers K-001 (R-K14). A
                statement's own Drive failure is answered by its after-commit job (D10).
        """
        settings = self._settings.current  # E-D204: one message, one set of values
        if msg.button_id in (ids.LATER, ids.EXIT):
            await intake.close_own_focus(ctx)  # D7: nothing is sent
        elif msg.button_id == ids.FOLDER:
            link = _FOLDER_LINK.format(folder_id=settings.statements_folder_id)
            await ctx.reply("BA-010", record=ids.RECORD, link=link)
        elif msg.button_id is None and msg.attachments:
            await intake.take_statement(ctx, msg, settings, self._seams, self._reading)
        elif msg.button_id is not None and await self._closing(ctx, settings, msg.button_id):
            return
        else:
            await self._status(ctx, settings)

    async def _closing(self, ctx: ModuleContext, settings: BankSettings, button_id: str) -> bool:
        """Handle a closing-screen button; return ``False`` when the status is wanted."""
        folders = self._seams.folders
        if button_id == ids.CONFIRM:
            return await closing.confirm(ctx, settings, folders)
        if button_id == ids.BACK:
            return False
        if button_id.startswith(ids.PICK):
            return await closing.pick(ctx, settings, folders, button_id.removeprefix(ids.PICK))
        if button_id.startswith(ids.YES):
            return await closing.yes(ctx, settings, folders, button_id)
        return False

    async def _status(self, ctx: ModuleContext, settings: BankSettings) -> None:
        """Say what is missing and, if anything is missing or unrecorded, wait for the PDFs (D8)."""
        last = coverage.last_closed(ctx.now, ctx.timezone)
        gaps = await coverage.missing(ctx.conn, self._seams.folders, settings, last)
        # E-D670: a last month only in Drive has no totals; its PDF is still taken, so the step stays open.
        unrecorded = await coverage.unrecorded(ctx.conn, settings, last)
        status = status_message(ctx.texts, gaps, last, settings, unrecorded, mail_wired=self._mail_wired)
        waiting = bool(gaps or unrecorded)
        if waiting:
            await ctx.set_focus(ids.WAITING, {})
        else:
            await intake.close_own_focus(ctx)
        folder = Button(id=ids.FOLDER, title=ctx.texts[FOLDER])
        pending = await self._pending_button(ctx)
        buttons: tuple[Button, ...] = (folder,) if pending is None else (pending, folder)
        if waiting:
            buttons += (Button(id=ids.EXIT, title=ctx.texts[EXIT]),)
        await ctx.reply(status.text_id, buttons=buttons, record=status.record, **status.values)

    async def _pending_button(self, ctx: ModuleContext) -> Button | None:
        """The pending list button with its count, or ``None`` (R-G45, E-D742)."""
        if not ctx.module_on("expenses") or ids.GASTOS not in ctx.areas:
            return None
        count = len(await store.open_lines(ctx.conn))
        if count == 0:
            return None
        return Button(id=ids.PENDING, title=ctx.texts[PENDING_TEXT].format(n=count))
