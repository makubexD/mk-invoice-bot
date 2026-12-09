"""R-E43 to R-E45: the attempts to issue a document and their numbers, against real Postgres."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg.errors import UniqueViolation
from psycopg_pool import AsyncConnectionPool

from invoicebot.modules.exports import issues, records
from invoicebot.modules.exports.audit import By

pytestmark = pytest.mark.asyncio(loop_scope="session")

Conn = AsyncConnection[Any]
_ANA = By("ana", datetime(2026, 12, 9, 15, 0, tzinfo=UTC))
_DATA: dict[str, Any] = {"issue_date": "2026-12-09", "total": "100.00"}


@pytest_asyncio.fixture(loop_scope="session")
async def conn(db_pool: AsyncConnectionPool[Conn]) -> AsyncIterator[Conn]:
    """Yield a connection whose writes are all rolled back."""
    async with db_pool.connection() as connection, connection.transaction(force_rollback=True):
        yield connection


async def _operation(conn: Conn, quote_id: int = 1) -> int:
    operation = await records.create_operation(conn, _ANA, quote_id, f"RK-2026-00{quote_id}", 7)
    assert operation is not None
    return operation.id


async def _reserve(
    conn: Conn, operation_id: int, kind: issues.Kind = "invoice", environment: issues.Environment = "test"
) -> issues.Issue:
    series = issues.Series(environment, "F001")
    return await issues.reserve(conn, operation_id, kind, series, _DATA, "ana")


async def test_reserve_two_of_one_series_give_1_and_2(conn: Conn) -> None:
    """R-E43: the numbers of a series are 1, 2, and each attempt is stored waiting with its data."""
    first = await _reserve(conn, await _operation(conn, 1))
    second = await _reserve(conn, await _operation(conn, 2))

    assert (first.number, second.number) == (1, 2)
    assert first.state == "waiting"
    assert first.data == _DATA
    assert first.approved_by == "ana"
    assert first.duplicate is False


async def test_reserve_test_and_production_number_apart(conn: Conn) -> None:
    """R-E43: the same series in test and in production counts on its own."""
    operation_id = await _operation(conn)

    test = await _reserve(conn, operation_id, "invoice", "test")
    production = await _reserve(conn, operation_id, "guide", "production")

    assert (test.number, production.number) == (1, 1)


async def test_second_unresolved_attempt_is_refused_by_the_database(conn: Conn) -> None:
    """R-E43: one operation has at most one unresolved attempt per kind."""
    operation_id = await _operation(conn)
    await _reserve(conn, operation_id)

    with pytest.raises(UniqueViolation):
        async with conn.transaction():
            await _reserve(conn, operation_id)
    # Another kind of the same operation is not in the way.
    assert (await _reserve(conn, operation_id, "guide")).kind == "guide"


async def test_after_rejected_a_new_attempt_takes_the_next_number(conn: Conn) -> None:
    """R-E43, R-E44: a rejected attempt is resolved; the next one is allowed and its number is new."""
    operation_id = await _operation(conn)
    first = await _reserve(conn, operation_id)
    await issues.answer(conn, first.id, "rejected", issues.Reply("2335", "no"))
    assert await issues.unresolved(conn, operation_id, "invoice") is None

    second = await _reserve(conn, operation_id)

    assert second.number == first.number + 1
    found = await issues.unresolved(conn, operation_id, "invoice")
    assert found is not None
    assert found.id == second.id


async def test_attempt_life_sent_ticket_answer_filed(conn: Conn) -> None:
    """R-E43, R-E44: sent stores the signed XML, then a ticket, SUNAT's answer and the filing."""
    issue = await _reserve(conn, await _operation(conn), "guide")
    taken = await issues.take_waiting(conn)
    assert taken is not None
    assert taken.id == issue.id

    await issues.mark_sent(conn, issue.id, b"<xml/>")
    await issues.ticket(conn, issue.id, "T-1")
    await issues.answer(conn, issue.id, "accepted", issues.Reply("0", "ok", "obs", b"cdr", b"pdf"))
    await issues.filed(conn, issue.id)

    cur = await conn.execute(
        "SELECT state, signed_xml, ticket, cdr, pdf, sunat_code, sunat_notes, sent_at, answered_at, filed_at "
        "FROM exports_issues WHERE id = %s",
        (issue.id,),
    )
    row = await cur.fetchone()
    assert row is not None
    assert row[:7] == ("accepted", b"<xml/>", "T-1", b"cdr", b"pdf", "0", "obs")
    assert all(value is not None for value in row[7:])
    assert await issues.take_waiting(conn) is None


async def test_due_to_ask_claims_watched_attempts_once_per_interval(conn: Conn) -> None:
    """R-E45: a ticket and an attempt being given up are asked on every run; an unclear one and one
    abandoned under 24 hours ago once per interval; an older one, one ended with EM-555 and a waiting one
    never.
    """
    ids = []
    for quote_id in range(1, 8):
        ids.append((await _reserve(conn, await _operation(conn, quote_id))).id)
    ticketed, unclear, giving_up, watched, old, duplicate, waiting = ids
    await issues.ticket(conn, ticketed, "T-1")
    await conn.execute("UPDATE exports_issues SET state = 'unclear' WHERE id = %s", (unclear,))
    await conn.execute("UPDATE exports_issues SET state = 'giving_up' WHERE id = %s", (giving_up,))
    await conn.execute(
        "UPDATE exports_issues SET state = 'abandoned', given_up_at = now() - interval '23 hours' "
        "WHERE id = ANY(%s)",
        ([watched, duplicate],),
    )
    await conn.execute(
        "UPDATE exports_issues SET state = 'abandoned', given_up_at = now() - interval '25 hours' "
        "WHERE id = %s",
        (old,),
    )
    await conn.execute("UPDATE exports_issues SET duplicate = true WHERE id = %s", (duplicate,))

    first = await issues.due_to_ask(conn, timedelta(minutes=5))
    second = await issues.due_to_ask(conn, timedelta(minutes=5))

    assert {issue.id for issue in first} == {ticketed, unclear, giving_up, watched}
    assert {issue.id for issue in second} == {ticketed, giving_up}
    assert not {old, duplicate, waiting} & {issue.id for issue in first}


async def test_two_connections_taking_waiting_rows_never_get_the_same_one(
    db_pool: AsyncConnectionPool[Conn],
) -> None:
    """R-E43: FOR UPDATE SKIP LOCKED gives each task run its own waiting attempt."""
    async with db_pool.connection() as setup:
        await setup.execute("DELETE FROM exports_issues")
        await setup.execute("DELETE FROM exports_series")
        ids = [await _operation(setup, quote_id) for quote_id in (901, 902)]
        for operation_id in ids:
            await _reserve(setup, operation_id)
    try:
        async with (
            db_pool.connection() as one,
            db_pool.connection() as other,
            one.transaction(),
            other.transaction(),
        ):
            a = await issues.take_waiting(one)
            b = await issues.take_waiting(other)
        assert a is not None
        assert b is not None
        assert a.id != b.id
    finally:
        async with db_pool.connection() as cleanup:
            await cleanup.execute("DELETE FROM exports_issues")
            await cleanup.execute("DELETE FROM exports_series")
            await cleanup.execute("DELETE FROM exports_operations WHERE quote_id IN (901, 902)")
