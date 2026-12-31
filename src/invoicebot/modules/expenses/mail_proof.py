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

import hashlib
import logging
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePosixPath
from typing import Any, Final

from psycopg import AsyncConnection

from invoicebot.channels.base import Button
from invoicebot.kernel import shown
from invoicebot.kernel.files import MediaFile, MediaUnavailable, kind_of
from invoicebot.kernel.log import error_where
from invoicebot.kernel.mail import CompanyMail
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
_MAX_FILES: Final = 4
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
SELECT e.id, e.number, c.person, m.thread_id, m.received_at
FROM expenses_expenses e
JOIN expenses_captured c ON c.expense_id = e.id AND c.state = 'done'
JOIN inbox_invoice_reads r ON r.capture_id = c.capture_id AND r.outcome = 'registered'
JOIN inbox_mail m ON m.message_id = r.message_id
LEFT JOIN expenses_mail_offers o ON o.expense_id = e.id
LEFT JOIN expenses_mail_looks l ON l.expense_id = e.id
WHERE e.state <> 'cancelled'
  AND {_WAITING}
  AND (o.state = 'deferred' OR e.created_at > now() - make_interval(days => %s))
  AND (l.at IS NULL
       OR l.at < now() - make_interval(secs => CASE WHEN o.state = 'deferred' THEN %s ELSE %s END))
ORDER BY (o.state = 'deferred') DESC NULLS LAST, l.at NULLS FIRST, e.id
LIMIT %s
"""  # noqa: S608  # fixed text

#: The other expenses opened from the same mail thread that still wait for their proof, oldest first.
_SIBLINGS = f"""
SELECT e.id
FROM expenses_expenses e
JOIN expenses_captured c ON c.expense_id = e.id AND c.state = 'done'
JOIN inbox_invoice_reads r ON r.capture_id = c.capture_id AND r.outcome = 'registered'
JOIN inbox_mail m ON m.message_id = r.message_id
WHERE m.thread_id = %s AND e.id <> %s AND e.state <> 'cancelled' AND {_WAITING}
ORDER BY e.id
"""  # noqa: S608  # fixed text


async def _targets(conn: Conn) -> list[Target]:
    cur = await conn.execute(_TARGETS, (_RECENT_DAYS, _LOOK_EVERY_SECONDS, _LOOK_SLOW_SECONDS, _MAX_TARGETS))
    return [
        Target(expense_id, number, person or "", thread_id, received)
        for expense_id, number, person, thread_id, received in await cur.fetchall()
    ]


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
    for target in targets:
        try:
            await look(env, task, target)
        except StorageUnavailable:
            logger.warning("mail proof: the mailbox could not be read (expense %s)", target.expense_id)
        except MediaUnavailable:
            left.append(f"{target.expense_id} (unavailable)")
        except Exception as err:  # one expense must not starve the next
            left.append(f"{target.expense_id} ({type(err).__name__} at {error_where(err)})")
    return left


async def look(env: ExpensesEnv, task: TaskContext, target: Target) -> str:
    """Look in the thread for ``target``'s proof; return ``filed``, ``asked`` or ``none``.

    The expense counts as looked at even when the look fails.

    Raises:
        StorageUnavailable: the mailbox could not be read; the expense is looked at again later.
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
    all_heads = [
        head for head in await mailbox.thread_headers(target.thread_id) if not head.labels & _IGNORED_LABELS
    ]
    heads = [head for head in all_heads if head.sent and head.received >= target.since][-_MAX_MESSAGES:]
    async with task.transaction() as conn:
        finished = await _finished_messages(conn, target.expense_id)
        known = await _filed_hashes(conn)
        asking = await _asking(conn, target.expense_id)
    todo = [head for head in heads if head.id not in finished]
    # One message at a time is kept in memory: the first pass keeps only each file's digest, to tell a logo
    # that is in two messages from a proof.
    seen_in = Counter[str]()
    for head in todo:
        seen_in.update({one.sha for one in await _files(mailbox, head.id)})
    run = _Run(
        env,
        task,
        target,
        known=known,
        repeated={sha for sha, count in seen_in.items() if count > 1},
        theirs=[head.id for head in all_heads if not head.sent][-_MAX_OTHER_MESSAGES:],
        theirs_cut=sum(1 for head in all_heads if not head.sent) > _MAX_OTHER_MESSAGES,
        outcome="asked" if asking else "none",
    )
    for head in todo:
        complete = await run.message(head.id)
        if run.outcome == "filed":
            return "filed"
        if complete:
            await _done(task, target, head.id)
    return run.outcome


@dataclass
class _Run:
    """One look at one expense: what is shared by its files, and what has come out so far."""

    env: ExpensesEnv
    task: TaskContext
    target: Target
    known: set[str]
    repeated: set[str]
    #: The thread's messages the company did not send (the invoice's own mail included), newest last.
    theirs: list[str]
    theirs_cut: bool
    outcome: str
    _theirs_hashes: set[str] | None = None

    async def message(self, message_id: str) -> bool:
        """Decide the files of one sent message; True when every one is decided for this expense."""
        mailbox, reader = self.env.company_mail, self.env.reader
        if mailbox is None or reader is None:
            return False
        files = await _files(mailbox, message_id)
        async with self.task.transaction() as conn:
            decided = await _decided(conn, message_id, self.target.expense_id)
        complete = True
        for one in files:
            if one.sha in decided:
                continue
            if one.sha in self.known or len(one.media.data) < _MIN_BYTES:
                await _record(self.task, one, self.target.expense_id, "not_proof")
                continue
            if one.sha in await self._other_side():
                await _record(self.task, one, self.target.expense_id, "not_proof")
                continue
            ext = kind_of(one.media.data) or "png"
            text = (await reader.read(MediaFile(one.media.data, _MIME[ext], one.media.name))).text
            if not await self._decide(one, text):
                complete = False
            if self.outcome == "filed":
                return True
        return complete

    async def _decide(self, one: _File, text: str) -> bool:
        """File, ask about or leave one file read as ``text``; False when it is left for a later look."""
        env, task, target = self.env, self.task, self.target
        found = reading.read_proof(text, task.now().astimezone(env.tz).date())
        async with task.transaction() as conn:
            mine = await expenses.payments(conn, target.expense_id)
            others = await _siblings(conn, target)
        exact_here = any(_matches(found, payment) for payment in mine)
        exact_there = [
            expense_id for expense_id, payments in others if any(_matches(found, p) for p in payments)
        ]
        if one.sha in self.repeated and not (exact_here and not exact_there):
            await _record(task, one, target.expense_id, "not_proof")  # in two messages, no proof: a logo
            return True
        if exact_here and not exact_there:
            if self._safe(found, text) and await _file(env, task, target, one):
                self.outcome = "filed"
                return True
            return await self._ask(one)
        if exact_here or exact_there:
            # Several expenses of the thread fit: only the oldest is asked; if it is another's, leave it.
            return exact_here and target.expense_id < min(exact_there) and await self._ask(one)
        # Fits no payment: ask only when the amount is one of this expense's or it is the thread's only one.
        return (any(_same_amount(found, payment) for payment in mine) or not others) and await self._ask(one)

    def _safe(self, found: reading.ProofReading, text: str) -> bool:
        """Say whether a file that fits the payment may be filed without asking (R-G79)."""
        return (
            not found.other_amounts
            and found.receipt_no is None
            and reading.doc_from_text(text) is None
            and not self.theirs_cut
        )

    async def _ask(self, one: _File) -> bool:
        if self.outcome == "asked":
            return False  # one question at a time: the file is looked at again later
        if await _ask(self.task, self.target, one):
            self.outcome = "asked"
        return True

    async def _other_side(self) -> set[str]:
        """The digests of the files the other side of the thread sent: never a payment proof of ours."""
        if self._theirs_hashes is None:
            mailbox = self.env.company_mail
            found: set[str] = set()
            if mailbox is not None:
                for message_id in self.theirs:
                    found |= {one.sha for one in await _files(mailbox, message_id)}
            self._theirs_hashes = found
        return self._theirs_hashes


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
        payment.direction == "out" and found.amount == payment.amount and found.currency == payment.currency
    )


async def _siblings(conn: Conn, target: Target) -> list[tuple[int, list[Payment]]]:
    """The other expenses of the same mail thread that still wait for their proof, with their payments."""
    cur = await conn.execute(_SIBLINGS, (target.thread_id, target.expense_id))
    return [(expense_id, await expenses.payments(conn, expense_id)) for (expense_id,) in await cur.fetchall()]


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


async def _decided(conn: Conn, message_id: str, expense_id: int) -> set[str]:
    cur = await conn.execute(
        "SELECT sha256 FROM expenses_mail_proofs WHERE message_id = %s AND expense_id = %s",
        (message_id, expense_id),
    )
    return {row[0] for row in await cur.fetchall()}


async def _asking(conn: Conn, expense_id: int) -> bool:
    cur = await conn.execute(
        "SELECT EXISTS (SELECT 1 FROM expenses_mail_proofs WHERE expense_id = %s AND state = 'asked')",
        (expense_id,),
    )
    row = await cur.fetchone()
    return bool(row and row[0])


async def _filed_hashes(conn: Conn) -> set[str]:
    """The digests already filed as a proof on any expense: a file never serves two."""
    cur = await conn.execute("SELECT sha256 FROM expenses_mail_proofs WHERE state = 'filed'")
    return {row[0] for row in await cur.fetchall()}


async def _files(mailbox: CompanyMail, message_id: str) -> list[_File]:
    """Return the files that may be proofs of one message: by type first, then the cap."""
    found = [
        _File(message_id, media, hashlib.sha256(media.data).hexdigest())
        for media in await mailbox.attachments(message_id, inline=True)
        if PurePosixPath(media.name.lower()).suffix in _SUFFIXES
        and len(media.data) <= MAX_BYTES
        and kind_of(media.data) is not None
    ]
    return found[:_MAX_FILES]


async def _record(task: TaskContext, one: _File, expense_id: int, state: str) -> bool:
    """Write the decision about a file; False when another run already did (the file is then left alone)."""
    async with task.transaction() as conn:
        cur = await conn.execute(
            "INSERT INTO expenses_mail_proofs (message_id, sha256, expense_id, name, state) "
            "VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING id",
            (one.message_id, one.sha, expense_id, one.media.name[:_NAME_MAX], state),
        )
        return await cur.fetchone() is not None


async def _file(env: ExpensesEnv, task: TaskContext, target: Target, one: _File) -> bool:
    """File the proof and tell the person in one line; False when already decided or the expense moved."""
    ext = kind_of(one.media.data) or "png"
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
        person = target.person or task.owner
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
            mime=_MIME[ext],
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


_MIME: Final = {"pdf": "application/pdf", "jpg": "image/jpeg", "png": "image/png"}


async def _ask(task: TaskContext, target: Target, one: _File) -> bool:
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
            target.person or task.owner,
            ASK,
            record=target.number,
            buttons=(
                Button(id=f"gas_{BUTTON}_{row[0]}_y", title=task.texts[ANSWER_YES]),
                Button(id=f"gas_{BUTTON}_{row[0]}_n", title=task.texts[ANSWER_NO]),
            ),
            number=target.number,
            file=shown.file_name(one.media.name, _NAME_MAX),
        )
    return True


async def _release_overdue(task: TaskContext) -> None:
    """Send the chat offers that were held longer than the wait and have no question open."""
    async with task.transaction() as conn:
        cur = await conn.execute(
            "SELECT expense_id, person FROM expenses_mail_offers o WHERE state = 'deferred' "
            "AND at < now() - make_interval(mins => %s) "
            "AND NOT EXISTS (SELECT 1 FROM expenses_mail_proofs p "
            "WHERE p.expense_id = o.expense_id AND p.state = 'asked')",
            (_OFFER_WAIT_MINUTES,),
        )
        for expense_id, person in await cur.fetchall():
            await conn.execute(
                "UPDATE expenses_mail_offers SET state = 'sent' WHERE expense_id = %s", (expense_id,)
            )
            await capture_proof.offer(task, conn, expense_id, person or task.owner, defer=False)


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
            await capture_proof.offer(task, conn, target.expense_id, row[0] or task.owner, defer=False)
