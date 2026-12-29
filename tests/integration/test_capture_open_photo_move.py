"""The opening of a captured receipt moves its photos and XML with the invoice (E-D882, R-G10, D260).

Real Postgres and the fake Drive.
"""

# ruff: noqa: F811  # pytest passes the imported fixtures by their parameter name

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest

from integration.test_capture_open_move import (  # noqa: F401  _clean is autouse once imported
    _INBOX,
    _OWN_ACCOUNT,
    _PHOTO,
    _clean,
    _keep,
    _open,
    _uploads,
    receipt,
    world,
)
from integration.test_expenses_capture_open import DOC, OWNER, PDF, _ready, _World
from invoicebot.kernel.capture_lookup import PDF_KIND, PHOTO_KIND, XML_KIND
from invoicebot.kernel.storage import SignInNeeded, StorageRefused, StorageUnavailable
from invoicebot.modules.expenses import api, capture_store, expenses, names, rights

pytestmark = pytest.mark.asyncio(loop_scope="session")

_READER = f"2026-10-29_{DOC}"
_INVOICE_NAME = f"Factura_{DOC}.pdf"
_PHOTO_NAME = f"Foto_{DOC}.jpg"
_SECOND = b"\xff\xd8\xff second photo"
_XML = b"<Invoice/>"
_MIMES = {PDF_KIND: "application/pdf", PHOTO_KIND: "image/jpeg", XML_KIND: "application/xml"}


async def _in_inbox(
    world: _World,
    invoice_id: int,
    kind: str,
    data: bytes,
    *,
    position: int = 0,
    account: str = _OWN_ACCOUNT,
) -> str:
    """Put one of the reader's files in the month's inbox, with capture's row of it; return its Drive id."""
    ext = "jpg" if kind == PHOTO_KIND else kind
    name = f"{_READER}{'' if position == 0 else f'_{position + 1}'}.{ext}"
    inbox = world.folders.mkdir(_INBOX)
    file_id = await world.folders.put_file(inbox, name, data, _MIMES[kind])
    async with world.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO capture_drive_files"
            " (invoice_id, kind, position, account, file_id, name, sha256, folder_id)"
            " VALUES (%s, %s, %s, %s, %s, %s, 'abc', %s)",
            (invoice_id, kind, position, account, file_id, name, inbox),
        )
        await conn.commit()
    world.folders.calls.clear()
    return file_id


async def _filed(world: _World) -> tuple[dict[str, bytes], list[tuple[str, str | None, str | None]]]:
    """The files of the one expense's folder, and the kind, label and Drive id of each of its documents."""
    [expense] = await world.expenses()
    assert expense.folder_id is not None
    async with world.pool.connection() as conn:
        documents = await expenses.documents(conn, expense.id)
    filed = [(d.kind, d.label, d.file_id) for d in documents if d.file_id is not None]
    return world.folders.files_in(expense.folder_id), sorted(filed)


async def _invoice_state(world: _World) -> str:
    [expense] = await world.expenses()
    return expense.invoice_state


async def test_the_photo_moves_with_the_pdf(world: _World, receipt: int) -> None:
    """E-D882, R-G10: the inbox photo itself sits beside the invoice as ``Foto_…jpg``; it stays filed."""
    await _ready(world, copy=False, invoice_id=receipt)
    pdf_id = await _in_inbox(world, receipt, PDF_KIND, PDF)
    photo_id = await _in_inbox(world, receipt, PHOTO_KIND, _PHOTO)

    sent = await _open(world, receipt)

    assert await _filed(world) == (
        {_INVOICE_NAME: PDF, _PHOTO_NAME: _PHOTO},
        sorted([("invoice", None, pdf_id), ("other", names.PHOTO_LABEL, photo_id)]),
    )
    assert world.folders.files_in(world.folders.mkdir(_INBOX)) == {}
    assert _uploads(world) == 0
    assert await _invoice_state(world) == "filed"
    assert sent[0] == "GA-617"


async def test_a_second_photo_is_numbered_2(world: _World, receipt: int) -> None:
    """R-G10: the receipt's second photo is ``Foto_…_2.jpg``, each under its own Drive id."""
    await _ready(world, copy=False, invoice_id=receipt)
    await _in_inbox(world, receipt, PDF_KIND, PDF)
    first = await _in_inbox(world, receipt, PHOTO_KIND, _PHOTO)
    second = await _in_inbox(world, receipt, PHOTO_KIND, _SECOND, position=1)

    await _open(world, receipt)

    files, documents = await _filed(world)
    assert files == {_INVOICE_NAME: PDF, _PHOTO_NAME: _PHOTO, f"Foto_{DOC}_2.jpg": _SECOND}
    assert [file_id for kind, _, file_id in documents if kind == "other"] == sorted([first, second])
    assert _uploads(world) == 0


async def test_a_photo_only_receipt_moves_its_photo_and_keeps_the_invoice_missing(
    world: _World, receipt: int
) -> None:
    """E-D882, D260: the photo is moved, not uploaded from Gastos's copy; the invoice stays missing."""
    await _ready(world, copy=False, invoice_id=receipt)
    _keep(world, receipt, "capture.jpg", _PHOTO)
    photo_id = await _in_inbox(world, receipt, PHOTO_KIND, _PHOTO)

    sent = await _open(world, receipt)

    assert await _filed(world) == ({_PHOTO_NAME: _PHOTO}, [("other", names.PHOTO_LABEL, photo_id)])
    assert _uploads(world) == 0
    assert await _invoice_state(world) == "missing"
    assert sent[0] == "GA-713"


async def test_a_pdf_filed_later_over_a_photo_only_receipt_leaves_both_moved(
    world: _World, receipt: int
) -> None:
    """E-D882, D260: the PDF joins the photo in the expense folder; the photo is not filed a second time."""
    await _ready(world, copy=False, invoice_id=receipt)
    _keep(world, receipt, "capture.jpg", _PHOTO)
    photo_id = await _in_inbox(world, receipt, PHOTO_KIND, _PHOTO)
    await _open(world, receipt)
    pdf_id = await _in_inbox(world, receipt, PDF_KIND, PDF)
    async with world.pool.connection() as conn:
        # As when the opening's message had not been sent yet: the receipt is still ``opened``.
        row = await capture_store.get(conn, receipt)
        assert row is not None
        await capture_store.save(conn, replace(row, state="opened"))
        await conn.commit()

    await _open(world, receipt)

    assert await _filed(world) == (
        {_INVOICE_NAME: PDF, _PHOTO_NAME: _PHOTO},
        sorted([("invoice", None, pdf_id), ("other", names.PHOTO_LABEL, photo_id)]),
    )
    assert _uploads(world) == 0
    assert await _invoice_state(world) == "filed"


async def test_a_photo_gone_from_drive_with_no_copy_is_left_out(world: _World, receipt: int) -> None:
    """E-D882: a photo whose file is gone is dropped quietly; the invoice is filed all the same."""
    await _ready(world, copy=False, invoice_id=receipt)
    pdf_id = await _in_inbox(world, receipt, PDF_KIND, PDF)
    await world.folders.trash_file(await _in_inbox(world, receipt, PHOTO_KIND, _PHOTO))

    sent = await _open(world, receipt)

    assert await _filed(world) == ({_INVOICE_NAME: PDF}, [("invoice", None, pdf_id)])
    assert sent[0] == "GA-617"


async def test_a_photo_drive_refuses_to_move_does_not_undo_the_invoice(
    world: _World, receipt: int, caplog: pytest.LogCaptureFixture
) -> None:
    """E-D882: a refused move of the photo is logged and skipped; the invoice filed with it stays."""
    await _ready(world, copy=False, invoice_id=receipt)
    _keep(world, receipt, "capture.pdf", PDF)  # uploaded, so the photo's move is the first one
    await _in_inbox(world, receipt, PHOTO_KIND, _PHOTO)
    world.folders.fail("move_file", error=StorageRefused)

    with caplog.at_level("WARNING"):
        sent = await _open(world, receipt)

    files, documents = await _filed(world)
    assert files == {_INVOICE_NAME: PDF}
    assert [kind for kind, _, _ in documents] == ["invoice"]
    assert world.folders.files_in(world.folders.mkdir(_INBOX)) == {f"{_READER}.jpg": _PHOTO}
    assert f"receipt {receipt}: Drive refused 1 of its files" in caplog.text
    assert sent[0] == "GA-617"


@pytest.mark.parametrize("error", [SignInNeeded, StorageUnavailable])
async def test_a_photo_move_that_a_retry_may_fix_is_raised_and_the_next_run_files_both(
    world: _World, receipt: int, error: type[StorageUnavailable]
) -> None:
    """E-D882: the failure undoes that run's filing; the next one files the invoice and the photo once."""
    await _ready(world, copy=False, invoice_id=receipt)
    _keep(world, receipt, "capture.pdf", PDF)
    photo_id = await _in_inbox(world, receipt, PHOTO_KIND, _PHOTO)
    world.folders.fail("move_file", error=error)

    with pytest.raises(error):
        await _open(world, receipt)
    assert await _invoice_state(world) == "missing"
    await _open(world, receipt)

    files, documents = await _filed(world)
    assert files == {_INVOICE_NAME: PDF, _PHOTO_NAME: _PHOTO}
    assert [(kind, file_id) for kind, _, file_id in documents if kind == "other"] == [("other", photo_id)]
    assert _uploads(world) == 1


async def test_a_photo_only_receipt_whose_drive_photo_is_gone_uploads_the_copy_once(
    world: _World, receipt: int
) -> None:
    """E-D882, D260: Gastos's copy stands in for the gone file, under the photo's name; a re-run adds none."""
    await _ready(world, copy=False, invoice_id=receipt)
    _keep(world, receipt, "capture.jpg", _PHOTO)
    await world.folders.trash_file(await _in_inbox(world, receipt, PHOTO_KIND, _PHOTO))

    await _open(world, receipt)
    async with world.pool.connection() as conn:
        row = await capture_store.get(conn, receipt)
        assert row is not None
        await capture_store.save(conn, replace(row, state="opened"))
        await conn.commit()
    await _open(world, receipt)

    files, documents = await _filed(world)
    assert files == {_PHOTO_NAME: _PHOTO}
    assert [(kind, label) for kind, label, _ in documents] == [("other", names.PHOTO_LABEL)]
    assert _uploads(world) == 1


async def test_a_photo_of_another_account_is_not_moved(world: _World, receipt: int) -> None:
    """E-D882: only a file Gastos' own Google account uploaded is moved; the other stays in the inbox."""
    await _ready(world, copy=False, invoice_id=receipt)
    await _in_inbox(world, receipt, PDF_KIND, PDF)
    await _in_inbox(world, receipt, PHOTO_KIND, _PHOTO, account="invoices_b")

    await _open(world, receipt)

    files, _ = await _filed(world)
    assert files == {_INVOICE_NAME: PDF}
    assert world.folders.files_in(world.folders.mkdir(_INBOX)) == {f"{_READER}.jpg": _PHOTO}


async def test_the_xml_moves_under_its_own_name(world: _World, receipt: int) -> None:
    """E-D882: an XML the reader filed goes with the invoice and keeps its name and its Drive id."""
    await _ready(world, copy=False, invoice_id=receipt)
    await _in_inbox(world, receipt, PDF_KIND, PDF)
    xml_id = await _in_inbox(world, receipt, XML_KIND, _XML)

    await _open(world, receipt)

    files, documents = await _filed(world)
    assert files == {_INVOICE_NAME: PDF, f"{_READER}.xml": _XML}
    assert [(label, file_id) for kind, label, file_id in documents if kind == "other"] == [
        (names.clean_label(_READER), xml_id)
    ]
    assert _uploads(world) == 0


async def test_an_invoice_takes_no_name_from_the_caller(world: _World, receipt: int) -> None:
    """R-G14: an invoice is named after its document; a ``file_name`` for one is refused before Drive."""
    await _ready(world, copy=False, invoice_id=receipt)
    await _open(world, receipt)
    [expense] = await world.expenses()
    world.folders.calls.clear()

    async with world.pool.connection() as conn:
        with pytest.raises(ValueError, match="named after its document"):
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
                invoice=("factura", DOC, Decimal("112.80"), "PEN"),
                now=world.task.now(),
                file_name="Otro.pdf",
            )
    assert world.folders.calls == []
