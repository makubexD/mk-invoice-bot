"""Integration tests for the rows a channel cannot send free: moved, held and released (E-D220)."""

from datetime import timedelta
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.config.models import HeldNotices
from invoicebot.queue.held import HELD, OVERFLOWED, HoldPolicy
from invoicebot.queue.outbox import OutboxRow, OutboxSender, OutsideWindow, add

pytestmark = pytest.mark.asyncio(loop_scope="session")

PERSON = "owner"


class _WindowedChannel:
    """A channel that refuses every row until ``open`` is set."""

    def __init__(self) -> None:
        self.open = False
        self.sent: list[str] = []

    async def __call__(self, row: OutboxRow) -> str | None:
        if not self.open:
            raise OutsideWindow
        self.sent.append(row.payload["text"])
        return None


async def _reset(pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    async with pool.connection() as conn:
        await conn.execute("DELETE FROM outbox")
        await conn.execute("DELETE FROM channel_windows")


async def _queue(pool: AsyncConnectionPool[AsyncConnection[Any]], *texts: str, to: str = PERSON) -> None:
    async with pool.connection() as conn:
        for text in texts:
            await add(conn, "whatsapp", to, {"channel": "whatsapp", "text": text})


async def _writes(pool: AsyncConnectionPool[AsyncConnection[Any]], ago: timedelta = timedelta()) -> None:
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO channel_windows (channel, recipient, last_inbound_at) "
            "VALUES ('whatsapp', %s, clock_timestamp() - %s) "
            "ON CONFLICT (channel, recipient) DO UPDATE SET last_inbound_at = EXCLUDED.last_inbound_at",
            (PERSON, ago),
        )


async def _rows(pool: AsyncConnectionPool[AsyncConnection[Any]]) -> list[tuple[Any, ...]]:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT channel, state, last_error, payload_json FROM outbox ORDER BY id")
        return await cur.fetchall()


async def test_a_row_outside_the_window_is_held_not_killed(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """E-D220: with nowhere else to go the row waits, and a later run does not try it again."""
    await _reset(db_pool)
    await _queue(db_pool, "aviso")
    channel = _WindowedChannel()
    sender = OutboxSender(db_pool, {"whatsapp": channel})

    await sender.send_pending()
    channel.open = True

    assert await sender.send_pending() == 0
    assert [row[:3] for row in await _rows(db_pool)] == [("whatsapp", "pending", HELD)]


async def test_a_person_reachable_elsewhere_gets_the_row_there(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """E-D220: the row itself moves to the other channel and is delivered in the same run."""
    await _reset(db_pool)
    await _queue(db_pool, "aviso")
    other = _WindowedChannel()
    other.open = True
    sender = OutboxSender(
        db_pool,
        {"whatsapp": _WindowedChannel(), "telegram": other},
        policy=HoldPolicy(reachable={"telegram": {PERSON}}),
    )

    assert await sender.send_pending() == 1

    assert other.sent == ["aviso"]
    [(channel, state, _, payload)] = await _rows(db_pool)
    assert (channel, state, payload["channel"]) == ("telegram", "sent", "telegram")


async def test_a_person_the_other_channel_does_not_know_is_held(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """E-D220: another channel counts only when it can reach this person."""
    await _reset(db_pool)
    await _queue(db_pool, "aviso")
    policy = HoldPolicy(reachable={"telegram": {"someone-else"}})

    await OutboxSender(db_pool, {"whatsapp": _WindowedChannel()}, policy=policy).send_pending()

    assert [row[:3] for row in await _rows(db_pool)] == [("whatsapp", "pending", HELD)]


async def test_writing_releases_the_held_rows_in_order(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """E-D220: the next message from the person delivers what was held, oldest first."""
    await _reset(db_pool)
    await _queue(db_pool, "uno", "dos")
    channel = _WindowedChannel()
    sender = OutboxSender(db_pool, {"whatsapp": channel})
    await sender.send_pending()

    channel.open = True
    await _writes(db_pool)

    assert await sender.send_pending() == 2
    assert channel.sent == ["uno", "dos"]


async def test_a_message_older_than_the_hold_releases_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """E-D220: only writing after the hold releases it."""
    await _reset(db_pool)
    await _writes(db_pool, ago=timedelta(days=2))
    await _queue(db_pool, "aviso")
    channel = _WindowedChannel()
    sender = OutboxSender(db_pool, {"whatsapp": channel})
    await sender.send_pending()
    channel.open = True

    assert await sender.send_pending() == 0


async def test_a_release_goes_out_one_batch_at_a_time(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """E-D220: one message does not flood the person; the rest follow later, none lost."""
    await _reset(db_pool)
    await _queue(db_pool, "1", "2", "3", "4", "5")
    channel = _WindowedChannel()
    policy = HoldPolicy(limits=HeldNotices(release_batch=2, release_spacing_min=10))
    sender = OutboxSender(db_pool, {"whatsapp": channel}, policy=policy)
    await sender.send_pending()

    channel.open = True
    await _writes(db_pool)
    await sender.send_pending()

    assert channel.sent == ["1", "2"]
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT round(extract(epoch FROM run_after - created_at) / 60) FROM outbox "
            "WHERE state = 'pending' AND last_error IS NULL ORDER BY id"
        )
        assert [int(row[0]) for row in await cur.fetchall()] == [10, 10, 20]


async def test_the_oldest_held_row_is_given_up_past_the_limit_and_reported(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """E-D220: held rows are bounded per person, and giving one up is never silent."""
    await _reset(db_pool)
    await _queue(db_pool, "1", "2", "3")
    await _queue(db_pool, "otro", to="someone-else")
    reports: list[str] = []

    async def on_overflow() -> None:
        reports.append("overflow")

    policy = HoldPolicy(limits=HeldNotices(max_per_person=2), on_overflow=on_overflow)
    await OutboxSender(db_pool, {"whatsapp": _WindowedChannel()}, policy=policy).send_pending()

    assert [(row[1], row[2]) for row in await _rows(db_pool)] == [
        ("dead", OVERFLOWED),
        ("pending", HELD),
        ("pending", HELD),
        ("pending", HELD),
    ]
    assert reports == ["overflow"]
