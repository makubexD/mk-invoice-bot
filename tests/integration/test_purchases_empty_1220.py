"""Compras with an empty list or catalog, on both channels (R-Q51)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    clean_purchases,
    purchases_chat,
)
from integration.test_purchases_supplier import _seed

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]


def _titles(replies: Replies) -> list[str]:
    return [button.title for button in replies[-1].buttons]


def _press(replies: Replies, title: str) -> str:
    return next(button.id for button in replies[-1].buttons if button.title == title)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_empty_list_says_there_are_no_purchases(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q51: an admin's empty list shows CP-230 with "Volver" that returns to CP-001."""
    chat = purchases_chat(db_pool, tmp_path, channel)
    await chat.send("/compras")

    listed = await chat.press("com_list")

    assert listed[-1].rule_id == "CP-230"
    assert listed[-1].text.endswith("Aún no hay compras.")
    assert _titles(listed) == ["Volver"]
    home = await chat.press(_press(listed, "Volver"))
    assert [reply.rule_id for reply in home] == ["CP-001"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_by_category_without_categories_says_so(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q51: "Por categoría" with an empty catalog shows CP-231 with "Volver"."""
    chat = purchases_chat(db_pool, tmp_path, channel)
    await chat.send("/compras")

    asked = await chat.press("com_bycategory")

    assert asked[-1].rule_id == "CP-231"
    assert asked[-1].text.endswith("No hay categorías en el catálogo. Créalas en el catálogo y vuelve.")
    assert _titles(asked) == ["Volver"]
    home = await chat.press(_press(asked, "Volver"))
    assert [reply.rule_id for reply in home] == ["CP-001"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_unknown_product_with_no_candidates_says_so(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q51: an empty catalog answers CP-232 to a product text and keeps asking at CP-094."""
    chat = purchases_chat(db_pool, tmp_path, channel)
    await chat.send("/compras")
    await chat.press("com_byproduct")

    unknown = await chat.send("tornillos 5")

    assert unknown[-1].rule_id == "CP-232"
    assert unknown[-1].text.endswith(
        "No encontré ese producto en el catálogo. Prueba con otra parte del nombre."
    )
    assert _titles(unknown) == ["Volver"]
    again = await chat.send("arandelas 2")
    assert again[-1].rule_id == "CP-232"
    home = await chat.press(_press(again, "Volver"))
    assert [reply.rule_id for reply in home] == ["CP-001"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_known_product_still_goes_to_the_lines(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q51: with one product, a text that matches nothing gives CP-232 and the product gives CP-095."""
    await _seed(db_pool, [], ["Gaseosa A"])
    chat = purchases_chat(db_pool, tmp_path, channel)
    await chat.send("/compras")
    await chat.press("com_byproduct")

    unknown = await chat.send("tornillos 5")
    assert unknown[-1].rule_id == "CP-232"
    found = await chat.send("Gaseosa A")
    assert found[-1].rule_id == "CP-095"
