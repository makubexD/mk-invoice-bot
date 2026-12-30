"""Per-table retention: null raw message payloads and delete expired rows (S15.1, R-9.12).

``invoices`` are never touched. The caller owns the transaction and logs the
returned counts once; this module never commits and never logs.
"""

from typing import Any

from psycopg import AsyncConnection

from invoicebot.config.models import RetentionDays
from invoicebot.states import TERMINAL

_NULL_MESSAGE_PAYLOADS = """
    UPDATE messages
    SET payload_json = NULL
    WHERE received_at < now() - make_interval(days => %s)
      AND payload_json IS NOT NULL
"""
#: Pending and held rows are still waiting to be sent, so they outlive their window.
_DELETE_OUTBOX = """
    DELETE FROM outbox
    WHERE created_at < now() - make_interval(days => %s)
      AND state <> 'pending'
      AND NOT EXISTS (
          SELECT 1 FROM k_held_messages h WHERE h.outbox_id = outbox.id AND h.released_at IS NULL
      )
"""
#: A held entry is over once released, or once its message was forgotten or reset away.
_DELETE_HELD = """
    DELETE FROM k_held_messages AS h
    WHERE h.released_at < now() - make_interval(days => %s)
       OR NOT EXISTS (SELECT 1 FROM outbox WHERE outbox.id = h.outbox_id)
"""
_DELETE_EVENTS = "DELETE FROM events WHERE created_at < now() - make_interval(days => %s)"
_DELETE_JOBS = "DELETE FROM jobs WHERE created_at < now() - make_interval(days => %s)"
#: What admins and the owner changed is kept a year (R-A40); other modules' audit rows are business records.
_DELETE_ADMIN_LOG = "DELETE FROM k_audit WHERE module = 'admin' AND at < now() - interval '12 months'"
_DELETE_STALE_JOBS = """
    DELETE FROM jobs USING invoices
    WHERE jobs.invoice_id = invoices.id
      AND invoices.state = ANY(%s)
      AND NOT EXISTS (
          SELECT 1 FROM portal_probes p
          WHERE p.invoice_id = jobs.invoice_id AND p.state = 'queued' AND jobs.step = 'portal_probe'
      )
      AND (jobs.lease_until IS NULL OR jobs.lease_until < now())
"""


async def _execute(conn: AsyncConnection[Any], statement: str, days: int) -> int:
    """Run one retention statement for a window of ``days`` and return its row count."""
    cur = await conn.execute(statement, (days,))
    return cur.rowcount


async def prune(conn: AsyncConnection[Any], days: RetentionDays) -> dict[str, int]:
    """Apply R-9.12's retention windows on the caller's connection.

    Returns the number of rows changed or deleted per table, keyed ``messages``,
    ``outbox``, ``events`` and ``jobs``. ``messages`` rows are kept with their
    payload nulled; pending outbox rows are kept whatever their age. Does not
    commit.
    """
    counts = {
        "messages": await _execute(conn, _NULL_MESSAGE_PAYLOADS, days.messages_payload),
        "outbox": await _execute(conn, _DELETE_OUTBOX, days.outbox),
        "events": await _execute(conn, _DELETE_EVENTS, days.events),
        "jobs": await _execute(conn, _DELETE_JOBS, days.jobs),
    }
    await _execute(conn, _DELETE_HELD, days.outbox)
    await conn.execute(_DELETE_ADMIN_LOG)
    return counts


async def delete_stale_jobs(conn: AsyncConnection[Any]) -> int:
    """Delete the jobs of terminal invoices that no worker holds (R-9.7, S12.4).

    A job is stale once its invoice can no longer move (``TERMINAL``) and its
    lease has expired or was never taken. Returns the number of rows deleted;
    does not commit.
    """
    cur = await conn.execute(_DELETE_STALE_JOBS, (list(TERMINAL),))
    return cur.rowcount
