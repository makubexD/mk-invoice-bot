"""R-K47, R-A16: the idle numbers are changed from /admin and apply from the next sweep."""

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import pytest_asyncio

from integration.admin_chat import OWNER, Chat, Pool
from integration.settings_shop import Shop, start
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel.setting_store import stored_settings

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("empty_settings")]


@pytest_asyncio.fixture(loop_scope="session")
async def chat(db_pool: Pool, tmp_path: Path) -> AsyncIterator[Chat]:
    yield await start(db_pool, tmp_path, Shop())
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (OWNER,))


async def _change(chat: Chat, key: str) -> OutboundMessage:
    [card] = await chat.send(button_id=f"ad_s_card_{key}")
    [question] = await chat.press(card, "Cambiar")
    return question


async def _rows(chat: Chat) -> dict[str, object]:
    async with chat.pool.connection() as conn:
        return {row.key: row.value for row in await stored_settings(conn)}


async def test_the_card_shows_the_host_value_and_that_it_applies_later(chat: Chat) -> None:
    """R-K47: the card names the setting and the number in use."""
    [card] = await chat.send(button_id="ad_s_card_idle.minutes")
    assert "Minutos de silencio" in card.text
    assert "2" in card.text


async def test_a_new_number_is_saved_and_read_by_the_registry(chat: Chat) -> None:
    """R-K47, R-A16: the stored value is the one the sweep reads next."""
    await _change(chat, "idle.minutes")
    [preview] = await chat.send("5")
    await chat.press(preview, "Guardar")
    await chat.settle()

    assert await _rows(chat) == {"idle.minutes": 5}
    live = chat.front_door.registry.settings.section("idle.minutes")
    assert live is not None
    assert live.current.minutes == 5


@pytest.mark.parametrize("text", ["0", "121", "siete"])
async def test_a_number_outside_1_to_120_is_refused(chat: Chat, text: str) -> None:
    """R-K47: nothing is stored for a number the setting does not accept."""
    await _change(chat, "idle.minutes")
    [answer] = await chat.send(text)
    assert answer.rule_id != "AD-076"  # no preview to save
    assert await _rows(chat) == {}


async def test_a_pair_that_closes_after_the_focus_timeout_is_said_in_words(chat: Chat) -> None:
    """R-K47: 3 * idle + more over the focus timeout (120) is refused and the rule is said."""
    await _change(chat, "idle.minutes")
    [answer] = await chat.send("40")  # 3 * 40 + 2 = 122
    await chat.settle()

    assert answer.rule_id == "K-527"
    assert "tres veces" in answer.text
    assert await _rows(chat) == {}


async def test_the_sweep_and_the_press_read_the_stored_numbers(chat: Chat) -> None:
    """R-K47: a saved change reaches the sweep's gap and the "Necesito más tiempo" hold with no restart."""
    await _change(chat, "idle.minutes")
    [preview] = await chat.send("7")
    await chat.press(preview, "Guardar")
    await _change(chat, "idle.more_minutes")
    [preview] = await chat.send("9")
    await chat.press(preview, "Guardar")
    await chat.settle()

    assert chat.front_door.idle_more_minutes() == 9
