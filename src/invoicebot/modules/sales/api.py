"""What ``purchases`` asks of sales; ``modules`` hands it over, purchases never imports sales (E-D354)."""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

from invoicebot.modules.sales import records

__all__ = ["is_cancelled"]


async def is_cancelled(conn: AsyncConnection[Any], number: str) -> bool:
    """Whether the sale ``number`` is cancelled, keeping that true until the transaction ends.

    A cancellation under way is waited for; one that starts later waits for the caller.
    """
    return await records.hold_state(conn, number) == "cancelled"
