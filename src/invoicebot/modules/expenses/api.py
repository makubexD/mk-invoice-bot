"""The expenses module's door for other modules: open an expense, pay, file a document, read (R-G24).

Every function takes the caller's connection and areas and checks R-G23 first. Drive is read or written before
the database when a failure must leave nothing behind; the book sheet is synced after commit by the caller.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from pathlib import PurePath
from typing import Any, Final, Literal

from psycopg import AsyncConnection

from invoicebot.channels.base import Button
from invoicebot.kernel.capture_lookup import CapturedDriveFile
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.files import MediaFile, MediaRefused, agrees
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.storage import (
    DriveItem,
    FileGone,
    Folders,
    SheetValues,
    SignInNeeded,
    StorageRefused,
    StorageUnavailable,
)
from invoicebot.kernel.wiring import SeamSlot
from invoicebot.modules.expenses import (
    book,
    candidates,
    capture_store,
    changes,
    container_question,
    containers,
    drive,
    expenses,
    hand_rows,
    mail_auto,
    mail_auto_run,
    mail_filing,
    mail_listing,
    names,
    queries,
    rights,
    screens,
    screens_unknown,
)
from invoicebot.modules.expenses.audit import audit_change
from invoicebot.modules.expenses.book import Correction, NewIncome
from invoicebot.modules.expenses.book_load import BookLoad, Difference
from invoicebot.modules.expenses.book_load import load as load_book
from invoicebot.modules.expenses.changes import ExpenseMoved, JoinRefused
from invoicebot.modules.expenses.copy import tab_refusal as refuse_copy_tab
from invoicebot.modules.expenses.door import (
    PaymentShown,
    Standing,
    changeable,
    env_from,
    file_extension,
    may_change,
    proof_extension,
    settle,
    short_name,
    shown,
    standings,
    sync,
)
from invoicebot.modules.expenses.mail_door import MailDoor, MailRef
from invoicebot.modules.expenses.mail_filing import MailFiled
from invoicebot.modules.expenses.queries import PendingRow
from invoicebot.modules.expenses.reading import typed_amount, typed_date
from invoicebot.modules.expenses.records import (
    AdoptedExpense,
    BookRow,
    Document,
    Expense,
    ExpensesEnv,
    InvoiceFile,
    NewDocument,
    NewExpense,
    NewPayment,
    Payment,
    StagedFile,
    Tx,
)
from invoicebot.modules.expenses.rights import ExpensesDenied
from invoicebot.modules.expenses.settings import CASH_CODE, Account, BookSettings, ExpenseSettings, account_of

__all__ = [
    "AUTO_ASKED",
    "AUTO_GONE",
    "AUTO_OFF",
    "AUTO_REGISTERED",
    "CASH_CODE",
    "INCOME_KEYS",
    "PICKUP_DONE",
    "PICKUP_REFUSED",
    "Account",
    "BookLoad",
    "BookMove",
    "BookSettings",
    "Correction",
    "Difference",
    "Expense",
    "ExpenseMoved",
    "ExpensesDenied",
    "ExpensesEnv",
    "JoinRefused",
    "JoinResult",
    "MailDoor",
    "MailFiled",
    "MailRef",
    "NewIncome",
    "NewPayment",
    "Payment",
    "PaymentShown",
    "RowHook",
    "StagedFile",
    "Standing",
    "StorageUnavailable",
    "abroad_mail_button",
    "account_of",
    "account_of_erp",
    "add_income",
    "add_note",
    "add_payment",
    "add_refund",
    "answer_line_by_name",
    "ask_container",
    "ask_line_again",
    "auto_register_mail",
    "book_moves",
    "containers",
    "correct_income",
    "create_expense",
    "env_from",
    "file_document",
    "file_extension",
    "file_mail",
    "get_expense",
    "income_facts",
    "invoice_filed",
    "load_book",
    "may_change",
    "open_expense",
    "open_expenses",
    "pick_up_mail_address",
    "present_moves",
    "proof_extension",
    "receipt_held_lines",
    "refuse_copy_tab",
    "repayment",
    "save_once",
    "settle",
    "short_name",
    "shown",
    "sol_accounts",
    "standings",
    "sync",
    "typed_amount",
    "typed_date",
]


logger = logging.getLogger(__name__)

Conn = AsyncConnection[Any]
#: The settings a module that records money in follows, so a change in /admin reaches it too.
INCOME_KEYS = ("expenses.book", "expenses.cash_sheet_code")
_PROOF_KIND = "payment_proof"
_DOCUMENT_KINDS = frozenset({"invoice", "guia", "quote", _PROOF_KIND, "other"})
_EXTENSION = re.compile(r"[a-z0-9]{1,5}")


@dataclass(frozen=True)
class BookMove:
    """A present book row that may be marked as a tax payment or refund credit (R-TX5, E-D771)."""

    id: int
    day: date
    account: str
    concept: str
    amount: Decimal


async def book_moves(conn: Conn, *, out: bool, since: date) -> list[BookMove]:
    """Return the book's present soles moves in ``out``'s direction from ``since``, newest first (R-TX5)."""
    cur = await conn.execute(
        """
        SELECT id, row_date, sheet_code, concept, CASE WHEN %s THEN out_pen ELSE in_pen END AS amount
        FROM expenses_book_rows
        WHERE state = 'present' AND row_date >= %s
          AND (CASE WHEN %s THEN out_pen ELSE in_pen END) > 0
        ORDER BY row_date DESC, id DESC
        """,
        (out, since, out),
    )
    return [BookMove(*row) for row in await cur.fetchall()]


async def present_moves(conn: Conn, ids: Collection[int]) -> list[BookMove]:
    """Return the given book rows that are still present, oldest first (R-TX5, E-D771)."""
    cur = await conn.execute(
        """
        SELECT id, row_date, sheet_code, concept, coalesce(nullif(out_pen, 0), in_pen, out_pen) AS amount
        FROM expenses_book_rows
        WHERE id = ANY(%s) AND state = 'present'
        ORDER BY row_date, id
        """,
        (list(ids),),
    )
    return [BookMove(*row) for row in await cur.fetchall()]


def _check_ext(ext: str | None) -> None:
    """Refuse an extension that could change a file's path or name (lower-case letters and digits only)."""
    if ext is not None and _EXTENSION.fullmatch(ext) is None:
        raise ValueError(f"bad file extension {ext!r}")


def _check_proof(payment: NewPayment | None, proof: bytes | None) -> None:
    """Fail before any write when a proof comes without a payment extension to name it by."""
    if proof is not None and (payment is None or payment.proof_ext is None):
        raise ValueError("a proof needs a payment with proof_ext")
    _check_ext(payment.proof_ext if payment is not None else None)


async def _require_change(conn: Conn, areas: Collection[str], person: str, expense_id: int) -> Expense:
    expense = await changeable(conn, areas, person, expense_id)
    if expense is None:
        raise ExpensesDenied("change")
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
    issued_on: date | None = None,
    now: datetime,
) -> tuple[Expense, StagedFile | None]:
    """Open an expense with its payment; return it and the proof to stage before the commit (R-G8, R-G9).

    Folder and number take the month of the first payment; with none yet, the month of ``issued_on`` when
    it is known, else of ``opened_at`` (R-G8). A later payment or refund never moves them.
    """
    rights.require(areas, "create", person=person)
    _check_proof(payment, proof)
    if payment is not None:
        year, month = payment.paid_on.year, payment.paid_on.month
    elif issued_on is not None:
        year, month = issued_on.year, issued_on.month
    else:
        year, month = names.month_of(opened_at, env.tz)
    folder_nns = await drive.month_nns(env.folders, env.settings.facturas_folder_id, year, month)
    new = NewExpense(
        year,
        month,
        folder_nns,
        party_id,
        short_name,
        category_id,
        invoice_expected,
        payment,
        folder_label=env.settings.folder_labels.get(category_id, ""),
    )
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


def _check_income(income: NewIncome) -> None:
    if income.currency not in ("PEN", "USD") or income.currency != income.account.currency:
        raise ValueError("an income is in its account's currency, soles or dollars")
    if not income.amount.is_finite() or income.amount <= 0:
        raise ValueError("an income is more than zero")
    if not income.concept.strip():
        raise ValueError("an income needs a concept")


async def add_income(
    conn: Conn,
    areas: Collection[str],
    income: NewIncome,
    *,
    person: str,
    ref: str,
    now: datetime,
) -> int:
    """Record money in with no expense, once per receipt ``ref``; return its book row's id (R-Q16)."""
    rights.require(areas, "income", person=person)
    _check_income(income)
    if not ref:
        raise ValueError("an income needs the receipt it belongs to")
    return await book.record_income(conn, income, ref=ref, actor=person, now=now)


async def correct_income(  # noqa: PLR0913  # the same shape as the other door functions (R-G24)
    tx: Tx,
    areas: Collection[str],
    sheets: SheetValues,
    settings: BookSettings,
    row_id: int,
    income: NewIncome,
    *,
    person: str,
    now: datetime,
) -> Correction:
    """Correct a money-in row after the commit, as it reaches the sheet (R-Q16)."""
    rights.require(areas, "income", person=person)
    _check_income(income)
    return await book.correct_income(tx, sheets, settings, row_id, income, actor=person, now=now)


async def add_refund(  # noqa: PLR0913  # the same signature as add_payment (R-Q16)
    conn: Conn,
    areas: Collection[str],
    env: ExpensesEnv,
    *,
    person: str,
    expense_id: int,
    payment: NewPayment,
    proof: bytes | None,
    now: datetime,
) -> tuple[Payment, StagedFile | None]:
    """Add money that came back on an expense: a payment in, with its own book row (R-Q16, E-D145)."""
    refund = replace(payment, direction="in")
    return await add_payment(
        conn, areas, env, person=person, expense_id=expense_id, payment=refund, proof=proof, now=now
    )


@dataclass(frozen=True)
class JoinResult:
    """The two expenses of a join as they stand after it: the one that stays and the one closed (R-G74)."""

    kept: Expense
    closed: Expense


async def join_expenses(
    conn: Conn, areas: Collection[str], *, person: str, expense_id: int, other_id: int, now: datetime
) -> JoinResult:
    """Join two expenses of one order; the person needs the right to cancel both (R-G74, R-G23).

    Raises:
        ValueError: both ids are the same expense.
        ExpensesDenied: the person may not cancel one of them, or cannot see it.
        ExpenseMoved: one was already joined into another.
        JoinRefused: a rule of R-G74 forbids this join.
    """
    if expense_id == other_id:
        raise ValueError("an expense cannot be joined with itself")
    scope = await queries.scope(conn, person, areas)
    for expense_id_ in (expense_id, other_id):
        expense = await queries.visible(conn, scope, expense_id_)
        if expense is None:
            raise ExpensesDenied("cancel")
        rights.require(areas, "cancel", person=person, created_by=expense.created_by, covered=scope.creators)
    kept = await changes.join(conn, expense_id, other_id, actor=person, now=now)
    closed_id = other_id if kept.id == expense_id else expense_id
    closed = await expenses.get(conn, closed_id)
    assert closed is not None  # noqa: S101  # nosec B101  # join just closed it
    return JoinResult(kept, closed)


def open_expense(expense_id: int, title: str) -> Button:
    """Return the button, titled by the caller, that opens the expense's card (R-Q16)."""
    return Button(id=f"{screens.PREFIX}card_{expense_id}", title=title)


def abroad_mail_button(entry_id: int, title: str) -> Button:
    """Return the button, titled by the caller, that registers a listed mail's receipt from abroad (R-G80)."""
    return screens.TABLE.button("abroadmail", title, entry_id)


#: What :func:`pick_up_mail_address` says: the address is listed (now or before), or the catalog refused it.
PICKUP_DONE: Final = "done"
PICKUP_REFUSED: Final = "refused"


async def pick_up_mail_address(
    conn: Conn, *, expense_id: int, sender: str, entry_id: int, actor: str, now: datetime
) -> str:
    """List the sender of a mail linked by the abroad-receipt button on the expense's seller (E-D894, R-G81).

    For a mail linked before its address was listed. The admin's "Sí" that linked it was the act of listing,
    so ``actor`` is that person and the catalog's admin right is the one they had then. Idempotent: an address
    already listed changes nothing. Returns ``PICKUP_DONE`` or ``PICKUP_REFUSED`` (a full list, another
    vendor's address, a hidden seller, a seller with a RUC); each writes its audit line.
    """
    expense = await expenses.get(conn, expense_id)
    if expense is None:
        return PICKUP_REFUSED
    result = await mail_listing.list_address(
        conn,
        frozenset({"admin"}),
        expense,
        sender,
        entry_id=entry_id,
        actor=actor,
        now=now,
        via=mail_listing.VIA_PICKUP,
    )
    return PICKUP_DONE if result in mail_listing.LISTED_OK else PICKUP_REFUSED


#: What :func:`auto_register_mail` says: registered, asked about, no longer pending, or the module is off.
AUTO_REGISTERED = mail_auto_run.REGISTERED
AUTO_ASKED = mail_auto_run.ASKED
AUTO_GONE = mail_auto_run.GONE
AUTO_OFF = mail_auto_run.OFF


async def _create_and_file(  # noqa: PLR0913  # one act
    conn: Conn,
    env: ExpensesEnv,
    *,
    party_id: int,
    short_name: str,
    category_id: int,
    payment: NewPayment,
    receipt_no: str,
    data: bytes,
    now: datetime,
) -> Expense:
    """Open a receipt from abroad's expense with its one payment and file the receipt (R-G78), by the bot."""
    person = mail_auto.AUTO_ACTOR
    opened, _ = await create_expense(
        conn,
        rights.OWNER_AREAS,
        env,
        person=person,
        opened_at=now,
        party_id=party_id,
        short_name=short_name,
        category_id=category_id,
        payment=payment,
        now=now,
    )
    await file_document(
        conn,
        rights.OWNER_AREAS,
        env,
        person=person,
        expense_id=opened.id,
        kind="invoice",
        label=None,
        data=data,
        ext="pdf",
        mime=drive.mime_of("pdf"),
        invoice=("recibo", receipt_no, payment.amount, payment.currency),
        now=now,
    )
    return await expenses.get(conn, opened.id) or opened


async def auto_register_mail(task: TaskContext, slot: SeamSlot, entry_id: int) -> str:
    """Read one pending listed mail and register its receipt from abroad by itself, or ask about it (R-G81).

    Each mail is decided alone; the expense, the receipt's filing, the mail's link and its state are written
    in one transaction. Returns ``AUTO_REGISTERED``, ``AUTO_ASKED`` (it stays pending with its button),
    ``AUTO_GONE`` (no longer pending) or ``AUTO_OFF`` (expenses is off or lacks the mailbox or the reader).

    Raises:
        StorageUnavailable: the mailbox or Drive failed; nothing was written, so the caller counts a try.
        RuntimeError: ``expenses`` is not built.
    """
    held = slot.held
    if not isinstance(held, screens.Seams):
        return AUTO_OFF
    ops = mail_auto_run.Ops(_create_and_file, InvoiceAlreadyFiled)
    return (await mail_auto_run.register(task, held, entry_id, ops)).outcome


async def ask_container(ctx: ModuleContext, slot: SeamSlot, expense: Expense) -> None:
    """Ask which container a gasto belongs to, with the expenses module's seams (R-W6).

    Raises:
        RuntimeError: ``expenses`` is not built; ask ``ctx.module_on`` first.
    """
    seams = slot.held
    if not isinstance(seams, screens.Seams):
        raise RuntimeError("expenses is not built")
    await container_question.ask(ctx, seams, expense)


#: What runs in the transaction that writes a book row for an answered bank line (E-D876).
RowHook = screens_unknown.RowHook


def _expenses_seams(slot: SeamSlot) -> screens.Seams:
    seams = slot.held
    if not isinstance(seams, screens.Seams):
        raise RuntimeError("expenses is not built")
    return seams


async def receipt_held_lines(conn: Conn) -> frozenset[tuple[str, int, int, int]]:
    """Return the bank lines an asked or ready receipt holds as its payment (R-G58)."""
    return await capture_store.held_lines(conn)


def sol_accounts(slot: SeamSlot) -> frozenset[str]:
    """Return the codes of the bank accounts in soles (R-TX16).

    Raises:
        RuntimeError: ``expenses`` is not built.
    """
    return frozenset(
        account.code for account in _expenses_seams(slot).settings.accounts if account.currency == "PEN"
    )


def answer_line_by_name(
    ctx: ModuleContext, slot: SeamSlot, key: tuple[str, int, int, int], name: str, on_row: RowHook
) -> None:
    """Answer the open bank line ``key`` as a movement called ``name`` once the turn commits (R-TX16, E-D876).

    The book row, the line's answer and ``on_row`` share one transaction; the next question follows.

    Raises:
        RuntimeError: ``expenses`` is not built.
    """
    screens_unknown.answer_by_name(ctx, _expenses_seams(slot), key, name, on_row)


def ask_line_again(ctx: ModuleContext, slot: SeamSlot, key: tuple[str, int, int, int]) -> None:
    """Send the plain unknown-line question of ``key`` once the turn commits (R-TX16).

    Raises:
        RuntimeError: ``expenses`` is not built.
    """
    screens_unknown.ask_again(ctx, _expenses_seams(slot), key)


async def _file_name(conn: Conn, expense_id: int, kind: str, ext: str, label: str | None) -> str:
    """Name a non-invoice file after its place among its kind, never as a recorded one (R-G10).

    A name already on Drive is taken for an earlier attempt's file and not uploaded again. The place
    counts the kind's documents that have a file name: an expected one counts once it is filled.
    """
    await expenses.lock_for_naming(conn, expense_id)
    documents = await expenses.documents(conn, expense_id)
    used = {d.file_name for d in documents}
    refunds = names.PROOF_PREFIXES["in"]  # numbered apart from the payments' proofs
    named = [d.file_name for d in documents if d.kind == kind and d.file_name is not None]
    place = 1 if kind == "other" else 1 + sum(not taken.startswith(refunds) for taken in named)
    while (name := drive.file_name_for(kind, ext=ext, n=place, label=label)) in used:
        place += 1
    return name


def _invoice_fields(
    invoice: tuple[str, str, Decimal | None, str | None] | None,
) -> tuple[Literal["factura", "boleta", "recibo"], str, Decimal, str]:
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
    if kind == "recibo":
        return "recibo", doc, total, currency
    raise ValueError(f"unknown invoice kind {kind!r}")


async def _folder_of(conn: Conn, env: ExpensesEnv, expense: Expense, *, pending: bool) -> str:
    """Return the expense's Drive folder, creating and recording it when it is missing."""
    if expense.folder_id is not None:
        return expense.folder_id
    # shortcut: if the caller rolls back, a suffixed folder stays unflagged and keeps its name (E-D144).
    folder_id, suffixed = await drive.ensure_expense_folder(
        env.folders, env.settings.facturas_folder_id, expense, pending=pending
    )
    await changes.set_folder(conn, expense.id, folder_id, suffixed=suffixed)
    return folder_id


class InvoiceAlreadyFiled(ValueError):
    """The expense has its invoice, or the vendor's number is on another expense, since the caller looked."""


class NoFileToSave(Exception):
    """The reader's Drive file is gone and Gastos holds no copy of it: nothing was filed (E-D882)."""


def _own_file(
    env: ExpensesEnv, move_from: CapturedDriveFile | None, data: bytes | None
) -> CapturedDriveFile | None:
    """Return the reader's Drive file when Gastos may move it: only one of its own Google account (E-D882).

    Raises:
        ValueError: there is neither such a file nor bytes to upload.
    """
    source = move_from if move_from is not None and drive.may_move(env.settings, move_from) else None
    if source is None and data is None:
        raise ValueError("a document needs its bytes, or a Drive file of Gastos' own account to move")
    return source


def _check_kind(kind: str, file_name: str | None) -> None:
    """Refuse an unknown document kind, and a caller's name for an invoice, named after its document."""
    if kind not in _DOCUMENT_KINDS:
        raise ValueError(f"unknown document kind {kind!r}")
    if kind == "invoice" and file_name is not None:
        raise ValueError("an invoice is named after its document, never by the caller")


async def _require_live(conn: Conn, areas: Collection[str], person: str, expense_id: int) -> Expense:
    """Return the expense this person may change; a cancelled one takes no document (``ValueError``)."""
    expense = await _require_change(conn, areas, person, expense_id)
    if expense.state == "cancelled":
        raise ValueError(f"expense {expense.number} is cancelled")
    return expense


async def _moved(
    folders: Folders, folder_id: str, kind: str, name: str, source: CapturedDriveFile, *, has_copy: bool
) -> tuple[str, str] | None:
    """Move the reader's file into the expense folder; return its Drive id and the name it has there (E-D882).

    None when the file is to be uploaded instead: it is gone, or Drive refused the move and Gastos has its
    own copy (``has_copy``). A failure a retry may fix is raised as an upload's is; a move already done is
    a no-op for the caller's retry.

    Raises:
        SignInNeeded: the account has to sign in again; an upload would fail the same way.
        StorageRefused: Drive refused the move and there is no copy: the file is alive, so a later call
            may move it.
    """
    try:
        return source.file_id, await drive.move_saved(folders, folder_id, kind, source.file_id, name)
    except SignInNeeded:
        raise
    except FileGone:
        return None
    except StorageRefused:
        if not has_copy:
            raise
        # shortcut: the reader's file stays in 00_Por registrar and nothing cleans it up (E-D882).
        logger.warning("Drive refused to move the reader's file %s; Gastos' copy is uploaded", source.file_id)
        return None


async def file_document(  # noqa: PLR0913  # the plan fixes this signature (R-G24, E-D034)
    conn: Conn,
    areas: Collection[str],
    env: ExpensesEnv,
    *,
    person: str,
    expense_id: int,
    kind: str,
    label: str | None,
    data: bytes | None,
    ext: str,
    mime: str,
    invoice: tuple[str, str, Decimal | None, str | None] | None,
    now: datetime,
    existing_file_id: str | None = None,
    move_from: CapturedDriveFile | None = None,
    file_name: str | None = None,
) -> Document:
    """Save the file on Drive, then record it; an invoice is filed only once saved (R-G11, R-G14).

    ``file_name`` names a document that is not an invoice, in place of the name its place among its kind
    gives it: a captured receipt's photo and XML have their own (R-G10, E-D882). A name another file
    holds in the folder still takes the next free one (E-D122).

    With ``existing_file_id`` the file is already in Drive, in the expense's folder: it is recorded under
    its own id and name, and nothing is uploaded (R-G71).

    With ``move_from``, a file capture's reader uploaded with Gastos' own Google account, that file is
    moved into the expense's folder under the document's name and recorded under its own id; nothing is
    uploaded (E-D882). ``data`` is Gastos' own copy: it is uploaded when the reader's file is gone or
    Drive refuses the move, and always for a file of another account. It may be None only with a file
    that can be moved.

    It may create the expense's folder, so the caller holds ``env.lock`` around the call, taken before
    its transaction locks or updates the expense row.

    Raises:
        NoFileToSave: the reader's file is gone and there is no ``data``; nothing is recorded.
        StorageUnavailable: Drive failed; roll back, and a retry moves or saves the file once.
        ValueError: among others, no ``data`` and no file that can be moved, or a ``file_name`` for an
            invoice; Drive is not called.
    """
    source = _own_file(env, move_from, data)
    _check_ext(ext)
    _check_kind(kind, file_name)
    await _require_live(conn, areas, person, expense_id)
    fields = _invoice_fields(invoice) if kind == "invoice" else None
    await expenses.lock_for_naming(conn, expense_id)  # a filing that commits later waits here
    expense = await _require_live(conn, areas, person, expense_id)
    if fields is not None:
        await changes.lock_number(conn, expense.party_id, fields[1])  # a saver of the same number waits here
    if fields is not None and (
        expense.invoice_state == "filed" or await changes.number_taken(conn, expense.party_id, fields[1])
    ):
        # Another path filed one while this file downloaded: nothing is saved over it (R-G40).
        raise InvoiceAlreadyFiled(expense.number)
    if fields is None:
        name = file_name or await _file_name(conn, expense.id, kind, ext, label)
    else:
        named = drive.file_name_for("invoice", ext=ext, doc=fields[1], invoice_kind=fields[0].capitalize())
        name = str(PurePath(named).with_suffix(f".{ext}"))  # a photo keeps its extension (E-D494)
    if existing_file_id is not None:
        facts = await env.folders.look(existing_file_id)
        if facts is None or facts.is_folder:
            raise ExistingFileGone(existing_file_id)
        file_id, name = existing_file_id, facts.name
    else:
        # With no copy the filing may not happen (NoFileToSave), so an invoice's folder is pending too.
        pending = (fields is None or data is None) and drive.lacks_invoice(expense)
        folder_id = await _folder_of(conn, env, expense, pending=pending)
        placed = None
        if source is not None:
            placed = await _moved(env.folders, folder_id, kind, name, source, has_copy=data is not None)
        if placed is None and data is not None:
            placed = await drive.save_file(env.folders, folder_id, kind, name, data, mime)
        if placed is None:
            raise NoFileToSave(name)
        file_id, name = placed
    if fields is None:
        new = NewDocument(expense.id, kind, False, label, file_id, name)
        return await changes.file_document(conn, new, actor=person, now=now)
    filed = InvoiceFile(fields[0], fields[1], fields[2], fields[3], file_id, name)
    await changes.file_invoice(conn, expense.id, filed, actor=person, now=now)
    documents = await expenses.documents(conn, expense.id)
    return next(d for d in documents if d.kind == "invoice" and d.file_id == file_id)


async def file_mail(  # noqa: PLR0913  # the same shape as file_document (R-G24)
    conn: Conn,
    areas: Collection[str],
    env: ExpensesEnv,
    *,
    person: str,
    expense_id: int,
    files: Sequence[MediaFile],
    as_invoice: bool,
    now: datetime,
) -> MailFiled:
    """File a mail's files on the expense: the invoice when asked and readable, the rest as other documents.

    The caller holds ``env.lock`` as for :func:`file_document`, and runs ``sync`` after the commit when an
    invoice was filed.

    Raises:
        ExpensesDenied: this person may not change the expense.
        StorageUnavailable: Drive could not save a file; roll back, and a retry saves each once.
    """
    await expenses.lock_for_naming(conn, expense_id)
    expense = await _require_change(conn, areas, person, expense_id)
    taken, skipped = mail_filing.accepted(files)
    company = candidates.company_on(env.company_ruc, now, env.tz)
    invoice = await mail_filing.invoice_in(conn, expense, taken, env.reader, company) if as_invoice else None
    if invoice is not None:
        taken.sort(key=lambda file: file.data != invoice.pdf)  # first, so its folder is not a pending one
    saved: list[str] = []
    for file in taken:
        is_invoice = invoice is not None and not saved
        document = await file_document(
            conn,
            areas,
            env,
            person=person,
            expense_id=expense_id,
            kind="invoice" if is_invoice else "other",
            label=None if is_invoice else mail_filing.label(file),
            data=file.data,
            ext=file_extension(file.mime) or "",
            mime=file.mime,
            invoice=(invoice.kind, invoice.doc, invoice.total, invoice.currency)
            if invoice is not None and is_invoice
            else None,
            now=now,
        )
        saved.append(document.file_name or "")
    return MailFiled(tuple(saved), invoice is not None, skipped)


async def add_note(conn: Conn, now: datetime, person: str, expense_id: int, note: str) -> str:
    """Keep ``note`` in the expense's history, in the caller's transaction (R-Q75).

    No money, state or row changes, so it asks no right of its own. Returns the expense's number.

    Raises:
        LookupError: there is no such expense.
    """
    number = (await shown(conn, expense_id)).number
    await audit_change(conn, now, person, "note", number, {"note": note})
    return number


async def invoice_filed(conn: Conn, party_id: int, doc: str) -> bool:
    """Whether an expense of this vendor that is not annulled already has ``doc`` as its invoice (R-G40)."""
    return await changes.number_taken(conn, party_id, doc)


async def repayment(conn: Conn, expense_id: int) -> Literal["open", "paid", "cancelled"]:
    """Say whether the expense was annulled, or paid up to its invoice total (R-G40).

    Only payments in the invoice's currency count. No rights check: nothing of the expense is shown.

    Raises:
        LookupError: there is no such expense.
    """
    expense = await expenses.get(conn, expense_id)
    if expense is None:
        raise LookupError(f"no expense {expense_id}")
    if expense.state == "cancelled":
        return "cancelled"
    if expense.invoice_total is None or expense.invoice_currency is None:
        return "open"
    paid = await changes.paid(conn, expense_id)
    done = paid.get(expense.invoice_currency, Decimal(0)) >= expense.invoice_total
    return "paid" if done else "open"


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
    limit: int | None = 9,
) -> list[PendingRow]:
    """Return a page of the open expenses the person sees that still lack something; all with no limit."""
    if not rights.allowed(areas, "view", person=person, created_by=person):
        return []
    scope = await queries.scope(conn, person, areas)
    return await queries.pending(conn, scope, offset=offset, limit=limit)


def account_of_erp(erp: ErpConfig) -> str:
    """Return the Google account whose Drive and Sheets expenses uses (E-D049).

    Raises:
        ValueError: ``modules.expenses`` is missing or bad.
    """
    return ExpenseSettings.from_erp(erp).account


def book_id_of_erp(erp: ErpConfig) -> str:
    """Return the spreadsheet id of the book in use (E-D049).

    Raises:
        ValueError: ``modules.expenses`` is missing or bad.
    """
    return ExpenseSettings.from_erp(erp).book.spreadsheet_id


def income_facts(erp: ErpConfig) -> dict[str, Any]:  # the host file's YAML
    """The book and the name of cash as ``erp.yaml`` gives them; follow :data:`INCOME_KEYS`."""
    section = erp.modules.get("expenses", {})
    return {key: section[key] for key in ("book", "cash_sheet_code") if key in section}


async def save_once(folders: Folders, folder_id: str, name: str, data: bytes, ext: str) -> tuple[str, str]:
    """Save ``data`` as ``name`` in ``folder_id``; return its Drive id and the name it has there.

    A file of that name with the same content is reused, so a retry saves it once (E-D122).
    """
    return await drive.save_file(folders, folder_id, "", name, data, drive.mime_of(ext))


class ExistingFileGone(ValueError):
    """The Drive file an invoice was to be recorded from is gone."""


async def read_folder_file(folders: Folders, file_id: str) -> MediaFile:
    """Read a PDF of the expense's hand-made folder; anything else, or over the mail cap, is refused (R-G71).

    Raises:
        ExistingFileGone: the file is no longer there, or is not a file.
        MediaRefused: the file is over the cap or does not start as a PDF.
    """
    facts = await folders.look(file_id)
    if facts is None or facts.is_folder:
        raise ExistingFileGone(file_id)
    data = await folders.read_file(file_id, mail_filing.MAX_BYTES)
    if len(data) > mail_filing.MAX_BYTES or not agrees(data, "pdf"):
        raise MediaRefused(facts.name)
    return MediaFile(data, "application/pdf", facts.name)


class NotAdoptable(ValueError):
    """The rows cannot be adopted together: one is not free, or they differ in vendor or currency."""


class NoAccount(NotAdoptable):
    """The row is fine but no single active account has its sheet code and currency (GA-707)."""

    def __init__(self, sheet_code: str, currency: str) -> None:
        super().__init__(sheet_code, currency)
        self.sheet_code = sheet_code
        self.currency = currency


class MixedAccounts(NotAdoptable):
    """The two rows are on different accounts, so one payment account cannot serve both (GA-708)."""


class PayeeUnknown(ValueError):
    """No one catalog vendor is the row's: none or several match, or the named one is gone (GA-668)."""


class NeedsCategory(Exception):
    """The vendor has no earlier expense, so the person must pick the category (R-G71)."""


@dataclass(frozen=True)
class Adopted:
    """An adopted expense and whether its hand folder was found, not made by the bot (GA-675, GA-676)."""

    expense: Expense
    folder_found: bool
    drive_name: str | None = None  # the found folder's own name, mark included


async def _hand_rows(conn: Conn, row_ids: Sequence[int]) -> list[BookRow]:
    found = await expenses.rows_by_id(conn, row_ids)
    if len(found) != len(set(row_ids)) or not all(
        hand_rows.adoptable(row, with_document=True) for row in found
    ):
        raise NotAdoptable
    return found


def _one_payee(rows: Sequence[BookRow], labels: Collection[str]) -> tuple[int | None, str | None]:
    """Return the folder number and name key the rows name; they must name one payee in one currency."""
    payees = {hand_rows.payee_of(row, labels) for row in rows}
    currencies = {row.out_pen is not None for row in rows}
    if len(payees) != 1 or len(currencies) != 1:
        raise NotAdoptable
    return payees.pop()


def _account_of_rows(settings: ExpenseSettings, rows: Sequence[BookRow]) -> Account:
    """Return the one account the rows' payments go on: cash, or the one active bank account (R-G71)."""
    codes = {row.sheet_code.casefold() for row in rows}
    if len(codes) != 1:
        raise MixedAccounts
    sheet_code = rows[0].sheet_code
    currency: Literal["PEN", "USD"] = "PEN" if rows[0].out_pen is not None else "USD"
    if sheet_code.casefold() == settings.cash_sheet_code.casefold():
        return account_of(settings, CASH_CODE, currency)
    accounts = [
        a
        for a in settings.accounts
        if a.active and a.sheet_code.casefold() == sheet_code.casefold() and a.currency == currency
    ]
    if len(accounts) != 1:  # IBK-S and IBK-D share a sheet code: the currency tells them apart
        raise NoAccount(sheet_code, currency)
    return accounts[0]


async def _vendor_of(conn: Conn, key: str | None, party_id: int | None) -> tuple[str, int]:
    """Return the vendor's short name and id: the one given, else the one party the key names (R-G71)."""
    if party_id is not None:
        cur = await conn.execute(
            "SELECT id, short_name FROM catalog_parties WHERE id = %s AND short_name IS NOT NULL "
            "AND kind IN ('supplier', 'vendor') AND hidden_at IS NULL",
            (party_id,),
        )
        matches = [(int(i), str(n)) for i, n in await cur.fetchall()]
    else:
        cur = await conn.execute(
            "SELECT id, short_name FROM catalog_parties WHERE short_name IS NOT NULL "
            "AND kind IN ('supplier', 'vendor') AND hidden_at IS NULL"
        )
        matches = [
            (int(i), str(n)) for i, n in await cur.fetchall() if key is not None and names.fold_name(n) == key
        ]
    if len(matches) != 1:
        raise PayeeUnknown
    return matches[0][1], matches[0][0]


async def _hand_folder(env: ExpensesEnv, row_date: date, nn: int | None, key: str) -> DriveItem | None:
    """Return the hand-made folder the rows name in the month of their date, or None."""
    parent_id = env.settings.facturas_folder_id
    for name in drive.month_path(row_date.year, row_date.month):
        found = await env.folders.child(parent_id, name)
        if found is None:
            return None
        parent_id = found.id
    labels = env.settings.folder_labels.values()
    return hand_rows.pick_folder(await env.folders.children(parent_id), nn, key, labels)


async def adopt_rows(  # noqa: PLR0913  # the plan fixes this signature (R-G71)
    conn: Conn,
    areas: Collection[str],
    env: ExpensesEnv,
    *,
    person: str,
    row_ids: Sequence[int],
    category_id: int | None,
    party_id: int | None = None,
    now: datetime,
) -> Adopted:
    """Adopt one or two hand-typed book rows of one vendor into one expense (R-G71, E-D868, E-D869).

    The vendor is ``party_id`` when the person named it, else the catalog's one matching the rows' concept;
    the category comes from the vendor's last expense unless given. The folder is the hand-made one the
    rows' own number and name find, whoever the vendor is; with none, the month's next number names one.
    """
    rights.require(areas, "create", person=person)
    rows = await _hand_rows(conn, row_ids)
    labels = list(env.settings.folder_labels.values())
    nn, key = _one_payee(rows, labels)
    account = _account_of_rows(env.settings, rows)  # before any question, so a refusal costs none
    short_name, party_id = await _vendor_of(conn, key, party_id)
    category = category_id if category_id is not None else await queries.last_category(conn, party_id)
    if category is None:
        raise NeedsCategory
    row_date = min(row.row_date for row in rows if row.row_date is not None)
    folder = None if key is None else await _hand_folder(env, row_date, nn, key)
    found = None if folder is None else names.folder_key(folder.name, labels)
    new = AdoptedExpense(
        year=row_date.year,
        month=row_date.month,
        nn=None if found is None else found[0],
        folder_nns=await drive.month_nns(
            env.folders, env.settings.facturas_folder_id, row_date.year, row_date.month
        ),
        party_id=party_id,
        category_id=category,
        short_name=short_name,
        folder_name=None if folder is None else names.HAND_PENDING_MARK.sub("", folder.name).strip(),
        folder_id=None if folder is None else folder.id,
        account=account,
        invoice_expected=True,
    )
    expense = await expenses.adopt_hand_rows(conn, rows, new, actor=person, now=now)
    return Adopted(expense, folder is not None, None if folder is None else folder.name)


async def unadopt(conn: Conn, areas: Collection[str], *, person: str, expense_id: int, now: datetime) -> None:
    """Undo an adoption that has no filed document: "Cancelar" (R-G71)."""
    expense = await _require_change(conn, areas, person, expense_id)
    rights.require(areas, "cancel", person=person, created_by=expense.created_by)
    await expenses.unadopt_hand_rows(conn, expense_id, actor=person, now=now)


async def row_fit(
    conn: Conn, expense_id: int, total: Decimal, currency: str, limit_percent: int
) -> Literal["exact", "over", "mismatch", "not_adopted"]:
    """Say whether a total fits the rows an adopted expense owns (R-G73); no other expense is checked."""
    if not await expenses.is_adopted(conn, expense_id):
        return "not_adopted"
    return hand_rows.fit(total, currency, await expenses.book_rows(conn, expense_id), limit_percent)
