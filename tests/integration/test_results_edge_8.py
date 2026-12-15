"""Edge review 8 of the results module: a container with many gastos still shows what it hides (R-W7)."""

from pathlib import Path

import pytest

from integration import results_db
from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CatalogChat,
    Replies,
    clean_catalog_chat,
)
from integration.results_chat import Pool, _no_results, chat_for, rs001  # noqa: F401  autouse

pytestmark = pytest.mark.asyncio(loop_scope="session")

#: The most a message with buttons carries on the strictest channel (WhatsApp, R-3.2).
_BODY_MAX = 1024
_FIRST_EXTRA = 20
_EXTRA = 25
_GASTOS = _EXTRA + 3  # and the three of the walk


def _button(replies: Replies, title: str) -> str:
    return next(b.id for reply in replies for b in reply.buttons if b.title == title)


async def test_a_container_with_many_gastos_counts_what_it_cannot_show(db_pool: Pool, tmp_path: Path) -> None:
    """R-W7: the costs of a container with a dozen gastos fit one message, and the rest are counted."""
    await rs001(db_pool)
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT container_id, container_number FROM expenses_containers LIMIT 1")
        row = await cur.fetchone()
        assert row is not None
        for nn in range(_FIRST_EXTRA, _FIRST_EXTRA + _EXTRA):
            await results_db.gasto(conn, nn, "100", (row[0], row[1]), results_db.Paid(category="Fumigación"))
    chat = chat_for(db_pool, tmp_path, "telegram")
    card = await chat.send("/resultados")

    replies = await chat.press(_button(card, "Ver costos"))

    [reply] = [r for r in replies if r.rule_id == "RS-004"]
    shown = sum(line.startswith("G-2026-") for line in reply.text.splitlines())
    assert len(reply.text) < _BODY_MAX
    assert not reply.text.endswith("…")
    assert 0 < shown < _GASTOS
    assert f"… +{_GASTOS - shown}" in reply.text
