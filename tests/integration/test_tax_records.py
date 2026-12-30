"""R-TX3, R-TX5, R-TX7, R-TX8: tax months, refund requests, links and files through ``tax.records``."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.modules.tax import records

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
Conn = AsyncConnection[Any]


@pytest_asyncio.fixture(loop_scope="session")
async def conn(db_pool: Pool) -> AsyncIterator[Conn]:
    """Yield a connection whose writes are all rolled back."""
    async with db_pool.connection() as connection, connection.transaction(force_rollback=True):
        yield connection


async def _refund(conn: Conn, *, month: int = 11) -> int:
    refund_id = await records.add_refund(conn, 2026, month, Decimal("8500.00"), date(2026, 11, 10))
    assert refund_id is not None
    return refund_id


async def test_month_id_twice_returns_one_row(conn: Conn) -> None:
    """R-TX3: asking for the same tax month twice returns the same id and one row."""
    first = await records.month_id(conn, 2026, 11)
    second = await records.month_id(conn, 2026, 11)

    cur = await conn.execute("SELECT count(*) FROM tax_months WHERE year = 2026 AND month = 11")
    row = await cur.fetchone()
    assert first == second
    assert row is not None
    assert row[0] == 1


async def test_get_month_unknown_is_empty_and_creates_nothing(conn: Conn) -> None:
    """R-TX3: an unknown month is empty and does not create a row."""
    month = await records.get_month(conn, 2026, 10)

    cur = await conn.execute("SELECT count(*) FROM tax_months")
    row = await cur.fetchone()
    assert month == records.Month(2026, 10, None, (), (), ())
    assert row is not None
    assert row[0] == 0


async def test_linked_row_cannot_be_linked_again(conn: Conn) -> None:
    """R-TX5: a book row marked as a payment cannot be marked again as a payment or a credit."""
    refund_id = await _refund(conn)
    assert await records.link_month(conn, 101, 2026, 11) is True

    assert await records.link_month(conn, 101, 2026, 11) is False
    assert await records.link_refund(conn, 101, refund_id) is False
    assert await records.linked_rows(conn) == {101}


async def test_linked_credit_row_cannot_be_linked_as_payment(conn: Conn) -> None:
    """R-TX5: a book row marked as a refund credit cannot be marked as a payment."""
    refund_id = await _refund(conn)

    assert await records.link_refund(conn, 202, refund_id) is True
    assert await records.link_refund(conn, 202, refund_id) is False
    assert await records.link_month(conn, 202, 2026, 11) is False


async def test_second_live_refund_of_a_month_is_refused(conn: Conn) -> None:
    """R-TX7: a month with a live refund request refuses another one."""
    assert await _refund(conn) is not None

    assert await records.add_refund(conn, 2026, 11, Decimal("8000.00"), date(2026, 11, 11)) is None


async def test_new_refund_after_rejection_is_accepted(conn: Conn) -> None:
    """R-TX7: rejecting a request lets the same month be filed again."""
    first = await _refund(conn)
    assert await records.decide_refund(conn, first, "rejected", date(2026, 11, 12)) is True

    second = await records.add_refund(conn, 2026, 11, Decimal("9000.00"), date(2026, 11, 13))

    assert second is not None
    assert second != first


@pytest.mark.parametrize(
    ("initial", "target", "month"),
    [
        pytest.param("filed", "approved", 1, id="filed-approved"),
        pytest.param("filed", "rejected", 2, id="filed-rejected"),
        pytest.param("filed", "paid", 3, id="filed-paid"),
        pytest.param("approved", "rejected", 4, id="approved-rejected"),
        pytest.param("approved", "paid", 5, id="approved-paid"),
    ],
)
async def test_allowed_refund_transition_returns_true(
    conn: Conn, initial: str, target: str, month: int
) -> None:
    """R-TX8: every allowed state transition succeeds and records its date."""
    refund_id = await _refund(conn, month=month)
    if initial == "approved":
        assert await records.decide_refund(conn, refund_id, "approved", date(2026, 11, 11)) is True

    assert await records.decide_refund(conn, refund_id, target, date(2026, 11, 12)) is True

    refund = await records.get_refund(conn, refund_id)
    assert refund is not None
    assert refund.state == target
    keeps_approval = initial == "approved" and target == "paid"
    assert refund.decided_on == (date(2026, 11, 11) if keeps_approval else date(2026, 11, 12))
    assert refund.paid_on == (date(2026, 11, 12) if target == "paid" else None)


@pytest.mark.parametrize(
    ("initial", "target", "month"),
    [
        pytest.param("approved", "approved", 6, id="approved-approved"),
        pytest.param("paid", "rejected", 7, id="paid-rejected"),
        pytest.param("rejected", "paid", 8, id="rejected-paid"),
    ],
)
async def test_disallowed_refund_transition_returns_false(
    conn: Conn, initial: str, target: str, month: int
) -> None:
    """R-TX8: a transition not allowed from the current state changes nothing and returns False."""
    refund_id = await _refund(conn, month=month)
    if initial != "filed":
        assert await records.decide_refund(conn, refund_id, initial, date(2026, 11, 11)) is True

    assert await records.decide_refund(conn, refund_id, target, date(2026, 11, 12)) is False

    refund = await records.get_refund(conn, refund_id)
    assert refund is not None
    assert refund.state == initial
    assert refund.decided_on == date(2026, 11, 11)


async def test_set_amount_and_files_build_the_month(conn: Conn) -> None:
    """R-TX3, R-TX6: a month keeps its amount, linked rows and file names newest last."""
    mid = await records.month_id(conn, 2026, 11)
    await records.set_amount(conn, 2026, 11, Decimal("1240.00"))
    await records.add_file(conn, "guide", "d1", "Guia_11-2026.pdf", "admin", month_id=mid)
    await records.add_file(conn, "guide", "d2", "Guia_11-2026_2.pdf", "admin", month_id=mid)
    await records.add_file(conn, "proof", "d3", "Constancia_11-2026.pdf", "admin", month_id=mid)
    await records.link_month(conn, 303, 2026, 11)

    month = await records.get_month(conn, 2026, 11)

    assert month.amount == Decimal("1240.00")
    assert month.row_ids == (303,)
    assert month.guides == ("Guia_11-2026.pdf", "Guia_11-2026_2.pdf")
    assert month.proofs == ("Constancia_11-2026.pdf",)
    assert await records.file_count(conn, mid, "guide") == 2
    assert await records.months(conn, 2026) == [month]


async def test_refunds_and_files_are_listed(conn: Conn) -> None:
    """R-TX7: refunds come newest month first and keep their own file names newest last."""
    older = await _refund(conn, month=5)
    newer = await _refund(conn, month=9)
    await records.add_file(conn, "refund", "f1", "Devolucion_09-2026.pdf", "admin", refund_id=newer)
    await records.add_file(conn, "refund", "f2", "Devolucion_09-2026_2.pdf", "admin", refund_id=newer)

    listed = await records.refunds(conn)

    assert [refund.id for refund in listed] == [newer, older]
    assert await records.refund_files(conn, newer) == ["Devolucion_09-2026.pdf", "Devolucion_09-2026_2.pdf"]
    assert await records.get_refund(conn, -1) is None


async def test_lock_refund_returns_the_refund(conn: Conn) -> None:
    """R-TX8: lock_refund returns the refund request locked, or None when unknown."""
    refund_id = await _refund(conn)

    locked = await records.lock_refund(conn, refund_id)

    assert locked is not None
    assert (locked.id, locked.year, locked.month, locked.state) == (refund_id, 2026, 11, "filed")
    assert await records.lock_refund(conn, -1) is None
