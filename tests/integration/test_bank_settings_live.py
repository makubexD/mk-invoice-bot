"""R-A18: a change of the bank's statements folder is used at once, with no rebuild."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from bank_pdfs import range_lines, statement_pdf
from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    OWNER,
    SENDER,
    CatalogChat,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import FakeFolders, FakeMedia
from integration.test_bank_reminder import reminder_context
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import Module
from invoicebot.kernel.setting_store import StoredSetting, stored_settings
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.bank import api, ids
from invoicebot.modules.bank import store as bank_store
from invoicebot.pdfunlock.unlock import HelperUnlocker
from invoicebot.queue.worker import HEAVY

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("empty_settings")]

Pool = AsyncConnectionPool[AsyncConnection[Any]]

NOW = datetime(2026, 12, 1, 15, tzinfo=UTC)
KEY = "bank.statements_folder_id"
ACCOUNT = {
    "code": "BA-PEN",
    "name": "Banco A",
    "currency": "PEN",
    "last4": "1234",
    "bank_folder": "Banco A",
    "currency_folder": "Soles",
    "format": "range",
    "first_month": "2026-11",
    "sheet_code": "BA",
}


@pytest_asyncio.fixture(loop_scope="session", autouse=True)
async def clean_statements(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


async def test_changed_folder_is_used_by_the_filing_and_the_reminder(db_pool: Pool, tmp_path: Path) -> None:
    """R-A18: the next statement is filed in the new folder and the reminder looks there."""
    folders = FakeFolders("root")
    old, new = "old-statements-folder", "new-statements-folder"
    folders.add_top_folder(old)
    folders.add_top_folder(new)
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=folders,
        media=FakeMedia(),
        pdf_unlocker=HelperUnlocker(read_password=lambda _name: None, slot=HEAVY),
    )
    built: list[Module] = []

    def build(erp: ErpConfig, roles: Roles, module_deps: ModuleDeps | None) -> Module:
        built.append(api.build(erp, roles, module_deps))
        return built[-1]

    chat = CatalogChat(db_pool, tmp_path, "telegram", factories={"bank": build}, deps=deps, sender=OWNER)
    chat.erp_modules = {"bank": {"statements_folder_id": old, "accounts": [ACCOUNT]}}
    chat.at(NOW)
    await chat.press(ids.OPEN)
    live = built[0].settings
    assert live is not None

    live.put(KEY, StoredSetting(KEY, new, OWNER, NOW))
    lines = range_lines("1234", "SOLES", NOW.date().replace(month=11), NOW.date().replace(month=11, day=30))
    chat.at(NOW)
    await chat.send_file("estado.pdf", "application/pdf", statement_pdf(lines))

    bank_folders = [args for method, args in folders.calls if method == "ensure_folder"]
    assert (new, "Banco A") in bank_folders
    assert (old, "Banco A") not in bank_folders

    async with db_pool.connection() as conn:
        await clear_expenses(conn)  # without the row, only Drive says whether the month is filed
    folders.calls.clear()
    await built[0].daily[0].run(reminder_context(db_pool, NOW))

    assert ("child", (new, "Banco A")) in folders.calls


async def _press_title(chat: CatalogChat, replies: Replies, title: str) -> Replies:
    """Press the one button titled ``title`` among ``replies``."""
    [button] = [button for sent in replies for button in sent.buttons if button.title == title]
    return await chat.press(button.id)


def _mail_deps() -> ModuleDeps:
    """The bank module's seams with a fake Drive and unlocker."""
    return ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=FakeFolders("root"),
        media=FakeMedia(),
        pdf_unlocker=HelperUnlocker(read_password=lambda _name: None, slot=HEAVY),
    )


async def _change_mail_sender(chat: CatalogChat) -> None:
    """Open /admin, Ajustes → Archivos → Correo de estados and press "Cambiar"."""
    menu = await chat.send("/admin")
    ajustes = await _press_title(chat, menu, "Ajustes")
    archivos = await _press_title(chat, ajustes, "Archivos")
    card = await _press_title(chat, archivos, "Correo de estados")
    await _press_title(chat, card, "Cambiar")


async def _save_mail_sender(chat: CatalogChat, address: str, when: datetime) -> None:
    """Through /admin, save ``address`` as bank.mail_sender at ``when``."""
    chat.at(when)
    menu = await chat.send("/admin")
    chat.at(when)
    ajustes = await _press_title(chat, menu, "Ajustes")
    chat.at(when)
    archivos = await _press_title(chat, ajustes, "Archivos")
    chat.at(when)
    card = await _press_title(chat, archivos, "Correo de estados")
    chat.at(when)
    await _press_title(chat, card, "Cambiar")
    chat.at(when)
    preview = await chat.send(address)
    chat.at(when)
    saved = await _press_title(chat, preview, "Guardar")
    assert [sent.rule_id for sent in saved] == ["AD-077"]


async def _mail_sender_changed_at(pool: Pool) -> datetime:
    """The stored bank.mail_sender's changed_at."""
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT changed_at FROM k_settings WHERE key = 'bank.mail_sender'")
        row = await cur.fetchone()
    assert row is not None
    return row[0]


async def _stored_keys(pool: Pool) -> dict[str, object]:
    """The stored settings as key to value."""
    async with pool.connection() as conn:
        return {row.key: row.value for row in await stored_settings(conn)}


async def test_another_admin_cannot_set_the_mail_sender(db_pool: Pool, tmp_path: Path) -> None:
    """R-G49: only the owner sets bank.mail_sender; another admin gets AD-156 and nothing is stored."""
    chat = CatalogChat(
        db_pool,
        tmp_path,
        "telegram",
        factories={"admin": AVAILABLE["admin"], "bank": api.build},
        deps=_mail_deps(),
        sender=SENDER,
    )
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_grants (profile_id, area, granted_by) VALUES (%s, 'admin', %s)",
            (SENDER, OWNER),
        )
    chat.erp_modules = {"bank": {"statements_folder_id": "root", "accounts": [ACCOUNT]}}
    chat.at(NOW)
    await _change_mail_sender(chat)

    [refused] = await chat.send("estados@banco.example")

    assert refused.rule_id == "AD-156"
    assert "bank.mail_sender" not in await _stored_keys(db_pool)


async def test_the_owner_setting_a_malformed_mail_sender_is_refused_with_ba_042(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G49: a malformed bank.mail_sender is refused with BA-042 and nothing is stored."""
    chat = CatalogChat(
        db_pool,
        tmp_path,
        "telegram",
        factories={"admin": AVAILABLE["admin"], "bank": api.build},
        deps=_mail_deps(),
        sender=OWNER,
    )
    chat.erp_modules = {"bank": {"statements_folder_id": "root", "accounts": [ACCOUNT]}}
    chat.at(NOW)
    await _change_mail_sender(chat)

    [refused] = await chat.send("sin arroba")

    assert refused.rule_id == "BA-042"
    assert "bank.mail_sender" not in await _stored_keys(db_pool)


@pytest.mark.parametrize(
    "again", ["estados@banco.example", "ESTADOS@Banco.Example"], ids=["same", "other-case"]
)
async def test_saving_the_same_mail_sender_keeps_when_it_was_set(
    db_pool: Pool, tmp_path: Path, again: str
) -> None:
    """R-G50: saving the same bank.mail_sender again keeps changed_at; a different address moves it."""
    chat = CatalogChat(
        db_pool,
        tmp_path,
        "telegram",
        factories={"admin": AVAILABLE["admin"], "bank": api.build},
        deps=_mail_deps(),
        sender=OWNER,
    )
    chat.erp_modules = {"bank": {"statements_folder_id": "root", "accounts": [ACCOUNT]}}
    await _save_mail_sender(chat, "estados@banco.example", NOW)
    first = await _mail_sender_changed_at(db_pool)
    assert first == NOW

    await _save_mail_sender(chat, again, NOW + timedelta(minutes=1))
    assert await _mail_sender_changed_at(db_pool) == first

    moved = NOW + timedelta(minutes=2)
    await _save_mail_sender(chat, "otro@banco.example", moved)
    assert await _mail_sender_changed_at(db_pool) == moved


async def test_a_bad_file_name_is_refused_and_a_good_one_names_the_next_filing(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G33: /admin refuses a bad bank.file_name with BA-041 and a good one names the next filing."""
    folders = FakeFolders("root")
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=folders,
        media=FakeMedia(),
        pdf_unlocker=HelperUnlocker(read_password=lambda _name: None, slot=HEAVY),
    )
    chat = CatalogChat(
        db_pool,
        tmp_path,
        "telegram",
        factories={"admin": AVAILABLE["admin"], "bank": api.build},
        deps=deps,
        sender=OWNER,
    )
    chat.erp_modules = {"bank": {"statements_folder_id": "root", "accounts": [ACCOUNT]}}
    chat.at(NOW)
    menu = await chat.send("/admin")
    ajustes = await _press_title(chat, menu, "Ajustes")
    archivos = await _press_title(chat, ajustes, "Archivos")
    card = await _press_title(chat, archivos, "Nombre de estados")
    await _press_title(chat, card, "Cambiar")

    [refused] = await chat.send("sin llaves")

    assert refused.rule_id == "BA-041"
    async with db_pool.connection() as conn:
        stored = {row.key: row.value for row in await stored_settings(conn)}
    assert "bank.file_name" not in stored

    pattern = "{cuenta} {moneda} {mes}-{año}"
    preview = await chat.send(pattern)
    assert [sent.rule_id for sent in preview] == ["AD-076"]
    saved = await _press_title(chat, preview, "Guardar")
    assert [sent.rule_id for sent in saved] == ["AD-077"]
    async with db_pool.connection() as conn:
        stored = {row.key: row.value for row in await stored_settings(conn) if row.key.startswith("bank.")}
    assert stored == {"bank.file_name": pattern}

    chat.at(NOW)
    await chat.press(ids.OPEN)
    lines = range_lines("1234", "SOLES", NOW.date().replace(month=11), NOW.date().replace(month=11, day=30))
    chat.at(NOW)
    await chat.send_file("estado.pdf", "application/pdf", statement_pdf(lines))

    folder_id = folders.mkdir("root/Banco A/Soles/2026")
    assert list(folders.files_in(folder_id)) == ["1234 SOL 11-2026.pdf"]
    async with db_pool.connection() as conn:
        row = await bank_store.get_statement(conn, "BA-PEN", 2026, 11)
    assert row is not None
    assert row.file_name == "1234 SOL 11-2026.pdf"
