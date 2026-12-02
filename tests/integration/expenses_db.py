"""Helpers for the expenses integration tests: a clean expenses schema, parties and seeded categories."""

from typing import Any

from psycopg import AsyncConnection

# Children first: each table's foreign keys point at the ones after it.
_EXPENSES_TABLES = (
    "expenses_book_rows",
    "expenses_payments",
    "expenses_documents",
    "expenses_checks",
    "expenses_expenses",
    "expenses_months",
    "bank_statements",
)


async def clear_expenses(conn: AsyncConnection[Any]) -> None:
    """Empty the expenses tables, ``bank_statements`` and expenses audit; run before ``clear_catalog``."""
    async with conn.transaction():
        for table in _EXPENSES_TABLES:
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608  fixed table names above
        await conn.execute("DELETE FROM k_audit WHERE module = 'expenses'")


async def add_party(
    conn: AsyncConnection[Any], short_name: str, *, kind: str = "vendor", ruc: str | None = None
) -> int:
    """Insert a catalog party and return its id."""
    cur = await conn.execute(
        "INSERT INTO catalog_parties (kind, short_name, ruc) VALUES (%s, %s, %s) RETURNING id",
        (kind, short_name, ruc),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def category_id(conn: AsyncConnection[Any], name: str) -> int:
    """Return the id of a seeded expense category by name."""
    cur = await conn.execute(
        "SELECT c.id FROM catalog_categories c JOIN catalog_groups g ON g.id = c.group_id "
        "WHERE g.purpose = 'expenses' AND c.name = %s",
        (name,),
    )
    row = await cur.fetchone()
    assert row is not None, f"no seeded expense category {name!r}"
    return int(row[0])
