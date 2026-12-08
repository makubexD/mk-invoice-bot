"""``/compras`` and its home on both channels, against real Postgres (R-Q51, R-K10)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    SENDER,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    clean_purchases,
    purchases_chat,
    revoke,
)

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]


def _titles(replies: Replies) -> list[str]:
    return [button.title for button in replies[-1].buttons]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_compras_shows_the_admin_everyones_list(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q51: the admin's home says "Compras", every row within 20 characters."""
    chat = purchases_chat(db_pool, tmp_path, channel)

    replies = await chat.send("/compras")

    assert replies[-1].rule_id == "CP-001"
    assert "Compras" in replies[-1].text
    assert _titles(replies) == [
        "Compras (0)",
        "Por producto",
        "Por categoría",
        "Cotización anterior",
        "Por pagar (0)",
        "Catálogo",
        "Salir",
    ]
    assert all(len(title) <= 20 for title in _titles(replies))


@pytest.mark.parametrize("channel", CHANNELS)
async def test_compras_shows_a_buyer_their_own_list(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q51, R-Q77: a ``compras`` holder gets "Mis compras", and no catalog without that area."""
    chat = purchases_chat(db_pool, tmp_path, channel, sender=SENDER)
    replies = await chat.send("/compras")

    assert _titles(replies)[0] == "Mis compras (0)"
    assert "Catálogo" not in _titles(replies)


async def test_compras_is_refused_without_the_area(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q51, R-K10: a person with no ``compras`` grant gets no home."""
    chat = purchases_chat(db_pool, tmp_path, "telegram", sender=SENDER)
    await revoke(db_pool, await chat.ready())

    replies = await chat.send("/compras")

    assert not replies.texts_with("CP-001")


async def test_compras_rows_not_built_yet_answer_the_home_and_salir_leaves(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-Q51: a row with no screen opens the home again; "Salir" closes the area."""
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    await chat.send("/compras")

    assert (await chat.press("com_nothing"))[-1].rule_id == "CP-001"
    assert (await chat.press("com_exit"))[-1].rule_id == "K-004"
