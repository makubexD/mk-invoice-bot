"""Move or hold the rows a channel cannot send free now, and release held ones (E-D220).

A held row stays ``pending``, so everything that keeps a waiting row's files keeps a held one. It is
marked in ``last_error`` and its ``run_after`` is ``_HOLD_FOR`` ahead, which also dates the hold.
No function here commits: the caller owns the transaction.
"""

from collections.abc import Awaitable, Callable, Container, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from psycopg import AsyncConnection

from invoicebot.config.models import HeldNotices

HELD = "held"
OVERFLOWED = "held limit reached"
#: So far ahead that only :func:`release` makes the row due again.
_HOLD_FOR = timedelta(days=36500)

_MOVE_SQL = """
    UPDATE outbox
    SET channel = %(channel)s,
        payload_json = jsonb_set(payload_json, '{channel}', to_jsonb(%(channel)s::text)),
        run_after = now(), attempts = 0, last_error = NULL
    WHERE id = %(id)s
"""
_HOLD_SQL = "UPDATE outbox SET last_error = %(held)s, run_after = now() + %(hold_for)s WHERE id = %(id)s"
_OVERFLOW_SQL = """
    UPDATE outbox SET state = 'dead', last_error = %(overflowed)s
    WHERE id IN (
        SELECT id FROM outbox
        WHERE state = 'pending' AND last_error = %(held)s AND channel = %(channel)s AND "to" = %(to)s
        ORDER BY id DESC
        OFFSET %(keep)s
    )
"""
#: ``created_at`` restarts, so a long hold does not read as a stuck outbox (BR-O01).
_RELEASE_SQL = """
    WITH due AS (
        SELECT o.id,
               (row_number() OVER (PARTITION BY o.channel, o."to" ORDER BY o.id) - 1) / %(batch)s AS wave
        FROM outbox AS o
        JOIN channel_windows AS w ON w.channel = o.channel AND w.recipient = o."to"
        WHERE o.state = 'pending' AND o.last_error = %(held)s
          AND w.last_inbound_at > o.run_after - %(hold_for)s
    )
    UPDATE outbox
    SET last_error = NULL, created_at = now(), run_after = now() + due.wave * %(spacing)s
    FROM due
    WHERE outbox.id = due.id
"""


@dataclass(frozen=True)
class HoldPolicy:
    """What happens to a row its channel cannot send free.

    ``reachable`` maps a channel with no send window to the people it can reach.
    ``on_overflow`` is awaited after a person's oldest held row was given up.
    """

    reachable: Mapping[str, Container[str]] = field(default_factory=dict)
    limits: HeldNotices = field(default_factory=HeldNotices)
    on_overflow: Callable[[], Awaitable[None]] | None = None


async def park(
    conn: AsyncConnection[Any], row_id: int, channel: str, recipient: str, policy: HoldPolicy
) -> bool:
    """Move the row to a channel that reaches ``recipient``, else hold it (E-D220).

    Returns True when holding it pushed the person's oldest held row past the limit.
    """
    for other, people in policy.reachable.items():
        if other != channel and recipient in people:
            await conn.execute(_MOVE_SQL, {"channel": other, "id": row_id})
            return False
    await conn.execute(_HOLD_SQL, {"held": HELD, "hold_for": _HOLD_FOR, "id": row_id})
    cur = await conn.execute(
        _OVERFLOW_SQL,
        {
            "overflowed": OVERFLOWED,
            "held": HELD,
            "channel": channel,
            "to": recipient,
            "keep": policy.limits.max_per_person,
        },
    )
    return cur.rowcount > 0


async def release(conn: AsyncConnection[Any], limits: HeldNotices) -> None:
    """Make due the held rows of whoever wrote since they were held, a batch at a time (E-D220)."""
    await conn.execute(
        _RELEASE_SQL,
        {
            "batch": limits.release_batch,
            "held": HELD,
            "hold_for": _HOLD_FOR,
            "spacing": timedelta(minutes=limits.release_spacing_min),
        },
    )
