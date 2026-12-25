"""The payer's door: what a module that pays a supplier needs around an expense write (R-G24, R-Q65)."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.wiring import SeamSlot
from invoicebot.modules.expenses import after, drive, expenses, names, queries, rights, screens
from invoicebot.modules.expenses.records import Expense, ExpensesEnv, Payment, StagedFile

Conn = AsyncConnection[Any]

_STANDINGS_SQL = """
    SELECT id, folder_name, invoice_state = 'missing' AND state <> 'cancelled'
    FROM expenses_expenses WHERE id = ANY(%s)
"""


@dataclass(frozen=True)
class PaymentShown:
    """What the chat says about a recorded payment; ``proof`` is None when no file came with it."""

    number: str
    folder: str
    proof: str | None
    row: str
    next_proof: int
    cancelled: bool
    expense_id: int
    payment_id: int | None
    folder_id: str | None


@dataclass(frozen=True)
class Standing:
    """An expense's folder and whether its invoice is still to come; no amounts."""

    folder: str
    invoice_missing: bool


def env_from(slot: SeamSlot, timezone: str) -> ExpensesEnv:
    """Return the environment expenses works with: its live settings and its own locks.

    Raises:
        RuntimeError: ``expenses`` is not built; ask ``ctx.module_on`` first.
    """
    if not isinstance(slot.held, screens.Seams):
        raise RuntimeError("expenses is not built")
    return slot.held.env(timezone)


def short_name(name: str) -> str:
    """A supplier's name as an expense folder takes it: no parentheses, cleaned of what Drive refuses."""
    bare = name.replace("(", "").replace(")", "")
    return names.clean_short_name(bare) or bare


def proof_extension(mime: str) -> str | None:
    """The extension a proof of this type is filed with, or None when it is no photo or PDF."""
    return next((ext for ext, known in drive.EXTENSIONS.items() if known == mime and ext != "xml"), None)


def file_extension(mime: str) -> str | None:
    """The extension a document of this type is filed with, or None when expenses files none like it."""
    return next((ext for ext, known in drive.EXTENSIONS.items() if known == mime), None)


def sync(env: ExpensesEnv, expense_id: int, *, person: str) -> after.Job:
    """The job that brings an expense's folder and book rows up to date once its invoice is filed (R-G16)."""
    return after.after_message(env, expense_id, person=person, rewrite=True)


async def changeable(conn: Conn, areas: Collection[str], person: str, expense_id: int) -> Expense | None:
    """The expense when this person may add to it; a missing id answers like an unseen one."""
    expense = await expenses.get(conn, expense_id)
    if expense is None:
        return None
    covered = (await queries.scope(conn, person, areas)).creators
    allowed = rights.allowed(areas, "change", person=person, created_by=expense.created_by, covered=covered)
    return expense if allowed else None


async def may_change(conn: Conn, areas: Collection[str], person: str, expense_id: int) -> bool:
    """Whether this person may add to the expense, to say so before asking them anything."""
    return await changeable(conn, areas, person, expense_id) is not None


async def settle(ctx: ModuleContext, env: ExpensesEnv, expense_id: int, staged: StagedFile | None) -> None:
    """Finish a payment's write: stage its proof now, file it and sync the book after commit (R-G9, R-G15)."""
    if staged is not None:
        await drive.stage(env.data_dir, staged)
    ctx.after_commit(after.after_message(env, expense_id, person=ctx.person, rewrite=False))


async def shown(conn: Conn, expense_id: int, payment: Payment | None = None) -> PaymentShown:
    """Return what to say about ``payment``, or about the expense's latest one.

    Raises:
        LookupError: there is no such expense.
    """
    expense = await expenses.get(conn, expense_id)
    if expense is None:
        raise LookupError(f"no expense {expense_id}")
    documents = await expenses.documents(conn, expense_id)
    if payment is None:
        paid = await expenses.payments(conn, expense_id)
        payment = paid[-1] if paid else None
    proof_id = None if payment is None else payment.proof_document_id
    proofs = [d.file_name or "" for d in documents]
    return PaymentShown(
        expense.number,
        expense.folder_name,
        next((d.file_name for d in documents if d.id == proof_id), None),
        names.concept(expense.folder_name, expense.invoice_state, expense.invoice_doc, expense.tip),
        1 + sum(name.startswith(names.PROOF_PREFIXES["out"]) for name in proofs),
        expense.state == "cancelled",
        expense_id,
        None if payment is None else payment.id,
        expense.folder_id,
    )


async def standings(conn: Conn, expense_ids: Collection[int]) -> dict[int, Standing]:
    """Return folder and invoice state by expense id, for lists that need no ``gastos`` right."""
    async with conn.cursor() as cur:
        await cur.execute(_STANDINGS_SQL, (list(expense_ids),))
        return {row[0]: Standing(row[1], row[2]) for row in await cur.fetchall()}
