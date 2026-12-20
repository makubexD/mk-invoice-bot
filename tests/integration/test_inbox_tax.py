"""Un mes de impuestos in /correo: a mail's files go to a tax month (R-TX10, E-D776)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from mail_rig import FakeMail

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    OWNER,
    CatalogChat,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_fakes import SETTINGS as EXPENSE_SETTINGS
from integration.expenses_fakes import FakeFolders, FakeMedia, FakeSheet
from integration.inbox_chat import (
    Pool,
    _empty_inbox,  # noqa: F401  autouse
    arrive,
    buttons,
    said,
    watching,
)
from invoicebot.kernel.files import MediaFile
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.tax import api as tax_api
from invoicebot.modules.tax import records

pytestmark = pytest.mark.asyncio(loop_scope="session")

#: A fixed day in the owner's time zone (America/Lima): 20/12/2026.
NOW = datetime(2026, 12, 20, 15, tzinfo=UTC)
VENDOR = "facturas@servicios-ejemplo.example"
PDF = b"%PDF-1.4 tax guide"


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_tax(db_pool: Pool) -> AsyncIterator[None]:
    """Empty the tax tables before and after each test."""

    async def clear() -> None:
        async with db_pool.connection() as conn:
            await conn.execute("DELETE FROM tax_links")
            await conn.execute("DELETE FROM tax_files")
            await conn.execute("DELETE FROM tax_refunds")
            await conn.execute("DELETE FROM tax_months")

    await clear()
    yield
    await clear()


def _chat(
    pool: Pool,
    tmp_path: Path,
    mail: FakeMail,
    folders: FakeFolders,
    *,
    tax: bool = True,
    **tax_settings: Any,
) -> CatalogChat:
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        company_mail=mail,
        folders=folders,
        sheets=FakeSheet(),
        media=FakeMedia(),
        data_dir=tmp_path,
    )
    names = ["admin", "expenses", "inbox"]
    if tax:
        names.append("tax")
    factories = {name: AVAILABLE[name] for name in names}
    chat = CatalogChat(pool, tmp_path, "telegram", factories=factories, deps=deps, sender=OWNER)
    chat.erp_modules = {"expenses": EXPENSE_SETTINGS}
    if tax:
        chat.erp_modules["tax"] = {"folder_id": "root", **tax_settings}
    chat.erp_keys = {"mail": {"account": "company"}}
    return chat


async def _press(chat: CatalogChat, button_id: str) -> Replies:
    chat.at(NOW)
    return await chat.press(button_id)


async def _open_card(
    chat: CatalogChat,
    mail: FakeMail,
    files: tuple[MediaFile, ...],
    *,
    names: tuple[str, ...] = ("guia.pdf",),
) -> Replies:
    await watching(chat)
    sent = mail.add("t1", subject="Guía", sender=VENDOR, attachment_names=names, verified=True, received=NOW)
    mail.files[sent.id] = files
    await arrive(chat)
    chat.at(NOW)
    listed = await chat.send("/correo")
    return await _press(chat, buttons(listed)["1"])


async def _ask_kind(chat: CatalogChat, card: Replies) -> Replies:
    months = await _press(chat, buttons(card)["Un mes de impuestos"])
    return await _press(chat, buttons(months)["Noviembre"])


async def _state(pool: Pool) -> str:
    async with pool.connection() as conn:
        row = await (await conn.execute("SELECT state FROM inbox_mail")).fetchone()
    assert row is not None
    return str(row[0])


async def _files(pool: Pool) -> list[tuple[str, str]]:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT kind, name FROM tax_files ORDER BY id")
        return [(str(row[0]), str(row[1])) for row in await cur.fetchall()]


def _puts(folders: FakeFolders) -> list[tuple[Any, ...]]:
    return [args for method, args in folders.calls if method == "put_file"]


async def test_the_card_offers_no_tax_button_with_tax_off(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX10: "Un mes de impuestos" shows only while the tax module is on."""
    mail, folders = FakeMail(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, mail, folders, tax=False)

    card = await _open_card(chat, mail, (MediaFile(PDF, "application/pdf", "guia.pdf"),))

    assert "Un mes de impuestos" not in buttons(card)


async def test_no_closed_tax_month_says_so_and_offers_only_volver(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX10, BZ-048: with no closed tax month, the mail says so and Volver opens its card."""
    mail, folders = FakeMail(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, mail, folders, first_month="2026-12")
    card = await _open_card(chat, mail, (MediaFile(PDF, "application/pdf", "guia.pdf"),))

    empty = await _press(chat, buttons(card)["Un mes de impuestos"])

    assert len(empty.texts_with("BZ-048")) == 1
    assert empty.texts_with("IM-027") == []
    assert [button.title for sent in empty for button in sent.buttons] == ["Volver"]
    back = await _press(chat, buttons(empty)["Volver"])
    assert [sent.rule_id for sent in back] == ["BZ-020"]


async def test_a_mail_is_saved_into_the_month_and_marked_seen(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX10, E-D776: each PDF, JPG or PNG is saved as the month's file and the mail is marked seen."""
    mail, folders = FakeMail(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, mail, folders)
    files = (
        MediaFile(PDF, "application/pdf", "guia.pdf"),
        MediaFile(b"<Invoice/>", "application/xml", "guia.xml"),
    )
    card = await _open_card(chat, mail, files, names=("guia.pdf", "guia.xml"))

    done = await _press(chat, buttons(await _ask_kind(chat, card))["Guía"])

    assert done.texts_with("IM-032") == [
        "Admin · Correo\nGuardé los archivos del correo en noviembre 2026: Guia_11-2026.pdf."
    ]
    assert await _state(db_pool) == "seen"
    assert await _files(db_pool) == [("guide", "Guia_11-2026.pdf")]
    (folder_id, *_rest) = _puts(folders)[0]
    assert set(folders.files_in(folder_id)) == {"Guia_11-2026.pdf"}


async def test_a_mail_with_no_usable_file_goes_back_on_the_list(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX10: no PDF, JPG or PNG says none were saved and the mail is listed again."""
    mail, folders = FakeMail(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, mail, folders)
    card = await _open_card(
        chat,
        mail,
        (MediaFile(b"just text", "text/plain", "nota.txt"),),
        names=("nota.txt",),
    )

    done = await _press(chat, buttons(await _ask_kind(chat, card))["Constancia"])

    assert done.texts_with("IM-033") == [
        "Admin · Correo\nNo guardé ningún archivo del correo en noviembre 2026."
    ]
    assert await _state(db_pool) == "pending"
    assert await _files(db_pool) == []
    assert _puts(folders) == []
    chat.at(NOW)
    listed = await chat.send("/correo")
    assert "(1)" in said(listed)


async def test_a_second_press_files_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX10, E-D776: once the mail is seen, pressing the same button again files nothing."""
    mail, folders = FakeMail(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, mail, folders)
    card = await _open_card(chat, mail, (MediaFile(PDF, "application/pdf", "guia.pdf"),))
    kind_button = buttons(await _ask_kind(chat, card))["Guía"]
    await _press(chat, kind_button)
    puts = len(_puts(folders))

    again = await _press(chat, kind_button)

    assert "ya no está en la lista" in said(again)
    assert len(_puts(folders)) == puts
    assert await _files(db_pool) == [("guide", "Guia_11-2026.pdf")]
    assert await _state(db_pool) == "seen"


async def test_a_storage_failure_puts_the_mail_back(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX10: a Drive failure releases the mail with BZ-035 and stores nothing."""
    mail, folders = FakeMail(), FakeFolders("root")
    folders.fail("put_file")
    chat = _chat(db_pool, tmp_path, mail, folders)
    card = await _open_card(chat, mail, (MediaFile(PDF, "application/pdf", "guia.pdf"),))

    done = await _press(chat, buttons(await _ask_kind(chat, card))["Guía"])

    assert done.texts_with("BZ-035")
    assert await _state(db_pool) == "pending"
    assert await _files(db_pool) == []


class _SecondPutFails(FakeFolders):
    """A fake Drive whose second file put fails."""

    def __init__(self) -> None:
        super().__init__("root")
        self._puts = 0

    async def put_file(self, folder_id: str, name: str, data: bytes, mime: str) -> str:
        self._puts += 1
        if self._puts == 2:
            raise StorageUnavailable("down")
        return await super().put_file(folder_id, name, data, mime)


async def test_a_drive_failure_on_the_second_file_records_none(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX10: a Drive failure on a later file records no tax file and puts the mail back on the list."""
    mail, folders = FakeMail(), _SecondPutFails()
    chat = _chat(db_pool, tmp_path, mail, folders)
    files = (
        MediaFile(PDF, "application/pdf", "guia.pdf"),
        MediaFile(PDF, "application/pdf", "guia_2.pdf"),
    )
    card = await _open_card(chat, mail, files, names=("guia.pdf", "guia_2.pdf"))

    done = await _press(chat, buttons(await _ask_kind(chat, card))["Guía"])

    assert done.texts_with("BZ-035")
    assert await _state(db_pool) == "pending"
    assert await _files(db_pool) == []
    chat.at(NOW)
    listed = await chat.send("/correo")
    assert "(1)" in said(listed)


async def test_a_lost_hold_before_recording_saves_no_tax_file(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX10: when the hold is lost while files upload, no tax file is recorded."""
    mail, folders = FakeMail(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, mail, folders)
    card = await _open_card(chat, mail, (MediaFile(PDF, "application/pdf", "guia.pdf"),))
    original = mail.attachments

    async def lost(message_id: str) -> tuple[MediaFile, ...]:
        async with db_pool.connection() as conn:
            await conn.execute("UPDATE inbox_mail SET state = 'pending'")
        return await original(message_id)

    mail.attachments = lost  # type: ignore[method-assign]  # the hold is lost mid-job

    done = await _press(chat, buttons(await _ask_kind(chat, card))["Guía"])

    assert not done.texts_with("IM-032")
    assert await _state(db_pool) == "pending"
    assert await _files(db_pool) == []


async def test_filing_again_after_a_drive_failure_makes_no_copies() -> None:
    """R-TX10, R-TX6: a retry reuses the files an unrecorded attempt left in Drive."""
    folders = _SecondPutFails()
    live: Any = SimpleNamespace(current=SimpleNamespace(folder_id="root"))
    seams = tax_api.Seams(live, folders)
    target = tax_api.Target(2026, 11, tax_api.GUIDE)
    files = (
        MediaFile(PDF, "application/pdf", "guia.pdf"),
        MediaFile(PDF + b" page two", "application/pdf", "anexo.pdf"),
    )
    with pytest.raises(StorageUnavailable):
        await tax_api.upload_mail_files(seams, target, files, set())

    uploaded = await tax_api.upload_mail_files(seams, target, files, set())

    assert [one.name for one in uploaded] == ["Guia_11-2026.pdf", "Guia_11-2026_2.pdf"]
    assert len({one.drive_id for one in uploaded}) == 2
    folder_id = _puts(folders)[0][0]
    assert set(folders.files_in(folder_id)) == {"Guia_11-2026.pdf", "Guia_11-2026_2.pdf"}


async def test_a_file_already_recorded_is_not_reused(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX10, R-TX6: the same bytes filed before are saved again, never recorded twice."""
    mail, folders = FakeMail(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, mail, folders)
    year_folder = await folders.ensure_folder("root", "Impuestos 2026")
    drive_id = await folders.put_file(year_folder, "Guia_11-2026.pdf", PDF, "application/pdf")
    async with db_pool.connection() as conn:
        month_id = await records.month_id(conn, 2026, 11)
        await records.add_file(conn, "guide", drive_id, "Guia_11-2026.pdf", "admin", month_id=month_id)
    card = await _open_card(chat, mail, (MediaFile(PDF, "application/pdf", "guia.pdf"),))

    await _press(chat, buttons(await _ask_kind(chat, card))["Guía"])

    assert await _files(db_pool) == [("guide", "Guia_11-2026.pdf"), ("guide", "Guia_11-2026_2.pdf")]
