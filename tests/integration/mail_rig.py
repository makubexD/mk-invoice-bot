"""A company mailbox kept in memory and a module that writes down what the kernel tells it.

The mailbox behaves as the spike showed (E-D352): a sent draft is a new message with the ``SENT``
label, and the draft's own message is gone.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from itertools import count
from typing import Any

from code_key import CODE_KEY
from psycopg import AsyncConnection

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.context import DEFAULT_CHANNEL, KernelServices
from invoicebot.kernel.daily import KernelTaskContext
from invoicebot.kernel.files import MediaFile
from invoicebot.kernel.mail import (
    DraftGone,
    EveryFile,
    HistoryGone,
    MailDraft,
    NewMail,
    ReadMail,
    SavedDraft,
    SentMail,
)
from invoicebot.kernel.menu import MenuSlot
from invoicebot.kernel.people import DbSenders
from invoicebot.kernel.registry import MailSend, MenuEntry, Module, ModuleContext, Registry, TaskContext
from invoicebot.kernel.texts import Catalog
from invoicebot.store.db import Pool

_ids = count(1)


@dataclass
class FakeMail:
    """The ``CompanyMail`` port; ``fail[method]`` holds the errors its next calls raise."""

    messages: dict[str, ReadMail] = field(default_factory=dict)
    files: dict[str, tuple[MediaFile, ...]] = field(default_factory=dict)
    #: The messages ``every_file`` cannot say it read to the end.
    incomplete: set[str] = field(default_factory=set)
    drafts: dict[str, tuple[MailDraft, str, str]] = field(default_factory=dict)
    sent: list[MailDraft] = field(default_factory=list)
    history: list[str] = field(default_factory=list)
    message_ids: dict[str, str] = field(default_factory=dict)
    fail: dict[str, list[Exception]] = field(default_factory=dict)
    #: A send that leaves and whose answer is lost.
    lose_answer: list[Exception] = field(default_factory=list)
    gone_cursor: bool = False
    #: The sender lists ``search_from`` was asked with, one per call.
    listed_from: list[tuple[str, ...]] = field(default_factory=list)
    searches: list[tuple[str, datetime | None, str | None]] = field(default_factory=list)

    def _raise(self, method: str) -> None:
        if self.fail.get(method):
            raise self.fail[method].pop(0)

    async def attachments(self, message_id: str, *, inline: bool = False) -> tuple[MediaFile, ...]:
        self._raise("attachments")
        return self.files.get(message_id, ())

    def add(self, thread_id: str, *labels: str, received: datetime | None = None, **fields: Any) -> ReadMail:
        message_id = f"m{next(_ids)}"
        mail = ReadMail(
            message_id, thread_id, frozenset(labels or ("INBOX",)), received or datetime.now(UTC), **fields
        )
        self.messages[message_id] = mail
        self.history.append(message_id)
        return mail

    async def save_draft(self, draft: MailDraft, send_id: str, draft_id: str | None = None) -> SavedDraft:
        self._raise("save_draft")
        if draft_id is not None:
            if draft_id not in self.drafts:
                raise DraftGone
            self.messages.pop(self.drafts[draft_id][2], None)
        thread_id = draft.thread_id or f"t{next(_ids)}"
        new_id = draft_id or f"r{next(_ids)}"
        self.drafts[new_id] = (draft, send_id, self.add(thread_id, "DRAFT", send_id=send_id).id)
        return SavedDraft(new_id, thread_id)

    async def send_draft(self, draft_id: str) -> SentMail:
        self._raise("send_draft")
        if draft_id not in self.drafts:
            raise DraftGone
        draft, send_id, draft_message = self.drafts.pop(draft_id)
        thread_id = self.messages.pop(draft_message).thread_id
        mail = self.add(thread_id, "SENT", send_id=send_id)
        self.message_ids[f"<{mail.id}@mail.example.com>"] = send_id
        self.sent.append(draft)
        if self.lose_answer:
            raise self.lose_answer.pop(0)
        return SentMail(mail.id, thread_id)

    async def find_sent(self, send_id: str, since: datetime | None, thread_id: str | None) -> SentMail | None:
        self._raise("find_sent")
        self.searches.append((send_id, since, thread_id))
        for mail in self.messages.values():
            if mail.sent and mail.send_id == send_id:
                return SentMail(mail.id, mail.thread_id)
        return None

    async def send_id_of(self, thread_id: str, message_id_header: str) -> str:
        self._raise("send_id_of")
        return self.message_ids.get(message_id_header, "")

    async def thread_messages(self, thread_id: str) -> tuple[str, ...]:
        self._raise("thread_messages")
        found = self.messages.values()
        return tuple(m.id for m in found if m.thread_id == thread_id and "DRAFT" not in m.labels)

    async def thread_headers(self, thread_id: str) -> tuple[ReadMail, ...]:
        self._raise("thread_headers")
        found = self.messages.values()
        return tuple(m for m in found if m.thread_id == thread_id and "DRAFT" not in m.labels)

    async def read(self, message_id: str) -> ReadMail | None:
        self._raise("read")
        return self.messages.get(message_id)

    async def every_file(self, message_id: str) -> EveryFile:
        self._raise("every_file")
        return EveryFile(self.files.get(message_id, ()), message_id not in self.incomplete)

    async def cursor_now(self) -> str:
        self._raise("cursor_now")
        return str(len(self.history))

    async def new_since(self, cursor: str) -> NewMail:
        self._raise("new_since")
        if self.gone_cursor:
            self.gone_cursor = False
            raise HistoryGone
        return NewMail(tuple(self.history[int(cursor) :]), str(len(self.history)))

    async def search_since(self, day: date) -> tuple[str, ...]:
        return tuple(
            m.id
            for m in self.messages.values()
            if "DRAFT" not in m.labels and m.received.date() >= day - timedelta(days=1)
        )

    async def search_from(self, senders: tuple[str, ...], day: date) -> tuple[str, ...]:
        """The ids ``search_since`` finds whose sender the senders name; counts what it listed."""
        self.listed_from.append(senders)
        wanted = [one.lower() for one in senders]
        return tuple(
            i
            for i in await self.search_since(day)
            if any(
                self.messages[i].sender.lower() == one
                or (one.startswith("@") and self.messages[i].sender.lower().endswith(one))
                for one in wanted
            )
        )

    def labelled(self, message: ReadMail, *labels: str) -> None:
        self.messages[message.id] = replace(message, labels=frozenset(labels))


@dataclass
class Records:
    """A ``MailHandler`` that claims the unthreaded mails whose subject is in ``claims``.

    ``raises`` names the records whose message cannot be handled.
    """

    calls: list[tuple[str, str, str]] = field(default_factory=list)
    raises: set[str] = field(default_factory=set)
    claims: set[str] = field(default_factory=set)
    #: The ``held_text`` of each ``failed`` call: None for a send that failed.
    held: list[str | None] = field(default_factory=list)

    async def claim(self, task: TaskContext, conn: AsyncConnection[Any], mail: ReadMail) -> bool:
        if mail.subject not in self.claims:
            return False
        self.calls.append(("claim", mail.sender, mail.subject))
        return True

    async def sent(self, task: TaskContext, conn: AsyncConnection[Any], send: MailSend) -> None:
        self.calls.append(("sent", send.record, send.sent_by))

    async def failed(self, task: TaskContext, conn: AsyncConnection[Any], send: MailSend) -> None:
        self.calls.append(("failed", send.record, send.sent_by))
        self.held.append(send.held_text)

    async def message(
        self, task: TaskContext, conn: AsyncConnection[Any], record: str, mail: ReadMail
    ) -> None:
        if mail.subject in self.raises:
            raise RuntimeError("cannot handle")
        self.calls.append(("message", record, "gmail" if mail.sent else mail.subject))

    async def bounced(self, task: TaskContext, conn: AsyncConnection[Any], send: MailSend) -> None:
        self.calls.append(("bounced", send.record, send.sent_by))


async def _handle(ctx: ModuleContext, msg: InboundMessage) -> None:
    return None


def sales_task(pool: Pool, handler: Records) -> KernelTaskContext:
    """Return the task context of a ``sales`` module whose mail goes to ``handler``."""
    module = Module(
        "sales",
        "ventas",
        "Ventas",
        (MenuEntry("ventas", "Ventas"),),
        "ve_",
        _handle,
        Catalog("VE-", {"VE-901": "x"}),
        mail=handler,
    )
    registry = Registry.build((module,), frozenset())
    services = KernelServices(
        DbSenders(),
        lambda _id: DEFAULT_CHANNEL,
        lambda _c, _s: False,
        "UTC",
        MenuSlot(),
        settings=registry.settings,
        code_key=CODE_KEY,
        registry=registry,
    )
    return KernelTaskContext(
        pool, module, services, registry.texts, "p-mail-owner", lambda: datetime.now(UTC), timedelta(hours=1)
    )


async def clear_mail_tables(pool: Pool) -> None:
    """Empty the kernel's mail tables."""
    async with pool.connection() as conn:
        await conn.execute(
            "TRUNCATE k_mail_sends, k_mail_threads, k_mail_seen, k_mail_cursor, k_mail_failures"
        )
