"""R-G74: "Unir con otro gasto" on both channels: the card entry, the list, the confirmation and the join."""

from __future__ import annotations

from pathlib import Path

import pytest

from integration.catalog_chat import CHANNELS, DB_CHATTER, CatalogChat, Channel, Replies, clean_catalog_chat  # noqa: F401  autouse
from integration.test_expenses_card_channels import (
    OTHER,
    Pool,
    _chat,
    _cover,
    _expenses,
    _no_expenses,  # noqa: F401  autouse once imported
    _say,
    _titles,
)
from invoicebot.modules.expenses.records import Expense

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _joined_card(chat: CatalogChat, expense_id: int) -> Replies:
    await _say(chat, "/gastos")
    return await chat.press(f"gas_card_{expense_id}")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_card_offers_the_join_to_a_person_who_may_cancel(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G74, R-G23: the owner sees "Unir con otro gasto" on an open card, before "Anular"."""
    expense = (await _expenses(db_pool, 1))[0]
    chat = _chat(db_pool, tmp_path, channel)

    replies = await _joined_card(chat, expense.id)

    titles = _titles(replies)
    assert titles.index("Unir con otro gasto") < titles.index("Anular")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_cover_is_not_offered_the_join(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G23: a ``gastos`` cover may not cancel, so it may not join."""
    expense = (await _expenses(db_pool, 1, creator=OTHER))[0]
    chat = _chat(db_pool, tmp_path, channel, DB_CHATTER)
    await _cover(db_pool, await chat.ready(), "gastos")

    replies = await chat.press(f"gas_card_{expense.id}")

    assert "Unir con otro gasto" not in _titles(replies)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_list_holds_only_the_vendors_other_open_expenses(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G74: same vendor, open, not this one."""
    mine, other = await _expenses(db_pool, 2)
    await _expenses(db_pool, 1, vendor="Taller Sur")
    chat = _chat(db_pool, tmp_path, channel)
    await _say(chat, "/gastos")

    replies = await chat.press(f"gas_join_{mine.id}")

    assert replies[0].rule_id == "GA-690"
    assert _titles(replies)[:-1] == [other.number]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_empty_list_says_so_and_offers_the_card(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G74: no other open expense of the vendor."""
    mine = (await _expenses(db_pool, 1))[0]
    chat = _chat(db_pool, tmp_path, channel)
    await _say(chat, "/gastos")

    replies = await chat.press(f"gas_join_{mine.id}")

    assert [r.rule_id for r in replies] == ["GA-691"]
    assert _titles(replies) == ["Volver"]


async def _join_screen(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> tuple[CatalogChat, list[Expense], Replies]:
    first, second = await _expenses(db_pool, 2, paid=True)
    chat = _chat(db_pool, tmp_path, channel)
    await _say(chat, "/gastos")
    listed = await chat.press(f"gas_join_{first.id}")
    return chat, [first, second], listed


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_whole_path_ends_on_the_kept_card_with_both_payments(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G74: list, confirmation, join; the closed expense is cancelled and its payment moved."""
    chat, (first, second), listed = await _join_screen(db_pool, tmp_path, channel)

    asked = await chat.press(listed[0].buttons[0].id)
    done = await chat.press(next(b.id for b in asked[-1].buttons if b.title == "Unir"))

    assert asked[-1].rule_id == "GA-692"
    assert [r.rule_id for r in done][-2:] == ["GA-696", "GA-009"]
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT expense_id, count(*) FROM expenses_payments GROUP BY 1")
        counts = dict(await cur.fetchall())
        cur = await conn.execute("SELECT state FROM expenses_expenses WHERE id = %s", (second.id,))
        state = (await cur.fetchone())[0]
    assert counts == {first.id: 2}
    assert state == "cancelled"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_second_press_of_unir_changes_nothing(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G74: the same button again writes nothing."""
    chat, (first, _), listed = await _join_screen(db_pool, tmp_path, channel)
    asked = await chat.press(listed[0].buttons[0].id)
    unir = next(b.id for b in asked[-1].buttons if b.title == "Unir")
    await chat.press(unir)

    await chat.press(unir)

    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM expenses_payments WHERE expense_id = %s", (first.id,))
        assert (await cur.fetchone())[0] == 2
        cur = await conn.execute("SELECT count(*) FROM expenses_joins")
        assert (await cur.fetchone())[0] == 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_refused_join_says_why_on_the_screen(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G74: two filed invoices are refused with GA-699 at the confirmation."""
    chat, (first, second), listed = await _join_screen(db_pool, tmp_path, channel)
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE expenses_expenses SET invoice_state = 'filed', invoice_doc = 'F001-' || id, "
            "invoice_file_id = 'f', invoice_total = 100, invoice_currency = 'PEN' WHERE id = ANY(%s)",
            ([first.id, second.id],),
        )

    refused = await chat.press(listed[0].buttons[0].id)

    assert refused[-1].rule_id == "GA-699"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_cover_is_denied_at_the_list(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G23: without the right to cancel the list answers K-002."""
    first = (await _expenses(db_pool, 1, creator=OTHER))[0]
    chat = _chat(db_pool, tmp_path, channel, DB_CHATTER)
    await _cover(db_pool, await chat.ready(), "gastos")

    denied = await chat.press(f"gas_join_{first.id}")

    assert denied[-1].rule_id == "K-002"


async def _three_open(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> tuple[CatalogChat, list[Expense], Replies]:
    expenses = await _expenses(db_pool, 3, paid=True)
    chat = _chat(db_pool, tmp_path, channel)
    await _say(chat, "/gastos")
    return chat, expenses, await chat.press(f"gas_join_{expenses[0].id}")


async def _nothing_joined(db_pool: Pool, expenses: list[Expense]) -> None:
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM expenses_joins")
        assert (await cur.fetchone())[0] == 0
        cur = await conn.execute(
            "SELECT count(*) FROM expenses_expenses WHERE id = ANY(%s) AND state = 'cancelled'",
            ([e.id for e in expenses],),
        )
        assert (await cur.fetchone())[0] == 0


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("forged", ["first", "²", "9" * 30, "third"])
async def test_a_forged_confirmation_is_stale_and_joins_nothing(
    db_pool: Pool, tmp_path: Path, channel: Channel, forged: str
) -> None:
    """R-G74, R-9.9: a hand-made ``joinok`` is a stale press: no crash reply, nothing joined."""
    chat, expenses, listed = await _three_open(db_pool, tmp_path, channel)
    asked = await chat.press(listed[0].buttons[0].id)
    real = next(b.id for b in asked[-1].buttons if b.title == "Unir")
    token = real.rsplit("_", 1)[1]
    confirmed = int(real.rsplit("_", 2)[1])
    unasked = next(e.id for e in expenses[1:] if e.id != confirmed)
    value = {"first": str(expenses[0].id), "third": str(unasked)}.get(forged, forged)

    replies = await chat.press(f"gas_joinok_{value}_{token}")

    assert "K-001" not in [r.rule_id for r in replies]
    await _nothing_joined(db_pool, expenses)


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("forged", ["²", "9" * 30])
async def test_a_forged_pick_is_stale(db_pool: Pool, tmp_path: Path, channel: Channel, forged: str) -> None:
    """R-G74, R-9.9: a hand-made ``joinpick`` with a non-ASCII or oversized id is a stale press."""
    chat, expenses, listed = await _three_open(db_pool, tmp_path, channel)
    token = listed[0].buttons[0].id.rsplit("_", 1)[1]

    replies = await chat.press(f"gas_joinpick_{forged}_{token}")

    assert "K-001" not in [r.rule_id for r in replies]
    await _nothing_joined(db_pool, expenses)
