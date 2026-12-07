"""The expenses module's door for other modules: open an expense, pay, file a document, read (R-G24).

Every function takes the caller's connection and areas and checks R-G23 first. Drive is read or written before
the database when a failure must leave nothing behind; the book sheet is synced after commit by the caller.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from psycopg import AsyncConnection

from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import AREA_TITLES, FileSteps, MenuEntry, Module
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.expenses import (
    changes,
    drive,
    expenses,
    handler,
    names,
    queries,
    rights,
    screens,
    screens_new,
)
from invoicebot.modules.expenses.queries import PendingRow
from invoicebot.modules.expenses.records import (
    Document,
    Expense,
    ExpensesEnv,
    InvoiceFile,
    NewDocument,
    NewExpense,
    NewPayment,
    Payment,
    StagedFile,
)
from invoicebot.modules.expenses.rights import ExpensesDenied
from invoicebot.modules.expenses.settings import ExpenseSettings
from invoicebot.modules.expenses.texts_es import EXPENSES, PIECES

__all__ = [
    "NAME",
    "ExpensesDenied",
    "StorageUnavailable",
    "add_payment",
    "build",
    "create_expense",
    "file_document",
    "get_expense",
    "open_expenses",
]

NAME = "expenses"

Conn = AsyncConnection[Any]
_PROOF_KIND = "payment_proof"
_DOCUMENT_KINDS = frozenset({"invoice", "guia", "quote", _PROOF_KIND, "other"})
_EXTENSION = re.compile(r"[a-z0-9]{1,5}")


def _check_ext(ext: str | None) -> None:
    """Refuse an extension that could change a file's path or name (lower-case letters and digits only)."""
    if ext is not None and _EXTENSION.fullmatch(ext) is None:
        raise ValueError(f"bad file extension {ext!r}")


def _check_proof(payment: NewPayment | None, proof: bytes | None) -> None:
    """Fail before any write when a proof comes without a payment extension to name it by."""
    if proof is not None and (payment is None or payment.proof_ext is None):
        raise ValueError("a proof needs a payment with proof_ext")
    _check_ext(payment.proof_ext if payment is not None else None)


def build(erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:  # noqa: ARG001  # ModuleFactory
    """Return the expenses module (R-G1).

    Raises:
        ValueError: a seam the module needs is not wired, or ``modules.expenses`` is missing or bad.
    """
    if (
        deps is None
        or deps.folders is None
        or deps.sheets is None
        or deps.media is None
        or deps.data_dir is None
    ):
        raise ValueError("expenses needs Drive folders, the book sheet, the media seam and a data folder")
    settings = ExpenseSettings.from_erp(erp)
    return Module(
        name=NAME,
        area=rights.AREA,
        title=AREA_TITLES[rights.AREA],
        commands=(MenuEntry(handler.COMMAND, PIECES["menu_title"]),),
        button_prefix=screens.PREFIX,
        handle=handler.ExpensesHandler(
            screens.Seams(deps.folders, deps.sheets, settings, deps.data_dir, deps.media, deps.reader)
        ),
        catalog=EXPENSES,
        files=FileSteps(frozenset({screens_new.PROOF_STEP}), lambda _focus: None, screens_new.PROOF_STEP),
    )


async def _covered(conn: Conn, person: str, areas: Collection[str]) -> frozenset[str]:
    return (await queries.scope(conn, person, areas)).creators


async def _require_change(conn: Conn, areas: Collection[str], person: str, expense_id: int) -> Expense:
    expense = await expenses.get(conn, expense_id)
    if expense is None:
        raise ExpensesDenied("change")  # a missing id answers like an unseen one
    rights.require(
        areas,
        "change",
        person=person,
        created_by=expense.created_by,
        covered=await _covered(conn, person, areas),
    )
    return expense


def _staged_proof(document_id: int | None, ext: str | None, proof: bytes | None) -> StagedFile | None:
    if proof is None or document_id is None or ext is None:
        return None
    return StagedFile(document_id, ext, proof)


async def create_expense(  # noqa: PLR0913  # the plan fixes this signature (R-G24, E-D034)
    conn: Conn,
    areas: Collection[str],
    env: ExpensesEnv,
    *,
    person: str,
    opened_at: datetime,
    party_id: int,
    short_name: str,
    category_id: int,
    invoice_expected: bool = True,
    payment: NewPayment | None = None,
    proof: bytes | None = None,
    now: datetime,
) -> tuple[Expense, StagedFile | None]:
    """Open an expense with its payment; return it and the proof to stage after commit (R-G8, R-G9)."""
    rights.require(areas, "create", person=person)
    _check_proof(payment, proof)
    year, month = names.month_of(opened_at, env.tz)
    folder_nns = await drive.month_nns(env.folders, env.settings.facturas_folder_id, year, month)
    new = NewExpense(year, month, folder_nns, party_id, short_name, category_id, invoice_expected, payment)
    expense = await expenses.open_expense(conn, new, actor=person, now=now)
    if proof is None or payment is None:
        return expense, None
    document = next(d for d in await expenses.documents(conn, expense.id) if d.kind == _PROOF_KIND)
    return expense, _staged_proof(document.id, payment.proof_ext, proof)


async def add_payment(  # noqa: PLR0913  # the plan fixes this signature (R-G24, E-D034)
    conn: Conn,
    areas: Collection[str],
    env: ExpensesEnv,  # noqa: ARG001  # the plan fixes this signature (R-G24, E-D034)
    *,
    person: str,
    expense_id: int,
    payment: NewPayment,
    proof: bytes | None,
    now: datetime,
) -> tuple[Payment, StagedFile | None]:
    """Add a payment the person may change; return it and the proof to stage after commit (R-G11)."""
    _check_proof(payment, proof)
    await _require_change(conn, areas, person, expense_id)
    added = await changes.add_payment(conn, expense_id, payment, actor=person, now=now)
    return added, _staged_proof(added.proof_document_id, payment.proof_ext, proof)


async def _file_name(conn: Conn, expense_id: int, kind: str, ext: str, label: str | None) -> str:
    """Name a non-invoice file after its place among the expense's filed documents of that kind."""
    filed = [d for d in await expenses.documents(conn, expense_id) if d.kind == kind and not d.expected]
    return drive.file_name_for(kind, ext=ext, n=len(filed) + 1, label=label)


def _invoice_fields(
    invoice: tuple[str, str, Decimal | None, str | None] | None,
) -> tuple[Literal["factura", "boleta"], str, Decimal, str]:
    """Return the invoice's kind, document, total and currency; ``ValueError`` when one is missing."""
    if invoice is None:
        raise ValueError("an invoice needs its kind, document, total and currency")
    kind, doc, total, currency = invoice
    if total is None or currency is None:
        raise ValueError("an invoice needs its kind, document, total and currency")
    if kind == "factura":
        return "factura", doc, total, currency
    if kind == "boleta":
        return "boleta", doc, total, currency
    raise ValueError(f"unknown invoice kind {kind!r}")


async def _folder_of(conn: Conn, env: ExpensesEnv, expense: Expense) -> str:
    """Return the expense's Drive folder, creating and recording it when it is missing."""
    if expense.folder_id is not None:
        return expense.folder_id
    folder_id = await drive.ensure_expense_folder(env.folders, env.settings.facturas_folder_id, expense)
    await changes.set_folder(conn, expense.id, folder_id)
    return folder_id


async def file_document(  # noqa: PLR0913  # the plan fixes this signature (R-G24, E-D034)
    conn: Conn,
    areas: Collection[str],
    env: ExpensesEnv,
    *,
    person: str,
    expense_id: int,
    kind: str,
    label: str | None,
    data: bytes,
    ext: str,
    mime: str,
    invoice: tuple[str, str, Decimal | None, str | None] | None,
    now: datetime,
) -> Document:
    """Save the file on Drive, then record it; an invoice is filed only once saved (R-G11, R-G14)."""
    _check_ext(ext)
    if kind not in _DOCUMENT_KINDS:
        raise ValueError(f"unknown document kind {kind!r}")
    expense = await _require_change(conn, areas, person, expense_id)
    if expense.state == "cancelled":
        raise ValueError(f"expense {expense.number} is cancelled")
    fields = _invoice_fields(invoice) if kind == "invoice" else None
    if fields is None:
        name = await _file_name(conn, expense.id, kind, ext, label)
    else:
        name = drive.file_name_for("invoice", ext=ext, doc=fields[1], invoice_kind=fields[0].capitalize())
    folder_id = await _folder_of(conn, env, expense)
    file_id = await drive.save_file(env.folders, folder_id, kind, name, data, mime)
    if fields is None:
        new = NewDocument(expense.id, kind, False, label, file_id, name)
        return await changes.file_document(conn, new, actor=person, now=now)
    filed = InvoiceFile(fields[0], fields[1], fields[2], fields[3], file_id, name)
    await changes.file_invoice(conn, expense.id, filed, actor=person, now=now)
    documents = await expenses.documents(conn, expense.id)
    return next(d for d in documents if d.kind == "invoice" and d.file_id == file_id)


async def get_expense(conn: Conn, areas: Collection[str], *, person: str, expense_id: int) -> Expense | None:
    """Return the expense when the person may view it, else None."""
    if not rights.allowed(areas, "view", person=person, created_by=person):
        return None
    scope = await queries.scope(conn, person, areas)
    return await queries.visible(conn, scope, expense_id)


async def open_expenses(
    conn: Conn,
    areas: Collection[str],
    *,
    person: str,
    offset: int = 0,
    limit: int = 9,
) -> list[PendingRow]:
    """Return a page of the open expenses the person sees that still lack something."""
    if not rights.allowed(areas, "view", person=person, created_by=person):
        return []
    scope = await queries.scope(conn, person, areas)
    return await queries.pending(conn, scope, offset=offset, limit=limit)
