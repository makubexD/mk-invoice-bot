"""R-W3, R-W10, R-W11, R-W16, RS-505, RS-517, RS-524: what the spec says and no other test pinned."""

from decimal import Decimal
from pathlib import Path

import pytest

from integration import results_db
from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    Replies,
    clean_catalog_chat,
)
from integration.results_chat import Pool, _no_results, chat_for  # noqa: F401  autouse
from invoicebot.modules.purchases import api as purchases

pytestmark = pytest.mark.asyncio(loop_scope="session")


def _button(replies: Replies, title: str) -> str:
    return next(b.id for reply in replies for b in reply.buttons if b.title == title)


async def test_a_balance_closed_with_a_note_is_its_own_line(db_pool: Pool, tmp_path: Path) -> None:
    """R-W10, RS-505: what will not be collected, in the quotation's currency and in soles."""
    async with db_pool.connection() as conn:
        terms = results_db.Terms(received="14000", pay_state="closed")
        await results_db.sale(conn, "RK-2026-011", "15000", terms)

    replies = await chat_for(db_pool, tmp_path, CHANNELS[0]).send("/resultados")

    [card] = replies.texts_with("RS-001")
    assert "\n− No se cobrará (USD 1,000.00): S/ 3,400.00\n" in card


async def test_goods_without_a_confirmed_order_are_named(db_pool: Pool, tmp_path: Path) -> None:
    """R-W14, RS-517: a supplier with no confirmed order is listed as that, never guessed."""
    async with db_pool.connection() as conn:
        await results_db.sale(conn, "RK-2026-011", "15000")
        request = await results_db.purchase(conn, "RK-2026-011", "100", "118")
        await conn.execute("DELETE FROM purchases_versions WHERE request_id = %s", (request,))
    chat = chat_for(db_pool, tmp_path, CHANNELS[0])

    costs = await chat.press(_button(await chat.send("/resultados"), "Ver costos"))

    [text] = costs.texts_with("RS-004")
    assert "Bebidas Ejemplo · sin pedido confirmado" in text


async def test_goods_in_a_third_currency_leave_the_line_without_a_result(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-W16, RS-524: a container with goods in a third currency says so in the list."""
    async with db_pool.connection() as conn:
        await results_db.sale(conn, "RK-2026-011", "15000")
        order = results_db.Order(invoiced="118")
        request = await results_db.purchase(conn, "RK-2026-011", "100", "118", order)
        await conn.execute(
            'UPDATE purchases_requests SET invoice_lines = \'{"currency": "EUR", "lines": []}\' '
            "WHERE id = %s",
            (request,),
        )
    chat = chat_for(db_pool, tmp_path, CHANNELS[0])

    listed = await chat.press(_button(await chat.send("/resultados"), "Otros embarques"))

    assert listed.texts_with("RS-010")[0].splitlines()[1:] == ["RK-2026-011 · montos en otra moneda"]


async def test_a_result_is_computed_when_asked_and_stores_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-W3: asking again after the money moved shows the new figure; nothing is kept or sent alone."""
    async with db_pool.connection() as conn:
        quote = await results_db.sale(conn, "RK-2026-011", "15000")
    chat = chat_for(db_pool, tmp_path, CHANNELS[0])
    [before] = (await chat.send("/resultados")).texts_with("RS-001")
    async with db_pool.connection() as conn:
        await results_db.gasto(conn, 1, "1000", (quote, "RK-2026-011"))

    [after] = (await chat.send("/resultados")).texts_with("RS-001")

    assert "= Resultado: S/ 51,000.00" in before
    assert "= Resultado: S/ 50,000.00" in after
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM results_rates")
        assert await cur.fetchone() == (0,)


@pytest.mark.parametrize(
    ("invoiced", "net"),
    [("1", "0.13"), ("3", "0.38"), ("5", "0.63")],
    ids=["0.125 up", "0.375 up", "0.625 up"],
)
async def test_the_goods_without_igv_round_half_up(db_pool: Pool, invoiced: str, net: str) -> None:
    """R-W11: a net to gross proportion of 1 to 8 gives a half cent, which rounds up, never to even."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        await results_db.purchase(conn, "COT-2026-013", "1", "8", results_db.Order(invoiced=invoiced))

        [found] = await purchases.figures.bought(conn, "COT-2026-013")

    assert (found.net, found.gross) == (Decimal(net), Decimal(invoiced))
