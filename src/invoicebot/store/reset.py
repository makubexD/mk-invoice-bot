"""Delete every invoice and what hangs off it, keeping definitions and learned data (D229)."""

from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection, errors, sql

from invoicebot.store.forget import DETACHED_TABLES, NULLED_TABLES, PURGED_TABLES

#: Tables that also hold rows with no invoice (system messages, alerts, the dedup rows of
#: commands such as ``/reiniciar BORRAR`` itself): only the invoice's rows go.
_ONLY_WITH_INVOICE = frozenset({"outbox", "events", "messages"})
#: Deleted after the invoice-owned tables; ``invoices`` first because it references payments and batches.
_AFTER_INVOICES = ("payment_proposals", "payments", "batches")
#: How long ``wipe`` waits for a table lock before giving up with :class:`ResetBusy`.
LOCK_TIMEOUT = "5s"

#: Every table ``wipe`` deletes from or updates, locked up front so no lock is taken mid-wipe.
_LOCKED_TABLES = ("invoices", *PURGED_TABLES, *NULLED_TABLES, *DETACHED_TABLES, *_AFTER_INVOICES)
_LOCK = sql.SQL("LOCK TABLE {} IN EXCLUSIVE MODE").format(
    sql.SQL(", ").join(sql.Identifier(table) for table in _LOCKED_TABLES)
)
_LEASED = "SELECT 1 FROM jobs WHERE lease_until > now() LIMIT 1"
_COUNT_INVOICES = "SELECT count(*) FROM invoices"
_FOLDERS = """
    SELECT DISTINCT flow_data_json ->> 'folder_path' AS folder
    FROM invoices
    WHERE flow_data_json ->> 'folder_path' IS NOT NULL AND flow_data_json ->> 'folder_path' <> ''
      -- An imported claim points at the owner's own pre-bot folder: its row goes, the folder stays.
      AND (flow_data_json ->> 'imported') IS DISTINCT FROM 'true'
    ORDER BY folder
"""
_DELETE_INVOICES = "DELETE FROM invoices"


class ResetBusy(Exception):
    """A job holds a lease or another transaction holds a table, so the data cannot be wiped now."""


@dataclass(frozen=True)
class ResetCounts:
    """What a reset removes: the invoice count and the distinct folder paths, sorted."""

    invoices: int
    folders: tuple[str, ...]


def _delete_table(table: str) -> sql.Composed:
    """Return the DELETE for one invoice-owned table (a module constant, never input)."""
    statement = sql.SQL("DELETE FROM {}").format(sql.Identifier(table))
    if table in _ONLY_WITH_INVOICE:
        return statement + sql.SQL(" WHERE invoice_id IS NOT NULL")
    return statement


async def count(conn: AsyncConnection[Any]) -> ResetCounts:
    """Read how many invoices and which folders a reset would remove."""
    cur = await conn.execute(_COUNT_INVOICES)
    [(invoices,)] = await cur.fetchall()
    cur = await conn.execute(_FOLDERS)
    folders = tuple(str(folder) for (folder,) in await cur.fetchall())
    return ResetCounts(invoices=int(invoices), folders=folders)


async def wipe(conn: AsyncConnection[Any]) -> ResetCounts:
    """Delete the invoice data in the caller's transaction and return what was there.

    Every table is locked first, waiting at most :data:`LOCK_TIMEOUT`. A lock or deadlock
    error aborts the caller's transaction, which then must roll back.

    Raises:
        ResetBusy: a job holds a lease, or a table stayed locked; nothing was deleted.
    """
    await conn.execute(sql.SQL("SET LOCAL lock_timeout = {}").format(sql.Literal(LOCK_TIMEOUT)))
    try:
        await conn.execute(_LOCK)
    except (errors.LockNotAvailable, errors.DeadlockDetected) as err:
        raise ResetBusy("a table is locked by another transaction") from err
    cur = await conn.execute(_LEASED)
    if await cur.fetchone() is not None:
        raise ResetBusy("a job holds a lease")
    counts = await count(conn)
    for table in PURGED_TABLES:
        await conn.execute(_delete_table(table))
    for table in (*NULLED_TABLES, *DETACHED_TABLES):
        await conn.execute(sql.SQL("UPDATE {} SET invoice_id = NULL").format(sql.Identifier(table)))
    await conn.execute(_DELETE_INVOICES)
    for table in _AFTER_INVOICES:
        await conn.execute(_delete_table(table))
    return counts
