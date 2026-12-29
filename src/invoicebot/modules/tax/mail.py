"""Taking the accountant's tax mails and filing their guides and the proofs we send back (R-TX13 to R-TX15).

The claim only writes a row and registers the thread, in the watch's transaction. The guide is read,
uploaded and recorded later by a periodic pass, so a restart loses nothing and no network work holds a
transaction. Sender, subject, file names and PDF text are untrusted (R-I5).
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection

from invoicebot.channels.base import Button
from invoicebot.kernel import shown
from invoicebot.kernel.files import FileReader, MediaFile, kind_of
from invoicebot.kernel.live_settings import LiveSection
from invoicebot.kernel.log import error_where
from invoicebot.kernel.mail import CompanyMail, ReadMail
from invoicebot.kernel.mail_send import register_thread
from invoicebot.kernel.registry import PeriodicTask, TaskContext, TaskDegraded
from invoicebot.kernel.storage import Folders, SignInNeeded, StorageRefused, StorageUnavailable
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.tax import api, guide_read, ids, mail_store, records, state, texts_es
from invoicebot.modules.tax.screens import button
from invoicebot.modules.tax.settings import TaxSettings

logger = logging.getLogger(__name__)

_IGNORED_LABELS = frozenset({"SPAM", "TRASH"})
_MAX_ATTEMPTS = 5
#: The questions a parked mail can ask, stored in ``tax_mail_files.asked``.
ASK_MONTH = "month"
ASK_REPLACE = "replace"
ASK_AMOUNT = "amount"
ASK_SENDER = "sender"
#: The answers kept in ``tax_mail_files.decision``.
REPLACE = "replace"
KEEP = "keep"
USE_GUIDE = "guide"
VOUCHED = "vouched"
KEEP_TYPED = "typed"
MONTH_PREFIX = "month:"
_SUBJECT_MAX_CHARS = 300
_FILE_MAX_CHARS = 80
#: Sender proposals waiting for the admin at once; more are left until one is answered (R-TX13).
MAX_OPEN_PROPOSALS = 3


class NoGuideFile(Exception):
    """The mail has no readable PDF within the size cap now."""


_PROOF_SUFFIXES = (".pdf", ".jpg", ".jpeg", ".png")


def is_proof_mail(mail: ReadMail) -> bool:
    """Whether ``mail`` is one the company sent with a PDF, JPG or PNG, a month's proof by R-TX15."""
    if not mail.sent or mail.oversized or mail.labels & _IGNORED_LABELS:
        return False
    return any(name.lower().endswith(_PROOF_SUFFIXES) for name in mail.attachment_names)


#: What R-TX13 does with a mail: file it, show it to the admin to vouch for, or leave it to the inbox.
TAKE = "take"
PROPOSE = "propose"
SKIP = "skip"


def tax_mail_verdict(settings: TaxSettings, mail: ReadMail) -> str:
    """Whether ``mail`` is a tax mail by R-TX13: ``TAKE``, ``PROPOSE`` or ``SKIP``.

    Sender, received, a PDF and a subject word must fit. Then a verified mail is taken; one the mailbox
    could not verify but holds nothing against is proposed to the admin; any other is left alone.
    """
    if not settings.sender_ok(mail.sender) or mail.sent or mail.oversized or mail.labels & _IGNORED_LABELS:
        return SKIP
    if not any(name.lower().endswith(".pdf") for name in mail.attachment_names):
        return SKIP
    subject = mail.subject[:_SUBJECT_MAX_CHARS].lower()
    if not any(word in subject for word in settings.subject_words):
        return SKIP
    if mail.verified:
        return TAKE
    if not mail.unproven:
        logger.debug(
            "tax mail %s: sender not verified and the verdict is against it, left to the inbox", mail.id
        )
    return PROPOSE if mail.unproven else SKIP


#: What ``propose`` did: asked now, already waiting for the answer, asked before and answered, or not
#: asked because too many questions wait (the mail is then left to the inbox and the next search).
ASKED = "asked"
WAITING = "waiting"
ANSWERED = "answered"
CAPPED = "capped"


async def propose(
    task: TaskContext, conn: AsyncConnection[Any], mail: ReadMail, subject_on: tuple[int, int] | None
) -> str:
    """Park an unverified tax mail and ask the admin whether it is the accountant's, once (R-TX13).

    The admin's answer stands in for the verification of that one mail. The thread is registered only on
    the answer "yes". Returns ``ASKED``, ``WAITING``, ``ANSWERED`` or ``CAPPED``.
    """
    if await mail_store.open_proposals(conn) >= MAX_OPEN_PROPOSALS:
        logger.debug("tax mail %s: not proposed, %s proposals already wait", mail.id, MAX_OPEN_PROPOSALS)
        return CAPPED
    row_id = await mail_store.propose(conn, mail.id, mail.thread_id, mail.received, subject_on, ASK_SENDER)
    if row_id is None:
        return WAITING if await mail_store.is_open_proposal(conn, mail.id) else ANSWERED
    logger.info("tax mail %s: sender not verified (%s), asked the admin", mail.id, mail.unproven)
    guide = next((name for name in mail.attachment_names if name.lower().endswith(".pdf")), "")
    when = mail.received.astimezone(ZoneInfo(task.timezone))
    await task.notify(
        conn,
        task.owner,
        texts_es.MAIL_UNPROVEN,
        record=ids.NAME,
        buttons=(
            button("mailsender", task.texts[texts_es.SENDER_YES], f"{row_id}_y"),
            button("mailsender", task.texts[texts_es.SENDER_NO], f"{row_id}_n"),
        ),
        sender=shown.address(mail.sender, _FILE_MAX_CHARS),
        date=f"{when:%d/%m/%Y}",
        subject=shown.line(mail.subject, _FILE_MAX_CHARS),
        file=shown.file_name(guide, _FILE_MAX_CHARS),
    )
    return ASKED


@dataclass(frozen=True)
class TaxMail:
    """Takes the accountant's tax mails, and our own replies with a file on their threads."""

    live: LiveSection[TaxSettings]

    async def claim(self, task: TaskContext, conn: AsyncConnection[Any], mail: ReadMail) -> bool:
        """Take a tax mail: one waiting row and a registered thread, nothing else is done here (R-TX13).

        A mail the mailbox could not verify is parked and proposed to the admin instead.
        """
        return await self._claim(task, conn, mail)

    async def _claim(self, task: TaskContext, conn: AsyncConnection[Any], mail: ReadMail) -> bool:
        verdict = tax_mail_verdict(self.live.current, mail)
        if verdict == TAKE:
            await self._take(conn, mail)
        elif verdict == PROPOSE:
            subject_on = guide_read.month_of_subject(mail.subject[:_SUBJECT_MAX_CHARS])
            return await propose(task, conn, mail, subject_on) != CAPPED  # a capped mail goes on to the inbox
        return verdict != SKIP

    async def _take(self, conn: AsyncConnection[Any], mail: ReadMail) -> None:
        subject_on = guide_read.month_of_subject(mail.subject[:_SUBJECT_MAX_CHARS])
        await mail_store.add(conn, mail.id, mail.thread_id, mail.received, subject_on)
        await register_thread(conn, mail.thread_id, ids.NAME, mail.thread_id)

    async def sent(self, task: TaskContext, conn: AsyncConnection[Any], send: Any) -> None:
        """Tax keeps no record of sent mail."""

    async def failed(self, task: TaskContext, conn: AsyncConnection[Any], send: Any) -> None:
        """Tax keeps no record of failed mail."""

    async def message(
        self, task: TaskContext, conn: AsyncConnection[Any], _record: str, mail: ReadMail
    ) -> bool:
        """A later message of a taken thread (R-TX15): our own file reply is a proof, a new guide is taken.

        Returns False for anything else, so the kernel passes it on to the inbox.
        """
        if is_proof_mail(mail):
            # The month is worked out when it is filed, once the guides before it are settled.
            await mail_store.add(conn, mail.id, mail.thread_id, mail.received, None, mail_store.PROOF)
            return True
        return await self._claim(task, conn, mail)

    async def bounced(self, task: TaskContext, conn: AsyncConnection[Any], send: Any) -> None:
        """Tax keeps no record of bounced mail."""


@dataclass(frozen=True)
class MailSeams:
    """What the filing pass needs: settings, Drive, the mailbox, the file reader and the size cap."""

    live: LiveSection[TaxSettings]
    folders: Folders
    mailbox: CompanyMail
    reader: FileReader
    max_bytes: int
    #: One filing pass at a time: the periodic pass and a tap's must not file one mail twice.
    lock: asyncio.Lock = field(default_factory=asyncio.Lock, compare=False)


def mail_task(seams: MailSeams, poll_minutes: int) -> PeriodicTask:
    """The task that files the tax mails waiting in the list (R-TX14)."""
    return PeriodicTask("tax_mail", timedelta(minutes=poll_minutes), lambda task: file_mails(task, seams))


def _closed(task: TaskContext, settings: TaxSettings) -> list[tuple[int, int]]:
    today = task.now().astimezone(ZoneInfo(task.timezone)).date()
    return state.closed_months(today, settings.first)


async def file_mails(task: TaskContext, seams: MailSeams) -> None:
    """File every waiting tax mail one at a time (R-TX14).

    A sign-in or transient storage failure counts as no failure and the run ends degraded; any
    other failure counts one attempt and gives up at five.

    Raises:
        TaskDegraded: a sign-in or transient storage failure happened while filing.
    """
    async with seams.lock:
        degraded = await _file_waiting(task, seams)
    if degraded:
        raise TaskDegraded("tax mail: the mailbox or Drive is unavailable now")


async def _file_waiting(task: TaskContext, seams: MailSeams) -> bool:
    """Run :func:`file_mails`' loop and say whether a sign-in or storage failure ended it degraded."""
    async with task.transaction() as conn:
        pending = await mail_store.waiting(conn)
    degraded = False
    for row in pending:
        started = time.monotonic()
        try:
            await _file_one(task, seams, row)
            logger.info("tax mail %s: handled in %.1f s", row.id, time.monotonic() - started)
        except Exception as err:  # the job runner's boundary: one bad mail must not stop the ones behind it
            logger.warning("tax mail %s: not filed: %s at %s", row.id, type(err).__name__, error_where(err))
            if isinstance(err, SignInNeeded) or (
                isinstance(err, StorageUnavailable) and not isinstance(err, StorageRefused)
            ):
                degraded = True
            else:
                await _failed(task, row)
    return degraded


async def _give_up(task: TaskContext, row: mail_store.MailFile) -> None:
    async with task.transaction() as conn:
        await task.notify(conn, task.owner, _gave_up_text(row), record=ids.NAME)
        await mail_store.finish(conn, row.id, None)
    logger.warning("tax mail %s: gave up, no closed month to file it in", row.id)


def _gave_up_text(row: mail_store.MailFile) -> str:
    return texts_es.MAIL_PROOF_GAVE_UP if row.kind == mail_store.PROOF else texts_es.MAIL_GAVE_UP


async def _failed(task: TaskContext, row: mail_store.MailFile) -> None:
    async with task.transaction() as conn:
        attempts = await mail_store.fail(conn, row.id)
        if attempts >= _MAX_ATTEMPTS:
            await task.notify(conn, task.owner, _gave_up_text(row), record=ids.NAME)
            await mail_store.finish(conn, row.id, None)
            logger.warning("tax mail %s: gave up after %s attempts", row.id, attempts)


def _choice(row: mail_store.MailFile) -> tuple[int, int] | None:
    """The month the admin chose, when they did."""
    for one in reversed(row.answers):  # the last month answer wins
        if one.startswith(MONTH_PREFIX):
            arg = one[len(MONTH_PREFIX) :]
            return int(arg[:4]), int(arg[4:])
    return None


def _month_for(
    row: mail_store.MailFile, name: str, text: str
) -> tuple[tuple[int, int] | None, list[tuple[int, int]]]:
    """The month to file into, or None with the candidates to offer (R-TX14).

    The subject month counts only when the guide's own text or name, when they name one, agree.
    """
    chosen = _choice(row)
    if chosen is not None:
        return chosen, []
    read = guide_read.month_of_text(text, name) or guide_read.month_in_numbers(name)
    candidates = [one for one in (row.subject_on, read) if one is not None]
    if row.subject_on is not None and (read is None or read == row.subject_on):
        return row.subject_on, []
    return None, list(dict.fromkeys(candidates))


def _guide_pdf(files: tuple[MediaFile, ...], max_bytes: int) -> MediaFile | None:
    pdfs = sorted(
        (
            one
            for one in files
            if one.name.lower().endswith(".pdf") and len(one.data) <= max_bytes and kind_of(one.data) == "pdf"
        ),
        key=lambda one: one.name,
    )
    return pdfs[0] if pdfs else None


async def _file_one(task: TaskContext, seams: MailSeams, row: mail_store.MailFile) -> None:
    """File one waiting mail, or park it with a question for the admin (R-TX14)."""
    if row.kind == mail_store.PROOF:
        await _file_proof(task, seams, row)
        return
    settings = seams.live.current
    found = _guide_pdf(await seams.mailbox.attachments(row.message_id), seams.max_bytes)
    if found is None:
        raise NoGuideFile(row.message_id)  # may be a mailbox hiccup: counts an attempt, ends at five
    text = (await seams.reader.read(found)).text
    target, candidates = _month_for(row, found.name, text)
    closed = _closed(task, settings)
    if target is None or target not in closed:
        offered = [one for one in candidates if one in closed] or closed[:2]
        if not offered:
            await _give_up(task, row)
            return
        await _ask_month(task, row, offered)
        return
    amount = guide_read.amount_of_text(text)
    async with task.transaction() as conn:
        month = await records.get_month(conn, *target)
        recorded = await api.recorded_ids(conn)
    if month.guides and not set(row.answers) & {REPLACE, KEEP}:
        await _ask(task, row, ASK_REPLACE, texts_es.MAIL_REPLACE, target, buttons=_replace_buttons(task, row))
        return
    if KEEP in row.answers:
        async with task.transaction() as conn:
            await mail_store.finish(conn, row.id, target)
        return
    if (
        amount is not None
        and month.amount is not None
        and month.amount != amount
        and not set(row.answers) & {USE_GUIDE, KEEP_TYPED}
    ):
        await _ask(
            task,
            row,
            ASK_AMOUNT,
            texts_es.MAIL_AMOUNT,
            target,
            buttons=_amount_buttons(task, row),
            read=_money(amount),
            typed=_money(month.amount),
        )
        return
    uploaded = await api.upload_mail_files(
        api.Seams(seams.live, seams.folders), api.Target(*target, api.GUIDE), (found,), recorded
    )
    if not uploaded:
        raise NoGuideFile(row.message_id)
    await _record(task, row, target, uploaded, amount, month)


async def _file_proof(task: TaskContext, seams: MailSeams, row: mail_store.MailFile) -> None:
    """Save the files of a mail we sent as the proof of the month of the thread's latest guide (R-TX15)."""
    async with task.transaction() as conn:
        if await mail_store.guides_pending(conn, row.thread_id, row.received_at):
            return  # a guide before it is still waiting for its month or an answer: look again later
        target = await mail_store.proof_month(conn, row.thread_id, row.received_at)
    if target is None:
        await _give_up(task, row)
        return
    files = tuple(
        one for one in await seams.mailbox.attachments(row.message_id) if len(one.data) <= seams.max_bytes
    )
    async with task.transaction() as conn:
        recorded = await api.recorded_ids(conn)
    uploaded = await api.upload_mail_files(
        api.Seams(seams.live, seams.folders), api.Target(*target, api.PROOF), files, recorded
    )
    if not uploaded:
        raise NoGuideFile(row.message_id)
    async with task.transaction() as conn:
        await records.lock_month(conn, *target)
        names = await api.record_mail_files(conn, uploaded, api.Target(*target, api.PROOF), task.owner)
        await task.notify(
            conn,
            task.owner,
            texts_es.MAIL_PROOF,
            record=ids.NAME,
            month=f"{bank_api.month_name(target[1])} {target[0]}",
            file=", ".join(names)[:_FILE_MAX_CHARS],
        )
        await mail_store.finish(conn, row.id, target)


def _money(amount: Decimal) -> str:
    return f"{amount:,.2f}"


async def _record(
    task: TaskContext,
    row: mail_store.MailFile,
    target: tuple[int, int],
    uploaded: list[Any],
    amount: Decimal | None,
    seen: records.Month,
) -> None:
    """Record the file, the allowed amount and the row's end, and tell the admin, in one transaction."""
    async with task.transaction() as conn:
        await records.lock_month(conn, *target)
        now = await records.get_month(conn, *target)
        if (now.amount, now.guides) != (seen.amount, seen.guides):
            # The admin typed or attached something meanwhile: the answers given for the old state no
            # longer hold, so forget them and ask again on the next pass.
            stale = {USE_GUIDE, KEEP_TYPED} if now.amount != seen.amount else set()
            stale |= {REPLACE, KEEP} if now.guides != seen.guides else set()
            await mail_store.forget(conn, row.id, frozenset(stale))
            logger.info("tax mail %s: the month changed while filing, asking again", row.id)
            return
        replacing = REPLACE in row.answers
        # A replaced guide's amount does not stand when the new guide gives none (cleared below).
        typed = None if replacing and amount is None else now.amount
        keep_typed = typed is not None and (amount is None or KEEP_TYPED in row.answers or typed == amount)
        if replacing:
            await records.drop_files(conn, *target, api.GUIDE)
            if amount is None:
                await records.clear_amount(conn, *target)
        names = await api.record_mail_files(conn, uploaded, api.Target(*target, api.GUIDE), task.owner)
        write = amount if amount is not None and not keep_typed else None
        if write is not None:
            await records.set_amount(conn, *target, write)
        name = ", ".join(names)[:_FILE_MAX_CHARS]
        month_name = bank_api.month_name(target[1])
        key = f"{target[0]:04d}{target[1]:02d}"
        if write is not None:
            buttons = (button("amount", task.texts[texts_es.FIX_AMOUNT], key),)
            await task.notify(
                conn,
                task.owner,
                texts_es.MAIL_SAVED,
                record=ids.NAME,
                month=f"{month_name} {target[0]}",
                amount=_money(write),
                file=name,
                buttons=buttons,
            )
        elif typed is None:
            buttons = (button("amount", task.texts[texts_es.TYPE_AMOUNT], key),)
            await task.notify(
                conn,
                task.owner,
                texts_es.MAIL_NO_AMOUNT,
                record=ids.NAME,
                month=f"{month_name} {target[0]}",
                file=name,
                buttons=buttons,
            )
        else:
            await task.notify(
                conn,
                task.owner,
                texts_es.MAIL_KEPT_AMOUNT,
                record=ids.NAME,
                month=f"{month_name} {target[0]}",
                file=name,
            )
        await mail_store.finish(conn, row.id, target)


def _replace_buttons(task: TaskContext, row: mail_store.MailFile) -> tuple[Button, ...]:
    return (
        button("mailrep", task.texts[texts_es.REPLACE], f"{row.id}_y"),
        button("mailrep", task.texts[texts_es.KEEP_CURRENT], f"{row.id}_n"),
    )


def _amount_buttons(task: TaskContext, row: mail_store.MailFile) -> tuple[Button, ...]:
    return (
        button("mailamt", task.texts[texts_es.USE_GUIDE_AMOUNT], f"{row.id}_g"),
        button("mailamt", task.texts[texts_es.KEEP_TYPED_AMOUNT], f"{row.id}_t"),
    )


async def _ask(
    task: TaskContext,
    row: mail_store.MailFile,
    asked: str,
    text_id: str,
    target: tuple[int, int],
    *,
    buttons: tuple[Button, ...],
    **values: object,
) -> None:
    """Park the mail and send the admin one question with its buttons."""
    async with task.transaction() as conn:
        await mail_store.ask(conn, row.id, asked)
        await task.notify(
            conn,
            task.owner,
            text_id,
            record=ids.NAME,
            month=f"{bank_api.month_name(target[1])} {target[0]}",
            buttons=buttons,
            **values,
        )


async def _ask_month(task: TaskContext, row: mail_store.MailFile, months: list[tuple[int, int]]) -> None:
    """Park the mail and ask which month it is of, offering the months the mail and guide named (IM-120)."""
    buttons = tuple(
        button(
            "mailmonth",
            f"{bank_api.month_name(month).capitalize()} {year}",
            f"{row.id}_{year:04d}{month:02d}",
        )
        for year, month in months[:4]
    )
    async with task.transaction() as conn:
        await mail_store.ask(conn, row.id, ASK_MONTH)
        await task.notify(conn, task.owner, texts_es.MAIL_MONTH, record=ids.NAME, buttons=buttons)
