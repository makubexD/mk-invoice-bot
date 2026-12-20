"""R-TX2, R-TX6, E-D775: attaching a month's guide or proof and typing its amount, on real Postgres."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import SETTINGS as EXPENSE_SETTINGS
from integration.expenses_fakes import FakeFolders, FakeMedia, FakeSheet
from invoicebot.kernel.pdf_unlock import PdfLocked, UnlockedPdf
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

#: A fixed day in the owner's time zone (America/Lima): 20/12/2026.
NOW = datetime(2026, 12, 20, 15, tzinfo=UTC)
FACTORIES = {name: AVAILABLE[name] for name in ("admin", "expenses", "tax")}

_PDF = b"%PDF-1.4 tax guide"
_PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
_CARD = "imp_month_202611"


class _Unlocker:
    async def unlock(self, data: bytes, password_names: Sequence[str]) -> UnlockedPdf:
        raise PdfLocked


class _FocusMovingFolders(FakeFolders):
    """A fake Drive that moves the person's focus on while the file is put."""

    def __init__(self, pool: Pool) -> None:
        super().__init__("root")
        self._pool = pool

    async def put_file(self, folder_id: str, name: str, data: bytes, mime: str) -> str:
        async with self._pool.connection() as conn:
            await conn.execute(
                "UPDATE k_focus SET step = 'tax_refund', state = %s::jsonb WHERE profile_id = %s",
                ('{"year": 2026, "month": 10}', OWNER),
            )
        return await super().put_file(folder_id, name, data, mime)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_data(db_pool: Pool) -> AsyncIterator[None]:
    """Empty the tax and expenses tables before and after each test."""

    async def clear(conn: AsyncConnection[Any]) -> None:
        await clear_expenses(conn)
        await conn.execute("DELETE FROM tax_links")
        await conn.execute("DELETE FROM tax_files")
        await conn.execute("DELETE FROM tax_refunds")
        await conn.execute("DELETE FROM tax_months")

    async with db_pool.connection() as conn:
        await clear(conn)
    yield
    async with db_pool.connection() as conn:
        await clear(conn)


def _chat(
    pool: Pool,
    tmp_path: Path,
    folders: FakeFolders,
    media: FakeMedia,
    channel: Channel = CHANNELS[0],
    sender: str = OWNER,
    **tax: Any,
) -> CatalogChat:
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=folders,
        sheets=FakeSheet(),
        media=media,
        data_dir=tmp_path,
        pdf_unlocker=_Unlocker(),
    )
    chat = CatalogChat(pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=sender)
    chat.erp_modules = {
        "expenses": EXPENSE_SETTINGS,
        "tax": {"folder_id": "root", **tax},
    }
    return chat


async def _send(chat: CatalogChat, text: str) -> Replies:
    chat.at(NOW)
    return await chat.send(text)


async def _press(chat: CatalogChat, button_id: str) -> Replies:
    chat.at(NOW)
    return await chat.press(button_id)


async def _send_file(chat: CatalogChat, name: str, mime: str, data: bytes) -> Replies:
    chat.at(NOW)
    return await chat.send_file(name, mime, data)


def _button(replies: Replies, title: str) -> str:
    return next(button.id for reply in replies for button in reply.buttons if button.title == title)


async def _file_rows(db_pool: Pool) -> list[tuple[str, str]]:
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT kind, name FROM tax_files ORDER BY id")
        return [(str(row[0]), str(row[1])) for row in await cur.fetchall()]


def _drive_names(folders: FakeFolders) -> set[str]:
    put = [args for method, args in folders.calls if method == "put_file"]
    assert put, "no file reached Drive"
    return set(folders.files_in(put[0][0]))


async def test_a_guide_is_saved_and_then_the_amount_is_asked(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX6, E-D775: a guide PDF is saved with its name, then the amount step opens."""
    folders, media = FakeFolders("root"), FakeMedia()
    chat = _chat(db_pool, tmp_path, folders, media)
    card = await _press(chat, _CARD)
    ask = await _press(chat, _button(card, "Adjuntar archivo"))
    await _press(chat, _button(ask, "Guía"))

    replies = await _send_file(chat, "guia.pdf", "application/pdf", _PDF)

    assert replies.texts_with("IM-016") == ["Admin\nGuardando el archivo…"]
    assert replies.texts_with("IM-017") == ["Admin\nGuardé Guia_11-2026.pdf."]
    assert replies.texts_with("IM-014")
    assert _drive_names(folders) == {"Guia_11-2026.pdf"}
    assert await _file_rows(db_pool) == [("guide", "Guia_11-2026.pdf")]


async def test_a_proof_photo_is_saved_without_asking_an_amount(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX6: a proof PNG is saved as the proof; no amount is asked after it."""
    folders, media = FakeFolders("root"), FakeMedia()
    chat = _chat(db_pool, tmp_path, folders, media)
    card = await _press(chat, _CARD)
    ask = await _press(chat, _button(card, "Adjuntar archivo"))
    await _press(chat, _button(ask, "Constancia"))

    replies = await _send_file(chat, "constancia.png", "image/png", _PNG)

    assert replies.texts_with("IM-017") == ["Admin\nGuardé Constancia_11-2026.png."]
    assert not replies.texts_with("IM-014")
    assert replies.texts_with("IM-010")
    assert _drive_names(folders) == {"Constancia_11-2026.png"}
    assert await _file_rows(db_pool) == [("proof", "Constancia_11-2026.png")]


async def test_a_second_guide_gets_a_numbered_name(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX6: a second guide of the month is named with ``_2``, not over the first."""
    folders, media = FakeFolders("root"), FakeMedia()
    chat = _chat(db_pool, tmp_path, folders, media)

    async def ask_guide() -> Replies:
        card = await _press(chat, _CARD)
        ask = await _press(chat, _button(card, "Adjuntar archivo"))
        return await _press(chat, _button(ask, "Guía"))

    await ask_guide()
    await _send_file(chat, "guia.pdf", "application/pdf", _PDF)
    await ask_guide()
    second = await _send_file(chat, "guia.pdf", "application/pdf", _PDF)

    assert second.texts_with("IM-017") == ["Admin\nGuardé Guia_11-2026_2.pdf."]
    assert _drive_names(folders) == {"Guia_11-2026.pdf", "Guia_11-2026_2.pdf"}
    assert await _file_rows(db_pool) == [
        ("guide", "Guia_11-2026.pdf"),
        ("guide", "Guia_11-2026_2.pdf"),
    ]


async def test_a_file_that_is_not_a_pdf_or_photo_is_refused(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX6: a file whose content is not PDF, JPG or PNG answers IM-019 and saves nothing."""
    folders, media = FakeFolders("root"), FakeMedia()
    chat = _chat(db_pool, tmp_path, folders, media)
    card = await _press(chat, _CARD)
    ask = await _press(chat, _button(card, "Adjuntar archivo"))
    await _press(chat, _button(ask, "Guía"))

    replies = await _send_file(chat, "guia.txt", "application/pdf", b"just text")

    assert replies.texts_with("IM-019")
    assert not [args for method, args in folders.calls if method == "put_file"]
    assert await _file_rows(db_pool) == []


async def test_a_storage_failure_answers_im_018_and_stores_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX6: when Drive refuses the file, the answer is IM-018 and no row is written."""
    folders, media = FakeFolders("root"), FakeMedia()
    chat = _chat(db_pool, tmp_path, folders, media)
    card = await _press(chat, _CARD)
    ask = await _press(chat, _button(card, "Adjuntar archivo"))
    await _press(chat, _button(ask, "Guía"))
    folders.fail("put_file")

    replies = await _send_file(chat, "guia.pdf", "application/pdf", _PDF)

    assert replies.texts_with("IM-018") == ["Admin\nNo pude guardar el archivo. Inténtalo otra vez."]
    assert await _file_rows(db_pool) == []


async def test_a_guide_leaves_a_focus_that_moved_on_alone(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX6: when the focus moves while a guide is saved, the later step stays and IM-014 is not sent."""
    folders, media = _FocusMovingFolders(db_pool), FakeMedia()
    chat = _chat(db_pool, tmp_path, folders, media)
    card = await _press(chat, _CARD)
    ask = await _press(chat, _button(card, "Adjuntar archivo"))
    await _press(chat, _button(ask, "Guía"))

    replies = await _send_file(chat, "guia.pdf", "application/pdf", _PDF)

    assert replies.texts_with("IM-017") == ["Admin\nGuardé Guia_11-2026.pdf."]
    assert not replies.texts_with("IM-014")
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT step, state FROM k_focus WHERE profile_id = %s", (OWNER,))
        assert await cur.fetchone() == ("tax_refund", {"year": 2026, "month": 10})
    assert await _file_rows(db_pool) == [("guide", "Guia_11-2026.pdf")]


async def test_a_typed_amount_is_saved_and_shown(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX2: the typed soles amount is stored with an audit row and shown on the card."""
    folders, media = FakeFolders("root"), FakeMedia()
    chat = _chat(db_pool, tmp_path, folders, media)
    card = await _press(chat, _CARD)
    await _press(chat, _button(card, "Escribir importe"))

    replies = await _send(chat, "1,240.00")

    [card_text] = replies.texts_with("IM-010")
    assert "Guía: — · S/ 1,240.00" in card_text
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT amount FROM tax_months WHERE year = 2026 AND month = 11")
        row = await cur.fetchone()
        assert row == (Decimal("1240.00"),)
        cur = await conn.execute("SELECT action, detail FROM k_audit WHERE module = 'tax'")
        assert [(r[0], r[1]) for r in await cur.fetchall()] == [("tax_amount", {"amount": "1240.00"})]


@pytest.mark.parametrize("typed", ["abc", "-5"])
async def test_a_non_amount_is_refused(db_pool: Pool, tmp_path: Path, typed: str) -> None:
    """R-TX2: text that is not a positive soles amount answers IM-015 and stores nothing."""
    folders, media = FakeFolders("root"), FakeMedia()
    chat = _chat(db_pool, tmp_path, folders, media)
    card = await _press(chat, _CARD)
    await _press(chat, _button(card, "Escribir importe"))

    replies = await _send(chat, typed)

    assert replies.texts_with("IM-015")
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM tax_months")
        count = await cur.fetchone()
    assert count == (0,)
