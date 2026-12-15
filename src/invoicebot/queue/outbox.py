"""Transactional outbox with at-least-once delivery and backoff (R-11.5).

A row is written with :func:`add` in the caller's transaction, so the message
exists exactly when the state change that produced it commits (R-1.8).
:class:`OutboxSender` picks due rows with ``FOR UPDATE SKIP LOCKED``, calls the
transport for the row's channel while holding the row lock, marks it ``sent``
and stores the message id the channel returned. A failure increments
``attempts``, stores ``last_error`` and reschedules the row with exponential
backoff; once ``max_attempts`` is reached the row becomes ``dead`` and is
logged. A :class:`PermanentSendError` marks the row ``dead`` at once, whatever
the attempt count, and a :class:`SendLater` reschedules the row by the delay it
carries without counting an attempt (R-11.10). An :class:`OutsideWindow` row is
moved to another channel or held (:mod:`invoicebot.queue.held`, E-D220). A row
the sender's ``may_send`` refuses is closed ``dead`` before any transport sees it
(E-D277). All scheduling uses the database clock.
"""

import logging
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, cast

from psycopg import AsyncConnection
from psycopg.types.json import Json

from invoicebot.queue.held import AREA_LOST, HoldPolicy, last_inbound, park, release, take_back
from invoicebot.queue.retry import backoff_minutes, describe_error
from invoicebot.store.db import Pool

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 8
#: Must match the outbox_channel_check constraint (migration 0013).
VALID_CHANNELS = frozenset({"whatsapp", "telegram", "github", "event", "console"})


@dataclass(frozen=True)
class OutboxRow:
    """An outbox row as stored: handed to a transport, or listed by ``rows_after``."""

    id: int
    channel: str
    to: str
    payload: dict[str, Any]
    template: str | None
    attempts: int
    state: str


#: A coroutine that delivers one outbox row and returns the channel's message id,
#: or None when the channel assigns none; raising means the send failed.
Transport = Callable[[OutboxRow], Awaitable[str | None]]


#: Asked right before a send: False means the row must never go out (E-D277).
MaySend = Callable[[AsyncConnection[Any], OutboxRow], Awaitable[bool]]


class PermanentSendError(Exception):
    """The row can never be sent; retrying is pointless."""


class OutsideWindow(Exception):
    """The channel cannot send this row free now, though it could later or elsewhere (E-D220).

    ``announced`` means the person was already told to write for it, so it waits for them.
    """

    def __init__(self, *, announced: bool = False) -> None:
        super().__init__()
        self.announced = announced


class SendLater(Exception):
    """Reschedule the row by ``delay`` without counting an attempt (R-11.10).

    A transport raises it when sending must wait rather than fail, such as a
    daily budget or a 5xx answer, so the row never goes dead from the delay.
    """

    def __init__(self, delay: timedelta, reason: str) -> None:
        super().__init__(reason)
        self.delay = delay
        self.reason = reason


@dataclass(frozen=True)
class _Failure:
    """How one delivery failed and how the row is scheduled again (R-11.10)."""

    error: str
    #: The exception's class name, or a fixed label: the only part of the error a log line may carry.
    error_class: str
    permanent: bool = False
    delay: timedelta | None = None
    outside_window: OutsideWindow | None = None


async def add(
    conn: AsyncConnection[Any],
    channel: str,
    to: str,
    payload: dict[str, Any],
    *,
    template: str | None = None,
    invoice_id: int | None = None,
) -> int:
    """Insert a pending outbox row in the caller's transaction and return its id.

    The channel is validated before any SQL runs. ``invoice_id`` links the row
    to the invoice it talks about, so a parked invoice's question can be sent
    again (R-3.7). The caller owns committing, so a rollback enqueues nothing
    (R-1.8).
    """
    if channel not in VALID_CHANNELS:
        raise ValueError(f"unknown outbox channel: {channel!r}")
    cur = await conn.execute(
        """
        INSERT INTO outbox (channel, "to", payload_json, template, state, invoice_id)
        VALUES (%(channel)s, %(to)s, %(payload)s, %(template)s, 'pending', %(invoice_id)s)
        RETURNING id
        """,
        {
            "channel": channel,
            "to": to,
            "payload": Json(payload),
            "template": template,
            "invoice_id": invoice_id,
        },
    )
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("INSERT INTO outbox RETURNING id yielded no row")
    return int(row[0])


async def set_pending_issue_hint(
    conn: AsyncConnection[Any],
    fingerprint: str,
    hint_url: str,
) -> int:
    """Put an approved portal link into a pending ``create_issue`` row's fields (D118).

    The issue does not exist yet, so the hint waits in the row the transport will send
    and becomes part of the issue body. Returns how many rows were updated: 0 means no
    pending row waits for this fingerprint, so the ``create_issue`` row was already
    picked up. Does not commit.
    """
    cur = await conn.execute(
        """
        UPDATE outbox
        SET payload_json = jsonb_set(payload_json, '{fields,hint_url}', to_jsonb(%s::text))
        WHERE channel = 'github' AND state = 'pending'
          AND payload_json->>'op' = 'create_issue'
          AND payload_json->>'fingerprint' = %s
        """,
        (hint_url, fingerprint),
    )
    return cur.rowcount


async def hold(conn: AsyncConnection[Any], outbox_id: int, delay: timedelta) -> None:
    """Make a row just added by :func:`add` due ``delay`` after the database clock's now (D193).

    Does not commit.
    """
    await conn.execute(
        "UPDATE outbox SET run_after = now() + %s WHERE id = %s AND state = 'pending'",
        (delay, outbox_id),
    )


async def has_pending_document(conn: AsyncConnection[Any], invoice_id: int, rule_id: str) -> bool:
    """Return whether a row of the invoice still waits to send a document of ``rule_id`` (D195).

    A backed-off row stays ``pending`` and a held one is listed in ``k_held_messages``: both
    will still be sent, so the review files must stay until then. Does not commit.
    """
    cur = await conn.execute(
        """
        SELECT EXISTS (
            SELECT 1 FROM outbox
            WHERE invoice_id = %(invoice_id)s
              AND (state = 'pending' OR EXISTS (
                  SELECT 1 FROM k_held_messages h WHERE h.outbox_id = outbox.id AND h.released_at IS NULL
              ))
              AND payload_json->>'document' IS NOT NULL
              AND payload_json->>'rule_id' = %(rule_id)s
        )
        """,
        {"invoice_id": invoice_id, "rule_id": rule_id},
    )
    row = await cur.fetchone()
    return row is not None and bool(row[0])


async def release_issue(conn: AsyncConnection[Any], fingerprint: str) -> int:
    """Make a held ``create_issue`` row of ``fingerprint`` due now and return the row count (D193).

    Only a pending row that was never tried and has no error is released; a sent row,
    or one that already failed and keeps its backoff, matches nothing. Does not commit.
    """
    cur = await conn.execute(
        """
        UPDATE outbox
        SET run_after = now()
        WHERE channel = 'github' AND state = 'pending' AND attempts = 0 AND last_error IS NULL
          AND payload_json->>'op' = 'create_issue'
          AND payload_json->>'fingerprint' = %s
        """,
        (fingerprint,),
    )
    return cur.rowcount


async def rows_after(conn: AsyncConnection[Any], channel: str, after_id: int) -> list[OutboxRow]:
    """Return ``channel``'s outbox rows above ``after_id``, oldest first (D165).

    ``rehearse replies`` prints the console rows the transport kept, so a call with
    the last id it showed returns only what arrived since. Does not commit.
    """
    # shortcut: an id cursor can skip a row whose transaction commits after a higher id
    # was read; fine for a dev-only rehearsal, where one operator sends one message at a time.
    cur = await conn.execute(
        """
        SELECT id, channel, "to", payload_json, template, attempts, state
        FROM outbox
        WHERE channel = %(channel)s AND id > %(after_id)s
        ORDER BY id
        """,
        {"channel": channel, "after_id": after_id},
    )
    return [_outbox_row(raw) for raw in await cur.fetchall()]


async def last_text(conn: AsyncConnection[Any], invoice_id: int, rule_id: str) -> str | None:
    """Return the newest stored text for invoice_id whose payload names rule_id.

    ``/estado`` shows the invoice's last question, so an invoice with no stored
    text for the rule (or none at all) answers None. Does not commit.
    """
    cur = await conn.execute(
        """
        SELECT payload_json->>'text'
        FROM outbox
        WHERE invoice_id = %(invoice_id)s AND payload_json->>'rule_id' = %(rule_id)s
        ORDER BY id DESC
        LIMIT 1
        """,
        {"invoice_id": invoice_id, "rule_id": rule_id},
    )
    row = await cur.fetchone()
    if row is None or row[0] is None:
        return None
    return str(row[0])


async def newest_rule(conn: AsyncConnection[Any], invoice_id: int, rule_ids: Collection[str]) -> str | None:
    """Return the rule id of invoice_id's newest row among ``rule_ids``, or None (D232).

    Tells which of two messages was queued later for the invoice. Does not commit.
    """
    cur = await conn.execute(
        """
        SELECT payload_json->>'rule_id'
        FROM outbox
        WHERE invoice_id = %(invoice_id)s AND payload_json->>'rule_id' = ANY(%(rule_ids)s)
        ORDER BY id DESC
        LIMIT 1
        """,
        {"invoice_id": invoice_id, "rule_ids": list(rule_ids)},
    )
    row = await cur.fetchone()
    if row is None or row[0] is None:
        return None
    return str(row[0])


async def newest_of(
    conn: AsyncConnection[Any], recipient: str, rule_ids: Collection[str]
) -> tuple[str, int | None] | None:
    """Return ``(rule_id, invoice_id)`` of the newest row to ``recipient`` among ``rule_ids``, or None.

    Does not commit.
    """
    cur = await conn.execute(
        """
        SELECT payload_json->>'rule_id', invoice_id
        FROM outbox
        WHERE "to" = %s AND payload_json->>'rule_id' = ANY(%s)
        ORDER BY id DESC
        LIMIT 1
        """,
        (recipient, list(rule_ids)),
    )
    row = await cur.fetchone()
    return None if row is None else (str(row[0]), None if row[1] is None else int(row[1]))


async def queued_today(
    conn: AsyncConnection[Any], recipient: str, rule_ids: Collection[str], timezone: str
) -> bool:
    """Return whether a row of one of ``rule_ids`` was queued for ``recipient`` today in ``timezone``.

    Today is by the database clock. Does not commit.
    """
    cur = await conn.execute(
        """
        SELECT EXISTS (
            SELECT 1 FROM outbox
            WHERE "to" = %(recipient)s
              AND payload_json->>'rule_id' = ANY(%(rule_ids)s)
              AND (created_at AT TIME ZONE %(timezone)s)::date = (now() AT TIME ZONE %(timezone)s)::date
        )
        """,
        {"recipient": recipient, "rule_ids": list(rule_ids), "timezone": timezone},
    )
    row = await cur.fetchone()
    return row is not None and bool(row[0])


async def newest_id(
    conn: AsyncConnection[Any],
    recipient: str,
    rule_ids: Collection[str],
    *,
    invoice_id: int | None = None,
) -> int | None:
    """Return the id of the newest row to ``recipient`` whose rule id is one of ``rule_ids``, or None.

    With ``invoice_id`` only that invoice's rows count. Comparing two ids tells which message
    was queued later (D215). Does not commit.
    """
    cur = await conn.execute(
        """
        SELECT id
        FROM outbox
        WHERE "to" = %(recipient)s
          AND payload_json->>'rule_id' = ANY(%(rule_ids)s)
          AND (%(invoice_id)s::bigint IS NULL OR invoice_id = %(invoice_id)s::bigint)
        ORDER BY id DESC
        LIMIT 1
        """,
        {"recipient": recipient, "rule_ids": list(rule_ids), "invoice_id": invoice_id},
    )
    row = await cur.fetchone()
    return None if row is None else int(row[0])


async def last_rule(conn: AsyncConnection[Any], invoice_id: int, ignore: str) -> str | None:
    """Return the newest rule id stored for invoice_id, skipping ``ignore`` (BR-S02).

    BR-S02 answers a stale press, so it is not the question the invoice waits on:
    callers pass it as ``ignore`` to find the last real question. A row without a
    rule id, and an invoice with no such row, give None. Does not commit.
    """
    cur = await conn.execute(
        """
        SELECT payload_json->>'rule_id'
        FROM outbox
        WHERE invoice_id = %(invoice_id)s
          AND payload_json->>'rule_id' IS NOT NULL
          AND payload_json->>'rule_id' <> %(ignore)s
        ORDER BY id DESC
        LIMIT 1
        """,
        {"invoice_id": invoice_id, "ignore": ignore},
    )
    row = await cur.fetchone()
    if row is None or row[0] is None:
        return None
    return str(row[0])


async def last_question(
    conn: AsyncConnection[Any], recipient: str, ignore: Collection[str]
) -> tuple[str, int] | None:
    """Return the recipient's newest question's ``(rule_id, invoice_id)``, skipping ``ignore``'s rules.

    A question is an outbox row addressed to ``recipient`` (a profile id) that carries
    both a rule id and an invoice id (R-11.4). BR-S02 answers a stale press and BR-F13
    is a notice whose buttons the invoice's state gates, so neither is a question a typed
    answer or a BR-F14 press waits on: callers pass them in ``ignore``. A row without one
    of the two ids, and a recipient with no such row, give None. Does not commit.
    """
    cur = await conn.execute(
        """
        SELECT payload_json->>'rule_id', invoice_id
        FROM outbox
        WHERE "to" = %(recipient)s
          AND payload_json->>'rule_id' IS NOT NULL
          AND NOT (payload_json->>'rule_id' = ANY(%(ignore)s))
          AND invoice_id IS NOT NULL
        ORDER BY id DESC
        LIMIT 1
        """,
        {"recipient": recipient, "ignore": list(ignore)},
    )
    row = await cur.fetchone()
    if row is None or row[0] is None or row[1] is None:
        return None
    return str(row[0]), int(row[1])


async def last_question_among(
    conn: AsyncConnection[Any], recipient: str, rule_ids: Collection[str], *, max_age: timedelta | None = None
) -> tuple[str, int] | None:
    """Return the newest ``(rule_id, invoice_id)`` among ``rule_ids`` sent to ``recipient``.

    Like ``last_question``, but it looks only at rows whose rule id is in ``rule_ids``, so a
    later row of another rule does not hide the answer. With ``max_age`` an older row is not
    seen, on the database clock. No such row gives None. Does not commit.
    """
    cur = await conn.execute(
        """
        SELECT payload_json->>'rule_id', invoice_id
        FROM outbox
        WHERE "to" = %(recipient)s
          AND payload_json->>'rule_id' = ANY(%(rule_ids)s)
          AND invoice_id IS NOT NULL
          AND (%(max_age)s::interval IS NULL OR created_at > now() - %(max_age)s::interval)
        ORDER BY id DESC
        LIMIT 1
        """,
        {"recipient": recipient, "rule_ids": list(rule_ids), "max_age": max_age},
    )
    row = await cur.fetchone()
    if row is None or row[0] is None or row[1] is None:
        return None
    return str(row[0]), int(row[1])


async def requeue_last(
    conn: AsyncConnection[Any],
    invoice_id: int,
    rule_id: str,
    min_interval: timedelta,
    *,
    channel: str,
    to: str,
) -> bool:
    """Queue the invoice's newest message for rule_id again, returning whether it did.

    ``/pendientes`` sends a parked question again with the same payload, buttons
    included, as a new pending row in the caller's transaction (S4.8, D94). The
    re-ask goes to the channel the ``/pendientes`` came from and to the profile that
    sent it (D188, R-3.7). An invoice with no stored message for the rule queues
    nothing, so a missing question is never invented; one sent within ``min_interval``
    is not sent again, measured on the database clock. Does not commit.
    """
    cur = await conn.execute(
        """
        INSERT INTO outbox (channel, "to", payload_json, template, state, invoice_id)
        SELECT %(channel)s, %(to)s, payload_json, template, 'pending', invoice_id
        FROM (
            SELECT payload_json, template, invoice_id, created_at
            FROM outbox
            WHERE invoice_id = %(invoice_id)s
              AND payload_json->>'rule_id' = %(rule_id)s
            ORDER BY id DESC
            LIMIT 1
        ) AS newest
        WHERE newest.created_at <= now() - %(min_interval)s
        """,
        {
            "invoice_id": invoice_id,
            "rule_id": rule_id,
            "min_interval": min_interval,
            "channel": channel,
            "to": to,
        },
    )
    return cur.rowcount == 1


class OutboxSender:
    """Deliver pending outbox rows through per-channel transports.

    One row is processed per transaction with ``FOR UPDATE SKIP LOCKED``, so
    concurrent senders never take the same row. A failed row is rescheduled
    and never blocks the rows behind it in the same :meth:`send_pending` call.
    """

    def __init__(
        self,
        pool: Pool,
        transports: Mapping[str, Transport],
        *,
        max_attempts: int = MAX_ATTEMPTS,
        policy: HoldPolicy | None = None,
        may_send: MaySend | None = None,
    ) -> None:
        self._pool = pool
        self._transports = dict(transports)
        self._max_attempts = max_attempts
        self._policy = policy or HoldPolicy()
        self._may_send = may_send

    async def send_pending(self) -> int:
        """Send every due row once and return how many were delivered.

        First releases, in its own transaction, what is held for whoever wrote since.
        Stops at the first moment no row is due. ``asyncio.CancelledError``
        propagates and rolls the in-flight transaction back, leaving its row
        pending.
        """
        sent = 0
        async with self._pool.connection() as conn:
            async with conn.transaction():
                await release(conn, self._policy.limits, unswept=self._policy.unswept)
            while True:
                overflowed = False
                async with conn.transaction():
                    cur = await conn.execute(
                        """
                        SELECT id, channel, "to", payload_json, template, attempts, state
                        FROM outbox
                        WHERE state = 'pending' AND run_after <= now()
                        ORDER BY id
                        LIMIT 1
                        FOR UPDATE SKIP LOCKED
                        """
                    )
                    raw = await cur.fetchone()
                    if raw is None:
                        return sent
                    row = _outbox_row(raw)
                    if self._may_send is not None and not await self._may_send(conn, row):
                        await _refuse(conn, row)
                        continue
                    wrote_at = await last_inbound(conn, row.channel, row.to)
                    message_id, failure = await self._deliver(row)
                    if failure is None:
                        await conn.execute(
                            """
                            UPDATE outbox
                            SET state = 'sent', sent_at = now(), channel_message_id = %(message_id)s
                            WHERE id = %(id)s
                            """,
                            {"id": row.id, "message_id": message_id},
                        )
                        sent += 1
                    elif failure.outside_window is None:
                        overflowed = await self._record_failure(conn, row, failure)
                    elif await last_inbound(conn, row.channel, row.to, lock=True) == wrote_at:
                        announced = failure.outside_window.announced
                        overflowed = await park(
                            conn, row.id, row.channel, row.to, self._policy, announced=announced
                        )
                    # else they wrote during the send: the row stays due and is tried again
                if overflowed and self._policy.on_overflow is not None:
                    await self._policy.on_overflow()

    async def _deliver(self, row: OutboxRow) -> tuple[str | None, _Failure | None]:
        """Call the row's transport.

        Return the channel's message id and no failure when the row was
        delivered, or None and how the send failed (R-11.10).
        """
        transport = self._transports.get(row.channel)
        if transport is None:
            return None, _Failure(f"no transport for channel {row.channel}", "NoTransport")
        try:
            message_id = await transport(row)
        except OutsideWindow as exc:
            return None, _Failure(describe_error(exc), type(exc).__name__, outside_window=exc)
        except SendLater as exc:
            return None, _Failure(exc.reason, type(exc).__name__, delay=exc.delay)
        except Exception as exc:  # CancelledError is a BaseException and propagates
            return None, _Failure(
                describe_error(exc), type(exc).__name__, permanent=isinstance(exc, PermanentSendError)
            )
        return message_id, None

    async def _record_failure(
        self,
        conn: AsyncConnection[Any],
        row: OutboxRow,
        failure: _Failure,
    ) -> bool:
        """Increment ``attempts`` and reschedule the row, or give it up.

        A row moved from WhatsApp is held again instead of dying. Returns True when that
        pushed an older held row past the limit.
        """
        if failure.delay is not None:
            await conn.execute(
                """
                UPDATE outbox
                SET last_error = %(error)s,
                    run_after = now() + make_interval(secs => %(delay)s)
                WHERE id = %(id)s
                """,
                {"error": failure.error, "delay": failure.delay.total_seconds(), "id": row.id},
            )
            return False
        attempts = row.attempts + 1
        if failure.permanent or attempts >= self._max_attempts:
            overflowed = await take_back(conn, row.id, row.to, self._policy)
            if overflowed is not None:
                logger.warning(
                    "outbox row %d: %s did not take it, held again: %s",
                    row.id,
                    row.channel,
                    failure.error_class,
                )
                return overflowed
            await conn.execute(
                """
                UPDATE outbox
                SET attempts = %(attempts)s, last_error = %(error)s, state = 'dead',
                    run_after = clock_timestamp()  -- when it was given up (BR-O01)
                WHERE id = %(id)s
                """,
                {"attempts": attempts, "error": failure.error, "id": row.id},
            )
            permanent = " (permanent)" if failure.permanent else ""
            logger.error(
                "outbox row %d on channel %s is dead%s after %d attempts: %s",
                row.id,
                row.channel,
                permanent,
                attempts,
                failure.error_class,
            )
            return False
        await conn.execute(
            """
            UPDATE outbox
            SET attempts = %(attempts)s,
                last_error = %(error)s,
                run_after = now() + make_interval(mins => %(backoff)s)
            WHERE id = %(id)s
            """,
            {
                "attempts": attempts,
                "error": failure.error,
                "backoff": backoff_minutes(attempts),
                "id": row.id,
            },
        )
        logger.warning(
            "outbox row %d on channel %s failed (%s), attempt %d, retry in %d min",
            row.id,
            row.channel,
            failure.error_class,
            attempts,
            backoff_minutes(attempts),
        )
        return False


async def _refuse(conn: AsyncConnection[Any], row: OutboxRow) -> None:
    """Close a row its person may no longer read: not a failed send, so it is never held again."""
    await conn.execute("UPDATE outbox SET state = 'dead', last_error = %s WHERE id = %s", (AREA_LOST, row.id))
    logger.debug("outbox row %d on channel %s not sent: %s", row.id, row.channel, AREA_LOST)


def _outbox_row(raw: tuple[Any, ...]) -> OutboxRow:
    """Build an :class:`OutboxRow` from a selected ``outbox`` row."""
    return OutboxRow(
        id=int(raw[0]),
        channel=str(raw[1]),
        to=str(raw[2]),
        payload=cast(dict[str, Any], raw[3]),
        template=cast(str | None, raw[4]),
        attempts=int(raw[5]),
        state=str(raw[6]),
    )
