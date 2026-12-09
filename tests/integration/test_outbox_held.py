"""Integration tests for the rows a channel cannot send free: moved, held and released (E-D220)."""

import logging
from datetime import timedelta
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.config.models import HeldNotices, RetentionDays
from invoicebot.queue.held import OVERFLOWED, HoldPolicy
from invoicebot.queue.outbox import (
    OutboxRow,
    OutboxSender,
    OutsideWindow,
    PermanentSendError,
    add,
    has_pending_document,
)
from invoicebot.store.retention import prune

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
        await conn.execute("DELETE FROM k_held_messages")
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


async def _waiting(pool: AsyncConnectionPool[AsyncConnection[Any]]) -> list[str]:
    """The texts of the unreleased held entries, oldest first."""
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT body FROM k_held_messages WHERE released_at IS NULL ORDER BY id")
        return [row[0] for row in await cur.fetchall()]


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
    assert [row[:3] for row in await _rows(db_pool)] == [("whatsapp", "sent", None)]
    assert await _waiting(db_pool) == ["aviso"]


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


async def test_a_moved_row_the_other_channel_refuses_is_held_again_and_logs_only_the_class(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], caplog: pytest.LogCaptureFixture
) -> None:
    """E-D220, R-11.10: the take-back path logs a WARNING with the error's class, never its text."""
    await _reset(db_pool)
    await _queue(db_pool, "aviso")
    caplog.set_level(logging.WARNING)

    async def refuses(_row: OutboxRow) -> str | None:
        raise PermanentSendError("no puedo enviar a +51999888777")

    sender = OutboxSender(
        db_pool,
        {"whatsapp": _WindowedChannel(), "telegram": refuses},
        policy=HoldPolicy(reachable={"telegram": {PERSON}}),
    )
    await sender.send_pending()

    (record,) = [r for r in caplog.records if "held again" in r.getMessage()]
    assert record.levelno == logging.WARNING
    assert record.getMessage().endswith("held again: PermanentSendError")
    assert "+51999888777" not in caplog.text
    assert await _waiting(db_pool) == ["aviso"]


async def test_a_person_the_other_channel_does_not_know_is_held(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """E-D220: another channel counts only when it can reach this person."""
    await _reset(db_pool)
    await _queue(db_pool, "aviso")
    policy = HoldPolicy(reachable={"telegram": {"someone-else"}})

    await OutboxSender(db_pool, {"whatsapp": _WindowedChannel()}, policy=policy).send_pending()

    assert [row[:3] for row in await _rows(db_pool)] == [("whatsapp", "sent", None)]
    assert await _waiting(db_pool) == ["aviso"]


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


async def test_a_message_dated_just_before_the_hold_still_releases_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-Q8: the channel's clock and its whole seconds do not strand a message."""
    await _reset(db_pool)
    await _queue(db_pool, "aviso")
    channel = _WindowedChannel()
    sender = OutboxSender(db_pool, {"whatsapp": channel})
    await sender.send_pending()
    channel.open = True
    await _writes(db_pool, ago=timedelta(seconds=5))

    assert await sender.send_pending() == 1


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
        ("sent", None),
        ("sent", None),
        ("sent", None),
    ]
    assert await _waiting(db_pool) == ["2", "3", "otro"]
    assert reports == ["overflow"]


async def test_a_held_document_is_kept_and_released_with_its_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """E-D220: retention keeps a held row, its files stay wanted, and the copy has all of it."""
    await _reset(db_pool)
    payload = {"channel": "whatsapp", "text": "revisa", "rule_id": "BR-X", "document": {"path": "a.pdf"}}
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO invoices (profile_id, origin_channel, state) "
            "VALUES (%s, 'whatsapp', 'RECEIVED') RETURNING id",
            (PERSON,),
        )
        row = await cur.fetchone()
        assert row is not None
        invoice_id = int(row[0])
        await add(conn, "whatsapp", PERSON, payload, invoice_id=invoice_id)
    sender = OutboxSender(db_pool, {"whatsapp": _WindowedChannel()})
    await sender.send_pending()

    async with db_pool.connection() as conn:
        await conn.execute("UPDATE outbox SET created_at = now() - interval '999 days'")
        await prune(conn, RetentionDays(messages_payload=1, outbox=1, events=1, jobs=1))
        assert await has_pending_document(conn, invoice_id, "BR-X")
    await _writes(db_pool)
    channel = _WindowedChannel()
    channel.open = True
    await OutboxSender(db_pool, {"whatsapp": channel}).send_pending()

    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT invoice_id, payload_json FROM outbox ORDER BY id DESC LIMIT 1")
        assert await cur.fetchone() == (invoice_id, payload)
        await conn.execute("UPDATE k_held_messages SET released_at = now() - interval '999 days'")
        await prune(conn, RetentionDays(messages_payload=1, outbox=1, events=1, jobs=1))
        cur = await conn.execute("SELECT count(*) FROM k_held_messages")
        assert await cur.fetchone() == (0,)
        await conn.execute("DELETE FROM outbox")
        await conn.execute("DELETE FROM invoices WHERE id = %s", (invoice_id,))


async def test_a_moved_row_the_other_channel_refuses_is_held_again(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-1.10, E-D220: Telegram refusing for good puts the row back to wait on WhatsApp."""
    await _reset(db_pool)
    await _queue(db_pool, "aviso")
    whatsapp = _WindowedChannel()

    async def refused(_row: OutboxRow) -> str | None:
        raise PermanentSendError("bot was blocked")

    sender = OutboxSender(
        db_pool,
        {"whatsapp": whatsapp, "telegram": refused},
        policy=HoldPolicy(reachable={"telegram": {PERSON}}),
    )

    await sender.send_pending()

    assert [row[:3] for row in await _rows(db_pool)] == [("whatsapp", "sent", None)]
    assert await _waiting(db_pool) == ["aviso"]
    whatsapp.open = True
    await _writes(db_pool)
    assert await sender.send_pending() == 1
    assert whatsapp.sent == ["aviso"]


async def test_a_person_writing_during_the_send_gets_the_row_at_once(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-1.10, E-D220: a late-dated message that arrives mid-send is not answered by a hold."""
    await _reset(db_pool)
    await _queue(db_pool, "aviso")
    calls: list[int] = []

    async def late(row: OutboxRow) -> str | None:
        calls.append(row.id)
        if len(calls) == 1:
            await _writes(db_pool, ago=timedelta(minutes=3))
            raise OutsideWindow
        return None

    assert await OutboxSender(db_pool, {"whatsapp": late}).send_pending() == 1
    assert await _waiting(db_pool) == []


async def test_a_taken_back_row_goes_out_when_they_wrote_while_it_was_away(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-1.10, E-D220: a WhatsApp message sent while Telegram was failing releases the row."""
    await _reset(db_pool)
    await _queue(db_pool, "aviso")
    whatsapp = _WindowedChannel()

    async def refused(_row: OutboxRow) -> str | None:
        await _writes(db_pool)
        whatsapp.open = True
        raise PermanentSendError("gave up")

    sender = OutboxSender(
        db_pool,
        {"whatsapp": whatsapp, "telegram": refused},
        policy=HoldPolicy(reachable={"telegram": {PERSON}}),
    )

    await sender.send_pending()
    await sender.send_pending()

    assert whatsapp.sent == ["aviso"]


async def test_the_sweep_leaves_an_unswept_row_for_the_person_s_own_message(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-Q8, E-D276: a taken-back summary is not released by the sweep, so it cannot skip the check."""
    await _reset(db_pool)
    await _queue(db_pool, "resumen", "aviso")
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE outbox SET payload_json = jsonb_set(payload_json, '{rule_id}', '\"K-012\"') "
            "WHERE payload_json->>'text' = 'resumen'"
        )
    whatsapp = _WindowedChannel()

    async def refused(_row: OutboxRow) -> str | None:
        await _writes(db_pool)
        whatsapp.open = True
        raise PermanentSendError("gave up")

    sender = OutboxSender(
        db_pool,
        {"whatsapp": whatsapp, "telegram": refused},
        policy=HoldPolicy(reachable={"telegram": {PERSON}}, unswept=("K-012",)),
    )

    await sender.send_pending()
    await sender.send_pending()

    assert whatsapp.sent == ["aviso"]
    assert await _waiting(db_pool) == ["resumen"]
