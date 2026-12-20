"""Taking the statement mails of the company mailbox, and the rows they wait in (R-G50, R-G51)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel.live_settings import LiveSection
from invoicebot.kernel.mail import ReadMail
from invoicebot.kernel.registry import MailSend, TaskContext
from invoicebot.modules.bank import store
from invoicebot.modules.bank.settings import BankSettings

_IGNORED_LABELS = frozenset({"SPAM", "TRASH"})


@dataclass(frozen=True)
class BankMail:
    """Takes the statements' mails for the bank; its sends and replies are not its concern (R-G50)."""

    settings: LiveSection[BankSettings]

    async def claim(self, _task: TaskContext, conn: AsyncConnection[Any], mail: ReadMail) -> bool:
        """Take a mail from the sender, verified and carrying a PDF, and record it to file later (R-G50).

        Nothing of the subject or body is read or stored.
        """
        return await take(conn, self.settings.current, mail)

    async def sent(self, task: TaskContext, conn: AsyncConnection[Any], send: MailSend) -> None:
        """Bank keeps no record of sent mail."""

    async def failed(self, task: TaskContext, conn: AsyncConnection[Any], send: MailSend) -> None:
        """Bank keeps no record of failed mail."""

    async def message(
        self, task: TaskContext, conn: AsyncConnection[Any], record: str, mail: ReadMail
    ) -> None:
        """Bank keeps no record of a record's thread."""

    async def bounced(self, task: TaskContext, conn: AsyncConnection[Any], send: MailSend) -> None:
        """Bank keeps no record of bounced mail."""


async def take(conn: AsyncConnection[Any], settings: BankSettings, mail: ReadMail) -> bool:
    """Record ``mail`` in the waiting list when it is one of the statements' mails (R-G50).

    The mail is taken only from the configured sender, verified, not sent by us, not in spam or
    trash and with a PDF among its attachment names. The same message taken twice leaves one row.
    """
    sender = settings.mail_sender
    if not sender or mail.sender.lower() != sender:
        return False
    if not mail.verified or mail.sent or mail.labels & _IGNORED_LABELS:
        return False
    if not any(name.lower().endswith(".pdf") for name in mail.attachment_names):
        return False
    await store.add_mail_file(conn, mail.id, mail.received)
    return True
