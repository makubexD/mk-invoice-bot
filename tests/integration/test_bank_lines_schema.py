"""R-G42: the schema of the stored bank statement lines."""

from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg.errors import CheckViolation, UniqueViolation
from psycopg_pool import AsyncConnectionPool

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
Conn = AsyncConnection[Any]

INSERT_LINE = """
    INSERT INTO bank_lines (account_code, year, month, nn, day, description, direction, amount)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
"""


@pytest_asyncio.fixture(loop_scope="session")
async def conn(db_pool: Pool) -> AsyncIterator[Conn]:
    """Yield a connection whose writes are all rolled back."""
    async with db_pool.connection() as connection, connection.transaction(force_rollback=True):
        yield connection


async def test_a_bank_line_inserts(conn: Conn) -> None:
    """R-G42: a valid movement line inserts."""
    await conn.execute(
        INSERT_LINE,
        ("BA-PEN", 2026, 11, 1, date(2026, 11, 3), "invented movement", "in", Decimal("10.00")),
    )

    cur = await conn.execute("SELECT count(*) FROM bank_lines WHERE account_code = 'BA-PEN'")
    row = await cur.fetchone()
    assert row is not None
    assert row[0] == 1


async def test_a_second_line_with_the_same_key_is_refused(conn: Conn) -> None:
    """R-G42: a second line with the same account, year, month and nn is a unique violation."""
    args = ("BA-PEN", 2026, 11, 1, date(2026, 11, 3), "invented movement", "in", Decimal("10.00"))
    await conn.execute(INSERT_LINE, args)

    with pytest.raises(UniqueViolation):
        async with conn.transaction():
            await conn.execute(INSERT_LINE, args)


@pytest.mark.parametrize(
    "bad_value",
    [
        pytest.param(("x", Decimal("10.00")), id="direction"),
        pytest.param(("in", Decimal("-1.00")), id="amount"),
    ],
)
async def test_a_bad_direction_or_amount_is_refused(conn: Conn, bad_value: tuple[str, Decimal]) -> None:
    """R-G42: direction 'x' and amount -1 are check violations."""
    direction, amount = bad_value
    with pytest.raises(CheckViolation):
        async with conn.transaction():
            await conn.execute(
                INSERT_LINE,
                ("BA-PEN", 2026, 11, 1, date(2026, 11, 3), "invented movement", direction, amount),
            )


async def test_a_zero_nn_is_refused(conn: Conn) -> None:
    """R-G42: nn 0 is a check violation."""
    with pytest.raises(CheckViolation):
        async with conn.transaction():
            await conn.execute(
                INSERT_LINE,
                ("BA-PEN", 2026, 11, 0, date(2026, 11, 3), "invented movement", "in", Decimal("10.00")),
            )


async def test_a_statement_inserted_without_lines_read_at_has_it_null(conn: Conn) -> None:
    """R-G42: a bank_statements row inserted without lines_read_at has it NULL."""
    cur = await conn.execute(
        "INSERT INTO bank_statements (account_code, year, month, file_id, file_name, filed_by, filed_at) "
        "VALUES ('BA-PEN', 2026, 11, 'f1', 'nov.pdf', 'owner', now()) RETURNING lines_read_at"
    )
    row = await cur.fetchone()
    assert row is not None
    assert row[0] is None
