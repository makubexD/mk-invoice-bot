"""The expense lists a person sees: pending, a payee's, and what creators lack (R-G3, R-G6, R-G21, R-G22)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import class_row

from invoicebot.kernel import store
from invoicebot.modules.expenses import changes, expenses, rights
from invoicebot.modules.expenses.records import Document, Expense

Conn = AsyncConnection[Any]

_ADMIN = "admin"
_PAGE = 8
_IN_SCOPE = "(%s OR e.created_by = ANY(%s))"


@dataclass(frozen=True)
class Scope:
    """Whose expenses a person may see: everybody's, or those of these creators."""

    all: bool
    creators: frozenset[str]


@dataclass(frozen=True)
class PendingRow:
    """One line of a list: an expense, its payee and what it lacks."""

    expense_id: int
    number: str
    short_name: str
    missing: tuple[str, ...]
    created_by: str
    created_at: datetime


async def scope(conn: Conn, person: str, areas: Collection[str]) -> Scope:
    """Return what ``person`` sees: all with ``admin``, else their own and those they cover for ``gastos``.

    A cover grants only the areas it names: one that names only ``ventas`` shows no expense (R-G23). Whether
    it is still running is judged by the database clock (R-K20).
    """
    if _ADMIN in areas:
        return Scope(True, frozenset())
    cur = await conn.execute("SELECT now()")
    row = await cur.fetchone()
    assert row is not None  # noqa: S101  # nosec B101  # SELECT now() always returns a row
    covers = await store.covers_of(conn, person, row[0])
    covered = {cover.covered for cover in covers if rights.AREA in cover.areas}
    return Scope(False, frozenset({person, *covered}))


async def _expenses(conn: Conn, where: str, params: Sequence[Any], order: str) -> list[Expense]:
    async with conn.cursor(row_factory=class_row(Expense)) as cur:
        await cur.execute(
            f"SELECT {expenses.EXPENSE_COLUMNS} FROM expenses_expenses e WHERE {where} ORDER BY {order}",  # noqa: S608  # nosec B608  # fixed text built in this module
            params,
        )
        return await cur.fetchall()


async def _rows(conn: Conn, found: Sequence[Expense]) -> list[PendingRow]:
    """Turn expenses into list lines, with their payees' names and what each lacks."""
    ids = [expense.id for expense in found]
    cur = await conn.execute(
        "SELECT id, short_name FROM catalog_parties WHERE id = ANY(%s)", ([e.party_id for e in found],)
    )
    short_names = dict(await cur.fetchall())
    by_expense: defaultdict[int, list[Document]] = defaultdict(list)
    async with conn.cursor(row_factory=class_row(Document)) as docs:
        await docs.execute("SELECT * FROM expenses_documents WHERE expense_id = ANY(%s) ORDER BY id", (ids,))
        for document in await docs.fetchall():
            by_expense[document.expense_id].append(document)
    return [
        PendingRow(
            e.id,
            e.number,
            short_names[e.party_id],
            changes.lacking(e, by_expense[e.id]),
            e.created_by,
            e.created_at,
        )
        for e in found
    ]


async def _all_pending(conn: Conn, scope_: Scope) -> list[PendingRow]:
    found = await _expenses(
        conn,
        f"e.state = 'open' AND {_IN_SCOPE}",
        (scope_.all, list(scope_.creators)),
        "e.created_at, e.id",
    )
    return [row for row in await _rows(conn, found) if row.missing]


async def pending(
    conn: Conn, scope_: Scope, *, offset: int = 0, limit: int | None = _PAGE
) -> list[PendingRow]:
    """Return a page of the open expenses that lack something, oldest first; all of them with no limit."""
    return (await _all_pending(conn, scope_))[offset : None if limit is None else offset + limit]


async def count_pending(conn: Conn, scope_: Scope) -> int:
    """Return how many open expenses lack something."""
    return len(await _all_pending(conn, scope_))


async def visible(conn: Conn, scope_: Scope, expense_id: int) -> Expense | None:
    """Return the expense when ``scope_`` may see it."""
    expense = await expenses.get(conn, expense_id)
    if expense is None or not (scope_.all or expense.created_by in scope_.creators):
        return None
    return expense


async def of_parties(
    conn: Conn, scope_: Scope, party_ids: Sequence[int], *, offset: int = 0, limit: int = _PAGE
) -> list[PendingRow]:
    """Return a page of the expenses of these payees, newest first, cancelled ones too (R-G22)."""
    found = await _expenses(
        conn,
        f"e.party_id = ANY(%s) AND {_IN_SCOPE}",
        (list(party_ids), scope_.all, list(scope_.creators)),
        "e.created_at DESC, e.id DESC",
    )
    return await _rows(conn, found[offset : offset + limit])


async def joinable(
    conn: Conn, scope_: Scope, expense: Expense, *, offset: int = 0, limit: int = _PAGE
) -> list[Expense]:
    """Return a page of the open expenses of ``expense``'s payee that it may be joined with (R-G74).

    Newest first; not adopted ones, and none with a filed invoice when ``expense`` has one.
    """
    both_invoiced = " AND e.invoice_state <> 'filed'" if expense.invoice_state == "filed" else ""
    return await _expenses(
        conn,
        "e.party_id = %s AND e.id <> %s AND e.state = 'open' AND NOT e.adopted "
        f"AND {_IN_SCOPE}{both_invoiced}",
        (expense.party_id, expense.id, scope_.all, list(scope_.creators), limit, offset),
        "e.created_at DESC, e.id DESC LIMIT %s OFFSET %s",
    )


async def awaiting_payment(conn: Conn, scope_: Scope, party_id: int, *, limit: int = 3) -> list[Expense]:
    """Return the payee's open expenses that could take another payment, newest first (R-G75).

    Those with no invoice yet, and those with a filed one paid short of its total in its currency.
    """
    paid_in_currency = (
        "(SELECT COALESCE(SUM(CASE p.direction WHEN 'in' THEN -p.amount ELSE p.amount END), 0) "
        "FROM expenses_payments p WHERE p.expense_id = e.id AND p.currency = e.invoice_currency)"
    )
    return await _expenses(
        conn,
        f"e.party_id = %s AND e.state = 'open' AND {_IN_SCOPE} AND (e.invoice_state = 'missing' "  # nosec B608  # fixed text of this module
        f"OR (e.invoice_state = 'filed' AND e.invoice_total > {paid_in_currency}))",
        (party_id, scope_.all, list(scope_.creators), limit),
        "e.created_at DESC, e.id DESC LIMIT %s",
    )


async def missing_by_creator(conn: Conn) -> dict[str, list[PendingRow]]:
    """Return every open expense that lacks something, by creator, oldest first (R-G21)."""
    grouped: dict[str, list[PendingRow]] = {}
    for row in await _all_pending(conn, Scope(True, frozenset())):
        grouped.setdefault(row.created_by, []).append(row)
    return grouped


async def labels(conn: Conn, expense: Expense) -> tuple[str, str]:
    """Return the payee's short name and the category's name, hidden or not (GA-009)."""
    cur = await conn.execute(
        "SELECT p.short_name, c.name FROM catalog_parties p, catalog_categories c "
        "WHERE p.id = %s AND c.id = %s",
        (expense.party_id, expense.category_id),
    )
    row = await cur.fetchone()
    assert row is not None  # noqa: S101  # nosec B101  # both are foreign keys of the expense
    return str(row[0]), str(row[1])


async def last_category(conn: Conn, party_id: int) -> int | None:
    """Return the category of the payee's latest expense (R-G6)."""
    cur = await conn.execute(
        "SELECT category_id FROM expenses_expenses WHERE party_id = %s "
        "ORDER BY created_at DESC, id DESC LIMIT 1",
        (party_id,),
    )
    row = await cur.fetchone()
    return int(row[0]) if row else None
