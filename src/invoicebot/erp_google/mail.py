"""The ERP's mail search port, over capture's Gmail mailbox (R-G2, R-G9)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from pathlib import PurePath

from invoicebot.erp_google import storage_errors
from invoicebot.fetchers.base import MailboxError
from invoicebot.fetchers.email_inbox import Mailbox
from invoicebot.kernel.files import MediaFile
from invoicebot.kernel.mail import MailMessage
from invoicebot.kernel.storage import StorageRefused, StorageUnavailable
from invoicebot.sinks.google_api import GoogleError, GoogleTransient

_MAX_MESSAGES = 20
_MAX_FILES_PER_MESSAGE = 4
_MIME_BY_SUFFIX = {".pdf": "application/pdf", ".xml": "application/xml"}


@asynccontextmanager
async def _mail_errors() -> AsyncIterator[None]:
    """Like ``storage_errors``, for a mailbox that wraps Google's failure in ``MailboxError``."""
    async with storage_errors():
        try:
            yield
        except MailboxError as err:
            transient = isinstance(err.__cause__, GoogleTransient)
            error = StorageUnavailable if transient else StorageRefused
            raise error(type(err).__name__) from err


class GmailSearch:
    """One Google account's mailbox as the ``MailSearch`` port."""

    def __init__(self, mailbox: Mailbox, max_file_bytes: int) -> None:
        self._mailbox = mailbox
        self._max_file_bytes = max_file_bytes

    async def find(self, term: str, since: date) -> list[MailMessage]:
        """Return the newest matching messages from ``since`` that carry a usable PDF or XML."""
        found: list[MailMessage] = []
        async with _mail_errors():
            for message in await self._mailbox.search(term, _MAX_MESSAGES):
                received = message.received_at.date()
                if received < since:
                    continue
                if files := await self._files(message.id):
                    found.append(MailMessage(received, files, message.sender, message.subject))
        return found

    async def _files(self, message_id: str) -> tuple[MediaFile, ...]:
        try:
            attachments = await self._mailbox.attachments(message_id)
        except MailboxError as err:
            # With no Google failure behind it, this one message is over the mailbox's size cap:
            # skip it, so one large mail does not fail every search that matches it.
            if isinstance(err.__cause__, GoogleError):
                raise
            return ()
        wanted = [a for a in attachments if PurePath(a.name).suffix.lower() in _MIME_BY_SUFFIX]
        files: list[MediaFile] = []
        for attachment in wanted[:_MAX_FILES_PER_MESSAGE]:
            if attachment.size > self._max_file_bytes:
                continue
            try:
                data = await self._mailbox.download(message_id, attachment.id, self._max_file_bytes)
            except ValueError:  # larger than its listed size said
                continue
            mime = _MIME_BY_SUFFIX[PurePath(attachment.name).suffix.lower()]
            files.append(MediaFile(data, mime, attachment.name))
        return tuple(files)
