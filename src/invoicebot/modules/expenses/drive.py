"""An expense's folders and files on Drive; the bot only adds, never moves or deletes (R-G8 to R-G10)."""

from __future__ import annotations

import mimetypes
import os
from pathlib import Path

from invoicebot.kernel.storage import Folders
from invoicebot.modules.expenses import changes, expenses, names
from invoicebot.modules.expenses.records import Expense, ExpensesEnv, Tx

#: The expenses folder of a month, under ``<YYYY>/<MM>``.
MONTH_FOLDER = "Compras - Pagos"

#: The subfolder each document kind goes into; ``invoice`` and ``other`` sit in the expense folder itself.
SUBFOLDERS = {"payment_proof": "Comprobantes", "quote": "Cotizaciones", "guia": "Guias"}

_STAGED_FILE_MODE = 0o600
_FALLBACK_MIME = "application/octet-stream"


def _month_path(year: int, month: int) -> tuple[str, str, str]:
    return (str(year), f"{month:02d}", MONTH_FOLDER)


async def month_nns(folders: Folders, root_id: str, year: int, month: int) -> set[int]:
    """Return the payee numbers already used by the folders of a month; nothing is created (R-G8)."""
    parent_id = root_id
    for name in _month_path(year, month):
        found = await folders.child(parent_id, name)
        if found is None:
            return set()
        parent_id = found.id
    numbers = (names.nn_prefix(item.name) for item in await folders.children(parent_id))
    return {number for number in numbers if number is not None}


async def ensure_expense_folder(folders: Folders, root_id: str, expense: Expense) -> str:
    """Return the id of the expense's folder, creating each missing level (R-G9)."""
    parent_id = root_id
    for name in (*_month_path(expense.year, expense.month), expense.folder_name):
        parent_id = await folders.ensure_folder(parent_id, name)
    return parent_id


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
    return f"{(label or kind).replace('/', '-')}.{ext}"


async def save_file(
    folders: Folders, expense_folder_id: str, kind: str, name: str, data: bytes, mime: str
) -> str:
    """Save a file in the folder its kind belongs to and return its Drive id.

    A file of that name already there is the one an earlier, unrecorded attempt saved, so it is reused.
    """
    subfolder = SUBFOLDERS.get(kind)
    folder_id = (
        expense_folder_id if subfolder is None else await folders.ensure_folder(expense_folder_id, subfolder)
    )
    existing = await folders.child(folder_id, name)
    if existing is not None:
        return existing.id
    return await folders.put_file(folder_id, name, data, mime)


def stage_path(data_dir: Path, document_id: int, ext: str) -> Path:
    """Return where a document's file waits until it can go to Drive."""
    return data_dir / "expenses" / "staging" / f"{document_id}.{ext}"


def stage(data_dir: Path, document_id: int, ext: str, data: bytes) -> None:
    """Write a document's file to its staging path, readable by the bot only."""
    path = stage_path(data_dir, document_id, ext)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, _STAGED_FILE_MODE)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)


async def sync_files(tx: Tx, env: ExpensesEnv, expense_id: int) -> list[str]:
    """Create the expense's folder and save its staged files; return the names saved (R-G9).

    Each step commits on its own, so after ``StorageUnavailable`` a retry continues where this stopped.
    """
    async with tx() as conn:
        expense = await expenses.get(conn, expense_id)
    if expense is None:
        raise ValueError(f"no expense {expense_id}")
    folder_id = expense.folder_id
    if folder_id is None:
        folder_id = await ensure_expense_folder(env.folders, env.settings.facturas_folder_id, expense)
        async with tx() as conn:
            await changes.set_folder(conn, expense_id, folder_id)
    async with tx() as conn:
        documents = await expenses.documents(conn, expense_id)
    saved: list[str] = []
    for document in documents:
        if document.file_id is not None or document.file_name is None:
            continue
        ext = Path(document.file_name).suffix.removeprefix(".")
        staged = stage_path(env.data_dir, document.id, ext)
        if not staged.exists():
            continue
        mime = mimetypes.guess_type(document.file_name)[0] or _FALLBACK_MIME
        file_id = await save_file(
            env.folders, folder_id, document.kind, document.file_name, staged.read_bytes(), mime
        )
        async with tx() as conn:
            await changes.set_document_file(conn, document.id, file_id)
        staged.unlink()
        saved.append(document.file_name)
    return saved
