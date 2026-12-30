"""The store an admin pressed [Enseñar portal] for, waiting for the typed link (D275).

One row per admin profile: a new press replaces the earlier one. A row older than the caller's
``max_age`` is not seen. Every function takes the caller's connection and never commits.
"""

from datetime import timedelta
from typing import Any

from psycopg import AsyncConnection

#: How long a press waits for the typed link before a later link is left to other paths (D275).
ASK_MAX_AGE = timedelta(hours=1)


async def save(conn: AsyncConnection[Any], profile_id: str, ruc_emisor: int) -> None:
    """Remember that ``profile_id`` will type the link of ``ruc_emisor`` next (D275)."""
    await conn.execute(
        """
        INSERT INTO portal_teach_asks (profile_id, ruc_emisor) VALUES (%s, %s)
        ON CONFLICT (profile_id) DO UPDATE SET ruc_emisor = EXCLUDED.ruc_emisor, asked_at = now()
        """,
        (profile_id, ruc_emisor),
    )


async def get(conn: AsyncConnection[Any], profile_id: str) -> int | None:
    """Return the RUC ``profile_id`` is teaching, or None when none waits or it is older than an hour."""
    cur = await conn.execute(
        """
        SELECT ruc_emisor FROM portal_teach_asks
        WHERE profile_id = %s AND asked_at > now() - %s::interval
        """,
        (profile_id, ASK_MAX_AGE),
    )
    row = await cur.fetchone()
    return None if row is None else int(row[0])


async def delete(conn: AsyncConnection[Any], profile_id: str) -> None:
    """Forget the waiting ask of ``profile_id``."""
    await conn.execute("DELETE FROM portal_teach_asks WHERE profile_id = %s", (profile_id,))
