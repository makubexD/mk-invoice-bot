"""Comparing the offers for one sale, on both channels (R-Q61, E-D291)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    clean_purchases,
    purchases_chat,
)
from integration.test_catalog_api import NOW
from integration.test_purchases_order import _priced, _states
from integration.test_purchases_prices import _draft
from integration.test_purchases_supplier import _press, _seed, _titles
from invoicebot.modules.purchases import records
from invoicebot.modules.purchases.audit import By
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


def _described(replies: Replies) -> list[str | None]:
    return [button.description for button in replies[-1].buttons]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_second_priced_offer_opens_the_comparison(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q61: nothing until a second has prices; choosing one rejects the other."""
    (alfa, beta), (soda,) = await _seed(db_pool, ["Bebidas Alfa", "Bebidas Beta"], ["Gaseosa A"])
    chat = purchases_chat(db_pool, tmp_path, channel)
    me = await chat.ready()
    first = await _draft(db_pool, me, alfa, [soda])
    second = await _draft(db_pool, me, beta, [soda])

    waiting = await _priced(chat, first, "3")
    assert waiting[-1].rule_id == "CP-017"
    compared = await _priced(chat, second, "2")

    assert compared[-1].rule_id == "CP-038"
    assert "Respondieron 2 de 2" in compared[-1].text
    assert _titles(compared) == ["Bebidas Beta", "Bebidas Alfa", "Volver"]
    assert _described(compared) == ["S/ 20.00 · la menor", "S/ 30.00", None]
    chosen = await chat.press(_press(compared, "Bebidas Alfa"))
    assert chosen[-1].rule_id == "CP-033"
    done = await chat.press(_press(chosen, "Solo pagar"))
    assert "CP-036" in [reply.rule_id for reply in done]
    assert await _states(db_pool) == [("accepted", 1), ("rejected", None)]

    again = await chat.press(_press(compared, "Bebidas Beta"))

    assert again[-1].rule_id == "CP-169"
    assert await _states(db_pool) == [("accepted", 1), ("rejected", None)]


async def test_volver_on_the_comparison_opens_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: "Volver" on CP-038 opens the request card."""
    (alfa, beta), (soda,) = await _seed(db_pool, ["Bebidas Alfa", "Bebidas Beta"], ["Gaseosa A"])
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    me = await chat.ready()
    first = await _draft(db_pool, me, alfa, [soda])
    second = await _draft(db_pool, me, beta, [soda])
    await _priced(chat, first, "3")

    compared = await _priced(chat, second, "2")
    back = await chat.press(_press(compared, "Volver"))

    assert compared[-1].rule_id == "CP-038"
    assert back[-1].rule_id == "CP-169"


async def test_the_card_orders_the_only_offer_that_came(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q74, R-Q60: with one of two suppliers answering, its card still orders."""
    (alfa, beta), (soda,) = await _seed(db_pool, ["Bebidas Alfa", "Bebidas Beta"], ["Gaseosa A"])
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    me = await chat.ready()
    first = await _draft(db_pool, me, alfa, [soda])
    second = await _draft(db_pool, me, beta, [soda])
    await _priced(chat, first, "3")

    card = await chat.press(f"com_card_{first}")
    offered = await chat.press(_press(card, "Confirmar pedido"))

    assert offered[-1].rule_id == "CP-033"
    await _priced(chat, second, "2")
    card = await chat.press(f"com_card_{first}")
    compared = await chat.press(_press(card, "Confirmar pedido"))
    assert compared[-1].rule_id == "CP-038"
    chosen = await chat.press(_press(compared, "Bebidas Alfa"))
    await chat.press(_press(chosen, "Solo pagar"))
    stale = await chat.press(f"com_toorder_{first}")
    assert stale[-1].rule_id == "CP-093"  # an ordered request only shows its card


async def test_ties_and_incomplete_offers(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q61: equal totals are both "la menor"; an incomplete offer never is."""
    names = ["Bebidas Alfa", "Bebidas Beta", "Bebidas Gama"]
    suppliers, goods = await _seed(db_pool, names, ["Gaseosa A", "Gaseosa B", "Nectar C"])
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    me = await chat.ready()
    first, second, third = [await _draft(db_pool, me, party, goods[:2]) for party in suppliers]

    await _priced(chat, first, "2", "2")
    await _priced(chat, second, "2", "2")
    saved = await _priced(chat, third, "1", "otro", "Nectar C", "1")
    compared = await chat.press(_press(saved, "Rechazar"))

    assert "Respondieron 3 de 3" in compared[-1].text
    assert _described(compared) == [
        "S/ 10.00 · incompleta, falta 1 línea",
        "S/ 40.00 · la menor",
        "S/ 40.00 · la menor",
        None,
    ]


async def test_two_currencies_have_no_lowest(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q61: without an exchange rate the totals are shown as they are."""
    (alfa, beta), (soda,) = await _seed(db_pool, ["Bebidas Alfa", "Bebidas Beta"], ["Gaseosa A"])
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    me = await chat.ready()
    first = await _draft(db_pool, me, alfa, [soda])
    second = await _draft(db_pool, me, beta, [soda])
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE purchases_requests SET currency = 'USD' WHERE id = %s", (second,))

    await _priced(chat, first, "3")
    compared = await _priced(chat, second, "2")

    assert _described(compared) == ["USD 20.00", "S/ 30.00", None]


async def test_other_products_are_not_compared(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q61: requests of one sale for different goods are each ordered alone."""
    (alfa, beta), (soda, cola) = await _seed(
        db_pool, ["Bebidas Alfa", "Bebidas Beta"], ["Gaseosa A", "Gaseosa B"]
    )
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    me = await chat.ready()
    first = await _draft(db_pool, me, alfa, [soda])
    await _draft(db_pool, me, beta, [cola])

    offered = await _priced(chat, first, "3")

    assert offered[-1].rule_id == "CP-033"
    assert "S/ 30.00" in offered[-1].text


async def test_a_request_one_may_not_change_is_not_compared(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q77: another buyer's request is neither listed nor rejected by this one's choice."""
    (alfa, beta), (soda,) = await _seed(db_pool, ["Bebidas Alfa", "Bebidas Beta"], ["Gaseosa A"])
    chat = purchases_chat(db_pool, tmp_path, "telegram", sender="daniel")
    me = await chat.ready()
    theirs = await _draft(db_pool, "otra", beta, [soda])
    line = records.Line(soda, soda, Decimal(10), "caja", Decimal(1))
    async with db_pool.connection() as conn:
        request = await records.get_request(conn, theirs)
        assert request is not None
        offer = records.Offer((line,), includes_igv=False)
        await records.add_version(conn, By("otra", NOW), request, offer, Decimal(18))
    mine = await _draft(db_pool, me, alfa, [soda])

    priced = await _priced(chat, mine, "3")

    assert "CP-038" not in [reply.rule_id for reply in priced]
    await chat.press(f"com_order_{mine}_1")
    assert await _states(db_pool) == [("draft", None), ("accepted", 1)]
