"""Choosing whom to ask for what a sale needs, on both channels (R-Q52 to R-Q54, E-D284)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from itertools import count
from pathlib import Path
from typing import Any

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    SENDER,
    CatalogChat,
    Channel,
    Replies,
    Sent,
    clean_catalog_chat,
)
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    clean_purchases,
    purchases_chat,
    revoke,
)
from integration.test_catalog_api import NOW, SEEDED_GROUPS, _product, _supplier
from invoicebot.channels.base import InboundMessage, OutboundMessage
from invoicebot.kernel import store
from invoicebot.kernel.amounts import plain
from invoicebot.kernel.context import context_for
from invoicebot.kernel.store import db_now
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.catalog import parties
from invoicebot.modules.purchases import api, records
from invoicebot.modules.purchases.audit import By
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

SALE = "COT-2027-007"
_message_ids = count(1)


def _ruc(number: int) -> str:
    """An invented RUC with a right check digit."""
    body = f"20{number:08d}"
    total = sum(int(d) * w for d, w in zip(body, (5, 4, 3, 2, 7, 6, 5, 4, 3, 2), strict=True))
    return f"{body}{(11 - total % 11) % 10}"


async def _seed(
    pool: Pool, suppliers: Sequence[str], products: Sequence[str], *, sites: bool = True
) -> tuple[list[int], list[int]]:
    """Add the suppliers and products, with no prices; ``sites`` gives each supplier one place."""
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT id FROM catalog_groups WHERE name = %s", (SEEDED_GROUPS[0],))
        row = await cur.fetchone()
        assert row is not None
        category = (await parties.add_category(conn, row[0], "Bebidas", actor="ana", now=NOW)).id
        made = [await _supplier(conn, category, _ruc(i), name) for i, name in enumerate(suppliers, 1)]
        goods = [await _product(conn, category, name) for name in products]
        for party in made if sites else ():
            site = parties.NewBranch("Sede", None, (), None)
            await parties.add_branch(conn, party, site, actor="ana", now=NOW)
    return made, goods


async def _price(pool: Pool, product: int, supplier: int, day: date) -> None:
    request = catalog_api.PriceRequest(product, supplier, Decimal("2.50"), "PEN", day, "typed", None)
    async with pool.connection() as conn:
        await catalog_api.add_price(conn, {"compras"}, request, actor="ana", now=NOW)


async def _ask(
    pool: Pool, chat: CatalogChat, wanted: Sequence[tuple[int | None, Decimal]], role: str = "owner"
) -> tuple[bool, Replies]:
    """Call ``start_request`` the way a ``sales`` button will, and return what was sent."""
    person = await chat.ready()
    door = chat._intake.front_door  # type: ignore[union-attr]  # ready() built it
    assert door is not None
    async with pool.connection() as conn:
        row = await (await conn.execute("SELECT coalesce(max(id), 0) FROM outbox")).fetchone()
        assert row is not None
        message = InboundMessage(
            channel=chat._channel,
            external_id=f"ask-{next(_message_ids)}",
            profile_id=person,
            sender_role=role,
            text="pedir",
            received_at=await db_now(conn),
        )
        async with conn.transaction():
            sales = door.registry.by_name("sales")
            ctx = await context_for(conn, message, sales, None, door.texts, door.services)
            started = await api.start_request(ctx, SALE, None, wanted)
        sent = await (
            await conn.execute("SELECT payload_json FROM outbox WHERE id > %s ORDER BY id", (row[0],))
        ).fetchall()
    queued = [OutboundMessage.model_validate(r[0]) for r in sent]
    return started, Replies(Sent(m.text, tuple(m.buttons), m.rule_id) for m in queued)


def _titles(replies: Replies) -> list[str]:
    return [b.title for b in replies[-1].buttons]


def _press(replies: Replies, title: str) -> str:
    return next(b.id for b in replies[-1].buttons if b.title == title)


async def _focus(pool: Pool, person: str) -> dict[str, Any]:
    async with pool.connection() as conn:
        focus = await store.get_focus(conn, person)
    assert focus is not None
    return {"module": focus.module, "step": focus.step, **focus.state}


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_usual_supplier_is_offered_and_takes_what_it_sells(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q52, R-Q53: the newest price names it; quantities are times the factor."""
    (alfa, beta), (soda, box) = await _seed(db_pool, ["Bebidas Alfa", "Cajas Beta"], ["Gaseosa A", "Caja B"])
    await _price(db_pool, soda, alfa, date(2027, 1, 14))
    await _price(db_pool, box, beta, date(2027, 2, 1))
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE catalog_products SET factor = 12 WHERE id = %s", (soda,))
    chat = purchases_chat(db_pool, tmp_path, channel)

    started, replies = await _ask(db_pool, chat, [(soda, Decimal(10)), (box, Decimal(3)), (None, Decimal(1))])

    assert started
    assert replies[-1].rule_id == "CP-002"
    assert f"Compras · {SALE}" in replies[-1].text
    assert "120 × Gaseosa A" in replies[-1].text
    assert "Caja B" not in replies[-1].text
    assert "Bebidas Alfa (última compra 01/2027)" in replies[-1].text
    assert _titles(replies) == ["Bebidas Alfa", "Añadir otro", "Otro proveedor", "Volver"]

    chosen = await chat.press(_press(replies, "Bebidas Alfa"))

    assert chosen[-1].rule_id == "CP-006"
    focus = await _focus(db_pool, await chat.ready())
    assert (focus["module"], focus["step"], focus["suppliers"]) == ("purchases", "place", [alfa])
    assert [(line["product_id"], line["quantity"]) for line in focus["lines"]] == [(soda, "120")]


async def test_the_last_confirmed_purchase_beats_a_newer_price(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q53: who was bought from comes before who quoted last."""
    (alfa, beta), (soda,) = await _seed(db_pool, ["Bebidas Alfa", "Cajas Beta"], ["Gaseosa A"])
    await _price(db_pool, soda, alfa, date(2027, 1, 14))
    await _price(db_pool, soda, beta, date(2027, 2, 1))
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    by = By(await chat.ready(), NOW)
    line = records.Line(soda, soda, Decimal(1), "caja", Decimal(2))
    async with db_pool.connection() as conn:
        old = await records.create_request(conn, by, records.NewRequest(alfa, "PEN", (line,)), "COT-2027-001")
        await records.add_version(conn, by, old, records.Offer((line,), includes_igv=False), Decimal(18))
        await records.set_final(conn, by, old, 1)

    _, replies = await _ask(db_pool, chat, [(soda, Decimal(1))])

    assert _titles(replies)[0] == "Bebidas Alfa"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_another_supplier_can_be_added(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q54: each pick shows CP-004 with its price; "Listo" goes on with both."""
    (alfa, beta), (soda,) = await _seed(db_pool, ["Bebidas Alfa", "Cajas Beta"], ["Gaseosa A"])
    await _price(db_pool, soda, beta, date(2027, 1, 14))
    await _price(db_pool, soda, alfa, date(2027, 2, 1))
    chat = purchases_chat(db_pool, tmp_path, channel)
    _, replies = await _ask(db_pool, chat, [(soda, Decimal(5))])

    others = await chat.press(_press(replies, "Añadir otro"))

    assert others[-1].rule_id == "CP-004"
    assert "Bebidas Alfa ya está" in others[-1].text
    assert _titles(others) == ["Cajas Beta", "Otro proveedor", "Volver"]
    assert others[-1].buttons[0].description == "S/ 2.50 · 01/2027"

    both = await chat.press(_press(others, "Cajas Beta"))
    done = await chat.press(_press(both, "Listo"))

    assert done[-1].rule_id == "CP-006"
    assert (await _focus(db_pool, await chat.ready()))["suppliers"] == [alfa, beta]


async def test_volver_forgets_the_choice(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q54: back on CP-002 nobody is chosen."""
    (alfa,), (soda,) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"])
    await _price(db_pool, soda, alfa, date(2027, 1, 14))
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    _, replies = await _ask(db_pool, chat, [(soda, Decimal(5))])
    others = await chat.press(_press(replies, "Añadir otro"))

    back = await chat.press(_press(others, "Volver"))

    assert back[-1].rule_id == "CP-002"
    assert (await _focus(db_pool, await chat.ready()))["chosen"] == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_searched_supplier_that_sells_none_takes_every_line(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q53, E-D284: no usual supplier gives CP-003; the search finds anyone visible."""
    (_, gama), (soda, box) = await _seed(db_pool, ["Bebidas Alfa", "Deposito Gama"], ["Gaseosa A", "Caja B"])
    chat = purchases_chat(db_pool, tmp_path, channel)
    _, replies = await _ask(db_pool, chat, [(soda, Decimal(5)), (box, Decimal(2))])

    assert replies[-1].rule_id == "CP-003"
    assert _titles(replies) == ["Otro proveedor", "Volver"]

    asked = await chat.press(_press(replies, "Otro proveedor"))
    found = await chat.send("gama")
    done = await chat.press(_press(found, "Deposito Gama"))

    assert asked[-1].rule_id == "CP-005"
    assert done[-1].rule_id == "CP-006"
    focus = await _focus(db_pool, await chat.ready())
    assert focus["suppliers"] == [gama]
    assert [line["product_id"] for line in focus["lines"]] == [soda, box]


async def test_a_hidden_supplier_is_never_offered(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q53: neither as usual, in the list, in the search nor by an old button."""
    (alfa,), (soda,) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"])
    await _price(db_pool, soda, alfa, date(2027, 1, 14))
    async with db_pool.connection() as conn:
        await parties.hide_party(conn, alfa, True, actor="ana", now=NOW)
    chat = purchases_chat(db_pool, tmp_path, "telegram")

    _, replies = await _ask(db_pool, chat, [(soda, Decimal(5))])
    await chat.press("com_supother")
    searched = await chat.send("alfa")
    pressed = await chat.press(f"com_sup_{alfa}")

    assert replies[-1].rule_id == "CP-003"
    assert _titles(replies) == ["Otro proveedor", "Volver"]
    assert _titles(searched) == ["Volver"]
    assert pressed[-1].rule_id == "CP-003"


async def test_a_later_sellers_page_has_volver_to_the_first(db_pool: Pool, tmp_path: Path) -> None:
    """R-K45: CP-003 pages within ten rows; "Volver" goes back to the first page."""
    names = [f"Proveedor {letter}" for letter in "ABCDEFGHIJKL"]
    suppliers, (soda, box) = await _seed(db_pool, names, ["Gaseosa A", "Caja B"])
    for day, supplier in enumerate(suppliers, 1):
        # Only the second line has prices: the first decides the usual one, so there is none.
        await _price(db_pool, box, supplier, date(2027, 1, day))
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    _, first = await _ask(db_pool, chat, [(soda, Decimal(5)), (box, Decimal(2))])

    second = await chat.press(_press(first, "Más"))
    back = await chat.press(_press(second, "Volver"))

    assert first[-1].rule_id == "CP-003"
    assert _titles(first)[-3:] == ["Más", "Otro proveedor", "Volver"]
    assert _titles(second)[-2:] == ["Volver", "Otro proveedor"]
    assert _titles(back) == _titles(first)


async def test_a_later_supplier_search_page_has_volver_to_the_first(db_pool: Pool, tmp_path: Path) -> None:
    """R-K45: CP-005 pages within ten rows; a later page has "Volver" back to the first."""
    names = [f"Proveedor {n:02d}" for n in range(1, 21)]
    _, (soda,) = await _seed(db_pool, names, ["Gaseosa A"])
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    _, replies = await _ask(db_pool, chat, [(soda, Decimal(5))])
    asked = await chat.press(_press(replies, "Otro proveedor"))
    first = await chat.send("proveedor")

    assert asked[-1].rule_id == "CP-005"
    assert first[-1].rule_id == "CP-005"
    assert len(first[-1].buttons) <= 10
    assert _titles(first) == [f"Proveedor {n:02d}" for n in range(1, 9)] + ["Más", "Volver"]
    assert _titles(first)[-1] == "Volver"

    second = await chat.press(_press(first, "Más"))

    assert len(second[-1].buttons) <= 10
    assert _titles(second) == [f"Proveedor {n:02d}" for n in range(9, 17)] + ["Más", "Volver"]

    back = await chat.press(_press(second, "Volver"))

    assert [b.id for b in back[-1].buttons] == [b.id for b in first[-1].buttons]

    third = await chat.press(_press(second, "Más"))

    assert len(third[-1].buttons) <= 10
    assert _titles(third) == [f"Proveedor {n:02d}" for n in range(17, 21)] + ["Volver"]


async def test_more_than_nine_suppliers_are_paged(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q19: ten rows at most, the fixed ones counted first."""
    names = [f"Proveedor {letter}" for letter in "ABCDEFGHIJKL"]
    suppliers, (soda,) = await _seed(db_pool, names, ["Gaseosa A"])
    for day, supplier in enumerate(suppliers, 1):
        await _price(db_pool, soda, supplier, date(2027, 1, day))
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    _, replies = await _ask(db_pool, chat, [(soda, Decimal(5))])

    first = await chat.press(_press(replies, "Añadir otro"))
    second = await chat.press(_press(first, "Más"))

    assert len(first[-1].buttons) == 10
    assert _titles(first)[-3:] == ["Más", "Otro proveedor", "Volver"]
    assert len(_titles(first)) - 3 + len(_titles(second)) - 2 == 11


async def test_a_product_already_asked_is_left_out(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q52: nothing left to ask says so and starts nothing."""
    (alfa,), (soda,) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"])
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    by = By(await chat.ready(), NOW)
    line = records.Line(soda, soda, Decimal(5), "caja")
    async with db_pool.connection() as conn:
        await records.create_request(conn, by, records.NewRequest(alfa, "PEN", (line,)), SALE)

    started, replies = await _ask(db_pool, chat, [(soda, Decimal(5))])

    assert started
    assert replies[-1].rule_id == "CP-099"


async def test_a_person_without_compras_is_refused(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q77: the door checks the right itself."""
    _, (soda,) = await _seed(db_pool, [], ["Gaseosa A"])
    chat = purchases_chat(db_pool, tmp_path, "telegram", sender=SENDER)
    await revoke(db_pool, await chat.ready())

    started, replies = await _ask(db_pool, chat, [(soda, Decimal(5))], role="sender")

    assert not started
    assert list(replies) == []


async def test_a_sale_quantity_too_big_for_the_request_is_capped(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q52: the factor can take a quantity past its column; the person sees the capped number."""
    (alfa,), (soda,) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"])
    await _price(db_pool, soda, alfa, date(2027, 1, 14))
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE catalog_products SET factor = 12 WHERE id = %s", (soda,))
    chat = purchases_chat(db_pool, tmp_path, "telegram")

    _, replies = await _ask(db_pool, chat, [(soda, records.QUANTITY_MAX)])

    assert plain(records.QUANTITY_MAX) in replies[-1].text


async def test_a_flagged_supplier_is_marked_when_offered(db_pool: Pool, tmp_path: Path) -> None:
    """R-C7: the supplier a request offers carries the mark."""
    (alfa,), (soda,) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"])
    await _price(db_pool, soda, alfa, date(2027, 1, 14))
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE catalog_parties SET sunat_estado = 'ACTIVO', sunat_condicion = 'NO HABIDO' WHERE id = %s",
            (alfa,),
        )
    chat = purchases_chat(db_pool, tmp_path, "telegram")

    _, replies = await _ask(db_pool, chat, [(soda, Decimal(10))])

    assert _titles(replies)[0] == "⚠ Bebidas Alfa"
