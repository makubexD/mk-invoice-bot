"""R-K41: each guide's command answers its card on both channels, and only to the area's holders."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    SENDER,
    CatalogChat,
    Channel,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeReader, FakeSheet
from integration.exports_chat import (  # noqa: F401  clean_exports is autouse once imported
    clean_exports,
    exports_chat,
)
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    clean_purchases,
    purchases_chat,
    revoke,
)
from integration.sales_chat import sales_chat
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE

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


def _gastos_chat(pool: Pool, tmp_path: Path, channel: Channel, sender: str = OWNER) -> CatalogChat:
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=FakeFolders("root"),
        sheets=FakeSheet(),
        reader=FakeReader({}),
        media=FakeMedia(),
        data_dir=tmp_path,
    )
    factories = {name: AVAILABLE[name] for name in ("admin", "catalog", "expenses")}
    chat = CatalogChat(pool, tmp_path, channel, factories=factories, deps=deps, sender=sender)
    chat.erp_modules = {"expenses": SETTINGS}
    return chat


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_gastos_guide_answers_the_owner(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-K41: /guia_gastos gives the Gastos card."""
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    chat = _gastos_chat(db_pool, tmp_path, channel)

    replies = await chat.send("/guia_gastos")

    assert replies[-1].rule_id == "K-028"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_ventas_guide_answers_the_owner(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-K41: /guia_ventas gives the Ventas card."""
    chat = sales_chat(db_pool, tmp_path, channel)

    replies = await chat.send("/guia_ventas")

    assert replies[-1].rule_id == "K-029"


async def test_the_gastos_guide_is_refused_without_the_area(db_pool: Pool, tmp_path: Path) -> None:
    """R-K41: a person with no grants is refused, as for any command of Gastos."""
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    chat = _gastos_chat(db_pool, tmp_path, "telegram", sender=SENDER)
    await revoke(db_pool, await chat.ready())

    replies = await chat.send("/guia_gastos")

    assert replies.texts_with("K-002")
    assert not replies.texts_with("K-028")


async def test_the_ventas_guide_is_refused_without_the_area(db_pool: Pool, tmp_path: Path) -> None:
    """R-K41: the same for Ventas."""
    chat = sales_chat(db_pool, tmp_path, "telegram", sender=SENDER)
    await revoke(db_pool, await chat.ready())

    replies = await chat.send("/guia_ventas")

    assert replies.texts_with("K-002")
    assert not replies.texts_with("K-029")
