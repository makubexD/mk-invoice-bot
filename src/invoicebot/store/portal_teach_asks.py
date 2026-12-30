"""The store an admin pressed [🔗 Enseñar el portal] for, waiting for the typed link (D276).

One row per admin profile: a new press replaces the earlier one. A row older than the caller's
``max_age`` is not seen. Every function takes the caller's connection and never commits.
"""

from datetime import timedelta
from typing import Any

from psycopg import AsyncConnection

#: How long a press waits for the typed link before a later link is left to other paths (D276).
ASK_MAX_AGE = timedelta(hours=1)
#: The receipt questions (BR-F14, BR-F02, BR-F15) that take a typed link when asked after the press (D276).
RECEIPT_PORTAL_QUESTIONS = ("BR-F14", "BR-F02", "BR-F15")


async def save(conn: AsyncConnection[Any], profile_id: str, ruc_emisor: int) -> None:
    """Remember that ``profile_id`` will type the link of ``ruc_emisor`` next (D276)."""
    await conn.execute("DELETE FROM portal_teach_asks WHERE asked_at < now() - %s::interval", (ASK_MAX_AGE,))
    await conn.execute(
        """
        INSERT INTO portal_teach_asks (profile_id, ruc_emisor, after_outbox_id)
        SELECT %s, %s, COALESCE(max(id), 0) FROM outbox
        ON CONFLICT (profile_id) DO UPDATE
        SET ruc_emisor = EXCLUDED.ruc_emisor, asked_at = now(), after_outbox_id = EXCLUDED.after_outbox_id
        """,
        (profile_id, ruc_emisor),
    )


async def get(conn: AsyncConnection[Any], profile_id: str) -> int | None:
    """Return the RUC ``profile_id`` is teaching, or None.

    None when no ask waits, it is older than an hour, or a receipt's portal question was asked
    after it: the newest question gets the typed link.
    """
    cur = await conn.execute(
        """
        SELECT ruc_emisor FROM portal_teach_asks a
        WHERE profile_id = %s AND asked_at > now() - %s::interval
          AND NOT EXISTS (
              SELECT 1 FROM outbox o
              WHERE o."to" = a.profile_id AND o.invoice_id IS NOT NULL
                AND o.payload_json->>'rule_id' = ANY(%s) AND o.id > a.after_outbox_id
          )
        """,
        (profile_id, ASK_MAX_AGE, list(RECEIPT_PORTAL_QUESTIONS)),
    )
    row = await cur.fetchone()
    return None if row is None else int(row[0])


async def delete(conn: AsyncConnection[Any], profile_id: str) -> None:
    """Forget the waiting ask of ``profile_id``."""
    await conn.execute("DELETE FROM portal_teach_asks WHERE profile_id = %s", (profile_id,))
