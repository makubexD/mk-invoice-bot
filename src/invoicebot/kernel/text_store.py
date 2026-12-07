"""The stored ERP texts: the ones the admin changed (admin spec R-A3, R-A4).

Every function takes the caller's connection and never commits. ``changed_at`` is passed in
by the caller, like every kernel time (E-D007).
"""

from dataclasses import astuple, dataclass
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection

_STORED_TEXTS_SQL = "SELECT text_id, body, changed_by, changed_at FROM k_texts ORDER BY text_id"

_SAVE_TEXT_SQL = """
    INSERT INTO k_texts (text_id, body, changed_by, changed_at)
    VALUES (%s, %s, %s, %s)
    ON CONFLICT (text_id) DO UPDATE
    SET body = EXCLUDED.body, changed_by = EXCLUDED.changed_by, changed_at = EXCLUDED.changed_at
"""

_DELETE_TEXT_SQL = "DELETE FROM k_texts WHERE text_id = %s"


@dataclass(frozen=True, slots=True)
class StoredText:
    """One changed text, who changed it and when."""

    text_id: str
    body: str
    changed_by: str
    changed_at: datetime


async def lock_texts(conn: AsyncConnection[Any]) -> None:
    """Let one save or restore at a time run, so a check against the stored rows still holds at commit."""
    await conn.execute("SELECT pg_advisory_xact_lock(hashtext('erp-texts'))")


async def stored_texts(conn: AsyncConnection[Any]) -> list[StoredText]:
    """Return every stored text ordered by id. Does not commit."""
    cur = await conn.execute(_STORED_TEXTS_SQL)
    return [StoredText(*row) for row in await cur.fetchall()]


async def save_text(conn: AsyncConnection[Any], text: StoredText) -> None:
    """Store ``text``, replacing the row of the same id. Does not commit."""
    await conn.execute(_SAVE_TEXT_SQL, astuple(text))


async def delete_text(conn: AsyncConnection[Any], text_id: str) -> bool:
    """Remove the stored text of ``text_id``; return False when there was none. Does not commit."""
    cur = await conn.execute(_DELETE_TEXT_SQL, (text_id,))
    return cur.rowcount > 0
