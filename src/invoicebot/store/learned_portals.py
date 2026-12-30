"""Store the portal entry the probe built for an issuer, with its state (D219)."""

from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from invoicebot.config.models import Portal

#: Built from a captcha probe, not yet proven.
TRIAL = "trial"
#: Its files matched an invoice.
WORKED = "worked"
#: The owner approved the link; a trial entry is approved too (D219).
APPROVED = "approved"
#: The owner rejected the link; the fetch ignores the entry.
REJECTED = "rejected"

#: The upsert: a newer probe replaces the entry, its version and its state (D219).
SAVE_SQL = """
    INSERT INTO learned_portals (ruc_emisor, link_version, entry, state)
    VALUES (%s, %s, %s, %s)
    ON CONFLICT (ruc_emisor) DO UPDATE
    SET link_version = EXCLUDED.link_version, entry = EXCLUDED.entry,
        state = EXCLUDED.state, updated_at = now()
"""

#: The insert that never replaces: a row another run wrote meanwhile stays as it is (D267).
SAVE_IF_ABSENT_SQL = """
    INSERT INTO learned_portals (ruc_emisor, link_version, entry, state)
    VALUES (%s, %s, %s, %s)
    ON CONFLICT (ruc_emisor) DO NOTHING
"""

GET_SQL = "SELECT ruc_emisor, link_version, entry, state FROM learned_portals WHERE ruc_emisor = %s"

#: Changes the state only at the given link version and from one of the given states.
SET_STATE_SQL = """
    UPDATE learned_portals SET state = %s, updated_at = now()
    WHERE ruc_emisor = %s AND link_version = %s AND state = ANY(%s)
"""


@dataclass(frozen=True)
class LearnedPortal:
    """One row of ``learned_portals`` (D219)."""

    ruc_emisor: int
    link_version: int
    entry: Portal
    state: str


async def save(
    conn: AsyncConnection[Any],
    ruc_emisor: int,
    link_version: int,
    entry: Portal,
    state: str,
) -> None:
    """Store the entry of ``ruc_emisor``, replacing any earlier one (D219).

    Does not commit.
    """
    await conn.execute(SAVE_SQL, (ruc_emisor, link_version, Jsonb(entry.model_dump(mode="json")), state))


async def save_if_absent(
    conn: AsyncConnection[Any],
    ruc_emisor: int,
    link_version: int,
    entry: Portal,
    state: str,
) -> bool:
    """Store the entry only when ``ruc_emisor`` has no row; True if it was stored (D267).

    A parallel write (a probe, an approval or a rejection) wins over this one. Does not commit.
    """
    cur = await conn.execute(
        SAVE_IF_ABSENT_SQL, (ruc_emisor, link_version, Jsonb(entry.model_dump(mode="json")), state)
    )
    return cur.rowcount == 1


async def get(conn: AsyncConnection[Any], ruc_emisor: int) -> LearnedPortal | None:
    """Return the learned entry of ``ruc_emisor``, or None (D219).

    Does not commit.
    """
    cur = await conn.execute(GET_SQL, (ruc_emisor,))
    row = await cur.fetchone()
    if row is None:
        return None
    return LearnedPortal(
        ruc_emisor=row[0],
        link_version=row[1],
        entry=Portal.model_validate(row[2]),
        state=row[3],
    )


async def usable_entry(conn: AsyncConnection[Any], ruc_emisor: int) -> Portal | None:
    """Return the entry a fetch may run, None when missing or rejected (D219); no commit."""
    row = await get(conn, ruc_emisor)
    return None if row is None or row.state == REJECTED else row.entry


async def set_state(
    conn: AsyncConnection[Any],
    ruc_emisor: int,
    link_version: int,
    from_states: Collection[str],
    to_state: str,
) -> bool:
    """Move the entry to ``to_state`` when its version and state match; True if it moved (D219).

    Does not commit.
    """
    cur = await conn.execute(SET_STATE_SQL, (to_state, ruc_emisor, link_version, list(from_states)))
    return cur.rowcount == 1
