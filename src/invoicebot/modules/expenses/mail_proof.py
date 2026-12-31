"""The payment proof the owner mailed back in the thread of the invoice (R-G79).

An expense opened from an invoice that came by mail, and whose payment has no proof, looks in that mail's
thread for the messages the company's own mailbox SENT (the provider's own mark, never the From text) with an
image or a PDF. Each file is read like a proof sent by chat (``reading.read_proof``): the payment's amount,
currency and day, all three equal, and the file is filed as the proof; anything else is asked once.

Every file decided is written down in ``expenses_mail_proofs`` under its message and its bytes' digest, so
no file is read twice and one is never filed on two expenses. The chat offer of the proof (GA-664) waits
while the mail is looked at, and goes out only when the mail holds nothing (``expenses_mail_offers``).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from collections import Counter
from collections.abc import Awaitable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import PurePosixPath
from typing import Any, Final

from psycopg import AsyncConnection

from invoicebot.channels.base import Button
from invoicebot.kernel import invoice_mail_lookup, shown
from invoicebot.kernel.files import MediaFile, MediaUnavailable, kind_of
from invoicebot.kernel.log import error_where
from invoicebot.kernel.mail import CompanyMail, EveryFile, ReadMail
from invoicebot.kernel.registry import TaskContext
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.expenses import (
    api,
    capture_proof,
    changes,
    drive,
    expenses,
    reading,
    rights,
)
from invoicebot.modules.expenses.mail_filing import MAX_BYTES
from invoicebot.modules.expenses.records import ExpensesEnv, Payment

Conn = AsyncConnection[Any]

logger = logging.getLogger(__name__)

FILED: Final = "GA-752"
ASK: Final = "GA-753"
ANSWER_YES: Final = "GA-754"
ANSWER_NO: Final = "GA-755"
REFUSED: Final = "GA-756"
BUTTON: Final = "mproof"

#: What a sent message may carry as a proof, and the caps of the mail files of other modules.
_SUFFIXES: Final = frozenset({".pdf", ".jpg", ".jpeg", ".png"})
_MAX_FILES: Final = 10
#: The newest sent messages of a thread that are looked at, and the other side's read to tell its files.
_MAX_MESSAGES: Final = 6
_MAX_OTHER_MESSAGES: Final = 6
#: A picture smaller than this is a logo or a signature, never a proof.
_MIN_BYTES: Final = 6_000
_IGNORED_LABELS: Final = frozenset({"SPAM", "TRASH"})
_MAX_TARGETS: Final = 5
#: An expense is looked at again no sooner than this, and its chat offer waits no longer than the second.
_LOOK_EVERY_SECONDS: Final = 600
_OFFER_WAIT_MINUTES: Final = 60
#: An expense whose chat offer is held is looked at every ten minutes, any other one every hour.
_LOOK_SLOW_SECONDS: Final = 3600
_RECENT_DAYS: Final = 60
_NAME_MAX: Final = 40

#: A file may be filed without asking only when its text tells the RESULT of a bank operation. The words
#: alone are not enough: a supplier's paper also says "pago por transferencia" or "aceptamos Yape" ...
_BANK_SIGN: Final = re.compile(
    r"(numero|nro\.?|n\.?[°o]\.?) de operacion[\s:.#-]{0,30}\d{4,}"
    r"|(transferencia|operacion|pago) (exitos[ao]|realizad[ao])"
    r"|^[^\S\n]*constancia de (pago|transferencia|operacion)",
    re.MULTILINE,
)
#: ... and nothing a commercial paper shows (an invoice, a pro forma and so on), nor an instruction to pay.
_PAPER_SIGN: Final = re.compile(
    r"factura|boleta|pro[\s-]?forma|cotizacion|presupuesto|liquidacion|estado de cuenta|quotation|invoice"
    r"|receipt|recibo por honorarios|nota de (venta|debito|credito|pedido)|orden de (servicio|compra)"
    r"|\btickets?\b|bol\.? ?venta|\breservas?\b"
    r"|\b(enviar|envie|envienos|adjuntar|adjunte|adjuntenos|indicar|indique|indiquenos|remitir|remita)\b"
)
_REASON_EXACT: Final = "Coincide con el pago, pero no estoy seguro de que sea la constancia."
_REASON_PARTIAL: Final = (
    "Coincide con el pago, pero no pude revisar todo el hilo y no estoy seguro de que sea la constancia."
)
_REASON_UNREAD: Final = "No pude leerlo bien."


class _MailboxDown(Exception):
    """The company mailbox could not be read now; the expense is looked at again later."""


async def _mailbox[T](call: Awaitable[T]) -> T:
    """Await a mailbox call; only its own outage is the mailbox's (a Drive failure is not)."""
    try:
        return await call
    except StorageUnavailable as err:
        raise _MailboxDown from err


@dataclass(frozen=True)
class Target:
    """An expense that waits for its payment proof, the mail it came from and who it was opened for."""

    expense_id: int
    number: str
    person: str
    thread_id: str
    since: datetime


@dataclass(frozen=True)
class _File:
    """One file of a sent message that may be a proof."""

    message_id: str
    media: MediaFile
    sha: str


_WAITING = """
EXISTS (SELECT 1 FROM expenses_documents d
        WHERE d.expense_id = e.id AND d.kind = 'payment_proof' AND d.expected AND d.file_id IS NULL)
"""

_TARGETS = f"""
SELECT e.id, e.number, c.person, c.capture_id
FROM expenses_expenses e
JOIN expenses_captured c ON c.expense_id = e.id AND c.state = 'done'
LEFT JOIN expenses_mail_offers o ON o.expense_id = e.id
LEFT JOIN expenses_mail_looks l ON l.expense_id = e.id
WHERE e.state <> 'cancelled'
  AND {_WAITING}
  AND e.created_at > now() - make_interval(days => %s)
  AND (l.at IS NULL
       OR l.at < now() - make_interval(secs => CASE WHEN o.state = 'deferred' THEN %s ELSE %s END))
ORDER BY (o.state = 'deferred') DESC NULLS LAST, l.at NULLS FIRST, e.id
"""  # noqa: S608  # nosec B608  # fixed text

#: The expenses, among those of some captures, that still wait for their proof, oldest first, and whether
#: each may still take a file: not when it already decided it, nor when it is too old to be looked at.
_SIBLINGS = f"""
SELECT e.id,
       e.created_at > now() - make_interval(days => %s) AND NOT EXISTS (
           SELECT 1 FROM expenses_mail_proofs p WHERE p.expense_id = e.id AND p.sha256 = %s) AS open
FROM expenses_expenses e
JOIN expenses_captured c ON c.expense_id = e.id AND c.state = 'done'
WHERE c.capture_id = ANY(%s) AND e.id <> %s AND e.state <> 'cancelled' AND {_WAITING}
ORDER BY e.id
"""  # noqa: S608  # nosec B608  # fixed text


async def _targets(conn: Conn) -> list[Target]:
    """The due expenses that came from a mailed invoice, in the order they are looked at, at most a run's."""
    cur = await conn.execute(_TARGETS, (_RECENT_DAYS, _LOOK_EVERY_SECONDS, _LOOK_SLOW_SECONDS))
    due = await cur.fetchall()
    threads = await invoice_mail_lookup.threads_of(conn, [row[3] for row in due])
    found = [
        Target(
            expense_id, number, person or "", threads[capture_id].thread_id, threads[capture_id].received_at
        )
        for expense_id, number, person, capture_id in due
        if capture_id in threads
    ]
    return found[:_MAX_TARGETS]


async def sweep(env: ExpensesEnv, task: TaskContext) -> list[str]:
    """Look for the proof of every expense that waits for one; return what was left for the next run.

    A chat offer held longer than the wait goes out first, whatever the mailbox does. Nothing else happens
    without the company mailbox and a reader. One expense that fails never stops the others, and a mailbox
    that cannot be read is logged, not reported as a capture left over.
    """
    await _release_overdue(task)
    if env.company_mail is None or env.reader is None:
        return []
    async with task.transaction() as conn:
        targets = await _targets(conn)
    left: list[str] = []
    down: list[int] = []
    for target in targets:
        try:
            await look(env, task, target)
        except _MailboxDown:
            down.append(target.expense_id)
        except MediaUnavailable:
            left.append(f"{target.expense_id} (unavailable)")
        except Exception as err:  # one expense must not starve the next
            left.append(f"{target.expense_id} ({type(err).__name__} at {error_where(err)})")
    if down:
        logger.warning("mail proof: the mailbox could not be read (expenses %s)", down)
    return left


async def look(env: ExpensesEnv, task: TaskContext, target: Target) -> str:
    """Look in the thread for ``target``'s proof; return ``filed``, ``asked`` or ``none``.

    The expense counts as looked at even when the look fails.

    Raises:
        _MailboxDown: the mailbox could not be read; the expense is looked at again later.
        MediaUnavailable: the reader could not read a file now.
    """
    try:
        outcome = await _look(env, task, target)
    finally:
        await _stamp(task, target)
    await _settle_offer(task, target, outcome)
    return outcome


async def _stamp(task: TaskContext, target: Target) -> None:
    async with task.transaction() as conn:
        await conn.execute(
            "INSERT INTO expenses_mail_looks (expense_id) VALUES (%s) "
            "ON CONFLICT (expense_id) DO UPDATE SET at = now()",
            (target.expense_id,),
        )


async def _look(env: ExpensesEnv, task: TaskContext, target: Target) -> str:
    mailbox = env.company_mail
    if mailbox is None or env.reader is None:
        return "none"
    async with task.transaction() as conn:
        if await _question_open(conn, target):
            return "asked"  # one question at a time in a thread: nothing is read until it is answered
        finished = await _finished_messages(conn, target.expense_id)
        known = await _filed_hashes(conn)
        decided = await _decided(conn, target.expense_id)
    all_heads = list(await _mailbox(mailbox.thread_headers(target.thread_id)))
    heads = [
        head
        for head in all_heads
        if head.sent and not head.labels & _IGNORED_LABELS and head.received >= target.since
    ][-_MAX_MESSAGES:]
    todo = [head for head in heads if head.id not in finished]
    # One message at a time is kept in memory: the first pass keeps only each file's digest, to tell a logo
    # that is in two messages from a proof.
    seen_in = Counter[str]()
    for head in todo:
        seen_in.update({one.sha for one in (await _files(mailbox, head.id))[0]})
    run = _Run(
        env,
        task,
        target,
        known=known,
        decided=decided,
        repeated={sha for sha, count in seen_in.items() if count > 1},
        # their messages count whatever their label: one in the trash or marked spam still sent the file
        theirs=[head for head in all_heads if not head.sent and "DRAFT" not in head.labels],
        outcome="none",
        received={head.id: head.received for head in heads},
    )
    for head in todo:
        complete = await run.message(head.id)
        if run.stop or run.outcome in {"filed", "asked"}:
            return run.outcome
        if complete:
            await _done(task, target, head.id)
    # a failing read (raised above) asks nothing: the next look retries, and the failed file may be the proof
    if run.pending is not None and run.outcome == "none" and not run.stop:
        await run.ask_pending()
    return run.outcome


@dataclass
class _Run:
    """One look at one expense: what is shared by its files, and what has come out so far."""

    env: ExpensesEnv
    task: TaskContext
    target: Target
    known: set[str]
    #: The digests already decided for this expense, in any message.
    decided: set[str]
    repeated: set[str]
    #: The thread's messages the company did not send (the invoice's own mail included).
    theirs: list[ReadMail]
    outcome: str
    #: When each sent message of the thread came.
    received: dict[str, datetime]
    #: The expense's proof came another way meanwhile: nothing more is asked.
    stop: bool = False
    #: The first file that does not fit but may be asked about: asked only when no file fits exactly.
    pending: tuple[_File, reading.ProofReading, str] | None = None
    _theirs_files: dict[str, tuple[set[str], bool]] = field(default_factory=dict)

    async def message(self, message_id: str) -> bool:
        """Decide the files of one sent message; True when every one is decided for this expense."""
        mailbox, reader = self.env.company_mail, self.env.reader
        if mailbox is None or reader is None:
            return False
        files, over = await _files(mailbox, message_id)
        if over:
            return True  # too many files to take one by one: left to the chat offer, never dropped in silence
        complete = True
        for one in files:
            if one.sha in self.decided:
                continue
            if one.sha in self.known:
                await self._record(one, "not_proof")
                continue
            theirs, other_complete = await self._other_side(self.received.get(message_id))
            if one.sha in theirs:
                await self._record(one, "not_proof")
                continue
            ext = kind_of(one.media.data) or "png"
            text = (await reader.read(MediaFile(one.media.data, drive.EXTENSIONS[ext], one.media.name))).text
            if not await self._decide(one, text, other_complete=other_complete):
                complete = False
            if self.stop or self.outcome == "filed":
                return True
        return complete

    async def ask_pending(self) -> None:
        """No file of the thread fit exactly: ask about the first one that did not fit."""
        if self.pending is not None:
            await self._ask(*self.pending)

    async def _record(self, one: _File, state: str) -> None:
        await _record(self.task, one, self.target.expense_id, state)
        self.decided.add(one.sha)

    async def _decide(self, one: _File, text: str, *, other_complete: bool) -> bool:
        """File, ask about or leave one file read as ``text``; False when it is left for a later look."""
        env, task, target = self.env, self.task, self.target
        found = reading.read_proof(text, task.now().astimezone(env.tz).date())
        async with task.transaction() as conn:
            expense = await expenses.get(conn, target.expense_id)
            mine = await expenses.payments(conn, target.expense_id)
            others = await _siblings(conn, target, one.sha)
            shared = await _decided_elsewhere(conn, one.sha, target.expense_id)
        exact_here = any(_matches(found, payment) for payment in mine)
        exact_there = [
            expense_id for expense_id, payments in others if any(_matches(found, p) for p in payments)
        ]
        if one.sha in self.repeated and not (exact_here and not exact_there):
            await self._record(one, "not_proof")  # in two messages, no proof: a logo
            return True
        if exact_here and not exact_there:
            doc = None if expense is None else expense.invoice_doc
            return await self._file_or_ask(
                one, found, text, doc, other_complete=other_complete, shared=shared
            )
        if exact_here:
            # Several expenses of the thread fit: only the oldest is asked; the others wait for its answer.
            return target.expense_id < min(exact_there) and await self._ask(one, found, _REASON_EXACT)
        if exact_there:
            await self._record(one, "not_proof")  # it is another expense's file
            return True
        # Fits no payment: ask only when the amount is one of this expense's or it is the thread's only one.
        if any(_same_amount(found, payment) for payment in mine) or not others:
            # A later file of the thread may still fit exactly: the question waits until all were read.
            if self.pending is None:
                self.pending = (one, found, _differs(found, mine))
            return False
        await self._record(one, "not_proof")
        return True

    async def _file_or_ask(
        self,
        one: _File,
        found: reading.ProofReading,
        text: str,
        doc: str | None,
        *,
        other_complete: bool,
        shared: bool,
    ) -> bool:
        """The file fits the payment alone: file it when it is safe, else ask."""
        if not self._safe(found, text, doc, other_complete=other_complete and not shared):
            return await self._ask(one, found, _REASON_EXACT if other_complete else _REASON_PARTIAL)
        if await _file(self.env, self.task, self.target, one):
            self.outcome = "filed"
        else:
            self.stop = True  # the proof came another way meanwhile: nothing is asked
        return True

    @staticmethod
    def _safe(
        found: reading.ProofReading, text: str, invoice_doc: str | None, *, other_complete: bool
    ) -> bool:
        """Say whether a file that fits the payment may be filed without asking (R-G79).

        It must read as a bank voucher, show nothing of a commercial paper (nor the invoice's own number),
        and the other side's files must all have been read and not hold it.
        """
        folded = reading.fold(text)
        doc = _squash(invoice_doc or "")
        return (
            not found.other_amounts
            and found.receipt_no is None
            and reading.doc_from_text(text) is None
            and _BANK_SIGN.search(folded) is not None
            and _PAPER_SIGN.search(folded) is None
            and not (len(doc) >= 4 and doc in _squash(text))
            and other_complete
        )

    def _sent_on(self, one: _File) -> str:
        when = self.received.get(one.message_id)
        return "" if when is None else f"{when.astimezone(self.env.tz):%d/%m/%Y}"

    async def _ask(self, one: _File, found: reading.ProofReading, reason: str) -> bool:
        if self.outcome == "asked":
            return False  # one question at a time: the file is looked at again later
        if await _ask(self.task, self.target, one, self._sent_on(one), found, reason):
            self.outcome = "asked"
            self.decided.add(one.sha)
        return True

    async def _other_side(self, before: datetime | None) -> tuple[set[str], bool]:
        """The digests of the files the other side sent BEFORE ``before``, and whether all were read.

        Theirs that came later may quote our own image: they never turn our proof into someone else's.
        """
        mailbox = self.env.company_mail
        earlier = [head for head in self.theirs if before is None or head.received < before]
        if mailbox is None or len(earlier) > _MAX_OTHER_MESSAGES:
            return set(), False
        found: set[str] = set()
        complete = True
        for head in earlier:
            if head.id not in self._theirs_files:
                every = await _mailbox(mailbox.every_file(head.id))
                self._theirs_files[head.id] = await asyncio.to_thread(_digests, every), every.complete
            digests, whole = self._theirs_files[head.id]
            complete = complete and whole
            found |= digests
        return found, complete


def _digests(every: EveryFile) -> set[str]:
    return {hashlib.sha256(one.data).hexdigest() for one in every.files}


def _squash(text: str) -> str:
    """Letters and digits only, lower-cased and unaccented: F001-123 and "F001 123" are one number."""
    return re.sub(r"[^0-9a-z]", "", reading.fold(text))


def _differs(found: reading.ProofReading, mine: list[Payment]) -> str:
    """Say in a few words what the file reads that is not the payment's (GA-753)."""
    if found.amount is None and found.paid_on is None:
        return _REASON_UNREAD
    parts = []
    if not any(_same_amount(found, p) for p in mine):
        parts.append("el monto")
    if not any(found.paid_on == p.paid_on for p in mine):
        parts.append("el día")
    return f"No coincide con el pago ({' y '.join(parts)})." if parts else _REASON_EXACT


def _matches(found: reading.ProofReading, payment: Payment) -> bool:
    """Say whether a proof's amount, currency and day are those of a payment of ours still without proof."""
    return (
        payment.direction == "out"
        and payment.proof_document_id is None
        and found.amount == payment.amount
        and found.currency == payment.currency
        and found.paid_on == payment.paid_on
    )


def _same_amount(found: reading.ProofReading, payment: Payment) -> bool:
    return (
        payment.direction == "out"
        and payment.proof_document_id is None
        and found.amount == payment.amount
        and found.currency == payment.currency
    )


async def _siblings(conn: Conn, target: Target, sha: str) -> list[tuple[int, list[Payment]]]:
    """The other expenses of the same thread that wait for their proof, with the payments ``sha`` may prove.

    One that already decided the file has none: it still waits, but this file is not for it.
    """
    captures = await invoice_mail_lookup.captures_of_thread(conn, target.thread_id)
    cur = await conn.execute(_SIBLINGS, (_RECENT_DAYS, sha, captures, target.expense_id))
    return [
        (expense_id, await expenses.payments(conn, expense_id) if may_take else [])
        for expense_id, may_take in await cur.fetchall()
    ]


async def _finished_messages(conn: Conn, expense_id: int) -> set[str]:
    """The messages whose every file was decided for this expense."""
    cur = await conn.execute("SELECT done FROM expenses_mail_looks WHERE expense_id = %s", (expense_id,))
    row = await cur.fetchone()
    return set(row[0]) if row else set()


async def _done(task: TaskContext, target: Target, message_id: str) -> None:
    async with task.transaction() as conn:
        await conn.execute(
            "INSERT INTO expenses_mail_looks (expense_id, done) VALUES (%s, ARRAY[%s]) "
            "ON CONFLICT (expense_id) DO UPDATE "
            "SET done = array_append(array_remove(expenses_mail_looks.done, %s), %s)",
            (target.expense_id, message_id, message_id, message_id),
        )


async def _decided(conn: Conn, expense_id: int) -> set[str]:
    """The digests already asked, refused, filed or dismissed for this expense, in any message."""
    cur = await conn.execute("SELECT sha256 FROM expenses_mail_proofs WHERE expense_id = %s", (expense_id,))
    return {row[0] for row in await cur.fetchall()}


async def _decided_elsewhere(conn: Conn, sha: str, expense_id: int) -> bool:
    """Whether another expense of the thread refused this file ("No"): it is then asked, never filed."""
    cur = await conn.execute(
        "SELECT EXISTS (SELECT 1 FROM expenses_mail_proofs "
        "WHERE sha256 = %s AND expense_id <> %s AND state = 'refused')",
        (sha, expense_id),
    )
    row = await cur.fetchone()
    return bool(row and row[0])


_QUESTION_OPEN = f"""
SELECT EXISTS (
    SELECT 1 FROM expenses_mail_proofs p
    JOIN expenses_expenses e ON e.id = p.expense_id
    LEFT JOIN expenses_captured c ON c.expense_id = p.expense_id
    WHERE p.state = 'asked' AND (p.expense_id = %s OR c.capture_id = ANY(%s))
      AND e.state <> 'cancelled' AND {_WAITING})
"""  # noqa: S608  # nosec B608  # fixed text


async def _question_open(conn: Conn, target: Target) -> bool:
    """Whether a question about a file waits for its answer on any expense of this expense's thread.

    One about an expense that was cancelled, or that got its proof another way, waits for nothing.
    """
    captures = await invoice_mail_lookup.captures_of_thread(conn, target.thread_id)
    cur = await conn.execute(_QUESTION_OPEN, (target.expense_id, captures))
    row = await cur.fetchone()
    return bool(row and row[0])


async def wake_thread(conn: Conn, expense_id: int) -> None:
    """Make the expenses of this expense's thread due for a look again: an answer was given."""
    cur = await conn.execute(
        "SELECT capture_id FROM expenses_captured WHERE expense_id = %s AND state = 'done'", (expense_id,)
    )
    mine = [row[0] for row in await cur.fetchall()]
    captures = {*mine}
    for one in (await invoice_mail_lookup.threads_of(conn, mine)).values():
        captures.update(await invoice_mail_lookup.captures_of_thread(conn, one.thread_id))
    await conn.execute(
        "UPDATE expenses_mail_looks SET at = 'epoch' WHERE expense_id IN "
        "(SELECT expense_id FROM expenses_captured WHERE capture_id = ANY(%s))",
        (list(captures),),
    )


async def _filed_hashes(conn: Conn) -> set[str]:
    """The digests already filed as a proof on any expense: a file never serves two."""
    cur = await conn.execute("SELECT sha256 FROM expenses_mail_proofs WHERE state = 'filed'")
    return {row[0] for row in await cur.fetchall()}


async def _files(mailbox: CompanyMail, message_id: str) -> tuple[list[_File], bool]:
    """Return the files that may be proofs of one message, and whether there were more than a look takes.

    A picture smaller than ``_MIN_BYTES`` is a logo and is dropped first, so it never takes a place.
    """
    found = [
        _File(message_id, media, hashlib.sha256(media.data).hexdigest())
        for media in await _mailbox(mailbox.attachments(message_id, inline=True))
        if PurePosixPath(media.name.lower()).suffix in _SUFFIXES
        and _MIN_BYTES <= len(media.data) <= MAX_BYTES
        and kind_of(media.data) is not None
    ]
    return found[:_MAX_FILES], len(found) > _MAX_FILES


async def _record(task: TaskContext, one: _File, expense_id: int, state: str) -> None:
    """Write the decision about a file; one another run already wrote stays as it is."""
    async with task.transaction() as conn:
        await conn.execute(
            "INSERT INTO expenses_mail_proofs (message_id, sha256, expense_id, name, state) "
            "VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
            (one.message_id, one.sha, expense_id, one.media.name[:_NAME_MAX], state),
        )


async def _file(env: ExpensesEnv, task: TaskContext, target: Target, one: _File) -> bool:
    """File the proof and tell the person in one line; False when already decided or the expense moved."""
    ext = kind_of(one.media.data) or "png"
    # shortcut: two unproven payments of one expense share one expected proof document, so the first filed
    # takes it; the owner can add the other proof by chat.
    async with env.lock, task.transaction() as conn:
        expense = await expenses.get(conn, target.expense_id)
        if expense is None or not any(
            d.kind == capture_proof.PROOF_KIND
            for d in changes.waiting(await expenses.documents(conn, expense.id))
        ):
            return False
        cur = await conn.execute(
            "INSERT INTO expenses_mail_proofs (message_id, sha256, expense_id, name, state) "
            "VALUES (%s, %s, %s, %s, 'filed') ON CONFLICT DO NOTHING RETURNING id",
            (one.message_id, one.sha, target.expense_id, one.media.name[:_NAME_MAX]),
        )
        if await cur.fetchone() is None:
            return False
        person = await _addressee(task, conn, target.person)
        document = await api.file_document(
            conn,
            rights.OWNER_AREAS,
            env,
            person=person,
            expense_id=expense.id,
            kind=capture_proof.PROOF_KIND,
            label=None,
            data=one.media.data,
            ext=ext,
            mime=drive.EXTENSIONS[ext],
            invoice=None,
            now=task.now(),
        )
        await task.notify(
            conn,
            person,
            FILED,
            record=expense.number,
            number=expense.number,
            path=drive.place_of(document.kind, document.file_name or ""),
        )
    return True


async def _ask(
    task: TaskContext, target: Target, one: _File, sent: str, found: reading.ProofReading, reason: str
) -> bool:
    """Ask once whether the file is the proof; True when asked (a file already decided is not asked again)."""
    async with task.transaction() as conn:
        cur = await conn.execute(
            "INSERT INTO expenses_mail_proofs (message_id, sha256, expense_id, name, state) "
            "VALUES (%s, %s, %s, %s, 'asked') ON CONFLICT DO NOTHING RETURNING id",
            (one.message_id, one.sha, target.expense_id, one.media.name[:_NAME_MAX]),
        )
        row = await cur.fetchone()
        if row is None:
            return False
        await task.notify(
            conn,
            await _addressee(task, conn, target.person),
            ASK,
            record=target.number,
            buttons=(
                Button(id=f"gas_{BUTTON}_{row[0]}_y", title=task.texts[ANSWER_YES]),
                Button(id=f"gas_{BUTTON}_{row[0]}_n", title=task.texts[ANSWER_NO]),
            ),
            number=target.number,
            file=shown.file_name(one.media.name, _NAME_MAX),
            sent=sent,
            read=_read_as(found),
            reason=reason,
        )
    return True


_SYMBOLS: Final = {"PEN": "S/", "USD": "US$"}


def _read_as(found: reading.ProofReading) -> str:
    """What the reader found in a file, in a few words for the person to decide by (GA-753)."""
    parts = []
    if found.amount is not None:
        parts.append(f"{_SYMBOLS.get(found.currency or '', found.currency or '')} {found.amount:.2f}".strip())
    if found.paid_on is not None:
        parts.append(f"el {found.paid_on:%d/%m/%Y}")
    return " ".join(parts) if parts else "no pude leer el monto ni el día"


async def _addressee(task: TaskContext, conn: Conn, person: str) -> str:
    """Who is told: the person the expense was opened for while they still hold Gastos, else the owner."""
    if person and (person == task.owner or person in await task.holders(conn, rights.AREA)):
        return person
    return task.owner


async def _release_overdue(task: TaskContext) -> None:
    """Send the chat offers that were held longer than the wait and have no question open.

    Each expense has its own transaction and guard: one that fails never keeps the others' offers back.
    """
    async with task.transaction() as conn:
        cur = await conn.execute(
            "SELECT expense_id, person FROM expenses_mail_offers o WHERE state = 'deferred' "
            "AND at < now() - make_interval(mins => %s) "
            "AND NOT EXISTS (SELECT 1 FROM expenses_mail_proofs p "
            "WHERE p.expense_id = o.expense_id AND p.state = 'asked')",
            (_OFFER_WAIT_MINUTES,),
        )
        overdue = await cur.fetchall()
    for expense_id, person in overdue:
        try:
            async with task.transaction() as conn:
                person = await _addressee(task, conn, person or "")
                await conn.execute(
                    "UPDATE expenses_mail_offers SET state = 'sent' WHERE expense_id = %s", (expense_id,)
                )
                await capture_proof.offer(task, conn, expense_id, person, defer=False)
        except Exception as err:  # one failed offer must not hold the others back
            logger.warning(
                "mail proof: the held offer of expense %s failed: %s", expense_id, type(err).__name__
            )


async def _settle_offer(task: TaskContext, target: Target, outcome: str) -> None:
    """Send the held chat offer when the mail holds nothing; drop it once a proof is filed.

    While a question about a file waits for its answer, that question stands in for the offer: the offer goes
    out at the answer ("No", or a file the mail no longer has), or when the proof is filed it is dropped.
    """
    if outcome == "asked":
        return
    async with task.transaction() as conn:
        cur = await conn.execute(
            "SELECT person FROM expenses_mail_offers WHERE expense_id = %s AND state = 'deferred'",
            (target.expense_id,),
        )
        row = await cur.fetchone()
        if row is None:
            return
        await conn.execute(
            "UPDATE expenses_mail_offers SET state = 'sent' WHERE expense_id = %s", (target.expense_id,)
        )
        if outcome == "none":
            await capture_proof.offer(
                task, conn, target.expense_id, await _addressee(task, conn, row[0] or ""), defer=False
            )
