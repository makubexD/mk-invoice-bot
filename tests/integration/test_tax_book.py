"""R-TX5, R-TX8: the expenses door's book moves for the tax trail."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.expenses_db import clear_expenses
from invoicebot.modules.expenses import api

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
Conn = AsyncConnection[Any]


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_rows(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


@pytest_asyncio.fixture(loop_scope="session")
async def conn(db_pool: Pool) -> AsyncIterator[Conn]:
    """Yield a connection whose writes are all rolled back."""
    async with db_pool.connection() as connection, connection.transaction(force_rollback=True):
        yield connection


async def _insert(
    conn: Conn,
    *,
    day: date,
    out_pen: str | None = None,
    in_pen: str | None = None,
    account: str = "BCA",
    state: str = "present",
) -> int:
    cur = await conn.execute(
        "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, row_date, date_text, concept, "
        "in_pen, out_pen, state) VALUES ('owner', %s, %s, %s, %s, 'Pago impuestos', %s, %s, %s) RETURNING id",
        (
            f"tax-book-{uuid4().hex}",
            account,
            day,
            day.isoformat(),
            None if in_pen is None else Decimal(in_pen),
            None if out_pen is None else Decimal(out_pen),
            state,
        ),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def test_book_moves_lists_outflows_from_since(conn: Conn) -> None:
    """R-TX5: out lists only present soles outflows dated from since on, with their amount and account."""
    await _insert(conn, day=date(2026, 10, 31), out_pen="50.00", account="Antes")
    await _insert(conn, day=date(2026, 11, 5), in_pen="80.00", account="Entrada")
    want = await _insert(conn, day=date(2026, 11, 1), out_pen="1240.00")

    moves = await api.book_moves(conn, out=True, since=date(2026, 11, 1))

    assert moves == [api.BookMove(want, date(2026, 11, 1), "BCA", "Pago impuestos", Decimal("1240.00"))]


async def test_book_moves_lists_inflows_when_asked(conn: Conn) -> None:
    """R-TX8: out=False lists present soles inflows from since on and leaves outflows out."""
    await _insert(conn, day=date(2026, 11, 2), out_pen="70.00")
    await _insert(conn, day=date(2026, 10, 20), in_pen="30.00")
    want = await _insert(conn, day=date(2026, 11, 3), in_pen="8500.00", account="BBVA")

    moves = await api.book_moves(conn, out=False, since=date(2026, 11, 1))

    assert moves == [api.BookMove(want, date(2026, 11, 3), "BBVA", "Pago impuestos", Decimal("8500.00"))]


async def test_book_moves_skips_gone_pending_and_zero_rows(conn: Conn) -> None:
    """R-TX5, E-D771: gone, pending and zero-amount rows are not offered."""
    await _insert(conn, day=date(2026, 11, 2), out_pen="10.00", state="gone")
    await _insert(conn, day=date(2026, 11, 2), out_pen="20.00", state="pending")
    await _insert(conn, day=date(2026, 11, 2), out_pen="0.00")

    assert await api.book_moves(conn, out=True, since=date(2026, 11, 1)) == []


async def test_book_moves_are_newest_first_by_date_then_id(conn: Conn) -> None:
    """R-TX5: moves are newest first, and same-day rows by descending id."""
    older = await _insert(conn, day=date(2026, 11, 2), out_pen="10.00")
    newer = await _insert(conn, day=date(2026, 11, 5), out_pen="20.00")
    same_a = await _insert(conn, day=date(2026, 11, 2), out_pen="30.00")
    same_b = await _insert(conn, day=date(2026, 11, 2), out_pen="40.00")

    moves = await api.book_moves(conn, out=True, since=date(2026, 11, 1))

    assert [move.id for move in moves] == [newer, same_b, same_a, older]


async def test_present_moves_skips_gone_rows_and_is_oldest_first(conn: Conn) -> None:
    """R-TX5, E-D771: present_moves returns the given present rows oldest first and skips a gone id."""
    out_row = await _insert(conn, day=date(2026, 11, 3), out_pen="1240.00")
    in_row = await _insert(conn, day=date(2026, 11, 1), in_pen="8500.00", account="BBVA")
    gone = await _insert(conn, day=date(2026, 11, 2), out_pen="99.00", state="gone")
    await _insert(conn, day=date(2026, 11, 4), out_pen="7.00")

    moves = await api.present_moves(conn, [out_row, gone, in_row])

    assert moves == [
        api.BookMove(in_row, date(2026, 11, 1), "BBVA", "Pago impuestos", Decimal("8500.00")),
        api.BookMove(out_row, date(2026, 11, 3), "BCA", "Pago impuestos", Decimal("1240.00")),
    ]


async def test_present_moves_reports_out_pen_when_in_pen_is_zero(conn: Conn) -> None:
    """R-TX5: a present row with in_pen 0 and out_pen set reports its out_pen amount."""
    row = await _insert(conn, day=date(2026, 11, 3), in_pen="0.00", out_pen="1240.00")

    moves = await api.present_moves(conn, [row])

    assert moves == [
        api.BookMove(row, date(2026, 11, 3), "BCA", "Pago impuestos", Decimal("1240.00")),
    ]
