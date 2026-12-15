"""Hold a record's reply notices to one per window, and say how many waited (question 42).

Every function takes the caller's connection and never commits. Time is the database's.
"""

from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

# The first notice of a record, or the first after the window with nothing held, goes at once (held stays 0);
# any other is counted. One statement, so two replies handled together cannot both go.
_ADMIT_SQL = """
    INSERT INTO k_notice_holds AS h (record, last_sent_at, held) VALUES (%(record)s, now(), 0)
    ON CONFLICT (record) DO UPDATE SET
        held = CASE WHEN h.held = 0 AND h.last_sent_at <= now() - make_interval(mins => %(gap)s)
                    THEN 0 ELSE h.held + 1 END,
        last_sent_at = CASE WHEN h.held = 0 AND h.last_sent_at <= now() - make_interval(mins => %(gap)s)
                            THEN now() ELSE h.last_sent_at END
    RETURNING held = 0
"""
# The held notices whose window has passed, with their count; they start a new window.
_DUE_SQL = """
    WITH due AS (
        SELECT record, held FROM k_notice_holds
        WHERE record LIKE %(prefix)s AND held > 0 AND last_sent_at <= now() - make_interval(mins => %(gap)s)
        ORDER BY record FOR UPDATE
    )
    UPDATE k_notice_holds h SET held = 0, last_sent_at = now() FROM due
    WHERE h.record = due.record RETURNING due.record, due.held
"""


@dataclass(frozen=True)
class Held:
    """A record whose notices waited, and how many."""

    record: str
    count: int


async def admit(conn: AsyncConnection[Any], record: str, gap_minutes: int) -> bool:
    """Return whether a notice about ``record`` goes now; otherwise it is counted to go in a summary."""
    cursor = await conn.execute(_ADMIT_SQL, {"record": record, "gap": gap_minutes})
    row = await cursor.fetchone()
    return bool(row and row[0])


async def due(conn: AsyncConnection[Any], prefix: str, gap_minutes: int) -> list[Held]:
    """Return the records starting with ``prefix`` whose held notices are due, and reset them."""
    cursor = await conn.execute(_DUE_SQL, {"prefix": f"{prefix}%", "gap": gap_minutes})
    return [Held(str(record), int(count)) for record, count in await cursor.fetchall()]
