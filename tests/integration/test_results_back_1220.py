"""R-K46: "Volver" at the Results list and month opens the newest container's card."""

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
async def test_the_lists_first_page_goes_back_home(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-K46: RS-010's first page has "Volver" to the newest container's card; later pages keep page 0."""
    await rs001(db_pool)
    async with db_pool.connection() as conn:
        for n in range(1, 7):
            await results_db.sale(conn, f"RK-2026-{n:03d}", "10")
    chat = chat_for(db_pool, tmp_path, channel)

    first_replies = await chat.press(_button(await chat.send("/resultados"), "Otros embarques"))
    second_replies = await chat.press(_button(first_replies, "Más"))
    [first] = first_replies
    [second] = second_replies

    [first_back] = [b for b in first.buttons if b.title == "Volver"]
    assert first_back.id == "res_home_0"
    assert first.buttons[-1].title == "Mes"
    [second_back] = [b for b in second.buttons if b.title == "Volver"]
    assert second_back.id == "res_list_0"

    card = await chat.press("res_home_0")
    [shown] = card.texts_with("RS-001")
    assert "Resultados · RK-2026-006 · Hostelería Ejemplo · provisional\n" in shown


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_months_volver_goes_home(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-K46: RS-020 has "Volver" and pressing it opens the newest container's card."""
    await rs001(db_pool)
    chat = chat_for(db_pool, tmp_path, channel)

    month = await chat.press("res_month_202612")
    assert _button(month, "Volver") == "res_home_0"
    assert month[-1].buttons[-1].id == "res_home_0"

    card = await chat.press("res_home_0")
    [shown] = card.texts_with("RS-001")
    assert "Resultados · RK-2026-013 · Hostelería Ejemplo\n" in shown
