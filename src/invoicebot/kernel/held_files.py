"""Hold a file sent with no step open, ask the module what it is, and release it (R-G54, E-D750).

The front door stores the message and one ``held_files`` row in one transaction, then runs the
module's check after the commit. A row leaves in the same transaction that hands the file to
capture or to the module, so a held file ends in exactly one of those outcomes, once.

``release_due`` is the loop the wiring runs; the other functions are called by the front door
(and `quotes_capture`, by an offer).
They take their dependencies (pool, services, texts, windows) as arguments, never from module state.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal, cast

from psycopg import AsyncConnection

from invoicebot.channels.base import Button, ChannelName, InboundMessage
from invoicebot.kernel import store
from invoicebot.kernel.context import KernelServices, capture_copy, fit, heading
from invoicebot.kernel.registry import Module, TaskContext
from invoicebot.kernel.texts import LiveTexts
from invoicebot.kernel.texts_es import BUTTON_IS_INVOICE
from invoicebot.logging import error_where
from invoicebot.pipeline.intake import LOCK_PREFIX
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.store.db import Pool
from invoicebot.store.messages import find_quoted_invoice

logger = logging.getLogger(__name__)

#: The prefix of the answer buttons of a held file's question (R-G54).
OFFER_PREFIX = "k_of_"
#: ``yes`` files the file, ``cap`` hands it to capture (R-G54).
OfferAnswer = Literal["yes", "cap"]

#: The strict shape of an answer button id, ``k_of_(yes|cap):<id>``; the id has at most 18 digits.
_OFFER_PRESS = re.compile(r"k_of_(yes|cap):([0-9]{1,18})")

#: The longest ``recognise`` may run before the file goes to capture (R-G54).
CHECK_TIMEOUT_S = 60

#: Most held files one person may have waiting; further PDFs go to capture without a question (R-G54).
MAX_HELD_PER_SENDER = 5

INSERT_SQL = """
    INSERT INTO held_files (channel, external_id, profile_id, module, release_at)
    VALUES (%s, %s, %s, %s, now() + make_interval(mins => %s))
    RETURNING id
"""

TAKE_SQL = """
    DELETE FROM held_files
    WHERE id = %s AND profile_id = %s
    RETURNING channel, external_id, profile_id, module, note_id, note
"""

RELEASE_SQL = """
    DELETE FROM held_files
    WHERE id = %s
    RETURNING channel, external_id, profile_id, note_id, note
"""

LOAD_SQL = "SELECT payload_json FROM messages WHERE channel = %s AND external_id = %s"

ASK_SQL = """
    UPDATE held_files
    SET release_at = now() + make_interval(mins => %s), note_id = %s, note = %s
    WHERE id = %s
    RETURNING id
"""

#: The loop's delete: a row whose question moved ``release_at`` since it was listed stays.
RELEASE_DUE_SQL = """
    DELETE FROM held_files
    WHERE id = %s AND release_at <= now()
    RETURNING channel, external_id, profile_id, note_id, note
"""

DUE_SQL = "SELECT id, profile_id FROM held_files WHERE release_at <= now() ORDER BY id"

COUNT_SQL = "SELECT count(*) FROM held_files WHERE profile_id = %s"


@dataclass(frozen=True)
class OfferPress:
    """A press of one of a held file's answer buttons, parsed strictly (R-G54)."""

    answer: OfferAnswer
    row_id: int


@dataclass(frozen=True)
class HeldRow:
    """One held file's row as a delete returns it (R-G54)."""

    channel: ChannelName
    external_id: str
    profile_id: str
    module: str
    note_id: str | None
    note: str | None


def parse_press(button_id: str) -> OfferPress | None:
    """Parse ``k_of_(yes|cap):<id>`` strictly; anything else is None and is swallowed (R-G54)."""
    match = _OFFER_PRESS.fullmatch(button_id)
    if match is None:
        return None
    return OfferPress(cast(OfferAnswer, match.group(1)), int(match.group(2)))


def button_id(answer: OfferAnswer, row_id: int) -> str:
    """The button id an answer press carries (R-G54)."""
    return f"k_of_{answer}:{row_id}"


async def insert(conn: AsyncConnection[Any], msg: InboundMessage, module: str, check_minutes: int) -> int:
    """Hold ``msg`` for ``module`` until ``now() + check_minutes``; the caller owns the transaction."""
    cur = await conn.execute(
        INSERT_SQL, (msg.channel, msg.external_id, msg.profile_id, module, check_minutes)
    )
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("INSERT INTO held_files RETURNING id yielded no row")
    return int(row[0])


async def count_for(conn: AsyncConnection[Any], profile_id: str) -> int:
    """Return how many files ``profile_id`` has held now (R-G54)."""
    cur = await conn.execute(COUNT_SQL, (profile_id,))
    row = await cur.fetchone()
    return 0 if row is None else int(row[0])


async def take(conn: AsyncConnection[Any], row_id: int, profile_id: str) -> HeldRow | None:
    """Delete the row only when ``id`` and ``profile_id`` both match; None when nothing was held."""
    cur = await conn.execute(TAKE_SQL, (row_id, profile_id))
    row = await cur.fetchone()
    if row is None:
        return None
    return HeldRow(
        channel=cast(ChannelName, row[0]),
        external_id=str(row[1]),
        profile_id=str(row[2]),
        module=str(row[3]),
        note_id=None if row[4] is None else str(row[4]),
        note=None if row[5] is None else str(row[5]),
    )


RESTORE_SQL = """
    INSERT INTO held_files (id, channel, external_id, profile_id, module, release_at, note_id, note)
    OVERRIDING SYSTEM VALUE
    VALUES (%s, %s, %s, %s, %s, now() + make_interval(mins => %s), %s, %s)
"""


async def restore(conn: AsyncConnection[Any], row_id: int, row: HeldRow, answer_minutes: int) -> None:
    """Put a row ``take`` deleted back under its own id, so its question's buttons still answer (R-G54)."""
    await conn.execute(
        RESTORE_SQL,
        (
            row_id,
            row.channel,
            row.external_id,
            row.profile_id,
            row.module,
            answer_minutes,
            row.note_id,
            row.note,
        ),
    )


async def quotes_capture(conn: AsyncConnection[Any], msg: InboundMessage) -> bool:
    """Whether ``msg`` quotes a message of one of the sender's captures, as a retake does (R-G54)."""
    if msg.reply_to_external_id is None:
        return False
    reply_to = (msg.channel, msg.reply_to_external_id)
    return await find_quoted_invoice(conn, msg.profile_id, reply_to) is not None


async def load_stored(
    conn: AsyncConnection[Any], channel: ChannelName, external_id: str
) -> InboundMessage | None:
    """Return the message the front door stored, or None when it is gone (R-G54)."""
    cur = await conn.execute(LOAD_SQL, (channel, external_id))
    row = await cur.fetchone()
    return None if row is None else InboundMessage.model_validate(row[0])


def check_job(
    module: Module,
    msg: InboundMessage,
    row_id: int,
    answer_minutes: int,
    services: KernelServices,
    texts: LiveTexts,
) -> Callable[[TaskContext], Awaitable[None]]:
    """The after-commit job: ask the module what ``msg`` is, or release it silently (R-G54).

    A ``recognise`` that returns None, raises or times out releases the row at once, with no note,
    so the file reaches capture exactly as it would have without the question.
    """

    offer = module.offer
    if offer is None:
        raise ValueError(f"module {module.name} has no offer")

    async def run(task: TaskContext) -> None:
        try:
            async with asyncio.timeout(CHECK_TIMEOUT_S):
                values = await offer.recognise(task, msg)
        except Exception as exc:  # a failed or timed-out check releases at once, silently
            logger.error(
                "held file check failed",
                extra={"error_type": type(exc).__name__, "where": error_where(exc)},
            )
            await _release_silently(task, services, msg, row_id)
            return
        if values is None:
            await _release_silently(task, services, msg, row_id)
            return
        async with task.transaction() as conn:
            ctx = await task.message_context(conn, msg)
            note = fit(f"{heading(module.area, offer.record)}\n{texts[offer.released].format(**values)}")
            cur = await conn.execute(ASK_SQL, (answer_minutes, offer.released, note, row_id))
            if await cur.fetchone() is None:
                return  # a row already released is never asked about
            buttons = (
                Button(id=button_id("yes", row_id), title=texts[offer.yes]),
                Button(id=button_id("cap", row_id), title=texts[offer.capture_button or BUTTON_IS_INVOICE]),
            )
            await ctx.reply(offer.question, record=offer.record, buttons=buttons, **values)

    return run


async def _release_silently(
    task: TaskContext, services: KernelServices, msg: InboundMessage, row_id: int
) -> None:
    """Release one row with no note, in its own transaction (R-G54)."""
    async with task.transaction() as conn:
        await release_row(conn, services, row_id, msg.profile_id)


async def release_row(
    conn: AsyncConnection[Any],
    services: KernelServices,
    row_id: int,
    profile_id: str,
    *,
    due_only: bool = False,
) -> None:
    """Delete the row and, once, queue its note and hand the file to capture (R-G54).

    The person's intake lock is taken first. The caller owns the transaction; a failed capture
    rolls the delete back, so the loop tries again.
    """
    await conn.execute(store.LOCK_SQL, (LOCK_PREFIX + profile_id,))
    cur = await conn.execute(RELEASE_DUE_SQL if due_only else RELEASE_SQL, (row_id,))
    row = await cur.fetchone()
    if row is None:
        return
    channel = cast(ChannelName, row[0])
    external_id = str(row[1])
    row_profile_id = str(row[2])
    note_id = None if row[3] is None else str(row[3])
    note = None if row[4] is None else str(row[4])
    if note_id is not None and note is not None:
        await queue_message(conn, Addressee(channel, row_profile_id), note, rule_id=note_id)
    stored = await load_stored(conn, channel, external_id)
    if stored is not None and services.capture is not None:
        await services.capture(conn, capture_copy(stored))


async def release_due(pool: Pool, services: KernelServices) -> None:
    """Release every row past its ``release_at``, one transaction each (R-G54).

    One row's failure never stops the others; the first failure is raised after the loop so the
    periodic runner logs it and alerts when it keeps happening.

    Raises:
        Exception: the first failure of a row, after every other row was tried.
    """
    async with pool.connection() as conn:
        cur = await conn.execute(DUE_SQL)
        due = [(int(row[0]), str(row[1])) for row in await cur.fetchall()]
    first: Exception | None = None
    for row_id, profile_id in due:
        try:
            async with pool.connection() as conn, conn.transaction():
                await release_row(conn, services, row_id, profile_id, due_only=True)
        except Exception as exc:  # one row's failure never stops the others
            logger.error(
                "held file release failed",
                extra={"error_type": type(exc).__name__, "where": error_where(exc)},
            )
            if first is None:
                first = exc
    if first is not None:
        raise first
