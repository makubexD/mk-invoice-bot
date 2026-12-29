"""``api.file_document`` moves the reader's Drive file where it uploaded one (E-D882, R-G11).

Real Postgres and the fake Drive.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path

import pytest
import pytest_asyncio

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    OWNER,
    clean_catalog_chat,
)
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeSheet
from integration.test_expenses_after import NOW, Pool, _paid_expense, _World
from invoicebot.kernel.capture_lookup import PDF_KIND, CapturedDriveFile
from invoicebot.kernel.storage import SignInNeeded, StorageRefused, StorageUnavailable
from invoicebot.modules.expenses import api, drive, expenses
from invoicebot.modules.expenses.records import Document, Expense, ExpensesEnv

pytestmark = pytest.mark.asyncio(loop_scope="session")

_MONTH = "root/2026/11/Compras - Pagos"
_INBOX = f"{_MONTH}/00_Por registrar"
_PLAIN = "01_Grifo Sur"
_SUFFIXED = "01_Grifo Sur -- FACTURA PENDIENTE"
_READER_NAME = "2026-11-05_F001-123.pdf"
_FILED_NAME = "Factura_F001-123.pdf"
_INVOICE = ("factura", "F001-123", Decimal("1200.00"), "PEN")
_READER_BYTES = b"the reader's pdf"
_COPY = b"Gastos' own copy"
_OWN_ACCOUNT = SETTINGS["account"]
#: What ``_filed`` returns while the invoice is awaited: its expected document has no file.
_NOTHING_FILED: tuple[str, list[str | None]] = ("missing", [None])


class _Abandoned(Exception):
    """Raised by a test to roll its transaction back."""


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


@pytest.fixture
def world(db_pool: Pool, tmp_path: Path) -> _World:
    return _World(db_pool, tmp_path, FakeFolders("root"), FakeSheet())


async def _waiting(
    world: _World, account: str = _OWN_ACCOUNT
) -> tuple[ExpensesEnv, Expense, CapturedDriveFile]:
    """An expense with no folder and no invoice, and the reader's PDF in the month's inbox."""
    env = await world.env(world.chat())
    expense = await _paid_expense(world, env)
    inbox = world.folders.mkdir(_INBOX)
    file_id = await world.folders.put_file(inbox, _READER_NAME, _READER_BYTES, "application/pdf")
    world.folders.calls.clear()
    return env, expense, CapturedDriveFile(PDF_KIND, 0, account, file_id, _READER_NAME, inbox)


async def _file(
    world: _World,
    env: ExpensesEnv,
    expense: Expense,
    *,
    data: bytes | None,
    move_from: CapturedDriveFile | None,
    abandon: bool = False,
) -> Document:
    """File the receipt's PDF as the expense's invoice; ``abandon`` rolls the transaction back after it."""
    async with world.pool.connection() as conn:
        document = await api.file_document(
            conn,
            {"admin"},
            env,
            person=OWNER,
            expense_id=expense.id,
            kind="invoice",
            label=None,
            data=data,
            ext="pdf",
            mime="application/pdf",
            invoice=_INVOICE,
            now=NOW,
            move_from=move_from,
        )
        if abandon:
            raise _Abandoned
    return document


async def _stored(world: _World, expense_id: int) -> Expense:
    async with world.pool.connection() as conn:
        expense = await expenses.get(conn, expense_id)
    assert expense is not None
    return expense


async def _invoice_file_ids(world: _World, expense_id: int) -> list[str | None]:
    async with world.pool.connection() as conn:
        documents = await expenses.documents(conn, expense_id)
    return [document.file_id for document in documents if document.kind == "invoice"]


async def _expense_files(world: _World) -> dict[str, bytes]:
    """The files of the expense's Drive folder, under either of its names."""
    month = world.folders.mkdir(_MONTH)
    folders = [item for item in await world.folders.children(month) if item.name in (_PLAIN, _SUFFIXED)]
    assert len(folders) == 1
    return world.folders.files_in(folders[0].id)


def _uploads(world: _World) -> int:
    return sum(method == "put_file" for method, _ in world.folders.calls)


def _in_inbox(world: _World, source: CapturedDriveFile) -> bool:
    return world.folders.folder_of(source.file_id) == world.folders.mkdir(_INBOX)


async def _filed(world: _World, expense: Expense) -> tuple[str, list[str | None]]:
    """The expense's invoice state and the Drive ids of its invoice documents."""
    stored = await _stored(world, expense.id)
    return stored.invoice_state, await _invoice_file_ids(world, expense.id)


@pytest.mark.parametrize("data", [_COPY, None])
async def test_a_live_reader_file_is_moved_and_nothing_is_uploaded(world: _World, data: bytes | None) -> None:
    """E-D882, R-G11: the same Drive file, renamed, is the invoice; Gastos' copy is not needed."""
    env, expense, source = await _waiting(world)

    document = await _file(world, env, expense, data=data, move_from=source)

    assert await _expense_files(world) == {_FILED_NAME: _READER_BYTES}
    assert (document.file_id, document.file_name) == (source.file_id, _FILED_NAME)
    assert _uploads(world) == 0
    assert world.folders.files_in(world.folders.mkdir(_INBOX)) == {}
    assert (await _stored(world, expense.id)).invoice_state == "filed"


async def test_a_gone_reader_file_with_a_copy_is_uploaded_once(world: _World) -> None:
    """E-D882: when the PDF is gone Gastos uploads its own copy, as before."""
    env, expense, source = await _waiting(world)
    await world.folders.trash_file(source.file_id)

    document = await _file(world, env, expense, data=_COPY, move_from=source)

    assert await _expense_files(world) == {_FILED_NAME: _COPY}
    assert document.file_id != source.file_id
    assert _uploads(world) == 1
    assert (await _stored(world, expense.id)).invoice_state == "filed"


async def test_a_gone_reader_file_with_no_copy_files_nothing(world: _World) -> None:
    """E-D882, R-G11: no file in the folder, so no document and the invoice is still missing."""
    env, expense, source = await _waiting(world)
    await world.folders.trash_file(source.file_id)

    with pytest.raises(api.NoFileToSave, match=_FILED_NAME):
        await _file(world, env, expense, data=None, move_from=source)

    assert await _filed(world, expense) == _NOTHING_FILED
    assert _uploads(world) == 0


async def test_a_gone_reader_file_with_no_copy_leaves_a_pending_folder(world: _World) -> None:
    """E-D144: the folder made for a filing that did not happen says its invoice is pending."""
    env, expense, source = await _waiting(world)
    await world.folders.trash_file(source.file_id)

    with pytest.raises(api.NoFileToSave):
        await _file(world, env, expense, data=None, move_from=source)

    month = await world.folders.children(world.folders.mkdir(_MONTH))
    assert sorted(item.name for item in month) == ["00_Por registrar", _SUFFIXED]


async def test_a_folder_made_pending_gets_its_plain_name_once_the_invoice_is_filed(world: _World) -> None:
    """E-D144, R-G16: a move with no copy makes the folder pending; the sync renames it after the filing."""
    env, expense, source = await _waiting(world)
    await _file(world, env, expense, data=None, move_from=source)
    assert (await _stored(world, expense.id)).folder_suffixed

    await drive.sync_files(world.pool.connection, env, expense.id)

    month = await world.folders.children(world.folders.mkdir(_MONTH))
    assert sorted(item.name for item in month) == ["00_Por registrar", _PLAIN]
    assert not (await _stored(world, expense.id)).folder_suffixed


async def test_a_file_of_another_account_is_uploaded_as_before(world: _World) -> None:
    """E-D882: only a file of Gastos' own Google account is moved; another one stays where it is."""
    env, expense, source = await _waiting(world, account="invoices_b")

    document = await _file(world, env, expense, data=_COPY, move_from=source)

    assert await _expense_files(world) == {_FILED_NAME: _COPY}
    assert document.file_id != source.file_id
    assert _uploads(world) == 1
    assert _in_inbox(world, source)
    assert not any(method == "move_file" for method, _ in world.folders.calls)


async def test_no_reader_file_uploads_as_before(world: _World) -> None:
    """R-G11: without ``move_from`` the bytes are uploaded and the invoice filed, unchanged."""
    env, expense, _ = await _waiting(world)

    document = await _file(world, env, expense, data=_COPY, move_from=None)

    assert await _expense_files(world) == {_FILED_NAME: _COPY}
    assert document.file_name == _FILED_NAME
    assert _uploads(world) == 1
    assert (await _stored(world, expense.id)).invoice_state == "filed"


async def test_a_move_that_fails_once_is_done_by_the_repeated_call(world: _World) -> None:
    """E-D882: a failed move files nothing; the caller's retry moves the file and files it once."""
    env, expense, source = await _waiting(world)
    world.folders.fail("move_file")

    with pytest.raises(StorageUnavailable):
        await _file(world, env, expense, data=_COPY, move_from=source)
    assert await _filed(world, expense) == _NOTHING_FILED
    await _file(world, env, expense, data=_COPY, move_from=source)

    assert await _expense_files(world) == {_FILED_NAME: _READER_BYTES}
    assert await _invoice_file_ids(world, expense.id) == [source.file_id]
    assert _uploads(world) == 0


async def test_a_rollback_after_the_move_is_repaired_by_the_repeated_call(world: _World) -> None:
    """E-D882: a move already done is a no-op, so the repeated call files the same file."""
    env, expense, source = await _waiting(world)

    with pytest.raises(_Abandoned):
        await _file(world, env, expense, data=_COPY, move_from=source, abandon=True)
    assert await _filed(world, expense) == _NOTHING_FILED
    document = await _file(world, env, expense, data=_COPY, move_from=source)

    assert await _expense_files(world) == {_FILED_NAME: _READER_BYTES}
    assert document.file_id == source.file_id
    assert await _invoice_file_ids(world, expense.id) == [source.file_id]
    assert _uploads(world) == 0


async def test_a_refused_move_with_a_copy_uploads_it(world: _World) -> None:
    """E-D882: a 403 on the move falls back to the upload; the reader's file stays in the inbox."""
    env, expense, source = await _waiting(world)
    world.folders.fail("move_file", error=StorageRefused)

    document = await _file(world, env, expense, data=_COPY, move_from=source)

    assert await _expense_files(world) == {_FILED_NAME: _COPY}
    assert document.file_id != source.file_id
    assert _uploads(world) == 1
    assert _in_inbox(world, source)


async def test_a_refused_move_with_no_copy_is_raised(world: _World) -> None:
    """E-D882: the file is alive, so the refusal reaches the caller and nothing is recorded."""
    env, expense, source = await _waiting(world)
    world.folders.fail("move_file", error=StorageRefused)

    with pytest.raises(StorageRefused) as raised:
        await _file(world, env, expense, data=None, move_from=source)

    assert type(raised.value) is StorageRefused
    assert await _filed(world, expense) == _NOTHING_FILED
    assert _in_inbox(world, source)


@pytest.mark.parametrize("error", [SignInNeeded, StorageUnavailable])
async def test_a_sign_in_or_a_passing_failure_uploads_nothing(
    world: _World, error: type[StorageUnavailable]
) -> None:
    """E-D882: neither is a reason to upload a second copy; the caller's retry moves the file."""
    env, expense, source = await _waiting(world)
    world.folders.fail("move_file", error=error)

    with pytest.raises(error) as raised:
        await _file(world, env, expense, data=_COPY, move_from=source)

    assert type(raised.value) is error
    assert _uploads(world) == 0
    assert await _filed(world, expense) == _NOTHING_FILED


async def test_a_name_held_by_another_file_takes_the_next_one(world: _World) -> None:
    """E-D122: the moved file never replaces a different file of the wanted name."""
    env, expense, source = await _waiting(world)
    folder = world.folders.mkdir(f"{_MONTH}/{_PLAIN}")
    await world.folders.put_file(folder, _FILED_NAME, b"another file", "application/pdf")
    world.folders.calls.clear()

    document = await _file(world, env, expense, data=_COPY, move_from=source)

    assert world.folders.files_in(folder) == {
        _FILED_NAME: b"another file",
        "Factura_F001-123_02.pdf": _READER_BYTES,
    }
    assert (document.file_id, document.file_name) == (source.file_id, "Factura_F001-123_02.pdf")
    assert _uploads(world) == 0


@pytest.mark.parametrize("account", [None, "invoices_b"])
async def test_no_bytes_and_no_file_to_move_is_refused_before_drive(
    world: _World, account: str | None
) -> None:
    """E-D882: with nothing to upload and nothing Gastos may move, Drive is not called."""
    env, expense, source = await _waiting(world, account=account or _OWN_ACCOUNT)

    with pytest.raises(ValueError, match="needs its bytes"):
        await _file(world, env, expense, data=None, move_from=None if account is None else source)

    assert world.folders.calls == []
    assert await _filed(world, expense) == _NOTHING_FILED
