"""Move or hold the rows a channel cannot send free now, and release held ones (R-Q8, E-D220).

A held row is closed as ``sent`` with no ``sent_at`` and listed in ``k_held_messages``. Releasing
queues a copy of it, so its document, links and invoice go along. No function here commits: the
caller owns the transaction.
"""

from collections.abc import Awaitable, Callable, Container, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from psycopg import AsyncConnection

from invoicebot.config.models import HeldNotices

OVERFLOWED = "held limit reached"
#: WhatsApp dates a message in whole seconds on its own clock, so one written while a send was
#: deciding to hold can read as slightly older than the hold.
_CLOCK_SLACK = timedelta(minutes=1)

_MOVE_SQL = """
    UPDATE outbox
    SET channel = %(channel)s,
        payload_json = jsonb_set(payload_json, '{channel}', to_jsonb(%(channel)s::text)),
        run_after = now(), attempts = 0, last_error = NULL
    WHERE id = %(id)s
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
_RELEASE_SQL = """
    WITH freed AS (
        UPDATE k_held_messages AS h SET released_at = now()
        FROM outbox AS o
        JOIN channel_windows AS w ON w.channel = o.channel AND w.recipient = o."to"
        WHERE o.id = h.outbox_id AND h.released_at IS NULL
          AND CASE WHEN %(recipient)s::text IS NULL THEN w.last_inbound_at > h.created_at - %(slack)s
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
    """

    reachable: Mapping[str, Container[str]] = field(default_factory=dict)
    limits: HeldNotices = field(default_factory=HeldNotices)
    on_overflow: Callable[[], Awaitable[None]] | None = None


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
    cur = await conn.execute(
        _OVERFLOW_SQL,
        {"overflowed": OVERFLOWED, "to": recipient, "keep": policy.limits.max_per_person},
    )
    return cur.rowcount > 0


async def release(conn: AsyncConnection[Any], limits: HeldNotices, recipient: str | None = None) -> None:
    """Queue again what is held for whoever wrote since, a batch at a time (R-Q8, E-D220).

    With ``recipient``, everything held for that person: the caller has just seen them write inside
    an open window, so their message's time (the channel's clock) is not compared with the hold's.
    """
    await conn.execute(
        _RELEASE_SQL,
        {
            "recipient": recipient,
            "slack": _CLOCK_SLACK,
            "batch": limits.release_batch,
            "spacing": timedelta(minutes=limits.release_spacing_min),
        },
    )
