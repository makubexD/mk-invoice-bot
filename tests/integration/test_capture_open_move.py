"""The opening of a captured receipt moves the reader's PDF into the expense folder (E-D882, R-G60, R-G65).

Real Postgres and the fake Drive.
"""

# ruff: noqa: F811  # pytest passes the imported ``world`` fixture by its parameter name

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio

from integration.expenses_fakes import SETTINGS
from integration.test_expenses_capture_open import (  # noqa: F401  _clean is autouse once imported
    DOC,
    FOLDER,
    HAND_KEY,
    OWNER,
    PDF,
    _clean,
    _hand_line,
    _ready,
    _rules,
    _World,
    world,
)
from invoicebot.kernel.capture_lookup import PDF_KIND
from invoicebot.modules.expenses import capture_open, drive, expenses
from invoicebot.store.invoices import create_invoice

pytestmark = pytest.mark.asyncio(loop_scope="session")

_MONTH = "root/2026/10/Compras - Pagos"
_INBOX = f"{_MONTH}/00_Por registrar"
_READER_NAME = f"2026-10-29_{DOC}.pdf"
_FILED_NAME = f"Factura_{DOC}.pdf"
_OWN_ACCOUNT = SETTINGS["account"]
_PHOTO = b"\xff\xd8\xff photo"
_BY_HAND: dict[str, Any] = {"paid": _hand_line("80.00"), "line": HAND_KEY, "by_hand": True}


@pytest_asyncio.fixture(loop_scope="session")
async def receipt(world: _World) -> AsyncIterator[int]:
    """A real capture invoice for the receipt, deleted afterwards with its Drive rows."""
    async with world.pool.connection() as conn:
        invoice_id = await create_invoice(conn, OWNER, "telegram")
        await conn.commit()
    yield invoice_id
    async with world.pool.connection() as conn:
        await conn.execute("DELETE FROM capture_drive_files WHERE invoice_id = %s", (invoice_id,))
        await conn.execute("DELETE FROM expenses_captured WHERE capture_id = %s", (invoice_id,))
        await conn.execute("DELETE FROM invoices WHERE id = %s", (invoice_id,))
        await conn.commit()


def _keep(world: _World, invoice_id: int, name: str, data: bytes) -> None:
    """Give Gastos its own copy of the receipt's PDF, or of its photo when ``name`` is an image."""
    source = world.env.data_dir / name
    source.write_bytes(data)
    assert drive.keep_captured(world.env.data_dir, invoice_id, source)


async def _in_inbox(world: _World, invoice_id: int, account: str = _OWN_ACCOUNT) -> str:
    """Put the reader's PDF in the month's inbox, with the row capture keeps for it; return its Drive id."""
    inbox = world.folders.mkdir(_INBOX)
    file_id = await world.folders.put_file(inbox, _READER_NAME, PDF, "application/pdf")
    async with world.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO capture_drive_files"
            " (invoice_id, kind, position, account, file_id, name, sha256, folder_id)"
            " VALUES (%s, %s, 0, %s, %s, %s, 'abc', %s)",
            (invoice_id, PDF_KIND, account, file_id, _READER_NAME, inbox),
        )
        await conn.commit()
    world.folders.calls.clear()
    return file_id


async def _open(world: _World, invoice_id: int) -> list[str | None]:
    """Open the receipt and return the texts it sent, by rule."""
    before = await world._max_outbox()
    await capture_open.open_ready(world.env, world.task, invoice_id)
    return _rules(await world._sent(before))


async def _invoice_files(world: _World) -> tuple[dict[str, bytes], list[str | None]]:
    """The files of the one expense's folder, and the Drive ids of its invoice documents."""
    [expense] = await world.expenses()
    assert expense.folder_id is not None
    async with world.pool.connection() as conn:
        documents = await expenses.documents(conn, expense.id)
    return (
        world.folders.files_in(expense.folder_id),
        [document.file_id for document in documents if document.kind == "invoice"],
    )


def _uploads(world: _World) -> int:
    return sum(method == "put_file" for method, _ in world.folders.calls)


async def _month_folders(world: _World) -> list[str]:
    month = await world.folders.children(world.folders.mkdir(_MONTH))
    return sorted(item.name for item in month)


@pytest.mark.parametrize("payment", [{}, _BY_HAND], ids=["Registrar", "Elegir el pago"])
async def test_the_opening_moves_the_readers_pdf_into_the_expense_folder(
    world: _World,
    receipt: int,
    payment: dict[str, Any],
) -> None:
    """E-D882, R-G60, R-G65: the inbox file itself, renamed, is the invoice; nothing is uploaded."""
    await _ready(world, copy=False, tapped=True, invoice_id=receipt, **payment)
    _keep(world, receipt, "capture.pdf", PDF)
    file_id = await _in_inbox(world, receipt)

    sent = await _open(world, receipt)

    assert await _invoice_files(world) == ({_FILED_NAME: PDF}, [file_id])
    assert world.folders.files_in(world.folders.mkdir(_INBOX)) == {}
    assert _uploads(world) == 0
    [expense] = await world.expenses()
    assert expense.invoice_state == "filed"
    assert sent[0] == "GA-617"


async def test_a_swept_copy_does_not_stop_the_move(world: _World, receipt: int) -> None:
    """E-D882: the Drive file alive is enough; the folder ends with its plain name and GA-617 is sent."""
    await _ready(world, copy=False, invoice_id=receipt)
    file_id = await _in_inbox(world, receipt)

    sent = await _open(world, receipt)

    assert await _invoice_files(world) == ({_FILED_NAME: PDF}, [file_id])
    assert _uploads(world) == 0
    assert await _month_folders(world) == ["00_Por registrar", FOLDER]
    [expense] = await world.expenses()
    assert (expense.invoice_state, expense.folder_suffixed) == ("filed", False)
    assert sent[0] == "GA-617"


async def test_with_no_drive_file_known_the_copy_is_uploaded_once(world: _World, receipt: int) -> None:
    """R-G60: a receipt the reader filed nowhere is filed from Gastos' copy, as before."""
    await _ready(world, copy=False, invoice_id=receipt)
    _keep(world, receipt, "capture.pdf", PDF)

    await _open(world, receipt)

    files, ids = await _invoice_files(world)
    assert files == {_FILED_NAME: PDF}
    assert len(ids) == 1
    assert _uploads(world) == 1


@pytest.mark.parametrize("account", [_OWN_ACCOUNT, "invoices_b"])
async def test_no_pdf_to_move_and_no_copy_files_the_photo(
    world: _World,
    receipt: int,
    account: str,
) -> None:
    """E-D882, D260: the reader's PDF is gone, or another account's, with no copy: the photo stands in."""
    await _ready(world, copy=False, invoice_id=receipt)
    _keep(world, receipt, "capture.jpg", _PHOTO)
    file_id = await _in_inbox(world, receipt, account)
    if account == _OWN_ACCOUNT:
        await world.folders.trash_file(file_id)

    sent = await _open(world, receipt)

    files, ids = await _invoice_files(world)
    assert list(files.values()) == [_PHOTO]
    assert ids == [None]
    [expense] = await world.expenses()
    assert expense.invoice_state == "missing"
    assert await _month_folders(world) == ["00_Por registrar", f"{FOLDER} -- FACTURA PENDIENTE"]
    assert sent[0] == "GA-713"
