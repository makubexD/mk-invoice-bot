"""Admin → Módulos: the state of each module and why one is off (R-A30)."""

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import pytest_asyncio
from code_key import CODE_KEY

from integration.admin_chat import OWNER, Channel, Chat, Pool, titles
from integration.settings_shop import EXAMPLE_CONFIG
from invoicebot.channels.base import OutboundMessage
from invoicebot.config.loader import load_config
from invoicebot.kernel.wiring import erp_wiring
from invoicebot.modules import AVAILABLE
from invoicebot.modules.admin import texts_es

pytestmark = pytest.mark.usefixtures("empty_settings")
_ASYNC = pytest.mark.asyncio(loop_scope="session")

#: ``results`` needs ``sales``, which is not enabled; ``catalog`` has no SUNAT port here.
_YAML = "enabled: [admin, catalog, results]\n"


@pytest_asyncio.fixture(loop_scope="session", params=["telegram", "whatsapp"])
async def chat(db_pool: Pool, tmp_path: Path, request: pytest.FixtureRequest) -> AsyncIterator[Chat]:
    """The owner's chat with the admin, one module off and two that did not start."""
    channel: Channel = request.param
    async with db_pool.connection() as conn:
        for table in ("outbox", "k_grants", "k_audit", "k_focus", "k_people"):
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed table names
    (tmp_path / "erp.yaml").write_text(_YAML, encoding="utf-8")
    erp = await erp_wiring(db_pool, tmp_path, load_config(EXAMPLE_CONFIG), AVAILABLE, code_key=CODE_KEY)
    assert erp is not None
    yield Chat(db_pool, erp.front_door, channel)
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (OWNER,))


async def _modules(chat: Chat) -> OutboundMessage:
    [menu] = await chat.send("/admin")
    [home] = await chat.press(menu, "Módulos")
    return home


def test_every_module_has_a_name_on_the_screen() -> None:
    """R-A30: a new module needs its title, or the screen would leave it out."""
    assert set(texts_es.MODULE_TITLES) == set(AVAILABLE) - {"admin"}


@_ASYNC
async def test_the_list_shows_each_module_with_its_state(chat: Chat) -> None:
    """R-A30: every module but admin, then "Volver" to the menu; at most ten rows."""
    home = await _modules(chat)

    assert home.rule_id == "AD-610"
    states = {b.title: b.description for b in home.buttons[:-1]}
    assert len(states) == len(AVAILABLE) - 1
    assert states["Ventas"] == "apagado"
    assert states["Resultados"] == "con error"
    assert states["Catálogo"] == "con error"
    assert len(home.buttons) <= 10
    [menu] = await chat.press(home, "Volver")
    assert menu.rule_id == "AD-001"


@_ASYNC
@pytest.mark.parametrize(
    ("name", "rule_id", "said"),
    [
        ("Ventas", "AD-612", "Ventas: apagado."),
        ("Resultados", "AD-616", "Antes tiene que funcionar: Ventas."),
        ("Catálogo", "AD-617", "Falta algo en el servidor"),
    ],
)
async def test_a_card_says_why(chat: Chat, name: str, rule_id: str, said: str) -> None:
    """R-A30: the card gives the state and its reason, then "Volver" to the list."""
    [card] = await chat.press(await _modules(chat), name)

    assert card.rule_id == rule_id
    assert said in card.text
    assert titles(card) == ["Volver"]
    [home] = await chat.press(card, "Volver")
    assert home.rule_id == "AD-610"


@_ASYNC
async def test_a_button_naming_no_module_shows_the_list(chat: Chat) -> None:
    """R-A30: a forged or old button changes nothing."""
    [answer] = await chat.send(button_id="ad_mod_card_nothing")

    assert answer.rule_id == "AD-610"


@_ASYNC
async def test_someone_without_admin_cannot_see_the_modules(chat: Chat) -> None:
    """R-A30: only the admin has Módulos."""
    chat.person = "luis"

    [answer] = await chat.send(button_id="ad_mod_home")

    assert answer.rule_id == "K-002"
