"""Integration tests for the Menú's module entries (R-K11)."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.channels.base import InboundMessage, SenderRole
from invoicebot.kernel import guides
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.menu import (
    EVERYONE,
    MenuPorts,
    TelegramMenuRefresher,
    menu_extras,
    module_entries,
    with_receipt_entries,
)
from invoicebot.kernel.people import DbSenders
from invoicebot.kernel.registry import MenuEntry, Module, ModuleContext, Registry
from invoicebot.kernel.store import add_db_person, grant, sync_config_people
from invoicebot.kernel.text_store import StoredText
from invoicebot.kernel.texts import Catalog
from invoicebot.modules.admin.api import build as build_admin

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
ADMIN_ENTRY = ("admin", "Personas y permisos")
ADMIN_GUIDE_ENTRY = ("guia_admin", "Guía del administrador")
VENTAS_ENTRY = ("ventas", "Ventas")
RECEIPT_NAMES = ["estado", "pendientes", "cancelar", "reprocesar"]


async def _ignore(ctx: ModuleContext, msg: InboundMessage) -> None:
    """A handler the menu tests never call."""


def _registry() -> Registry:
    ventas = Module(
        "ventas", "ventas", "Ventas", (MenuEntry("ventas", "Ventas"),), "ve_", _ignore, Catalog("VE-", {})
    )
    admin = build_admin(ErpConfig(), Roles("o", frozenset()), None)
    receipts = Module("receipts", "recibos", "Recibos", (), "rc_", _ignore, Catalog("RC-", {}))
    return Registry.build([ventas, receipts, admin], frozenset())


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def no_people(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> AsyncIterator[None]:
    """Start each test with empty people and grants."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM k_grants")
        await conn.execute("DELETE FROM k_people")
    yield


async def test_module_entries_lists_the_commands_of_the_given_areas() -> None:
    """R-K11 only the commands whose module area is held appear."""
    assert module_entries(_registry(), frozenset({"admin"})) == [ADMIN_ENTRY, ADMIN_GUIDE_ENTRY]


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

    assert extras == {"o": [VENTAS_ENTRY, ADMIN_ENTRY, ADMIN_GUIDE_ENTRY], "s": [VENTAS_ENTRY]}


async def test_menu_extras_leaves_out_a_sender_without_grants(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K11 a sender with no grants is absent."""
    async with db_pool.connection() as conn:
        await sync_config_people(conn, {"s": "Sam"}, NOW)
        extras = await menu_extras(conn, _registry(), {"s": "sender"}, NOW)

    assert extras == {}


USER_ENTRY = ("ayuda", "Ayuda")
Published = list[tuple[int, list[tuple[str, str]]]]


def _refresher(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    telegram_ids: dict[str, int],
    senders: DbSenders,
    published: Published,
    fail_for: int | None = None,
) -> TelegramMenuRefresher:
    """Build a refresher whose publish records its calls and fails for the chat ``fail_for``."""

    async def publish(chat_id: int, entries: list[tuple[str, str]]) -> None:
        if chat_id == fail_for:
            raise RuntimeError("telegram down")
        published.append((chat_id, entries))

    return TelegramMenuRefresher(
        pool,
        _registry(),
        Roles("o", frozenset()),
        senders,
        telegram_ids,
        MenuPorts(lambda p: [] if senders.is_db(p) else [USER_ENTRY], publish),
    )


async def test_refresher_publishes_user_entries_plus_granted_module_entries(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K15 a config sender granted ventas gets capture's entries then ventas."""
    async with db_pool.connection() as conn:
        await sync_config_people(conn, {"o": "Olga", "s": "Sam"}, NOW)
        await grant(conn, "s", "ventas", "o", NOW)
    published: Published = []
    await _refresher(db_pool, {"s": 77}, DbSenders(), published)(["s"])

    assert published == [(77, [USER_ENTRY, VENTAS_ENTRY])]


async def test_refresher_database_person_gets_module_entries_only(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K15 a database person has no capture entries, only the granted module ones."""
    async with db_pool.connection() as conn:
        await sync_config_people(conn, {"o": "Olga"}, NOW)
        person = await add_db_person(conn, "Pia", telegram_user_id=55, now=NOW)
        await grant(conn, person.profile_id, "ventas", "o", NOW)
    senders = DbSenders()
    senders.add(person)
    published: Published = []
    await _refresher(db_pool, {}, senders, published)([person.profile_id])

    assert published == [(55, [VENTAS_ENTRY])]


async def test_refresher_receipt_user_gets_receipt_commands_after_module_entries(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-U8 module commands first, then capture's receipt commands."""
    async with db_pool.connection() as conn:
        await sync_config_people(conn, {"o": "Olga"}, NOW)
        person = await add_db_person(conn, "Pia", telegram_user_id=55, now=NOW)
        await grant(conn, person.profile_id, "ventas", "o", NOW)
        await grant(conn, person.profile_id, "recibos", "o", NOW)
    senders = DbSenders()
    senders.add(person)
    published: Published = []
    await _refresher(db_pool, {}, senders, published)([person.profile_id])

    [(chat_id, entries)] = published
    assert chat_id == 55
    assert entries[0] == VENTAS_ENTRY
    assert sorted(name for name, _ in entries[1:]) == sorted(RECEIPT_NAMES)


async def test_a_receipt_users_menu_is_pinned_in_order() -> None:
    """R-U8, R-K41: /reembolsos, its guide, then capture's receipt commands in its own order."""
    receipts = Module(
        "receipts",
        "recibos",
        "Recibos",
        (MenuEntry("reembolsos", "RC-036"), guides.entry(guides.RECEIPTS)),
        "rc_",
        _ignore,
        Catalog("RC-", {}),
    )
    registry = Registry.build([receipts], frozenset())
    areas = frozenset({"recibos"})

    entries = with_receipt_entries(registry, areas, module_entries(registry, areas))

    assert [name for name, _ in entries] == [
        "reembolsos",
        "guia_recibos",
        "estado",
        "cancelar",
        "reprocesar",
        "pendientes",
    ]


async def test_refresher_database_person_without_commands_gets_only_ayuda(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K15 a database person with no module commands gets exactly the ``ayuda`` entry."""
    async with db_pool.connection() as conn:
        await sync_config_people(conn, {"o": "Olga"}, NOW)
        person = await add_db_person(conn, "Pia", telegram_user_id=55, now=NOW)
    senders = DbSenders()
    senders.add(person)
    published: Published = []
    await _refresher(db_pool, {}, senders, published)([person.profile_id])

    assert published == [(55, [("ayuda", "Ver qué puedes hacer")])]


async def test_refresher_skips_a_person_without_a_telegram_id(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K15 a person with no Telegram id is not published."""
    async with db_pool.connection() as conn:
        await sync_config_people(conn, {"s": "Sam"}, NOW)
    published: Published = []
    await _refresher(db_pool, {}, DbSenders(), published)(["s"])

    assert published == []


async def test_refresher_continues_after_a_failed_publish(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K15 a publish that raises for one person does not stop the next."""
    async with db_pool.connection() as conn:
        await sync_config_people(conn, {"a": "Ana", "b": "Beto"}, NOW)
    published: Published = []
    await _refresher(db_pool, {"a": 1, "b": 2}, DbSenders(), published, fail_for=1)(["a", "b"])

    assert published == [(2, [USER_ENTRY])]


async def test_a_stored_description_is_what_the_menu_says() -> None:
    """R-A3: a changed Menú description is in the next Menú built."""
    module = Module(
        "demo",
        "ventas",
        "Demo",
        (MenuEntry("demo", "VE-001"),),
        "ve_",
        _ignore,
        Catalog("VE-", {"VE-001": "De siempre"}),
    )
    registry = Registry((module,), frozenset())

    assert module_entries(registry, frozenset({"ventas"})) == [("demo", "De siempre")]
    registry.texts.put(StoredText("VE-001", "De ahora", "admin", datetime(2026, 12, 7, tzinfo=UTC)))
    assert module_entries(registry, frozenset({"ventas"})) == [("demo", "De ahora")]


async def test_refresher_with_everyone_publishes_each_telegram_person(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-A3: a changed description reaches every Menú that has one of its own (D187)."""
    async with db_pool.connection() as conn:
        await sync_config_people(conn, {"o": "Olga", "s": "Sam", "t": "Tito"}, NOW)
        await grant(conn, "s", "ventas", "o", NOW)
        person = await add_db_person(conn, "Pia", telegram_user_id=55, now=NOW)
    senders = DbSenders()
    senders.add(person)
    published: Published = []

    await _refresher(db_pool, {"o": 76, "s": 77, "t": 78}, senders, published)([EVERYONE])

    assert sorted(chat_id for chat_id, _ in published) == [55, 76, 77]
