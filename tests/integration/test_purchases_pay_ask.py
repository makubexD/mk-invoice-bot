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
from integration.test_purchases_supplier import _press, _titles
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


def _accounts(count: int, *, active: bool = True) -> dict[str, object]:
    return {
        "accounts": [
            {
                "code": f"B{n:02}",
                "name": f"Banco {n:02}",
                "currency": "PEN",
                "sheet_code": f"B{n:02}",
                "active": active,
            }
            for n in range(count)
        ]
    }


async def test_with_no_account_to_pay_from_it_says_so(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q64: euros have no cash, so with every account off there is nothing to pay from."""
    chat = Paying(db_pool, tmp_path).chat()
    chat.erp_modules = {**chat.erp_modules, "bank": _accounts(1, active=False)}
    request = await ordered(chat, db_pool)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE purchases_requests SET currency = 'EUR'")
    await chat.press(f"com_pay_{request}")

    replies = await chat.send("10")

    assert [sent.rule_id for sent in replies] == ["CP-182"]


async def test_otra_cuenta_pages_and_a_later_account_can_be_picked(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q64: more accounts than a list holds come in pages."""
    chat = Paying(db_pool, tmp_path).chat()
    chat.erp_modules = {**chat.erp_modules, "bank": _accounts(14)}
    request = await ordered(chat, db_pool)
    await chat.press(f"com_pay_{request}")
    offered = await chat.send("10")
    first = await chat.press(_press(offered, "Otra cuenta"))

    second = await chat.press(first[-1].buttons[-1].id)
    picked = await chat.press(_press(second, "Banco 13"))

    assert "Banco 13" not in _titles(first)
    assert [sent.rule_id for sent in picked] == ["CP-051"]


async def test_the_usual_account_is_the_first_active_pen_one_when_none_is_chosen(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-Q64, §3: with no purchases.default_account a dollar account listed first is not offered first."""
    chat = Paying(db_pool, tmp_path).chat()
    dollars = {"code": "D01", "name": "Banco Dolares", "currency": "USD", "sheet_code": "D01", "active": True}
    chat.erp_modules = {**chat.erp_modules, "bank": {"accounts": [dollars, *_accounts(2)["accounts"]]}}
    request = await ordered(chat, db_pool)
    await chat.press(f"com_pay_{request}")

    offered = await chat.send("10")

    assert _titles(offered)[0] == "Banco 00"
