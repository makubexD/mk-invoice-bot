"""Admin → Ajustes: what only the owner may switch on (E-D226)."""

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import pytest_asyncio

from integration.admin_chat import OWNER, Chat, Pool, titles
from integration.settings_shop import Shop, start
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel.setting_store import stored_settings

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("empty_settings")]

PAID = "Pago de WhatsApp"
HOST_PAYS = 'enabled: [admin]\nmodules:\n  admin:\n    whatsapp_paid_templates: "on"\n'


@pytest_asyncio.fixture(loop_scope="session")
async def chats(db_pool: Pool, tmp_path: Path) -> AsyncIterator[tuple[Chat, Chat]]:
    """The owner's chat and the chat of a person who was granted the admin area."""
    owner = await start(db_pool, tmp_path, Shop(), yaml_text="enabled: [admin]\n")
    yield owner, await _granted(db_pool, owner)
    await _forget_windows(db_pool)


async def _forget_windows(pool: Pool) -> None:
    async with pool.connection() as conn:
        await conn.execute("DELETE FROM channel_windows WHERE recipient IN (%s, 'ana')", (OWNER,))


async def _granted(pool: Pool, owner: Chat) -> Chat:
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_grants (profile_id, area, granted_by) VALUES ('ana', 'admin', 'yo')"
        )
    return Chat(pool, owner.front_door, "telegram", person="ana")


async def _card(chat: Chat) -> OutboundMessage:
    [menu] = await chat.send("/admin")
    [home] = await chat.press(menu, "Ajustes")
    [group] = await chat.press(home, "WhatsApp")
    [card] = await chat.press(group, PAID)
    return card


async def _choose(chat: Chat, option: str) -> OutboundMessage:
    [options] = await chat.press(await _card(chat), "Cambiar")
    [answer] = await chat.press(options, option)
    return answer


async def _stored(pool: Pool) -> dict[str, object]:
    async with pool.connection() as conn:
        return {row.key: row.value for row in await stored_settings(conn)}


async def test_another_admin_cannot_switch_paying_on(chats: tuple[Chat, Chat]) -> None:
    """E-D226: the choice is refused before any "Guardar", and nothing is stored."""
    _owner, ana = chats

    answer = await _choose(ana, "Pagar plantillas")

    assert answer.rule_id == "AD-154"
    assert titles(answer) == ["Volver"]
    assert await _stored(ana.pool) == {}


async def test_the_owner_switches_paying_on_and_another_admin_off(chats: tuple[Chat, Chat]) -> None:
    """E-D226: the owner may start a bill; any admin may stop it."""
    owner, ana = chats
    await owner.press(await _choose(owner, "Pagar plantillas"), "Guardar")
    assert await _stored(owner.pool) == {"admin.whatsapp_paid_templates": "on"}

    await ana.press(await _choose(ana, "No pagar"), "Guardar")

    assert await _stored(owner.pool) == {}


async def test_save_checks_who_presses_it(chats: tuple[Chat, Chat]) -> None:
    """E-D226: a preview already open does not outlive the owner's role."""
    owner, _ana = chats
    preview = await _choose(owner, "Pagar plantillas")
    owner.role = "admin"

    [answer] = await owner.press(preview, "Guardar")

    assert answer.rule_id == "AD-154"
    assert await _stored(owner.pool) == {}


@pytest_asyncio.fixture(loop_scope="session")
async def paying_host(db_pool: Pool, tmp_path: Path) -> AsyncIterator[tuple[Chat, Chat]]:
    """As ``chats``, with a host file that pays."""
    owner = await start(db_pool, tmp_path, Shop(), yaml_text=HOST_PAYS)
    yield owner, await _granted(db_pool, owner)
    await _forget_windows(db_pool)


async def test_another_admin_cannot_restore_a_paying_original(paying_host: tuple[Chat, Chat]) -> None:
    """E-D226: when the host file pays, "Original" would switch paying on again."""
    owner, ana = paying_host
    await owner.press(await _choose(owner, "No pagar"), "Guardar")

    [question] = await ana.press(await _card(ana), "Original")
    [answer] = await ana.press(question, "Sí, volver")

    assert answer.rule_id == "AD-154"
    assert await _stored(owner.pool) == {"admin.whatsapp_paid_templates": "off"}
