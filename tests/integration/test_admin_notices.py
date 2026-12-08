"""Admin → Avisos: the route of each notice type (mvp2b spec R-Q3, R-Q6)."""

from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path

import pytest
import pytest_asyncio
from code_key import CODE_KEY

from integration.admin_chat import OWNER, Channel, Chat, Pool, titles
from integration.settings_shop import ERP_YAML, EXAMPLE_CONFIG, Shop
from invoicebot.channels.base import OutboundMessage
from invoicebot.config.loader import load_config
from invoicebot.kernel.wiring import erp_wiring
from invoicebot.modules import AVAILABLE

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("empty_settings")]

_ROWS = [
    ("Cotización enviada", "Al momento"),
    ("Respuesta recibida", "Al momento"),
    ("Pedido por pagar", "Al momento"),
    ("Pago registrado", "Al momento"),
    ("Merma", "Al momento"),
    ("Venció sin respuesta", "En el resumen"),
    ("Gastos pendientes", "En el resumen"),
]


@pytest_asyncio.fixture(loop_scope="session", params=["telegram", "whatsapp"])
async def chat(db_pool: Pool, tmp_path: Path, request: pytest.FixtureRequest) -> AsyncIterator[Chat]:
    """The owner's chat with the admin and a made-up module of an area that sends notices."""
    channel: Channel = request.param
    async with db_pool.connection() as conn:
        for table in ("outbox", "k_grants", "k_audit", "k_focus", "k_people"):
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed table names
    (tmp_path / "erp.yaml").write_text(ERP_YAML, encoding="utf-8")
    shop = Shop()
    available = {**AVAILABLE, "shop": lambda *args: replace(shop.build(*args), area="ventas")}
    erp = await erp_wiring(db_pool, tmp_path, load_config(EXAMPLE_CONFIG), available, code_key=CODE_KEY)
    assert erp is not None
    yield Chat(db_pool, erp.front_door, channel)
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (OWNER,))


async def _avisos(chat: Chat) -> OutboundMessage:
    [menu] = await chat.send("/admin")
    [home] = await chat.press(menu, "Avisos")
    return home


async def _stored(chat: Chat) -> list[tuple[str, str]]:
    async with chat.pool.connection() as conn:
        found = await conn.execute("SELECT key, value FROM k_settings ORDER BY key")
        return [(key, value) for key, value in await found.fetchall()]


async def test_the_screen_lists_each_type_with_its_route(chat: Chat) -> None:
    """R-Q6: one row per type with its route, then "Volver" to the menu."""
    home = await _avisos(chat)

    assert home.rule_id == "AD-030"
    assert [(b.title, b.description) for b in home.buttons[:-1]] == _ROWS
    assert titles(home)[-1] == "Volver"
    [menu] = await chat.press(home, "Volver")
    assert menu.rule_id == "AD-001"
    assert titles(menu)[-2:] == ["Avisos", "Salir"]


@pytest.mark.parametrize(
    ("name", "offered"),
    [
        ("Cotización enviada", ["Al momento", "En el resumen", "Silencio"]),
        ("Respuesta recibida", ["Al momento"]),
        ("Pedido por pagar", ["Al momento"]),
        ("Pago registrado", ["Al momento", "En el resumen", "Silencio"]),
        ("Merma", ["Al momento", "Silencio"]),
        ("Venció sin respuesta", ["En el resumen", "Silencio"]),
        ("Gastos pendientes", ["Al momento", "En el resumen", "Silencio"]),
    ],
)
async def test_a_type_offers_only_its_routes(chat: Chat, name: str, offered: list[str]) -> None:
    """R-Q3: exactly the routes the type has a text for, and "Volver" to the list."""
    [routes] = await chat.press(await _avisos(chat), name)

    assert routes.rule_id == "AD-031"
    assert titles(routes) == [*offered, "Volver"]
    [home] = await chat.press(routes, "Volver")
    assert home.rule_id == "AD-030"


async def test_a_choice_is_saved_used_and_audited(chat: Chat) -> None:
    """R-Q6: the route is in use at once and audited; the default again removes the stored row."""
    [routes] = await chat.press(await _avisos(chat), "Pago registrado")
    [saved] = await chat.press(routes, "En el resumen")

    assert saved.text.endswith("Listo: Pago registrado, en el resumen.")
    assert await _stored(chat) == [("notices.payment", "summary")]
    [home] = await chat.press(saved, "Volver")
    assert ("Pago registrado", "En el resumen") in [(b.title, b.description) for b in home.buttons]
    [routes] = await chat.press(home, "Pago registrado")
    assert "Pago registrado: en el resumen." in routes.text

    await chat.press(routes, "Al momento")

    assert await _stored(chat) == []
    async with chat.pool.connection() as conn:
        found = await conn.execute("SELECT subject FROM k_audit WHERE action = 'setting_changed'")
        assert await found.fetchall() == [("notices.payment",), ("notices.payment",)]


async def test_a_forged_route_changes_nothing(chat: Chat) -> None:
    """R-Q3: a route the type does not offer is not saved."""
    [answer] = await chat.send(button_id="ad_n_route_off_reply")

    assert answer.rule_id == "AD-030"
    assert await _stored(chat) == []


async def test_ajustes_does_not_open_the_routes_group(chat: Chat) -> None:
    """R-Q6: the routes are edited in Avisos only."""
    [answer] = await chat.send(button_id="ad_s_group_notices")

    assert answer.rule_id == "AD-064"


async def test_someone_without_admin_cannot_change_a_route(chat: Chat) -> None:
    """R-Q6: only the admin has Avisos."""
    chat.person = "luis"

    [answer] = await chat.send(button_id="ad_n_route_off_payment")

    assert answer.rule_id == "K-002"
    assert await _stored(chat) == []
