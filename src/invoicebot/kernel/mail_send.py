"""Send a module's mail once (R-Q9, E-D180): the row first, then the draft, then the send.

A retry looks the send up before anything else, and only ever sends the draft it already saved or one
it saves because none was, so a mail never leaves twice. ``next_try_at`` is a lease: whoever tries a
row holds it, and the sweep takes it only when the lease has run out.
"""

from __future__ import annotations

import asyncio
import base64
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from typing import Any
from uuid import uuid4

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from invoicebot.kernel.config import MailConfig
from invoicebot.kernel.files import MediaFile
from invoicebot.kernel.mail import CompanyMail, DraftGone, MailDraft, SentMail
from invoicebot.kernel.registry import MailHandler, MailSend, TaskContext
from invoicebot.kernel.storage import StorageRefused, StorageUnavailable
from invoicebot.kernel.texts_es import SEND_NOT_LISTED, SEND_OFF
from invoicebot.logging import error_where
from invoicebot.queue.retry import backoff_minutes

logger = logging.getLogger(__name__)

#: Attempts before a send is given up: with the queue's delays, about half an hour of them.
MAX_ATTEMPTS = 5
#: One attempt's deadline, well inside the lease, so two attempts of a row never overlap.
_DEADLINE_S = 120.0
_LEASE_MINUTES = 5

_INSERT_SQL = """
    INSERT INTO k_mail_sends (rfc_message_id, module, record, sent_by, thread_id, mail, attempts, next_try_at)
    VALUES (%s, %s, %s, %s, %s, %s, 1, clock_timestamp() + make_interval(mins => %s))
    ON CONFLICT (module, record) WHERE state = 'sending' DO NOTHING
    RETURNING created_at
"""
_COLUMNS = "rfc_message_id, module, record, sent_by, draft_id, thread_id, attempts, created_at, mail"
_CLAIM_SQL = f"""
    UPDATE k_mail_sends SET attempts = attempts + 1, next_try_at = now() + make_interval(mins => %s)
    WHERE rfc_message_id = (
        SELECT rfc_message_id FROM k_mail_sends
        WHERE state = 'sending' AND next_try_at <= now() AND module = ANY(%s)
        ORDER BY next_try_at LIMIT 1 FOR UPDATE SKIP LOCKED
    )
    RETURNING {_COLUMNS}
"""  # noqa: S608  # nosec B608  # a constant column list
_FAILED_BEFORE_SQL = f"""
    SELECT {_COLUMNS} FROM k_mail_sends WHERE module = %s AND record = %s AND state = 'failed'
        AND draft_id IS NOT NULL
    ORDER BY created_at DESC
"""  # noqa: S608  # nosec B608  # a constant column list
_DRAFTED_SQL = """
    UPDATE k_mail_sends SET draft_id = %s, thread_id = %s
    WHERE rfc_message_id = %s AND draft_id IS NULL AND state = 'sending'
"""
_SENT_SQL = """
    UPDATE k_mail_sends SET state = 'sent', message_id = %s, thread_id = %s, mail = NULL
    WHERE rfc_message_id = %s AND state <> 'sent' AND module = ANY(%s)
    RETURNING module, record, sent_by
"""
_THREAD_SQL = """
    INSERT INTO k_mail_threads (thread_id, module, record) VALUES (%s, %s, %s)
    ON CONFLICT (thread_id) DO NOTHING
"""
_GIVE_UP_SQL = """
    UPDATE k_mail_sends SET state = 'failed', mail = NULL WHERE rfc_message_id = %s AND state = 'sending'
    RETURNING module, record, sent_by
"""
_LATER_SQL = """
    UPDATE k_mail_sends SET next_try_at = now() + make_interval(mins => %s)
    WHERE rfc_message_id = %s AND state = 'sending'
"""
_DROP_SQL = "DELETE FROM k_mail_sends WHERE rfc_message_id = %s AND state = 'sending'"
_SENT_IDS_SQL = "SELECT message_id FROM k_mail_sends WHERE message_id = ANY(%s)"
_SENDING_SQL = "SELECT 1 FROM k_mail_sends WHERE module = %s AND record = %s AND state = 'sending'"


@dataclass(frozen=True)
class _Row:
    send_id: str
    module: str
    record: str
    sent_by: str
    draft_id: str | None
    thread_id: str | None
    attempts: int
    created_at: datetime
    mail: dict[str, Any] | None


def _stored(draft: MailDraft, copy: str | None) -> dict[str, Any]:
    """The draft as kept in ``k_mail_sends.mail``; ``copy`` is the CC entry the send added (R-Q14)."""
    files = [{**asdict(f), "data": base64.b64encode(f.data).decode()} for f in draft.files]
    return {**asdict(replace(draft, files=())), "files": files, "copy": copy}


def _draft(stored: Mapping[str, Any]) -> MailDraft:
    files = tuple(
        MediaFile(base64.b64decode(f["data"]), f["mime"], f["name"]) for f in stored.get("files", ())
    )
    return MailDraft(
        to=tuple(stored["to"]),
        body=stored["body"],
        subject=stored["subject"],
        cc=tuple(stored["cc"]),
        files=files,
        thread_id=stored["thread_id"],
        html=stored.get("html", ""),
        replaces=stored.get("replaces"),
    )


async def register_thread(conn: AsyncConnection[Any], thread_id: str, module: str, record: str) -> None:
    """Have the thread's messages reach the module's ``record``; a registered thread keeps its owner."""
    await conn.execute(_THREAD_SQL, (thread_id, module, record))


_THREAD_OF_SQL = """
    SELECT thread_id FROM k_mail_sends WHERE module = %s AND record = %s AND state = 'sent'
    ORDER BY created_at DESC LIMIT 1
"""


async def thread_of(conn: AsyncConnection[Any], module: str, record: str) -> str | None:
    """The thread the newest sent mail of the record is in, or None."""
    row = await (await conn.execute(_THREAD_OF_SQL, (module, record))).fetchone()
    return None if row is None else row[0]


async def sent_by_bot(conn: AsyncConnection[Any], message_ids: Sequence[str]) -> set[str]:
    """Return which of these sent messages are recorded as a send of the bot's."""
    cur = await conn.execute(_SENT_IDS_SQL, (list(message_ids),))
    return {row[0] for row in await cur.fetchall()}


async def is_sending(conn: AsyncConnection[Any], module: str, record: str) -> bool:
    """Whether a mail of the module's record is still on its way."""
    return await (await conn.execute(_SENDING_SQL, (module, record))).fetchone() is not None


_FAILED_SQL = "SELECT 1 FROM k_mail_sends WHERE module = %s AND record = %s AND state = 'failed'"


async def has_failed(conn: AsyncConnection[Any], module: str, record: str) -> bool:
    """Whether a mail of the module's record was given up."""
    return await (await conn.execute(_FAILED_SQL, (module, record))).fetchone() is not None


@dataclass(frozen=True)
class SendPolicy:
    """Whether a mail may leave and to whom (question 38): ``erp.yaml``'s ``mail.send_enabled`` and
    ``mail.send_only_to``. A mail it refuses stays a Gmail draft.
    """

    enabled: bool
    #: Lower-case addresses; empty means any address.
    only_to: frozenset[str] = frozenset()

    @classmethod
    def from_config(cls, mail: MailConfig) -> SendPolicy:
        """The policy of the ERP's ``mail`` section; off unless the file turns it on."""
        return cls(mail.send_enabled, frozenset(mail.send_only_to))

    @classmethod
    def everyone(cls) -> SendPolicy:
        """Every mail leaves: for tests that exercise the send itself."""
        return cls(True)

    def refusal(self, addresses: Sequence[str] | None) -> str | None:
        """The kernel text that says why a mail to ``addresses`` is held, or None when it may leave.

        ``None`` addresses are unknown: with a list to keep, they are held too.
        """
        if not self.enabled:
            return SEND_OFF
        if self.only_to and (addresses is None or any(a.lower() not in self.only_to for a in addresses)):
            return SEND_NOT_LISTED
        return None


class MailSender:
    """The one way a module's mail leaves. Long-lived: the mailbox and each module's mail handler."""

    def __init__(self, mail: CompanyMail, handlers: Mapping[str, MailHandler], policy: SendPolicy) -> None:
        self._mail = mail
        self._handlers = handlers
        self._policy = policy

    async def send(
        self,
        task: TaskContext,
        module: str,
        record: str,
        draft: MailDraft,
        sent_by: str,
    ) -> str | None:
        """Send ``draft`` for the module's record, with the person who sent it in copy (R-Q14).

        ``draft.replaces`` is a draft the record already has: it is written over and sent. When it is
        gone the send fails, since it may have left from Gmail.

        Run it from ``after_commit``: it commits on its own. The outcome reaches the module's handler,
        now or from the sweep. Returns the send's id, or None when one is already on its way. When an
        earlier send turns out to have left, this one is dropped and nothing more is sent (E-D180).

        Raises:
            ValueError: ``module`` has no mail handler, so its send could never be settled.
        """
        async with task.transaction() as conn:
            row = await self._insert(conn, module, record, draft, sent_by)
        if row is None:
            return None
        await self._attempt(task, row)
        return row.send_id

    async def queue(
        self,
        conn: AsyncConnection[Any],
        module: str,
        record: str,
        draft: MailDraft,
        sent_by: str,
    ) -> Callable[[TaskContext], Awaitable[None]] | None:
        """:meth:`send` with the send written in the caller's transaction (E-D390).

        Returns the delivery to run after the commit, or None when one is already on its way. If it
        never runs, the sweep sends the mail once the lease is over.

        Raises:
            ValueError: ``module`` has no mail handler.
        """
        row = await self._insert(conn, module, record, draft, sent_by)
        if row is None:
            return None

        async def deliver(task: TaskContext) -> None:
            await self._attempt(task, row)

        return deliver

    async def _insert(
        self,
        conn: AsyncConnection[Any],
        module: str,
        record: str,
        draft: MailDraft,
        sent_by: str,
    ) -> _Row | None:
        if module not in self._handlers:
            raise ValueError(f"{module} has no mail handler")
        send_id = uuid4().hex
        draft, copy = await self._with_copy(conn, draft, sent_by)
        stored = _stored(draft, copy)
        values = (send_id, module, record, sent_by, draft.thread_id, Jsonb(stored), _LEASE_MINUTES)
        inserted = await (await conn.execute(_INSERT_SQL, values)).fetchone()
        if inserted is None:
            return None
        return _Row(send_id, module, record, sent_by, None, draft.thread_id, 1, inserted[0], stored)

    async def sweep(self, tasks: Mapping[str, TaskContext]) -> None:
        """Try again every send whose lease ran out; ``tasks`` is each module's task context."""
        modules = sorted(self._handlers.keys() & tasks.keys())
        if not modules:
            return
        while True:
            async with tasks[modules[0]].transaction() as conn:
                claimed = await (await conn.execute(_CLAIM_SQL, (_LEASE_MINUTES, modules))).fetchone()
            if claimed is None:
                return
            row = _Row(*claimed)
            try:
                await self._attempt(tasks[row.module], row)
            # The job runner's boundary: one send's failure must not leave the others waiting.
            except Exception as err:
                logger.error(
                    "mail send %s failed: %s at %s", row.send_id, type(err).__name__, error_where(err)
                )

    async def mark_sent(
        self, tasks: Mapping[str, TaskContext], conn: AsyncConnection[Any], send_id: str, sent: SentMail
    ) -> None:
        """Record that a send left and tell its module, once; the one way a row becomes ``sent``."""
        modules = sorted(self._handlers.keys() & tasks.keys())
        values = (sent.message_id, sent.thread_id, send_id, modules)
        row = await (await conn.execute(_SENT_SQL, values)).fetchone()
        if row is None:
            return
        module, record, sent_by = row
        logger.info("mail send %s left (%s)", send_id, module)
        await register_thread(conn, sent.thread_id, module, record)
        await self._handlers[module].sent(tasks[module], conn, MailSend(send_id, record, sent_by))

    async def _copy_address(self, conn: AsyncConnection[Any], sent_by: str) -> str | None:
        cur = await conn.execute("SELECT email FROM k_people WHERE profile_id = %s AND active", (sent_by,))
        row = await cur.fetchone()
        return None if row is None else row[0]

    async def _with_copy(
        self, conn: AsyncConnection[Any], draft: MailDraft, sent_by: str
    ) -> tuple[MailDraft, str | None]:
        """The draft with the sender in copy, and the address added (None when nothing was)."""
        email = await self._copy_address(conn, sent_by)
        if not email or email.lower() in {a.lower() for a in (*draft.to, *draft.cc)}:
            return draft, None
        return replace(draft, cc=(*draft.cc, email)), email

    async def _attempt(self, task: TaskContext, row: _Row) -> None:
        if row.attempts > MAX_ATTEMPTS:
            # The give-up itself failed and the row is still live: nothing is sent past the cap.
            await self._later(task, row)
            return
        try:
            async with asyncio.timeout(_DEADLINE_S):
                await self._deliver(task, row)
        except (StorageRefused, ValueError) as err:
            logger.warning(
                "mail send %s refused: %s at %s", row.send_id, type(err).__name__, error_where(err)
            )
            await self._give_up(task, row)
        except (StorageUnavailable, DraftGone, TimeoutError) as err:
            logger.warning(
                "mail send %s did not go: %s at %s", row.send_id, type(err).__name__, error_where(err)
            )
            await self._later(task, row)
        # An error nobody foresaw counts as an attempt too, so a send that keeps failing is given up.
        except Exception as err:
            logger.error(
                "mail send %s did not go: %s at %s", row.send_id, type(err).__name__, error_where(err)
            )
            await self._later(task, row)

    async def _deliver(self, task: TaskContext, row: _Row) -> None:
        if await self._already_left(task, row):
            return
        draft_id = row.draft_id
        if draft_id is None:
            if row.mail is None:
                raise ValueError("a send without its mail")
            try:
                saved = await self._mail.save_draft(
                    self._outgoing(row.mail), row.send_id, row.mail.get("replaces")
                )
            except DraftGone as err:
                raise StorageRefused("the draft to replace is gone") from err
            async with task.transaction() as conn:
                cur = await conn.execute(_DRAFTED_SQL, (saved.id, saved.thread_id, row.send_id))
            if cur.rowcount == 0:
                return
            draft_id = saved.id
        if (refusal := self._refusal(row)) is not None:
            await self._give_up(task, row, refusal)
            return
        sent = await self._mail.send_draft(draft_id)
        await self._record(task, row, sent)

    def _refusal(self, row: _Row) -> str | None:
        """The text that says why the policy holds this mail back, or None when it may leave."""
        listed = self._policy.enabled and self._policy.only_to
        return self._policy.refusal(self._recipients(row) if listed else None)

    def _outgoing(self, mail: Mapping[str, Any]) -> MailDraft:
        """The mail to save and send: the stored one, less a copy the list (when on) does not name."""
        draft = _draft(mail)
        copy = mail.get("copy")
        listed = not self._policy.only_to or (copy or "").lower() in self._policy.only_to
        if copy is None or listed or not draft.cc or draft.cc[-1].lower() != copy.lower():
            return draft
        return replace(draft, cc=draft.cc[:-1])

    @staticmethod
    def _recipients(row: _Row) -> list[str] | None:
        """The addresses the person who pressed send wrote to, without the copy this send added (R-Q14).

        The copy is the one the stored mail names, never found by the person's Correo as it is now: a
        Correo set to a customer's address must not take that customer out of the fence check. A row
        stored before ``copy`` existed names none, so all its addresses are checked.
        """
        if row.mail is None:
            return None
        to, cc, copy = row.mail.get("to", ()), [*row.mail.get("cc", ())], row.mail.get("copy")
        if copy is not None and cc and cc[-1].lower() == copy.lower():
            cc.pop()
        return [*to, *cc]

    async def _already_left(self, task: TaskContext, row: _Row) -> bool:
        """Whether this mail is already in Sent: this send, or before it drafts, an earlier failed one."""
        if row.draft_id is not None:
            if row.attempts > 1 and (sent := await self._find(row)):
                await self._record(task, row, sent)
                return True
            return False
        async with task.transaction() as conn:
            cur = await conn.execute(_FAILED_BEFORE_SQL, (row.module, row.record))
            earlier = [_Row(*found) for found in await cur.fetchall()]
        for old in earlier:
            # E-D180: it left after all, so this send is not needed. A sent draft keeps its thread
            # (E-D352), and the watch settles one that was moved out of it.
            if sent := await self._mail.find_sent(old.send_id, None, old.thread_id):
                async with task.transaction() as conn:
                    await conn.execute(_DROP_SQL, (row.send_id,))
                    await self.mark_sent({row.module: task}, conn, old.send_id, sent)
                return True
        return False

    async def _find(self, row: _Row) -> SentMail | None:
        return await self._mail.find_sent(row.send_id, row.created_at, row.thread_id)

    async def _record(self, task: TaskContext, row: _Row, sent: SentMail) -> None:
        async with task.transaction() as conn:
            await self.mark_sent({row.module: task}, conn, row.send_id, sent)

    async def _later(self, task: TaskContext, row: _Row) -> None:
        if row.attempts < MAX_ATTEMPTS:
            async with task.transaction() as conn:
                await conn.execute(_LATER_SQL, (backoff_minutes(row.attempts), row.send_id))
            return
        try:
            sent = await self._find(row)
        # Any failure to look: E-D180, the next "Enviar" looks again before it sends.
        except Exception as err:
            logger.warning(
                "mail send %s could not be looked up: %s at %s",
                row.send_id,
                type(err).__name__,
                error_where(err),
            )
            sent = None
        if sent is None:
            await self._give_up(task, row)
        else:
            await self._record(task, row, sent)

    async def _give_up(self, task: TaskContext, row: _Row, held_text: str | None = None) -> None:
        """End the send; ``held_text`` says it was held back on purpose: not an error, and not tried again."""
        async with task.transaction() as conn:
            given_up = await (await conn.execute(_GIVE_UP_SQL, (row.send_id,))).fetchone()
            if given_up is not None:
                send = MailSend(row.send_id, row.record, row.sent_by, held_text=held_text)
                await self._handlers[row.module].failed(task, conn, send)
        if given_up is not None and held_text is not None:
            logger.info("mail send %s held as a draft (%s)", row.send_id, row.module)
        elif given_up is not None:  # after the commit: a failing handler rolls the give-up back
            logger.error(
                "mail send %s given up after %d attempts (%s)", row.send_id, row.attempts, row.module
            )
