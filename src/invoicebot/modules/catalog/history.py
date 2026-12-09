"""The versions of a catalog record: what it held after each change (R-C27).

A version is a snapshot of the record, written with the audit row of the change (``audit.py``), so every
change that is audited is also a version. The "before" of a version is the "after" of the one before it;
the migration stores a baseline of each record, so the chain has no gap. Does not commit.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

#: The audit subject kinds that have no versions: a doubt is a question, not a record.
_UNVERSIONED: Final = frozenset({"doubt"})
#: The newest versions a card's "Historial" shows (R-C27).
SHOWN: Final = 9
#: Not a change a person made; the "Historial" leaves them out when it says what changed.
_BOOKKEEPING: Final = frozenset({"sunat_checked_at"})


@dataclass(frozen=True)
class Version:
    """One stored version of a record."""

    id: int
    kind: str
    record_id: int
    action: str
    actor: str
    at: datetime
    before: Mapping[str, Any] | None
    after: Mapping[str, Any]


def is_versioned(kind: str) -> bool:
    """Return whether records of audit subject ``kind`` have versions."""
    return kind not in _UNVERSIONED


async def record(
    conn: AsyncConnection[Any], now: datetime, actor: str, action: str, kind: str, record_id: int
) -> None:
    """Store the record's current state as a new version; a record that is gone gets none."""
    cur = await conn.execute("SELECT catalog_snapshot(%s, %s)", (kind, record_id))
    row = await cur.fetchone()
    after = None if row is None else row[0]
    if after is None:
        return
    previous = await _latest_after(conn, kind, record_id)
    if previous == after:
        # A price or an alias changed: the record itself did not, so there is nothing to look back at.
        return
    await conn.execute(
        "INSERT INTO catalog_versions (kind, record_id, action, actor, at, before, after) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (
            kind,
            record_id,
            action,
            actor,
            now,
            Jsonb(previous) if previous is not None else None,
            Jsonb(after),
        ),
    )


async def latest(conn: AsyncConnection[Any], kind: str, record_id: int, limit: int = SHOWN) -> list[Version]:
    """Return the newest versions of a record, newest first."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            "SELECT id, kind, record_id, action, actor, at, before, after FROM catalog_versions "
            "WHERE kind = %s AND record_id = %s ORDER BY id DESC LIMIT %s",
            (kind, record_id, limit),
        )
        return [Version(**row) for row in await cur.fetchall()]


async def recent(
    conn: AsyncConnection[Any], limit: int, offset: int = 0, *, payees: bool = False
) -> list[Version]:
    """Return the newest versions of any record, newest first, for the home's "Historial"."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            "SELECT id, kind, record_id, action, actor, at, before, after FROM catalog_versions "
            "WHERE action <> 'baseline' AND (%s OR kind <> 'vendor') ORDER BY id DESC LIMIT %s OFFSET %s",
            (payees, limit, offset),
        )
        return [Version(**row) for row in await cur.fetchall()]


async def get(conn: AsyncConnection[Any], version_id: int) -> Version | None:
    """Return one version by id, or None."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            "SELECT id, kind, record_id, action, actor, at, before, after FROM catalog_versions "
            "WHERE id = %s",
            (version_id,),
        )
        row = await cur.fetchone()
    return None if row is None else Version(**row)


def changed_fields(version: Version) -> list[str]:
    """Return the names of the fields a version changed; a private field is named, its value never."""
    before = version.before or {}
    return sorted(
        name for name in version.after if name not in _BOOKKEEPING and before.get(name) != version.after[name]
    )


async def _latest_after(conn: AsyncConnection[Any], kind: str, record_id: int) -> Mapping[str, Any] | None:
    cur = await conn.execute(
        "SELECT after FROM catalog_versions WHERE kind = %s AND record_id = %s ORDER BY id DESC LIMIT 1",
        (kind, record_id),
    )
    row = await cur.fetchone()
    return None if row is None else row[0]
