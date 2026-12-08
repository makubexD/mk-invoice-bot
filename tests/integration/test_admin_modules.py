"""Admin → Módulos: each module's state, why one is off, and its switch (R-A30, R-A32)."""

from collections.abc import AsyncIterator, Mapping, Sequence
from pathlib import Path
from typing import Any, cast

import pytest
import pytest_asyncio
from code_key import CODE_KEY

from integration.admin_chat import OWNER, Channel, Chat, Pool, titles
from integration.settings_shop import EXAMPLE_CONFIG
from invoicebot.channels.base import OutboundMessage
from invoicebot.config.loader import load_config
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.module_setup import SWITCH
from invoicebot.kernel.registry import Module, ModuleProblem
from invoicebot.kernel.setting_store import StoredSetting, stored_settings
from invoicebot.kernel.texts import Catalog
from invoicebot.kernel.wiring import ModuleDeps, ModuleFactory, erp_wiring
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


class _Control:
    """The port's fake: ``off`` says what would not start, given which switches are on."""

    def __init__(self) -> None:
        self.needs: dict[str, str] = {}
        self.broken: dict[str, ModuleProblem] = {}
        self.restarts = 0

    def would_be_off(self, stored: Sequence[StoredSetting]) -> Mapping[str, ModuleProblem]:
        on = {"admin", "catalog", "sales"}
        for row in stored:
            if row.key.startswith(SWITCH):
                (on.add if row.value else on.discard)(row.key.removeprefix(SWITCH))
        missing = {
            module: ModuleProblem("needs", (needed,))
            for module, needed in self.needs.items()
            if module in on and needed not in on
        }
        return missing | {name: problem for name, problem in self.broken.items() if name in on}

    def restart(self) -> None:
        self.restarts += 1


@pytest.fixture
def control() -> _Control:
    return _Control()


@pytest_asyncio.fixture(loop_scope="session", params=["telegram", "whatsapp"])
async def switching(
    db_pool: Pool, tmp_path: Path, control: _Control, request: pytest.FixtureRequest
) -> AsyncIterator[Chat]:
    """The owner's chat with ``catalog`` and ``sales`` running and a control that can switch."""
    channel: Channel = request.param
    async with db_pool.connection() as conn:
        for table in ("outbox", "k_grants", "k_audit", "k_focus", "k_people"):
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed table names
    (tmp_path / "erp.yaml").write_text("enabled: [admin, catalog, sales]\n", encoding="utf-8")
    cfg = load_config(EXAMPLE_CONFIG)
    available = {name: _stand_in(name) if name != "admin" else AVAILABLE[name] for name in AVAILABLE}
    deps = ModuleDeps(cast(Any, object()), cfg.owner.ruc, control=control)
    erp = await erp_wiring(db_pool, tmp_path, cfg, available, code_key=CODE_KEY, deps=deps)
    assert erp is not None
    yield Chat(db_pool, erp.front_door, channel)
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (OWNER,))


def _stand_in(name: str) -> ModuleFactory:
    """A module that only has to be there: the screens read its name and state."""

    async def handle(_ctx: object, _msg: object) -> None:
        raise AssertionError("not called")

    def build(_erp: ErpConfig, _roles: Roles, _deps: ModuleDeps | None) -> Module:
        return Module(
            name=name,
            area="admin",
            title=name,
            commands=(),
            button_prefix=f"x{name}_",
            handle=handle,
            catalog=Catalog(prefix=f"{name.upper()}-", entries={}, title=name),
        )

    return build


async def _card_of(chat: Chat, name: str) -> OutboundMessage:
    [card] = await chat.press(await _modules(chat), name)
    return card


async def _stored(db_pool: Pool) -> dict[str, object]:
    async with db_pool.connection() as conn:
        return {row.key: row.value for row in await stored_settings(conn)}


async def _audited(db_pool: Pool) -> list[tuple[str, str]]:
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT action, subject FROM k_audit WHERE action = 'module_switched'")
        return [(row[0], row[1]) for row in await cur.fetchall()]


@_ASYNC
@pytest.mark.parametrize(
    "case",
    [("Ventas", "sales", "Apagar", "AD-621", False), ("Recibos", "receipts", "Encender", "AD-620", True)],
    ids=["off", "on"],
)
async def test_a_confirmed_switch_is_stored_audited_and_restarts(
    switching: Chat, control: _Control, db_pool: Pool, case: tuple[str, str, str, str, bool]
) -> None:
    """R-A32: asked twice, stored with its audit row, then one restart."""
    name, module, button, rule_id, on = case
    card = await _card_of(switching, name)
    assert titles(card) == [button, "Volver"]

    [question] = await switching.press(card, button)
    assert question.rule_id == rule_id
    assert await _stored(db_pool) == {}
    assert control.restarts == 0

    [done] = await switching.press(question, "Confirmar")
    assert done.rule_id == "AD-622"
    assert await _stored(db_pool) == {f"switch/{module}": on}
    assert await _audited(db_pool) == [("module_switched", f"switch/{module}")]
    assert control.restarts == 1


@_ASYNC
async def test_on_is_refused_while_the_module_would_not_start(
    switching: Chat, control: _Control, db_pool: Pool
) -> None:
    """R-A32: the refusal gives the reason by key names; nothing changes."""
    control.broken = {"receipts": ModuleProblem("missing", ("modules.receipts.account",))}

    refusal, why = await switching.press(await _card_of(switching, "Recibos"), "Encender")

    assert refusal.rule_id == "AD-618"
    assert why.rule_id == "AD-613"
    assert "modules.receipts.account" in why.text
    assert await _stored(db_pool) == {}
    assert control.restarts == 0


@_ASYNC
async def test_off_is_refused_while_another_module_needs_it(
    switching: Chat, control: _Control, db_pool: Pool
) -> None:
    """R-A32: the refusal names the module that would stop."""
    control.needs = {"catalog": "sales"}

    [refusal] = await switching.press(await _card_of(switching, "Ventas"), "Apagar")

    assert refusal.rule_id == "AD-619"
    assert "Catálogo" in refusal.text
    assert await _stored(db_pool) == {}
    assert control.restarts == 0


@_ASYNC
async def test_an_old_confirm_button_changes_nothing(
    switching: Chat, control: _Control, db_pool: Pool
) -> None:
    """R-A32: "Confirmar" counts only while its question is the open step."""
    [answer] = await switching.send(button_id="ad_mod_yes_off_sales")

    assert answer.rule_id == "AD-611"
    assert await _stored(db_pool) == {}
    assert control.restarts == 0


@_ASYNC
async def test_admin_has_no_switch(switching: Chat, control: _Control, db_pool: Pool) -> None:
    """R-A32: a forged button for ``admin`` shows the list."""
    [answer] = await switching.send(button_id="ad_mod_off_admin")

    assert answer.rule_id == "AD-610"
    assert await _stored(db_pool) == {}
