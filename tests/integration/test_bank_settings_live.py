"""R-A18: a change of the bank's statements folder is used at once, with no rebuild."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from bank_pdfs import range_lines, statement_pdf
from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    OWNER,
    CatalogChat,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import FakeFolders, FakeMedia
from integration.test_bank_reminder import reminder_context
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import Module
from invoicebot.kernel.setting_store import StoredSetting
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.bank import api, ids
from invoicebot.pdfunlock.unlock import HelperUnlocker
from invoicebot.queue.worker import HEAVY

pytestmark = pytest.mark.asyncio(loop_scope="session")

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
