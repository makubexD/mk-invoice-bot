"""The mail that is the module's: the forwarder's, and its operation's threads (R-E31).

Everything in a mail is untrusted. Nothing is linked by guess: a mail takes an operation by itself only
when a verified sender names that operation's booking, and otherwise a person is asked.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import Button
from invoicebot.kernel.live_settings import LiveSection
from invoicebot.kernel.mail import ReadMail
from invoicebot.kernel.mail_send import register_thread
from invoicebot.kernel.registry import MailSend, TaskContext
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.exports import ids, records
from invoicebot.modules.exports.audit import By
from invoicebot.modules.exports.screens import button
from invoicebot.modules.exports.settings import ExportsSettings
from invoicebot.modules.sales import api as sales_api

#: A booking number written after the word: letters, digits and hyphens, with four digits or more.
_NAMED = re.compile(
    r"\bbooking\b[\s:#.]*(?:(?:n|nro|no|number)\b[\s:#.°º]*)?([A-Z0-9][A-Z0-9-]{4,24}[A-Z0-9])(?![A-Z0-9])",
    re.IGNORECASE,
)
_NAMED_DIGITS = 4
#: A shorter booking number is found in too much text to link by itself.
_LINKABLE_CHARS = 5
#: A WhatsApp list holds ten rows, and one is "Ninguna".
_ROWS_MAX = 9
_SUBJECT_MAX = 60


def _written(mail: ReadMail) -> str:
    return "\n".join((mail.subject, mail.body, mail.html_text, *mail.attachment_names))


def _mentions(text: str, booking: str) -> bool:
    """Whether ``booking`` is written as a whole token, not inside a longer one."""
    if len(booking) < _LINKABLE_CHARS:
        return False
    whole = rf"(?<![A-Za-z0-9]){re.escape(booking)}(?![A-Za-z0-9])"
    return re.search(whole, text, re.IGNORECASE) is not None


def _booking_in(text: str) -> str | None:
    found = (m.group(1) for m in _NAMED.finditer(text))
    return next((b.upper() for b in found if sum(c.isdigit() for c in b) >= _NAMED_DIGITS), None)


async def link(
    conn: AsyncConnection[Any], by: By, operation: records.Operation, mail: records.MailRow
) -> None:
    """Give the asked mail's thread to the operation, and the booking shown if it had none."""
    await register_thread(conn, mail.thread_id, ids.NAME, str(operation.id))
    if mail.booking is not None and operation.booking is None:
        await records.update_operation(conn, by, operation, {"booking": mail.booking})
    await records.answer_mail(conn, by, mail.message_id, operation.id)


@dataclass(frozen=True)
class ExportsMail:
    """What exports does about mail: takes the forwarder's and asks whose it is."""

    settings: LiveSection[ExportsSettings]

    async def claim(self, task: TaskContext, conn: AsyncConnection[Any], mail: ReadMail) -> bool:
        """Take a forwarder's mail; an address on a customer card is the customer's (R-E31)."""
        if mail.sender not in self.settings.current.forwarders:
            return False
        if await catalog_api.customers_by_email(conn, frozenset({"admin"}), mail.sender):
            return False
        text = _written(mail)
        operations = await records.open_operations(conn)
        named = [o for o in operations if o.booking and _mentions(text, o.booking)]
        if len(named) == 1 and mail.verified:
            await register_thread(conn, mail.thread_id, ids.NAME, str(named[0].id))
            await records.add_mail(conn, records.MailRow(mail.id, mail.thread_id, "linked", named[0].id))
        elif not await records.thread_asked(conn, mail.thread_id):
            waiting = [*named, *(o for o in operations if o.booking is None)]
            await _ask(task, conn, mail, waiting[:_ROWS_MAX])
        return True

    async def message(
        self, task: TaskContext, conn: AsyncConnection[Any], record: str, mail: ReadMail
    ) -> None:
        """A message of an operation's thread: nothing is read from it yet."""

    async def sent(self, task: TaskContext, conn: AsyncConnection[Any], send: MailSend) -> None:
        """Exports sends no mail yet."""

    async def failed(self, task: TaskContext, conn: AsyncConnection[Any], send: MailSend) -> None:
        """Exports sends no mail yet."""

    async def bounced(self, task: TaskContext, conn: AsyncConnection[Any], send: MailSend) -> None:
        """Exports sends no mail yet."""


async def _ask(
    task: TaskContext,
    conn: AsyncConnection[Any],
    mail: ReadMail,
    waiting: Sequence[records.Operation],
) -> None:
    """EM-070 with the operations, or EM-071 to the admin with the quotations that have none."""
    booking = _booking_in(_written(mail))
    shown = booking or mail.subject[:_SUBJECT_MAX]
    values: dict[str, Any] = {"booking": shown}
    rows: list[Button]
    if waiting:
        text_id, area = "EM-070", ids.AREA
        values["sender"] = mail.sender
        rows = [button("mlink", o.number, f"{mail.id}_{o.id}") for o in waiting]
    else:
        text_id, area = "EM-071", "admin"
        sales = [s for s in await sales_api.accepted_sales(conn) if s.agreed_version is None]
        rows = [button("mnew", s.number, f"{mail.id}_{s.id}") for s in sales[:_ROWS_MAX]]
    if not rows:
        return
    await records.add_mail(conn, records.MailRow(mail.id, mail.thread_id, "ask", booking=booking))
    buttons = (*rows, button("mnone", task.texts["EM-148"], mail.id))
    for person in sorted(await task.holders(conn, area)):
        if not mail.verified:
            await task.notify(conn, person, "EM-081")
        await task.notify(conn, person, text_id, buttons=buttons, **values)
