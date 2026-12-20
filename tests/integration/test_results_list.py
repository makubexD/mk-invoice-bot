"""R-W16: the containers side by side, newest first."""

from pathlib import Path

import pytest

from integration import results_db
from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.results_chat import Pool, _no_results, chat_for, rs001  # noqa: F401  autouse

pytestmark = pytest.mark.asyncio(loop_scope="session")


def _button(replies: Replies, title: str) -> str:
    return next(b.id for reply in replies for b in reply.buttons if b.title == title)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_each_line_says_how_the_container_stands(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-W16: result, margin and collected, provisional, closed or no rate; a press opens it."""
    await rs001(db_pool)
    async with db_pool.connection() as conn:
        await results_db.sale(conn, "RK-2026-014", "12000")
        await results_db.sale(conn, "RK-2026-015", "10", results_db.Terms(rate=None))
    chat = chat_for(db_pool, tmp_path, channel)

    asked = await chat.send("/resultados")
    listed = await chat.press(_button(asked, "Otros embarques"))

    [text] = listed.texts_with("RS-010")
    assert text.splitlines()[1:] == [
        "RK-2026-015 · falta el tipo de cambio",
        "RK-2026-014 · S/ 40,800.00 · 100.0 % · provisional",
        "RK-2026-013 · S/ 5,400.00 · 10.3 % · cobrado 70 %",
    ]
    card = await chat.press(_button(listed, "013"))
    assert "= Resultado: S/ 5,400.00" in card.texts_with("RS-001")[0]
    # The press closed the rate question: a number typed now is not kept as a rate.
    await chat.send("3.5")
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM results_rates")
        assert await cur.fetchone() == (0,)


async def test_a_later_page_has_volver_to_the_first(db_pool: Pool, tmp_path: Path) -> None:
    """R-K45: RS-010's second page has "Volver" back to the first, and no page is over 10 rows."""
    async with db_pool.connection() as conn:
        for n in range(1, 8):
            await results_db.sale(conn, f"RK-2026-{n:03d}", "10")
    chat = chat_for(db_pool, tmp_path, CHANNELS[0])

    first_replies = await chat.press(_button(await chat.send("/resultados"), "Otros embarques"))
    second_replies = await chat.press(_button(first_replies, "Más"))
    [first] = first_replies
    [second] = second_replies

    assert len(first.buttons) <= 10
    assert len(second.buttons) <= 10
    [first_back] = [b for b in first.buttons if b.title == "Volver"]
    assert first_back.id == "res_home_0"
    [second_back] = [b for b in second.buttons if b.title == "Volver"]
    assert second_back.id == "res_list_0"
    [back] = await chat.press(_button(second_replies, "Volver"))
    assert back.text == first.text
    assert back.buttons == first.buttons


async def test_the_list_pages_by_six(db_pool: Pool, tmp_path: Path) -> None:
    """R-W16: the seventh container is on the next page."""
    async with db_pool.connection() as conn:
        for n in range(1, 8):
            await results_db.sale(conn, f"RK-2026-{n:03d}", "10")
    chat = chat_for(db_pool, tmp_path, CHANNELS[0])

    first = await chat.press(_button(await chat.send("/resultados"), "Otros embarques"))
    second = await chat.press(_button(first, "Más"))

    assert "RK-2026-001" not in first.texts_with("RS-010")[0]
    assert second.texts_with("RS-010")[0].splitlines()[1:][0].startswith("RK-2026-001")


async def test_a_closed_balance_is_said_in_the_list(db_pool: Pool, tmp_path: Path) -> None:
    """R-W10, R-W16: a final container closed with a note."""
    async with db_pool.connection() as conn:
        terms = results_db.Terms(received="90", pay_state="closed")
        quote = await results_db.sale(conn, "RK-2026-011", "100", terms)
        await results_db.purchase(conn, "RK-2026-011", "100", "118", results_db.Order(invoiced="118"))
        from_load = await results_db.embarque(conn, quote, "RK-2026-011", None)
        await results_db.export_file(conn, from_load, "invoice", "100")
        await results_db.gasto(conn, 1, "10", (quote, "RK-2026-011"))
    chat = chat_for(db_pool, tmp_path, CHANNELS[0])

    listed = await chat.press(_button(await chat.send("/resultados"), "Otros embarques"))

    assert "cerrado con nota" in listed.texts_with("RS-010")[0]
