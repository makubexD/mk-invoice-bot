"""The inbox's rows against real Postgres (R-I3, R-I6, R-I8, R-I9, R-I11, R-I13)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio

from invoicebot.modules.inbox import records
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

_TABLES = "TRUNCATE inbox_mail, inbox_ignored RESTART IDENTITY"


@pytest_asyncio.fixture(loop_scope="session", autouse=True)
async def _empty(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await conn.execute(_TABLES)
    yield
    async with db_pool.connection() as conn:
        await conn.execute(_TABLES)


def _mail(message_id: str, **fields: object) -> records.NewEntry:
    values: dict[str, object] = {
        "message_id": message_id,
        "thread_id": f"t-{message_id}",
        "sender": "avisos@banco.example",
        "subject": "Constancia",
        "snippet": "",
        "files": "",
        "verified": True,
        "received_at": datetime.now(UTC),
    }
    return records.NewEntry(**{**values, **fields})  # type: ignore[arg-type]  # test values by name


async def test_a_mail_is_kept_once_and_listed_newest_first(db_pool: Pool) -> None:
    """R-I6: newest first; one older than 30 days is not listed."""
    now = datetime.now(UTC)
    async with db_pool.connection() as conn:
        assert await records.keep(conn, _mail("a", received_at=now - timedelta(hours=2)))
        assert await records.keep(conn, _mail("b", received_at=now))
        assert not await records.keep(conn, _mail("b"))
        await records.keep(conn, _mail("old", received_at=now - timedelta(days=31)))

        shown, total = await records.page(conn, 0, 5)

        assert ([e.message_id for e in shown], total) == (["b", "a"], 2)
        assert await records.new_count(conn) == 2


async def test_a_seen_mail_leaves_the_list_once(db_pool: Pool) -> None:
    """R-I8: the second press finds nothing."""
    async with db_pool.connection() as conn:
        await records.keep(conn, _mail("a"))
        (entry,), _ = await records.page(conn, 0, 5)

        assert await records.mark_seen(conn, entry.id, "u_admin")
        assert not await records.mark_seen(conn, entry.id, "u_admin")
        assert await records.get_open(conn, entry.id) is None


async def test_an_ignored_address_is_not_listed_until_removed(db_pool: Pool) -> None:
    """R-I3, R-I9: its pending mails leave, new ones are refused, and removal lets them in again."""
    async with db_pool.connection() as conn:
        await records.keep(conn, _mail("a"))
        await records.ignore(conn, "avisos@banco.example", "u_admin")

        assert not await records.keep(conn, _mail("b"))
        assert (await records.page(conn, 0, 5))[1] == 0
        rows, total = await records.ignored(conn, 0, 5)
        assert total == 1
        assert await records.unignore(conn, rows[0][0]) == "avisos@banco.example"
        assert await records.keep(conn, _mail("c"))


async def test_a_held_mail_cannot_be_held_twice_and_can_be_released(db_pool: Pool) -> None:
    """R-I10: one filing at a time; a failed one puts the mail back."""
    async with db_pool.connection() as conn:
        await records.keep(conn, _mail("a"))
        (entry,), _ = await records.page(conn, 0, 5)

        assert await records.start_link(conn, entry.id, "u_admin")
        assert not await records.start_link(conn, entry.id, "u_admin")
        await records.release(conn, entry.id)
        assert await records.get_open(conn, entry.id) is not None


async def test_the_thread_wins_over_the_address_for_the_suggestion(db_pool: Pool) -> None:
    """R-I11: the same thread's expense first, else the same address's."""
    async with db_pool.connection() as conn:
        for message_id, thread, number in (("a", "t1", "G-2026-12-01"), ("b", "t2", "G-2026-12-02")):
            await records.keep(conn, _mail(message_id, thread_id=thread))
            (entry,), _ = await records.page(conn, 0, 1)
            await records.start_link(conn, entry.id, "u_admin")
            await records.finish_link(conn, entry.id, int(number[-2:]), number)
        await records.keep(conn, _mail("c", thread_id="t1"))
        await records.keep(conn, _mail("d", thread_id="t3"))
        await records.keep(conn, _mail("e", thread_id="t4", sender="otro@tienda.example"))
        found = {e.message_id: await records.last_link(conn, e) for e in (await records.page(conn, 0, 5))[0]}

    assert found == {"c": (1, "G-2026-12-01"), "d": (2, "G-2026-12-02"), "e": None}
