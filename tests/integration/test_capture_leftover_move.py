"""A receipt's files left over in the tray go to ``00_No es gasto`` (E-D882, R-G57, R-G68).

A receipt closed as ``known``, one whose expense has its invoice from elsewhere, a dropped one taken
again, a move Drive refuses, and the file that is an expense's own document. Real Postgres and the fake
Drive.
"""

# ruff: noqa: F811  # pytest passes the imported fixtures by their parameter name

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import replace
from decimal import Decimal
from typing import Any

import pytest

from integration.test_capture_no_expense_move import (
    _DROPPED,
    _NO_EXPENSE,
    _PDF_NAME,
    _PHOTO_NAME,
    _files,
    _marked,
    _pass,
    _save,
)
from integration.test_capture_open_move import (  # noqa: F401  _clean is autouse once imported
    _INBOX,
    _PHOTO,
    _clean,
    _invoice_files,
    _open,
    _uploads,
    receipt,
    world,
)
from integration.test_capture_open_photo_move import _in_inbox
from integration.test_expenses_capture_open import (
    DOC,
    LINE_KEY,
    OWNER,
    PDF,
    _ready,
    _vendor_expense,
    _World,
)
from invoicebot.kernel.capture_lookup import PDF_KIND, PHOTO_KIND
from invoicebot.kernel.registry import TaskDegraded
from invoicebot.kernel.storage import SignInNeeded, StorageRefused, StorageUnavailable
from invoicebot.modules.expenses import api, capture_store, invoices, rights
from invoicebot.modules.expenses.candidates import Candidate

pytestmark = pytest.mark.asyncio(loop_scope="session")

_FILED_NAME = f"Factura_{DOC}.pdf"
_TOTAL = Decimal("112.80")
#: The receipt as it waits for a payment, no bank line proposed.
_WAITING: dict[str, Any] = {"state": "waiting", "line": None}


async def _opened_with_nothing_filed(world: _World, invoice_id: int) -> str:
    """Open the receipt's expense with Drive down for the filing; return the id of its PDF in the tray."""
    await _ready(world, copy=False, invoice_id=invoice_id)
    pdf_id = await _in_inbox(world, invoice_id, PDF_KIND, PDF)
    world.folders.fail("move_file")
    with pytest.raises(StorageUnavailable):
        await _open(world, invoice_id)
    return pdf_id


async def _filed_by_hand(world: _World) -> None:
    """Give the receipt's own expense its invoice another way, as a person with "/gastos" does."""
    async with world.pool.connection() as conn:
        await conn.execute(
            "UPDATE expenses_expenses SET invoice_state = 'filed', invoice_doc = %s, invoice_file_id = 'x'",
            (DOC,),
        )
        await conn.commit()


async def _filed_on_another(world: _World) -> None:
    """Have another expense of the vendor hold the receipt's number: the filing is refused (R-G40)."""
    await _vendor_expense(world, doc=DOC)


@pytest.mark.parametrize("state", ["waiting", None], ids=["closed later", "taken as known"])
async def test_a_receipt_that_becomes_known_is_marked(world: _World, receipt: int, state: str | None) -> None:
    """E-D882, R-G57: ``save`` marks the row that closes as known, at take time or after it waited."""
    if state is not None:
        await _ready(world, copy=False, invoice_id=receipt, state=state, line=None)
        assert not await _marked(world, receipt)
        await _save(world, receipt, state="known")
    else:
        await _ready(world, copy=False, invoice_id=receipt, state="known", line=None)

    assert await _marked(world, receipt)


async def test_a_known_receipt_set_waiting_again_loses_its_mark(world: _World, receipt: int) -> None:
    """E-D882: a receipt that is open again owes no move to 00_No es gasto."""
    await _ready(world, copy=False, invoice_id=receipt, state="known", line=None)

    await _save(world, receipt, state="waiting")

    assert not await _marked(world, receipt)


async def test_the_file_of_a_receipt_gastos_has_by_now_goes_to_no_es_gasto(
    world: _World, receipt: int
) -> None:
    """E-D882, R-G57: the minute task closes it as known and, in the same run, moves its PDF out."""
    await _ready(world, copy=False, invoice_id=receipt, **_WAITING)
    pdf_id = await _in_inbox(world, receipt, PDF_KIND, PDF)
    await _vendor_expense(world, doc=DOC)

    await _pass(world)

    async with world.pool.connection() as conn:
        row = await capture_store.get(conn, receipt)
    assert row is not None
    assert row.state == "known"
    assert world.folders.folder_of(pdf_id) == world.folders.mkdir(_NO_EXPENSE)
    assert _files(world, _INBOX) == {}
    assert not await _marked(world, receipt)


@pytest.mark.parametrize(
    "elsewhere", [_filed_by_hand, _filed_on_another], ids=["already has its invoice", "InvoiceAlreadyFiled"]
)
async def test_the_file_of_an_invoice_filed_elsewhere_goes_to_no_es_gasto(
    world: _World,
    receipt: int,
    elsewhere: Callable[[_World], Awaitable[None]],
) -> None:
    """E-D882, R-G40: the opened receipt's PDF is not filed twice: marked, then moved out of the tray."""
    pdf_id = await _opened_with_nothing_filed(world, receipt)
    await elsewhere(world)

    await _pass(world)

    assert world.folders.folder_of(pdf_id) == world.folders.mkdir(_NO_EXPENSE)
    assert _files(world, _NO_EXPENSE) == {_PDF_NAME: PDF}
    assert _files(world, _INBOX) == {}
    assert _uploads(world) == 0
    assert not await _marked(world, receipt)


async def test_a_dropped_receipt_taken_again_and_registered_gets_its_file_back(
    world: _World, receipt: int
) -> None:
    """E-D882, R-G68: the PDF moved to 00_No es gasto moves on into the expense's folder, its id kept."""
    await _ready(world, copy=False, invoice_id=receipt, **_DROPPED)
    pdf_id = await _in_inbox(world, receipt, PDF_KIND, PDF)
    await _pass(world)
    assert _files(world, _NO_EXPENSE) == {_PDF_NAME: PDF}
    # Taken again: the row is forgotten and saved anew, as ``capture_take`` does; then a person registers it.
    async with world.pool.connection() as conn:
        row = await capture_store.get(conn, receipt)
        assert row is not None
        await capture_store.delete(conn, receipt)
        await capture_store.save(conn, replace(row, state="ready", line=LINE_KEY))
        await conn.commit()
    world.folders.calls.clear()

    await _open(world, receipt)

    assert await _invoice_files(world) == ({_FILED_NAME: PDF}, [pdf_id])
    assert _files(world, _NO_EXPENSE) == {}
    assert _uploads(world) == 0
    assert not await _marked(world, receipt)


async def test_a_file_drive_refuses_to_move_is_left_and_the_mark_cleared(
    world: _World, receipt: int, caplog: pytest.LogCaptureFixture
) -> None:
    """E-D882: no retry moves it, so it is logged once and not tried again; the other file still moves."""
    await _ready(world, copy=False, invoice_id=receipt, **_DROPPED)
    pdf_id = await _in_inbox(world, receipt, PDF_KIND, PDF)
    await _in_inbox(world, receipt, PHOTO_KIND, _PHOTO)
    world.folders.fail("move_file", 1, StorageRefused)

    await _pass(world)

    assert _files(world, _INBOX) == {_PDF_NAME: PDF}
    assert _files(world, _NO_EXPENSE) == {_PHOTO_NAME: _PHOTO}
    assert not await _marked(world, receipt)
    assert f"Drive refused to move ['{pdf_id}']" in caplog.text
    assert _PDF_NAME not in caplog.text  # the name carries the vendor's RUC


async def test_a_sign_in_that_is_needed_keeps_the_mark(world: _World, receipt: int) -> None:
    """E-D882: nothing is wrong with the file: the task is degraded and a later pass moves it."""
    await _ready(world, copy=False, invoice_id=receipt, **_DROPPED)
    await _in_inbox(world, receipt, PDF_KIND, PDF)
    world.folders.fail("move_file", 1, SignInNeeded)

    with pytest.raises(TaskDegraded):
        await _pass(world)
    assert await _marked(world, receipt)
    assert _files(world, _INBOX) == {_PDF_NAME: PDF}

    await _pass(world)

    assert _files(world, _NO_EXPENSE) == {_PDF_NAME: PDF}
    assert not await _marked(world, receipt)


async def test_the_pdf_a_joined_expense_holds_is_not_moved_when_the_receipt_closes_as_known(
    world: _World, receipt: int
) -> None:
    """E-D882, R-G63: the receipt joined an expense and the minute task closed it as known before the
    joining's second transaction: its PDF is that expense's invoice and stays in its folder."""
    await _ready(world, copy=False, invoice_id=receipt, **_WAITING)
    pdf_id = await _in_inbox(world, receipt, PDF_KIND, PDF)
    await _vendor_expense(world, doc=None)
    [expense] = await world.expenses()
    candidate = Candidate(DOC, "factura", _TOTAL, "PEN", PDF, capture_id=receipt)
    assert await invoices.file_candidate(world.env, world.task, expense.id, candidate, person=OWNER)
    filed_in = world.folders.folder_of(pdf_id)

    await _pass(world)

    async with world.pool.connection() as conn:
        row = await capture_store.get(conn, receipt)
    assert row is not None
    assert row.state == "known"
    assert filed_in not in (None, world.folders.mkdir(_INBOX))
    assert world.folders.folder_of(pdf_id) == filed_in
    assert _files(world, _NO_EXPENSE) == {}
    assert not await _marked(world, receipt)


async def test_the_pdf_a_later_upload_reused_is_not_moved_out_of_the_expense(
    world: _World, receipt: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E-D882, E-D122: the filing moved the PDF and was rolled back; the same PDF filed by hand reuses
    that Drive file, so it is the expense's document: it stays, and only the photo leaves the tray."""
    await _ready(world, copy=False, invoice_id=receipt)
    pdf_id = await _in_inbox(world, receipt, PDF_KIND, PDF)
    await _in_inbox(world, receipt, PHOTO_KIND, _PHOTO)
    move_file = world.folders.move_file

    async def only_the_pdf(file_id: str, folder_id: str, name: str) -> str:
        if file_id != pdf_id:
            raise StorageUnavailable("Drive is down")
        return await move_file(file_id, folder_id, name)

    with monkeypatch.context() as patched:
        patched.setattr(world.folders, "move_file", only_the_pdf)
        with pytest.raises(StorageUnavailable):
            await _open(world, receipt)
    # Drive kept the move the database forgot: the PDF is out of the tray, and no document names it.
    assert _files(world, _INBOX) == {_PHOTO_NAME: _PHOTO}
    [expense] = await world.expenses()
    assert expense.invoice_state == "missing"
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
            mime="application/pdf",
            invoice=("factura", DOC, _TOTAL, "PEN"),
            now=world.task.now(),
        )
        await conn.commit()

    await _pass(world)

    assert await _invoice_files(world) == ({_FILED_NAME: PDF}, [pdf_id])
    assert _files(world, _NO_EXPENSE) == {_PHOTO_NAME: _PHOTO}
    assert not await _marked(world, receipt)
