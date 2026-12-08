"""The Compras lines of the daily summary and their rows under "Ver pendientes" (R-Q5, R-Q72)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel.amounts import money
from invoicebot.kernel.registry import PendingItem, SummaryLine, SummaryScope
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.purchases import ids, owing, records

#: A line names this many, then " y {n} más" (§5).
_NAMED = 9
#: Who reads a supplier's name for a line: the records are already limited to the scope's.
_READER = frozenset({"admin"})


def _creators(scope: SummaryScope) -> frozenset[str] | None:
    return None if scope.everyone else frozenset({scope.person})


def _joined(items: Sequence[str], named: int = _NAMED) -> str:
    rest = len(items) - named
    text = ", ".join(items[:named])
    return f"{text} y {rest} más" if rest > 0 else text


class PurchasesSummary:
    """What is owed, which invoices are missing, the drafts and yesterday's work (E-D300)."""

    async def lines(self, conn: AsyncConnection[Any], scope: SummaryScope) -> Sequence[SummaryLine]:
        """Return CP-402 to CP-405, each only when it has something to say."""
        entries = await owing.listing(conn, _creators(scope))
        lines = []
        owed = []
        for entry in entries:
            if entry.folder is not None:
                continue
            supplier = await catalog_api.get_supplier(conn, _READER, entry.order.supplier_id)
            owed.append(
                scope.texts["CP-516"].format(
                    owed=money(entry.owed, entry.order.currency),
                    supplier="" if supplier is None else supplier.short_name,
                    number=entry.order.number,
                )
            )
        if owed:
            lines.append(SummaryLine("CP-402", {"items": _joined(owed)}))
        if folders := [entry.folder for entry in entries if entry.folder is not None]:
            lines.append(SummaryLine("CP-403", {"folders": _joined(folders, 1)}))
        if drafts := await records.drafts(conn, _creators(scope)):
            names = await records.people_names(conn)
            people = dict.fromkeys(names.get(draft.created_by, draft.created_by) for draft in drafts)
            lines.append(SummaryLine("CP-404", {"n": len(drafts), "people": _joined(list(people))}))
        sent, paid = await records.yesterday(conn, _creators(scope), scope.timezone)
        if sent or paid:
            lines.append(SummaryLine("CP-405", {"sent": sent, "paid": paid}))
        return lines

    async def pending(self, conn: AsyncConnection[Any], scope: SummaryScope) -> Sequence[PendingItem]:
        """Return a row per owed or invoice-less request and per draft, opening its screen."""
        items = []
        for entry in await owing.listing(conn, _creators(scope)):
            screen = "card" if entry.folder is None else "missing"
            items.append(PendingItem(entry.order.number, f"{ids.PREFIX}{screen}_{entry.order.id}"))
        items += [
            PendingItem(draft.number, f"{ids.PREFIX}card_{draft.id}")
            for draft in await records.drafts(conn, _creators(scope))
        ]
        return items
