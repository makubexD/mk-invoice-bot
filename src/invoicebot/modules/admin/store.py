"""Small SQL on partner-owned tables for the admin's colaborador grants (R-PD1).

Every function takes the caller's connection and never commits.

shortcut: ``partner_companies`` and ``k_people.partner_company_id`` are partner-owned (R-PD13);
admin reads and writes them with these small SQL functions instead of importing
``invoicebot.modules.partner`` (layering). Move them behind a port when a second reader appears.
"""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

Conn = AsyncConnection[Any]

ACTIVE_COMPANIES_SQL = "SELECT id, name FROM partner_companies WHERE active ORDER BY name, id"
ACTIVE_COMPANY_SQL = "SELECT 1 FROM partner_companies WHERE id = %s AND active"
SET_PERSON_COMPANY_SQL = "UPDATE k_people SET partner_company_id = %s WHERE profile_id = %s"


async def active_companies(conn: Conn) -> list[tuple[int, str]]:
    """Return ``(id, name)`` of each active partner company, by name. Does not commit."""
    cur = await conn.execute(ACTIVE_COMPANIES_SQL)
    return [(int(row[0]), str(row[1])) for row in await cur.fetchall()]


async def is_active_company(conn: Conn, company_id: int) -> bool:
    """Whether ``company_id`` is an active partner company (R-PD12). Does not commit."""
    cur = await conn.execute(ACTIVE_COMPANY_SQL, (company_id,))
    return await cur.fetchone() is not None


async def set_person_company(conn: Conn, profile_id: str, company_id: int | None) -> None:
    """Give a person a partner company, or take it away with ``None`` (R-PD1). Does not commit."""
    await conn.execute(SET_PERSON_COMPANY_SQL, (company_id, profile_id))
