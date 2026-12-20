"""Taking the statement mails of the company mailbox, and the rows they wait in (R-G50, R-G51)."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import Button
from invoicebot.kernel import store as kernel_store
from invoicebot.kernel.live_settings import LiveSection
from invoicebot.kernel.log import error_where
from invoicebot.kernel.mail import CompanyMail, ReadMail
from invoicebot.kernel.registry import Focus, MailSend, TaskContext, TaskDegraded
from invoicebot.kernel.storage import SignInNeeded, StorageRefused, StorageUnavailable
from invoicebot.kernel.texts import LiveTexts
from invoicebot.modules.bank import ids, intake, store
from invoicebot.modules.bank.settings import BankSettings

logger = logging.getLogger(__name__)

_IGNORED_LABELS = frozenset({"SPAM", "TRASH"})
_MAX_ATTEMPTS = 5
_NOT_A_STATEMENT = "BA-036"
_GAVE_UP = "BA-038"
_OUTCOMES = intake.Outcomes(
    filed="BA-032",
    filed_all="BA-033",
    already="BA-034",
    locked="BA-035",
    wrong_currency="BA-036",
    not_whole_month="BA-037",
)


@dataclass(frozen=True)
class BankMail:
    """Takes the statements' mails for the bank; its sends and replies are not its concern (R-G50)."""

    settings: LiveSection[BankSettings]

    async def claim(self, _task: TaskContext, conn: AsyncConnection[Any], mail: ReadMail) -> bool:
        """Take a mail from the sender, verified and carrying a PDF, and record it to file later (R-G50).

        A mail that arrived before the sender was saved is left. Nothing of the subject or body is
        read or stored.
        """
        saved = self.settings.change("bank.mail_sender")
        if saved is not None and mail.received < saved.changed_at:
            return False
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


@dataclass(frozen=True)
class MailSource:
    """A statement PDF of a waiting mail, answered to the owner and finishing the mail after its last PDF."""

    message_id: str
    received_at: datetime
    last: bool

    @property
    def outcomes(self) -> intake.Outcomes:
        """The texts a mailed statement is answered with."""
        return _OUTCOMES

    @property
    def filed_by(self) -> str:
        """What the statement row records as who filed it."""
        return "mail"

    async def context(self, task: TaskContext, conn: AsyncConnection[Any]) -> intake.Answers:
        """Answer in ``conn`` as the owner, finishing the mail's row when this is its last PDF."""
        return _MailAnswers(task, conn, self.message_id, self.last)

    async def not_statement(self, ctx: intake.Answers) -> None:
        """Say the mailed PDF is not a statement of the company's accounts (R-G52)."""
        await ctx.reply(_NOT_A_STATEMENT, record=ids.RECORD)


class _MailAnswers:
    """What answers a mailed statement: the owner hears it, and no focus is opened."""

    def __init__(self, task: TaskContext, conn: AsyncConnection[Any], message_id: str, last: bool) -> None:
        self._task = task
        self.conn = conn
        self._message_id = message_id
        self._last = last
        self.focus: Focus | None = None

    @property
    def texts(self) -> LiveTexts:
        """Every ERP text as it is sent now."""
        return self._task.texts

    async def reply(
        self, text_id: str, *, buttons: tuple[Button, ...] = (), record: str | None = None, **values: object
    ) -> None:
        """Tell the owner how the filing ended; the last PDF finishes the mail in the same transaction."""
        await self._task.notify(
            self.conn, self._task.owner, text_id, record=record, buttons=buttons, **values
        )
        await store.answer_mail_file(self.conn, self._message_id, last=self._last)

    async def notify(
        self,
        profile_id: str,
        text_id: str,
        *,
        record: str | None = None,
        buttons: tuple[Button, ...] = (),
        **values: object,
    ) -> None:
        """Queue a text to another person."""
        await self._task.notify(self.conn, profile_id, text_id, record=record, buttons=buttons, **values)

    async def audit(self, action: str, subject: str, detail: dict[str, Any]) -> None:
        """Write one audit row in this transaction, as the mail (R-K13)."""
        entry = kernel_store.AuditEntry("mail", ids.NAME, action, subject, detail)
        await kernel_store.audit(self.conn, self._task.now(), entry)

    async def set_focus(self, step: str, state: dict[str, Any]) -> None:
        """A mailed statement never moves the owner's focus."""

    async def close_focus(self) -> None:
        """A mailed statement never ends the owner's focus."""


async def file_mails(
    task: TaskContext,
    mailbox: CompanyMail,
    live: LiveSection[BankSettings],
    seams: intake.Seams,
    reading: asyncio.Lock,
    max_bytes: int,
) -> None:
    """File every statement mail waiting in the list (R-G51, R-G52).

    Each mail is downloaded and its PDFs filed one at a time under ``reading``; a PDF naming a
    statement, of at most ``max_bytes``, is a statement PDF. A sign-in or a transient
    ``StorageUnavailable`` counts as no failure and the run ends degraded; any other failure counts
    one attempt and gives up at five.

    Raises:
        TaskDegraded: a sign-in or transient storage failure happened while filing.
    """
    settings = live.current
    async with task.transaction() as conn:
        pending = await store.pending_mail_files(conn)
    degraded = False
    for row in pending:
        try:
            async with reading:
                await _file_mail(task, mailbox, settings, seams, max_bytes, row)
        except Exception as err:  # the job runner's boundary: one bad mail must not stop the ones behind it
            _log_failure(row.message_id, err)
            if _retry_without_count(err):
                degraded = True
            else:
                await _failed(task, row.message_id)
    if degraded:
        raise TaskDegraded("bank mail: the mailbox or Drive is unavailable now")


def _retry_without_count(err: BaseException) -> bool:
    """Whether ``err`` keeps the mail waiting with no failure counted: sign-in or transient storage."""
    if isinstance(err, SignInNeeded):
        return True
    return isinstance(err, StorageUnavailable) and not isinstance(err, StorageRefused)


async def _file_mail(
    task: TaskContext,
    mailbox: CompanyMail,
    settings: BankSettings,
    seams: intake.Seams,
    max_bytes: int,
    row: store.MailFile,
) -> None:
    """File the pending PDFs of one waiting mail in name order; no PDF left the owner hears BA-038."""
    found = await mailbox.attachments(row.message_id)
    pdfs = sorted(
        (file for file in found if file.name.lower().endswith(".pdf")),
        key=lambda file: file.name,
    )
    if not pdfs:
        await _say_gave_up(task, row, last=True)
        return
    remaining = pdfs[row.answered :]
    for position, file in enumerate(remaining):
        last = position == len(remaining) - 1
        if len(file.data) > max_bytes:
            await _say_gave_up(task, row, last=last)
            continue
        source = MailSource(row.message_id, row.received_at, last=last)
        await intake.file_statement(task, source, file.data, settings, seams)


async def _say_gave_up(task: TaskContext, row: store.MailFile, *, last: bool) -> None:
    """Tell the owner BA-038 for one PDF that cannot be filed, finishing the mail when it is the last."""
    source = MailSource(row.message_id, row.received_at, last=last)
    async with task.transaction() as conn:
        await (await source.context(task, conn)).reply(_GAVE_UP, record=ids.RECORD)


def _log_failure(message_id: str, err: BaseException) -> None:
    """Log a failed mail with only its message id, error type and place (R-G50)."""
    logger.warning("bank mail %s: not filed: %s at %s", message_id, type(err).__name__, error_where(err))


async def _failed(task: TaskContext, message_id: str) -> None:
    """Count one failure; at the fifth, tell the owner BA-038 and finish the mail in one transaction."""
    async with task.transaction() as conn:
        attempts = await store.fail_mail_file(conn, message_id)
        if attempts >= _MAX_ATTEMPTS:
            await task.notify(conn, task.owner, _GAVE_UP, record=ids.RECORD)
            await store.finish_mail_file(conn, message_id)
