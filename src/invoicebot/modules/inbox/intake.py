"""Keep the mail nobody else took (R-I2), in words made plain (R-I5). The bot does nothing to it (R-I4)."""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel import shown
from invoicebot.kernel.mail import ReadMail
from invoicebot.kernel.mail_address import is_mail_address
from invoicebot.kernel.registry import MailSend, TaskContext
from invoicebot.modules.inbox import records, vouch

_SUBJECT_MAX = 80
_SNIPPET_MAX = 160
_FILE_MAX = 40
_FILES_SHOWN = 5
#: The most To and Cc addresses kept with a mail; cutting the company's own off only asks (R-G81).
_RECIPIENTS_KEPT = 50


def has_pdf(mail: ReadMail) -> bool:
    """Whether a file of the mail is named like a PDF (R-I14)."""
    return any(name.lower().endswith(".pdf") for name in mail.attachment_names)


def entry_of(mail: ReadMail) -> records.NewEntry:
    """What is kept of ``mail``; a sender that is not one plain address is kept as none."""
    # PDFs first, so the invoice question (R-I12) still sees the mail's PDF when it has many attachments.
    ordered = sorted(mail.attachment_names, key=lambda name: not name.lower().endswith(".pdf"))
    names = [shown.file_name(name, _FILE_MAX) for name in ordered[:_FILES_SHOWN]]
    return records.NewEntry(
        message_id=mail.id,
        thread_id=mail.thread_id,
        sender=mail.sender if is_mail_address(mail.sender) else "",
        subject=shown.line(mail.subject, _SUBJECT_MAX),
        snippet=shown.line(mail.snippet, _SNIPPET_MAX),
        files=", ".join(name for name in names if name),
        verified=mail.verified,
        unproven=bool(mail.unproven) and not mail.verified,
        received_at=mail.received,
        oversized=mail.oversized,
        recipients=list(mail.plain_recipients[:_RECIPIENTS_KEPT]),
    )


class Intake:
    """The inbox's mail handler: a keeper of leftovers, which sends no mail and has no thread.

    With ``scan`` on it also marks a vouched, not oversized mail that has a PDF for the scan (R-I14); the
    keep itself does no I/O.
    """

    def __init__(self, *, scan: bool = False) -> None:
        self._scan = scan

    async def keep(self, task: TaskContext, conn: AsyncConnection[Any], mail: ReadMail) -> bool:
        """Keep the message unless its sender is ignored (R-I3).

        With the scan on, a listed sender's PDF mail the mailbox could not verify is also asked about, once
        (R-I23): the only time the inbox speaks.
        """
        scan = self._scan and mail.verified and not mail.oversized and has_pdf(mail)
        kept = await records.keep(conn, entry_of(mail), scan=scan)
        if (
            kept
            and self._scan
            and mail.unproven
            and not mail.verified
            and not mail.oversized
            and has_pdf(mail)
        ):
            await vouch.ask(task, conn, mail.id)
        return kept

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
