"""Keep the mail nobody else took (R-I2), in words made plain (R-I5). The bot does nothing to it (R-I4)."""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel import shown
from invoicebot.kernel.mail import ReadMail
from invoicebot.kernel.mail_address import is_mail_address
from invoicebot.kernel.registry import MailSend, TaskContext
from invoicebot.modules.inbox import records

_SUBJECT_MAX = 80
_SNIPPET_MAX = 160
_FILE_MAX = 40
_FILES_SHOWN = 5


def entry_of(mail: ReadMail) -> records.NewEntry:
    """What is kept of ``mail``; a sender that is not one plain address is kept as none."""
    # PDFs first, so the invoice question (R-I12) still sees the mail's PDF when it has many attachments.
    ordered = sorted(mail.attachment_names, key=lambda name: not name.lower().endswith(".pdf"))
    # A comma in a name would split it in two where the list is read back, so it becomes a look-alike.
    names = [shown.file_name(name, _FILE_MAX).replace(",", "‚") for name in ordered[:_FILES_SHOWN]]
    return records.NewEntry(
        message_id=mail.id,
        thread_id=mail.thread_id,
        sender=mail.sender if is_mail_address(mail.sender) else "",
        subject=shown.line(mail.subject, _SUBJECT_MAX),
        snippet=shown.line(mail.snippet, _SNIPPET_MAX),
        files=", ".join(name for name in names if name),
        verified=mail.verified,
        received_at=mail.received,
    )


class Intake:
    """The inbox's mail handler: a keeper of leftovers, which sends nothing and has no thread."""

    async def keep(self, task: TaskContext, conn: AsyncConnection[Any], mail: ReadMail) -> bool:
        """Keep the message unless its sender is ignored (R-I3)."""
        del task  # the port's signature; the inbox notifies nobody (R-I4)
        return await records.keep(conn, entry_of(mail))

    async def sent(self, task: TaskContext, conn: AsyncConnection[Any], send: MailSend) -> None:
        """The inbox sends no mail."""

    async def failed(self, task: TaskContext, conn: AsyncConnection[Any], send: MailSend) -> None:
        """The inbox sends no mail."""

    async def message(
        self, task: TaskContext, conn: AsyncConnection[Any], record: str, mail: ReadMail
    ) -> None:
        """The inbox registers no thread."""

    async def bounced(self, task: TaskContext, conn: AsyncConnection[Any], send: MailSend) -> None:
        """The inbox sends no mail."""
