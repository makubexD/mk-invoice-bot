"""An operation's mails: to whom a reply goes, its signature, and how a send went (R-E32, R-E33).

The addresses come from mail, so they are untrusted: the person sees every one before it is sent, and
what is sent is exactly what was shown, with nobody added.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel import store
from invoicebot.kernel.mail import CompanyMail
from invoicebot.kernel.registry import MailSend, TaskContext
from invoicebot.kernel.texts import LiveTexts
from invoicebot.modules.exports import documents, records
from invoicebot.modules.exports.audit import By
from invoicebot.modules.sales import api as sales_api

#: The newest messages of a thread that are read for its addresses.
_THREAD_READ = 30
#: The kind of the load notice's send, which starts its own thread (R-E33).
NOTICE = "notice"


@dataclass(frozen=True, slots=True)
class Addressed:
    """Who a reply goes to, and which of them no earlier message of the thread held."""

    to: tuple[str, ...]
    new: frozenset[str]


async def signed(conn: AsyncConnection[Any], texts: LiveTexts, person: str, text: str) -> str:
    """``text`` ending with EM-210 and the name of who sends it (R-Q12)."""
    names = {p.profile_id: p.display_name for p in await store.list_people(conn)}
    return f"{text}\n\n{texts['EM-210'].format(sender=names.get(person, ''))}".rstrip()


async def addressed(mailbox: CompanyMail, thread_id: str, company: str) -> Addressed | None:
    """The sender and recipients of the thread's last message from outside, less the company.

    None when the thread has no message from outside.

    Raises:
        StorageUnavailable: the mailbox cannot be read now.
    """
    held = (await mailbox.thread_messages(thread_id))[-_THREAD_READ:]
    mails = [mail for message_id in held if (mail := await mailbox.read(message_id)) is not None]
    outside = [i for i, mail in enumerate(mails) if not (mail.sent or mail.report)]
    outside = [i for i in outside if mails[i].sender != company]
    if not outside:
        return None
    last = mails[outside[-1]]
    to = tuple(a for a in dict.fromkeys((last.sender, *last.recipients)) if a and a != company)
    earlier = mails[: outside[-1]]
    seen = {a for mail in earlier for a in (mail.sender, *mail.recipients)}
    return Addressed(to, frozenset(to) - seen if earlier else frozenset())


def record_of(operation_id: int, kind: str, with_documents: bool) -> str:
    """What the kernel keeps of a send: the operation first, as for a thread."""
    return f"{operation_id}:{kind}:{int(with_documents)}"


def operation_of(record: str) -> int:
    """The operation of a send's or a thread's record."""
    return int(record.partition(":")[0])


async def sent(task: TaskContext, conn: AsyncConnection[Any], send: MailSend) -> None:
    """The mail left: note what "Ya lo envié" would have, and EM-078.

    Documents that went with it close the versions (R-E20).
    """
    operation = await records.get_operation(conn, operation_of(send.record), lock=True)
    if operation is None:
        return
    await _noted(task, conn, operation, send)
    await task.notify(conn, send.sent_by, "EM-078", record=operation.number)


async def _noted(
    task: TaskContext, conn: AsyncConnection[Any], operation: records.Operation, send: MailSend
) -> None:
    _, kind, with_documents = send.record.split(":")
    at = task.now()
    by = By(send.sent_by, at)
    if kind == NOTICE:
        await records.answer_notice(conn, by, operation, told=True)
        return
    noted = await documents.get(conn, operation.id)
    if with_documents == "1" and noted.unsent:
        await documents.save(conn, by, operation, {"sent_at": at, "sent_by": send.sent_by})
        await sales_api.close_versions(conn, sales_api.By(send.sent_by, at), operation.quote_id)
    if kind == "bl_fix" and noted.bl_approved_at is None:
        await documents.save(conn, by, operation, {"bl_asked_at": at})


async def not_delivered(task: TaskContext, conn: AsyncConnection[Any], send: MailSend) -> None:
    """EM-079 to who pressed "Enviar": the send failed or came back."""
    if (operation := await records.get_operation(conn, operation_of(send.record))) is not None:
        await task.notify(conn, send.sent_by, "EM-079", record=operation.number)
