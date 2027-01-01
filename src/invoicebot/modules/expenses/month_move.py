"""Move an expense to the month of its first payment: new number, folder, proofs and sheet labels (R-G8).

Folder and number go by the month the expense was first PAID. An expense opened before that rule, or paid in
another month than the one it was opened in, is moved by hand with this module, after a preview that writes
nothing. The act is safe to run again after a failure midway: the database part commits once, the Drive and
sheet parts read where things are and only do what is left.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import Any

from psycopg import errors as pg_errors

from invoicebot.kernel.storage import FileGone
from invoicebot.modules.expenses import changes, drive, expenses, names
from invoicebot.modules.expenses.audit import audit_change
from invoicebot.modules.expenses.records import Document, Expense, ExpensesEnv, Payment, Tx

#: The audit action of a move.
ACTION = "expense_month_moved"
#: Who the audit line and the sheet rewrite name.
ACTOR = "month-move"
_PROOF_KIND = "payment_proof"


class MoveRefused(Exception):
    """The expense cannot be moved, with the reason for the person (nothing was written)."""


@dataclass(frozen=True)
class ProofMove:
    """One proof file that must sit in the expense's own proofs folder under its place's name."""

    document_id: int
    file_id: str
    was: str
    wanted: str


@dataclass(frozen=True)
class MovePlan:
    """What a move does, or did: the old and the new number, the folder, the proofs, the sheet rows."""

    expense_id: int
    old_number: str
    number: str
    year: int
    month: int
    nn: int
    folder_name: str
    #: The month's folder in Drive, as ``Compras - Pagos/2026/10 ...`` names it.
    month_path: tuple[str, ...]
    proofs: tuple[ProofMove, ...]
    #: The expense's book rows that take the new label (pending or present).
    rows: int
    #: The expense already has the number of the right month: only Drive and the sheet are left to do.
    renumbered: bool

    def lines(self) -> list[str]:
        """Return what the terminal shows for this plan, one line each."""
        head = (
            f"{self.old_number} -> {self.number}" if not self.renumbered else f"{self.number} (ya renumerado)"
        )
        lines = [head, f"  carpeta: {'/'.join(self.month_path)}/{self.folder_name}"]
        lines.extend(f"  comprobante: {p.was} -> {p.wanted}" for p in self.proofs)
        lines.append(f"  filas del libro: {self.rows}")
        return lines


def first_payment(payments: list[Payment]) -> Payment | None:
    """Return the expense's first payment: the earliest money out, the lowest id on a tie (R-G8).

    A refund never counts, and a later payment never moves the expense.
    """
    paid = [p for p in payments if p.direction == "out"]
    return min(paid, key=lambda p: (p.paid_on, p.id), default=None)


def wrong_month(expense: Expense, payments: list[Payment]) -> bool:
    """Say whether the expense's folder month is not the month of its first payment (R-G8)."""
    first = first_payment(payments)
    return first is not None and (first.paid_on.year, first.paid_on.month) != (expense.year, expense.month)


def _proof_moves(payments: list[Payment], documents: list[Document]) -> tuple[ProofMove, ...]:
    """Return each filed proof with the name its place among the expense's proofs of its direction gives."""
    by_id = {d.id: d for d in documents}
    moves: list[ProofMove] = []
    for direction in ("out", "in"):
        ordered = sorted((p for p in payments if p.direction == direction), key=lambda p: (p.paid_on, p.id))
        place = 0
        for payment in ordered:
            document = by_id.get(payment.proof_document_id or 0)
            if document is None or document.kind != _PROOF_KIND or document.file_name is None:
                continue
            place += 1
            if document.file_id is None:
                continue
            ext = document.file_name.rpartition(".")[2]
            wanted = names.proof_file_name(place, ext, direction)
            moves.append(ProofMove(document.id, document.file_id, document.file_name, wanted))
    linked = {m.document_id for m in moves} | {p.proof_document_id for p in payments}
    for document in documents:
        if (
            document.kind == _PROOF_KIND
            and document.file_id
            and document.id not in linked
            and document.file_name
        ):
            moves.append(ProofMove(document.id, document.file_id, document.file_name, document.file_name))
    return tuple(moves)


async def _free_nn(tx: Tx, env: ExpensesEnv, year: int, month: int) -> int:
    """Return the number the next expense of that month would take, writing nothing."""
    folder_nns = await drive.month_nns(env.folders, env.settings.facturas_folder_id, year, month)
    async with tx() as conn:
        cur = await conn.execute(
            "SELECT coalesce((SELECT last_nn FROM expenses_months WHERE year = %s AND month = %s), 0), "
            "(SELECT coalesce(max(nn), 0) FROM expenses_expenses WHERE year = %s AND month = %s AND nn < %s)",
            (year, month, year, month, names.RETIRED_FROM),
        )
        row = await cur.fetchone()
    assert row is not None  # nosec B101  # noqa: S101  # an aggregate query always returns a row
    return (
        max(int(row[0]), int(row[1]), max((n for n in folder_nns if n < names.RETIRED_FROM), default=0)) + 1
    )


async def _facts(tx: Tx, expense_id: int) -> tuple[Expense, list[Payment], list[Document], int]:
    async with tx() as conn:
        expense = await expenses.get(conn, expense_id)
        if expense is None:
            raise MoveRefused(f"no expense {expense_id}")
        payments = await expenses.payments(conn, expense_id)
        documents = await expenses.documents(conn, expense_id)
        cur = await conn.execute(
            "SELECT count(*) FROM expenses_book_rows WHERE expense_id = %s", (expense_id,)
        )
        row = await cur.fetchone()
    return expense, payments, documents, 0 if row is None else int(row[0])


def _refuse_unmovable(expense: Expense, first: Payment | None) -> Payment:
    if expense.state == "cancelled":
        raise MoveRefused(f"{expense.number} is cancelled")
    if expense.adopted:
        raise MoveRefused(f"{expense.number} adopted hand rows: its rows are the owner's")
    if first is None:
        raise MoveRefused(f"{expense.number} has no payment yet: its month is not decided")
    return first


async def plan(tx: Tx, env: ExpensesEnv, expense_id: int) -> MovePlan:
    """Say what moving the expense does; write nothing (R-G8).

    Raises:
        MoveRefused: the expense is cancelled, adopted hand rows, has no payment, or does not exist.
    """
    expense, payments, documents, rows = await _facts(tx, expense_id)
    first = _refuse_unmovable(expense, first_payment(payments))
    year, month = first.paid_on.year, first.paid_on.month
    renumbered = (year, month) == (expense.year, expense.month)
    nn = expense.nn if renumbered else await _free_nn(tx, env, year, month)
    folder = expense.folder_name if renumbered else _folder_of(expense, nn)
    return MovePlan(
        expense.id,
        expense.number,
        names.number_text(year, month, nn),
        year,
        month,
        nn,
        folder,
        drive.month_path(year, month),
        _proof_moves(payments, documents),
        rows,
        renumbered,
    )


def _folder_of(expense: Expense, nn: int) -> str:
    """Return the folder name with the new number in front of the same payee and label."""
    return f"{names.nn_text(nn)}_{names.short_name_of(expense.folder_name)}"


async def _renumber(tx: Tx, env: ExpensesEnv, expense_id: int, actor: str, now: Any) -> None:
    """Give the expense the next number of its payment's month: one transaction, audit row included."""
    async with tx() as conn:
        await expenses.lock_for_naming(conn, expense_id)
        expense = await expenses.get(conn, expense_id)
        payments = await expenses.payments(conn, expense_id)
        if expense is None:
            raise MoveRefused(f"no expense {expense_id}")
        first = _refuse_unmovable(expense, first_payment(payments))
        year, month = first.paid_on.year, first.paid_on.month
        if (year, month) == (expense.year, expense.month):
            return
        folder_nns = await drive.month_nns(env.folders, env.settings.facturas_folder_id, year, month)
        nn = await expenses.next_nn(conn, year, month, folder_nns)
        number = names.number_text(year, month, nn)
        moved = await changes.renumber(conn, expense, year, month, nn, _folder_of(expense, nn))
        await audit_change(
            conn,
            now,
            actor,
            ACTION,
            number,
            {"from": expense.number, "to": number, "folder": moved.folder_name},
        )


async def _move_drive(tx: Tx, env: ExpensesEnv, expense_id: int) -> None:
    """Put the folder under the right month and the proofs in it under their places' names; repeatable."""
    expense, payments, documents, _ = await _facts(tx, expense_id)
    if expense.folder_id is None:
        return  # the first sync creates the folder in the right place
    parent_id = env.settings.facturas_folder_id
    for name in drive.month_path(expense.year, expense.month):
        parent_id = await env.folders.ensure_folder(parent_id, name)
    wanted = (
        names.pending_folder_name(expense.folder_name) if expense.folder_suffixed else expense.folder_name
    )
    try:
        await env.folders.move_file(expense.folder_id, parent_id, wanted)
    except FileGone as err:
        raise MoveRefused(f"{expense.number}: its Drive folder is gone") from err
    for proof in _proof_moves(payments, documents):
        try:
            name = await drive.move_saved(
                env.folders, expense.folder_id, _PROOF_KIND, proof.file_id, proof.wanted
            )
        except FileGone:
            continue
        if name != proof.was:
            async with tx() as conn:
                await changes.set_document_file(conn, proof.document_id, proof.file_id, name)


async def apply(tx: Tx, env: ExpensesEnv, expense_id: int, *, actor: str = ACTOR, now: Any) -> MovePlan:
    """Move the expense to the month of its first payment and return what was done (R-G8).

    The steps run in order and each one is repeatable, so a run that stopped midway is finished by running
    again: renumber (one transaction), then folder and proofs in Drive. The labels of the rows already on the
    sheet are not written here: the bot's own sync finds rows whose concept is no longer the expense's and
    rewrites them under its book lock, which a second process cannot take. Bank lines, mail links and tax
    links follow the expense's id; the inbox's number text and the audit history follow the new number.

    Raises:
        MoveRefused: see :func:`plan`; or the number of the right month is taken.
        StorageUnavailable: Drive or the sheet failed; run again.
    """
    before = await plan(tx, env, expense_id)
    try:
        await _renumber(tx, env, expense_id, actor, now)
    except pg_errors.UniqueViolation as err:
        raise MoveRefused("the number of the right month is already taken") from err
    await _move_drive(tx, env, expense_id)
    return dataclasses.replace(
        await plan(tx, env, expense_id), old_number=before.old_number, renumbered=before.renumbered
    )
