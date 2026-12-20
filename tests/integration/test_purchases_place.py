"""Place, date and the saved draft, on both channels (R-Q55, R-Q56, E-D146, E-D286)."""

from __future__ import annotations

import asyncio
from datetime import date
from decimal import Decimal
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from psycopg import AsyncConnection

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.expenses_fakes import FakeFolders
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    FACTORIES,
    clean_purchases,
    purchases_chat,
)
from integration.sales_chat import OPERATIONS, sales_deps
from integration.sales_pay_chat import add_quote
from integration.test_catalog_api import NOW
from integration.test_purchases_supplier import SALE, _ask, _press, _price, _seed, _titles
from invoicebot.modules.catalog import parties
from invoicebot.modules.purchases import module, records
from invoicebot.modules.purchases.audit import By
from invoicebot.modules.sales import api as sales_api
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _branch(pool: Pool, party: int, name: str, services: tuple[str, ...] = ()) -> None:
    branch = parties.NewBranch(name, "Av. Ejemplo 123", services, "0002")
    async with pool.connection() as conn:
        await parties.add_branch(conn, party, branch, actor="ana", now=NOW)


async def _requests(pool: Pool) -> list[tuple[Any, ...]]:
    query = (
        "SELECT number, supplier_id, state, place_branch_id IS NOT NULL, deliver_on, folder_id "
        "FROM purchases_requests ORDER BY id"
    )
    async with pool.connection() as conn:
        return await (await conn.execute(query)).fetchall()


async def _to_place(chat: CatalogChat, product: str) -> Replies:
    """ "Por producto" up to the supplier's choice, taking the usual one."""
    await chat.send("/compras")
    await chat.press("com_byproduct")
    await chat.send(product)
    offered = await chat.send("5")
    return await chat.press(offered[-1].buttons[0].id)


async def _one_supplier(pool: Pool) -> tuple[int, int]:
    (alfa,), (soda,) = await _seed(pool, ["Bebidas Alfa"], ["Gaseosa A"], sites=False)
    await _price(pool, soda, alfa, date(2027, 1, 14))
    return alfa, soda


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_place_and_date_save_a_draft(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q55: CP-006, CP-007, then a numbered "Borrador" with its own folder."""
    alfa, _ = await _one_supplier(db_pool)
    for name in ("Sede Uno", "Sede Dos", "Sede Tres"):
        await _branch(db_pool, alfa, name)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE catalog_parties SET quote_email = 'ventas@example.com'")
    folders = FakeFolders(OPERATIONS)
    chat = purchases_chat(db_pool, tmp_path, channel, deps=sales_deps(folders))

    places = await _to_place(chat, "Gaseosa A")
    assert places[-1].rule_id == "CP-006"
    assert _titles(places) == ["Sede Uno", "Sede Dos", "Otra sede", "Volver"]
    every = await chat.press(_press(places, "Otra sede"))
    assert _titles(every) == ["Sede Uno", "Sede Dos", "Sede Tres", "Volver"]
    asked = await chat.press(_press(every, "Sede Tres"))
    assert asked[-1].rule_id == "CP-007"
    assert "Sede Tres (anexo 0002)" in asked[-1].text

    wrong = await chat.send("31/02")
    assert wrong[-1].rule_id == "CP-008"
    saved = await chat.send("14/01")

    assert saved[-1].rule_id == "CP-009"
    assert "5 × Gaseosa A. Entrega 14/01." in saved[-1].text
    assert _titles(saved) == ["Enviar", "Ver correo", "Volver"]
    [(number, supplier, state, placed, _, folder_id)] = await _requests(db_pool)
    assert (supplier, state, placed) == (alfa, "draft", True)
    assert number.startswith("COT-")
    made = await folders.child(OPERATIONS, f"{number}_Bebidas Alfa")
    assert made is not None
    assert folder_id == made.id

    # The last place used comes first the next time.
    again = await _to_place(chat, "Gaseosa A")
    assert _titles(again)[0] == "Sede Tres"


async def test_no_place_on_record_asks_the_date(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q55: the request has no place; with no quote e-mail, "Precio a mano" (R-Q56)."""
    await _one_supplier(db_pool)
    chat = purchases_chat(db_pool, tmp_path, "telegram")

    asked = await _to_place(chat, "Gaseosa A")
    assert asked[-1].rule_id == "CP-166"
    saved = await chat.send("14/01")

    assert saved[-1].rule_id == "CP-012"
    assert _titles(saved) == ["Escribir correo", "Precio a mano", "Volver"]
    [(_, _, _, placed, _, _)] = await _requests(db_pool)
    assert not placed


@pytest.mark.parametrize(("typed", "month", "day"), [("1/01", 1, 1), ("29/02", 2, 29)])
async def test_the_date_is_the_next_such_day(
    db_pool: Pool, tmp_path: Path, typed: str, month: int, day: int
) -> None:
    """R-Q55: a day already past is next year's, and 29/02 the next leap year's."""
    await _one_supplier(db_pool)
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    await _to_place(chat, "Gaseosa A")

    await chat.send(typed)

    [(_, _, _, _, deliver_on, _)] = await _requests(db_pool)
    async with db_pool.connection() as conn:
        row = await (await conn.execute("SELECT current_date - 1")).fetchone()
    assert row is not None
    assert (deliver_on.month, deliver_on.day) == (month, day)
    assert deliver_on >= row[0]


async def test_the_same_date_twice_saves_one_request(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q55: the step is left when the date is taken."""
    await _one_supplier(db_pool)
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    await _to_place(chat, "Gaseosa A")

    await chat.send("14/01")
    await chat.send("14/01")

    assert len(await _requests(db_pool)) == 1


async def test_without_drive_nothing_is_saved(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q22: no folder names, no number; the date can be typed again."""
    await _one_supplier(db_pool)
    folders = FakeFolders(OPERATIONS)
    chat = purchases_chat(db_pool, tmp_path, "telegram", deps=sales_deps(folders))
    await _to_place(chat, "Gaseosa A")
    folders.fail("children")

    down = await chat.send("14/01")
    assert down[-1].rule_id == "CP-167"
    assert await _requests(db_pool) == []

    folders.fail("ensure_folder")
    await chat.send("14/01")

    [(_, _, state, _, _, folder_id)] = await _requests(db_pool)
    assert (state, folder_id) == ("draft", None)


async def test_a_sale_with_drinks_and_boxes_takes_two_presses(db_pool: Pool, tmp_path: Path) -> None:
    """E-D146: each supplier's request carries the sale's number."""
    (alfa, beta), (soda, box) = await _seed(db_pool, ["Bebidas Alfa", "Cajas Beta"], ["Gaseosa A", "Caja B"])
    await _price(db_pool, soda, alfa, date(2027, 2, 1))
    await _price(db_pool, box, beta, date(2027, 1, 14))
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    wanted = [(soda, Decimal(10)), (box, Decimal(3))]

    for _ in range(2):
        _, offered = await _ask(db_pool, chat, wanted)
        places = await chat.press(offered[-1].buttons[0].id)
        await chat.press(_press(places, "Sede"))
        await chat.send("14/01")

    rows = await _requests(db_pool)
    assert [(row[0], row[1]) for row in rows] == [(SALE, alfa), (SALE, beta)]


async def test_all_places_page_with_volver_to_the_first_page(db_pool: Pool, tmp_path: Path) -> None:
    """R-K45, R-K46: CP-006 "Otra sede" page 1 ends in "Volver"; page 2 has its own to page 1."""
    alfa, _ = await _one_supplier(db_pool)
    for n in range(1, 13):
        await _branch(db_pool, alfa, f"Sede {n:02d}")
    chat = purchases_chat(db_pool, tmp_path, "telegram")

    offered = await _to_place(chat, "Gaseosa A")
    first = await chat.press(_press(offered, "Otra sede"))
    assert first[-1].rule_id == "CP-006"
    assert len(first[-1].buttons) == 10
    assert _titles(first)[-1] == "Volver"
    assert first[-1].buttons[-1].id.startswith("com_back_")
    later = await chat.press(_press(first, "Más"))
    assert len(later[-1].buttons) <= 10
    assert _titles(later)[-1] == "Volver"
    assert later[-1].buttons[-1].id == "com_plcall_0"
    back = await chat.press(_press(later, "Volver"))
    assert [b.id for b in back[-1].buttons] == [b.id for b in first[-1].buttons]


async def test_two_suppliers_with_no_sale_share_a_number(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q54, R-Q61: suppliers asked together can be compared; each has its own folder."""
    (alfa, beta), (soda,) = await _seed(db_pool, ["Bebidas Alfa", "Bebidas Beta"], ["Gaseosa A"])
    await _price(db_pool, soda, alfa, date(2027, 2, 1))
    await _price(db_pool, soda, beta, date(2027, 1, 14))
    chat = purchases_chat(db_pool, tmp_path, "telegram", deps=sales_deps(FakeFolders(OPERATIONS)))
    await chat.send("/compras")
    await chat.press("com_byproduct")
    await chat.send("Gaseosa A")
    offered = await chat.send("5")
    others = await chat.press(_press(offered, "Añadir otro"))
    chosen = await chat.press(_press(others, "Bebidas Beta"))
    places = await chat.press(_press(chosen, "Listo"))
    await chat.press(_press(places, "Sede"))

    await chat.send("14/01")

    first, second = await _requests(db_pool)
    assert first[0] == second[0]
    assert (first[1], second[1]) == (alfa, beta)
    assert first[5] != second[5]
    async with db_pool.connection() as conn:
        query = "SELECT bool_or(from_sale) FROM purchases_requests"
        assert await (await conn.execute(query)).fetchone() == (False,)


async def test_a_sales_request_never_gets_a_folder_of_its_own(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q58: the request's folder is the sale's, also while that one is not made yet."""
    _, soda = await _one_supplier(db_pool)
    folders = FakeFolders(OPERATIONS)
    chat = purchases_chat(db_pool, tmp_path, "telegram", deps=sales_deps(folders))
    _, offered = await _ask(db_pool, chat, [(soda, Decimal(10))])
    await chat.press(offered[-1].buttons[0].id)

    await chat.send("14/01")

    [(number, _, _, _, _, folder_id)] = await _requests(db_pool)
    assert (number, folder_id) == (SALE, None)
    assert await folders.child(OPERATIONS, f"{SALE}_Bebidas Alfa") is None


@pytest.mark.parametrize("hidden", [["Bebidas Beta"], ["Bebidas Alfa", "Bebidas Beta"]])
async def test_a_supplier_hidden_meanwhile_gets_no_request_and_is_named(
    db_pool: Pool, tmp_path: Path, hidden: list[str]
) -> None:
    """R-Q54: a save never asks a hidden supplier, and never says nothing."""
    names = ["Bebidas Alfa", "Bebidas Beta"]
    parties, (soda,) = await _seed(db_pool, names, ["Gaseosa A"])
    await _price(db_pool, soda, parties[0], date(2027, 2, 1))
    await _price(db_pool, soda, parties[1], date(2027, 1, 14))
    chat = purchases_chat(db_pool, tmp_path, "telegram", deps=sales_deps(FakeFolders(OPERATIONS)))
    await chat.send("/compras")
    await chat.press("com_byproduct")
    await chat.send("Gaseosa A")
    offered = await chat.send("5")
    others = await chat.press(_press(offered, "Añadir otro"))
    chosen = await chat.press(_press(others, "Bebidas Beta"))
    places = await chat.press(_press(chosen, "Listo"))
    await chat.press(_press(places, "Sede"))
    async with db_pool.connection() as conn:
        for name in hidden:
            party = parties[names.index(name)]
            await conn.execute("UPDATE catalog_parties SET hidden_at = now() WHERE id = %s", (party,))

    answered = await chat.send("14/01")

    refused = [sent.text for sent in answered if sent.rule_id == "CP-183"]
    assert [text.split(" ya no")[0].split("\n")[-1] for text in refused] == hidden
    assert len(await _requests(db_pool)) == len(names) - len(hidden)


async def test_a_supplier_that_can_no_longer_be_read_is_still_said(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q54: with no name to show, the reply still says one supplier was not asked."""
    alfa, _ = await _one_supplier(db_pool)
    chat = purchases_chat(db_pool, tmp_path, "telegram", deps=sales_deps(FakeFolders(OPERATIONS)))
    await _to_place(chat, "Gaseosa A")
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE catalog_parties SET kind = 'customer' WHERE id = %s", (alfa,))

    answered = await chat.send("14/01")

    assert "Un proveedor ya no está disponible" in answered[-1].text
    assert await _requests(db_pool) == []


async def _waits_on_a_lock(pool: Pool, statement: str) -> None:
    """Return once a statement like ``statement`` is blocked on a row of this database."""
    query = (
        "SELECT 1 FROM pg_stat_activity WHERE wait_event_type = 'Lock' "
        "AND datname = current_database() AND query LIKE %s"
    )
    async with asyncio.timeout(10):
        while True:
            async with pool.connection() as conn:
                if await (await conn.execute(query, (statement,))).fetchone():
                    return
            await asyncio.sleep(0.02)


@pytest.mark.parametrize("meanwhile", [False, True], ids=["before the date", "while saving"])
async def test_a_sale_cancelled_meanwhile_gets_no_request(
    db_pool: Pool, tmp_path: Path, meanwhile: bool
) -> None:
    """R-Q52, E-D354: nothing is created and the person is told, also while the cancel commits."""
    _, soda = await _one_supplier(db_pool)
    await add_quote(db_pool, SALE)
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    _, offered = await _ask(db_pool, chat, [(soda, Decimal(10))])
    await chat.press(offered[-1].buttons[0].id)

    async with db_pool.connection() as conn:
        await conn.execute("UPDATE sales_quotes SET state = 'cancelled' WHERE number = %s", (SALE,))
        if not meanwhile:
            await conn.commit()
        saving = asyncio.create_task(chat.send("14/01"))
        if meanwhile:
            await _waits_on_a_lock(db_pool, "SELECT state FROM sales_quotes%")
            await conn.commit()
    answered = await saving

    assert answered[-1].rule_id == "CP-187"
    assert SALE in answered[-1].text
    assert await _requests(db_pool) == []


async def test_a_cancel_begun_while_saving_waits_and_offers_the_new_request(
    db_pool: Pool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-Q47, E-D354: the sale is held until the requests exist, so VE-085 lists them."""
    asked, go_on = asyncio.Event(), asyncio.Event()

    async def held(conn: AsyncConnection[Any], number: str) -> bool:
        cancelled = await sales_api.is_cancelled(conn, number)
        asked.set()
        await go_on.wait()
        return cancelled

    monkeypatch.setitem(FACTORIES, "purchases", partial(module.build, sale_cancelled=held))
    _, soda = await _one_supplier(db_pool)
    quote = await add_quote(db_pool, SALE)
    buyer = purchases_chat(db_pool, tmp_path, "telegram", sender="daniel")
    seller = purchases_chat(db_pool, tmp_path, "telegram")
    await seller.ready()
    _, offered = await _ask(db_pool, buyer, [(soda, Decimal(10))])
    await buyer.press(offered[-1].buttons[0].id)
    question = await seller.press(f"ven_cancel_{quote}")

    saving = asyncio.create_task(buyer.send("14/01"))
    try:
        async with asyncio.timeout(10):
            await asked.wait()
        cancelling = asyncio.create_task(seller.press(_press(question, "Solo anular")))
        await _waits_on_a_lock(db_pool, "%FROM sales_quotes WHERE id%FOR UPDATE%")
    finally:
        go_on.set()  # a failure above must not leave the save holding the sale
    await saving
    done = await cancelling

    async with db_pool.connection() as conn:
        [(request,)] = await (await conn.execute("SELECT id FROM purchases_requests")).fetchall()
    [offer] = [sent for sent in done if sent.rule_id == "VE-085"]
    assert f"com_cancel_{request}" in [row.id for row in offer.buttons]


async def test_goods_asked_meanwhile_are_not_asked_twice(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q52: what another request took between the choice and the date is left out."""
    alfa, soda = await _one_supplier(db_pool)
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    _, offered = await _ask(db_pool, chat, [(soda, Decimal(10))])
    await chat.press(offered[-1].buttons[0].id)
    line = records.Line(soda, soda, Decimal(10), "UND")
    async with db_pool.connection() as conn:
        new = records.NewRequest(alfa, "PEN", (line,))
        await records.create_request(conn, By("otra", NOW), new, SALE)

    answered = await chat.send("14/01")

    assert answered[-1].rule_id == "CP-099"
    assert len(await _requests(db_pool)) == 1
