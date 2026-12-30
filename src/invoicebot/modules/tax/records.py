"""SQL for tax months, refund requests, their book-row links and files (R-TX3, R-TX5, R-TX7, R-TX8).

Every function takes the caller's connection and never commits; the caller owns the transaction.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from psycopg import AsyncConnection

Conn = AsyncConnection[Any]

State = Literal["filed", "approved", "rejected", "paid"]


@dataclass(frozen=True)
class Month:
    """One tax month with its book rows and the names of its guide and proof files, newest last."""

    year: int
    month: int
    amount: Decimal | None
    row_ids: tuple[int, ...]
    guides: tuple[str, ...]
    proofs: tuple[str, ...]


@dataclass(frozen=True)
class Refund:
    """One export IGV refund request."""

    id: int
    year: int
    month: int
    amount: Decimal
    filed_on: date
    state: State
    decided_on: date | None
    paid_on: date | None = None


async def month_id(conn: Conn, year: int, month: int) -> int:
    """Return the id of the ``(year, month)`` tax month, creating it if needed."""
    cur = await conn.execute(
        """
        INSERT INTO tax_months (year, month) VALUES (%s, %s)
        ON CONFLICT (year, month) DO UPDATE SET year = EXCLUDED.year
        RETURNING id
        """,
        (year, month),
    )
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("the inserted tax month vanished inside the transaction")
    return int(row[0])


async def lock_month(conn: Conn, year: int, month: int) -> None:
    """Take the month's row lock for the rest of the transaction, creating the month if needed."""
    mid = await month_id(conn, year, month)
    await conn.execute("SELECT 1 FROM tax_months WHERE id = %s FOR UPDATE", (mid,))


async def clear_amount(conn: Conn, year: int, month: int) -> None:
    """Forget the month's amount (a replaced guide's amount no longer stands)."""
    await conn.execute("UPDATE tax_months SET amount = NULL WHERE year = %s AND month = %s", (year, month))


async def set_amount(conn: Conn, year: int, month: int, amount: Decimal) -> None:
    """Store the guide's amount for the month, creating the month if needed."""
    await conn.execute(
        """
        INSERT INTO tax_months (year, month, amount) VALUES (%s, %s, %s)
        ON CONFLICT (year, month) DO UPDATE SET amount = EXCLUDED.amount
        """,
        (year, month, amount),
    )


async def _month_files(conn: Conn, month_id: int) -> tuple[tuple[str, ...], tuple[str, ...]]:
    cur = await conn.execute(
        "SELECT kind, name FROM tax_files WHERE month_id = %s AND kind IN ('guide', 'proof') "
        "ORDER BY added_at, id",
        (month_id,),
    )
    guides: list[str] = []
    proofs: list[str] = []
    for kind, name in await cur.fetchall():
        (guides if kind == "guide" else proofs).append(name)
    return tuple(guides), tuple(proofs)


async def _build_month(conn: Conn, mid: int, year: int, month: int, amount: Decimal | None) -> Month:
    cur = await conn.execute(
        "SELECT book_row_id FROM tax_links WHERE month_id = %s ORDER BY book_row_id", (mid,)
    )
    row_ids = tuple(int(row[0]) for row in await cur.fetchall())
    guides, proofs = await _month_files(conn, mid)
    return Month(year, month, amount, row_ids, guides, proofs)


async def get_month(conn: Conn, year: int, month: int) -> Month:
    """The month with its links and files; an unknown month is empty and creates nothing."""
    cur = await conn.execute(
        "SELECT id, amount FROM tax_months WHERE year = %s AND month = %s", (year, month)
    )
    found = await cur.fetchone()
    if found is None:
        return Month(year, month, None, (), (), ())
    return await _build_month(conn, int(found[0]), year, month, found[1])


async def months(conn: Conn, year: int) -> list[Month]:
    """The year's tax months that have data, newest month first."""
    cur = await conn.execute(
        "SELECT id, month, amount FROM tax_months WHERE year = %s ORDER BY month DESC", (year,)
    )
    return [
        await _build_month(conn, int(mid), year, month, amount) for mid, month, amount in await cur.fetchall()
    ]


async def link_month(conn: Conn, row_id: int, year: int, month: int) -> bool:
    """Mark a book row as a payment of the month; False when the row is already linked."""
    mid = await month_id(conn, year, month)
    cur = await conn.execute(
        "INSERT INTO tax_links (book_row_id, month_id) VALUES (%s, %s) ON CONFLICT (book_row_id) DO NOTHING",
        (row_id, mid),
    )
    return cur.rowcount == 1


async def link_refund(conn: Conn, row_id: int, refund_id: int) -> bool:
    """Mark a book row as a credit of the refund; False when the row is already linked."""
    cur = await conn.execute(
        "INSERT INTO tax_links (book_row_id, refund_id) VALUES (%s, %s) ON CONFLICT (book_row_id) DO NOTHING",
        (row_id, refund_id),
    )
    return cur.rowcount == 1


async def linked_rows(conn: Conn) -> set[int]:
    """Every book row already marked as a payment or refund credit."""
    cur = await conn.execute("SELECT book_row_id FROM tax_links")
    return {int(row[0]) for row in await cur.fetchall()}


async def recorded_drive_ids(conn: Conn) -> set[str]:
    """Return the Drive ids of every file already stored (R-TX6)."""
    cur = await conn.execute("SELECT drive_file_id FROM tax_files")
    return {str(row[0]) for row in await cur.fetchall()}


async def add_file(  # noqa: PLR0913 - one argument per column of the file
    conn: Conn,
    kind: str,
    drive_file_id: str,
    name: str,
    person: str,
    *,
    month_id: int | None = None,
    refund_id: int | None = None,
) -> None:
    """Store a guide, proof or refund file attached to a month or refund."""
    await conn.execute(
        "INSERT INTO tax_files (month_id, refund_id, kind, drive_file_id, name, added_by) "
        "VALUES (%s, %s, %s, %s, %s, %s)",
        (month_id, refund_id, kind, drive_file_id, name, person),
    )


async def drop_files(conn: Conn, year: int, month: int, kind: str) -> None:
    """Forget the month's files of ``kind`` (the Drive copies stay); used when a guide is replaced."""
    await conn.execute(
        "DELETE FROM tax_files WHERE kind = %s AND month_id = "
        "(SELECT id FROM tax_months WHERE year = %s AND month = %s)",
        (kind, year, month),
    )


async def file_count(conn: Conn, month_id: int, kind: str) -> int:
    """How many files of ``kind`` the month has."""
    cur = await conn.execute(
        "SELECT count(*) FROM tax_files WHERE month_id = %s AND kind = %s", (month_id, kind)
    )
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("the count query returned no row")
    return int(row[0])


async def add_refund(conn: Conn, year: int, month: int, amount: Decimal, filed_on: date) -> int | None:
    """File a refund request for the month; None when a live request for it already exists."""
    cur = await conn.execute(
        """
        INSERT INTO tax_refunds (year, month, amount, filed_on, state)
        VALUES (%s, %s, %s, %s, 'filed')
        ON CONFLICT (year, month) WHERE state <> 'rejected' DO NOTHING
        RETURNING id
        """,
        (year, month, amount, filed_on),
    )
    row = await cur.fetchone()
    return None if row is None else int(row[0])


async def refunds(conn: Conn) -> list[Refund]:
    """Every refund request, newest month first."""
    cur = await conn.execute(
        "SELECT id, year, month, amount, filed_on, state, decided_on, paid_on FROM tax_refunds "
        "ORDER BY year DESC, month DESC, id DESC"
    )
    return [Refund(*row) for row in await cur.fetchall()]


async def get_refund(conn: Conn, refund_id: int) -> Refund | None:
    """The refund request with that id, or None."""
    cur = await conn.execute(
        "SELECT id, year, month, amount, filed_on, state, decided_on, paid_on FROM tax_refunds WHERE id = %s",
        (refund_id,),
    )
    row = await cur.fetchone()
    return None if row is None else Refund(*row)


async def lock_refund(conn: Conn, refund_id: int) -> Refund | None:
    """The refund request with that id locked for this transaction, or None."""
    cur = await conn.execute(
        "SELECT id, year, month, amount, filed_on, state, decided_on, paid_on FROM tax_refunds "
        "WHERE id = %s FOR UPDATE",
        (refund_id,),
    )
    row = await cur.fetchone()
    return None if row is None else Refund(*row)


async def refund_files(conn: Conn, refund_id: int) -> list[str]:
    """The refund's file names, newest last."""
    cur = await conn.execute(
        "SELECT name FROM tax_files WHERE refund_id = %s ORDER BY added_at, id", (refund_id,)
    )
    return [str(row[0]) for row in await cur.fetchall()]


_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "approved": ("filed",),
    "rejected": ("filed", "approved"),
    "paid": ("filed", "approved"),
}


async def decide_refund(conn: Conn, refund_id: int, state: str, on: date) -> bool:
    """Move the refund to ``state`` on ``on``; False when that transition is not allowed.

    ``paid`` records ``on`` as the credit day and keeps the decision day an earlier approval set.
    """
    from_states = _TRANSITIONS.get(state)
    if from_states is None:
        return False
    if state == "paid":
        sql = (
            "UPDATE tax_refunds SET state = %s, decided_on = COALESCE(decided_on, %s), paid_on = %s "
            "WHERE id = %s AND state = ANY(%s)"
        )
        args: tuple[object, ...] = (state, on, on, refund_id, list(from_states))
    else:
        sql = "UPDATE tax_refunds SET state = %s, decided_on = %s WHERE id = %s AND state = ANY(%s)"
        args = (state, on, refund_id, list(from_states))
    cur = await conn.execute(sql, args)
    return cur.rowcount == 1
