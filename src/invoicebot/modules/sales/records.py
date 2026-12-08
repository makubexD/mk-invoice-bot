"""The ``sales_`` rows: functions that take the caller's connection and never commit (R-Q20)."""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel import store

# R-Q45: owed is unpaid, and either accepted or, unless cancelled, with money already received.
_COUNT_OWED_SQL = """
    SELECT count(*) FROM sales_quotes q
    WHERE q.pay_state IN ('pending', 'partial')
      AND (q.state = 'accepted'
           OR (q.state <> 'cancelled'
               AND EXISTS (SELECT 1 FROM sales_shares s WHERE s.quote_id = q.id)))
      AND (%(creators)s::text[] IS NULL OR q.created_by = ANY(%(creators)s::text[]))
"""


async def people_names(conn: AsyncConnection[Any]) -> dict[str, str]:
    """The name of each active person, by profile id."""
    return {person.profile_id: person.display_name for person in await store.list_people(conn)}


async def count_owed(conn: AsyncConnection[Any], creators: frozenset[str] | None) -> int:
    """How many quotations of ``creators`` (None: everyone) are owed (R-Q45)."""
    params = {"creators": None if creators is None else sorted(creators)}
    row = await (await conn.execute(_COUNT_OWED_SQL, params)).fetchone()
    return 0 if row is None else int(row[0])
