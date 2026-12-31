"""Bank lines a module holds while it asks about them, so no other question takes them (R-TX16, E-D876).

A hold names the line as the bank module does: account code, year, month and line number. Every function
takes the caller's connection and never commits.
"""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

Conn = AsyncConnection[Any]

#: An account code, year, month and line number: the key of one bank line.
type LineKey = tuple[str, int, int, int]


async def hold(conn: Conn, key: LineKey, holder: str) -> bool:
    """Hold the line for ``holder``; False while a hold under a day old has it."""
    cur = await conn.execute(
        "INSERT INTO k_line_holds (account_code, year, month, nn, holder) VALUES (%s, %s, %s, %s, %s) "
        "ON CONFLICT (account_code, year, month, nn) DO UPDATE SET holder = EXCLUDED.holder, held_at = now() "
        "WHERE k_line_holds.held_at <= now() - interval '1 day'",
        (*key, holder),
    )
    return cur.rowcount == 1


async def release(conn: Conn, key: LineKey, holder: str) -> None:
    """Let the line go when ``holder`` holds it; a line nobody or another holder holds is left alone."""
    await conn.execute(
        "DELETE FROM k_line_holds WHERE account_code = %s AND year = %s AND month = %s AND nn = %s "
        "AND holder = %s",
        (*key, holder),
    )


async def held_by(conn: Conn, holder: str) -> frozenset[LineKey]:
    """The lines ``holder`` holds now (a hold lapses after a day)."""
    cur = await conn.execute(
        "SELECT account_code, year, month, nn FROM k_line_holds "
        "WHERE holder = %s AND held_at > now() - interval '1 day'",
        (holder,),
    )
    return frozenset((str(row[0]), int(row[1]), int(row[2]), int(row[3])) for row in await cur.fetchall())


async def held(conn: Conn) -> frozenset[LineKey]:
    """Every line held now; a hold lapses after a day, so one left behind never blocks a line for good."""
    cur = await conn.execute(
        "SELECT account_code, year, month, nn FROM k_line_holds WHERE held_at > now() - interval '1 day'"
    )
    return frozenset((str(row[0]), int(row[1]), int(row[2]), int(row[3])) for row in await cur.fetchall())
