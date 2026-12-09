"""Admin → SUNAT: the owner's switch of the real lookups, over ``config.yaml`` (R-A37)."""

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, cast

import pytest
import pytest_asyncio
from code_key import CODE_KEY

from integration.admin_chat import OWNER, Channel, Chat, Pool, titles
from integration.settings_shop import EXAMPLE_CONFIG
from invoicebot.channels.base import OutboundMessage
from invoicebot.config.loader import load_config
from invoicebot.kernel.module_control import SunatFacts
from invoicebot.kernel.module_setup import SUNAT_LOOKUPS
from invoicebot.kernel.setting_store import stored_settings
from invoicebot.kernel.wiring import ModuleDeps, erp_wiring
from invoicebot.modules import AVAILABLE

pytestmark = pytest.mark.usefixtures("empty_settings")
_ASYNC = pytest.mark.asyncio(loop_scope="session")


class _Control:
    """The port's fake: only what the SUNAT screen asks."""

    def __init__(self) -> None:
        self.facts = SunatFacts(real=True, paid=False, starts=True)
        self.restarts = 0

    def sunat_facts(self) -> SunatFacts:
        return self.facts

    def restart(self) -> None:
        self.restarts += 1


@pytest.fixture
def control() -> _Control:
    return _Control()


@pytest_asyncio.fixture(loop_scope="session", params=["telegram", "whatsapp"])
async def chat(
    db_pool: Pool, tmp_path: Path, control: _Control, request: pytest.FixtureRequest
) -> AsyncIterator[Chat]:
    """The owner's chat with the admin alone."""
    channel: Channel = request.param
    async with db_pool.connection() as conn:
        for table in ("outbox", "k_grants", "k_audit", "k_focus", "k_people"):
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed table names
    (tmp_path / "erp.yaml").write_text("enabled: [admin]\n", encoding="utf-8")
    cfg = load_config(EXAMPLE_CONFIG)
    deps = ModuleDeps(cast(Any, object()), cfg.owner.ruc, control=cast(Any, control))
    erp = await erp_wiring(db_pool, tmp_path, cfg, AVAILABLE, code_key=CODE_KEY, deps=deps)
    assert erp is not None
    yield Chat(db_pool, erp.front_door, channel)
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (OWNER,))


async def _card(chat: Chat) -> OutboundMessage:
    [menu] = await chat.send("/admin")
    assert len(menu.buttons) <= 10
    [card] = await chat.press(menu, "SUNAT")
    return card


async def _stored(db_pool: Pool) -> dict[str, object]:
    async with db_pool.connection() as conn:
        return {row.key: row.value for row in await stored_settings(conn)}


async def _confirmed(chat: Chat, button: str) -> OutboundMessage:
    [question] = await chat.press(await _card(chat), button)
    [done] = await chat.press(question, "Confirmar")
    await chat.settle()
    return done


@_ASYNC
@pytest.mark.parametrize(
    ("facts", "state", "downloads"),
    [
        (SunatFacts(real=False, paid=False, starts=True), "SUNAT: de prueba", "Descargas ahora: apagadas."),
        (SunatFacts(real=True, paid=False, starts=True), "SUNAT: encendidas.", "Descargas ahora: apagadas."),
        (
            SunatFacts(real=True, paid=True, starts=True),
            "SUNAT: encendidas.",
            "Descargas ahora: activas y se pagan.",
        ),
    ],
    ids=["fake", "free", "paid"],
)
async def test_the_card_says_what_is_free_and_what_is_paid(
    chat: Chat, control: _Control, facts: SunatFacts, state: str, downloads: str
) -> None:
    """R-A37: the state from ``config.yaml``, that a lookup is free and a download paid."""
    control.facts = facts

    card = await _card(chat)

    assert card.rule_id == "AD-660"
    assert state in card.text
    assert downloads in card.text
    assert "gratis" in card.text
    assert "Original" not in titles(card)


@_ASYNC
async def test_a_confirmed_switch_is_stored_audited_and_restarts(
    chat: Chat, control: _Control, db_pool: Pool
) -> None:
    """R-A37: asked twice, stored with its audit row, then one restart; paid shows off with it."""
    control.facts = SunatFacts(real=True, paid=True, starts=True)
    [question] = await chat.press(await _card(chat), "Apagar")
    assert question.rule_id == "AD-667"
    assert await _stored(db_pool) == {}

    [done] = await chat.press(question, "Confirmar")
    await chat.settle()

    assert done.rule_id == "AD-622"
    assert await _stored(db_pool) == {SUNAT_LOOKUPS: False}
    assert control.restarts == 1
    card = await _card(chat)
    assert "Descargas ahora: apagadas." in card.text
    assert titles(card) == ["Encender", "Original", "Volver"]
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT subject FROM k_audit WHERE action = 'sunat_switched'")
        assert await cur.fetchall() == [(SUNAT_LOOKUPS,)]
    [again] = await chat.press(question, "Confirmar")  # the old button
    assert again.rule_id == "AD-660"
    assert control.restarts == 1


@_ASYNC
@pytest.mark.parametrize(("paid", "rule_id"), [(False, "AD-668"), (True, "AD-669")], ids=["free", "paid"])
async def test_original_gives_the_choice_back_to_the_file(
    chat: Chat, control: _Control, db_pool: Pool, paid: bool, rule_id: str
) -> None:
    """R-A37: "Original" says when the file pays, removes the row and restarts; "on" never pays."""
    control.facts = SunatFacts(real=True, paid=paid, starts=True)
    await _confirmed(chat, "Apagar")
    await _confirmed(chat, "Encender")
    assert "Descargas ahora: apagadas." in (await _card(chat)).text
    [question] = await chat.press(await _card(chat), "Original")
    assert question.rule_id == rule_id

    [done] = await chat.press(question, "Confirmar")
    await chat.settle()

    assert done.rule_id == "AD-654"
    assert await _stored(db_pool) == {}
    assert control.restarts == 3
    [again] = await chat.press(question, "Confirmar")  # the old button
    assert again.rule_id == "AD-660"
    assert control.restarts == 3


@_ASYNC
async def test_original_is_refused_while_the_file_alone_cannot_start(
    chat: Chat, control: _Control, db_pool: Pool
) -> None:
    """R-A37: removing the switch would leave a bot that does not start, so the row stays."""
    await _confirmed(chat, "Apagar")
    control.facts = SunatFacts(real=True, paid=False, starts=False)

    [refused] = await chat.press(await _card(chat), "Original")

    assert refused.rule_id == "AD-670"
    assert await _stored(db_pool) == {SUNAT_LOOKUPS: False}
    assert control.restarts == 1


@_ASYNC
async def test_the_file_s_test_port_can_be_switched_either_way(chat: Chat, control: _Control) -> None:
    """R-A37: neither on nor off, so both switches are offered."""
    control.facts = SunatFacts(real=False, paid=False, starts=True)

    assert titles(await _card(chat)) == ["Encender", "Apagar", "Volver"]


@_ASYNC
async def test_another_admin_only_looks(chat: Chat, control: _Control, db_pool: Pool) -> None:
    """R-A37, R-A35: no switch for another admin, and an open one's button does nothing."""
    [question] = await chat.press(await _card(chat), "Apagar")
    chat.role = "admin"

    [refused] = await chat.press(question, "Confirmar")
    await chat.settle()

    assert refused.rule_id == "AD-156"
    assert titles(await _card(chat)) == ["Volver"]
    assert await _stored(db_pool) == {}
    assert control.restarts == 0
