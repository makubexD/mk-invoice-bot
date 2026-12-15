"""Which container a gasto belongs to, and the amounts read through that link (R-W4, R-W12, E-D460).

A container is an accepted quotation, kept here as its id and number. A gasto has one or none.
A cancelled gasto is in no reader. ``skip`` leaves out the gastos Compras opened (R-W8).
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel.store import By
from invoicebot.modules.expenses.audit import audit_change

Conn = AsyncConnection[Any]

#: Payments out less refunds of one gasto, per currency.
_PAID = """
    SELECT currency, SUM(CASE WHEN direction = 'in' THEN -amount ELSE amount END)
    FROM expenses_payments WHERE expense_id = %s GROUP BY currency
"""
_GASTOS = """
    SELECT e.id, e.number, p.short_name, c.name, e.invoice_state = 'missing'
    FROM expenses_expenses e
    JOIN catalog_parties p ON p.id = e.party_id
    JOIN catalog_categories c ON c.id = e.category_id
    LEFT JOIN expenses_containers b ON b.expense_id = e.id
    WHERE e.cancelled_at IS NULL AND NOT (e.id = ANY(%s))
"""


_LINKED = "container_linked"
_UNLINKED = "container_unlinked"
_NONE_SAID = "container_none"


@dataclass(frozen=True)
class Gasto:
    """A gasto as a container's costs show it; ``paid`` is per currency, refunds taken off."""

    expense_id: int
    number: str
    payee: str
    category: str
    paid: Mapping[str, Decimal]
    invoice_missing: bool


@dataclass(frozen=True)
class Spent:
    """What one category's gastos with no container paid in one currency."""

    category: str
    currency: str
    amount: Decimal


async def link(
    conn: Conn,
    expense_id: int,
    container_id: int,
    number: str,
    by: By,
    *,
    skip: Collection[int] = (),
) -> bool:
    """Put the gasto in the container; False when it is cancelled, in ``skip`` (Compras' goods) or has one."""
    cur = await conn.execute(
        "INSERT INTO expenses_containers (expense_id, container_id, container_number, linked_by) "
        "SELECT id, %s, %s, %s FROM expenses_expenses "
        "WHERE id = %s AND cancelled_at IS NULL AND id <> ALL(%s) "
        "ON CONFLICT (expense_id) DO NOTHING "
        "RETURNING (SELECT number FROM expenses_expenses WHERE id = expense_id)",
        (container_id, number, by.actor, expense_id, list(skip)),
    )
    row = await cur.fetchone()
    if row is None:
        return False
    await audit_change(conn, by.at, by.actor, _LINKED, row[0], {"container": number})
    return True


async def answered(conn: Conn, number: str) -> bool:
    """Whether the gasto's container was already decided: picked, taken off or said to be none."""
    cur = await conn.execute(
        "SELECT 1 FROM k_audit WHERE module = 'expenses' AND subject = %s AND action = ANY(%s) LIMIT 1",
        (f"expense:{number}", [_LINKED, _UNLINKED, _NONE_SAID]),
    )
    return await cur.fetchone() is not None


async def say_none(conn: Conn, number: str, *, actor: str, now: datetime) -> None:
    """Keep that the gasto belongs to no container, so the question is closed."""
    await audit_change(conn, now, actor, _NONE_SAID, number, {})


async def unlink(conn: Conn, expense_id: int, container_id: int, *, actor: str, now: datetime) -> bool:
    """Take the gasto out of that container; False when it is not in it."""
    cur = await conn.execute(
        "DELETE FROM expenses_containers b USING expenses_expenses e "
        "WHERE b.expense_id = %s AND b.container_id = %s AND e.id = b.expense_id "
        "RETURNING e.number, b.container_number",
        (expense_id, container_id),
    )
    row = await cur.fetchone()
    if row is None:
        return False
    await audit_change(conn, now, actor, _UNLINKED, row[0], {"container": row[1]})
    return True


async def release(
    conn: Conn, expense_id: int, dropped: Collection[int], *, actor: str, now: datetime
) -> None:
    """Take the gasto out of a container that is no longer one, so it can go to another (R-W7)."""
    cur = await conn.execute(
        "SELECT b.container_id FROM expenses_containers b JOIN expenses_expenses e ON e.id = b.expense_id "
        "WHERE b.expense_id = %s AND b.container_id = ANY(%s) AND e.cancelled_at IS NULL",
        (expense_id, list(dropped)),
    )
    if row := await cur.fetchone():
        await unlink(conn, expense_id, row[0], actor=actor, now=now)


async def _gastos(conn: Conn, rest: str, params: tuple[object, ...]) -> list[Gasto]:
    cur = await conn.execute(_GASTOS + rest, params)
    found = []
    for expense_id, number, payee, category, missing in await cur.fetchall():
        paid = await conn.execute(_PAID, (expense_id,))
        amounts = {str(currency): amount for currency, amount in await paid.fetchall()}
        found.append(Gasto(expense_id, number, payee, category, amounts, missing))
    return found


async def of_container(conn: Conn, container_id: int, skip: Collection[int] = ()) -> list[Gasto]:
    """The container's gastos, oldest first."""
    return await _gastos(conn, " AND b.container_id = %s ORDER BY e.id", (list(skip), container_id))


async def unlinked(
    conn: Conn, *, offset: int, limit: int, skip: Collection[int] = (), dropped: Collection[int] = ()
) -> list[Gasto]:
    """The gastos with no container, newest first; one of a container in ``dropped`` has none."""
    return await _gastos(
        conn,
        " AND (b.expense_id IS NULL OR b.container_id = ANY(%s)) ORDER BY e.id DESC OFFSET %s LIMIT %s",
        (list(skip), list(dropped), offset, limit),
    )


async def spent_without_container(
    conn: Conn, year: int, month: int, skip: Collection[int] = (), dropped: Collection[int] = ()
) -> list[Spent]:
    """What was paid that month for gastos with no container, per category and currency (R-W17).

    A gasto of a container in ``dropped`` has no container any more.
    """
    cur = await conn.execute(
        "SELECT c.name, y.currency, "
        "SUM(CASE WHEN y.direction = 'in' THEN -y.amount ELSE y.amount END) AS total "
        "FROM expenses_payments y "
        "JOIN expenses_expenses e ON e.id = y.expense_id "
        "JOIN catalog_categories c ON c.id = e.category_id "
        "LEFT JOIN expenses_containers b ON b.expense_id = e.id "
        "WHERE e.cancelled_at IS NULL AND (b.expense_id IS NULL OR b.container_id = ANY(%s)) "
        "AND NOT (e.id = ANY(%s)) "
        "AND EXTRACT(YEAR FROM y.paid_on) = %s AND EXTRACT(MONTH FROM y.paid_on) = %s "
        "GROUP BY c.name, y.currency ORDER BY total DESC, c.name",
        (list(dropped), list(skip), year, month),
    )
    return [Spent(*row) for row in await cur.fetchall()]


async def count_without_invoice(conn: Conn, skip: Collection[int] = ()) -> int:
    """How many gastos still wait for their invoice (R-W18)."""
    cur = await conn.execute(
        "SELECT count(*) FROM expenses_expenses WHERE cancelled_at IS NULL AND invoice_state = 'missing' "
        "AND NOT (id = ANY(%s))",
        (list(skip),),
    )
    row = await cur.fetchone()
    return int(row[0]) if row else 0


#: The categories that are container costs until the owner picks in /admin (R-W5).
_DEFAULT_NAMES = ("Transporte", "Pallets", "Fumigación", "Agencia de carga")


async def category_options(conn: Conn) -> list[tuple[int, str]]:
    """Every expense category in use, by name, for the setting."""
    cur = await conn.execute(
        "SELECT c.id, c.name FROM catalog_categories c JOIN catalog_groups g ON g.id = c.group_id "
        "WHERE g.purpose = 'expenses' AND c.hidden_at IS NULL ORDER BY c.name"
    )
    return [(row[0], row[1]) for row in await cur.fetchall()]


async def default_categories(conn: Conn) -> list[int]:
    """The ids of the starting container categories that are still there."""
    return [found for found, name in await category_options(conn) if name in _DEFAULT_NAMES]
