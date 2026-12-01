"""Integration tests for the kernel stores (R-K2, R-K8, R-K11, R-K13)."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection, errors
from psycopg_pool import AsyncConnectionPool

from invoicebot.kernel.store import (
    AuditEntry,
    audit,
    close_focus,
    get_focus,
    grant,
    granted_areas,
    list_people,
    revoke,
    set_focus,
    sync_config_people,
)

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
TWO_PEOPLE = {"a": "Ana", "b": "Beto"}


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def empty_kernel(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> AsyncIterator[None]:
    """Start each test from empty kernel tables."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM k_people")
        await conn.execute("DELETE FROM k_grants")
        await conn.execute("DELETE FROM k_audit")
        await conn.execute("DELETE FROM k_focus")
        await conn.execute("DELETE FROM k_invites")
        await conn.execute("ALTER SEQUENCE k_person_seq RESTART")
    yield


async def _count(conn: AsyncConnection[Any], query: str) -> int:
    cur = await conn.execute(query)
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def test_sync_config_people_deactivates_missing_and_reactivates(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K2: config people sync to the mapping; a dropped one turns inactive and can return."""
    async with db_pool.connection() as conn:
        await sync_config_people(conn, TWO_PEOPLE, NOW)
        assert [p.display_name for p in await list_people(conn)] == ["Ana", "Beto"]

        await sync_config_people(conn, {"a": "Ana"}, NOW)
        assert [p.profile_id for p in await list_people(conn)] == ["a"]
        assert await _count(conn, "SELECT count(*) FROM k_people") == 2

        await sync_config_people(conn, TWO_PEOPLE, NOW)
        assert [p.profile_id for p in await list_people(conn)] == ["a", "b"]


async def test_sync_config_people_leaves_db_people_alone(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K2: a person added through the database is not deactivated by a config sync."""
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_people (profile_id, display_name, source) VALUES ('d', 'Dora', 'db')"
        )
        await sync_config_people(conn, {"a": "Ana"}, NOW)

        assert {p.profile_id for p in await list_people(conn)} == {"a", "d"}


async def test_grant_twice_keeps_one_row_and_revoke_removes_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K11: granting twice leaves one row, revoking removes it, revoking again is fine."""
    async with db_pool.connection() as conn:
        await grant(conn, "a", "ventas", "admin", NOW)
        await grant(conn, "a", "ventas", "admin", NOW)
        assert await _count(conn, "SELECT count(*) FROM k_grants") == 1

        await revoke(conn, "a", "ventas")
        assert await _count(conn, "SELECT count(*) FROM k_grants") == 0

        await revoke(conn, "a", "ventas")


async def test_granted_areas_skips_ended_grants(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K11: a grant whose ends_at is before now is not held; an open grant is."""
    async with db_pool.connection() as conn:
        await grant(conn, "a", "compras", "admin", NOW)
        await conn.execute(
            "INSERT INTO k_grants (profile_id, area, granted_by, ends_at) VALUES ('a', 'ventas', 'x', %s)",
            (NOW - timedelta(days=1),),
        )

        assert await granted_areas(conn, "a", NOW) == frozenset({"compras"})


async def test_audit_row_round_trips_detail(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K13: an audit row stores who, what and its detail."""
    async with db_pool.connection() as conn:
        await audit(conn, NOW, AuditEntry("a", "admin", "grant", "b", {"area": "ventas"}))
        cur = await conn.execute("SELECT at, actor_profile_id, module, action, subject, detail FROM k_audit")
        rows = await cur.fetchall()

    assert rows == [(NOW, "a", "admin", "grant", "b", {"area": "ventas"})]


async def test_set_focus_twice_keeps_one_row_and_close_removes_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K8: focus is one row per person holding the latest step; closing it clears it."""
    async with db_pool.connection() as conn:
        await set_focus(conn, "a", "admin", "one", {"n": 1}, NOW)
        await set_focus(conn, "a", "admin", "two", {"n": 2}, NOW)
        assert await _count(conn, "SELECT count(*) FROM k_focus") == 1

        focus = await get_focus(conn, "a")
        assert focus is not None
        assert (focus.module, focus.step, focus.state, focus.last_activity_at) == (
            "admin",
            "two",
            {"n": 2},
            NOW,
        )

        await close_focus(conn, "a")
        assert await get_focus(conn, "a") is None


_INSERT_INVITE = (
    "INSERT INTO k_invites (code_hash, display_name, areas, created_by, expires_at) "
    "VALUES ('h', 'Ana', %s::text[], 'a', now() + interval '1 day')"
)


@pytest.mark.parametrize("areas", ["{}", "{admin}"])
async def test_invite_areas_check_rejects_empty_and_admin(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], areas: str
) -> None:
    """R-K19: an invite needs at least one area and may not carry admin."""
    async with db_pool.connection() as conn:
        with pytest.raises(errors.CheckViolation):
            await conn.execute(_INSERT_INVITE, (areas,))


async def test_people_telegram_user_id_is_unique(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K19: one Telegram user id belongs to one person."""
    insert = (
        "INSERT INTO k_people (profile_id, display_name, source, telegram_user_id) VALUES (%s, 'X', 'db', 42)"
    )
    async with db_pool.connection() as conn:
        await conn.execute(insert, ("p1",))
        with pytest.raises(errors.UniqueViolation):
            await conn.execute(insert, ("p2",))


async def test_person_sequence_counts_from_one(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K19: k_person_seq numbers new people 1, 2 (the fixture restarts it)."""
    async with db_pool.connection() as conn:
        first = await _count(conn, "SELECT nextval('k_person_seq')")
        second = await _count(conn, "SELECT nextval('k_person_seq')")
    assert (first, second) == (1, 2)
