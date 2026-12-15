"""R-W7, R-W8: a container's costs, and adding and taking off a gasto."""

from pathlib import Path

import pytest

from integration import results_db
from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.results_chat import Pool, _no_results, chat_for, rs001  # noqa: F401  autouse

pytestmark = pytest.mark.asyncio(loop_scope="session")


def _button(replies: Replies, title: str) -> str:
    return next(b.id for reply in replies for b in reply.buttons if b.title == title)


async def _costs(chat: CatalogChat) -> Replies:
    card = await chat.send("/resultados")
    return await chat.press(_button(card, "Ver costos"))


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_costs_list_goods_and_gastos(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-W7: RS-004 with dollar gastos also in soles and the missing invoice named."""
    await rs001(db_pool)

    [text] = (await _costs(chat_for(db_pool, tmp_path, channel))).texts_with("RS-004")

    assert "Bebidas Ejemplo · factura F001-120 · S/ 44,000.00 + IGV S/ 7,920.00" in text
    assert "G-2026-12-09 · Proveedor 9 · Transporte · USD 350.00 = S/ 1,190.00" in text
    assert "S/ 590.00 · sin factura" in text


@pytest.mark.parametrize("channel", CHANNELS)
async def test_adding_and_taking_off_change_the_result(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-W7, R-W8: the supplier's gasto is never offered; a press twice changes nothing."""
    await rs001(db_pool)
    async with db_pool.connection() as conn:
        await results_db.gasto(conn, 2, "236", paid=results_db.Paid(category="Fumigación"))
        goods = await results_db.gasto(conn, 3, "100")
        await conn.execute("UPDATE purchases_requests SET expense_id = %s", (goods,))
    chat = chat_for(db_pool, tmp_path, channel)

    offered = await chat.press(_button(await _costs(chat), "Añadir gasto"))
    [listed] = offered.texts_with("RS-005")
    assert "G-2026-12-02" in listed
    assert "G-2026-12-03" not in listed

    link = _button(offered, "1")
    added = await chat.press(link)
    assert "G-2026-12-02" in added.texts_with("RS-004")[0]
    card = await chat.press(_button(added, "Volver"))
    assert "= Resultado: S/ 5,164.00" in card.texts_with("RS-001")[0]

    again = await chat.press(link)
    assert again.texts_with("RS-018")

    dropping = await chat.press(_button(added, "Quitar gasto"))
    unlink = next(b.id for r in dropping for b in r.buttons if b.title == "4")
    removed = await chat.press(unlink)
    assert "G-2026-12-02" not in removed.texts_with("RS-004")[0]
    assert (await chat.press(unlink)).texts_with("RS-018")
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT action FROM k_audit WHERE action LIKE 'container%%' ORDER BY id")
        assert [row[0] for row in await cur.fetchall()] == ["container_linked", "container_unlinked"]


async def test_the_lists_page_and_say_when_empty(db_pool: Pool, tmp_path: Path) -> None:
    """R-W7: six at a time with "Más"; nothing to add or take off is said."""
    async with db_pool.connection() as conn:
        await results_db.sale(conn, "RK-2026-014", "100")
    chat = chat_for(db_pool, tmp_path, CHANNELS[0])
    costs = await _costs(chat)
    assert (await chat.press(_button(costs, "Quitar gasto"))).texts_with("RS-015")
    assert (await chat.press(_button(costs, "Añadir gasto"))).texts_with("RS-014")

    async with db_pool.connection() as conn:
        for nn in range(1, 9):
            await results_db.gasto(conn, nn, "10")
    first = await chat.press(_button(costs, "Añadir gasto"))
    second = await chat.press(_button(first, "Más"))

    assert "G-2026-12-08" in first.texts_with("RS-005")[0]
    assert "G-2026-12-01" in second.texts_with("RS-005")[0]
    assert "G-2026-12-08" not in second.texts_with("RS-005")[0]


async def test_a_gasto_of_a_cancelled_sale_moves_to_another_container(db_pool: Pool, tmp_path: Path) -> None:
    """R-W7: it is offered, linking moves it and the audit keeps both containers."""
    await rs001(db_pool)
    async with db_pool.connection() as conn:
        gone = await results_db.sale(conn, "COT-2026-099", "100")
        await results_db.gasto(conn, 2, "236", box=(gone, "COT-2026-099"))
        await conn.execute("UPDATE sales_quotes SET state = 'cancelled' WHERE id = %s", (gone,))
    chat = chat_for(db_pool, tmp_path, "telegram")

    offered = await chat.press(_button(await _costs(chat), "Añadir gasto"))
    assert "G-2026-12-02" in offered.texts_with("RS-005")[0]
    added = await chat.press(_button(offered, "1"))

    assert "G-2026-12-02" in added.texts_with("RS-004")[0]
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT action FROM k_audit WHERE subject = 'expense:G-2026-12-02' ORDER BY id"
        )
        assert [row[0] for row in await cur.fetchall()] == ["container_unlinked", "container_linked"]


async def test_a_gasto_of_a_live_container_does_not_move(db_pool: Pool, tmp_path: Path) -> None:
    """R-W7: only a cancelled sale's gasto can be moved; a crafted press answers RS-018."""
    await rs001(db_pool)
    async with db_pool.connection() as conn:
        live = await results_db.sale(conn, "COT-2026-099", "100")
        held = await results_db.gasto(conn, 2, "236", box=(live, "COT-2026-099"))
        cur = await conn.execute("SELECT id FROM sales_quotes WHERE id <> %s", (live,))
        first = (await cur.fetchall())[0][0]
    chat = chat_for(db_pool, tmp_path, "telegram")
    await _costs(chat)

    assert (await chat.press(f"res_link_{first}_{held}")).texts_with("RS-018")


@pytest.mark.parametrize(
    "refusal",
    [
        "UPDATE purchases_requests SET expense_id = %s",
        "UPDATE expenses_expenses SET state = 'cancelled', cancelled_at = now() WHERE id = %s",
    ],
    ids=["goods", "cancelled"],
)
async def test_a_gasto_that_cannot_move_keeps_its_cancelled_container(
    db_pool: Pool, tmp_path: Path, refusal: str
) -> None:
    """R-W7: a goods or cancelled gasto is refused before it leaves the cancelled sale's container."""
    await rs001(db_pool)
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT id FROM sales_quotes")
        [(target,)] = await cur.fetchall()
        gone = await results_db.sale(conn, "COT-2026-099", "100")
        held = await results_db.gasto(conn, 2, "236", box=(gone, "COT-2026-099"))
        await conn.execute("UPDATE sales_quotes SET state = 'cancelled' WHERE id = %s", (gone,))
        await conn.execute(refusal, (held,))
    chat = chat_for(db_pool, tmp_path, "telegram")
    await _costs(chat)

    assert (await chat.press(f"res_link_{target}_{held}")).texts_with("RS-018")

    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT container_id FROM expenses_containers WHERE expense_id = %s", (held,)
        )
        assert await cur.fetchall() == [(gone,)]
        cur = await conn.execute("SELECT 1 FROM k_audit WHERE subject = 'expense:G-2026-12-02'")
        assert await cur.fetchall() == []


async def test_a_more_button_sent_before_the_list_shrank_shows_the_first_page(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-W7: a stale "Más" past the end of the shorter list shows the list, not "no hay gastos"."""
    async with db_pool.connection() as conn:
        await results_db.sale(conn, "RK-2026-014", "100")
        for nn in range(1, 9):
            await results_db.gasto(conn, nn, "10")
    chat = chat_for(db_pool, tmp_path, CHANNELS[0])
    first = await chat.press(_button(await _costs(chat), "Añadir gasto"))
    more = _button(first, "Más")
    await chat.press(_button(first, "1"))
    await chat.press(_button(first, "2"))

    stale = await chat.press(more)

    assert not stale.texts_with("RS-014")
    assert stale.texts_with("RS-005")
