"""Searching the mailbox for the accountant's tax mail that came before the watch began (R-TX18).

The search only finds and queues: a matching mail goes into the same waiting list as a mail the watch took
(R-TX13), and the filing pass of ``mail.py`` does the rest (R-TX14, R-TX17). It makes network calls, so it
runs as a job and never inside a transaction. Sender, subject and file names are untrusted (R-I5).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection

from invoicebot.kernel import line_holds
from invoicebot.kernel.log import error_where
from invoicebot.kernel.mail import ReadMail
from invoicebot.kernel.mail_send import register_thread
from invoicebot.kernel.registry import TaskContext
from invoicebot.modules.tax import guide_read, ids, mail_store, texts_es
from invoicebot.modules.tax.mail import (
    ANSWERED,
    CAPPED,
    PROPOSE,
    SKIP,
    MailSeams,
    file_mails,
    is_proof_mail,
    propose,
    tax_mail_verdict,
)

logger = logging.getLogger(__name__)

#: How far back the search looks, and how many messages of that window it reads.
SEARCH_DAYS = 90
MAX_MESSAGES = 300
MAX_THREAD_REPLIES = 20
_SUBJECT_MAX_CHARS = 300


@dataclass(frozen=True)
class MailSearcher:
    """The search of R-TX18, as the month card and the SUNAT-line pass call it."""

    seams: MailSeams
    #: What runs after a filing pass that ``file_now`` made, e.g. the proposal of open SUNAT lines (R-TX16).
    then: Callable[[TaskContext], Awaitable[None]] | None = None

    @property
    def ready(self) -> bool:
        """Whether a sender is set: with none the search finds nothing and is not run (R-TX19)."""
        return bool(self.seams.live.current.senders)

    async def run(self, task: TaskContext, target: tuple[int, int] | None) -> None:
        """Queue the tax mails of the last 90 days, those of ``target`` only when given."""
        if self.ready:
            await _run(self.seams, task, target)

    async def file_now(self, task: TaskContext) -> None:
        """File what is waiting now, after a tap or a search, instead of at the next tick (R-TX14).

        A failure is logged and leaves the rows to the periodic pass, which stays the safety net.
        """
        if self.seams.lock.locked():
            return  # a pass is running and takes the waiting rows itself
        started = time.monotonic()
        try:
            await file_mails(task, self.seams)
            if self.then is not None:
                await self.then(task)
        except Exception as err:  # the pass retries; the person is told by the pass, not twice
            logger.warning(
                "tax mail: filing now failed (%s at %s), left to the periodic pass",
                type(err).__name__,
                error_where(err),
            )
        else:
            logger.info("tax mail: filed now in %.1f s", time.monotonic() - started)


async def _run(seams: MailSeams, task: TaskContext, target: tuple[int, int] | None) -> None:
    """Queue the matching mails and say so when there are none (IM-124)."""
    settings = seams.live.current
    today = task.now().astimezone(ZoneInfo(task.timezone)).date()
    started = time.monotonic()
    found = read = 0
    listed = await seams.mailbox.search_from(settings.senders, today - timedelta(days=SEARCH_DAYS))
    for message_id in listed[-MAX_MESSAGES:]:
        mail = await seams.mailbox.read(message_id)
        read += 1
        if mail is None or (verdict := tax_mail_verdict(settings, mail)) == SKIP:
            continue
        subject_on = guide_read.month_of_subject(mail.subject[:_SUBJECT_MAX_CHARS])
        # A subject with no month is queued too: the filing pass reads the month from the guide (R-TX14).
        if target is not None and subject_on is not None and subject_on != target:
            continue
        proofs = await _own_replies(seams, mail)
        async with task.transaction() as conn:
            found += await _queue(conn, mail, subject_on, proofs, verdict == PROPOSE, task)
    logger.info(
        "tax mail search %s: listed %d, read %d, taken %d in %.1f s",
        target,
        len(listed),
        read,
        found,
        time.monotonic() - started,
    )
    if found == 0:
        async with task.transaction() as conn:
            await task.notify(conn, task.owner, texts_es.SEARCH_NOTHING, record=ids.NAME)


async def _own_replies(seams: MailSeams, guide: ReadMail) -> list[ReadMail]:
    """What the company sent on the guide's thread after it, with a file (R-TX15)."""
    later = [
        one
        for one in await seams.mailbox.thread_headers(guide.thread_id)
        if one.id != guide.id and one.sent and one.received > guide.received
    ]
    found: list[ReadMail] = []
    for header in later[:MAX_THREAD_REPLIES]:  # headers first: no message is downloaded to be skipped
        mail = await seams.mailbox.read(header.id)
        if mail is not None and is_proof_mail(mail):
            found.append(mail)
    return found


async def _queue(
    conn: AsyncConnection[Any],
    guide: ReadMail,
    subject_on: tuple[int, int] | None,
    proofs: list[ReadMail],
    unproven: bool,
    task: TaskContext,
) -> bool:
    """Queue the guide and its proofs, and say whether it counts as found (R-TX13, R-TX18).

    An unverified guide waits for the admin's word first; it counts unless the admin refused it. A mail
    not asked about for want of room counts for nothing and queues nothing: the next search finds it again.
    """
    if unproven:
        outcome = await propose(task, conn, guide, subject_on)
        if outcome == CAPPED or (outcome == ANSWERED and await mail_store.is_declined(conn, guide.id)):
            return False
    else:
        await mail_store.add(conn, guide.id, guide.thread_id, guide.received, subject_on)
        await register_thread(conn, guide.thread_id, ids.NAME, guide.thread_id)
    for proof in proofs:
        await mail_store.add(conn, proof.id, proof.thread_id, proof.received, None, mail_store.PROOF)
    return True


async def forget_search(conn: AsyncConnection[Any], key: line_holds.LineKey) -> None:
    """Let ``key``'s automatic search run again, after one that failed."""
    await conn.execute(
        "DELETE FROM tax_searched WHERE account_code = %s AND line_year = %s AND line_month = %s AND nn = %s",
        key,
    )


async def first_search(conn: AsyncConnection[Any], key: line_holds.LineKey) -> bool:
    """Record that ``key``'s automatic search runs now; False when it already ran (R-TX18)."""
    cur = await conn.execute(
        "INSERT INTO tax_searched (account_code, line_year, line_month, nn) VALUES (%s, %s, %s, %s) "
        "ON CONFLICT DO NOTHING",
        key,
    )
    return cur.rowcount == 1
