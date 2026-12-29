"""An expense's folders and files on Drive (R-G8 to R-G10).

It adds; it moves only the reader's files, and bins only one of them whose bytes an expense holds.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import time
from collections.abc import Collection, Mapping, Sequence
from datetime import date
from pathlib import Path

from invoicebot.kernel.capture_lookup import CAPTURED_DIRECTORY, CapturedDriveFile
from invoicebot.kernel.log import error_where
from invoicebot.kernel.storage import (
    NO_EXPENSE_FOLDER,
    PURCHASES_FOLDER,
    DriveItem,
    FileGone,
    Folders,
    SignInNeeded,
    StorageRefused,
    StorageUnavailable,
)
from invoicebot.modules.expenses import changes, expenses, names
from invoicebot.modules.expenses.records import Expense, ExpensesEnv, StagedFile, Tx
from invoicebot.modules.expenses.settings import ExpenseSettings

#: The expenses folder of a month, under ``<YYYY>/<MM>``.
MONTH_FOLDER = PURCHASES_FOLDER

#: The subfolder each document kind goes into; ``invoice`` and ``other`` sit in the expense folder itself.
SUBFOLDERS = {"payment_proof": "Comprobantes", "quote": "Cotizaciones", "guia": "Guias"}

logger = logging.getLogger(__name__)

#: The file kinds an expense takes, with the mime each is saved under.
EXTENSIONS = {
    "pdf": "application/pdf",
    "jpg": "image/jpeg",
    "png": "image/png",
    "xml": "application/xml",
}

_STAGED_FILE_MODE = 0o600
#: A staged file with no document row is left this long before it counts as an orphan.
_ORPHAN_AGE_S = 60 * 60
_STAGING_DIR_MODE = 0o700
#: A document id has fewer digits than bigint's 19; a longer name is not a staged file.
_MAX_ID_DIGITS = 18
#: How an invoice file's name starts (``names.invoice_file_name``), without case.
_INVOICE_PREFIXES = ("factura_", "boleta_")
#: A copy being written, until it is renamed to its final name.
_PART_SUFFIX = ".part"
#: The copy of a receipt's PDF or photo, finished or being written, named by its invoice id.
_CAPTURED_NAME = re.compile(rf"(\d+)\.(pdf|jpg|png)({re.escape(_PART_SUFFIX)})?", re.ASCII)
#: The extensions of Gastos's copy of a receipt's photo, and what each source suffix is kept as (D260).
_PHOTO_EXTENSIONS = ("jpg", "png")
_PHOTO_SUFFIX_EXTENSION = {".png": "png", ".jpg": "jpg", ".jpeg": "jpg"}


def mime_of(ext: str) -> str:
    """Return the mime of an allowed extension; any other raises ``ValueError``."""
    try:
        return EXTENSIONS[ext]
    except KeyError:
        raise ValueError(f"extension {ext!r} is not one of {sorted(EXTENSIONS)}") from None


def month_path(year: int, month: int) -> tuple[str, str, str]:
    """Return the folder names from Facturas down to the month's purchases (R-G9)."""
    return (str(year), f"{month:02d}", MONTH_FOLDER)


#: How many invoices of a hand-made folder are offered at most (R-G71).
FOLDER_INVOICES_MAX = 6


async def folder_invoices(folders: Folders, folder_id: str) -> list[DriveItem]:
    """Return the PDFs directly in a folder, by name, at most ``FOLDER_INVOICES_MAX`` (R-G71)."""
    found = [
        item
        for item in await folders.children(folder_id)
        if not item.is_folder and item.name.lower().endswith(".pdf")
    ]
    return sorted(found, key=lambda item: item.name)[:FOLDER_INVOICES_MAX]


async def month_nns(folders: Folders, root_id: str, year: int, month: int) -> set[int]:
    """Return the payee numbers already used by the folders of a month; nothing is created (R-G8)."""
    parent_id = root_id
    for name in month_path(year, month):
        found = await folders.child(parent_id, name)
        if found is None:
            return set()
        parent_id = found.id
    children = await folders.children(parent_id)
    if any(names.has_oversized_prefix(item.name) for item in children):
        logger.warning("folders of %d-%02d have a number above 999; they are ignored", year, month)
    numbers = (names.nn_prefix(item.name) for item in children)
    return {number for number in numbers if number is not None}


async def ensure_expense_folder(
    folders: Folders, root_id: str, expense: Expense, *, pending: bool
) -> tuple[str, bool]:
    """Return the expense's folder id, creating each missing level, and whether it was created suffixed.

    A folder already there under either name is used as it is. Only one created here, with ``pending``,
    counts as suffixed: the company names folders that way by hand, and those are never renamed (E-D144).
    The folder also gets its ``Comprobantes`` subfolder when it has none (R-G10, E-D863).
    """
    parent_id = root_id
    for name in month_path(expense.year, expense.month):
        parent_id = await folders.ensure_folder(parent_id, name)
    suffixed = names.pending_folder_name(expense.folder_name)
    for name in (expense.folder_name, suffixed):
        found = await folders.child(parent_id, name)
        if found is not None and found.is_folder:
            await _ensure_proofs_folder(folders, found.id, expense)
            return found.id, False
    name = suffixed if pending else expense.folder_name
    folder_id = await folders.ensure_folder(parent_id, name)
    await _ensure_proofs_folder(folders, folder_id, expense)
    return folder_id, pending


async def _ensure_proofs_folder(folders: Folders, folder_id: str, expense: Expense) -> None:
    """Make the expense folder's ``Comprobantes`` subfolder when it is missing (R-G10, E-D863).

    Best effort: the folder itself exists by now and must be recorded with its suffix flag, so a failure
    here is not raised. The first proof saved tries the subfolder again (``save_file``).
    """
    try:
        await folders.ensure_folder(folder_id, SUBFOLDERS["payment_proof"])
    except StorageUnavailable as err:
        logger.warning(
            "expense %s: its proofs subfolder was not made (%s at %s); the first proof tries again",
            expense.number,
            type(err).__name__,
            error_where(err),
        )


def lacks_invoice(expense: Expense) -> bool:
    """Say whether the expense's folder should say its invoice is pending (E-D144)."""
    return expense.invoice_state == "missing" and expense.state != "cancelled"


def folder_name_to_show(expense: Expense) -> str:
    """The name the expense's new folder gets, with its ending while an invoice is awaited (E-D144, E-D671).

    A folder that already exists under the plain name keeps it; only a folder made later is suffixed.
    """
    return names.pending_folder_name(expense.folder_name) if lacks_invoice(expense) else expense.folder_name


def shown_path(expense: Expense) -> str:
    """Return where the expense's folder is, as a message tells the person (R-G9)."""
    return "/".join(("Facturas", *month_path(expense.year, expense.month), folder_name_to_show(expense)))


async def _drop_suffix(tx: Tx, env: ExpensesEnv, expense_id: int) -> None:
    """Give a folder the bot suffixed its plain name once no invoice is awaited (R-G16, E-D144).

    A failure leaves the flag set, so the periodic sync tries again.
    """
    async with tx() as conn:
        expense = await expenses.get(conn, expense_id)
    if expense is None or expense.folder_id is None or not expense.folder_suffixed:
        return
    if expense.invoice_state == "missing":
        return
    try:
        await env.folders.rename_folder(expense.folder_id, expense.folder_name)
    except StorageUnavailable:
        logger.warning("expense %s: its folder was not renamed; left for the next sync", expense.number)
        return
    async with tx() as conn:
        await changes.clear_folder_suffix(conn, expense_id)


def file_name_for(
    kind: str,
    *,
    ext: str,
    doc: str | None = None,
    invoice_kind: str | None = None,
    n: int | None = None,
    label: str | None = None,
) -> str:
    """Return the name a file of this kind is saved under (R-G10).

    R-G10 names only the invoice and the proofs; the quote and guía names are derived. ``n`` counts the
    kind within the expense from 1 (a proof's place is ``Pago_<n>``).
    """
    if kind == "invoice":
        if doc is None or invoice_kind is None:
            raise ValueError("an invoice name needs its kind and document")
        return names.invoice_file_name(invoice_kind, doc)
    if kind == "payment_proof":
        if n is None:
            raise ValueError("a payment proof name needs its place")
        return names.proof_file_name(n, ext)
    if kind in ("quote", "guia"):
        if n is None:
            raise ValueError(f"a {kind} name needs its number")
        prefix = "Cotizacion" if kind == "quote" else "Guia"
        return f"{prefix}_{names.nn_text(n)}.{ext}"
    place = "" if n is None or n == 1 else f"_{names.nn_text(n)}"
    stem = (label or kind).replace("/", "-")
    # E-D122: a name shaped like an invoice's belongs to the invoice.
    if stem.casefold().startswith(_INVOICE_PREFIXES):
        stem = f"Otro_{stem}"
    return f"{stem}{place}.{ext}"


def place_of(kind: str, name: str) -> str:
    """Return where a saved file sits inside its expense folder: under its kind's subfolder, if it has one."""
    subfolder = SUBFOLDERS.get(kind)
    return name if subfolder is None else f"{subfolder}/{name}"


async def save_file(
    folders: Folders, expense_folder_id: str, kind: str, name: str, data: bytes, mime: str
) -> tuple[str, str]:
    """Save a file in the folder its kind belongs to; return its Drive id and the name it has there.

    A file of that name with the same content is the one an earlier, unrecorded attempt saved, so it is
    reused. Any other content takes the next free name, ``_02`` onwards (E-D122).
    """
    mime_of(Path(name).suffix.removeprefix("."))
    folder_id = await _kind_folder(folders, expense_folder_id, kind)
    checksum = hashlib.md5(data, usedforsecurity=False).hexdigest()  # what Drive reports
    free, place = name, 1
    while (existing := await folders.child(folder_id, free)) is not None:
        if existing.md5 == checksum:
            return existing.id, free
        place += 1
        free = _numbered(name, place)
    return await folders.put_file(folder_id, free, data, mime), free


async def _kind_folder(folders: Folders, expense_folder_id: str, kind: str) -> str:
    """Return the id of the folder a file of ``kind`` goes into, creating its subfolder when missing."""
    subfolder = SUBFOLDERS.get(kind)
    if subfolder is None:
        return expense_folder_id
    return await folders.ensure_folder(expense_folder_id, subfolder)


def _numbered(name: str, place: int) -> str:
    """Return ``name`` as its ``place``-th copy: ``Factura_F001-7_02.pdf`` for the second (E-D122)."""
    return f"{Path(name).stem}_{names.nn_text(place)}{Path(name).suffix}"


def may_move(settings: ExpenseSettings, file: CapturedDriveFile) -> bool:
    """Say whether Gastos may move the reader's file: only one its own account uploaded (E-D882)."""
    return file.account == settings.account


async def move_saved(
    folders: Folders, expense_folder_id: str, kind: str, file_id: str, wanted_name: str
) -> str:
    """Move a file the bot saved into the folder its kind belongs to; return the name it has there (E-D882).

    When another file holds ``wanted_name`` the file takes the next free name, ``_02`` onwards (E-D122),
    so nothing is overwritten. A file already in that folder is left as it is, so a repeated call
    changes nothing.

    Raises:
        FileGone: the file does not exist or is in the bin.
    """
    folder_id = await _kind_folder(folders, expense_folder_id, kind)
    return await _move_under_free_name(folders, folder_id, file_id, wanted_name)


async def _move_under_free_name(folders: Folders, folder_id: str, file_id: str, wanted_name: str) -> str:
    """Move the file into the folder under ``wanted_name``, or its next free copy name (E-D122)."""
    free, place = wanted_name, 1
    while (existing := await folders.child(folder_id, free)) is not None and existing.id != file_id:
        place += 1
        free = _numbered(wanted_name, place)
    return await folders.move_file(file_id, folder_id, free)


async def move_no_expense(
    folders: Folders, root_id: str, issued_on: date, files: Sequence[CapturedDriveFile]
) -> None:
    """Move the reader's files of a receipt that is no expense to ``00_No es gasto`` (E-D882).

    The folder is the one of the month of ``issued_on``, the receipt's date, made when missing. Each file
    keeps the name the reader gave it, or takes its next free copy name when another file holds it
    (E-D122). A file that is gone is passed over: nothing of it is left to move. So is a file Drive
    refuses to move, which is logged and stays where it is: no retry moves it. A file already there is
    left as it is, so a repeated call moves only the rest.

    Raises:
        StorageUnavailable: a failure a retry may fix; that file was not moved, nor the ones after it.
        StorageRefused: Drive refuses the month's folder itself; nothing was moved, and the caller's
            next try meets the same refusal until the folder is put right.
        SignInNeeded: the account has to sign in again; that file was not moved, nor the ones after it.
    """
    folder_id = root_id
    for name in (*month_path(issued_on.year, issued_on.month), NO_EXPENSE_FOLDER):
        folder_id = await folders.ensure_folder(folder_id, name)
    refused = []
    for file in files:
        try:
            await _move_under_free_name(folders, folder_id, file.file_id, file.name)
        except FileGone:
            continue
        except SignInNeeded:
            raise
        except StorageRefused:
            refused.append(file.file_id)  # the Drive id: a file's name carries a RUC
    if refused:
        logger.warning("Drive refused to move %s to %s; left where they are", refused, NO_EXPENSE_FOLDER)


async def held_copies(
    folders: Folders, files: Sequence[CapturedDriveFile], held_files: Mapping[str, Collection[str]]
) -> list[CapturedDriveFile]:
    """Return those of the reader's ``files`` whose bytes a file of an expense already holds (E-D882).

    ``held_files`` are the Drive ids of those expense files, by the folder each sits in. Bytes are
    compared by the md5 Drive lists: of a reader's file in the folder it was uploaded into, of an
    expense file in its own folder. A file that is no longer listed there, or that Drive gives no md5
    for, equals nothing. An expense file is never a copy of itself.

    Raises:
        StorageUnavailable: a listing failed in a way a retry may fix.
        SignInNeeded: the account has to sign in again.
    """
    held: set[str] = set()
    for folder_id, file_ids in held_files.items():
        listed = await _checksums(folders, folder_id)
        held |= {listed[file_id] for file_id in file_ids if file_id in listed}
    if not held:
        return []
    originals = {file_id for file_ids in held_files.values() for file_id in file_ids}
    uploads: dict[str, dict[str, str]] = {}
    copies = []
    for file in files:
        if file.file_id in originals:
            continue
        if file.folder_id not in uploads:
            uploads[file.folder_id] = await _checksums(folders, file.folder_id)
        if uploads[file.folder_id].get(file.file_id) in held:
            copies.append(file)
    return copies


async def _checksums(folders: Folders, folder_id: str) -> dict[str, str]:
    """Return the md5 Drive lists for each file directly in the folder, by file id (E-D882).

    Empty for a folder Drive refuses to list, such as one that is gone: no retry lists it, and nothing
    in it can be compared.
    """
    try:
        items = await folders.children(folder_id)
    except SignInNeeded:
        raise
    except StorageRefused as err:
        logger.warning("Drive refused to list a folder (%s); its files are compared with nothing", err)
        return {}
    return {item.id: item.md5 for item in items if item.md5 is not None}


async def bin_copies(folders: Folders, files: Sequence[CapturedDriveFile]) -> None:
    """Put the reader's files an expense already holds a copy of in the bin (E-D882).

    Pass only what ``held_copies`` returned. A file Drive refuses to bin is logged and stays where it
    is: no retry bins it.

    Raises:
        StorageUnavailable: a failure a retry may fix; that file was not binned, nor the ones after it.
        SignInNeeded: the account has to sign in again; the same.
    """
    binned, refused = [], []
    for file in files:
        try:
            await folders.trash_file(file.file_id)
        except SignInNeeded:
            raise
        except StorageRefused:
            refused.append(file.file_id)  # Drive ids, as in ``move_no_expense``
        else:
            binned.append(file.file_id)
    if binned:
        logger.info("an expense already holds %s; the copies left in the tray went to the bin", binned)
    if refused:
        logger.warning("Drive refused to bin %s; left where they are", refused)


def _staging_dir(data_dir: Path) -> Path:
    return data_dir / "expenses" / "staging"


def stage_path(data_dir: Path, document_id: int, ext: str) -> Path:
    """Return where a document's file waits until it can go to Drive; only allowed extensions have one."""
    mime_of(ext)
    return _staging_dir(data_dir) / f"{document_id}.{ext}"


def _write_staged(path: Path, data: bytes) -> None:
    path.parent.mkdir(mode=_STAGING_DIR_MODE, parents=True, exist_ok=True)
    path.parent.chmod(_STAGING_DIR_MODE)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, _STAGED_FILE_MODE)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)


def _read_staged(path: Path) -> bytes | None:
    """Return a staged file's bytes, or None if it is not there; a symlink in its place raises OSError."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as handle:
        return handle.read()


def _old_staged_ids(data_dir: Path) -> dict[int, Path]:
    """Return by document id the files staged long ago; names that are not ``<id>.<ext>`` are ignored.

    Another run may delete a file between the listing and its age check; that file is simply not listed.
    """
    directory = _staging_dir(data_dir)
    if not directory.is_dir():
        return {}
    cutoff = time.time() - _ORPHAN_AGE_S
    found: dict[int, Path] = {}
    for path in directory.iterdir():
        if not (path.stem.isascii() and path.stem.isdecimal() and len(path.stem) <= _MAX_ID_DIGITS):
            continue
        try:
            old = path.lstat().st_mtime < cutoff
        except FileNotFoundError:
            continue
        if old:
            found[int(path.stem)] = path
    return found


def _captured_directory(data_dir: Path) -> Path | None:
    """Return Gastos's folder of copies, or None when a link stands in its path: one is never followed."""
    directory = data_dir / CAPTURED_DIRECTORY
    return directory if directory.resolve() == data_dir.resolve() / CAPTURED_DIRECTORY else None


def keep_captured(data_dir: Path, invoice_id: int, source: Path, *, photo: bool = False) -> bool:
    """Copy a receipt's PDF, or its photo when ``source`` is an image, to Gastos's own folder (R-G61, D260).

    The copy is readable by the bot only. Capture deletes its file on its own schedule, so Gastos reads
    its copy from then on. The copy appears whole or not at all, and keeping again replaces it. Keeping a
    PDF removes the receipt's photo copy: the PDF wins. False, with nothing written, when ``source`` is no
    longer there (capture purged it after the lookup) or the folder is behind a link.
    """
    directory = _captured_directory(data_dir)
    if directory is None:
        return False
    try:
        data = source.read_bytes()
    except FileNotFoundError:
        return False
    # A downloaded photo has no suffix (capture names it ``file``): ``photo`` says what it is.
    extension = _PHOTO_SUFFIX_EXTENSION.get(source.suffix.lower(), "jpg" if photo else "pdf")
    path = directory / f"{invoice_id}.{extension}"
    part = path.with_name(path.name + _PART_SUFFIX)
    part.unlink(missing_ok=True)
    _write_staged(part, data)
    part.replace(path)
    if extension == "pdf":
        for photo_extension in _PHOTO_EXTENSIONS:
            (directory / f"{invoice_id}.{photo_extension}").unlink(missing_ok=True)
    return True


def read_captured(data_dir: Path, invoice_id: int) -> bytes | None:
    """Return Gastos's copy of the receipt's PDF, or None when it has none (R-G61)."""
    directory = _captured_directory(data_dir)
    return None if directory is None else _read_staged(directory / f"{invoice_id}.pdf")


def read_captured_photo(data_dir: Path, invoice_id: int) -> tuple[bytes, str] | None:
    """Return Gastos's copy of the receipt's photo with its extension, or None when it has none (D260)."""
    directory = _captured_directory(data_dir)
    if directory is None:
        return None
    for extension in _PHOTO_EXTENSIONS:
        data = _read_staged(directory / f"{invoice_id}.{extension}")
        if data is not None:
            return data, extension
    return None


def photo_only(data_dir: Path, invoice_id: int) -> bool:
    """Say whether Gastos holds a photo copy of the receipt and no PDF copy (D260)."""
    directory = _captured_directory(data_dir)
    if directory is None or (directory / f"{invoice_id}.pdf").is_file():
        return False
    return any((directory / f"{invoice_id}.{extension}").is_file() for extension in _PHOTO_EXTENSIONS)


def sweep_captured(data_dir: Path, keep: Collection[int]) -> None:
    """Delete every copy, finished or half written, whose invoice id is not in ``keep`` (R-G61).

    Nothing is deleted in a folder behind a link.
    """
    directory = _captured_directory(data_dir)
    if directory is None or not directory.is_dir():
        return
    for path in directory.iterdir():
        named = _CAPTURED_NAME.fullmatch(path.name)
        if named is not None and int(named[1]) not in keep:
            path.unlink(missing_ok=True)


async def stage(data_dir: Path, staged: StagedFile) -> None:
    """Write a document's file to its staging path, readable by the bot only; never over an existing file."""
    path = stage_path(data_dir, staged.document_id, staged.ext)
    await asyncio.to_thread(_write_staged, path, staged.data)


async def _remove_orphans(tx: Tx, data_dir: Path) -> None:
    """Delete old staged files whose document row does not exist: their transaction was rolled back.

    A young one may belong to a message that has not committed yet.
    """
    staged = await asyncio.to_thread(_old_staged_ids, data_dir)
    if not staged:
        return
    async with tx() as conn:
        known = await expenses.existing_document_ids(conn, list(staged))
    for document_id, path in staged.items():
        if document_id not in known:
            path.unlink(missing_ok=True)


async def sync_files(tx: Tx, env: ExpensesEnv, expense_id: int) -> list[str]:
    """Create the expense's folder, save its staged files and settle its name; return the names saved (R-G9).

    Each step commits on its own, so after ``StorageUnavailable`` a retry continues where this stopped.
    """
    async with tx() as conn:
        expense = await expenses.get(conn, expense_id)
    if expense is None:
        raise ValueError(f"no expense {expense_id}")
    folder_id = expense.folder_id
    if folder_id is None:
        folder_id, suffixed = await ensure_expense_folder(
            env.folders, env.settings.facturas_folder_id, expense, pending=lacks_invoice(expense)
        )
        async with tx() as conn:
            await changes.set_folder(conn, expense_id, folder_id, suffixed=suffixed)
    async with tx() as conn:
        documents = await expenses.documents(conn, expense_id)
    await _remove_orphans(tx, env.data_dir)
    saved: list[str] = []
    for document in documents:
        if document.file_id is not None or document.file_name is None:
            continue
        ext = Path(document.file_name).suffix.removeprefix(".")
        staged = stage_path(env.data_dir, document.id, ext)
        data = await asyncio.to_thread(_read_staged, staged)
        if data is None:
            continue
        mime = mime_of(ext)
        file_id, name = await save_file(env.folders, folder_id, document.kind, document.file_name, data, mime)
        async with tx() as conn:
            await changes.set_document_file(conn, document.id, file_id, name)
        await asyncio.to_thread(staged.unlink, missing_ok=True)
        saved.append(name)
    await _drop_suffix(tx, env, expense_id)
    return saved
