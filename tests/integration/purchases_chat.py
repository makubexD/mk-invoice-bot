"""What the purchases chat tests share: the modules, their seams and a clean start."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import OWNER, CatalogChat, Channel
from integration.sales_chat import OPERATIONS, SALES_SECTION, sales_deps, with_data_dir
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE

FACTORIES = {name: AVAILABLE[name] for name in ("admin", "catalog", "sales", "purchases")}


def purchases_chat(
    pool: Any, tmp_path: Path, channel: Channel, sender: str = OWNER, deps: ModuleDeps | None = None
) -> CatalogChat:
    """One person chatting with admin, the catalog, sales and purchases."""
    deps = with_data_dir(deps or sales_deps(), tmp_path)
    chat = CatalogChat(pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=sender)
    chat.erp_modules = {"sales": SALES_SECTION}
    chat.erp_keys = {"operations_folder_id": OPERATIONS, "mail": {"account": "ejemplo"}}
    return chat


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean_purchases(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> AsyncIterator[None]:
    """Give each test no requests and a number series that starts again."""
    async with db_pool.connection() as conn:
        await conn.execute("TRUNCATE purchases_requests, sales_quotes, k_numbers CASCADE")
    yield


async def revoke(pool: AsyncConnectionPool[AsyncConnection[Any]], person: str) -> None:
    """Take every area from ``person``: the chat's sender starts as a buyer."""
    async with pool.connection() as conn:
        await conn.execute("DELETE FROM k_grants WHERE profile_id = %s", (person,))
