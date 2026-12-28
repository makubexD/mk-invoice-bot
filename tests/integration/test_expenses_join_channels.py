"""R-G74: "Unir con otro gasto" on both channels: the card entry, the list, the confirmation and the join."""

from __future__ import annotations

from pathlib import Path

import pytest

from integration.catalog_chat import CHANNELS, DB_CHATTER, Channel, clean_catalog_chat  # noqa: F401  autouse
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

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _joined_card(chat, expense_id: int):  # type: ignore[no-untyped-def]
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
