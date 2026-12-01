"""Integration tests for the Menú's module entries (R-K11)."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.channels.base import InboundMessage, SenderRole
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.menu import menu_extras, module_entries
from invoicebot.kernel.registry import MenuEntry, Module, ModuleContext, Registry
from invoicebot.kernel.store import grant, sync_config_people
from invoicebot.kernel.texts import Catalog
from invoicebot.modules.admin.api import build as build_admin

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
ADMIN_ENTRY = ("admin", "Personas y permisos")
VENTAS_ENTRY = ("ventas", "Ventas")


async def _ignore(ctx: ModuleContext, msg: InboundMessage) -> None:
    """A handler the menu tests never call."""


def _registry() -> Registry:
    ventas = Module(
        "ventas", "ventas", "Ventas", (MenuEntry("ventas", "Ventas"),), "ve_", _ignore, Catalog("VE-", {})
    )
    admin = build_admin(ErpConfig(), Roles("o", frozenset()))
    return Registry.build([ventas, admin], frozenset())


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def no_people(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> AsyncIterator[None]:
    """Start each test with empty people and grants."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM k_grants")
        await conn.execute("DELETE FROM k_people")
    yield


async def test_module_entries_lists_the_commands_of_the_given_areas() -> None:
    """R-K11 only the commands whose module area is held appear."""
    assert module_entries(_registry(), frozenset({"admin"})) == [ADMIN_ENTRY]


async def test_module_entries_without_areas_is_empty() -> None:
    """R-K11 a person with no areas sees no module command."""
    assert module_entries(_registry(), frozenset()) == []


async def test_menu_extras_follows_role_and_grants(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K11 the owner sees every command; a sender only those of the areas granted."""
    roles: dict[str, SenderRole] = {"o": "owner", "s": "sender"}
    async with db_pool.connection() as conn:
        await sync_config_people(conn, {"o": "Olga", "s": "Sam"}, NOW)
        await grant(conn, "s", "ventas", "o", NOW)
        extras = await menu_extras(conn, _registry(), roles, NOW)

    assert extras == {"o": [VENTAS_ENTRY, ADMIN_ENTRY], "s": [VENTAS_ENTRY]}


async def test_menu_extras_leaves_out_a_sender_without_grants(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K11 a sender with no grants is absent."""
    async with db_pool.connection() as conn:
        await sync_config_people(conn, {"s": "Sam"}, NOW)
        extras = await menu_extras(conn, _registry(), {"s": "sender"}, NOW)

    assert extras == {}
