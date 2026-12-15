"""An operation's mails: to whom a reply goes, its signature, and how a send went (R-E32, R-E33).

The addresses come from mail, so they are untrusted: the person sees every one before it is sent, and
what is sent is exactly what was shown, with nobody added.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel import store
from invoicebot.kernel.mail import CompanyMail
from invoicebot.kernel.registry import MailSend, TaskContext
from invoicebot.kernel.texts import LiveTexts
from invoicebot.modules.exports import documents, letters, records
from invoicebot.modules.exports.audit import By
from invoicebot.modules.sales import api as sales_api

#: The newest messages of a thread that count for its addresses.
_THREAD_READ = 30
#: Mail Gmail set aside, or a person threw away, says nothing about who is in the thread.
_SET_ASIDE = frozenset({"SPAM", "TRASH"})
#: The kind of the load notice's send, which starts its own thread (R-E33).
NOTICE = "notice"


@dataclass(frozen=True, slots=True)
class Addressed:
    """Who a reply goes to, which of them are new, and whether their source is verified."""

    to: tuple[str, ...]
    new: frozenset[str]
    verified: bool


async def signed(conn: AsyncConnection[Any], texts: LiveTexts, person: str, text: str) -> str:
    """``text`` ending with EM-210 and the name of who sends it (R-Q12)."""
    names = {p.profile_id: p.display_name for p in await store.list_people(conn)}
    return f"{text}\n\n{texts['EM-210'].format(sender=names.get(person, ''))}".rstrip()


async def addressed(
    mailbox: CompanyMail,
    thread_id: str,
    company: str,
    ours: Collection[str],
    forwarders: Collection[str],
) -> Addressed | None:
    """The sender and recipients of the thread's last message from outside, less the company.

    ``ours`` are the Personas e-mails: a message from one of them, such as a reply to the copy the
    sender gets (R-Q14), is not from outside, and they are not addressed.

    ``forwarders`` are the addresses the admin listed: known without the company having written to them.

    None when the thread has no message from outside.

    Raises:
        StorageUnavailable: the mailbox cannot be read now.
    """
    held = (await mailbox.thread_headers(thread_id))[-_THREAD_READ:]
    mails = [mail for mail in held if not _SET_ASIDE.intersection(mail.labels)]
    outside = [i for i, mail in enumerate(mails) if not (mail.sent or mail.report)]
    outside = [i for i in outside if mails[i].sender != company and mails[i].sender.lower() not in ours]
    if not outside:
        return None
    last = mails[outside[-1]]
    to = tuple(
        a
        for a in dict.fromkeys((last.sender, *last.recipients))
        if a and a != company and a.lower() not in ours
    )
    earlier = mails[: outside[-1]]
    # Only what the company wrote makes an address known: a verified mail proves who wrote it, not trust.
    known = (mail for mail in earlier if mail.sent)
    seen = {a for mail in known for a in (mail.sender, *mail.recipients)} | set(forwarders)
    return Addressed(to, frozenset(to) - seen if earlier else frozenset(), last.verified)


def record_of(operation_id: int, kind: str, carried: int) -> str:
    """What the kernel keeps of a send: the operation first, as for a thread.

    ``carried`` is :func:`letters.stamp` of the list that goes with it, 0 without documents.
    """
    return f"{operation_id}:{kind}:{carried}"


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
    _, kind, carried = send.record.split(":")
    at = task.now()
    by = By(send.sent_by, at)
    if kind == NOTICE:
        await records.answer_notice(conn, by, operation, told=True)
        return
    noted = await documents.get(conn, operation.id)
    # A list redone while the mail waited is still to be sent.
    if carried != "0" and noted.unsent and carried == str(letters.stamp(noted)):
        await documents.save(conn, by, operation, {"sent_at": at, "sent_by": send.sent_by})
        # shortcut: versions stay open while a version's mail is on its way (R-E20); the next
        # documents sent close them.
        if not await sales_api.sending(conn, operation.quote_id):
            await sales_api.close_versions(conn, sales_api.By(send.sent_by, at), operation.quote_id)
    if kind == "bl_fix" and noted.bl_approved_at is None:
        await documents.save(conn, by, operation, {"bl_asked_at": at})


async def bounced(
    task: TaskContext, conn: AsyncConnection[Any], send: MailSend, forwarders: Collection[str]
) -> None:
    """The mail came back: what it told is offered again, and EM-079.

    A report that names only Personas addresses, the sender's own copy (R-Q14), changes nothing and
    tells no one: the mail reached its recipients.
    """
    ours = await store.people_emails(conn)
    if send.failed_to and all(a.lower() in ours for a in send.failed_to):
        return
    operation = await records.get_operation(conn, operation_of(send.record), lock=True)
    if operation is not None:
        by = By(send.sent_by, task.now())
        _, kind, carried = send.record.split(":")
        # A report that names only copied addresses says the forwarder has the documents.
        missed = not send.failed_to or any(a in forwarders for a in send.failed_to)
        if kind == NOTICE:
            await records.reopen_notice(conn, by, operation)
        elif carried != "0" and missed and operation.state == "open":
            await _unsend(conn, by, operation, carried)
    await not_delivered(task, conn, send)


async def _unsend(conn: AsyncConnection[Any], by: By, operation: records.Operation, carried: str) -> None:
    """Mark the list and the invoice to be sent again (R-E32, E-D484).

    A list made since is waiting already, and the quotation's versions stay closed.
    """
    noted = await documents.get(conn, operation.id)
    if noted.sent_at is not None and carried == str(letters.stamp(noted)):
        await documents.save(conn, by, operation, {"sent_at": None, "sent_by": None})


async def not_delivered(task: TaskContext, conn: AsyncConnection[Any], send: MailSend) -> None:
    """EM-079 to who pressed "Enviar": the send failed or came back."""
    if (operation := await records.get_operation(conn, operation_of(send.record))) is not None:
        await task.notify(conn, send.sent_by, send.held_text or "EM-079", record=operation.number)
