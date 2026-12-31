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
import time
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
_MAX_BYTES: Final = 10_000_000
_MAX_FILES: Final = 4
#: The newest sent messages of a thread that are looked at.
_MAX_MESSAGES: Final = 6
#: A picture smaller than this is a logo or a signature, never a proof.
_MIN_BYTES: Final = 6_000
_IGNORED_LABELS: Final = frozenset({"SPAM", "TRASH"})
_MAX_TARGETS: Final = 30
#: An expense is looked at again no sooner than this, and its chat offer waits no longer than the second.
_LOOK_EVERY_SECONDS: Final = 600.0
_OFFER_WAIT_MINUTES: Final = 60
_RECENT_DAYS: Final = 60
_NAME_MAX: Final = 40

#: When each expense was last looked at, in this process: a restart only looks once more.
_looked: dict[int, float] = {}


@dataclass(frozen=True)
class Target:
    """An expense that waits for its payment proof, the mail it came from and who it was opened for."""

    expense_id: int
    number: str
    person: str
    thread_id: str
    since: datetime
    deferred: bool


@dataclass(frozen=True)
class _File:
    """One file of a sent message that may be a proof."""

    message_id: str
    media: MediaFile
    sha: str


_TARGETS = """
SELECT e.id, e.number, c.person, m.thread_id, m.received_at,
       COALESCE(o.state = 'deferred', false) AS deferred
FROM expenses_expenses e
JOIN expenses_captured c ON c.expense_id = e.id AND c.state = 'done'
JOIN inbox_invoice_reads r ON r.capture_id = c.capture_id AND r.outcome = 'registered'
JOIN inbox_mail m ON m.message_id = r.message_id
LEFT JOIN expenses_mail_offers o ON o.expense_id = e.id
WHERE e.state <> 'cancelled'
  AND EXISTS (SELECT 1 FROM expenses_documents d
              WHERE d.expense_id = e.id AND d.kind = 'payment_proof' AND d.expected AND d.file_id IS NULL)
  AND (o.state = 'deferred' OR e.created_at > now() - make_interval(days => %s))
ORDER BY e.id
LIMIT %s
"""


async def _targets(conn: Conn) -> list[Target]:
    cur = await conn.execute(_TARGETS, (_RECENT_DAYS, _MAX_TARGETS))
    found = []
    now = time.monotonic()
    for expense_id, number, person, thread_id, received, deferred in await cur.fetchall():
        if now - _looked.get(expense_id, -_LOOK_EVERY_SECONDS) < _LOOK_EVERY_SECONDS:
            continue
        found.append(Target(expense_id, number, person or "", thread_id, received, deferred))
    return found


async def sweep(env: ExpensesEnv, task: TaskContext) -> list[str]:
    """Look for the proof of every expense that waits for one; return what was left for the next run.

    Nothing happens without the company mailbox and a reader. One expense that fails never stops the others.
    """
    if env.company_mail is None or env.reader is None:
        return []
    async with task.transaction() as conn:
        targets = await _targets(conn)
    left: list[str] = []
    for target in targets:
        try:
            await look(env, task, target)
        except (StorageUnavailable, MediaUnavailable):
            left.append(f"{target.expense_id} (unavailable)")
        except Exception as err:  # one expense must not starve the next
            left.append(f"{target.expense_id} ({type(err).__name__} at {error_where(err)})")
    return left


async def look(env: ExpensesEnv, task: TaskContext, target: Target) -> str:
    """Look in the thread for ``target``'s proof; return ``filed``, ``asked`` or ``none``.

    Raises:
        StorageUnavailable: the mailbox could not be read; the expense is looked at again later.
        MediaUnavailable: the reader could not read a file now.
    """
    outcome = await _look(env, task, target)
    _looked[target.expense_id] = time.monotonic()
    await _settle_offer(task, target, outcome)
    return outcome


async def _look(env: ExpensesEnv, task: TaskContext, target: Target) -> str:
    mailbox, reader = env.company_mail, env.reader
    if mailbox is None or reader is None:
        return "none"
    heads = [
        head
        for head in await mailbox.thread_headers(target.thread_id)
        if head.sent and head.received >= target.since and not head.labels & _IGNORED_LABELS
    ][-_MAX_MESSAGES:]
    async with task.transaction() as conn:
        seen = await _seen_messages(conn, [head.id for head in heads])
        known = await _known_hashes(conn)
    files = await _files(mailbox, [head.id for head in heads if head.id not in seen])
    repeated = {sha for sha, count in Counter(f.sha for f in files if f.message_id).items() if count > 1}
    outcome = "none"
    for one in files:
        if one.sha in known or one.sha in repeated or len(one.media.data) < _MIN_BYTES:
            await _record(task, one, target.expense_id, "not_proof")
            continue
        text = (await reader.read(one.media)).text
        found = reading.read_proof(text, task.now().astimezone(env.tz).date())
        async with task.transaction() as conn:
            payments = await expenses.payments(conn, target.expense_id)
        if any(_same(found, payment) for payment in payments):
            if await _file(env, task, target, one):
                return "filed"
        elif outcome == "none" and await _ask(task, target, one):
            outcome = "asked"
    for head in heads:
        if head.id not in seen and not any(f.message_id == head.id for f in files):
            await _record(task, _File(head.id, MediaFile(b"", "", ""), ""), target.expense_id, "none")
    return outcome


def _same(found: reading.ProofReading, payment: Payment) -> bool:
    """Say whether a proof's amount, currency and day are the payment's, all three."""
    return (
        payment.direction == "out"
        and found.amount == payment.amount
        and found.currency == payment.currency
        and found.paid_on == payment.paid_on
    )


async def _seen_messages(conn: Conn, ids: list[str]) -> set[str]:
    cur = await conn.execute(
        "SELECT DISTINCT message_id FROM expenses_mail_proofs WHERE message_id = ANY(%s)", (ids,)
    )
    return {row[0] for row in await cur.fetchall()}


async def _known_hashes(conn: Conn) -> set[str]:
    """The digests already decided on any expense: a logo, or a proof that was filed or asked about."""
    cur = await conn.execute("SELECT DISTINCT sha256 FROM expenses_mail_proofs WHERE sha256 <> ''")
    return {row[0] for row in await cur.fetchall()}


async def _files(mailbox: Any, message_ids: list[str]) -> list[_File]:
    """Return the files that may be proofs of the given sent messages; a message with none has none listed."""
    found: list[_File] = []
    for message_id in message_ids:
        mail = await mailbox.read(message_id)
        if mail is None or mail.oversized:
            continue
        names_ = [n for n in mail.attachment_names if PurePosixPath(n.lower()).suffix in _SUFFIXES]
        if not names_:
            continue
        for media in (await mailbox.attachments(message_id))[:_MAX_FILES]:
            if (
                PurePosixPath(media.name.lower()).suffix in _SUFFIXES
                and len(media.data) <= _MAX_BYTES
                and kind_of(media.data) is not None
            ):
                found.append(_File(message_id, media, hashlib.sha256(media.data).hexdigest()))
    return found


async def _record(task: TaskContext, one: _File, expense_id: int, state: str) -> bool:
    """Write the decision about a file; False when another run already did (the file is then left alone)."""
    async with task.transaction() as conn:
        cur = await conn.execute(
            "INSERT INTO expenses_mail_proofs (message_id, sha256, expense_id, name, state) "
            "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (message_id, sha256) DO NOTHING RETURNING id",
            (one.message_id, one.sha, expense_id, one.media.name[:_NAME_MAX], state),
        )
        return await cur.fetchone() is not None


async def _file(env: ExpensesEnv, task: TaskContext, target: Target, one: _File) -> bool:
    """File the proof and tell the person in one line; False when already decided or the expense moved."""
    ext = kind_of(one.media.data) or "png"
    async with env.lock, task.transaction() as conn:
        cur = await conn.execute(
            "INSERT INTO expenses_mail_proofs (message_id, sha256, expense_id, name, state) "
            "VALUES (%s, %s, %s, %s, 'filed') ON CONFLICT (message_id, sha256) DO NOTHING RETURNING id",
            (one.message_id, one.sha, target.expense_id, one.media.name[:_NAME_MAX]),
        )
        if await cur.fetchone() is None:
            return False
        expense = await expenses.get(conn, target.expense_id)
        if expense is None or not any(
            d.kind == capture_proof.PROOF_KIND
            for d in changes.waiting(await expenses.documents(conn, expense.id))
        ):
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
            "VALUES (%s, %s, %s, %s, 'asked') ON CONFLICT (message_id, sha256) DO NOTHING RETURNING id",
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


async def _settle_offer(task: TaskContext, target: Target, outcome: str) -> None:
    """Send the held chat offer when the mail holds nothing or it waited long; drop it once answered.

    While a question about a file waits for its answer the offer waits too, until the answer or the time.
    """
    async with task.transaction() as conn:
        cur = await conn.execute(
            "SELECT person, at < now() - make_interval(mins => %s), "
            "EXISTS (SELECT 1 FROM expenses_mail_proofs WHERE expense_id = %s AND state = 'asked') "
            "FROM expenses_mail_offers "
            "WHERE expense_id = %s AND state = 'deferred'",
            (_OFFER_WAIT_MINUTES, target.expense_id, target.expense_id),
        )
        row = await cur.fetchone()
        if row is None:
            return
        person, late, asking = row
        due = outcome != "filed" and not asking and (late or outcome == "none")
        if outcome == "filed" or due:
            await conn.execute(
                "UPDATE expenses_mail_offers SET state = 'sent' WHERE expense_id = %s", (target.expense_id,)
            )
        if due:
            await capture_proof.offer(task, conn, target.expense_id, person or task.owner, defer=False)
