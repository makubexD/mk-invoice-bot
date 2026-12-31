"""The admin's "Buscar facturas": a look-back of 30 days through the scan (R-I20)."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.log_where import error_where
from invoicebot.kernel.mail import CompanyMail, ReadMail
from invoicebot.kernel.mail_watch import thread_is_registered, unseen_ids
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.inbox import ids, records, screens, vouch
from invoicebot.modules.inbox.intake import entry_of, has_pdf
from invoicebot.modules.inbox.scan import Scanner
from invoicebot.modules.inbox.settings import LOOK_BACK_DAYS

logger = logging.getLogger(__name__)

#: The most messages one look-back reads; the mailbox's list has no cap of its own.
MAX_LOOK_BACK_MESSAGES = 300
#: The kept mails one look-back reads again to judge their sender (R-I23).
MAX_JUDGED_KEPT = 20
#: A message newer than this is the watcher's, not the look-back's: it may be about to be routed (R-I20).
LOOK_BACK_SETTLE = timedelta(hours=1)
#: Labels of mail the inbox never takes (R-I2): the company's own, drafts, spam, trash.
_SKIPPED_LABELS = frozenset({"SENT", "DRAFT", "SPAM", "TRASH"})


def _worth_scanning(mail: ReadMail) -> bool:
    """Whether a message the watcher never saw could hold an invoice PDF to scan (R-I14, R-I20)."""
    return (
        (mail.verified or bool(mail.unproven))
        and not mail.oversized
        and has_pdf(mail)
        and not _SKIPPED_LABELS & mail.labels
    )


class LookBack:
    """The ``lb`` button: read the last 30 days of the mailbox once, through the same scan."""

    def __init__(self, mail: CompanyMail, scanner: Scanner) -> None:
        self._mail = mail
        self._scanner = scanner
        # One look-back at a time: each reads up to 300 whole messages on a small host.
        self._running = asyncio.Lock()

    @property
    def screens(self) -> dict[str, screens.Screen]:
        """The buttons this answers, by the word after ``bz_``."""
        return {"lb": self._ask}

    async def _ask(self, ctx: ModuleContext, msg: InboundMessage, arg: str) -> None:
        del msg, arg
        back = screens.button("list", ctx.texts["BZ-102"], 0)
        await ctx.audit("inbox_look_back", "0", {})
        await screens.reply(ctx, "BZ-054", [back], days=LOOK_BACK_DAYS)

        if self._running.locked():
            return

        async def job(task: TaskContext) -> None:
            async with self._running:
                await self._run(task, ctx.person)

        ctx.after_commit(job)

    async def _run(self, task: TaskContext, person: str) -> None:
        """Queue what the mailbox holds, scan it, and say how it went."""
        try:
            await self._queue(task)
            tally = await self._scanner.scan(task, MAX_LOOK_BACK_MESSAGES)
        except StorageUnavailable:
            await self._say(task, person, "BZ-057")
            return
        except Exception as err:  # the job's boundary: the admin must hear that it failed
            logger.warning("%s: look-back failed (%s at %s)", ids.NAME, type(err).__name__, error_where(err))
            await self._say(task, person, "BZ-057")
            return
        async with task.transaction() as conn:
            await task.notify(
                conn,
                person,
                "BZ-055",
                record=task.texts["BZ-510"],
                days=LOOK_BACK_DAYS,
                registered=tally.registered,
                read=tally.read,
            )
            if (unlisted := await records.count_unlisted(conn, LOOK_BACK_DAYS)) > 0:
                await task.notify(conn, person, "BZ-059", record=task.texts["BZ-510"], count=unlisted)
        if tally.limit_hit:
            await self._say(task, person, "BZ-058")

    async def _queue(self, task: TaskContext) -> None:
        day = (task.now() - timedelta(days=LOOK_BACK_DAYS)).date()
        found = (await self._mail.search_since(day))[-MAX_LOOK_BACK_MESSAGES:]
        async with task.transaction() as conn:
            unseen = await unseen_ids(conn, found)
        for message_id in unseen:
            mail = await self._mail.read(message_id)
            if mail is None or not _worth_scanning(mail) or mail.received > task.now() - LOOK_BACK_SETTLE:
                continue
            async with task.transaction() as conn:
                kept = not await thread_is_registered(conn, mail.thread_id) and await records.queue_look_back(
                    conn, entry_of(mail)
                )
                if kept and not mail.verified:
                    await vouch.ask(task, conn, mail.id)
        await self._judge_kept(task)
        async with task.transaction() as conn:
            await records.requeue_unscanned(conn, LOOK_BACK_DAYS)

    async def _judge_kept(self, task: TaskContext) -> None:
        """Read again the headers of listed senders' kept mail from before ``unproven`` was stored (R-I23)."""
        async with task.transaction() as conn:
            kept = await records.unchecked_unverified(conn, LOOK_BACK_DAYS, MAX_JUDGED_KEPT)
        for entry_id, message_id in kept:
            mail = await self._mail.read(message_id)
            unproven = mail is not None and not mail.verified and bool(mail.unproven)
            async with task.transaction() as conn:
                await records.set_unproven(conn, entry_id, unproven=unproven)
                if unproven:
                    await vouch.ask(task, conn, message_id)

    async def _say(self, task: TaskContext, person: str, text_id: str) -> None:
        async with task.transaction() as conn:
            await task.notify(conn, person, text_id, record=task.texts["BZ-510"])
