"""Resends of a filed invoice that wait for their account to sign in (BR-D01).

The invoice keeps its state (D95), so the waiting step lives in its flow data.
"""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

from invoicebot.store.flow_b import merge_flow_data
from invoicebot.store.invoices import pending_auth_key

#: The flow-data key holding the waiting resend's account and job step (BR-D01).
RESEND_AUTH_KEY = "resend_auth"


async def hold_resend_for_auth(
    conn: AsyncConnection[Any], invoice_id: int, step: str, provider: str, account: str
) -> None:
    """Remember that ``step`` waits for ``provider``'s ``account`` to sign in. Does not commit."""
    waiting = {"account": pending_auth_key(provider, account), "step": step}
    await merge_flow_data(conn, invoice_id, {RESEND_AUTH_KEY: waiting})


async def release_resends(conn: AsyncConnection[Any], provider: str, account: str) -> list[tuple[int, str]]:
    """Take the account's waiting resends and return each as ``(invoice_id, step)`` (BR-D01).

    The caller adds each job in the same transaction. Does not commit.
    """
    cur = await conn.execute(
        """
        WITH waiting AS (
            SELECT id, flow_data_json -> %(key)s ->> 'step' AS step
            FROM invoices
            WHERE flow_data_json -> %(key)s ->> 'account' = %(account)s
            FOR UPDATE
        )
        UPDATE invoices
        SET flow_data_json = invoices.flow_data_json - %(key)s::text
        FROM waiting
        WHERE invoices.id = waiting.id
        RETURNING invoices.id, waiting.step
        """,
        {"key": RESEND_AUTH_KEY, "account": pending_auth_key(provider, account)},
    )
    return [(int(row[0]), str(row[1])) for row in await cur.fetchall()]


async def drop_resend(conn: AsyncConnection[Any], invoice_id: int) -> None:
    """Forget the invoice's waiting resend: the sender settled the mail another way. Does not commit."""
    await conn.execute(
        "UPDATE invoices SET flow_data_json = flow_data_json - %s::text WHERE id = %s",
        (RESEND_AUTH_KEY, invoice_id),
    )
