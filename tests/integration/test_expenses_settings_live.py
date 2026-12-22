"""R-A18, E-D092: a change of the book's tab or the Facturas folder is used at once, with no rebuild."""

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat, clear_catalog
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeSheet
from integration.task_context import task_context
from integration.test_expenses_book_owner import NOW, _open_expense
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.live_settings import SheetKind
from invoicebot.kernel.setting_store import StoredSetting
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.expenses import changes, copy, module
from invoicebot.modules.expenses.records import InvoiceFile

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

_BANK = {
    "accounts": [
        {
            "code": "BA-PEN",
            "name": "Banco A soles",
            "currency": "PEN",
            "sheet_code": "BCP S/",
        }
    ]
}


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> None:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)


def _stored(key: str, value: object) -> StoredSetting:
    return StoredSetting(key, value, "ana", datetime.now(UTC))


async def test_changed_book_tab_and_folder_are_used_by_the_next_run(db_pool: Pool, tmp_path: Path) -> None:
    """R-A18, E-D092: the new row goes to the new tab and folder; the old row stays in its tab."""
    folders, sheet = FakeFolders("root"), FakeSheet()
    new_root = "new-facturas-folder-id"
    folders.add_top_folder(new_root)
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=folders,
        sheets=sheet,
        media=FakeMedia(),
        data_dir=tmp_path,
    )
    erp = ErpConfig(enabled=("expenses",), modules={"expenses": SETTINGS, "bank": _BANK})
    expenses = module.build(erp, Roles("ana", frozenset()), deps)
    live, sync = expenses.settings, expenses.periodic[0]
    assert live is not None
    first = await _open_expense(db_pool, sheet)
    await sync.run(task_context(db_pool, expenses, NOW))

    live.put("expenses.book", _stored("expenses.book", {"spreadsheet_id": "book-sheet-id", "tab": "2027"}))
    live.put("expenses.facturas_folder_id", _stored("expenses.facturas_folder_id", new_root))
    async with db_pool.connection() as conn:
        invoice = InvoiceFile("factura", "F001-9", Decimal("1200.00"), "PEN", "f1", "Factura_F001-9.pdf")
        await changes.file_invoice(conn, first, invoice, actor="ana", now=NOW)
    await _open_expense(db_pool, sheet, name="Taller Norte")
    written = len(sheet.writes)
    folders.calls.clear()
    await sync.run(task_context(db_pool, expenses, NOW))

    assert {write[1] for write in sheet.writes[written:]} == {"2026", "2027"}
    assert (new_root, "2026") in [args for method, args in folders.calls if method == "ensure_folder"]


async def test_the_accountants_copy_takes_only_an_empty_tab_or_its_own(db_pool: Pool, tmp_path: Path) -> None:
    """R-A20, E-D211: data the bot did not write refuses the tab; checking writes nothing."""
    folders, sheet = FakeFolders("root"), FakeSheet()
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=folders,
        sheets=sheet,
        media=FakeMedia(),
        data_dir=tmp_path,
    )
    erp = ErpConfig(enabled=("expenses",), modules={"expenses": SETTINGS, "bank": _BANK})
    expenses = module.build(erp, Roles("ana", frozenset()), deps)
    live = expenses.settings
    assert live is not None
    kinds = {key: item.kind for key, item in live.items.items()}
    book = kinds["expenses.book"]
    target = kinds["expenses.accountants_copy"]
    assert isinstance(book, SheetKind)
    assert isinstance(target, SheetKind)
    assert book.tab_refusal is None
    refusal = target.tab_refusal
    assert refusal is not None
    task = task_context(db_pool, expenses, NOW)
    sheet.seed("book-sheet-id", "2026", 7, ["14/11/2026"])
    # Column Z: the copy replaces every column, not only the book's.
    sheet.seed("theirs", "Notas", 3, [None] * 25 + ["x"])

    assert await refusal(task.transaction, "theirs", "Vacia") is None
    assert await refusal(task.transaction, "theirs", "Notas") == "K-524"

    settings = live.current
    await copy.refresh(
        task.transaction, sheet, settings.book, settings.book_totals, settings.accountants_copy, NOW
    )
    written = settings.accountants_copy

    assert not await sheet.is_empty(written.spreadsheet_id, written.tab)
    assert await refusal(task.transaction, written.spreadsheet_id, written.tab) is None
    sheet.seed(written.spreadsheet_id, written.tab.upper(), 1, ["x"])
    assert await refusal(task.transaction, written.spreadsheet_id, written.tab.upper()) is None
    moved = written.model_copy(update={"tab": "Nueva"})
    await copy.refresh(task.transaction, sheet, settings.book, settings.book_totals, moved, NOW)
    # The old target is no longer the bot's: someone may have reused it.
    assert await refusal(task.transaction, written.spreadsheet_id, written.tab) == "K-524"
    assert await refusal(task.transaction, moved.spreadsheet_id, moved.tab) is None
    before = (dict(sheet.grid), list(sheet.writes), list(sheet.hidden))
    await refusal(task.transaction, "theirs", "Notas")
    assert (sheet.grid, sheet.writes, sheet.hidden) == before
