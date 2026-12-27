"""Missing expense documents in the notices and the daily summary (R-Q3, R-Q5, R-Q8)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import pytest_asyncio

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    DB_CHATTER,
    OWNER,
    clean_catalog_chat,
)
from integration.expenses_db import clear_expenses, set_missing_route
from integration.expenses_fakes import FakeFolders, FakeSheet
from integration.test_expenses_after import Pool, _World
from integration.test_expenses_channels import _expense, _run
from integration.test_kernel_held import PERSON, TEMPLATE, Meta, _transport
from invoicebot.channels.base import Channel, OutboundMessage
from invoicebot.kernel.held import HeldNotice
from invoicebot.kernel.registry import SummaryLine, SummaryScope
from invoicebot.kernel.summary import BACK_PRESS, PENDING_PRESS
from invoicebot.modules.expenses import changes, daily
from invoicebot.modules.expenses.texts_es import EXPENSES
from invoicebot.queue.outbox import OutboxSender, add
from invoicebot.store.invoices import touch_window

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> AsyncIterator[None]:
    async def clear() -> None:
        async with db_pool.connection() as conn:
            await clear_expenses(conn)
            await set_missing_route(conn, None)
            await conn.execute("DELETE FROM k_held_messages")
            await conn.execute("DELETE FROM k_held_template")

    await clear()
    yield
    await clear()


async def _route(pool: Pool, route: str) -> None:
    async with pool.connection() as conn:
        await set_missing_route(conn, route)


async def _lines(pool: Pool, tmp_path: Path, person: str, *, everyone: bool) -> Sequence[SummaryLine]:
    """Ask the registered expenses module for its summary sentences."""
    chat = _run(pool, tmp_path, "telegram").chat
    await chat.ready()
    door = chat._intake.front_door  # type: ignore[union-attr]  # ready() builds the intake
    assert door is not None
    source = door.registry.by_name("expenses").summary
    assert source is not None
    async with pool.connection() as conn:
        return await source.lines(conn, SummaryScope(person, everyone, door.registry.settings))


async def _daily(pool: Pool, tmp_path: Path, channel: Channel) -> list[OutboundMessage]:
    world = _World(pool, tmp_path, FakeFolders("root"), FakeSheet())
    chat = _run(pool, tmp_path, channel).chat
    env = await world.env(chat)
    return await world.run(chat, lambda task: daily.run(env, task))


@pytest.mark.parametrize(
    ("route", "sent", "summarised"),
    [("now", ["GA-018"], 0), ("summary", [], 1), ("off", [], 0)],
)
async def test_the_route_says_how_missing_documents_are_told(
    db_pool: Pool, tmp_path: Path, route: str, sent: list[str], summarised: int
) -> None:
    """R-Q3, R-Q5: ``now`` sends GA-018, ``summary`` gives the line and rows, ``off`` neither."""
    await _route(db_pool, route)
    await _expense(db_pool)

    queued = await _daily(db_pool, tmp_path, "telegram")
    lines = await _lines(db_pool, tmp_path, OWNER, everyone=True)
    listed = await _run(db_pool, tmp_path, "telegram").chat.press(PENDING_PRESS)

    assert [message.rule_id for message in queued] == sent
    assert len(lines) == summarised
    assert (
        len([button for message in listed for button in message.buttons if button.id != BACK_PRESS])
        == summarised
    )


@pytest.mark.parametrize(
    ("count", "said"),
    [(1, "1 gasto sin documento."), (2, "2 gastos sin documento.")],
)
async def test_the_summary_line_counts_in_singular_and_plural(
    db_pool: Pool, tmp_path: Path, count: int, said: str
) -> None:
    """R-Q5: GA-040 for one expense, GA-039 for more."""
    for before in range(count):
        await _expense(db_pool, nn_before=before)

    [line] = await _lines(db_pool, tmp_path, OWNER, everyone=True)

    assert EXPENSES.entries[line.text_id].format(**line.values) == said


async def test_an_expense_that_lacks_only_its_proof_is_counted(db_pool: Pool, tmp_path: Path) -> None:
    """R-G69, R-Q5: an expense that needs no invoice and still expects its proof counts in the line."""
    expense = await _expense(db_pool)
    async with db_pool.connection() as conn:
        await changes.mark_no_invoice(conn, expense.id, actor=OWNER, now=expense.created_at)
        await changes.expect_document(
            conn, expense.id, "payment_proof", None, actor=OWNER, now=expense.created_at
        )

    [line] = await _lines(db_pool, tmp_path, OWNER, everyone=True)

    assert EXPENSES.entries[line.text_id].format(**line.values) == "1 gasto sin documento."


async def test_someone_not_an_admin_gets_only_what_they_created(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q5: the admin's line covers every expense, anyone else's only their own."""
    person = await _run(db_pool, tmp_path, "telegram", sender=DB_CHATTER).chat.ready()
    await _expense(db_pool, creator=person)
    await _expense(db_pool, nn_before=1)

    [theirs] = await _lines(db_pool, tmp_path, person, everyone=False)
    [everything] = await _lines(db_pool, tmp_path, OWNER, everyone=True)

    assert (theirs.text_id, everything.values) == ("GA-040", {"n": 2})


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_pending_row_opens_the_expense_card(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q5: "Ver pendientes" lists the expense, and its row opens the card."""
    expense = await _expense(db_pool)
    [listed] = await _run(db_pool, tmp_path, channel).chat.press(PENDING_PRESS)

    card = await _run(db_pool, tmp_path, channel).press(listed.buttons[0].id)

    assert [button.title for button in listed.buttons if button.id != BACK_PRESS] == [expense.number]
    assert [message.rule_id for message in card] == ["GA-009"]


async def test_a_closed_whatsapp_window_holds_the_reminder(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q8: with the notice template set, GA-018 waits for the person instead of failing (was R-G28)."""
    await _route(db_pool, "now")
    await _expense(db_pool)
    [queued] = await _daily(db_pool, tmp_path, "whatsapp")
    # The same message, to the person the mock Meta transport has a number for.
    sent = queued.model_copy(update={"recipient": PERSON, "profile_id": PERSON})
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (PERSON,))
        await touch_window(conn, "whatsapp", PERSON, datetime.now(UTC) - timedelta(hours=25))
    meta = Meta()
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM outbox")
        await conn.execute("DELETE FROM k_held_messages")
        await conn.execute("DELETE FROM k_held_template")
        await add(conn, "whatsapp", PERSON, sent.model_dump(mode="json"))
    transport = _transport(db_pool, meta, HeldNotice(db_pool, EXPENSES.entries, TEMPLATE))

    await OutboxSender(db_pool, {"whatsapp": transport}).send_pending()

    async with db_pool.connection() as conn:
        held = await (await conn.execute("SELECT body FROM k_held_messages")).fetchall()
    assert held == [(sent.text,)]
