"""R-G8, R-G9, R-G10: reading a month's folders, naming files, and saving them to Drive."""

import asyncio
import os
import time
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import clear_catalog
from integration.expenses_db import add_party, category_id, clear_expenses
from integration.expenses_fakes import SETTINGS as SECTION
from integration.expenses_fakes import FakeFolders, FakeSheet
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.expenses import changes, drive, expenses
from invoicebot.modules.expenses.records import (
    Expense,
    ExpensesEnv,
    NewExpense,
    NewPayment,
    StagedFile,
)
from invoicebot.modules.expenses.settings import Account, ExpenseSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

NOW = datetime(2026, 11, 30, 15, 0, tzinfo=UTC)
ROOT = "root"
ACCOUNT = Account(code="BA-PEN", name="Banco A soles", currency="PEN", sheet_code="BCP S/")
SETTINGS = ExpenseSettings.model_validate(SECTION)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> None:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)


def _env(folders: FakeFolders, data_dir: Path) -> ExpensesEnv:
    return ExpensesEnv(
        folders, FakeSheet(), SETTINGS, data_dir, ZoneInfo("America/Lima"), asyncio.Lock(), asyncio.Lock()
    )


async def _open_with_staged_proof(db_pool: Pool, data_dir: Path) -> Expense:
    """Open G-2026-11-14 (folder ``14_Grifo Sur``) with a proof staged on disk."""
    async with db_pool.connection() as conn:
        party_id = await add_party(conn, "Grifo Sur")
        new = NewExpense(
            year=2026,
            month=11,
            folder_nns=frozenset(range(1, 14)),
            party_id=party_id,
            short_name="Grifo Sur",
            category_id=await category_id(conn, "Combustible"),
            invoice_expected=True,
            payment=NewPayment(Decimal("1200.00"), "PEN", date(2026, 11, 14), ACCOUNT, "jpg"),
        )
        expense = await expenses.open_expense(conn, new, actor="ana", now=NOW)
        proof = next(d for d in await expenses.documents(conn, expense.id) if d.kind == "payment_proof")
    await drive.stage(data_dir, StagedFile(proof.id, "jpg", b"proof-bytes"))
    return expense


@pytest_asyncio.fixture(loop_scope="session")
async def expense(db_pool: Pool, tmp_path: Path) -> AsyncIterator[Expense]:
    """An opened expense with a staged proof."""
    yield await _open_with_staged_proof(db_pool, tmp_path)


def _ensure_calls(folders: FakeFolders) -> list[str]:
    return [args[1] for method, args in folders.calls if method == "ensure_folder"]


async def _child_folders(folders: FakeFolders, folder_id: str) -> list[str]:
    return [item.name for item in await folders.children(folder_id) if item.is_folder]


class _ProofsFolderDown(FakeFolders):
    """A Drive whose first try at making a ``Comprobantes`` folder fails."""

    def __init__(self, root_id: str) -> None:
        super().__init__(root_id)
        self.failed = False

    async def ensure_folder(self, parent_id: str, name: str) -> str:
        if name == "Comprobantes" and not self.failed:
            self.failed = True
            raise StorageUnavailable("ensure_folder")
        return await super().ensure_folder(parent_id, name)


async def test_month_nns_reads_numbered_folders_only() -> None:
    """R-G8: the numbers in use are the prefixes of the month folder's children."""
    folders = FakeFolders(ROOT)
    for name in ("03_Otro", "12_Peaje", "notas"):
        folders.mkdir(f"{ROOT}/2026/11/Compras - Pagos/{name}")
    assert await drive.month_nns(folders, ROOT, 2026, 11) == {3, 12}


async def test_month_nns_ignores_numbers_above_999_and_warns_once(caplog: pytest.LogCaptureFixture) -> None:
    """R-G8: ``1000_B`` is not a payee number; one warning names the month only."""
    folders = FakeFolders(ROOT)
    for name in ("01_A", "1000_B", "2000_C"):
        folders.mkdir(f"{ROOT}/2026/11/Compras - Pagos/{name}")
    with caplog.at_level("WARNING"):
        assert await drive.month_nns(folders, ROOT, 2026, 11) == {1}
    assert [r.getMessage() for r in caplog.records] == [
        "folders of 2026-11 have a number above 999; they are ignored"
    ]


async def test_mime_of_derives_the_mime_and_refuses_other_extensions() -> None:
    """R-G10: only pdf, jpg, png and xml are filed."""
    assert drive.mime_of("jpg") == "image/jpeg"
    with pytest.raises(ValueError, match="exe"):
        drive.mime_of("exe")


async def test_stage_path_refuses_an_extension_outside_the_list(tmp_path: Path) -> None:
    """R-G10: a staged file has an allowed extension."""
    with pytest.raises(ValueError, match="exe"):
        drive.stage_path(tmp_path, 1, "exe")


async def test_save_file_refuses_an_extension_outside_the_list() -> None:
    """R-G10: nothing is created for a name with another extension."""
    folders = FakeFolders(ROOT)
    with pytest.raises(ValueError, match="exe"):
        await drive.save_file(folders, ROOT, "other", "x.exe", b"x", "application/octet-stream")
    assert not folders.calls


async def test_month_nns_without_the_year_folder_creates_nothing() -> None:
    """R-G8: a missing level means no numbers, and the read never creates a folder."""
    folders = FakeFolders(ROOT)
    assert await drive.month_nns(folders, ROOT, 2026, 11) == set()
    assert not [call for call in folders.calls if call[0] == "ensure_folder"]


async def test_sync_files_creates_folders_and_saves_the_proof(
    db_pool: Pool, expense: Expense, tmp_path: Path
) -> None:
    """R-G9: nothing on Drive yet; folders, proof, ids stored, staged file deleted."""
    folders = FakeFolders(ROOT)
    saved = await drive.sync_files(db_pool.connection, _env(folders, tmp_path), expense.id)
    assert saved == ["Pago_01.jpg"]
    assert _ensure_calls(folders) == [
        "2026",
        "11",
        "Compras - Pagos",
        "14_Grifo Sur -- FACTURA PENDIENTE",
        "Comprobantes",
        "Comprobantes",
    ]
    async with db_pool.connection() as conn:
        stored = await expenses.get(conn, expense.id)
        proof = next(d for d in await expenses.documents(conn, expense.id) if d.kind == "payment_proof")
    assert stored is not None
    assert stored.folder_id is not None
    assert proof.file_id is not None
    proofs = folders.mkdir(f"{ROOT}/2026/11/Compras - Pagos/14_Grifo Sur -- FACTURA PENDIENTE/Comprobantes")
    assert folders.files_in(proofs) == {"Pago_01.jpg": b"proof-bytes"}
    assert await _child_folders(folders, stored.folder_id) == ["Comprobantes"]
    assert not drive.stage_path(tmp_path, proof.id, "jpg").exists()


_MONTH = f"{ROOT}/2026/11/Compras - Pagos"


@pytest.mark.parametrize(
    ("seeded", "pending", "name"),
    [
        (None, False, "14_Grifo Sur"),
        ("14_Grifo Sur", False, "14_Grifo Sur"),
        ("14_Grifo Sur/Comprobantes", True, "14_Grifo Sur"),
        (None, True, "14_Grifo Sur -- FACTURA PENDIENTE"),
    ],
    ids=["new", "made by hand", "already has it", "new, invoice pending"],
)
async def test_an_expense_folder_holds_one_proofs_subfolder(
    expense: Expense, seeded: str | None, pending: bool, name: str
) -> None:
    """R-G10, E-D863: ``Comprobantes`` is there with the folder, new or found, and only once."""
    folders = FakeFolders(ROOT)
    if seeded is not None:
        folders.mkdir(f"{_MONTH}/{seeded}")

    folder_id, suffixed = await drive.ensure_expense_folder(folders, ROOT, expense, pending=pending)

    assert folder_id == folders.mkdir(f"{_MONTH}/{name}")
    assert suffixed is (pending and seeded is None)
    assert await _child_folders(folders, folder_id) == ["Comprobantes"]


async def test_a_proofs_subfolder_that_fails_does_not_stop_the_folder(
    db_pool: Pool, expense: Expense, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-G10, E-D144: the folder is recorded as suffixed, the proof makes the subfolder, the rename works."""
    folders = _ProofsFolderDown(ROOT)
    env = _env(folders, tmp_path)

    with caplog.at_level("WARNING"):
        saved = await drive.sync_files(db_pool.connection, env, expense.id)

    assert saved == ["Pago_01.jpg"]
    [warned] = [r.getMessage() for r in caplog.records]
    assert warned.startswith(
        "expense G-2026-11-14: its proofs subfolder was not made "
        "(StorageUnavailable at test_expenses_drive.py:"
    )
    assert warned.endswith("; the first proof tries again")
    async with db_pool.connection() as conn:
        stored = await expenses.get(conn, expense.id)
        await changes.mark_no_invoice(conn, expense.id, actor="ana", now=NOW)
    assert stored is not None
    assert stored.folder_suffixed
    assert stored.folder_id == folders.mkdir(f"{_MONTH}/14_Grifo Sur -- FACTURA PENDIENTE")
    assert await _child_folders(folders, stored.folder_id) == ["Comprobantes"]
    assert folders.files_in(folders.mkdir(f"{_MONTH}/14_Grifo Sur -- FACTURA PENDIENTE/Comprobantes")) == {
        "Pago_01.jpg": b"proof-bytes"
    }

    await drive.sync_files(db_pool.connection, env, expense.id)

    assert stored.folder_id == folders.mkdir(f"{_MONTH}/14_Grifo Sur")


async def test_sync_files_reuses_the_month_folders_already_on_drive(
    db_pool: Pool, expense: Expense, tmp_path: Path
) -> None:
    """R-G9: with the month folder present, only the expense folder and its subfolder are made."""
    folders = FakeFolders(ROOT)
    folders.mkdir(f"{ROOT}/2026/11/Compras - Pagos")
    await drive.sync_files(db_pool.connection, _env(folders, tmp_path), expense.id)
    month_id = folders.mkdir(f"{ROOT}/2026/11/Compras - Pagos")
    created = [args for method, args in folders.calls if method == "ensure_folder" and args[0] == month_id]
    assert created == [(month_id, "14_Grifo Sur -- FACTURA PENDIENTE")]
    assert _ensure_calls(folders)[-1] == "Comprobantes"


async def test_sync_files_retry_after_a_failed_save_does_not_recreate_the_folder(
    db_pool: Pool, expense: Expense, tmp_path: Path
) -> None:
    """R-G9: a failing put_file keeps the stored folder_id; the retry saves the file."""
    folders = FakeFolders(ROOT)
    env = _env(folders, tmp_path)
    folders.fail("put_file")
    with pytest.raises(StorageUnavailable):
        await drive.sync_files(db_pool.connection, env, expense.id)
    async with db_pool.connection() as conn:
        stored = await expenses.get(conn, expense.id)
    assert stored is not None
    assert stored.folder_id is not None
    before = _ensure_calls(folders).count("14_Grifo Sur -- FACTURA PENDIENTE")
    assert await drive.sync_files(db_pool.connection, env, expense.id) == ["Pago_01.jpg"]
    assert _ensure_calls(folders).count("14_Grifo Sur -- FACTURA PENDIENTE") == before


async def test_stage_writes_a_private_file_in_a_private_directory(tmp_path: Path) -> None:
    """R-G9: a staged file has mode 0o600 in a 0o700 directory."""
    await drive.stage(tmp_path, StagedFile(7, "jpg", b"x"))
    path = drive.stage_path(tmp_path, 7, "jpg")
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700


async def test_stage_over_a_planted_symlink_raises_and_leaves_the_target(tmp_path: Path) -> None:
    """R-G9: a symlink at the staged path is never followed."""
    target = tmp_path / "target.txt"
    target.write_bytes(b"keep")
    path = drive.stage_path(tmp_path, 7, "jpg")
    path.parent.mkdir(parents=True)
    path.symlink_to(target)
    with pytest.raises(OSError, match=r"."):
        await drive.stage(tmp_path, StagedFile(7, "jpg", b"x"))
    assert target.read_bytes() == b"keep"


async def test_sync_files_does_not_read_through_a_symlink(
    db_pool: Pool, expense: Expense, tmp_path: Path
) -> None:
    """R-G9: a symlink in place of a staged file raises and nothing reaches Drive."""
    async with db_pool.connection() as conn:
        proof = next(d for d in await expenses.documents(conn, expense.id) if d.kind == "payment_proof")
    path = drive.stage_path(tmp_path, proof.id, "jpg")
    path.unlink()
    secret = tmp_path / "secret.txt"
    secret.write_bytes(b"secret")
    path.symlink_to(secret)
    folders = FakeFolders(ROOT)
    with pytest.raises(OSError, match=r"."):
        await drive.sync_files(db_pool.connection, _env(folders, tmp_path), expense.id)
    assert not [call for call in folders.calls if call[0] == "put_file"]


async def test_sync_files_removes_a_staged_file_whose_transaction_rolled_back(
    db_pool: Pool, expense: Expense, tmp_path: Path
) -> None:
    """R-G9: an old staged file no document row points at is deleted; the real proof still goes."""
    orphan = drive.stage_path(tmp_path, 99999, "pdf")
    await drive.stage(tmp_path, StagedFile(99999, "pdf", b"stray"))
    an_hour_ago = time.time() - 3601
    os.utime(orphan, (an_hour_ago, an_hour_ago))
    saved = await drive.sync_files(db_pool.connection, _env(FakeFolders(ROOT), tmp_path), expense.id)
    assert saved == ["Pago_01.jpg"]
    assert not orphan.exists()


async def test_sync_files_keeps_a_young_staged_file_with_no_document(
    db_pool: Pool, expense: Expense, tmp_path: Path
) -> None:
    """R-G9: it may belong to a message that has not committed yet."""
    young = drive.stage_path(tmp_path, 99999, "pdf")
    await drive.stage(tmp_path, StagedFile(99999, "pdf", b"stray"))
    await drive.sync_files(db_pool.connection, _env(FakeFolders(ROOT), tmp_path), expense.id)
    assert young.exists()


async def test_save_file_puts_an_invoice_at_the_expense_folder_level() -> None:
    """R-G9: an invoice has no subfolder."""
    folders = FakeFolders(ROOT)
    expense_folder = folders.mkdir(f"{ROOT}/2026/11/Compras - Pagos/14_Grifo Sur")
    await drive.save_file(
        folders, expense_folder, "invoice", "Factura_F001-123.pdf", b"pdf", "application/pdf"
    )
    assert folders.files_in(expense_folder) == {"Factura_F001-123.pdf": b"pdf"}
    assert not _ensure_calls(folders)


@pytest.mark.parametrize(
    ("kind", "kwargs", "expected"),
    [
        ("quote", {"n": 2, "ext": "pdf"}, "Cotizacion_02.pdf"),
        ("guia", {"n": 1, "ext": "jpg"}, "Guia_01.jpg"),
        ("other", {"label": "Acta/entrega", "ext": "pdf"}, "Acta-entrega.pdf"),
        ("payment_proof", {"n": 2, "ext": "jpg"}, "Pago_02.jpg"),
        (
            "invoice",
            {"invoice_kind": "Factura", "doc": "F001-123", "ext": "pdf"},
            "Factura_F001-123.pdf",
        ),
    ],
)
async def test_file_name_for_names_each_kind(kind: str, kwargs: dict[str, Any], expected: str) -> None:
    """R-G10: the invoice and proof names, and the derived quote, guía and other names."""
    assert drive.file_name_for(kind, **kwargs) == expected


async def test_sync_files_records_the_name_it_had_to_use(
    db_pool: Pool, expense: Expense, tmp_path: Path
) -> None:
    """E-D122: another file holds the proof's name, so the proof is saved and recorded beside it."""
    folders = FakeFolders(ROOT)
    proofs = folders.mkdir(f"{ROOT}/2026/11/Compras - Pagos/14_Grifo Sur -- FACTURA PENDIENTE/Comprobantes")
    await folders.put_file(proofs, "Pago_01.jpg", b"someone-else", "image/jpeg")

    saved = await drive.sync_files(db_pool.connection, _env(folders, tmp_path), expense.id)

    assert saved == ["Pago_01_02.jpg"]
    assert folders.files_in(proofs) == {"Pago_01.jpg": b"someone-else", "Pago_01_02.jpg": b"proof-bytes"}
    async with db_pool.connection() as conn:
        proof = next(d for d in await expenses.documents(conn, expense.id) if d.kind == "payment_proof")
    assert proof.file_name == "Pago_01_02.jpg"


_CAPTURED = Path("expenses") / "captured"


async def test_keep_captured_then_read_gives_the_same_private_bytes(tmp_path: Path) -> None:
    """R-G61: Gastos's copy holds the receipt's PDF, readable by the bot only."""
    source = tmp_path / "source.pdf"
    source.write_bytes(b"%PDF-receipt")

    assert drive.keep_captured(tmp_path, 7, source)

    copy = tmp_path / _CAPTURED / "7.pdf"
    assert drive.read_captured(tmp_path, 7) == b"%PDF-receipt"
    assert copy.stat().st_mode & 0o777 == 0o600
    assert copy.parent.stat().st_mode & 0o777 == 0o700
    assert [path.name for path in copy.parent.iterdir()] == ["7.pdf"]


async def test_keep_captured_again_and_over_a_leftover_part_succeeds(tmp_path: Path) -> None:
    """R-G61: a second keep, also after one that stopped half way, leaves the newest whole copy."""
    source = tmp_path / "source.pdf"
    source.write_bytes(b"first")
    assert drive.keep_captured(tmp_path, 7, source)
    (tmp_path / _CAPTURED / "7.pdf.part").write_bytes(b"half")
    source.write_bytes(b"second")

    assert drive.keep_captured(tmp_path, 7, source)

    assert drive.read_captured(tmp_path, 7) == b"second"
    assert [path.name for path in (tmp_path / _CAPTURED).iterdir()] == ["7.pdf"]


async def test_keep_captured_without_its_source_writes_nothing(tmp_path: Path) -> None:
    """R-G61: a PDF capture purged after the lookup is not kept, and nothing is left behind."""
    assert not drive.keep_captured(tmp_path, 7, tmp_path / "purged.pdf")

    assert drive.read_captured(tmp_path, 7) is None
    assert not (tmp_path / "expenses").exists()


async def test_a_photo_is_kept_by_its_own_extension_and_read_back(tmp_path: Path) -> None:
    """R-G61, D260: a photo's copy is named by its type; a PDF read finds none, a photo read finds it."""
    jpeg = tmp_path / "ticket.jpeg"
    jpeg.write_bytes(b"jpeg-bytes")
    png = tmp_path / "other.png"
    png.write_bytes(b"png-bytes")

    assert drive.keep_captured(tmp_path, 7, jpeg)
    assert drive.keep_captured(tmp_path, 8, png)

    assert drive.read_captured(tmp_path, 7) is None
    assert drive.read_captured_photo(tmp_path, 7) == (b"jpeg-bytes", "jpg")
    assert drive.read_captured_photo(tmp_path, 8) == (b"png-bytes", "png")
    assert drive.read_captured_photo(tmp_path, 9) is None


async def test_keeping_a_pdf_removes_the_photo_copy(tmp_path: Path) -> None:
    """R-G61, D260: once the PDF is kept the PDF is the copy and the photo's goes."""
    photo = tmp_path / "ticket.jpg"
    photo.write_bytes(b"photo")
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-late")
    assert drive.keep_captured(tmp_path, 7, photo)

    assert drive.keep_captured(tmp_path, 7, pdf)

    assert drive.read_captured_photo(tmp_path, 7) is None
    assert [path.name for path in (tmp_path / _CAPTURED).iterdir()] == ["7.pdf"]


async def test_sweep_captured_removes_photo_copies_not_kept(tmp_path: Path) -> None:
    """R-G61, D260: the sweep treats a photo copy and its half-written file like a PDF's."""
    photo = tmp_path / "ticket.jpg"
    photo.write_bytes(b"photo")
    assert drive.keep_captured(tmp_path, 1, photo)
    assert drive.keep_captured(tmp_path, 2, photo)
    (tmp_path / _CAPTURED / "2.jpg.part").write_bytes(b"half")

    drive.sweep_captured(tmp_path, [1])

    assert [path.name for path in (tmp_path / _CAPTURED).iterdir()] == ["1.jpg"]


async def test_a_symlinked_folder_keeps_no_photo(tmp_path: Path) -> None:
    """R-G61: a link standing in the copies' folder is never followed, for a photo either."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (tmp_path / "expenses").mkdir()
    (tmp_path / _CAPTURED).symlink_to(elsewhere, target_is_directory=True)
    photo = tmp_path / "ticket.jpg"
    photo.write_bytes(b"photo")

    assert not drive.keep_captured(tmp_path, 7, photo)
    assert list(elsewhere.iterdir()) == []


async def test_sweep_captured_removes_the_copies_not_kept(tmp_path: Path) -> None:
    """R-G61: a copy whose receipt is done or forgotten goes, with its half-written file."""
    source = tmp_path / "source.pdf"
    source.write_bytes(b"%PDF-receipt")
    drive.keep_captured(tmp_path, 7, source)
    drive.keep_captured(tmp_path, 8, source)
    (tmp_path / _CAPTURED / "8.pdf.part").write_bytes(b"half")
    (tmp_path / _CAPTURED / "7.pdf.part").write_bytes(b"half")

    drive.sweep_captured(tmp_path, {7})

    assert sorted(path.name for path in (tmp_path / _CAPTURED).iterdir()) == ["7.pdf", "7.pdf.part"]


@pytest.mark.parametrize("linked", ["expenses", "expenses/captured"])
async def test_captured_copies_never_follow_a_linked_folder(tmp_path: Path, linked: str) -> None:
    """R-G61: with a link in the folder's path nothing is kept, read or swept behind it."""
    data_dir, elsewhere = tmp_path / "data", tmp_path / "elsewhere"
    target = elsewhere / "captured" if linked == "expenses" else elsewhere
    target.mkdir(parents=True)
    (target / "8.pdf").write_bytes(b"not ours")
    (data_dir / linked).parent.mkdir(parents=True)
    (data_dir / linked).symlink_to(elsewhere, target_is_directory=True)
    source = tmp_path / "source.pdf"
    source.write_bytes(b"%PDF-receipt")

    assert not drive.keep_captured(data_dir, 7, source)
    assert drive.read_captured(data_dir, 8) is None
    drive.sweep_captured(data_dir, set())

    assert [path.name for path in target.iterdir()] == ["8.pdf"]


async def test_sweep_captured_without_the_folder_does_nothing(tmp_path: Path) -> None:
    """R-G61: before any receipt was taken there is no folder, and that is no error."""
    drive.sweep_captured(tmp_path, {7})

    assert not (tmp_path / "expenses").exists()


async def test_folder_invoices_lists_only_the_pdfs_of_the_folder() -> None:
    """R-G71: two PDFs, a photo and a sub-folder give the two PDFs, by name."""
    folders = FakeFolders()
    folder = folders.mkdir("root/2026/11/Compras - Pagos/01_Acme")
    await folders.put_file(folder, "b.PDF", b"%PDF-", "application/pdf")
    await folders.put_file(folder, "a.pdf", b"%PDF-", "application/pdf")
    await folders.put_file(folder, "c.jpg", b"jpg", "image/jpeg")

    found = await drive.folder_invoices(folders, folder)

    assert [item.name for item in found] == ["a.pdf", "b.PDF"]


async def test_folder_invoices_offers_at_most_six() -> None:
    """R-G71: a folder with eight PDFs offers six."""
    folders = FakeFolders()
    folder = folders.mkdir("root/x")
    for n in range(8):
        await folders.put_file(folder, f"{n}.pdf", b"%PDF-", "application/pdf")

    assert len(await drive.folder_invoices(folders, folder)) == drive.FOLDER_INVOICES_MAX


def test_a_photo_with_no_suffix_is_kept_as_a_photo_and_never_as_a_pdf(tmp_path: Path) -> None:
    """R-G61, D260: capture saves a download as ``file``: told it is a photo, it is kept as one."""
    source = tmp_path / "file"
    source.write_bytes(b"jpeg of a ticket")

    assert drive.keep_captured(tmp_path, 7, source, photo=True)

    assert drive.photo_only(tmp_path, 7)
    assert drive.read_captured(tmp_path, 7) is None
