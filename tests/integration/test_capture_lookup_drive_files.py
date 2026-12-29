"""E-D882: Gastos finds the Drive files capture stored for a receipt and moves one under a free name."""

from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.expenses_fakes import FakeFolders
from invoicebot.kernel.capture_lookup import (
    PDF_KIND,
    PHOTO_KIND,
    XML_KIND,
    CapturedDriveFile,
    drive_files,
)
from invoicebot.kernel.storage import FileGone
from invoicebot.modules.expenses.drive import SUBFOLDERS, move_saved

pytestmark = pytest.mark.asyncio(loop_scope="session")

_PROFILE = "capture-drive-files-test"
_ACCOUNT = "invoices_a"
_WANTED = "Factura_F001-7.pdf"
_PDF = b"%PDF-1.4 reader"
_OTHER_PDF = b"%PDF-1.4 someone else's"

type Db = AsyncConnectionPool[AsyncConnection[Any]]


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Db) -> AsyncIterator[None]:
    """Remove this module's invoices and their stored Drive files."""

    async def wipe() -> None:
        async with db_pool.connection() as conn:
            await conn.execute(
                "DELETE FROM capture_drive_files"
                " WHERE invoice_id IN (SELECT id FROM invoices WHERE profile_id = %s)",
                (_PROFILE,),
            )
            await conn.execute("DELETE FROM invoices WHERE profile_id = %s", (_PROFILE,))

    await wipe()
    yield
    await wipe()


async def _invoice(conn: AsyncConnection[Any]) -> int:
    """Insert a delivered factura and return its id."""
    cur = await conn.execute(
        "INSERT INTO invoices (profile_id, origin_channel, state, ruc_emisor, tipo, serie, numero, fecha,"
        " moneda, total) VALUES (%s, 'telegram', 'DONE', 20999999991, '01', 'F001', '7', '2026-03-01',"
        " 'PEN', 118.00) RETURNING id",
        (_PROFILE,),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def _store(conn: AsyncConnection[Any], invoice_id: int, kind: str, position: int, account: str) -> None:
    """Insert the row capture keeps for one uploaded file, named after its kind and position."""
    await conn.execute(
        "INSERT INTO capture_drive_files"
        " (invoice_id, kind, position, account, file_id, name, sha256, folder_id)"
        " VALUES (%s, %s, %s, %s, %s, %s, 'abc', 'inbox')",
        (invoice_id, kind, position, account, f"id-{kind}-{position}", f"{kind}-{position}"),
    )


async def test_drive_files_returns_rows_by_kind_then_position(db_pool: Db) -> None:
    """E-D882: every stored file comes back with its account, id, name and upload folder, in order."""
    async with db_pool.connection() as conn:
        invoice_id = await _invoice(conn)
        await _store(conn, invoice_id, PHOTO_KIND, 1, _ACCOUNT)
        await _store(conn, invoice_id, XML_KIND, 0, "invoices_b")
        await _store(conn, invoice_id, PHOTO_KIND, 0, _ACCOUNT)
        await _store(conn, invoice_id, PDF_KIND, 0, _ACCOUNT)

        found = await drive_files(conn, invoice_id)

    assert found == (
        CapturedDriveFile(PDF_KIND, 0, _ACCOUNT, "id-pdf-0", "pdf-0", "inbox"),
        CapturedDriveFile(PHOTO_KIND, 0, _ACCOUNT, "id-photo-0", "photo-0", "inbox"),
        CapturedDriveFile(PHOTO_KIND, 1, _ACCOUNT, "id-photo-1", "photo-1", "inbox"),
        CapturedDriveFile(XML_KIND, 0, "invoices_b", "id-xml-0", "xml-0", "inbox"),
    )


async def test_drive_files_unknown_invoice_returns_none(db_pool: Db) -> None:
    """E-D882: an invoice capture stored no Drive file for has none, and another invoice's rows stay out."""
    async with db_pool.connection() as conn:
        other = await _invoice(conn)
        await _store(conn, other, PDF_KIND, 0, _ACCOUNT)
        without_files = await _invoice(conn)

        assert await drive_files(conn, without_files) == ()
        assert await drive_files(conn, -1) == ()


async def _inbox_file(folders: FakeFolders) -> tuple[str, str, str]:
    """Seed the reader's PDF in the inbox; return the inbox id, an expense folder's id and the file's id."""
    inbox = folders.mkdir("root/00_Por registrar")
    expense = folders.mkdir("root/01_Comida_Tienda")
    file_id = await folders.put_file(inbox, "20999999991_F001-7.pdf", _PDF, "application/pdf")
    return inbox, expense, file_id


async def test_move_saved_free_name_moves_and_renames() -> None:
    """E-D882: the reader's file leaves the inbox and sits in the expense folder under the wanted name."""
    folders = FakeFolders()
    inbox, expense, file_id = await _inbox_file(folders)

    name = await move_saved(folders, expense, "invoice", file_id, _WANTED)

    assert name == _WANTED
    assert folders.files_in(expense) == {_WANTED: _PDF}
    assert folders.files_in(inbox) == {}
    moved = await folders.child(expense, _WANTED)
    assert moved is not None
    assert moved.id == file_id
    assert [method for method, _args in folders.calls].count("put_file") == 1  # the seeding, no upload


@pytest.mark.parametrize(
    ("taken", "expected"),
    [
        ((_WANTED,), "Factura_F001-7_02.pdf"),
        ((_WANTED, "Factura_F001-7_02.pdf"), "Factura_F001-7_03.pdf"),
    ],
)
async def test_move_saved_name_taken_by_another_file_takes_next(
    taken: tuple[str, ...], expected: str
) -> None:
    """E-D122: a different file holding the wanted name is kept; the moved file takes ``_02`` onwards."""
    folders = FakeFolders()
    _inbox, expense, file_id = await _inbox_file(folders)
    for held in taken:
        await folders.put_file(expense, held, _OTHER_PDF, "application/pdf")

    name = await move_saved(folders, expense, "invoice", file_id, _WANTED)

    assert name == expected
    assert folders.files_in(expense) == dict.fromkeys(taken, _OTHER_PDF) | {expected: _PDF}


@pytest.mark.parametrize("taken", [(), (_WANTED,)])
async def test_move_saved_same_file_already_moved_changes_nothing(taken: tuple[str, ...]) -> None:
    """E-D882: a repeated move finds its own file, under ``_02`` too, and leaves the folder as it is."""
    folders = FakeFolders()
    _inbox, expense, file_id = await _inbox_file(folders)
    for held in taken:
        await folders.put_file(expense, held, _OTHER_PDF, "application/pdf")
    first = await move_saved(folders, expense, "invoice", file_id, _WANTED)
    after_first = folders.files_in(expense)

    again = await move_saved(folders, expense, "invoice", file_id, _WANTED)

    assert again == first
    assert folders.files_in(expense) == after_first


async def test_move_saved_file_gone_raises() -> None:
    """E-D882: a file that is not in Drive any more raises ``FileGone`` for the caller to settle."""
    folders = FakeFolders()
    _inbox, expense, file_id = await _inbox_file(folders)
    await folders.trash_file(file_id)

    with pytest.raises(FileGone, match=file_id):
        await move_saved(folders, expense, "invoice", file_id, _WANTED)

    assert folders.files_in(expense) == {}


async def test_move_saved_kind_with_subfolder_moves_there() -> None:
    """R-G9: a moved file of a kind that has its own subfolder goes into it, as a saved one does."""
    folders = FakeFolders()
    _inbox, expense, file_id = await _inbox_file(folders)

    name = await move_saved(folders, expense, "guia", file_id, "Guia_01.pdf")

    subfolder = await folders.child(expense, SUBFOLDERS["guia"])
    assert subfolder is not None
    assert name == "Guia_01.pdf"
    assert folders.files_in(subfolder.id) == {"Guia_01.pdf": _PDF}
