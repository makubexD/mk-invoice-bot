"""The stored ERP settings: the ones the admin changed (admin spec R-A16).

Every function takes the caller's connection and never commits. ``changed_at`` is passed in
by the caller, like every kernel time (E-D007).
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

_STORED_SETTINGS_SQL = "SELECT key, value, changed_by, changed_at FROM k_settings ORDER BY changed_at, key"

_SAVE_SETTING_SQL = """
    INSERT INTO k_settings (key, value, changed_by, changed_at)
    VALUES (%s, %s, %s, %s)
    ON CONFLICT (key) DO UPDATE
    SET value = EXCLUDED.value, changed_by = EXCLUDED.changed_by, changed_at = EXCLUDED.changed_at
"""

_DELETE_SETTING_SQL = "DELETE FROM k_settings WHERE key = %s"


@dataclass(frozen=True, slots=True)
class StoredSetting:
    """One changed setting: its key, its JSON value, who changed it and when."""

    key: str
    value: Any
    changed_by: str
    changed_at: datetime


async def lock_settings(conn: AsyncConnection[Any]) -> None:
    """Let one save or restore at a time run, so a check against the stored rows still holds at commit."""
    await conn.execute("SELECT pg_advisory_xact_lock(hashtext('erp-settings'))")


async def stored_settings(conn: AsyncConnection[Any]) -> list[StoredSetting]:
    """Return every stored setting, the oldest change first. Does not commit."""
    cur = await conn.execute(_STORED_SETTINGS_SQL)
    return [StoredSetting(*row) for row in await cur.fetchall()]


async def stored_value(conn: AsyncConnection[Any], key: str) -> Any:
    """The JSON value stored for ``key``, None when there is none. Does not commit."""
    cur = await conn.execute("SELECT value FROM k_settings WHERE key = %s", (key,))
    row = await cur.fetchone()
    return None if row is None else row[0]


async def save_setting(conn: AsyncConnection[Any], setting: StoredSetting) -> None:
    """Store ``setting``, replacing the row of the same key. Does not commit."""
    row = (setting.key, Jsonb(setting.value), setting.changed_by, setting.changed_at)
    await conn.execute(_SAVE_SETTING_SQL, row)


async def delete_setting(conn: AsyncConnection[Any], key: str) -> bool:
    """Remove the stored value of ``key``; return False when there was none. Does not commit."""
    cur = await conn.execute(_DELETE_SETTING_SQL, (key,))
    return cur.rowcount > 0
