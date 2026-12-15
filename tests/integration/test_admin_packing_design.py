"""R-E49: the look of the packing list, chosen in Ajustes, and its sample."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import pytest_asyncio

from integration.catalog_chat import CatalogChat, Replies
from integration.exports_chat import clean_exports, exports_chat  # noqa: F401 - the fixture empties the tables
from integration.sales_chat import sales_deps, with_data_dir
from invoicebot.kernel import store
from invoicebot.kernel.text_store import StoredText, delete_text, save_text
from invoicebot.modules.admin import settings_screens
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

_PREFIX = settings_screens.PREFIX
_KEY = "exports.packing_font"
_GROUP = f"{_PREFIX}group_packing_design"


@pytest_asyncio.fixture(loop_scope="session", autouse=True)
async def _original_settings(db_pool: Pool) -> AsyncIterator[None]:
    yield
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM k_settings WHERE key LIKE 'exports.packing%%'")
        await delete_text(conn, "EM-301")


def _chat(pool: Pool, tmp_path: Path) -> CatalogChat:
    return exports_chat(pool, tmp_path, "telegram", deps=with_data_dir(sales_deps(), tmp_path))


def _titles(replies: Replies) -> list[str]:
    return [button.title for button in replies[-1].buttons]


async def _choose_times(chat: CatalogChat) -> Replies:
    options = await chat.press(f"{_PREFIX}edit_{_KEY}")
    times = next(button.id for button in options[-1].buttons if button.title == "Tipo Times")
    preview = await chat.press(times)
    save = next(button.id for button in preview[-1].buttons if button.title == "Guardar")
    return await chat.press(save)


async def test_the_group_lists_the_pictures_and_the_six_choices(db_pool: Pool, tmp_path: Path) -> None:
    """R-E39, R-E49, R-E50: the pictures, their load and the six choices, on two pages."""
    chat = _chat(db_pool, tmp_path)
    [listed] = await chat.press(_GROUP)
    more = next(button.id for button in listed.buttons if button.title == "Más")
    [second] = await chat.press(more)

    rows = {button.title: button.description for button in (*listed.buttons, *second.buttons)}
    assert [*rows][:4] == [
        "Logo del packing",
        "Cabecera del packing",
        "Firma del packing",
        "Imágenes de marca",
    ]
    assert rows["Tipo de letra"] == "Mixta"


async def test_the_two_colors_are_listed_with_titles_that_fit_a_row(db_pool: Pool, tmp_path: Path) -> None:
    """R-E49: the colours default to today's, and every title fits a WhatsApp row."""
    chat = _chat(db_pool, tmp_path)
    [first] = await chat.press(_GROUP)
    more = next(button.id for button in first.buttons if button.title == "Más")
    [second] = await chat.press(more)
    rows = {button.title: button.description for button in (*first.buttons, *second.buttons)}

    assert rows["Posición de la firma"] == "En su lugar"
    assert rows["Color mail membrete"] == "Verde azulado"
    assert rows["Color mail partes"] == "Azul"
    assert all(len(title) <= 20 for title in rows)


async def test_a_saved_choice_says_it_and_offers_the_sample(db_pool: Pool, tmp_path: Path) -> None:
    """R-E49: the confirmation names the value, with "Ver PDF"."""
    saved = await _choose_times(_chat(db_pool, tmp_path))

    assert saved[-1].rule_id == "AD-831"
    assert "Tipo de letra queda en Tipo Times" in saved[-1].text
    assert _titles(saved)[0] == "Ver PDF"


async def test_ver_pdf_sends_a_sample_in_the_look_in_use(db_pool: Pool, tmp_path: Path) -> None:
    """R-E49: the file, then the card again."""
    chat = _chat(db_pool, tmp_path)
    await _choose_times(chat)

    replies = await chat.press(f"{_PREFIX}pdf_{_KEY}")
    assert [reply.rule_id for reply in replies] == ["EM-590", "AD-066"], replies[0].text
    sent = replies[0]

    assert sent.document is not None
    pdf = await asyncio.to_thread(Path(sent.document.path).read_bytes)
    assert b"LiberationSerif" in pdf
    assert b"Carlito" not in pdf


async def test_a_letterhead_too_long_gets_the_answer_of_a_real_list(db_pool: Pool, tmp_path: Path) -> None:
    """R-E49, R-E38: EM-083 and no file."""
    async with db_pool.connection() as conn:
        await save_text(conn, StoredText("EM-301", "a\nb\nc\nd\ne", "o", await store.db_now(conn)))

    replies = await _chat(db_pool, tmp_path).press(f"{_PREFIX}pdf_{_KEY}")

    assert [(reply.rule_id, reply.document) for reply in replies] == [("EM-083", None)]
    assert [button.id for button in replies[0].buttons] == [_GROUP]


async def test_each_press_writes_its_own_file(db_pool: Pool, tmp_path: Path) -> None:
    """R-E49: a sample still waiting to send keeps its bytes."""
    chat = _chat(db_pool, tmp_path)

    first = await chat.press(f"{_PREFIX}pdf_{_KEY}")
    second = await chat.press(f"{_PREFIX}pdf_{_KEY}")

    assert first[0].document is not None
    assert second[0].document is not None
    assert first[0].document.path != second[0].document.path
