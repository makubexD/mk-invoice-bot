"""Admin → Ajustes: find and read a setting (admin spec R-A1, R-A2, R-A19)."""

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import pytest_asyncio

from integration.admin_chat import OWNER, Chat, Pool, titles
from integration.settings_shop import SHEET_A, Shop, start

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("empty_settings")]


@pytest_asyncio.fixture(loop_scope="session")
async def chat(db_pool: Pool, tmp_path: Path) -> AsyncIterator[Chat]:
    """The owner's Telegram chat with the admin and the made-up module."""
    yield await start(db_pool, tmp_path, Shop())
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (OWNER,))


async def _files(chat: Chat):
    [menu] = await chat.send("/admin")
    [home] = await chat.press(menu, "Ajustes")
    [group] = await chat.press(home, "Archivos")
    return group


async def test_the_menu_offers_ajustes_after_mensajes(chat: Chat) -> None:
    """R-A2: "Ajustes" is an entry of /admin, and "Volver" from it returns there."""
    [menu] = await chat.send("/admin")
    shown = titles(menu)
    assert shown[shown.index("Mensajes") + 1] == "Ajustes"

    [home] = await chat.press(menu, "Ajustes")
    assert titles(home) == ["Archivos", "Horarios", "WhatsApp", "Google", "Captura", "Historial", "Volver"]
    [again] = await chat.press(home, "Volver")
    assert again.rule_id == "AD-001"


async def test_admin_alone_still_offers_the_switch_for_paid_notices(db_pool: Pool, tmp_path: Path) -> None:
    """E-D220, R-A2: with no other module, Ajustes holds the paid-template switch, off."""
    chat = await start(db_pool, tmp_path, Shop(), yaml_text="enabled: [admin]\n")

    [menu] = await chat.send("/admin")
    [home] = await chat.press(menu, "Ajustes")
    [group] = await chat.press(home, "WhatsApp")

    rows = {button.title: button.description for button in group.buttons if button.title != "Volver"}
    assert rows == {"Pago de WhatsApp": "No pagar"}


async def test_each_row_shows_the_current_value(chat: Chat) -> None:
    """R-A19: every setting of the group with what it holds now."""
    group = await _files(chat)

    assert group.rule_id == "AD-065"
    rows = {button.title: button.description for button in group.buttons if button.title != "Volver"}
    assert rows == {
        "Carpeta ejemplo": "Carpeta …aaaaaa",
        "Libro ejemplo": "Pestaña «2026»",
        "Primera fila": "7",
        "Copia ejemplo": "Pestaña «Copia»",
    }


async def test_a_card_shows_the_value_and_that_it_is_the_original(chat: Chat) -> None:
    """R-A19: the card has the address of the file and offers no "Original" for an unchanged one."""
    [card] = await chat.press(await _files(chat), "Libro ejemplo")

    assert "Libro ejemplo (original):" in card.text
    assert f"https://docs.google.com/spreadsheets/d/{SHEET_A}" in card.text
    assert titles(card) == ["Cambiar", "Volver"]
    [group] = await chat.press(card, "Volver")
    assert group.rule_id == "AD-065"


async def test_a_stale_button_shows_the_groups(chat: Chat) -> None:
    """R-A19: a button of a setting that is gone changes nothing."""
    [answer] = await chat.send(button_id="ad_s_card_shop.gone")

    assert answer.rule_id == "AD-064"


async def test_a_press_by_someone_without_admin_changes_nothing(chat: Chat) -> None:
    """R-A1: only the admin sees the settings."""
    chat.person = "luis"

    [answer] = await chat.send(button_id="ad_s_card_shop.folder_id")

    assert answer.rule_id == "K-002"
