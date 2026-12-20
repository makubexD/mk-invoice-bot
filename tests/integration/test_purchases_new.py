"""A request with no sale, on both channels (R-Q51, E-D285)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    Channel,
    clean_catalog_chat,
)
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    clean_purchases,
    purchases_chat,
)
from integration.test_catalog_api import NOW, SEEDED_GROUPS
from integration.test_purchases_supplier import _focus, _press, _price, _seed, _titles
from invoicebot.modules.catalog import parties
from invoicebot.modules.purchases import records
from invoicebot.modules.purchases.audit import By
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


def _bought(focus: dict[str, object]) -> list[tuple[int, str]]:
    lines: Sequence[dict[str, object]] = focus["lines"]  # type: ignore[assignment]  # stored lines
    return [(int(str(line["product_id"])), str(line["quantity"])) for line in lines]


async def _past(pool: Pool, creator: str, supplier: int, product: int, number: str) -> None:
    line = records.Line(product, product, Decimal(7), "caja")
    async with pool.connection() as conn:
        await records.create_request(
            conn, By(creator, NOW), records.NewRequest(supplier, "PEN", (line,)), number
        )


@pytest.mark.parametrize("channel", CHANNELS)
async def test_by_product_takes_a_bare_number_and_more_lines(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q51: the picked product heads CP-095, and quantities stay in the purchase unit."""
    (alfa,), (soda, box) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A", "Caja B"])
    await _price(db_pool, soda, alfa, date(2027, 1, 14))
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE catalog_products SET factor = 12 WHERE id = %s", (soda,))
    chat = purchases_chat(db_pool, tmp_path, channel)
    await chat.send("/compras")
    asked = await chat.press("com_byproduct")
    assert asked[-1].rule_id == "CP-094"

    lines = await chat.send("Gaseosa A")
    assert lines[-1].rule_id == "CP-095"
    assert "Gaseosa A" in lines[-1].text

    chosen = await chat.send("10\n3 Caja B")

    assert chosen[-1].rule_id == "CP-002"
    focus = await _focus(db_pool, await chat.ready())
    assert _bought(focus) == [(soda, "10"), (box, "3")]
    assert focus["number"] == ""


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_doubtful_line_asks_which_product(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q51: several candidates are offered, and the picked one takes the quantity."""
    _, (_, lime) = await _seed(db_pool, [], ["Gaseosa Cola", "Gaseosa Lima"])
    chat = purchases_chat(db_pool, tmp_path, channel)
    await chat.send("/compras")
    await chat.press("com_byproduct")

    found = await chat.send("Gaseosa")
    assert sorted(_titles(found)) == ["Gaseosa Cola", "Gaseosa Lima", "Volver"]
    await chat.press(_press(found, "Gaseosa Cola"))

    which = await chat.send("4 Gaseosa")
    assert which[-1].rule_id == "CP-100"
    sellers = await chat.press(_press(which, "Gaseosa Lima"))

    assert sellers[-1].rule_id == "CP-003"
    assert _bought(await _focus(db_pool, await chat.ready())) == [(lime, "4")]


async def test_an_unread_or_unknown_line_is_typed_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q51: nothing goes on while a line is unread or not in the catalog."""
    _, (soda,) = await _seed(db_pool, [], ["Gaseosa A"])
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    await chat.send("/compras")
    await chat.press("com_byproduct")
    await chat.send("Gaseosa A")

    replies = await chat.send("2 Gaseosa A\nsin cantidad\n5 Zzzz")

    assert [r.rule_id for r in replies] == ["CP-021", "CP-023"]
    assert (await _focus(db_pool, await chat.ready()))["step"] == "newlines"
    again = await chat.send("2 Gaseosa A")
    assert again[-1].rule_id == "CP-003"
    assert _bought(await _focus(db_pool, await chat.ready())) == [(soda, "2")]


async def test_too_many_lines_are_refused(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q51: a request takes as many lines as a typed record does."""
    await _seed(db_pool, [], ["Gaseosa A"])
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    await chat.send("/compras")
    await chat.press("com_byproduct")
    await chat.send("Gaseosa A")

    replies = await chat.send("\n".join(["1 Gaseosa A"] * 31))

    assert replies[-1].rule_id == "CP-164"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_by_category_picks_the_supplier_first(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q51: CP-096, CP-097, then the lines, which the supplier takes whole."""
    (alfa,), (soda, box) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A", "Caja B"])
    await _price(db_pool, soda, alfa, date(2027, 1, 14))
    chat = purchases_chat(db_pool, tmp_path, channel)
    await chat.send("/compras")

    categories = await chat.press("com_bycategory")
    assert categories[-1].rule_id == "CP-096"
    suppliers = await chat.press(_press(categories, "Bebidas"))
    assert suppliers[-1].rule_id == "CP-097"
    assert _titles(suppliers) == ["Bebidas Alfa", "Volver"]
    lines = await chat.press(_press(suppliers, "Bebidas Alfa"))
    assert lines[-1].rule_id == "CP-095"

    place = await chat.send("6 Gaseosa A\n2 Caja B")

    assert place[-1].rule_id == "CP-006"
    focus = await _focus(db_pool, await chat.ready())
    assert focus["suppliers"] == [alfa]
    assert _bought(focus) == [(soda, "6"), (box, "2")]


async def test_a_category_nobody_prices_asks_the_lines(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q51: with no supplier to list, the lines come first."""
    await _seed(db_pool, [], ["Gaseosa A"])
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    await chat.send("/compras")
    categories = await chat.press("com_bycategory")

    replies = await chat.press(_press(categories, "Bebidas"))

    assert replies[-1].rule_id == "CP-095"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_past_request_is_copied(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q51: its asked lines and its supplier, with no sale of its own."""
    (alfa,), (soda,) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"])
    chat = purchases_chat(db_pool, tmp_path, channel)
    await _past(db_pool, await chat.ready(), alfa, soda, "COT-2027-007")
    await chat.send("/compras")

    past = await chat.press("com_previous")
    assert past[-1].rule_id == "CP-098"
    place = await chat.press(_press(past, "COT-2027-007"))

    assert place[-1].rule_id == "CP-006"
    focus = await _focus(db_pool, await chat.ready())
    assert (focus["number"], focus["suppliers"]) == ("", [alfa])
    assert [(p, Decimal(q)) for p, q in _bought(focus)] == [(soda, Decimal(7))]


async def test_only_own_or_covered_requests_are_offered(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q77: another person's request is neither listed nor copied by a forged press."""
    (alfa,), (soda,) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"])
    chat = purchases_chat(db_pool, tmp_path, "telegram", sender="daniel")
    await chat.ready()
    await _past(db_pool, "otra", alfa, soda, "COT-2027-007")
    async with db_pool.connection() as conn:
        row = await (await conn.execute("SELECT id FROM purchases_requests")).fetchone()
    assert row is not None
    await chat.send("/compras")

    listed = await chat.press("com_previous")
    forged = await chat.press(f"com_newcopy_{row[0]}")

    assert listed[-1].rule_id == "CP-165"
    assert forged[-1].rule_id == "CP-165"


async def _more_categories(pool: Pool, names: Sequence[str]) -> None:
    async with pool.connection() as conn:
        query = "SELECT id FROM catalog_groups WHERE name = %s"
        row = await (await conn.execute(query, (SEEDED_GROUPS[0],))).fetchone()
        assert row is not None
        for name in names:
            await parties.add_category(conn, row[0], name, actor="ana", now=NOW)


async def test_a_long_history_is_paged(db_pool: Pool, tmp_path: Path) -> None:
    """R-K45, R-Q19: ten rows at most, "Más" counted; page 2 has "Volver" to the first."""
    (alfa,), (soda,) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"])
    chat = purchases_chat(db_pool, tmp_path, "whatsapp")
    person = await chat.ready()
    for n in range(1, 13):
        await _past(db_pool, person, alfa, soda, f"COT-2027-{n:03d}")
    await chat.send("/compras")

    first = await chat.press("com_previous")
    assert len(first[-1].buttons) == 10
    second = await chat.press(_press(first, "Más"))
    assert len(second[-1].buttons) <= 10
    assert _titles(second) == [
        "COT-2027-004",
        "COT-2027-003",
        "COT-2027-002",
        "COT-2027-001",
        "Volver",
    ]
    back = await chat.press(_press(second, "Volver"))
    assert [b.id for b in back[-1].buttons] == [b.id for b in first[-1].buttons]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_by_category_pages_with_volver_to_the_first_page(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K45: CP-096 page 2 has "Volver" to page 1, and no page has over 10 rows."""
    await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"])
    await _more_categories(db_pool, [f"Categoria {n:02d}" for n in range(1, 12)])
    chat = purchases_chat(db_pool, tmp_path, channel)
    await chat.send("/compras")

    first = await chat.press("com_bycategory")
    assert first[-1].rule_id == "CP-096"
    assert len(first[-1].buttons) == 10
    assert "Más" in _titles(first)
    assert _titles(first)[-1] == "Volver"
    later = await chat.press(_press(first, "Más"))
    assert len(later[-1].buttons) <= 10
    assert _titles(later)[-1] == "Volver"
    back = await chat.press(_press(later, "Volver"))
    assert [b.id for b in back[-1].buttons] == [b.id for b in first[-1].buttons]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_category_suppliers_page_with_volver_to_the_first_page(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K45: CP-097 page 2 has "Volver" to page 1, and no page has over 10 rows."""
    names = [f"Proveedor {letter}" for letter in "ABCDEFGHIJKL"]
    suppliers, (soda,) = await _seed(db_pool, names, ["Gaseosa A"])
    for day, supplier in enumerate(suppliers, 1):
        await _price(db_pool, soda, supplier, date(2027, 1, day))
    chat = purchases_chat(db_pool, tmp_path, channel)
    await chat.send("/compras")
    categories = await chat.press("com_bycategory")

    first = await chat.press(_press(categories, "Bebidas"))
    assert first[-1].rule_id == "CP-097"
    assert len(first[-1].buttons) == 10
    assert "Más" in _titles(first)
    assert _titles(first)[-1] == "Volver"
    later = await chat.press(_press(first, "Más"))
    assert len(later[-1].buttons) <= 10
    assert _titles(later)[-1] == "Volver"
    back = await chat.press(_press(later, "Volver"))
    assert [b.id for b in back[-1].buttons] == [b.id for b in first[-1].buttons]
