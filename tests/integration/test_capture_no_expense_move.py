"""The files of a receipt that is no expense go to ``00_No es gasto``, with a retry (E-D882, R-G68).

Real Postgres and the fake Drive.
"""

# ruff: noqa: F811  # pytest passes the imported fixtures by their parameter name

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

import pytest

from integration.catalog_db import COMPANY_RUC
from integration.test_capture_open_move import (  # noqa: F401  _clean is autouse once imported
    _INBOX,
    _MONTH,
    _OWN_ACCOUNT,
    _PHOTO,
    _clean,
    receipt,
    world,
)
from integration.test_capture_open_photo_move import _in_inbox
from integration.test_expenses_capture_open import DOC, OWNER, PDF, RUC, _ready, _vendor_expense, _World
from invoicebot.kernel.capture_lookup import PDF_KIND, PHOTO_KIND
from invoicebot.kernel.registry import TaskDegraded
from invoicebot.modules.expenses import capture_store, capture_task

pytestmark = pytest.mark.asyncio(loop_scope="session")

_NO_EXPENSE = f"{_MONTH}/00_No es gasto"
_PDF_NAME = f"2026-10-29_{DOC}.pdf"
_PHOTO_NAME = f"2026-10-29_{DOC}.jpg"
#: The receipt as a person's "No es un gasto" leaves it.
_DROPPED: dict[str, Any] = {"state": "dropped", "line": None}


async def _pass(world: _World) -> None:
    """Run the capture task once: its last pass moves the files of the marked receipts."""
    await capture_task.run(replace(world.env, company_ruc=COMPANY_RUC), world.task)


async def _marked(world: _World, invoice_id: int) -> bool:
    async with world.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT pending_move FROM expenses_captured WHERE capture_id = %s", (invoice_id,)
        )
        [(marked,)] = await cur.fetchall()
    return bool(marked)


async def _save(world: _World, invoice_id: int, **changes: Any) -> None:
    """Save the receipt again with ``changes``, as a tap or the task does."""
    async with world.pool.connection() as conn:
        row = await capture_store.get(conn, invoice_id)
        assert row is not None
        await capture_store.save(conn, replace(row, **changes))
        await conn.commit()


def _files(world: _World, path: str) -> dict[str, bytes]:
    return world.folders.files_in(world.folders.mkdir(path))


def _drive_calls(world: _World) -> list[str]:
    return [method for method, _ in world.folders.calls]


async def test_a_receipt_that_becomes_dropped_is_marked(world: _World, receipt: int) -> None:
    """E-D882, R-G68: the tap's save marks the row; one that only waits is not marked."""
    await _ready(world, copy=False, invoice_id=receipt, state="waiting", line=None)
    assert not await _marked(world, receipt)

    await _save(world, receipt, state="dropped")

    assert await _marked(world, receipt)


async def test_a_receipt_taken_as_dropped_is_marked(world: _World, receipt: int) -> None:
    """E-D882, R-G68: a receipt of a remembered vendor is saved dropped at once, and marked."""
    await _ready(world, copy=False, invoice_id=receipt, **_DROPPED)

    assert await _marked(world, receipt)


async def test_dropping_a_vendors_open_receipts_marks_each(world: _World, receipt: int) -> None:
    """E-D882, R-G68: "Ninguno es un gasto" drops the open receipts of the vendor, marked."""
    await _ready(world, copy=False, invoice_id=receipt, state="waiting", line=None)
    async with world.pool.connection() as conn:
        await capture_store.drop_open(conn, RUC, OWNER)
        await conn.commit()

    assert await _marked(world, receipt)


async def test_a_receipt_no_longer_dropped_loses_its_mark(world: _World, receipt: int) -> None:
    """E-D882: a receipt set waiting again before its files moved owes no move to 00_No es gasto."""
    await _ready(world, copy=False, invoice_id=receipt, **_DROPPED)

    await _save(world, receipt, state="waiting")

    assert not await _marked(world, receipt)


async def test_the_pass_moves_the_files_and_clears_the_mark(world: _World, receipt: int) -> None:
    """E-D882: the PDF and the photo go to the month's 00_No es gasto, names and ids kept."""
    await _ready(world, copy=False, invoice_id=receipt, **_DROPPED)
    pdf_id = await _in_inbox(world, receipt, PDF_KIND, PDF)
    photo_id = await _in_inbox(world, receipt, PHOTO_KIND, _PHOTO)

    await _pass(world)

    target = world.folders.mkdir(_NO_EXPENSE)
    assert world.folders.files_in(target) == {_PDF_NAME: PDF, _PHOTO_NAME: _PHOTO}
    assert {world.folders.folder_of(pdf_id), world.folders.folder_of(photo_id)} == {target}
    assert _files(world, _INBOX) == {}
    assert "put_file" not in _drive_calls(world)
    assert not await _marked(world, receipt)
    async with world.pool.connection() as conn:
        row = await capture_store.get(conn, receipt)
    assert row is not None
    assert row.state == "dropped"


async def test_the_pass_moves_nothing_while_a_filing_holds_the_module_lock(
    world: _World, receipt: int
) -> None:
    """R-G11, R-G20, E-D882: the search files a PDF under the module lock, so the pass waits for it."""
    await _ready(world, copy=False, invoice_id=receipt, **_DROPPED)
    await _in_inbox(world, receipt, PDF_KIND, PDF)
    env = replace(world.env, company_ruc=COMPANY_RUC)

    async with env.lock:
        running = asyncio.create_task(capture_task._move_no_expense(env, world.task))
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.shield(running), timeout=0.3)
        assert _files(world, _INBOX) == {_PDF_NAME: PDF}
    assert await running == []

    assert _files(world, _NO_EXPENSE) == {_PDF_NAME: PDF}
    assert not await _marked(world, receipt)


async def test_a_saved_again_dropped_receipt_is_not_marked_again(world: _World, receipt: int) -> None:
    """E-D882: once its files moved, saving the dropped row again owes no second move."""
    await _ready(world, copy=False, invoice_id=receipt, **_DROPPED)
    await _pass(world)

    await _save(world, receipt, told="GA-634")

    assert not await _marked(world, receipt)


async def test_a_failed_move_keeps_the_mark_and_a_later_pass_completes_it(
    world: _World, receipt: int
) -> None:
    """E-D882: Drive fails in a way a retry may fix: the mark stays and the next pass moves the files.

    A move Drive refuses is in ``test_capture_leftover_move.py``: that file is left and the mark cleared.
    """
    await _ready(world, copy=False, invoice_id=receipt, **_DROPPED)
    await _in_inbox(world, receipt, PDF_KIND, PDF)
    await _in_inbox(world, receipt, PHOTO_KIND, _PHOTO)
    world.folders.fail("move_file", 1)

    with pytest.raises(TaskDegraded):
        await _pass(world)
    assert await _marked(world, receipt)
    assert _files(world, _NO_EXPENSE) == {}

    await _pass(world)

    assert _files(world, _NO_EXPENSE) == {_PDF_NAME: PDF, _PHOTO_NAME: _PHOTO}
    assert _files(world, _INBOX) == {}
    assert not await _marked(world, receipt)


async def test_a_pass_that_stopped_halfway_is_completed(world: _World, receipt: int) -> None:
    """E-D882: the PDF moved before Drive failed: the next pass leaves it and moves the photo."""
    await _ready(world, copy=False, invoice_id=receipt, **_DROPPED)
    pdf_id = await _in_inbox(world, receipt, PDF_KIND, PDF)
    await _in_inbox(world, receipt, PHOTO_KIND, _PHOTO)
    await world.folders.move_file(pdf_id, world.folders.mkdir(_NO_EXPENSE), _PDF_NAME)

    await _pass(world)

    assert _files(world, _NO_EXPENSE) == {_PDF_NAME: PDF, _PHOTO_NAME: _PHOTO}
    assert not await _marked(world, receipt)


async def test_a_file_that_is_gone_clears_the_mark(world: _World, receipt: int) -> None:
    """E-D882: nothing is left to move of a file in the bin; the other file still moves."""
    await _ready(world, copy=False, invoice_id=receipt, **_DROPPED)
    pdf_id = await _in_inbox(world, receipt, PDF_KIND, PDF)
    await _in_inbox(world, receipt, PHOTO_KIND, _PHOTO)
    await world.folders.trash_file(pdf_id)

    await _pass(world)

    assert _files(world, _NO_EXPENSE) == {_PHOTO_NAME: _PHOTO}
    assert not await _marked(world, receipt)


async def test_another_accounts_file_is_left_alone(world: _World, receipt: int) -> None:
    """E-D882, R-G10: only a file Gastos' own account uploaded is moved; Drive is not called."""
    await _ready(world, copy=False, invoice_id=receipt, **_DROPPED)
    await _in_inbox(world, receipt, PDF_KIND, PDF, account="invoices_b")

    await _pass(world)

    assert _drive_calls(world) == []
    assert _files(world, _INBOX) == {_PDF_NAME: PDF}
    assert not await _marked(world, receipt)


async def test_a_receipt_with_no_drive_file_only_loses_its_mark(world: _World, receipt: int) -> None:
    """E-D882: the reader uploaded nothing for it: no Drive call, no folder made."""
    await _ready(world, copy=False, invoice_id=receipt, **_DROPPED)
    world.folders.calls.clear()

    await _pass(world)

    assert _drive_calls(world) == []
    assert not await _marked(world, receipt)


async def test_a_file_an_expenses_document_holds_stays_where_it_is(world: _World, receipt: int) -> None:
    """E-D882: a moved file keeps its id, so the expense's file is not taken out of its folder."""
    await _ready(world, copy=False, invoice_id=receipt, **_DROPPED)
    pdf_id = await _in_inbox(world, receipt, PDF_KIND, PDF)
    await _vendor_expense(world, doc=DOC)
    async with world.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO expenses_documents (expense_id, kind, expected, file_id, file_name, created_by, "
            "created_at) SELECT id, 'invoice', false, %s, 'Factura.pdf', 'x', now() FROM expenses_expenses",
            (pdf_id,),
        )
        await conn.commit()

    await _pass(world)

    assert _drive_calls(world) == []
    assert _files(world, _INBOX) == {_PDF_NAME: PDF}
    assert not await _marked(world, receipt)


async def test_a_name_another_file_holds_is_not_overwritten(world: _World, receipt: int) -> None:
    """E-D882, E-D122: the moved file takes the next free name beside a different file of its name."""
    await _ready(world, copy=False, invoice_id=receipt, **_DROPPED)
    await _in_inbox(world, receipt, PDF_KIND, PDF)
    target = world.folders.mkdir(_NO_EXPENSE)
    await world.folders.put_file(target, _PDF_NAME, b"%PDF another", "application/pdf")

    await _pass(world)

    assert world.folders.files_in(target) == {
        _PDF_NAME: b"%PDF another",
        f"2026-10-29_{DOC}_02.pdf": PDF,
    }
