"""Gastos' command and home on both channels, against real Postgres (R-G1, R-G3, R-K10)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    SENDER,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import add_party, category_id, change_text, clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeReader, FakeSheet
from invoicebot.kernel import store
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import MenuEntry
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.expenses import expenses, module
from invoicebot.modules.expenses.records import NewExpense

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

FACTORIES = {name: AVAILABLE[name] for name in ("admin", "catalog", "expenses")}
ROLES = Roles(OWNER, frozenset())


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    """Expenses point at catalog parties, so they go before and after each test."""
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


def _deps(data_dir: Path) -> ModuleDeps:
    return ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=FakeFolders("root"),
        sheets=FakeSheet(),
        reader=FakeReader({}),
        media=FakeMedia(),
        data_dir=data_dir,
    )


def _chat(pool: Pool, tmp_path: Path, channel: Channel, sender: str = OWNER) -> CatalogChat:
    chat = CatalogChat(pool, tmp_path, channel, factories=FACTORIES, deps=_deps(tmp_path), sender=sender)
    chat.erp_modules = {"expenses": SETTINGS}
    return chat


async def _open_expenses(pool: Pool, creator: str, count: int) -> None:
    async with pool.connection() as conn:
        party = await add_party(conn, f"Grifo {creator}")
        category = await category_id(conn, "Combustible")
        for _ in range(count):
            new = NewExpense(2026, 11, frozenset(), party, "Grifo Sur", category, True, None)
            await expenses.open_expense(conn, new, actor=creator, now=await store.db_now(conn))


def _titles(replies: Replies) -> list[str]:
    return [button.title for button in replies[-1].buttons]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_gastos_shows_the_home(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G1, R-K10: the heading, GA-001 and its four rows, none over 20 characters."""
    chat = _chat(db_pool, tmp_path, channel)

    replies = await chat.send("/gastos")

    assert replies.texts_with("GA-001") == ["Gastos\n¿Qué hacemos?"]
    assert _titles(replies) == ["Nuevo gasto", "Pendientes (0)", "Buscar gasto", "Fila pendiente", "Salir"]
    assert all(len(title) <= 20 for title in _titles(replies))


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_home_counts_the_pending_expenses(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G3: two expenses without their invoice are two pending."""
    chat = _chat(db_pool, tmp_path, channel)
    await _open_expenses(db_pool, OWNER, 2)

    assert "Pendientes (2)" in _titles(await chat.send("/gastos"))


async def test_the_home_buttons_are_the_stored_titles(db_pool: Pool, tmp_path: Path) -> None:
    """R-A3: a stored "Nuevo gasto" is the button; a stored "Pendientes ({n})" keeps its number."""
    chat = _chat(db_pool, tmp_path, "telegram")
    await _open_expenses(db_pool, OWNER, 2)
    await change_text(chat, "GA-101", "Gasto nuevo")
    await change_text(chat, "GA-102", "Por cerrar ({n})")

    assert _titles(await chat.send("/gastos"))[:2] == ["Gasto nuevo", "Por cerrar (2)"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_gastos_without_the_area_is_refused(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G1, R-K12: a person who holds only compras gets K-002."""
    chat = _chat(db_pool, tmp_path, channel, SENDER)

    replies = await chat.send("/gastos")

    assert [reply.rule_id for reply in replies] == ["K-002"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_gastos_holder_counts_only_their_own(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G3, R-G23: the owner's two expenses are not in daniel's count."""
    chat = _chat(db_pool, tmp_path, channel, SENDER)
    await chat.ready()
    async with db_pool.connection() as conn:
        await store.grant(conn, SENDER, "gastos", OWNER, await store.db_now(conn))
    await _open_expenses(db_pool, OWNER, 2)
    await _open_expenses(db_pool, SENDER, 1)

    assert "Pendientes (1)" in _titles(await chat.send("/gastos"))


@pytest.mark.parametrize("channel", CHANNELS)
async def test_exit_leaves_gastos(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-K10: "Salir" answers K-004 and the focus is closed."""
    chat = _chat(db_pool, tmp_path, channel)
    await chat.send("/gastos")

    replies = await chat.press("gas_exit")

    assert [reply.rule_id for reply in replies] == ["K-004"]
    async with db_pool.connection() as conn:
        assert await store.get_focus(conn, OWNER) is None


def _erp() -> ErpConfig:
    return ErpConfig.model_validate({"enabled": ["expenses"], "modules": {"expenses": SETTINGS}})


@pytest.mark.parametrize("missing", ["folders", "sheets", "media", "data_dir"])
async def test_build_without_a_seam_is_refused(tmp_path: Path, missing: str) -> None:
    """R-K17: the module is not built without what it writes to and reads from."""
    deps = replace(_deps(tmp_path), **{missing: None})
    with pytest.raises(ValueError, match="expenses needs"):
        module.build(_erp(), ROLES, deps)


async def test_build_without_deps_is_refused() -> None:
    """R-K17: no deps, no module."""
    with pytest.raises(ValueError, match="expenses needs"):
        module.build(_erp(), ROLES, None)


async def test_build_puts_gastos_in_the_menu_of_its_area(tmp_path: Path) -> None:
    """R-G1, R-K41: the commands a gastos holder's Menú lists: the module and its card."""
    built = module.build(_erp(), ROLES, _deps(tmp_path))
    assert (built.area, built.commands) == (
        "gastos",
        (MenuEntry("gastos", "GA-501"), MenuEntry("guia_gastos", "K-031")),
    )
