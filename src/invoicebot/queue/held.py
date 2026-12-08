"""Move or hold the rows a channel cannot send free now, and release held ones (R-Q8, E-D220).

A held row is closed as ``sent`` with no ``sent_at`` and listed in ``k_held_messages``. Releasing
queues a copy of it, so its document, links and invoice go along. A row moved to another channel
leaves an entry already marked released, so it can come back if that channel never takes it. No
function here commits: the caller owns the transaction.
"""

from collections.abc import Awaitable, Callable, Container, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from psycopg import AsyncConnection

from invoicebot.config.models import HeldNotices

OVERFLOWED = "held limit reached"
AREA_LOST = "area no longer held"
#: WhatsApp dates a message in whole seconds on its own clock, so one written while a send was
#: deciding to hold can read as slightly older than the hold.
_CLOCK_SLACK = timedelta(minutes=1)
#: The one channel with a send window, so where a moved row comes from.
_WINDOWED = "whatsapp"
_LAST_INBOUND_SQL = "SELECT last_inbound_at FROM channel_windows WHERE channel = %s AND recipient = %s"

_MOVE_SQL = """
    WITH moved AS (
        UPDATE outbox
        SET channel = %(channel)s,
            payload_json = jsonb_set(payload_json, '{channel}', to_jsonb(%(channel)s::text)),
            run_after = now(), attempts = 0, last_error = NULL
        WHERE id = %(id)s
        RETURNING id, "to", payload_json
    )
    INSERT INTO k_held_messages (outbox_id, profile_id, body, buttons, rule_id, released_at)
    SELECT id, "to", coalesce(payload_json->>'text', ''), coalesce(payload_json->'buttons', '[]'),
           coalesce(payload_json->>'rule_id', ''), now()
    FROM moved
    ON CONFLICT (outbox_id) DO NOTHING
"""
_TAKE_BACK_SQL = """
    WITH unmoved AS (
        UPDATE k_held_messages SET released_at = NULL  -- created_at stays the move's time
        WHERE outbox_id = %(id)s
        RETURNING outbox_id
    )
    UPDATE outbox
    SET channel = %(channel)s,
        payload_json = jsonb_set(payload_json, '{channel}', to_jsonb(%(channel)s::text)),
        state = 'sent', last_error = NULL
    WHERE id IN (SELECT outbox_id FROM unmoved)
"""
_HOLD_SQL = """
    WITH closed AS (
        UPDATE outbox SET state = 'sent', last_error = NULL WHERE id = %(id)s
        RETURNING id, "to", payload_json
    )
    INSERT INTO k_held_messages (outbox_id, profile_id, body, buttons, rule_id)
    SELECT id, "to", coalesce(payload_json->>'text', ''), coalesce(payload_json->'buttons', '[]'),
           coalesce(payload_json->>'rule_id', '')
    FROM closed
    ON CONFLICT (outbox_id) DO NOTHING
"""
_OVERFLOW_SQL = """
    WITH given_up AS (
        UPDATE k_held_messages SET released_at = now()
        WHERE id IN (
            SELECT id FROM k_held_messages
            WHERE profile_id = %(to)s AND released_at IS NULL
            ORDER BY id DESC
            OFFSET %(keep)s
        )
        RETURNING outbox_id
    )
    UPDATE outbox SET state = 'dead', last_error = %(overflowed)s
    WHERE id IN (SELECT outbox_id FROM given_up)
"""
_GIVE_UP_SQL = """
    WITH given_up AS (
        UPDATE k_held_messages SET released_at = now()
        WHERE profile_id = %(to)s AND released_at IS NULL AND rule_id ^@ ANY(%(prefixes)s::text[])
        RETURNING outbox_id
    )
    UPDATE outbox SET state = 'dead', last_error = %(reason)s
    WHERE id IN (SELECT outbox_id FROM given_up)
"""
_WAITING_SQL = """
    SELECT outbox_id, buttons FROM k_held_messages
    WHERE profile_id = %s AND released_at IS NULL AND rule_id = %s
    FOR UPDATE
"""
_DROP_SQL = """
    WITH given_up AS (
        UPDATE k_held_messages SET released_at = now() WHERE outbox_id = ANY(%(ids)s)
        RETURNING outbox_id
    )
    UPDATE outbox SET state = 'dead', last_error = %(reason)s
    WHERE id IN (SELECT outbox_id FROM given_up)
"""
_RELEASE_SQL = """
    WITH freed AS (
        UPDATE k_held_messages AS h SET released_at = now()
        FROM outbox AS o
        JOIN channel_windows AS w ON w.channel = o.channel AND w.recipient = o."to"
        WHERE o.id = h.outbox_id AND h.released_at IS NULL
          AND CASE WHEN %(recipient)s::text IS NULL THEN w.last_inbound_at > h.created_at - %(slack)s
                                                         AND h.rule_id <> ALL(%(unswept)s::text[])
                   ELSE h.profile_id = %(recipient)s::text END
        RETURNING h.id, o.channel, o."to", o.payload_json, o.template, o.invoice_id
    )
    INSERT INTO outbox (channel, "to", payload_json, template, state, invoice_id, run_after)
    SELECT channel, "to", payload_json, template, 'pending', invoice_id,
           now() + ((row_number() OVER (PARTITION BY "to" ORDER BY id) - 1) / %(batch)s) * %(spacing)s
    FROM freed
    ORDER BY id
"""


@dataclass(frozen=True)
class HoldPolicy:
    """What happens to a row its channel cannot send free.

    ``reachable`` maps a channel with no send window to the people it can reach.
    ``on_overflow`` is awaited after a person's oldest held row was given up.
    A held row under an ``unswept`` rule id waits for the person's own message, whose release
    checks first what they may still read (E-D276).
    """

    reachable: Mapping[str, Container[str]] = field(default_factory=dict)
    limits: HeldNotices = field(default_factory=HeldNotices)
    on_overflow: Callable[[], Awaitable[None]] | None = None
    unswept: tuple[str, ...] = ()


async def park(
    conn: AsyncConnection[Any],
    row_id: int,
    channel: str,
    recipient: str,
    policy: HoldPolicy,
    *,
    announced: bool,
) -> bool:
    """Move the row to a channel that reaches ``recipient``, else hold it (E-D220).

    An ``announced`` row is always held: the person was told to write for it. Returns True when
    holding it pushed the person's oldest held row past the limit.
    """
    if not announced:
        for other, people in policy.reachable.items():
            if other != channel and recipient in people:
                await conn.execute(_MOVE_SQL, {"channel": other, "id": row_id})
                return False
    await conn.execute(_HOLD_SQL, {"id": row_id})
    return await _give_up_oldest(conn, recipient, policy)


async def take_back(
    conn: AsyncConnection[Any], row_id: int, recipient: str, policy: HoldPolicy
) -> bool | None:
    """Hold again a moved row the other channel will never take (R-1.10, E-D220).

    Returns None when the row was never moved, else what :func:`park` returns.
    """
    cur = await conn.execute(_TAKE_BACK_SQL, {"id": row_id, "channel": _WINDOWED})
    if cur.rowcount == 0:
        return None
    return await _give_up_oldest(conn, recipient, policy)


async def last_inbound(
    conn: AsyncConnection[Any], channel: str, recipient: str, *, lock: bool = False
) -> datetime | None:
    """When the person last wrote on ``channel``: a change during a send means do not hold yet.

    ``lock`` makes their next message wait for the caller's commit, so its release sees the hold.
    """
    query = _LAST_INBOUND_SQL + " FOR SHARE" if lock else _LAST_INBOUND_SQL
    cur = await conn.execute(query, (channel, recipient))
    row = await cur.fetchone()
    return None if row is None else row[0]


async def _give_up_oldest(conn: AsyncConnection[Any], recipient: str, policy: HoldPolicy) -> bool:
    cur = await conn.execute(
        _OVERFLOW_SQL,
        {"overflowed": OVERFLOWED, "to": recipient, "keep": policy.limits.max_per_person},
    )
    return cur.rowcount > 0


async def give_up(conn: AsyncConnection[Any], recipient: str, prefixes: Sequence[str], reason: str) -> None:
    """Drop what is held for ``recipient`` under one of these rule id ``prefixes``, never to be sent."""
    await conn.execute(_GIVE_UP_SQL, {"to": recipient, "prefixes": list(prefixes), "reason": reason})


async def give_up_unless(
    conn: AsyncConnection[Any],
    recipient: str,
    rule_id: str,
    keeps: Callable[[Sequence[str]], bool],
    reason: str,
) -> None:
    """Drop each held ``rule_id`` message of ``recipient`` whose button ids ``keeps`` refuses."""
    cur = await conn.execute(_WAITING_SQL, (recipient, rule_id))
    refused = [
        outbox_id
        for outbox_id, buttons in await cur.fetchall()
        if not keeps([button["id"] for button in buttons])
    ]
    if refused:
        await conn.execute(_DROP_SQL, {"ids": refused, "reason": reason})


async def release(
    conn: AsyncConnection[Any],
    limits: HeldNotices,
    recipient: str | None = None,
    unswept: Sequence[str] = (),
) -> None:
    """Queue again what is held for whoever wrote since, a batch at a time (R-Q8, E-D220).

    With ``recipient``, everything held for that person: the caller has just seen them write inside
    an open window, so their message's time (the channel's clock) is not compared with the hold's.
    Without it (the sweep), a row under an ``unswept`` rule id stays held.
    """
    await conn.execute(
        _RELEASE_SQL,
        {
            "recipient": recipient,
            "unswept": list(unswept),
            "slack": _CLOCK_SLACK,
            "batch": limits.release_batch,
            "spacing": timedelta(minutes=limits.release_spacing_min),
        },
    )
