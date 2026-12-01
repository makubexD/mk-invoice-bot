"""The kernel stores: people, area grants, the audit trail and chat focus (R-K8, R-K11, R-K13).

Every function takes the caller's connection and never commits: the caller owns the
transaction. Time is passed in as ``now`` (E-D007); ``db_now`` is only for work with no message.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from invoicebot.kernel.registry import Focus

#: The ``covers_profile_id`` of a person's own grant (not one held on behalf of another).
OWN_GRANT = ""

UPSERT_CONFIG_PERSON_SQL = """
    INSERT INTO k_people (profile_id, display_name, source, active, created_at)
    VALUES (%s, %s, 'config', true, %s)
    ON CONFLICT (profile_id) DO UPDATE
    SET display_name = EXCLUDED.display_name, active = true
    WHERE k_people.source = 'config'
"""

DEACTIVATE_CONFIG_PEOPLE_SQL = """
    UPDATE k_people
    SET active = false
    WHERE source = 'config' AND NOT (profile_id = ANY(%s))
"""

LIST_PEOPLE_SQL = """
    SELECT profile_id, display_name
    FROM k_people
    WHERE active
    ORDER BY display_name, profile_id
"""

GRANT_SQL = """
    INSERT INTO k_grants (profile_id, area, granted_by, granted_at, ends_at, covers_profile_id)
    VALUES (%s, %s, %s, %s, NULL, %s)
    ON CONFLICT (profile_id, area, covers_profile_id) DO UPDATE
    SET granted_by = EXCLUDED.granted_by, granted_at = EXCLUDED.granted_at, ends_at = NULL
"""

REVOKE_SQL = """
    DELETE FROM k_grants
    WHERE profile_id = %s AND area = %s AND covers_profile_id = %s
"""

GRANTED_AREAS_SQL = """
    SELECT DISTINCT area
    FROM k_grants
    WHERE profile_id = %s AND (ends_at IS NULL OR ends_at > %s)
"""

AUDIT_SQL = """
    INSERT INTO k_audit (at, actor_profile_id, module, action, subject, detail)
    VALUES (%s, %s, %s, %s, %s, %s)
"""

GET_FOCUS_SQL = """
    SELECT module, step, state, last_activity_at
    FROM k_focus
    WHERE profile_id = %s
"""

SET_FOCUS_SQL = """
    INSERT INTO k_focus (profile_id, module, step, state, last_activity_at)
    VALUES (%s, %s, %s, %s, %s)
    ON CONFLICT (profile_id) DO UPDATE
    SET module = EXCLUDED.module, step = EXCLUDED.step, state = EXCLUDED.state,
        last_activity_at = EXCLUDED.last_activity_at
"""

CLOSE_FOCUS_SQL = """
    DELETE FROM k_focus
    WHERE profile_id = %s
"""


async def db_now(conn: AsyncConnection[Any]) -> datetime:
    """Return the database clock, for work that has no message time (startup, the CLI)."""
    cur = await conn.execute("SELECT now()")
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("SELECT now() returned no row")
    value: datetime = row[0]
    return value


@dataclass(frozen=True)
class Person:
    """An active person of the ERP: a profile id and the name shown in lists."""

    profile_id: str
    display_name: str


@dataclass(frozen=True)
class AuditEntry:
    """One change to audit: who made it, through which module, what and on whom (R-K13)."""

    actor: str
    module: str
    action: str
    subject: str
    detail: dict[str, Any]


async def sync_config_people(conn: AsyncConnection[Any], people: Mapping[str, str], now: datetime) -> None:
    """Make the config-sourced people match ``people`` (profile id to display name) (R-K2).

    Listed people are upserted active; config people no longer listed turn inactive and
    stay in the table. People added through the database are untouched. Does not commit.
    """
    for profile_id, display_name in people.items():
        await conn.execute(UPSERT_CONFIG_PERSON_SQL, (profile_id, display_name, now))
    await conn.execute(DEACTIVATE_CONFIG_PEOPLE_SQL, (list(people),))


async def list_people(conn: AsyncConnection[Any]) -> list[Person]:
    """Return the active people ordered by display name (R-K2). Does not commit."""
    cur = await conn.execute(LIST_PEOPLE_SQL)
    return [Person(profile_id=row[0], display_name=row[1]) for row in await cur.fetchall()]


async def grant(conn: AsyncConnection[Any], profile_id: str, area: str, by: str, now: datetime) -> None:
    """Give ``profile_id`` an open grant on ``area``, replacing any existing one (R-K11).

    Does not commit.
    """
    await conn.execute(GRANT_SQL, (profile_id, area, by, now, OWN_GRANT))


async def revoke(conn: AsyncConnection[Any], profile_id: str, area: str) -> bool:
    """Remove the person's own grant on ``area``; return False when there was none (R-K11).

    Does not commit.
    """
    cur = await conn.execute(REVOKE_SQL, (profile_id, area, OWN_GRANT))
    return cur.rowcount > 0


async def granted_areas(conn: AsyncConnection[Any], profile_id: str, now: datetime) -> frozenset[str]:
    """Return the areas ``profile_id`` holds at ``now``, skipping ended grants (R-K11).

    Does not commit.
    """
    cur = await conn.execute(GRANTED_AREAS_SQL, (profile_id, now))
    return frozenset(row[0] for row in await cur.fetchall())


async def audit(conn: AsyncConnection[Any], now: datetime, entry: AuditEntry) -> None:
    """Write one audit row for ``entry`` (R-K13).

    Does not commit, so the row lands in the caller's transaction.
    """
    row = (now, entry.actor, entry.module, entry.action, entry.subject, Jsonb(entry.detail))
    await conn.execute(AUDIT_SQL, row)


async def get_focus(conn: AsyncConnection[Any], profile_id: str) -> Focus | None:
    """Return the module conversation ``profile_id`` has open, or None (R-K8). Does not commit."""
    cur = await conn.execute(GET_FOCUS_SQL, (profile_id,))
    row = await cur.fetchone()
    if row is None:
        return None
    return Focus(module=row[0], step=row[1], state=row[2], last_activity_at=row[3])


async def set_focus(
    conn: AsyncConnection[Any],
    profile_id: str,
    module: str,
    step: str,
    state: dict[str, Any],
    now: datetime,
) -> None:
    """Open or move the person's one focus row and stamp its activity at ``now`` (R-K8).

    Does not commit.
    """
    await conn.execute(SET_FOCUS_SQL, (profile_id, module, step, Jsonb(state), now))


async def close_focus(conn: AsyncConnection[Any], profile_id: str) -> None:
    """Close the person's focus; no error when none is open (R-K8). Does not commit."""
    await conn.execute(CLOSE_FOCUS_SQL, (profile_id,))
