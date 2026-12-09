"""R-K41: each guide's command answers its card on both channels, and only to the area's holders."""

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
    clean_catalog_chat,
)
from integration.exports_chat import (  # noqa: F401  clean_exports is autouse once imported
    clean_exports,
    exports_chat,
)
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    clean_purchases,
    purchases_chat,
    revoke,
)

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_compras_guide_answers_the_owner(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-K41: /guia_compras gives the Compras and Catálogo card."""
    chat = purchases_chat(db_pool, tmp_path, channel)

    replies = await chat.send("/guia_compras")

    assert replies[-1].rule_id == "K-022"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_embarques_guide_answers_the_owner(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-K41: /guia_embarques gives the Embarques card."""
    chat = exports_chat(db_pool, tmp_path, channel)

    replies = await chat.send("/guia_embarques")

    assert replies[-1].rule_id == "K-023"


@pytest.mark.parametrize("command", ["/guia_compras", "/guia_admin"])
async def test_a_guide_is_refused_without_the_area(db_pool: Pool, tmp_path: Path, command: str) -> None:
    """R-K41: a person with no grants is refused as for any command of that module."""
    chat = purchases_chat(db_pool, tmp_path, "telegram", sender=SENDER)
    await revoke(db_pool, await chat.ready())

    replies = await chat.send(command)

    assert replies.texts_with("K-002")
    assert not replies.texts_with("K-022")
    assert not replies.texts_with("K-021")


async def test_the_embarques_guide_is_refused_without_the_area(db_pool: Pool, tmp_path: Path) -> None:
    """R-K41: the same for Embarques."""
    chat = exports_chat(db_pool, tmp_path, "telegram", sender=SENDER)
    await revoke(db_pool, await chat.ready())

    replies = await chat.send("/guia_embarques")

    assert replies.texts_with("K-002")
    assert not replies.texts_with("K-023")
