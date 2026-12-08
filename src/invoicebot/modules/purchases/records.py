"""The ``purchases_`` rows (mvp2b spec §4). Every function takes the caller's connection and never commits."""

from __future__ import annotations

from collections.abc import Set as AbstractSet
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel import store

_COUNT_SQL = """
    SELECT count(*), count(*) FILTER (WHERE state = 'accepted') FROM purchases_requests
    WHERE %(creators)s::text[] IS NULL OR created_by = ANY(%(creators)s::text[])
"""


async def counts(conn: AsyncConnection[Any], creators: AbstractSet[str] | None) -> tuple[int, int]:
    """How many requests of ``creators`` (None: everyone) there are, and how many are to pay."""
    params = {"creators": None if creators is None else sorted(creators)}
    row = await (await conn.execute(_COUNT_SQL, params)).fetchone()
    return (0, 0) if row is None else (int(row[0]), int(row[1]))


async def people_names(conn: AsyncConnection[Any]) -> dict[str, str]:
    """The name of each active person, by profile id."""
    return {person.profile_id: person.display_name for person in await store.list_people(conn)}
