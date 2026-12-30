"""Rate limit of ``/portal``: how many proposals a profile made in the last hour (D274).

The count lives in its own table because ``taught_links`` keeps one row per issuer, so a profile that
loops over one issuer would count once. Store functions never commit; the caller owns the transaction.
"""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

#: Proposals one profile may make in the window; the configured value is ``gaps.teach_proposals_per_hour``.
DEFAULT_PER_HOUR = 3


async def take_slot(conn: AsyncConnection[Any], profile_id: str, limit: int) -> bool:
    """Record one proposal of ``profile_id`` and return True; False when it already made ``limit`` this hour.

    Rows older than a day are deleted here, so the table stays small. Time is the database's.
    Does not commit.
    """
    await conn.execute("DELETE FROM portal_proposals WHERE at < now() - interval '1 day'")
    cur = await conn.execute(
        "SELECT count(*) FROM portal_proposals WHERE profile_id = %s AND at > now() - interval '1 hour'",
        (profile_id,),
    )
    row = await cur.fetchone()
    if row is not None and int(row[0]) >= limit:
        return False
    await conn.execute("INSERT INTO portal_proposals (profile_id) VALUES (%s)", (profile_id,))
    return True
