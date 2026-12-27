"""The daily owner read and reminder, against real Postgres and a fake sheet (R-G17, R-G21)."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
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
from integration.test_expenses_channels import _expense, _run, send_outside_window
from invoicebot.channels.base import Channel, OutboundMessage
from invoicebot.kernel.registry import TaskContext
from invoicebot.modules.expenses import changes, daily, expenses

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    """GA-018 is sent at once only on the ``now`` route (R-Q5); the default is the summary."""
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await set_missing_route(conn, "now")
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await set_missing_route(conn, None)


async def _daily(pool: Pool, tmp_path: Path, channel: Channel) -> list[OutboundMessage]:
    """Run the daily task once and return what it queued."""
    world = _World(pool, tmp_path, FakeFolders("root"), FakeSheet())
    chat = _run(pool, tmp_path, channel).chat
    env = await world.env(chat)
    return await world.run(chat, lambda task: daily.run(env, task))


def _lines(sent: OutboundMessage) -> list[str]:
    """Return the lines after GA-018's first sentence."""
    return sent.text.split("pendientes: ")[1].split("\n", 1)[1].split("\n")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_nothing_missing_sends_nothing(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G21: no missing document, no reminder."""
    assert await _daily(db_pool, tmp_path, channel) == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_creator_sees_their_own_lines_and_the_owner_all_once(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G21: one message each, the owner's holding every expense, their own included."""
    person = await _run(db_pool, tmp_path, channel, sender=DB_CHATTER).chat.ready()
    theirs = await _expense(db_pool, creator=person)
    owners = await _expense(db_pool, nn_before=1)

    sent = await _daily(db_pool, tmp_path, channel)

    assert sorted(message.rule_id or "" for message in sent) == ["GA-018", "GA-018"]
    by_count = sorted(sent, key=lambda message: len(_lines(message)))
    assert _lines(by_count[0]) == [f"{theirs.number} · Grifo Sur · falta factura"]
    assert [line.split(" · ")[0] for line in _lines(by_count[1])] == [theirs.number, owners.number]
    assert [button.title for button in by_count[0].buttons] == ["Ver pendientes"]


async def test_an_eleventh_expense_is_counted_not_listed(db_pool: Pool, tmp_path: Path) -> None:
    """R-G21: 10 lines, then how many more."""
    for before in range(11):
        await _expense(db_pool, nn_before=before)

    [sent] = await _daily(db_pool, tmp_path, "telegram")

    lines = _lines(sent)
    assert len(lines) == 11
    assert lines[-1] == "y 1 más"


async def test_an_expense_that_lacks_only_its_proof_is_reminded_of_it(db_pool: Pool, tmp_path: Path) -> None:
    """R-G69, R-G21: an expense that needs no invoice and still expects its payment proof is named with it."""
    expense = await _expense(db_pool)
    async with db_pool.connection() as conn:
        await changes.mark_no_invoice(conn, expense.id, actor=OWNER, now=expense.created_at)
        await changes.expect_document(
            conn, expense.id, "payment_proof", None, actor=OWNER, now=expense.created_at
        )

    [sent] = await _daily(db_pool, tmp_path, "telegram")

    assert _lines(sent) == [f"{expense.number} · Grifo Sur · falta constancia de pago"]


async def test_a_cancelled_expense_is_absent(db_pool: Pool, tmp_path: Path) -> None:
    """R-G21: a cancelled expense lacks nothing."""
    cancelled = await _expense(db_pool)
    kept = await _expense(db_pool, nn_before=1)
    async with db_pool.connection() as conn:
        await changes.cancel(conn, cancelled.id, actor=OWNER, now=cancelled.created_at)

    [sent] = await _daily(db_pool, tmp_path, "telegram")

    assert [line.split(" · ")[0] for line in _lines(sent)] == [kept.number]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_button_opens_the_pending_list_without_a_focus(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G21: "Ver pendientes" works from the reminder alone."""
    expense = await _expense(db_pool)
    [sent] = await _daily(db_pool, tmp_path, channel)

    listed = await _run(db_pool, tmp_path, channel).press(sent.buttons[0].id)

    assert [message.rule_id for message in listed] == ["GA-034"]
    assert [button.title for button in listed[0].buttons] == [expense.number, "Volver"]
    assert listed[0].buttons[-1].id == "gas_home"


async def test_an_unreadable_book_does_not_stop_the_reminder(
    db_pool: Pool, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-G21: the reminder comes from the database."""
    await _expense(db_pool)
    world = _World(db_pool, tmp_path, FakeFolders("root"), FakeSheet())
    chat = world.chat()
    env = await world.env(chat)
    world.sheet.fail("read")
    outcomes: list[daily.DailyRun] = []

    async def run(task: TaskContext) -> None:
        outcomes.append(await daily.run(env, task))

    sent = await world.run(chat, run)

    assert [message.rule_id for message in sent] == ["GA-018"]
    assert outcomes == [daily.DailyRun(read=False, complete=False)]
    assert re.search(r"could not be read \((StorageRefused|StorageUnavailable) at \w+\.py:\d+", caplog.text)


async def test_a_closed_whatsapp_window_changes_no_expense(db_pool: Pool, tmp_path: Path) -> None:
    """R-G28, E-D220: a closed window keeps GA-018 for later; the expense stays as it was."""
    expense = await _expense(db_pool)
    [sent] = await _daily(db_pool, tmp_path, "whatsapp")

    await send_outside_window(db_pool, tmp_path, sent)

    async with db_pool.connection() as conn:
        assert await expenses.get(conn, expense.id) == expense
