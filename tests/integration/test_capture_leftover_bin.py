"""A receipt's file left in the tray goes to the bin when an expense already holds its bytes (E-D882).

The receipt's own expense, another expense of the vendor with its number, other bytes, a dropped
receipt, a file that left its upload folder, an expense's own document, and a bin that fails. Real
Postgres and the fake Drive.
"""

# ruff: noqa: F811  # pytest passes the imported fixtures by their parameter name

from __future__ import annotations

import logging

import pytest

from integration.test_capture_leftover_move import _FILED_NAME, _TOTAL, _WAITING, _opened_with_nothing_filed
from integration.test_capture_no_expense_move import _DROPPED, _NO_EXPENSE, _PDF_NAME, _files, _marked, _pass
from integration.test_capture_open_move import (  # noqa: F401  _clean is autouse once imported
    _INBOX,
    _MONTH,
    _OWN_ACCOUNT,
    _clean,
    _invoice_files,
    receipt,
    world,
)
from integration.test_capture_open_photo_move import _in_inbox
from integration.test_expenses_capture_open import DOC, NOW, OWNER, PDF, _ready, _vendor_expense, _World
from invoicebot.kernel.capture_lookup import PDF_KIND, CapturedDriveFile
from invoicebot.kernel.registry import TaskDegraded
from invoicebot.kernel.storage import SignInNeeded, StorageRefused, StorageUnavailable
from invoicebot.modules.expenses import api, capture_store, drive, invoices, rights
from invoicebot.modules.expenses.candidates import Candidate

pytestmark = pytest.mark.asyncio(loop_scope="session")

_OTHER_PDF = b"%PDF-1.4 another reading of the receipt"
#: The folder of the vendor's other expense, the one ``_vendor_expense`` inserts.
_OTHER_FOLDER = f"{_MONTH}/05_Otro"
_OTHER_NUMBER = "G-2026-10-05"
_PDF_MIME = "application/pdf"


async def _vendor_invoice(world: _World, data: bytes) -> str:
    """Have another expense of the vendor hold the receipt's number, its invoice on Drive; return its id."""
    await _vendor_expense(world, doc=DOC)
    folder = world.folders.mkdir(_OTHER_FOLDER)
    file_id = await world.folders.put_file(folder, _FILED_NAME, data, _PDF_MIME)
    async with world.pool.connection() as conn:
        await conn.execute(
            "UPDATE expenses_expenses SET folder_id = %s, invoice_file_id = %s WHERE number = %s",
            (folder, file_id, _OTHER_NUMBER),
        )
        await conn.execute(
            "INSERT INTO expenses_documents"
            " (expense_id, kind, expected, file_id, file_name, created_by, created_at)"
            " SELECT id, 'invoice', false, %s, %s, %s, %s FROM expenses_expenses WHERE number = %s",
            (file_id, _FILED_NAME, OWNER, NOW, _OTHER_NUMBER),
        )
        await conn.commit()
    world.folders.calls.clear()
    return file_id


async def _waiting_with_pdf(world: _World, invoice_id: int) -> str:
    """The receipt waits for a payment, its PDF in the tray; return the PDF's Drive id."""
    await _ready(world, copy=False, invoice_id=invoice_id, **_WAITING)
    return await _in_inbox(world, invoice_id, PDF_KIND, PDF)


async def _state(world: _World, invoice_id: int) -> str:
    async with world.pool.connection() as conn:
        row = await capture_store.get(conn, invoice_id)
    assert row is not None
    return row.state


async def test_the_copy_of_the_own_expenses_invoice_goes_to_the_bin(world: _World, receipt: int) -> None:
    """E-D882: the expense got the same PDF by hand, so the one left in the tray is binned, not moved."""
    pdf_id = await _opened_with_nothing_filed(world, receipt)
    [expense] = await world.expenses()
    async with world.env.lock, world.pool.connection() as conn:
        await api.file_document(
            conn,
            rights.OWNER_AREAS,
            world.env,
            person=OWNER,
            expense_id=expense.id,
            kind="invoice",
            label=None,
            data=PDF,
            ext="pdf",
            mime=_PDF_MIME,
            invoice=("factura", DOC, _TOTAL, "PEN"),
            now=world.task.now(),
        )
        await conn.commit()

    await _pass(world)

    assert world.folders.trashed == [pdf_id]
    files, invoice_ids = await _invoice_files(world)
    assert files == {_FILED_NAME: PDF}
    assert invoice_ids != [pdf_id]
    assert _files(world, _INBOX) == {}
    assert _files(world, _NO_EXPENSE) == {}
    assert not await _marked(world, receipt)


async def test_the_copy_of_the_invoice_of_the_vendors_expense_goes_to_the_bin(
    world: _World, receipt: int
) -> None:
    """E-D882, R-G57: closed as known, its PDF equals the invoice of the expense with its number: binned."""
    pdf_id = await _waiting_with_pdf(world, receipt)
    await _vendor_invoice(world, PDF)

    await _pass(world)

    assert await _state(world, receipt) == "known"
    assert world.folders.trashed == [pdf_id]
    assert _files(world, _OTHER_FOLDER) == {_FILED_NAME: PDF}
    assert _files(world, _INBOX) == {}
    assert _files(world, _NO_EXPENSE) == {}
    assert not await _marked(world, receipt)


async def test_a_file_of_other_bytes_goes_to_no_es_gasto(world: _World, receipt: int) -> None:
    """E-D882: the expense's invoice is another file, so the tray's PDF is kept, in 00_No es gasto."""
    pdf_id = await _waiting_with_pdf(world, receipt)
    await _vendor_invoice(world, _OTHER_PDF)

    await _pass(world)

    assert world.folders.trashed == []
    assert world.folders.folder_of(pdf_id) == world.folders.mkdir(_NO_EXPENSE)
    assert _files(world, _OTHER_FOLDER) == {_FILED_NAME: _OTHER_PDF}
    assert not await _marked(world, receipt)


async def test_a_dropped_receipts_file_is_never_binned(world: _World, receipt: int) -> None:
    """E-D882, R-G68: a person said it is no expense: its PDF is moved, whatever an expense holds."""
    await _ready(world, copy=False, invoice_id=receipt, **_DROPPED)
    pdf_id = await _in_inbox(world, receipt, PDF_KIND, PDF)
    await _vendor_invoice(world, PDF)

    await _pass(world)

    assert await _state(world, receipt) == "dropped"
    assert world.folders.trashed == []
    assert world.folders.folder_of(pdf_id) == world.folders.mkdir(_NO_EXPENSE)
    assert not await _marked(world, receipt)


async def test_a_file_that_left_its_upload_folder_is_moved_not_binned(world: _World, receipt: int) -> None:
    """E-D882: its bytes are read where capture uploaded it: found nowhere else, it equals nothing."""
    pdf_id = await _waiting_with_pdf(world, receipt)
    await _vendor_invoice(world, PDF)
    await world.folders.move_file(pdf_id, world.folders.mkdir(f"{_MONTH}/Aparte"), _PDF_NAME)

    await _pass(world)

    assert world.folders.trashed == []
    assert world.folders.folder_of(pdf_id) == world.folders.mkdir(_NO_EXPENSE)
    assert not await _marked(world, receipt)


async def test_a_folder_drive_refuses_to_list_bins_nothing(
    world: _World, receipt: int, caplog: pytest.LogCaptureFixture
) -> None:
    """E-D882: the expense's folder cannot be listed and no retry lists it: the PDF is moved, once."""
    pdf_id = await _waiting_with_pdf(world, receipt)
    await _vendor_invoice(world, PDF)
    world.folders.fail("children", 1, StorageRefused)

    await _pass(world)

    assert world.folders.trashed == []
    assert world.folders.folder_of(pdf_id) == world.folders.mkdir(_NO_EXPENSE)
    assert not await _marked(world, receipt)
    assert "Drive refused to list a folder" in caplog.text


@pytest.mark.parametrize("error", [StorageUnavailable, SignInNeeded], ids=["Drive down", "sign-in needed"])
async def test_a_bin_that_fails_keeps_the_mark_and_a_later_pass_bins(
    world: _World, receipt: int, error: type[StorageUnavailable]
) -> None:
    """E-D882: the task is degraded, the PDF stays in the tray, and the next pass bins it."""
    pdf_id = await _waiting_with_pdf(world, receipt)
    await _vendor_invoice(world, PDF)
    world.folders.fail("trash_file", 1, error)

    with pytest.raises(TaskDegraded):
        await _pass(world)
    assert await _marked(world, receipt)
    assert _files(world, _INBOX) == {_PDF_NAME: PDF}
    assert _files(world, _NO_EXPENSE) == {}

    await _pass(world)

    assert world.folders.trashed == [pdf_id]
    assert _files(world, _INBOX) == {}
    assert not await _marked(world, receipt)


async def test_a_bin_drive_refuses_leaves_the_file_and_clears_the_mark(
    world: _World, receipt: int, caplog: pytest.LogCaptureFixture
) -> None:
    """E-D882: no retry bins it, so it is logged once and stays in the tray, with nothing owed."""
    pdf_id = await _waiting_with_pdf(world, receipt)
    await _vendor_invoice(world, PDF)
    world.folders.fail("trash_file", 1, StorageRefused)

    await _pass(world)

    assert world.folders.trashed == []
    assert _files(world, _INBOX) == {_PDF_NAME: PDF}
    assert _files(world, _NO_EXPENSE) == {}
    assert not await _marked(world, receipt)
    assert f"Drive refused to bin ['{pdf_id}']" in caplog.text
    assert _PDF_NAME not in caplog.text  # the name carries the vendor's RUC


async def test_a_binned_copy_is_logged_by_its_drive_id(
    world: _World, receipt: int, caplog: pytest.LogCaptureFixture
) -> None:
    """E-D882: the one trace of a bin: which file went, once, by its Drive id and not its name."""
    pdf_id = await _waiting_with_pdf(world, receipt)
    await _vendor_invoice(world, PDF)

    with caplog.at_level(logging.INFO, logger=drive.__name__):
        await _pass(world)

    assert f"an expense already holds ['{pdf_id}']" in caplog.text
    assert _PDF_NAME not in caplog.text  # the name carries the vendor's RUC


async def test_the_file_that_is_the_expenses_own_invoice_is_neither_binned_nor_moved(
    world: _World, receipt: int
) -> None:
    """E-D882, R-G63: the receipt joined an expense with its PDF and then closed as known: the PDF stays."""
    pdf_id = await _waiting_with_pdf(world, receipt)
    await _vendor_expense(world, doc=None)
    [expense] = await world.expenses()
    candidate = Candidate(DOC, "factura", _TOTAL, "PEN", PDF, capture_id=receipt)
    assert await invoices.file_candidate(world.env, world.task, expense.id, candidate, person=OWNER)
    filed_in = world.folders.folder_of(pdf_id)

    await _pass(world)

    assert await _state(world, receipt) == "known"
    assert world.folders.trashed == []
    assert filed_in not in (None, world.folders.mkdir(_INBOX))
    assert world.folders.folder_of(pdf_id) == filed_in
    assert not await _marked(world, receipt)


async def test_an_invoice_file_is_never_a_copy_of_itself(world: _World) -> None:
    """E-D882, R-G10: the reader's file that is the expense's invoice now holds the only bytes: not binned."""
    folder = world.folders.mkdir(_OTHER_FOLDER)
    file_id = await world.folders.put_file(folder, _FILED_NAME, PDF, _PDF_MIME)
    # Capture's row still names the tray, and a second file of the same bytes sits there.
    inbox = world.folders.mkdir(_INBOX)
    await world.folders.put_file(inbox, _PDF_NAME, PDF, _PDF_MIME)
    moved = CapturedDriveFile(PDF_KIND, 0, _OWN_ACCOUNT, file_id, _PDF_NAME, folder)

    assert await drive.held_copies(world.folders, [moved], {folder: {file_id}}) == []


async def test_files_drive_gives_no_md5_for_equal_nothing(world: _World) -> None:
    """E-D882: with no checksum on either side nothing says the bytes are the same: not binned."""
    folder, inbox = world.folders.mkdir(_OTHER_FOLDER), world.folders.mkdir(_INBOX)
    source = await world.folders.put_file(world.folders.mkdir(f"{_MONTH}/Aparte"), "a.pdf", PDF, _PDF_MIME)
    # The fake's copy carries no md5, as a file Drive reports none for.
    held = await world.folders.copy_file(source, folder, _FILED_NAME)
    left = await world.folders.copy_file(source, inbox, _PDF_NAME)
    left_over = CapturedDriveFile(PDF_KIND, 0, _OWN_ACCOUNT, left, _PDF_NAME, inbox)

    assert await drive.held_copies(world.folders, [left_over], {folder: {held}}) == []
