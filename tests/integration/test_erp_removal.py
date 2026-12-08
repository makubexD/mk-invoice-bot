"""Removing a person added in chat, over the real database (R-K34, E-D440, E-D441)."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.kernel import removal, store
from invoicebot.store.whatsapp_ids import Binding, all_bindings, bind

pytestmark = pytest.mark.asyncio(loop_scope="session")

type Pool = AsyncConnectionPool[AsyncConnection[Any]]

_NOW = datetime(2026, 6, 1, tzinfo=UTC)
_TABLES = ("k_grants", "k_people", "k_link_codes", "k_join_requests", "k_focus")


def _key(address: str) -> str:
    return f"key:{address}"


@pytest_asyncio.fixture(loop_scope="session")
async def conn(db_pool: Pool) -> AsyncIterator[AsyncConnection[Any]]:
    async with db_pool.connection() as connection:
        for table in (*_TABLES, "whatsapp_user_ids"):
            await connection.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed table names
        yield connection


async def _count(conn: AsyncConnection[Any], query: str, *params: object) -> int:
    cur = await conn.execute(query, params)
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def _rejected(conn: AsyncConnection[Any], key: str) -> None:
    await conn.execute(
        "INSERT INTO k_join_requests (channel, sender_keys, expires_at, rejected_at) "
        "VALUES ('telegram', %s, now(), now())",
        ([key],),
    )


async def test_removing_a_telegram_person_frees_their_address_and_access(
    conn: AsyncConnection[Any],
) -> None:
    """R-K34, E-D440: grants, address, link code, focus and old rejection go; the row stays."""
    person = await store.add_db_person(conn, "Ana Ejemplo", telegram_user_id=900010, now=_NOW)
    pid = person.profile_id
    await store.grant(conn, pid, "ventas", "yo", _NOW)
    await store.create_link_code(conn, "hash-1", store.LinkCode(pid, "yo"), _NOW, _NOW + timedelta(1))
    await store.set_focus(conn, pid, "admin", "menu", {}, _NOW)
    await _rejected(conn, _key("telegram:900010"))

    assert await removal.remove(conn, pid, _NOW, _key) == ()

    assert await store.person_by_telegram(conn, 900010) is None
    assert await store.person_left(conn, pid)
    assert await store.granted_areas(conn, pid, _NOW) == frozenset()
    assert await store.take_link_code(conn, "hash-1", _NOW) is None
    assert await store.get_focus(conn, pid) is None
    assert await _count(conn, "SELECT count(*) FROM k_join_requests") == 0


async def test_removing_a_whatsapp_person_forgets_number_and_bindings(
    conn: AsyncConnection[Any],
) -> None:
    """R-K34: a number and a learned user id are free again."""
    person = await store.add_db_person(conn, "Beto Ejemplo", whatsapp="51900000010", now=_NOW)
    await bind(conn, Binding("PE.beto", person.profile_id, "51900000010"))
    await _rejected(conn, _key("whatsapp:PE.beto"))

    assert await removal.remove(conn, person.profile_id, _NOW, _key) == ()

    assert not await store.whatsapp_taken(conn, "51900000010")
    assert await all_bindings(conn) == {}
    assert await _count(conn, "SELECT count(*) FROM k_join_requests") == 0


async def test_removing_a_person_ends_covers_both_ways(conn: AsyncConnection[Any]) -> None:
    """E-D441: the cover they held goes, and the holder of their work is named."""
    gone = (await store.add_db_person(conn, "Ana", telegram_user_id=900011, now=_NOW)).profile_id
    other = (await store.add_db_person(conn, "Beto", telegram_user_id=900012, now=_NOW)).profile_id
    until = _NOW + timedelta(days=5)
    await store.add_cover(conn, store.Cover(other, gone, frozenset({"ventas"}), until), "yo", _NOW)
    await store.add_cover(conn, store.Cover(gone, other, frozenset({"compras"}), until), "yo", _NOW)

    assert await removal.remove(conn, gone, _NOW, _key) == (other,)

    assert await store.covers_of(conn, other, _NOW) == []
    assert await store.covers_of(conn, gone, _NOW) == []


async def test_a_config_person_and_a_removed_one_are_not_removable(
    conn: AsyncConnection[Any],
) -> None:
    """R-K34: never a config profile, and a second removal does nothing."""
    await store.sync_config_people(conn, {"yo": "Dueño"}, _NOW)
    person = await store.add_db_person(conn, "Ana", telegram_user_id=900013, now=_NOW)
    assert await removal.removable(conn, person.profile_id)
    await removal.remove(conn, person.profile_id, _NOW, _key)

    for pid in ("yo", person.profile_id):
        assert not await removal.removable(conn, pid)
        assert await removal.remove(conn, pid, _NOW, _key) is None


async def test_a_removed_persons_name_is_still_read_but_they_are_not_listed(
    conn: AsyncConnection[Any],
) -> None:
    """R-K34: records say who did them."""
    person = await store.add_db_person(conn, "Dora Ejemplo", telegram_user_id=900030, now=_NOW)

    await removal.remove(conn, person.profile_id, _NOW, _key)

    assert (await store.person_names(conn))[person.profile_id] == "Dora Ejemplo"
    assert person.profile_id not in {p.profile_id for p in await store.list_people(conn)}
