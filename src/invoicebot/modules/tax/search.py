"""Searching the mailbox for the accountant's tax mail that came before the watch began (R-TX18).

The search only finds and queues: a matching mail goes into the same waiting list as a mail the watch took
(R-TX13), and the filing pass of ``mail.py`` does the rest (R-TX14, R-TX17). It makes network calls, so it
runs as a job and never inside a transaction. Sender, subject and file names are untrusted (R-I5).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection

from invoicebot.kernel import line_holds
from invoicebot.kernel.mail import ReadMail
from invoicebot.kernel.mail_send import register_thread
from invoicebot.kernel.registry import TaskContext
from invoicebot.modules.tax import guide_read, ids, mail_store, texts_es
from invoicebot.modules.tax.mail import MailSeams, is_proof_mail, is_tax_mail

logger = logging.getLogger(__name__)

#: How far back the search looks, and how many messages of that window it reads.
SEARCH_DAYS = 90
MAX_MESSAGES = 300
_SUBJECT_MAX_CHARS = 300


@dataclass(frozen=True)
class MailSearcher:
    """The search of R-TX18, as the month card and the SUNAT-line pass call it."""

    seams: MailSeams

    @property
    def ready(self) -> bool:
        """Whether a sender is set: with none the search finds nothing and is not run (R-TX19)."""
        return bool(self.seams.live.current.senders)

    async def run(self, task: TaskContext, target: tuple[int, int] | None) -> None:
        """Queue the tax mails of the last 90 days, those of ``target`` only when given."""
        if self.ready:
            await _run(self.seams, task, target)


async def _run(seams: MailSeams, task: TaskContext, target: tuple[int, int] | None) -> None:
    """Queue the matching mails and say so when there are none (IM-124)."""
    settings = seams.live.current
    today = task.now().astimezone(ZoneInfo(task.timezone)).date()
    found = 0
    for message_id in (await seams.mailbox.search_since(today - timedelta(days=SEARCH_DAYS)))[-MAX_MESSAGES:]:
        mail = await seams.mailbox.read(message_id)
        if mail is None or not is_tax_mail(settings, mail):
            continue
        subject_on = guide_read.month_of_subject(mail.subject[:_SUBJECT_MAX_CHARS])
        if target is not None and subject_on != target:
            continue
        found += 1
        proofs = await _own_replies(seams, mail)
        async with task.transaction() as conn:
            await _queue(conn, mail, subject_on, proofs)
    if found == 0:
        async with task.transaction() as conn:
            await task.notify(conn, task.owner, texts_es.SEARCH_NOTHING, record=ids.NAME)
        logger.info("tax mail search: nothing found for %s", target)


async def _own_replies(seams: MailSeams, guide: ReadMail) -> list[ReadMail]:
    """What the company sent on the guide's thread after it, with a file (R-TX15)."""
    found: list[ReadMail] = []
    for message_id in await seams.mailbox.thread_messages(guide.thread_id):
        if message_id == guide.id:
            continue
        mail = await seams.mailbox.read(message_id)
        if mail is not None and mail.received > guide.received and is_proof_mail(mail):
            found.append(mail)
    return found


async def _queue(
    conn: AsyncConnection[Any], guide: ReadMail, subject_on: tuple[int, int] | None, proofs: list[ReadMail]
) -> None:
    await mail_store.add(conn, guide.id, guide.thread_id, guide.received, subject_on)
    await register_thread(conn, guide.thread_id, ids.NAME, guide.thread_id)
    for proof in proofs:
        await mail_store.add(conn, proof.id, proof.thread_id, proof.received, None, mail_store.PROOF)


async def first_search(conn: AsyncConnection[Any], key: line_holds.LineKey) -> bool:
    """Record that ``key``'s automatic search runs now; False when it already ran (R-TX18)."""
    cur = await conn.execute(
        "INSERT INTO tax_searched (account_code, line_year, line_month, nn) VALUES (%s, %s, %s, %s) "
        "ON CONFLICT DO NOTHING",
        key,
    )
    return cur.rowcount == 1
