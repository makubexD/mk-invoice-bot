"""A reply to everyone in an operation's booking thread: to whom, what, and how it went (R-E32).

The addresses come from mail, so they are untrusted: the person sees every one before it is sent, and
what is sent is exactly what was shown, with nobody added.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel.mail import CompanyMail
from invoicebot.kernel.registry import MailSend, TaskContext
from invoicebot.kernel.texts import LiveTexts
from invoicebot.modules.exports import documents, packing_file, records
from invoicebot.modules.exports.audit import By
from invoicebot.modules.sales import api as sales_api

#: The newest messages of a thread that are read for its addresses.
_THREAD_READ = 30
# shortcut: the newest invoices and notes only, as the by-hand screen lists.
_ISSUED = 4
#: The mails by their button; those of the BL approval are the admin's.
KINDS = ("documents", "bl_ok")
APPROVALS = frozenset({"bl_ok"})


@dataclass(frozen=True, slots=True)
class Addressed:
    """Who a reply goes to, and which of them no earlier message of the thread held."""

    to: tuple[str, ...]
    new: frozenset[str]


@dataclass(frozen=True, slots=True)
class Letter:
    """A mail that is due: its text, its files, and whether sending it sends the documents."""

    text: str
    files: tuple[records.File, ...]
    documents: bool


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


def invoice_number(filed: list[records.File]) -> str:
    """The newest invoice's number among ``filed``; empty when none was noted."""
    return next((f.doc for f in reversed(filed) if f.kind == "invoice" and f.doc is not None), "")


def outgoing(filed: list[records.File]) -> tuple[records.File, ...]:
    """The packing list and the invoices and credit notes that go to the forwarder (R-E26)."""
    packing = [f for f in filed if f.kind == packing_file.KIND][-1:]
    issued = [f for f in filed if f.kind in ("invoice", "credit_note") and f.doc is not None]
    return (*packing, *issued[-_ISSUED:])


async def letter(
    conn: AsyncConnection[Any], texts: LiveTexts, operation: records.Operation, kind: str
) -> Letter | None:
    """The mail ``kind`` of the operation, or None while it is not due."""
    noted = await documents.get(conn, operation.id)
    ready = noted.packing_list_at is not None and noted.invoice_ok_at is not None and noted.unsent
    if kind == "documents" and not ready:
        return None
    if kind == "bl_ok" and noted.bl_approved_at is None:
        return None
    if not ready:
        return Letter(texts["EM-204"], (), False)
    filed = await records.files_of(conn, operation.id)
    text = texts["EM-203" if kind == "documents" else "EM-205"].format(doc=invoice_number(filed))
    return Letter(text, outgoing(filed), True)


def record_of(operation_id: int, kind: str, with_documents: bool) -> str:
    """What the kernel keeps of a send: the operation first, as for a thread."""
    return f"{operation_id}:{kind}:{int(with_documents)}"


def operation_of(record: str) -> int:
    """The operation of a send's or a thread's record."""
    return int(record.partition(":")[0])


async def sent(task: TaskContext, conn: AsyncConnection[Any], send: MailSend) -> None:
    """The mail left: documents that went with it are marked sent (R-E20), and EM-078."""
    operation = await records.get_operation(conn, operation_of(send.record), lock=True)
    if operation is None:
        return
    if send.record.endswith(":1") and (await documents.get(conn, operation.id)).unsent:
        at = task.now()
        changes = {"sent_at": at, "sent_by": send.sent_by}
        await documents.save(conn, By(send.sent_by, at), operation, changes)
        await sales_api.close_versions(conn, sales_api.By(send.sent_by, at), operation.quote_id)
    await task.notify(conn, send.sent_by, "EM-078", record=operation.number)


async def not_delivered(task: TaskContext, conn: AsyncConnection[Any], send: MailSend) -> None:
    """EM-079 to who pressed "Enviar": the send failed or came back."""
    if (operation := await records.get_operation(conn, operation_of(send.record))) is not None:
        await task.notify(conn, send.sent_by, "EM-079", record=operation.number)
