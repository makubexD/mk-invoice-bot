"""Integration tests for the learned portals store (D219)."""

from collections.abc import AsyncIterator
from typing import Any

import psycopg.errors
import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.config.models import Portal, PortalCaptcha
from invoicebot.store.learned_portals import (
    APPROVED,
    REJECTED,
    TRIAL,
    WORKED,
    get,
    save,
    save_if_absent,
    set_state,
)

pytestmark = pytest.mark.asyncio(loop_scope="session")

#: From tests/synthetic_rucs.txt; no real RUC may appear here.
RUC = 20000000010
ENTRY = Portal(
    key="learned-test",
    adapter="generic",
    url="https://portal.example.test/consulta",
    status="active",
    fields={"serie": "#serie"},
    captcha=PortalCaptcha(image="#img", input="#cap", solver=("user",)),
    submit="#go",
)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean_portals(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> AsyncIterator[None]:
    """Start each test from an empty learned_portals table."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM learned_portals")
    yield


async def test_save_then_get_returns_an_equal_portal(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D219: a saved entry with a captcha reads back equal, with the state as saved."""
    async with db_pool.connection() as conn:
        await save(conn, RUC, 1, ENTRY, TRIAL)
        row = await get(conn, RUC)

    assert row is not None
    assert (row.ruc_emisor, row.link_version, row.state) == (RUC, 1, TRIAL)
    assert row.entry == ENTRY


async def test_save_twice_keeps_one_row_with_the_newer_entry(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D219: a second save for one RUC replaces the version, entry and state."""
    newer = ENTRY.model_copy(update={"submit": "#other"})
    async with db_pool.connection() as conn:
        await save(conn, RUC, 1, ENTRY, TRIAL)
        await save(conn, RUC, 2, newer, WORKED)
        cur = await conn.execute("SELECT count(*) FROM learned_portals")
        count = await cur.fetchone()
        row = await get(conn, RUC)

    assert count == (1,)
    assert row is not None
    assert (row.link_version, row.entry, row.state) == (2, newer, WORKED)


async def test_save_if_absent_stores_a_new_entry_and_keeps_an_existing_one(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D267: the insert-if-absent stores for an issuer with no row and never replaces a row."""
    newer = ENTRY.model_copy(update={"submit": "#other"})
    async with db_pool.connection() as conn:
        first = await save_if_absent(conn, RUC, 0, ENTRY, WORKED)
        second = await save_if_absent(conn, RUC, 0, newer, WORKED)
        row = await get(conn, RUC)

    assert (first, second) == (True, False)
    assert row is not None
    assert (row.link_version, row.entry, row.state) == (0, ENTRY, WORKED)


async def test_get_without_a_row_is_none(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """D219: an issuer with no learned entry reads None."""
    async with db_pool.connection() as conn:
        assert await get(conn, RUC) is None


async def test_set_state_at_the_row_version_moves_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D219: trial to worked at the row's version returns True and changes the state."""
    async with db_pool.connection() as conn:
        await save(conn, RUC, 1, ENTRY, TRIAL)
        moved = await set_state(conn, RUC, 1, [TRIAL], WORKED)
        row = await get(conn, RUC)

    assert moved is True
    assert row is not None
    assert row.state == WORKED


@pytest.mark.parametrize(
    ("version", "from_states"),
    [(0, [TRIAL]), (1, [WORKED, APPROVED])],
    ids=["older-version", "state-not-listed"],
)
async def test_set_state_mismatch_leaves_the_row(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], version: int, from_states: list[str]
) -> None:
    """D219: a wrong version or an unlisted current state returns False and changes nothing."""
    async with db_pool.connection() as conn:
        await save(conn, RUC, 1, ENTRY, TRIAL)
        moved = await set_state(conn, RUC, version, from_states, REJECTED)
        row = await get(conn, RUC)

    assert moved is False
    assert row is not None
    assert (row.link_version, row.state) == (1, TRIAL)


async def test_save_with_an_unknown_state_is_rejected(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D219: the check constraint refuses a state outside the four."""
    async with db_pool.connection() as conn:
        with pytest.raises(psycopg.errors.CheckViolation):
            await save(conn, RUC, 1, ENTRY, "bogus")


async def test_save_without_commit_is_rolled_back(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D219: the store does not commit, so a rollback leaves no row."""
    async with db_pool.connection() as conn:
        await save(conn, RUC, 1, ENTRY, TRIAL)
        await conn.rollback()
    async with db_pool.connection() as conn:
        assert await get(conn, RUC) is None
