"""Typing a supplier's prices by hand, on both channels (R-Q58, E-D288)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    clean_purchases,
    purchases_chat,
)
from integration.test_catalog_api import NOW
from integration.test_purchases_supplier import _press, _seed, _titles
from invoicebot.modules.purchases import records
from invoicebot.modules.purchases.audit import By
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _draft(pool: Pool, creator: str, supplier: int, products: list[int], quantity: int = 10) -> int:
    """A draft asking ``quantity`` of each product."""
    lines = tuple(records.Line(product, product, Decimal(quantity), "caja") for product in products)
    async with pool.connection() as conn:
        new = records.NewRequest(supplier, "PEN", lines)
        request = await records.create_request(conn, By(creator, NOW), new, "COT-2027-007")
    return request.id


async def _rows(pool: Pool, query: str) -> list[tuple[Any, ...]]:
    async with pool.connection() as conn:
        return await (await conn.execute(query)).fetchall()


async def _versions(pool: Pool) -> list[tuple[Any, ...]]:
    return await _rows(
        pool,
        "SELECT version, includes_igv, total_net, total_gross, reference, valid_until"
        " FROM purchases_versions WHERE version > 0 ORDER BY version",
    )


async def _history(pool: Pool) -> list[tuple[Any, ...]]:
    return await _rows(
        pool, "SELECT amount, includes_igv, source, source_ref FROM catalog_prices ORDER BY id"
    )


async def _answer(chat: CatalogChat, request: int, igv: str, *prices: str) -> Replies:
    """Open the request's prices, choose ``igv`` and type each price."""
    asked = await chat.press(f"com_price_{request}")
    replies = await chat.press(_press(asked, igv))
    for price in prices:
        replies = await chat.send(price)
    return replies


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize(
    ("igv", "expected"),
    [
        ("Sin IGV", (False, Decimal("35.00"), Decimal("41.30"))),
        ("Con IGV", (True, Decimal("29.66"), Decimal("35.00"))),
    ],
)
async def test_prices_with_and_without_igv_make_a_version(
    db_pool: Pool, tmp_path: Path, channel: Channel, igv: str, expected: tuple[bool, Decimal, Decimal]
) -> None:
    """R-Q58: IGV is asked, then each line; one version and a typed price per line."""
    included, net, gross = expected
    (alfa,), goods = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A", "Gaseosa B"])
    chat = purchases_chat(db_pool, tmp_path, channel)
    request = await _draft(db_pool, await chat.ready(), alfa, goods)

    asked = await chat.press(f"com_price_{request}")
    assert asked[-1].rule_id == "CP-015"
    assert _titles(asked) == ["Sin IGV", "Con IGV", "Volver"]
    first = await chat.press(_press(asked, igv))
    assert first[-1].rule_id == "CP-016"
    assert "Gaseosa A (PEN)" in first[-1].text
    second = await chat.send("2")
    assert "Gaseosa B (PEN)" in second[-1].text
    validity = await chat.send("1.50")
    assert validity[-1].rule_id == "CP-024"
    assert _titles(validity) == ["No dice", "Escribir fecha", "Volver"]
    saved = await chat.press(_press(validity, "No dice"))

    assert [reply.rule_id for reply in saved[-2:]] == ["CP-018", "CP-033"]
    assert "Guardados 2 precios" in saved[-2].text
    assert await _versions(db_pool) == [(1, included, net, gross, None, None)]
    assert await _history(db_pool) == [
        (Decimal("2.0000"), included, "typed", None),
        (Decimal("1.5000"), included, "typed", None),
    ]


async def test_a_bad_price_is_asked_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q58: words, zero and a total that cannot be stored are not prices."""
    (alfa,), goods = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"])
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    request = await _draft(db_pool, await chat.ready(), alfa, goods, quantity=1000)
    await _answer(chat, request, "Sin IGV")

    for bad in ("dos soles", "0", "-3", "99999999"):
        replies = await chat.send(bad)
        assert replies[-1].rule_id == "CP-016"
    validity = await chat.send("2")

    assert validity[-1].rule_id == "CP-024"
    saved = await chat.press(_press(validity, "No dice"))
    assert [reply.rule_id for reply in saved[-2:]] == ["CP-017", "CP-033"]
    assert await _history(db_pool) == [(Decimal("2.0000"), False, "typed", None)]


async def test_the_validity_date_is_kept(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q58: "Escribir fecha" takes a dd/mm, asked again when it is none."""
    (alfa,), goods = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"])
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    request = await _draft(db_pool, await chat.ready(), alfa, goods)

    validity = await _answer(chat, request, "Sin IGV", "2")
    asked = await chat.press(_press(validity, "Escribir fecha"))
    assert asked[-1].rule_id == "CP-025"
    again = await chat.send("31/02")
    assert again[-1].rule_id == "CP-008"
    saved = await chat.send("31/12")

    assert [reply.rule_id for reply in saved[-2:]] == ["CP-017", "CP-033"]
    (version,) = await _versions(db_pool)
    until = version[-1]
    assert isinstance(until, date)
    assert (until.day, until.month) == (31, 12)


async def test_leaving_halfway_saves_no_version(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q58: nothing is stored until the last answer."""
    (alfa,), goods = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A", "Gaseosa B"])
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    request = await _draft(db_pool, await chat.ready(), alfa, goods)

    await _answer(chat, request, "Sin IGV", "2")
    home = await chat.send("/compras")
    assert home[-1].rule_id == "CP-001"

    assert await _versions(db_pool) == []
    assert await _history(db_pool) == []


async def test_a_second_press_saves_one_version(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q58: an old button shows the card and changes nothing."""
    (alfa,), goods = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"])
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    request = await _draft(db_pool, await chat.ready(), alfa, goods)

    validity = await _answer(chat, request, "Sin IGV", "2")
    await chat.press(_press(validity, "No dice"))
    again = await chat.press(_press(validity, "No dice"))

    assert again[-1].rule_id == "CP-169"
    assert len(await _versions(db_pool)) == 1


async def test_prices_of_another_persons_request_are_refused(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q77: its button id opens nothing."""
    (alfa,), goods = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"])
    chat = purchases_chat(db_pool, tmp_path, "telegram", sender="daniel")
    await chat.ready()
    request = await _draft(db_pool, "otra", alfa, goods)

    replies = await chat.press(f"com_price_{request}")

    assert replies[-1].rule_id == "CP-001"
