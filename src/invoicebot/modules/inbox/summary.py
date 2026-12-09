"""The inbox's line in the daily summary: the last day's mails still on the list (R-I13)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel.registry import PendingItem, SummaryLine, SummaryScope
from invoicebot.modules.inbox import ids, records, texts_es


class InboxSummary:
    """Only the admin area reaches it, so it counts every mail whoever asks."""

    async def lines(self, conn: AsyncConnection[Any], _scope: SummaryScope) -> Sequence[SummaryLine]:
        """One sentence with the count, or none."""
        count = await records.new_count(conn)
        return [SummaryLine("BZ-001", {"count": count})] if count else []

    async def pending(self, conn: AsyncConnection[Any], scope: SummaryScope) -> Sequence[PendingItem]:
        """One row that opens the list."""
        if not await records.new_count(conn):
            return []
        return [PendingItem(scope.texts[texts_es.SEE], f"{ids.PREFIX}list_0")]
