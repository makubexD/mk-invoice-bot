"""The tax module's line in the daily summary: months with an amount and no payment (R-TX9)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel.registry import PendingItem, SummaryLine, SummaryScope
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.tax import records, screens

_LINE_TEXT = "IM-040"


async def _due_months(conn: AsyncConnection[Any]) -> list[records.Month]:
    """Months with a guide amount and no present linked book row, oldest first (R-TX9, E-D771)."""
    cur = await conn.execute(
        "SELECT year, month FROM tax_months WHERE amount IS NOT NULL ORDER BY year, month"
    )
    months = [await records.get_month(conn, int(year), int(month)) for year, month in await cur.fetchall()]
    row_ids = {row for one in months for row in one.row_ids}
    if not row_ids:
        return months
    present = {move.id for move in await expenses_api.present_moves(conn, row_ids)}
    return [one for one in months if not any(row in present for row in one.row_ids)]


def _title(one: records.Month) -> str:
    return f"{screens.month_label(one.month)} {one.year}"


class TaxSummary:
    """Unpaid tax months with a guide amount, for the admin (R-TX9)."""

    async def lines(self, conn: AsyncConnection[Any], _scope: SummaryScope) -> Sequence[SummaryLine]:
        """Return IM-040 per unpaid month with an amount, oldest first."""
        said: list[SummaryLine] = []
        for one in await _due_months(conn):
            if one.amount is None:
                continue
            said.append(
                SummaryLine(
                    _LINE_TEXT,
                    {"month": bank_api.month_name(one.month), "amount": screens.amount_text(one.amount)},
                )
            )
        return said

    async def pending(self, conn: AsyncConnection[Any], _scope: SummaryScope) -> Sequence[PendingItem]:
        """Return one row per such month, opening its card."""
        return [
            PendingItem(
                _title(one),
                screens.button("month", _title(one), screens.month_key(one.year, one.month)).id,
            )
            for one in await _due_months(conn)
        ]
