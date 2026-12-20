"""R-G42: storing a statement's movement lines and totals through ``bank.store``.

R-G44: storing the open difference question and its answer.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.bank import store
from invoicebot.modules.bank.lines import Line, Read

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
Conn = AsyncConnection[Any]

READ = Read(
    lines=(
        Line(date(2026, 11, 3), "invented first", "in", Decimal("120.50")),
        Line(date(2026, 11, 4), "invented second", "out", Decimal("40.25")),
    ),
    total_in=Decimal("120.50"),
    total_out=Decimal("40.25"),
    closing=Decimal("80.25"),
)


@pytest_asyncio.fixture(loop_scope="session")
async def conn(db_pool: Pool) -> AsyncIterator[Conn]:
    """Yield a connection whose writes are all rolled back."""
    async with db_pool.connection() as connection, connection.transaction(force_rollback=True):
        yield connection


async def _file(conn: Conn, *, month: int = 11) -> None:
    await store.record_statement(
        conn,
        account_code="BA-PEN",
        year=2026,
        month=month,
        file_id="f1",
        file_name="nov.pdf",
        total_in=Decimal("999.99"),
        total_out=Decimal("888.88"),
        closing_balance=Decimal("777.77"),
        filed_by="owner",
    )


async def _stored_lines(conn: Conn) -> list[tuple[Any, ...]]:
    cur = await conn.execute(
        "SELECT nn, day, description, direction, amount FROM bank_lines "
        "WHERE account_code = 'BA-PEN' AND year = 2026 AND month = 11 ORDER BY nn"
    )
    return list(await cur.fetchall())


async def test_save_lines_stores_lines_in_order_stamps_and_writes_totals(conn: Conn) -> None:
    """R-G42: saving on a filed row inserts the lines in order, stamps lines_read_at and overwrites totals."""
    await _file(conn)

    assert await store.save_lines(conn, "BA-PEN", 2026, 11, READ) is True

    assert await _stored_lines(conn) == [
        (1, date(2026, 11, 3), "invented first", "in", Decimal("120.50")),
        (2, date(2026, 11, 4), "invented second", "out", Decimal("40.25")),
    ]
    row = await store.get_statement(conn, "BA-PEN", 2026, 11)
    assert row is not None
    assert (row.total_in, row.total_out, row.closing_balance) == (
        Decimal("120.50"),
        Decimal("40.25"),
        Decimal("80.25"),
    )
    cur = await conn.execute(
        "SELECT lines_read_at IS NOT NULL FROM bank_statements WHERE account_code = 'BA-PEN'"
    )
    fetched = await cur.fetchone()
    assert fetched is not None
    assert fetched[0] is True


async def test_save_lines_twice_returns_false_and_adds_no_row(conn: Conn) -> None:
    """R-G42: saving twice returns False the second time and adds no row."""
    await _file(conn)
    await store.save_lines(conn, "BA-PEN", 2026, 11, READ)

    assert await store.save_lines(conn, "BA-PEN", 2026, 11, READ) is False
    assert len(await _stored_lines(conn)) == 2


async def test_save_lines_for_a_missing_month_returns_false_and_adds_nothing(conn: Conn) -> None:
    """R-G42: saving for a month with no row returns False and adds nothing."""
    assert await store.save_lines(conn, "BA-PEN", 2026, 11, READ) is False
    assert await _stored_lines(conn) == []


async def test_lines_read_tracks_whether_lines_were_read(conn: Conn) -> None:
    """R-G42: lines_read is False before, True after, and False for a month with no row."""
    assert await store.lines_read(conn, "BA-PEN", 2026, 11) is False
    await _file(conn)
    assert await store.lines_read(conn, "BA-PEN", 2026, 11) is False

    await store.save_lines(conn, "BA-PEN", 2026, 11, READ)

    assert await store.lines_read(conn, "BA-PEN", 2026, 11) is True
    assert await store.lines_read(conn, "BA-PEN", 2026, 12) is False


async def test_a_read_with_no_lines_still_stamps(conn: Conn) -> None:
    """R-G42: a Read with no lines still stamps the row and writes its totals."""
    await _file(conn)
    empty = Read(lines=(), total_in=Decimal("0.00"), total_out=Decimal("0.00"), closing=Decimal("0.00"))

    assert await store.save_lines(conn, "BA-PEN", 2026, 11, empty) is True

    assert await store.lines_read(conn, "BA-PEN", 2026, 11) is True
    assert await _stored_lines(conn) == []


async def test_unmatched_statements_only_lists_read_unmatched_months(conn: Conn) -> None:
    """R-G43: an unread statement is not unmatched; once lines are read it is."""
    await _file(conn)
    assert await store.unmatched_statements(conn) == []

    await store.save_lines(conn, "BA-PEN", 2026, 11, READ)

    assert await store.unmatched_statements(conn) == [("BA-PEN", 2026, 11)]


async def test_save_matches_marks_the_statement_linked_and_matched(conn: Conn) -> None:
    """R-G43: save_matches stamps matched_at and the links show in matched_months and linked_rows."""
    await _file(conn)
    await store.save_lines(conn, "BA-PEN", 2026, 11, READ)

    assert await store.save_matches(conn, "BA-PEN", 2026, 11, {1: 101, 2: 102}) is True

    assert await store.unmatched_statements(conn) == []
    assert await store.matched_months(conn) == {("BA-PEN", 2026, 11)}
    assert await store.linked_rows(conn) == {101, 102}
    assert await store.statement_lines(conn, "BA-PEN", 2026, 11) == [
        store.StatementLine(1, date(2026, 11, 3), "invented first", "in", Decimal("120.50")),
        store.StatementLine(2, date(2026, 11, 4), "invented second", "out", Decimal("40.25")),
    ]


async def test_save_matches_twice_returns_false_and_keeps_the_first_links(conn: Conn) -> None:
    """R-G43: a second save_matches returns False and leaves the first links in place."""
    await _file(conn)
    await store.save_lines(conn, "BA-PEN", 2026, 11, READ)
    await store.save_matches(conn, "BA-PEN", 2026, 11, {1: 101})

    assert await store.save_matches(conn, "BA-PEN", 2026, 11, {2: 202}) is False
    assert await store.linked_rows(conn) == {101}


async def test_save_matches_for_a_missing_month_returns_false(conn: Conn) -> None:
    """R-G43: save_matches on a statement that does not exist returns False."""
    assert await store.save_matches(conn, "BA-PEN", 2026, 11, {1: 101}) is False
    assert await store.linked_rows(conn) == set()


async def _stored_links(conn: Conn) -> list[tuple[Any, ...]]:
    cur = await conn.execute(
        "SELECT nn, book_row_id, asked_row_id, answer FROM bank_lines "
        "WHERE account_code = 'BA-PEN' AND year = 2026 AND month = 11 ORDER BY nn"
    )
    return list(await cur.fetchall())


async def test_save_matches_stores_asks_and_linked_rows_returns_them(conn: Conn) -> None:
    """R-G44: asks are stored as asked_row_id, not linked yet, and linked_rows returns both kinds of id."""
    await _file(conn)
    await store.save_lines(conn, "BA-PEN", 2026, 11, READ)

    assert await store.save_matches(conn, "BA-PEN", 2026, 11, {1: 101}, asks={2: 202}) is True

    assert await _stored_links(conn) == [(1, 101, None, None), (2, None, 202, None)]
    assert await store.linked_rows(conn) == {101, 202}


async def test_open_difference_returns_the_pair_then_none_after_an_answer(conn: Conn) -> None:
    """R-G44: open_difference returns the asked line and its row while unanswered, then None."""
    await _file(conn)
    await store.save_lines(conn, "BA-PEN", 2026, 11, READ)
    await store.save_matches(conn, "BA-PEN", 2026, 11, {}, asks={2: 202})
    expected = store.StatementDifference(
        store.StatementLine(2, date(2026, 11, 4), "invented second", "out", Decimal("40.25")),
        202,
    )

    assert await store.open_difference(conn, "BA-PEN", 2026, 11, 2) == expected
    assert await store.open_difference(conn, "BA-PEN", 2026, 11, 1) is None

    assert await store.answer_difference(conn, "BA-PEN", 2026, 11, 2, "keep") is True
    assert await store.open_difference(conn, "BA-PEN", 2026, 11, 2) is None


@pytest.mark.parametrize("answer", ["keep", "fix"])
async def test_answer_difference_links_the_row_once(conn: Conn, answer: str) -> None:
    """R-G44: a first keep or fix answer links asked_row_id as book_row_id and a second answer is refused."""
    await _file(conn)
    await store.save_lines(conn, "BA-PEN", 2026, 11, READ)
    await store.save_matches(conn, "BA-PEN", 2026, 11, {}, asks={2: 202})

    assert await store.answer_difference(conn, "BA-PEN", 2026, 11, 2, answer) is True
    assert (await _stored_links(conn))[1] == (2, 202, 202, answer)
    assert await store.answer_difference(conn, "BA-PEN", 2026, 11, 2, "keep") is False
    assert (await _stored_links(conn))[1] == (2, 202, 202, answer)


async def test_answer_difference_gone_closes_without_linking(conn: Conn) -> None:
    """R-G44: a gone answer closes the question and leaves book_row_id empty."""
    await _file(conn)
    await store.save_lines(conn, "BA-PEN", 2026, 11, READ)
    await store.save_matches(conn, "BA-PEN", 2026, 11, {}, asks={2: 202})

    assert await store.answer_difference(conn, "BA-PEN", 2026, 11, 2, "gone") is True

    assert (await _stored_links(conn))[1] == (2, None, 202, "gone")
    assert await store.open_difference(conn, "BA-PEN", 2026, 11, 2) is None


async def test_answer_difference_refuses_a_line_never_asked(conn: Conn) -> None:
    """R-G44: a line that was never asked cannot be answered."""
    await _file(conn)
    await store.save_lines(conn, "BA-PEN", 2026, 11, READ)
    await store.save_matches(conn, "BA-PEN", 2026, 11, {1: 101})

    assert await store.answer_difference(conn, "BA-PEN", 2026, 11, 1, "keep") is False
    assert await store.answer_difference(conn, "BA-PEN", 2026, 11, 2, "fix") is False
    assert await _stored_links(conn) == [(1, 101, None, None), (2, None, None, None)]


async def test_bank_api_exports_the_difference_question(conn: Conn) -> None:
    """R-G44: the bank module's public surface exposes the question, its answer and their type."""
    await _file(conn)
    await store.save_lines(conn, "BA-PEN", 2026, 11, READ)
    await bank_api.save_matches(conn, "BA-PEN", 2026, 11, {}, asks={2: 202})

    found = await bank_api.open_difference(conn, "BA-PEN", 2026, 11, 2)
    assert isinstance(found, bank_api.StatementDifference)
    assert found.row_id == 202
    assert await bank_api.answer_difference(conn, "BA-PEN", 2026, 11, 2, "fix") is True
    assert await bank_api.open_difference(conn, "BA-PEN", 2026, 11, 2) is None
