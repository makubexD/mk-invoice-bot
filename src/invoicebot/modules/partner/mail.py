"""The partner mail handler: optional claimer of company mail, filed by operation or held (R-PD11)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import Button
from invoicebot.kernel.access import Roles
from invoicebot.kernel.mail import ReadMail
from invoicebot.kernel.registry import MailSend, TaskContext
from invoicebot.kernel.screens import ScreenTable
from invoicebot.modules.partner import ids, store, texts_es
from invoicebot.modules.sales import api as sales_api

Conn = AsyncConnection[Any]

#: Splits a subject into word-like candidates so a number inside a longer token never matches.
_SUBJECT_WORD = re.compile(r"[A-Za-z0-9-]+")


async def mail_known(conn: Conn, message_id: str) -> bool:
    """Whether ``message_id`` is already a row of ``partner_mail`` (R-PD11)."""
    return await store.mail_row(conn, message_id) is not None


def _subject_number(subject: str) -> str | None:
    """The single distinct ``OP-YYYY-NNN`` in ``subject``, or None (R-PD11)."""
    found = {
        word for word in _SUBJECT_WORD.findall(subject) if store.OPERATION_NUMBER.fullmatch(word) is not None
    }
    return found.pop() if len(found) == 1 else None


def _held_buttons(task: TaskContext, message_id: str) -> tuple[Button, ...]:
    """PD-061's operation picker and ignore buttons, carrying the mail's id (R-PD11)."""
    table: ScreenTable[object] = ScreenTable(ids.OWNER_PREFIX)
    return (
        table.button("pickop", task.texts[texts_es.PICK_OPERATION_MAIL], message_id),
        table.button("ignore", task.texts[texts_es.IGNORE], message_id),
    )


async def _match_operation(conn: Conn, company: store.Company, mail: ReadMail) -> store.Operation | None:
    """The sender company's open operation named by the mail's thread or subject, else None (R-PD11)."""
    operation = await store.operation_by_thread(conn, mail.thread_id)
    if operation is None or operation.closed:
        number = _subject_number(mail.subject)
        operation = None if number is None else await store.operation_by_number(conn, number)
    if operation is None or operation.company_id != company.id:
        return None
    return operation


@dataclass(frozen=True)
class PartnerMail:
    """Claims verified partner mail, files it on its operation or holds it for the owner (R-PD11)."""

    roles: Roles
    files_enabled: bool

    async def claim(self, task: TaskContext, conn: Conn, mail: ReadMail) -> bool:
        """Take a verified mail from an active company's address once, else leave it (R-PD11)."""
        if not self.files_enabled or not mail.verified:
            return False
        company = await store.company_by_address(conn, mail.sender)
        if company is None or await mail_known(conn, mail.id):
            return False
        await self._intake(task, conn, company, mail)
        return True

    async def incoming(self, task: TaskContext, conn: Conn, quote_id: int, mail: ReadMail) -> bool:
        """File a partner mail of a sales thread onto its quotation's operation (R-PD11).

        Returns False when it declines: no operation for the quotation, inactive company, or the
        sender is not the operation's company.
        """
        operation_id = await sales_api.quote_operation(conn, quote_id)
        operation = None if operation_id is None else await store.get_operation(conn, operation_id)
        if operation is None:
            return False
        company = await store.company_by_address(conn, mail.sender)
        if company is None or company.id != operation.company_id:
            return False
        await self._intake(task, conn, company, mail, operation)
        return True

    async def _intake(
        self,
        task: TaskContext,
        conn: Conn,
        company: store.Company,
        mail: ReadMail,
        operation: store.Operation | None = None,
    ) -> None:
        target = operation if operation is not None else await _match_operation(conn, company, mail)
        if target is not None:
            await store.file_mail(conn, mail.id, mail.thread_id, company.id, target.id)
            return
        await store.hold_mail(conn, mail.id, mail.thread_id, company.id)
        await task.notify(
            conn,
            self.roles.owner_profile,
            texts_es.INCOMING_QUOTE_UNKNOWN_OPERATION,
            buttons=_held_buttons(task, mail.id),
            company=company.name,
        )

    async def sent(self, task: TaskContext, conn: Conn, send: MailSend) -> None:
        """Nothing to do: partner sends no mail through the kernel."""

    async def failed(self, task: TaskContext, conn: Conn, send: MailSend) -> None:
        """Nothing to do: partner sends no mail through the kernel."""

    async def message(self, task: TaskContext, conn: Conn, record: str, mail: ReadMail) -> None:
        """Nothing to do: partner records are never registered to a mail thread."""

    async def bounced(self, task: TaskContext, conn: Conn, send: MailSend) -> None:
        """Nothing to do: partner sends no mail through the kernel."""
