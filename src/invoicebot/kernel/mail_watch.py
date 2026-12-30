"""Read what is new in the company mailbox and hand each message to its thread's module (R-Q10).

A message is written to ``k_mail_seen`` in the transaction of what the module does about it, so it is
handled once, and the cursor moves only when everything before it is settled. Drafts are never recorded.
The bot's own sends are recognised by their send id (R-Q11), and a delivery report is never a reply.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel.leftover_mail import LeftoverKeeper
from invoicebot.kernel.mail import CompanyMail, HistoryGone, ReadMail, SentMail
from invoicebot.kernel.mail_send import MAX_ATTEMPTS, MailSender
from invoicebot.kernel.registry import MailClaimer, MailHandler, MailSend, TaskContext, TaskDegraded
from invoicebot.kernel.storage import StorageRefused, StorageUnavailable
from invoicebot.logging import error_where

logger = logging.getLogger(__name__)

#: Checks a message gets before it is recorded unhandled, so one bad mail never holds the cursor.
MAX_ROUTE_ATTEMPTS = 5

_CURSOR_SQL = "SELECT history_id, checked_at FROM k_mail_cursor WHERE account = %s"
_SET_CURSOR_SQL = """
    INSERT INTO k_mail_cursor (account, history_id, checked_at) VALUES (%s, %s, now())
    ON CONFLICT (account) DO UPDATE SET history_id = EXCLUDED.history_id, checked_at = now()
"""
_SEEN_SQL = "SELECT 1 FROM k_mail_seen WHERE message_id = %s"
_SEE_SQL = """
    INSERT INTO k_mail_seen (message_id, thread_id) VALUES (%s, %s)
    ON CONFLICT (message_id) DO NOTHING
    RETURNING message_id
"""
_ROUTED_SQL = "UPDATE k_mail_seen SET routed_to = %s WHERE message_id = %s"
_THREAD_SQL = "SELECT module, record FROM k_mail_threads WHERE thread_id = %s"
_SEND_SQL = "SELECT module, record, sent_by, message_id FROM k_mail_sends WHERE rfc_message_id = %s"
_FAILED_SQL = """
    INSERT INTO k_mail_failures (message_id, attempts) VALUES (%s, 1)
    ON CONFLICT (message_id) DO UPDATE SET attempts = k_mail_failures.attempts + 1
    RETURNING attempts
"""


_STUCK_SEND_SQL = """
    SELECT 1 FROM k_mail_sends WHERE state = 'sending' AND attempts > %s AND module = ANY(%s) LIMIT 1
"""


    """Return the ``message_ids`` the watcher never saw, in order: mail from before it ran (inbox R-I20).
    """Return the ``message_ids`` the watcher never saw, in order: mail from before it first ran (inbox R-I20).

    Read-only; does not commit. A message the watcher saw was routed or dropped by its rules, so it is not
    looked at again.
    """
    cur = await conn.execute(
        "SELECT message_id FROM k_mail_seen WHERE message_id = ANY(%s)", (list(message_ids),)
    )
    seen = {row[0] for row in await cur.fetchall()}
    return [message_id for message_id in message_ids if message_id not in seen]


async def thread_is_registered(conn: AsyncConnection[Any], thread_id: str) -> bool:
    """Whether a module registered this thread, so the mail belongs to it. Read-only; does not commit."""
    return await (await conn.execute(_THREAD_SQL, (thread_id,))).fetchone() is not None


class MailWatch:
    """The periodic look at one mailbox. Long-lived.

    ``tasks`` and ``handlers`` hold each mail-sending module's context and handler, and are not empty.
    """

    def __init__(
        self,
        mail: CompanyMail,
        sender: MailSender,
        account: str,
        tasks: Mapping[str, TaskContext],
        handlers: Mapping[str, MailHandler],
    ) -> None:
        self._mail = mail
        self._sender = sender
        self._account = account
        self._tasks = tasks
        self._handlers = handlers
        self._transaction = next(iter(tasks.values())).transaction
        self._given_up = False

    async def tick(self) -> None:
        """Retry the waiting sends, then handle what is new.

        The first look ever only notes where the mailbox is: nothing older is handled.

        Raises:
            StorageUnavailable: the mailbox could not be listed; the next tick tries again.
            TaskDegraded: a message could not be routed and the cursor is held.
        """
        await self._sender.sweep(self._tasks)
        async with self._transaction() as conn:
            stored = await (await conn.execute(_CURSOR_SQL, (self._account,))).fetchone()
        if stored is None:
            await self._move(await self._mail.cursor_now())
            return
        history_id, checked_at = stored
        try:
            new = await self._mail.new_since(history_id)
            ids, cursor = new.ids, new.cursor
        except HistoryGone:
            logger.warning("mail history is gone; searching since the last check")
            # Taken before the search, so nothing that arrives meanwhile is passed over.
            cursor = await self._mail.cursor_now()
            ids = await self._mail.search_since(checked_at.date())
        settled = [await self._handle(message_id) for message_id in ids]
        if all(settled):
            await self._move(cursor)
            if self._given_up:
                self._given_up = False
                # The cursor moved; failing this check tells the admins a mail was lost (BR-O08).
                raise TaskDegraded("a mail was given up after repeated failures")
        else:
            # A held cursor means a message keeps failing: the third check in a row tells the admins (BR-O08),
            # before it is given up after MAX_ROUTE_ATTEMPTS.
            raise TaskDegraded("a mail could not be routed; the cursor is held")
        async with self._transaction() as conn:
            values = (MAX_ATTEMPTS, sorted(self._handlers))
            if await (await conn.execute(_STUCK_SEND_SQL, values)).fetchone():
                # Its give-up keeps failing, so the person who sent it has heard nothing (BR-O08).
                raise TaskDegraded("a mail send could not be given up")

    async def _move(self, cursor: str) -> None:
        async with self._transaction() as conn:
            await conn.execute(_SET_CURSOR_SQL, (self._account, cursor))

    async def _handle(self, message_id: str) -> bool:
        """Route one message; say whether the cursor may pass it."""
        async with self._transaction() as conn:
            if await (await conn.execute(_SEEN_SQL, (message_id,))).fetchone():
                return True
        try:
            await self._route(message_id)
        # The job runner's boundary: one message's failure must not end the check. The log holds the
        # message id and the error type only.
        except Exception as err:
            logger.warning("mail %s not routed: %s at %s", message_id, type(err).__name__, error_where(err))
            if isinstance(err, StorageUnavailable) and not isinstance(err, StorageRefused):
                return False
            return await self._count_failure(message_id)
        return True

    async def _count_failure(self, message_id: str) -> bool:
        async with self._transaction() as conn:
            row = await (await conn.execute(_FAILED_SQL, (message_id,))).fetchone()
            if row is None or row[0] < MAX_ROUTE_ATTEMPTS:
                return False
            await conn.execute(_SEE_SQL, (message_id, ""))
        logger.error("mail %s given up after %s checks", message_id, MAX_ROUTE_ATTEMPTS)
        self._given_up = True
        return True

    async def _route(self, message_id: str) -> None:
        mail = await self._mail.read(message_id)
        # Received spam is not a reply, and a forged delivery report is filed there.
        junk = mail is not None and not mail.sent and mail.labels & {"SPAM", "TRASH"}
        if mail is None or "DRAFT" in mail.labels or junk:
            return
        bounced = ""
        if mail.bounced_id:
            bounced = await self._mail.send_id_of(mail.thread_id, mail.bounced_id)
        async with self._transaction() as conn:
            if not await (await conn.execute(_SEE_SQL, (mail.id, mail.thread_id))).fetchone():
                return
            if mail.report:
                module = await self._bounce(conn, mail, bounced)
            else:
                module = await self._own(conn, mail) or await self._deliver(conn, mail)
            if module:
                await conn.execute(_ROUTED_SQL, (module, mail.id))

    async def _send(self, conn: AsyncConnection[Any], send_id: str) -> tuple[str, MailSend, str] | None:
        """Return the module, the send and its sent message's id for a send of an enabled module."""
        if not send_id:
            return None
        row = await (await conn.execute(_SEND_SQL, (send_id,))).fetchone()
        if row is None or row[0] not in self._handlers:
            return None
        module, record, sent_by, message_id = row
        return module, MailSend(send_id, record, sent_by), message_id or ""

    async def _own(self, conn: AsyncConnection[Any], mail: ReadMail) -> str | None:
        """Settle the bot's own send: a row still waiting or failed becomes sent (E-D180).

        Only a sent message counts: anyone can write the header on a mail to us.
        """
        if not mail.sent or (found := await self._send(conn, mail.send_id)) is None:
            return None
        await self._sender.mark_sent(self._tasks, conn, mail.send_id, SentMail(mail.id, mail.thread_id))
        return found[0]

    async def _bounce(self, conn: AsyncConnection[Any], mail: ReadMail, send_id: str) -> str | None:
        """Tell the module its mail did not arrive; any other delivery report is left."""
        found = await self._send(conn, send_id)
        if found is None:
            return None
        module, send, message_id = found
        # It left, whatever the row still says.
        await self._sender.mark_sent(self._tasks, conn, send_id, SentMail(message_id, mail.thread_id))
        bounce = replace(send, failed_to=mail.failed_to, address_unknown=mail.address_unknown)
        await self._handlers[module].bounced(self._tasks[module], conn, bounce)
        return module

    async def _deliver(self, conn: AsyncConnection[Any], mail: ReadMail) -> str | None:
        """Hand the message to its thread's module and name it, or None when nobody takes it.

        A thread whose module is off is offered only to the keepers.
        """
        row = await (await conn.execute(_THREAD_SQL, (mail.thread_id,))).fetchone()
        if row is None:
            return await self._offer(conn, mail)
        module, record = row
        if module not in self._handlers:
            return await self._keep(conn, mail)
        taken = await self._handlers[module].message(self._tasks[module], conn, record, mail)
        if taken is False:
            return await self._keep(conn, mail)
        return str(module)

    async def _offer(self, conn: AsyncConnection[Any], mail: ReadMail) -> str | None:
        """Offer a message of no registered thread to the claimers, then to who keeps the rest."""
        if self._is_ours(mail):
            return None
        for module, handler in self._handlers.items():
            if isinstance(handler, MailClaimer) and await handler.claim(self._tasks[module], conn, mail):
                return module
        return await self._keep(conn, mail)

    async def _keep(self, conn: AsyncConnection[Any], mail: ReadMail) -> str | None:
        """Offer a message the company did not send to the keepers and name who took it."""
        if self._is_ours(mail):
            return None
        for module, handler in self._handlers.items():
            if isinstance(handler, LeftoverKeeper) and await handler.keep(self._tasks[module], conn, mail):
                return module
        return None

    def _is_ours(self, mail: ReadMail) -> bool:
        """Whether the company sent the message or it came from the account's own address."""
        return mail.sent or mail.sender == self._account.lower()
