""" "Mis compras" and the card, on both channels (R-Q74, R-Q77, E-D287)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    Channel,
    clean_catalog_chat,
)
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    Paying,
    clean_purchases,
    purchases_chat,
)
from integration.test_catalog_api import NOW
from integration.test_purchases_supplier import _press, _seed, _titles
from invoicebot.modules.purchases import records
from invoicebot.modules.purchases.audit import By
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _request(
    pool: Pool, creator: str, supplier: int, product: int, number: str, stage: str = "draft"
) -> int:
    """A request left a draft, "priced" with typed prices, or "ordered"."""
    line = records.Line(product, product, Decimal(10), "caja", Decimal(2))
    by = By(creator, NOW)
    async with pool.connection() as conn:
        new = records.NewRequest(supplier, "PEN", (line,))
        request = await records.create_request(conn, by, new, number)
        if stage != "draft":
            offer = records.Offer((line,), includes_igv=False)
            await records.add_version(conn, by, request, offer, Decimal(18))
        if stage == "ordered":
            await records.set_final(conn, by, request, 1)
    return request.id


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_card_of_each_state(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q74: what is known of the request, and the rows that fit it."""
    (alfa,), (soda,) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"])
    chat = Paying(db_pool, tmp_path).chat(channel)
    me = await chat.ready()
    draft = await _request(db_pool, me, alfa, soda, "COT-2027-001")
    priced = await _request(db_pool, me, alfa, soda, "COT-2027-002", "priced")
    ordered = await _request(db_pool, me, alfa, soda, "COT-2027-003", "ordered")

    card = await chat.press(f"com_card_{draft}")
    assert card[-1].rule_id == "CP-168"
    assert "10 × Gaseosa A" in card[-1].text
    assert "Borrador · venta COT-2027-001" in card[-1].text
    assert _titles(card) == ["Enviar", "Escribir precios", "Anular", "Volver"]

    card = await chat.press(f"com_card_{priced}")
    assert card[-1].rule_id == "CP-169"
    assert "sin referencia · S/ 20.00 sin IGV" in card[-1].text
    assert _titles(card) == ["Enviar", "Escribir precios", "Confirmar pedido", "Anular", "Volver"]
    offered = await chat.press(_press(card, "Confirmar pedido"))
    assert offered[-1].rule_id == "CP-033"
    assert _titles(offered) == ["Solo pagar", "Volver"]

    card = await chat.press(f"com_card_{ordered}")
    assert card[-1].rule_id == "CP-093"
    assert "Pagado S/ 0.00 · faltan S/ 23.60" in card[-1].text
    assert _titles(card) == ["Escribir precios", "Pagar", "Anular", "Volver"]
    asked = await chat.press(_press(card, "Pagar"))
    assert asked[-1].rule_id == "CP-049"


async def test_paying_needs_gastos(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q77: a buyer without ``gastos`` sees no "Pagar"."""
    (alfa,), (soda,) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"])
    chat = Paying(db_pool, tmp_path).chat(sender="daniel")
    ordered = await _request(db_pool, await chat.ready(), alfa, soda, "COT-2027-001", "ordered")

    card = await chat.press(f"com_card_{ordered}")

    assert _titles(card) == ["Escribir precios", "Anular", "Volver"]


async def test_another_persons_request_is_refused(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q77: neither listed nor opened by its button id."""
    (alfa,), (soda,) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"])
    chat = purchases_chat(db_pool, tmp_path, "telegram", sender="daniel")
    await chat.ready()
    other = await _request(db_pool, "otra", alfa, soda, "COT-2027-001")

    listed = await chat.press("com_list")
    opened = await chat.press(f"com_card_{other}")

    assert listed[-1].rule_id == "CP-089"
    assert _titles(listed) == ["Volver"]
    assert opened[-1].rule_id == "CP-001"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_list_is_newest_first_and_paged(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-K45, R-K46, R-Q74, R-Q19: ten rows at most with "Más"; page 2 has "Volver" to the first."""
    (alfa,), (soda,) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"])
    chat = purchases_chat(db_pool, tmp_path, channel)
    me = await chat.ready()
    for n in range(1, 12):
        await _request(db_pool, me, alfa, soda, f"COT-2027-{n:03d}")

    first = await chat.press("com_list")
    assert first[-1].rule_id == "CP-090"
    assert _titles(first)[0] == "COT-2027-011"
    assert first[-1].buttons[0].description == "Bebidas Alfa · Borrador"
    assert len(first[-1].buttons) == 10
    assert all(len(title) <= 20 for title in _titles(first))
    assert _titles(first)[-1] == "Volver"
    assert first[-1].buttons[-1].id == "com_home"
    second = await chat.press(_press(first, "Más"))
    assert len(second[-1].buttons) <= 10
    assert _titles(second) == ["COT-2027-003", "COT-2027-002", "COT-2027-001", "Volver"]
    back = await chat.press(_press(second, "Volver"))
    assert [b.id for b in back[-1].buttons] == [b.id for b in first[-1].buttons]
