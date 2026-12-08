"""Read what is new in the company mailbox and hand each message to its thread's module (R-Q10).

A message is written to ``k_mail_seen`` in the transaction of what the module does about it, so it is
handled once, and the cursor moves only when everything before it is settled. Drafts are never recorded.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel.mail import CompanyMail, HistoryGone, ReadMail
from invoicebot.kernel.mail_send import MailSender
from invoicebot.kernel.registry import MailHandler, TaskContext
from invoicebot.kernel.storage import StorageRefused, StorageUnavailable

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
_FAILED_SQL = """
    INSERT INTO k_mail_failures (message_id, attempts) VALUES (%s, 1)
    ON CONFLICT (message_id) DO UPDATE SET attempts = k_mail_failures.attempts + 1
    RETURNING attempts
"""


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

    async def tick(self) -> None:
        """Retry the waiting sends, then handle what is new.

        The first look ever only notes where the mailbox is: nothing older is handled.

        Raises:
            StorageUnavailable: the mailbox could not be listed; the next tick tries again.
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
            # Taken before the search, so nothing that arrives meanwhile is passed over.
            cursor = await self._mail.cursor_now()
            ids = await self._mail.search_since(checked_at.date())
        settled = [await self._handle(message_id) for message_id in ids]
        if all(settled):
            await self._move(cursor)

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
            logger.warning("mail %s not routed: %s", message_id, type(err).__name__)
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
        return True

    async def _route(self, message_id: str) -> None:
        mail = await self._mail.read(message_id)
        if mail is None or "DRAFT" in mail.labels:
            return
        async with self._transaction() as conn:
            if not await (await conn.execute(_SEE_SQL, (mail.id, mail.thread_id))).fetchone():
                return
            if module := await self._deliver(conn, mail):
                await conn.execute(_ROUTED_SQL, (module, mail.id))

    async def _deliver(self, conn: AsyncConnection[Any], mail: ReadMail) -> str | None:
        """Hand the message to its module and name it, or None when nobody takes it."""
        row = await (await conn.execute(_THREAD_SQL, (mail.thread_id,))).fetchone()
        if row is None or row[0] not in self._handlers:
            return None
        module, record = row
        await self._handlers[module].message(self._tasks[module], conn, record, mail)
        return str(module)
