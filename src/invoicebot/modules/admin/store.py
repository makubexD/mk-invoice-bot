"""Calls to the partner api for the admin's colaborador grants (R-PD1).

Every function takes the caller's connection and never commits; the caller owns the transaction.
"""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

from invoicebot.modules.partner import api as partner_api

Conn = AsyncConnection[Any]


async def active_companies(conn: Conn) -> list[tuple[int, str]]:
    """Return ``(id, name)`` of each active partner company, by name. Does not commit."""
    return [(one.id, one.name) for one in await partner_api.list_companies(conn) if one.active]


async def is_active_company(conn: Conn, company_id: int) -> bool:
    """Whether ``company_id`` is an active partner company (R-PD12). Does not commit."""
    return any(one.id == company_id and one.active for one in await partner_api.list_companies(conn))


async def lock_person(conn: Conn, profile_id: str) -> None:
    """Serialise grants and covers for one person. Does not commit."""
    await conn.execute("SELECT 1 FROM k_people WHERE profile_id = %s FOR UPDATE", (profile_id,))


async def set_person_company(conn: Conn, profile_id: str, company_id: int | None) -> None:
    """Give a person a partner company, or take it away with ``None`` (R-PD1). Does not commit."""
    await partner_api.set_person_company(conn, profile_id, company_id)
