"""Helpers for the expenses integration tests: a clean expenses schema, parties and seeded categories."""

from datetime import UTC, datetime
from typing import Any

from psycopg import AsyncConnection

from integration.catalog_chat import CatalogChat
from invoicebot.kernel.setting_store import StoredSetting, delete_setting, save_setting
from invoicebot.kernel.text_check import MESSAGE, check_edit
from invoicebot.kernel.text_store import StoredText
from invoicebot.modules.expenses.texts_es import EXPENSES

# Children first: each table's foreign keys point at the ones after it.
_EXPENSES_TABLES = (
    "receipts_claims",
    "expenses_containers",
    "expenses_book_rows",
    "expenses_payments",
    "expenses_documents",
    "expenses_checks",
    "expenses_tips",
    "expenses_captured",
    "expenses_joins",
    "expenses_expenses",
    "expenses_months",
    "bank_lines",
    "bank_statements",
    "bank_closed_months",
    "expenses_captured_start",
    "expenses_captured_dropped",
    "expenses_foreign_moved",
)


async def clear_expenses(conn: AsyncConnection[Any]) -> None:
    """Empty the expenses tables, ``bank_statements`` and expenses audit; run before ``clear_catalog``."""
    async with conn.transaction():
        for table in _EXPENSES_TABLES:
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608  fixed table names above
        await conn.execute("DELETE FROM k_audit WHERE module = 'expenses'")


async def change_text(chat: CatalogChat, text_id: str, body: str) -> None:
    """Change a text of the chat's running bot, as the admin's save does."""
    kind = EXPENSES.kinds.get(text_id, MESSAGE)
    assert check_edit(body, EXPENSES.entries[text_id], kind) is None, "the admin could not save this"
    await chat.ready()
    intake = chat._intake
    assert intake is not None
    assert intake.front_door is not None
    intake.front_door.registry.texts.put(
        StoredText(text_id, body, "admin", datetime(2026, 12, 7, tzinfo=UTC))
    )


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


async def set_missing_route(conn: AsyncConnection[Any], route: str | None) -> None:
    """Choose how "Gastos pendientes" goes out (R-Q3); None returns to the default."""
    key = "notices.expenses_missing"
    if route is None:
        await delete_setting(conn, key)
        return
    await save_setting(conn, StoredSetting(key, route, "owner", datetime.now(UTC)))
