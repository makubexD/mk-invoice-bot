"""Every later filing of a captured receipt's PDF moves the reader's Drive file (E-D882, R-G63, R-G20).

A receipt that joins a waiting expense, a PDF that arrives late, the daily search and the GA-020 pick.
Real Postgres and the fake Drive.
"""

# ruff: noqa: F811  # pytest passes the imported fixtures by their parameter name

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from typing import Any

import pytest
import pytest_asyncio

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    OWNER,
    clean_catalog_chat,
)
from integration.expenses_fakes import SETTINGS
from integration.test_expenses_capture_attach import RECEIPT
from integration.test_expenses_invoices import (  # noqa: F401  the fixtures of the invoice search
    _ARRIVED,
    _no_expenses,
    _rules,
    _Search,
    search,
)
from integration.test_kernel_capture_lookup import Db, _invoice, clean  # noqa: F401  autouse
from invoicebot.kernel.capture_lookup import PDF_KIND
from invoicebot.kernel.registry import TaskContext
from invoicebot.modules.expenses import capture_attach, capture_late, capture_store, drive, expenses, invoices
from invoicebot.modules.expenses.records import Expense
from invoicebot.pipeline.chat_docs import keep_documents

pytestmark = pytest.mark.asyncio(loop_scope="session")

_INBOX = "root/2026/11/Compras - Pagos/00_Por registrar"
_READER_NAME = "2026-11-14_F001-5.pdf"
_FILED_NAME = "Factura_F001-5.pdf"
#: What the reader uploaded and what Gastos or capture kept differ here, to tell a move from an upload.
_IN_DRIVE = b"%PDF-1.4 the reader's Drive file"
_COPY = b"%PDF-1.4 the copy on disk"


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_drive_rows(db_pool: Db, clean: None) -> AsyncIterator[None]:
    """Remove capture's Drive rows before ``clean`` removes the invoices they point at."""
    yield
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM capture_drive_files")


async def _delivered(search: _Search) -> int:
    """Have capture hold the vendor's delivered ``F001-5`` with its PDF on disk; return the invoice's id."""
    pdf = search.world.tmp_path / "captured.pdf"
    pdf.write_bytes(_COPY)
    async with search.world.pool.connection() as conn:
        invoice_id = await _invoice(conn, "00000005", pdf, fecha=_ARRIVED)
        await conn.execute("UPDATE invoices SET total = 1200.00 WHERE id = %s", (invoice_id,))
    return invoice_id


async def _in_inbox(search: _Search, invoice_id: int) -> str:
    """Put the reader's PDF in the month's inbox, with the row capture keeps for it; return its Drive id."""
    folders = search.world.folders
    inbox = folders.mkdir(_INBOX)
    file_id = await folders.put_file(inbox, _READER_NAME, _IN_DRIVE, "application/pdf")
    async with search.world.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO capture_drive_files"
            " (invoice_id, kind, position, account, file_id, name, sha256, folder_id)"
            " VALUES (%s, %s, 0, %s, %s, %s, 'abc', %s)",
            (invoice_id, PDF_KIND, SETTINGS["account"], file_id, _READER_NAME, inbox),
        )
    folders.calls.clear()
    return file_id


async def _waiting(search: _Search, invoice_id: int, **changes: Any) -> None:
    """Save the vendor's receipt of ``F001-5`` under ``invoice_id``, with Gastos's copy of its PDF."""
    async with search.world.pool.connection() as conn:
        await capture_store.save(conn, replace(RECEIPT, invoice_id=invoice_id, **changes))
    source = search.world.tmp_path / "capture.pdf"
    source.write_bytes(_COPY)
    assert drive.keep_captured(search.env.data_dir, invoice_id, source)


async def _invoice_file(search: _Search, expense: Expense) -> tuple[dict[str, bytes], list[str | None]]:
    """The files at the expense folder's own level, and the Drive ids of its invoice documents."""
    found = await search.get(expense)
    assert found.invoice_state == "filed"
    assert found.folder_id == expense.folder_id or expense.folder_id is None
    assert found.folder_id is not None
    async with search.world.pool.connection() as conn:
        documents = await expenses.documents(conn, expense.id)
    return (
        search.world.folders.files_in(found.folder_id),
        [document.file_id for document in documents if document.kind == "invoice"],
    )


def _uploads(search: _Search) -> int:
    return sum(method == "put_file" for method, _ in search.world.folders.calls)


def _inbox_files(search: _Search) -> dict[str, bytes]:
    return search.world.folders.files_in(search.world.folders.mkdir(_INBOX))


async def _attach(search: _Search, invoice_id: int, expense: Expense) -> bool:
    filed: list[bool] = []

    async def job(task: TaskContext) -> None:
        filed.append(await capture_attach.attach(search.env, task, invoice_id, expense.id, person=None))

    await search.world.run(search.world.chat(), job)
    return filed[0]


async def test_a_receipt_that_joins_a_waiting_expense_moves_its_drive_file(search: _Search) -> None:
    """E-D882, R-G63: the inbox file itself, renamed, is the invoice in that expense's existing folder."""
    expense = await search.get(await search.expense())
    invoice_id = await _delivered(search)
    await _waiting(search, invoice_id)
    file_id = await _in_inbox(search, invoice_id)

    assert await _attach(search, invoice_id, expense) is True

    assert await _invoice_file(search, expense) == ({_FILED_NAME: _IN_DRIVE}, [file_id])
    assert _inbox_files(search) == {}
    assert _uploads(search) == 0


async def test_a_receipt_with_no_drive_file_is_uploaded_as_before(search: _Search) -> None:
    """R-G63: a receipt the reader filed nowhere is filed from Gastos's copy, once."""
    expense = await search.get(await search.expense())
    invoice_id = await _delivered(search)
    await _waiting(search, invoice_id)
    search.world.folders.calls.clear()

    assert await _attach(search, invoice_id, expense) is True

    files, ids = await _invoice_file(search, expense)
    assert files == {_FILED_NAME: _COPY}
    assert len(ids) == 1
    assert _uploads(search) == 1


async def test_a_pdf_that_arrives_late_moves_its_drive_file(search: _Search) -> None:
    """E-D882, D260: the PDF capture got after the opening is moved onto the expense, not uploaded."""
    expense = await search.get(await search.expense())
    invoice_id = await _delivered(search)
    await _waiting(search, invoice_id, state="done", expense_id=expense.id)
    keep_documents(search.env.data_dir, invoice_id, [("factura.pdf", _COPY)])
    file_id = await _in_inbox(search, invoice_id)

    await search.world.run(
        search.world.chat(), lambda task: capture_late.attach(search.env, task, invoice_id)
    )

    assert await _invoice_file(search, expense) == ({_FILED_NAME: _IN_DRIVE}, [file_id])
    assert _uploads(search) == 0


async def test_the_daily_search_moves_the_captured_pdf_it_files(search: _Search) -> None:
    """E-D882, R-G20: the one certain candidate capture delivered is filed by moving its Drive file."""
    expense = await search.get(await search.expense())
    file_id = await _in_inbox(search, await _delivered(search))

    sent = await search.run_in()

    assert _rules(sent) == ["GA-019"]
    assert await _invoice_file(search, expense) == ({_FILED_NAME: _IN_DRIVE}, [file_id])
    assert _inbox_files(search) == {}
    assert _uploads(search) == 0


async def test_a_picked_captured_pdf_moves_its_drive_file(search: _Search) -> None:
    """E-D882, R-G20: the number a person picks under GA-020 is filed by moving its Drive file."""
    expense = await search.get(await search.expense(amount=None))
    file_id = await _in_inbox(search, await _delivered(search))

    await search.world.run(search.world.chat(), invoices.pick(search.env, expense.id, "F001-5", person=OWNER))

    assert await _invoice_file(search, expense) == ({_FILED_NAME: _IN_DRIVE}, [file_id])
    assert _uploads(search) == 0
