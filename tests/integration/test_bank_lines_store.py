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


async def test_unread_statements_lists_a_filed_statement_without_lines(conn: Conn) -> None:
    """R-G42: a filed statement with no lines read and no failure mark is unread."""
    await _file(conn)

    assert await store.unread_statements(conn) == [store.UnreadStatement("BA-PEN", 2026, 11, "f1", "nov.pdf")]


async def test_unread_statements_excludes_a_statement_with_saved_lines(conn: Conn) -> None:
    """R-G42: a statement whose lines were read is not unread."""
    await _file(conn)
    await store.save_lines(conn, "BA-PEN", 2026, 11, READ)

    assert await store.unread_statements(conn) == []


async def test_unread_statements_excludes_a_marked_statement(conn: Conn) -> None:
    """R-G42: a statement marked as failed is not unread."""
    await _file(conn)
    await store.mark_lines_failed(conn, "BA-PEN", 2026, 11)

    assert await store.unread_statements(conn) == []


async def test_unread_statements_orders_by_account_year_and_month(conn: Conn) -> None:
    """R-G42: unread statements are ordered by account, year and month."""
    for code, year, month in (("BA-Z", 2026, 11), ("BA-A", 2026, 12), ("BA-A", 2026, 11), ("BA-A", 2025, 12)):
        await store.record_statement(
            conn,
            account_code=code,
            year=year,
            month=month,
            file_id="f1",
            file_name="nov.pdf",
            total_in=None,
            total_out=None,
            closing_balance=None,
            filed_by="owner",
        )

    assert [(row.account_code, row.year, row.month) for row in await store.unread_statements(conn)] == [
        ("BA-A", 2025, 12),
        ("BA-A", 2026, 11),
        ("BA-A", 2026, 12),
        ("BA-Z", 2026, 11),
    ]


async def test_mark_lines_failed_returns_false_the_second_time_and_after_save_lines(conn: Conn) -> None:
    """R-G42: mark_lines_failed is True once, then False again, after save_lines or with no row."""
    await _file(conn)
    await _file(conn, month=12)
    await store.save_lines(conn, "BA-PEN", 2026, 12, READ)

    assert await store.mark_lines_failed(conn, "BA-PEN", 2026, 11) is True
    assert await store.mark_lines_failed(conn, "BA-PEN", 2026, 11) is False
    assert await store.mark_lines_failed(conn, "BA-PEN", 2026, 12) is False
    assert await store.mark_lines_failed(conn, "BA-PEN", 2026, 10) is False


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


def _key(nn: int, *, code: str = "BA-PEN", month: int = 11) -> store.LineKey:
    return (code, 2026, month, nn)


async def _matched(
    conn: Conn,
    *,
    code: str = "BA-PEN",
    month: int = 11,
    links: dict[int, int] | None = None,
    asks: dict[int, int] | None = None,
) -> None:
    await store.record_statement(
        conn,
        account_code=code,
        year=2026,
        month=month,
        file_id="f1",
        file_name="nov.pdf",
        total_in=Decimal("999.99"),
        total_out=Decimal("888.88"),
        closing_balance=Decimal("777.77"),
        filed_by="owner",
    )
    await store.save_lines(conn, code, 2026, month, READ)
    await store.save_matches(conn, code, 2026, month, links or {}, asks=asks)


async def test_open_lines_lists_open_lines_of_matched_statements(conn: Conn) -> None:
    """R-G45: open_lines skips unmatched statements, linked lines, skipped lines and answered loans."""
    await _file(conn)
    await store.save_lines(conn, "BA-PEN", 2026, 11, READ)
    assert await store.open_lines(conn) == []

    assert await store.save_matches(conn, "BA-PEN", 2026, 11, {1: 101}) is True
    assert await store.open_lines(conn) == [
        store.OpenLine(
            "BA-PEN",
            2026,
            11,
            store.StatementLine(2, date(2026, 11, 4), "invented second", "out", Decimal("40.25")),
            None,
            False,
            None,
        )
    ]

    await store.mark_asked(conn, _key(2))
    assert [line.asked for line in await store.open_lines(conn)] == [True]

    await store.skip_lines(conn, [_key(2)])
    assert await store.open_lines(conn) == []


async def test_open_lines_excludes_a_line_answered_loan(conn: Conn) -> None:
    """R-G45: a line answered loan is linked and no longer open."""
    await _matched(conn)

    assert await store.answer_line(conn, _key(1), "loan", counterpart="Ana", row_id=701) is True

    assert [line.line.nn for line in await store.open_lines(conn)] == [2]


async def test_open_lines_orders_by_year_month_code_and_nn(conn: Conn) -> None:
    """R-G45: open_lines returns oldest year and month first, then account code and line number."""
    await _matched(conn, code="BA-PEN", month=12)
    await _matched(conn, code="BA-Z", month=11)
    await _matched(conn, code="BA-A", month=11)

    found = await store.open_lines(conn)

    assert [(line.code, line.month, line.line.nn) for line in found] == [
        ("BA-A", 11, 1),
        ("BA-A", 11, 2),
        ("BA-Z", 11, 1),
        ("BA-Z", 11, 2),
        ("BA-PEN", 12, 1),
        ("BA-PEN", 12, 2),
    ]


async def test_open_line_refuses_an_unanswered_difference(conn: Conn) -> None:
    """R-G45: an unanswered difference is listed with its row but is not an answerable open line."""
    await _matched(conn, asks={2: 202})

    assert await store.open_line(conn, _key(2)) is None
    assert await store.open_line(conn, _key(1)) is not None
    assert await store.open_line(conn, _key(99)) is None
    found = await store.open_lines(conn)
    assert [(line.line.nn, line.answer, line.asked, line.difference_row) for line in found] == [
        (1, None, False, None),
        (2, None, False, 202),
    ]


async def test_answer_line_refuses_linked_and_difference_lines_and_changes_nothing(conn: Conn) -> None:
    """R-G45: answering a linked line or an unanswered difference returns False and stores nothing."""
    await _matched(conn, links={1: 101}, asks={2: 202})

    assert await store.answer_line(conn, _key(1), "loan", counterpart="Ana", row_id=301) is False
    assert await store.answer_line(conn, _key(2), "other", counterpart="X", row_id=302) is False
    assert await store.link_line(conn, _key(2), 303) is False
    assert await _stored_links(conn) == [(1, 101, None, None), (2, None, 202, None)]
    cur = await conn.execute(
        "SELECT counterpart FROM bank_lines WHERE account_code = 'BA-PEN' AND year = 2026 "
        "AND month = 11 ORDER BY nn"
    )
    assert await cur.fetchall() == [(None,), (None,)]


async def test_answer_line_stores_the_answer_counterpart_and_row(conn: Conn) -> None:
    """R-G45: answer_line stores the answer, counterpart and row and refuses an answered line again."""
    await _matched(conn)

    assert await store.answer_line(conn, _key(1), "other", counterpart="short name", row_id=555) is True

    assert await _stored_links(conn) == [(1, 555, None, "other"), (2, None, None, None)]
    cur = await conn.execute(
        "SELECT counterpart FROM bank_lines WHERE account_code = 'BA-PEN' AND year = 2026 "
        "AND month = 11 AND nn = 1"
    )
    assert await cur.fetchone() == ("short name",)
    assert [line.line.nn for line in await store.open_lines(conn)] == [2]
    assert await store.answer_line(conn, _key(1), "loan", row_id=556) is False


async def test_a_line_answered_later_can_be_answered_again(conn: Conn) -> None:
    """R-G45: a line answered later stays open and accepts a second answer."""
    await _matched(conn)

    assert await store.answer_line(conn, _key(2), "later") is True
    assert await store.answer_line(conn, _key(2), "loan", counterpart="Ana", row_id=901) is True

    assert (await _stored_links(conn))[1] == (2, 901, None, "loan")


async def test_link_line_links_an_open_line_once(conn: Conn) -> None:
    """R-G45: link_line links an open line once and changes nothing on a second call."""
    await _matched(conn)

    assert await store.link_line(conn, _key(1), 801) is True
    assert await store.link_line(conn, _key(1), 802) is False
    assert await store.link_line(conn, _key(99), 803) is False

    assert (await _stored_links(conn))[0] == (1, 801, None, None)
    assert [line.line.nn for line in await store.open_lines(conn)] == [2]


async def test_a_row_held_by_one_line_is_never_given_to_a_second_line(conn: Conn) -> None:
    """R-G45, E-D824: link_line and answer_line refuse a row another line holds; a freed row can be taken."""
    await _matched(conn)
    assert await store.answer_line(conn, _key(1), "sale", row_id=821) is True

    assert await store.link_line(conn, _key(2), 821) is False
    assert await store.answer_line(conn, _key(2), "sale", row_id=821) is False
    assert (await _stored_links(conn))[1] == (2, None, None, None)

    assert await store.link_line(conn, _key(2), 822) is True
    assert await store.unlink_line(conn, _key(1), 821) is True
    assert await store.answer_line(conn, _key(1), "sale", row_id=822) is False
    assert await store.answer_line(conn, _key(1), "sale", row_id=821) is True


async def test_a_row_another_line_asks_about_is_not_given_away(conn: Conn) -> None:
    """R-G45, E-D824: a row held only as another line's asked row is refused; the asker may take it."""
    await _matched(conn)
    await conn.execute("UPDATE bank_lines SET asked_row_id = 831, answer = 'gone' WHERE nn = 2")

    assert await store.link_line(conn, _key(1), 831) is False
    assert await store.answer_line(conn, _key(1), "sale", row_id=831) is False
    assert await store.answer_line(conn, _key(2), "sale", row_id=831) is True


async def test_save_matches_refuses_a_row_another_statement_holds(conn: Conn) -> None:
    """R-G45: the automatic match changes nothing when a row it names was taken by a line meanwhile."""
    await _matched(conn)
    assert await store.link_line(conn, _key(1), 841) is True
    await _file(conn, month=12)
    await store.save_lines(conn, "BA-PEN", 2026, 12, READ)

    assert await store.save_matches(conn, "BA-PEN", 2026, 12, {1: 841}) is False
    assert await store.save_matches(conn, "BA-PEN", 2026, 12, {1: 842}) is True


async def test_unlink_line_unlinks_a_sale_line_and_opens_it_again(conn: Conn) -> None:
    """E-D824: unlink_line removes the link of a linked sale line and open_line returns it."""
    await _matched(conn)
    assert await store.answer_line(conn, _key(1), "sale", row_id=811) is True

    assert await store.unlink_line(conn, _key(1), 811) is True

    assert (await _stored_links(conn))[0] == (1, None, None, "sale")
    found = await store.open_line(conn, _key(1))
    assert found is not None
    assert found.line.nn == 1


async def test_unlink_line_with_a_wrong_row_changes_nothing(conn: Conn) -> None:
    """E-D824: unlink_line with another row id returns False and keeps the sale link."""
    await _matched(conn)
    assert await store.answer_line(conn, _key(1), "sale", row_id=812) is True

    assert await store.unlink_line(conn, _key(1), 999) is False

    assert (await _stored_links(conn))[0] == (1, 812, None, "sale")


async def test_unlink_line_leaves_an_exchange_line_untouched(conn: Conn) -> None:
    """E-D824: unlink_line does not touch a line answered exchange."""
    await _matched(conn)
    assert await store.answer_line(conn, _key(1), "exchange", row_id=813) is True

    assert await store.unlink_line(conn, _key(1), 813) is False

    assert (await _stored_links(conn))[0] == (1, 813, None, "exchange")


async def test_bank_api_exposes_unlink_line(conn: Conn) -> None:
    """E-D824: the bank module's public surface exposes unlink_line."""
    await _matched(conn)
    assert await bank_api.answer_line(conn, _key(1), "sale", row_id=814) is True

    assert await bank_api.unlink_line(conn, _key(1), 814) is True
    assert (await _stored_links(conn))[0] == (1, None, None, "sale")


async def test_skip_lines_skips_unanswered_lines_only(conn: Conn) -> None:
    """R-G45: skip_lines marks unanswered lines skip and leaves a difference question untouched."""
    await _matched(conn, asks={1: 101})

    await store.skip_lines(conn, [_key(1), _key(2)])

    assert await _stored_links(conn) == [(1, None, 101, None), (2, None, None, "skip")]


async def test_skip_lines_marks_a_gone_line_skip(conn: Conn) -> None:
    """R-G45: a gone line is unanswered and skip_lines can mark it skip."""
    await _matched(conn, month=12, asks={1: 101})
    assert await store.answer_difference(conn, "BA-PEN", 2026, 12, 1, "gone") is True

    await store.skip_lines(conn, [_key(1, month=12)])

    cur = await conn.execute(
        "SELECT answer FROM bank_lines WHERE account_code = 'BA-PEN' AND year = 2026 "
        "AND month = 12 AND nn = 1"
    )
    assert await cur.fetchone() == ("skip",)


async def test_a_gone_line_is_open_and_answered_later_then_loan(conn: Conn) -> None:
    """R-G45: a gone line is open with no difference row, then can be answered later and loan."""
    await _matched(conn, asks={2: 202})
    assert await store.answer_difference(conn, "BA-PEN", 2026, 11, 2, "gone") is True

    listed = await store.open_lines(conn)
    assert [(line.line.nn, line.answer, line.difference_row) for line in listed] == [
        (1, None, None),
        (2, "gone", None),
    ]
    found = await store.open_line(conn, _key(2))
    assert found is not None
    assert (found.answer, found.difference_row) == ("gone", None)

    assert await store.answer_line(conn, _key(2), "later") is True
    later = await store.open_line(conn, _key(2))
    assert later is not None
    assert (later.answer, later.difference_row) == ("later", None)
    assert await store.answer_line(conn, _key(2), "loan", counterpart="Ana", row_id=402) is True

    assert (await _stored_links(conn))[1] == (2, 402, 202, "loan")
    assert await store.open_line(conn, _key(2)) is None


async def test_answered_lines_returns_remembered_answers_latest_first(conn: Conn) -> None:
    """R-G45: answered_lines lists exchange, exchange_own, loan and other, latest first."""
    await _matched(conn, month=10)
    await _matched(conn, month=11)
    await _matched(conn, month=12)
    assert await store.answer_line(conn, _key(1, month=10), "exchange_own") is True
    assert await store.answer_line(conn, _key(2, month=10), "sale") is True
    assert await store.answer_line(conn, _key(1, month=11), "other", counterpart="old", row_id=11) is True
    assert await store.answer_line(conn, _key(2, month=11), "later") is True
    assert await store.answer_line(conn, _key(1, month=12), "exchange", row_id=21) is True
    assert await store.answer_line(conn, _key(2, month=12), "loan", counterpart="Ana", row_id=22) is True

    assert await store.answered_lines(conn) == [
        ("out", "invented second", "loan", "Ana"),
        ("in", "invented first", "exchange", None),
        ("in", "invented first", "other", "old"),
        ("in", "invented first", "exchange_own", None),
    ]


async def test_bank_api_exposes_the_unknown_line_functions(conn: Conn) -> None:
    """R-G45: the bank module's public surface exposes the unknown-line functions and types."""
    await _matched(conn)
    first: bank_api.LineKey = ("BA-PEN", 2026, 11, 1)
    second: bank_api.LineKey = ("BA-PEN", 2026, 11, 2)

    found = await bank_api.open_line(conn, first)
    assert isinstance(found, bank_api.OpenLine)
    await bank_api.mark_asked(conn, first)
    asked = await bank_api.open_line(conn, first)
    assert asked is not None
    assert asked.asked is True
    assert await bank_api.link_line(conn, first, 601) is True
    assert await bank_api.answer_line(conn, second, "other", "Nombre", 602) is True
    assert await bank_api.answered_lines(conn) == [("out", "invented second", "other", "Nombre")]
    assert await bank_api.skip_lines(conn, [first, second]) is None
    assert await bank_api.open_lines(conn) == []
