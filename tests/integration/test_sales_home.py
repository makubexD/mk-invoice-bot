"""``/ventas`` and its home on both channels, against real Postgres (R-Q21, R-K10)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    SENDER,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.sales_chat import sales_chat

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_quotes(db_pool: Pool) -> None:
    """R-Q21: the home counts what is owed, so no quote of an earlier test on this worker may be left."""
    async with db_pool.connection() as conn:
        await conn.execute("TRUNCATE sales_quotes CASCADE")


def _titles(replies: Replies) -> list[str]:
    return [button.title for button in replies[-1].buttons]


async def _grant(pool: Pool, person: str, area: str) -> None:
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_grants (profile_id, area, granted_by, granted_at) VALUES (%s, %s, %s, now())",
            (person, area, person),
        )


@pytest.mark.parametrize("channel", CHANNELS)
async def test_ventas_shows_the_admin_everyones_list(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q21: the admin's home says "Cotizaciones", every row within 20 characters."""
    chat = sales_chat(db_pool, tmp_path, channel)

    replies = await chat.send("/ventas")

    assert replies[-1].rule_id == "VE-001"
    assert "Ventas" in replies[-1].text
    assert _titles(replies) == ["Nueva cotización", "Cotizaciones", "Por cobrar (0)", "Catálogo", "Salir"]
    assert all(len(title) <= 20 for title in _titles(replies))


@pytest.mark.parametrize("channel", CHANNELS)
async def test_ventas_shows_a_seller_their_own_list(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q21, R-Q49: a ``ventas`` holder gets "Mis cotizaciones", and no catalog without that area."""
    chat = sales_chat(db_pool, tmp_path, channel, sender=SENDER)
    person = await chat.ready()
    await _grant(db_pool, person, "ventas")

    replies = await chat.send("/ventas")

    assert replies[-1].rule_id == "VE-001"
    assert _titles(replies) == ["Nueva cotización", "Mis cotizaciones", "Por cobrar (0)", "Salir"]


async def test_ventas_is_refused_without_the_area(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q21, R-K10: a person with no ``ventas`` grant gets no home."""
    chat = sales_chat(db_pool, tmp_path, "telegram", sender=SENDER)

    replies = await chat.send("/ventas")

    assert not replies.texts_with("VE-001")


async def test_ventas_rows_not_built_yet_answer_the_home_and_salir_leaves(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-Q21: a row with no screen opens the home again; "Salir" closes the area."""
    chat = sales_chat(db_pool, tmp_path, "telegram")
    await chat.send("/ventas")

    assert (await chat.press("ven_gone"))[-1].rule_id == "VE-001"
    assert (await chat.press("ven_exit"))[-1].rule_id == "K-004"
    async with db_pool.connection() as conn:
        row = await (await conn.execute("SELECT count(*) FROM k_focus")).fetchone()
    assert row is not None
    assert row[0] == 0
