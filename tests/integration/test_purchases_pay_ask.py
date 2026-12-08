"""R-Q64: who may start a supplier payment, and leaving it halfway."""

from __future__ import annotations

from pathlib import Path

import pytest

from integration.catalog_chat import clean_catalog_chat  # noqa: F401  autouse once imported
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    Paying,
    clean_paying,
    clean_purchases,
)
from integration.test_purchases_payments import ordered
from integration.test_purchases_prices import _rows
from invoicebot.store.db import Pool

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("clean_paying")]


@pytest.mark.parametrize(
    ("change", "card"),
    [
        ("UPDATE purchases_requests SET state = 'cancelled'", "CP-169"),
        ("DELETE FROM k_grants WHERE profile_id = 'daniel' AND area = 'gastos'", "CP-093"),
    ],
    ids=["a cancelled request", "no gastos"],
)
async def test_a_forged_pay_button_shows_the_card(
    db_pool: Pool, tmp_path: Path, change: str, card: str
) -> None:
    """R-Q64: "Pagar" asks nothing on a cancelled request or without ``gastos``."""
    world = Paying(db_pool, tmp_path)
    owner = world.chat()
    request = await ordered(owner, db_pool)
    chat = world.chat(sender="daniel")
    await chat.ready()
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE purchases_requests SET created_by = 'daniel'")
        await conn.execute(change)

    replies = await chat.press(f"com_pay_{request}")

    assert [sent.rule_id for sent in replies] == [card]


async def test_leaving_halfway_saves_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q64: the menu word drops the draft, and nothing was written before the last answer."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)
    await chat.press(f"com_pay_{request}")
    await chat.send("10")

    await chat.send("compras")

    assert await _rows(db_pool, "SELECT count(*) FROM purchases_payments") == [(0,)]
    assert await _rows(db_pool, "SELECT count(*) FROM expenses_expenses") == [(0,)]
