"""A receipt's photos and XML follow its PDF onto an expense that already exists (E-D882, R-G63, R-G20, D260).

A receipt that joins a waiting expense, the daily search, a PDF that arrives late, and the reader's photo
of a receipt whose expense carries Gastos's copy of it. Real Postgres and the fake Drive.
"""

# ruff: noqa: F811  # pytest passes the imported fixtures by their parameter name

from __future__ import annotations

from dataclasses import replace

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    OWNER,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC
from integration.expenses_fakes import SETTINGS
from integration.test_capture_attach_move import (  # noqa: F401  _no_drive_rows is autouse once imported
    _COPY,
    _FILED_NAME,
    _IN_DRIVE,
    _INBOX,
    _attach,
    _delivered,
    _in_inbox,
    _inbox_files,
    _no_drive_rows,
    _uploads,
    _waiting,
)
from integration.test_expenses_after import NOW
from integration.test_expenses_invoices import (  # noqa: F401  the fixtures of the invoice search
    _no_expenses,
    _rules,
    _Search,
    search,
)
from integration.test_kernel_capture_lookup import clean  # noqa: F401  autouse
from invoicebot.kernel.capture_lookup import PHOTO_KIND, XML_KIND
from invoicebot.kernel.storage import StorageRefused
from invoicebot.modules.expenses import api, capture_late, capture_task, expenses, names, rights
from invoicebot.modules.expenses.records import Expense
from invoicebot.pipeline.chat_docs import keep_documents

pytestmark = pytest.mark.asyncio(loop_scope="session")

_NO_EXPENSE = "root/2026/11/Compras - Pagos/00_No es gasto"
_READER = "2026-11-14_F001-5"
_PHOTO_NAME = "Foto_F001-5.jpg"
_XML_NAME = f"{_READER}.xml"
_PHOTO = b"\xff\xd8\xff the receipt's photo"
_OTHER_PHOTO = b"\xff\xd8\xff the photo as the reader saved it"
_XML = b"<Invoice/>"
_MIMES = {PHOTO_KIND: "image/jpeg", XML_KIND: "application/xml"}


async def _in_tray(search: _Search, invoice_id: int, kind: str, data: bytes) -> str:
    """Put the reader's photo or XML in the month's inbox, with capture's row of it; return its Drive id."""
    folders = search.world.folders
    inbox = folders.mkdir(_INBOX)
    name = f"{_READER}.{'jpg' if kind == PHOTO_KIND else 'xml'}"
    file_id = await folders.put_file(inbox, name, data, _MIMES[kind])
    async with search.world.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO capture_drive_files"
            " (invoice_id, kind, position, account, file_id, name, sha256, folder_id)"
            " VALUES (%s, %s, 0, %s, %s, %s, 'abc', %s)",
            (invoice_id, kind, SETTINGS["account"], file_id, name, inbox),
        )
    folders.calls.clear()
    return file_id


async def _folder(search: _Search, expense: Expense) -> tuple[dict[str, bytes], list[str | None]]:
    """The files at the expense folder's own level, and the Drive ids of its documents filed as ``other``."""
    found = await search.get(expense)
    assert found.folder_id is not None
    async with search.world.pool.connection() as conn:
        documents = await expenses.documents(conn, expense.id)
    return (
        search.world.folders.files_in(found.folder_id),
        sorted(document.file_id for document in documents if document.kind == "other"),
    )


async def _late(search: _Search, expense: Expense) -> int:
    """Have the vendor's receipt done on ``expense`` and capture finish its PDF since; return its id."""
    invoice_id = await _delivered(search)
    await _waiting(search, invoice_id, state="done", expense_id=expense.id)
    keep_documents(search.env.data_dir, invoice_id, [("factura.pdf", _COPY)])
    return invoice_id


async def _photo_backed(search: _Search, expense: Expense) -> str:
    """File Gastos's copy of the receipt's photo on the expense, as an opening with no PDF does (D260)."""
    async with search.env.lock, search.world.pool.connection() as conn:
        document = await api.file_document(
            conn,
            rights.OWNER_AREAS,
            search.env,
            person=OWNER,
            expense_id=expense.id,
            kind="other",
            label=names.PHOTO_LABEL,
            data=_PHOTO,
            ext="jpg",
            mime=_MIMES[PHOTO_KIND],
            invoice=None,
            now=NOW,
            file_name=_PHOTO_NAME,
        )
    assert document.file_id is not None
    return document.file_id


async def _capture_task(search: _Search) -> None:
    """Run the capture task once: it files the late PDF, then its last pass clears the tray."""
    env = replace(search.env, company_ruc=COMPANY_RUC)
    await search.world.run(search.world.chat(), lambda task: capture_task.run(env, task))


async def _marked(search: _Search, invoice_id: int) -> bool:
    async with search.world.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT pending_move FROM expenses_captured WHERE capture_id = %s", (invoice_id,)
        )
        [(marked,)] = await cur.fetchall()
    return bool(marked)


async def test_the_photo_and_xml_of_a_receipt_that_joins_a_waiting_expense_move_with_it(
    search: _Search,
) -> None:
    """E-D882, R-G63: the tray's photo and XML themselves sit beside the invoice; nothing is uploaded."""
    expense = await search.get(await search.expense())
    invoice_id = await _delivered(search)
    await _waiting(search, invoice_id)
    await _in_inbox(search, invoice_id)
    photo_id = await _in_tray(search, invoice_id, PHOTO_KIND, _PHOTO)
    xml_id = await _in_tray(search, invoice_id, XML_KIND, _XML)

    assert await _attach(search, invoice_id, expense) is True

    assert await _folder(search, expense) == (
        {_FILED_NAME: _IN_DRIVE, _PHOTO_NAME: _PHOTO, _XML_NAME: _XML},
        sorted([photo_id, xml_id]),
    )
    assert _inbox_files(search) == {}
    assert _uploads(search) == 0
    assert not await _marked(search, invoice_id)


async def test_the_photo_follows_the_captured_pdf_the_daily_search_files(search: _Search) -> None:
    """E-D882, R-G20: the photo of the one certain candidate moves with its PDF; Gastos has no row of it."""
    expense = await search.get(await search.expense())
    invoice_id = await _delivered(search)
    await _in_inbox(search, invoice_id)
    photo_id = await _in_tray(search, invoice_id, PHOTO_KIND, _PHOTO)

    sent = await search.run_in()

    assert _rules(sent) == ["GA-019"]
    assert await _folder(search, expense) == ({_FILED_NAME: _IN_DRIVE, _PHOTO_NAME: _PHOTO}, [photo_id])
    assert _inbox_files(search) == {}
    assert _uploads(search) == 0


async def test_the_xml_moves_with_a_pdf_that_arrives_late(search: _Search) -> None:
    """E-D882, D260: the XML capture got with the late PDF is moved onto the expense with it."""
    expense = await search.get(await search.expense())
    invoice_id = await _late(search, expense)
    await _in_inbox(search, invoice_id)
    xml_id = await _in_tray(search, invoice_id, XML_KIND, _XML)

    await search.world.run(
        search.world.chat(), lambda task: capture_late.attach(search.env, task, invoice_id)
    )

    assert await _folder(search, expense) == ({_FILED_NAME: _IN_DRIVE, _XML_NAME: _XML}, [xml_id])
    assert _inbox_files(search) == {}
    assert _uploads(search) == 0


async def test_the_readers_photo_of_a_photo_backed_expense_goes_to_the_bin(search: _Search) -> None:
    """E-D882, D260: the expense carries Gastos's copy, so the same photo in the tray is binned, not filed."""
    expense = await search.get(await search.expense())
    own_photo = await _photo_backed(search, expense)
    invoice_id = await _late(search, expense)
    await _in_inbox(search, invoice_id)
    photo_id = await _in_tray(search, invoice_id, PHOTO_KIND, _PHOTO)

    await _capture_task(search)

    assert await _folder(search, expense) == ({_FILED_NAME: _IN_DRIVE, _PHOTO_NAME: _PHOTO}, [own_photo])
    assert search.world.folders.trashed == [photo_id]
    assert _inbox_files(search) == {}
    assert not await _marked(search, invoice_id)


async def test_the_readers_photo_of_other_bytes_goes_to_no_es_gasto(search: _Search) -> None:
    """E-D882, D260: a photo that differs from Gastos's copy is kept, in 00_No es gasto, and not filed."""
    expense = await search.get(await search.expense())
    own_photo = await _photo_backed(search, expense)
    invoice_id = await _late(search, expense)
    await _in_inbox(search, invoice_id)
    photo_id = await _in_tray(search, invoice_id, PHOTO_KIND, _OTHER_PHOTO)

    await _capture_task(search)

    folders = search.world.folders
    assert await _folder(search, expense) == ({_FILED_NAME: _IN_DRIVE, _PHOTO_NAME: _PHOTO}, [own_photo])
    assert folders.trashed == []
    assert folders.folder_of(photo_id) == folders.mkdir(_NO_EXPENSE)
    assert _inbox_files(search) == {}
    assert not await _marked(search, invoice_id)


async def test_a_photo_drive_refuses_to_move_leaves_the_joined_invoice_filed(
    search: _Search, caplog: pytest.LogCaptureFixture
) -> None:
    """E-D882, R-G63: a refused move of the photo is logged and skipped; the invoice stays filed."""
    expense = await search.get(await search.expense())
    invoice_id = await _delivered(search)
    await _waiting(search, invoice_id)  # the PDF is uploaded from Gastos's copy: the photo's move is first
    await _in_tray(search, invoice_id, PHOTO_KIND, _PHOTO)
    search.world.folders.fail("move_file", error=StorageRefused)

    with caplog.at_level("WARNING"):
        assert await _attach(search, invoice_id, expense) is True

    assert await _folder(search, expense) == ({_FILED_NAME: _COPY}, [])
    assert (await search.get(expense)).invoice_state == "filed"
    assert _inbox_files(search) == {f"{_READER}.jpg": _PHOTO}
    assert f"receipt {invoice_id}: Drive refused 1 of its files" in caplog.text


async def test_a_receipt_the_reader_filed_nothing_of_files_only_its_invoice(search: _Search) -> None:
    """E-D882: with no photo and no XML in the tray nothing more is filed, and nothing is raised."""
    expense = await search.get(await search.expense())
    invoice_id = await _late(search, expense)
    await _in_inbox(search, invoice_id)

    await search.world.run(
        search.world.chat(), lambda task: capture_late.attach(search.env, task, invoice_id)
    )

    assert await _folder(search, expense) == ({_FILED_NAME: _IN_DRIVE}, [])
    assert _uploads(search) == 0
