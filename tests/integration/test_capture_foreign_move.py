"""The files of a receipt made out to another buyer go to ``00_No es gasto``, once (E-D882, R-G57).

The lookup of those receipts, and the capture task's pass that moves and records them. Real Postgres
and the fake Drive.
"""

# ruff: noqa: F811  # pytest passes the imported fixtures by their parameter name

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from integration.catalog_db import COMPANY_RUC
from integration.expenses_db import add_party
from integration.test_capture_no_expense_move import _NO_EXPENSE, _PDF_NAME, _drive_calls, _files, _pass
from integration.test_capture_open_move import (  # noqa: F401  _clean is autouse once imported
    _INBOX,
    _MONTH,
    _PHOTO,
    _clean,
    receipt,
    world,
)
from integration.test_capture_open_photo_move import _in_inbox
from integration.test_expenses_capture_open import NOW, OWNER, PDF, RUC, VENDOR, _vendor_expense, _World
from invoicebot.kernel import capture_lookup
from invoicebot.kernel.capture_lookup import PDF_KIND, PHOTO_KIND
from invoicebot.kernel.registry import TaskDegraded
from invoicebot.kernel.storage import SignInNeeded, StorageUnavailable
from invoicebot.modules.expenses import capture_store
from invoicebot.store.invoices import create_invoice

pytestmark = pytest.mark.asyncio(loop_scope="session")

_OTHER_BUYER = "20000000079"
_LONG_AGO = datetime(2020, 1, 1, tzinfo=UTC)
_FILED_NAME = "Factura_FF02-2830.pdf"
_OTHER_FOLDER = f"{_MONTH}/05_Otro"


async def _delivered(world: _World, invoice_id: int, buyer: str | None, state: str = "DONE") -> None:
    """Make the invoice a factura of 29 October in ``state``, made out to ``buyer``.

    Gastos started taking receipts long before it, as it has for any receipt that arrives.
    """
    async with world.pool.connection() as conn:
        await conn.execute(
            "UPDATE invoices SET state = %s, ruc_emisor = 20000000001, tipo = '01', serie = 'FF02',"
            " numero = '2830', fecha = '2026-10-29', moneda = 'PEN', total = 112.80, ruc_adq = %s"
            " WHERE id = %s",
            (state, buyer, invoice_id),
        )
        await capture_store.since(conn)
        await conn.execute("UPDATE expenses_captured_start SET since = %s", (_LONG_AGO,))
        await conn.commit()


async def _foreign_with_pdf(world: _World, invoice_id: int) -> str:
    """A delivered receipt of another buyer with its PDF in the tray; return the PDF's Drive id."""
    await _delivered(world, invoice_id, _OTHER_BUYER)
    return await _in_inbox(world, invoice_id, PDF_KIND, PDF)


async def _found(world: _World, since: datetime = _LONG_AGO) -> list[int]:
    async with world.pool.connection() as conn:
        found = await capture_lookup.foreign_receipts(conn, COMPANY_RUC, since)
    return [one.invoice_id for one in found]


async def _recorded(world: _World, invoice_id: int) -> bool:
    async with world.pool.connection() as conn:
        cur = await conn.execute("SELECT 1 FROM expenses_foreign_moved WHERE capture_id = %s", (invoice_id,))
        return await cur.fetchone() is not None


async def test_a_delivered_receipt_of_another_buyer_with_a_drive_file_is_found(
    world: _World, receipt: int
) -> None:
    """E-D882, R-G57: it comes back with its date, which names the month its files go to."""
    await _foreign_with_pdf(world, receipt)

    async with world.pool.connection() as conn:
        found = await capture_lookup.foreign_receipts(conn, COMPANY_RUC, _LONG_AGO)

    assert [(one.invoice_id, one.issued_on.isoformat()) for one in found] == [(receipt, "2026-10-29")]


@pytest.mark.parametrize(
    "buyer", [COMPANY_RUC, None, "", "-", "12345678"], ids=["company", "none", "empty", "dash", "DNI"]
)
async def test_the_companys_receipt_and_one_with_no_buyer_ruc_are_not_foreign(
    world: _World, receipt: int, buyer: str | None
) -> None:
    """E-D882, R-G57: only another RUC is another buyer: a boleta with none may be the company's."""
    await _delivered(world, receipt, buyer)
    await _in_inbox(world, receipt, PDF_KIND, PDF)

    assert await _found(world) == []


async def test_a_receipt_not_delivered_is_not_found(world: _World, receipt: int) -> None:
    """E-D882: a reading that still waits may change its buyer: only a delivered one is moved."""
    await _delivered(world, receipt, _OTHER_BUYER, state="MANUAL_REQUIRED")
    await _in_inbox(world, receipt, PDF_KIND, PDF)

    assert await _found(world) == []


async def test_a_cancelled_receipt_with_a_drive_file_is_found(world: _World, receipt: int) -> None:
    """E-D882: a receipt cancelled after its photo was filed early (R-5.9) keeps nothing in the tray."""
    await _delivered(world, receipt, COMPANY_RUC, state="CANCELLED")
    await _in_inbox(world, receipt, PHOTO_KIND, _PHOTO)

    assert await _found(world) == [receipt]


async def test_a_cancelled_receipt_that_gastos_still_holds_is_not_found(world: _World, receipt: int) -> None:
    """E-D882: while a row of Gastos stands for it, the refresh of that row decides, not this pass."""
    await _delivered(world, receipt, COMPANY_RUC, state="CANCELLED")
    await _in_inbox(world, receipt, PHOTO_KIND, _PHOTO)
    async with world.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO expenses_captured (capture_id, state, sender, ruc, issuer_name, kind, doc,"
            " issued_on, total, currency) VALUES (%s, 'waiting', 'x', '20000000001', 'V', 'factura',"
            " 'FF02-2830', '2026-10-29', 1, 'PEN')",
            (receipt,),
        )
        await conn.commit()

    assert await _found(world) == []


@pytest.mark.parametrize("tipo", ["07", "08"], ids=["credit note", "debit note"])
async def test_a_delivered_note_of_the_company_is_found(world: _World, receipt: int, tipo: str) -> None:
    """E-D882: a document no expense is backed by never enters Gastos, so its files are moved."""
    await _delivered(world, receipt, COMPANY_RUC)
    async with world.pool.connection() as conn:
        await conn.execute("UPDATE invoices SET tipo = %s WHERE id = %s", (tipo, receipt))
        await conn.commit()
    await _in_inbox(world, receipt, PDF_KIND, PDF)

    assert await _found(world) == [receipt]


async def test_a_receipt_with_no_drive_file_is_not_found(world: _World, receipt: int) -> None:
    """E-D882: capture uploaded nothing for it, so nothing of it is in the tray."""
    await _delivered(world, receipt, _OTHER_BUYER)

    assert await _found(world) == []


async def test_a_receipt_older_than_the_start_is_not_found(world: _World, receipt: int) -> None:
    """E-D882, R-G57: what capture received before Gastos started taking receipts is left as it is."""
    await _foreign_with_pdf(world, receipt)

    assert await _found(world, since=datetime.now(UTC) + timedelta(days=1)) == []


async def test_the_pass_moves_a_foreign_receipts_files_and_records_it(world: _World, receipt: int) -> None:
    """E-D882, R-G57: the PDF and the photo go to the month's 00_No es gasto, ids kept, nothing binned."""
    pdf_id = await _foreign_with_pdf(world, receipt)
    photo_id = await _in_inbox(world, receipt, PHOTO_KIND, _PHOTO)

    await _pass(world)

    target = world.folders.mkdir(_NO_EXPENSE)
    assert {world.folders.folder_of(pdf_id), world.folders.folder_of(photo_id)} == {target}
    assert _files(world, _INBOX) == {}
    assert world.folders.trashed == []
    assert "put_file" not in _drive_calls(world)
    assert await _recorded(world, receipt)
    assert await _found(world) == []


@pytest.mark.parametrize("cancelled", [True, False], ids=["cancelled, no date", "credit note"])
async def test_the_pass_moves_a_cancelled_or_note_receipts_files_and_records_it(
    world: _World, receipt: int, cancelled: bool
) -> None:
    """E-D882: the leftovers go to 00_No es gasto too; no date falls back to the day it was received."""
    await _delivered(world, receipt, COMPANY_RUC, state="CANCELLED" if cancelled else "DONE")
    async with world.pool.connection() as conn:
        await conn.execute(
            "UPDATE invoices SET tipo = %s, fecha = %s WHERE id = %s",
            ("01" if cancelled else "07", None if cancelled else "2026-10-29", receipt),
        )
        await conn.commit()
    file_id = await _in_inbox(world, receipt, PDF_KIND, PDF)
    if cancelled:
        async with world.pool.connection() as conn:
            found = await capture_lookup.foreign_receipts(conn, COMPANY_RUC, _LONG_AGO)
        assert [one.issued_on for one in found] == [found[0].issued_on]  # a date, not None

    await _pass(world)

    if not cancelled:
        assert world.folders.folder_of(file_id) == world.folders.mkdir(_NO_EXPENSE)
    assert _files(world, _INBOX) == {}
    assert await _recorded(world, receipt)


async def test_a_delivered_receipt_with_no_type_is_not_found(world: _World, receipt: int) -> None:
    """E-D882: a NULL type is not "a kind no expense is backed by"."""
    await _delivered(world, receipt, COMPANY_RUC)
    async with world.pool.connection() as conn:
        await conn.execute("UPDATE invoices SET tipo = NULL WHERE id = %s", (receipt,))
        await conn.commit()
    await _in_inbox(world, receipt, PDF_KIND, PDF)

    assert await _found(world) == []


async def test_a_second_pass_moves_nothing(world: _World, receipt: int) -> None:
    """E-D882: a recorded receipt is not read again: Drive is not called for it."""
    await _foreign_with_pdf(world, receipt)
    await _pass(world)
    world.folders.calls.clear()

    await _pass(world)

    assert _drive_calls(world) == []
    assert _files(world, _NO_EXPENSE) == {_PDF_NAME: PDF}


@pytest.mark.parametrize("buyer", [COMPANY_RUC, None], ids=["company", "no buyer RUC"])
async def test_the_pass_leaves_a_receipt_that_is_not_foreign_in_the_tray(
    world: _World, receipt: int, buyer: str | None
) -> None:
    """E-D882, R-G57: the company's receipt, and a boleta with no buyer RUC, stay where they are."""
    await _delivered(world, receipt, buyer)
    pdf_id = await _in_inbox(world, receipt, PDF_KIND, PDF)

    await _pass(world)

    assert world.folders.folder_of(pdf_id) == world.folders.mkdir(_INBOX)
    assert "move_file" not in _drive_calls(world)
    assert not await _recorded(world, receipt)


@pytest.mark.parametrize("error", [StorageUnavailable, SignInNeeded], ids=["Drive down", "sign-in needed"])
async def test_a_move_that_fails_is_not_recorded_and_a_later_pass_completes_it(
    world: _World, receipt: int, error: type[StorageUnavailable]
) -> None:
    """E-D882: the task is degraded, the receipt stays unrecorded, and the next pass moves its file."""
    pdf_id = await _foreign_with_pdf(world, receipt)
    world.folders.fail("move_file", 1, error)

    with pytest.raises(TaskDegraded):
        await _pass(world)
    assert not await _recorded(world, receipt)
    assert _files(world, _INBOX) == {_PDF_NAME: PDF}

    await _pass(world)

    assert world.folders.folder_of(pdf_id) == world.folders.mkdir(_NO_EXPENSE)
    assert await _recorded(world, receipt)


async def test_a_file_another_account_uploaded_is_left_and_the_receipt_recorded(
    world: _World, receipt: int
) -> None:
    """E-D882: Gastos moves only what its own account uploaded; nothing is left to try again."""
    await _delivered(world, receipt, _OTHER_BUYER)
    await _in_inbox(world, receipt, PDF_KIND, PDF, account="invoices_b")

    await _pass(world)

    assert _files(world, _INBOX) == {_PDF_NAME: PDF}
    assert _drive_calls(world) == []
    assert await _recorded(world, receipt)


async def test_a_file_that_is_an_expenses_document_is_not_moved(world: _World, receipt: int) -> None:
    """E-D882, R-G20: a person filed its PDF on an expense by hand: that file is the expense's now."""
    pdf_id = await _foreign_with_pdf(world, receipt)
    folder = world.folders.mkdir(_OTHER_FOLDER)
    await world.folders.move_file(pdf_id, folder, _FILED_NAME)
    async with world.pool.connection() as conn:
        await add_party(conn, VENDOR, ruc=RUC)
        await conn.commit()
    await _vendor_expense(world, doc=None)
    async with world.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO expenses_documents"
            " (expense_id, kind, expected, file_id, file_name, created_by, created_at)"
            " SELECT id, 'invoice', false, %s, %s, %s, %s FROM expenses_expenses",
            (pdf_id, _FILED_NAME, OWNER, NOW),
        )
        await conn.commit()
    world.folders.calls.clear()

    await _pass(world)

    assert world.folders.folder_of(pdf_id) == folder
    assert "move_file" not in _drive_calls(world)
    assert await _recorded(world, receipt)


async def test_a_cancelled_receipt_does_not_move_a_file_a_live_receipt_also_lists(
    world: _World, receipt: int
) -> None:
    """E-D882: a resent photo reuses the tray's file, so a cancelled duplicate must not take it away."""
    await _delivered(world, receipt, COMPANY_RUC, state="CANCELLED")
    photo_id = await _in_inbox(world, receipt, PHOTO_KIND, _PHOTO)
    async with world.pool.connection() as conn:
        live = await create_invoice(conn, OWNER, "telegram")
        await conn.execute(
            "INSERT INTO capture_drive_files"
            " (invoice_id, kind, position, account, file_id, name, sha256, folder_id)"
            " SELECT %s, kind, position, account, file_id, name, sha256, folder_id"
            " FROM capture_drive_files WHERE invoice_id = %s",
            (live, receipt),
        )
        await conn.commit()
    try:
        await _pass(world)
        assert "move_file" not in _drive_calls(world)
        assert world.folders.folder_of(photo_id) == world.folders.mkdir(_INBOX)
    finally:
        async with world.pool.connection() as conn:
            await conn.execute("DELETE FROM capture_drive_files WHERE invoice_id = %s", (live,))
            await conn.execute("DELETE FROM invoices WHERE id = %s", (live,))
            await conn.commit()


async def test_a_cancelled_receipt_with_a_failed_sibling_moves_the_shared_file(
    world: _World, receipt: int
) -> None:
    """E-D882: a failed sibling never takes the file away, so the cancelled receipt moves it."""
    await _delivered(world, receipt, COMPANY_RUC, state="CANCELLED")
    photo_id = await _in_inbox(world, receipt, PHOTO_KIND, _PHOTO)
    async with world.pool.connection() as conn:
        live = await create_invoice(conn, OWNER, "telegram")
        await conn.execute("UPDATE invoices SET state = 'FAILED' WHERE id = %s", (live,))
        await conn.execute(
            "INSERT INTO capture_drive_files"
            " (invoice_id, kind, position, account, file_id, name, sha256, folder_id)"
            " SELECT %s, kind, position, account, file_id, name, sha256, folder_id"
            " FROM capture_drive_files WHERE invoice_id = %s",
            (live, receipt),
        )
        await conn.commit()
    try:
        await _pass(world)
        assert world.folders.folder_of(photo_id) != world.folders.mkdir(_INBOX)
    finally:
        async with world.pool.connection() as conn:
            await conn.execute("DELETE FROM capture_drive_files WHERE invoice_id = %s", (live,))
            await conn.execute("DELETE FROM invoices WHERE id = %s", (live,))
            await conn.commit()
