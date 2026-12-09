"""The Ventas lines of the daily summary and their rows under "Ver pendientes" (R-Q5, E-D316)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel.notices import SUMMARY, route_of
from invoicebot.kernel.registry import PendingItem, SummaryLine, SummaryScope
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.sales import drafts, ids, payments, records
from invoicebot.modules.sales.screens import button

_LAPSED_NOTICE = "lapsed"
#: A list inside a text names this many, then VE-537, its names cut to this (§5).
_NAMED = 9
_NAME_MAX = 20

_MINE = "(%(creators)s::text[] IS NULL OR q.created_by = ANY(%(creators)s::text[]))"
_DRAFTS_SQL = f"""
    SELECT q.id, q.number, q.created_by FROM sales_quotes q
    WHERE q.state = 'draft' AND {_MINE} ORDER BY q.id
"""  # noqa: S608  # nosec B608  # fixed text
_LAPSED_TODAY_SQL = f"""
    SELECT q.id, q.number FROM sales_quotes q
    WHERE q.state = 'lapsed' AND {_MINE}
      AND (q.lapsed_at AT TIME ZONE %(zone)s)::date = (now() AT TIME ZONE %(zone)s)::date
    ORDER BY q.id
"""  # noqa: S608  # nosec B608  # fixed text
# What was sent, accepted and paid on the owner's yesterday.
_YESTERDAY_SQL = f"""
    WITH day AS (SELECT (now() AT TIME ZONE %(zone)s)::date - 1 AS yesterday)
    SELECT
      (SELECT count(DISTINCT q.id) FROM day, sales_versions v JOIN sales_quotes q ON q.id = v.quote_id
       WHERE (v.sent_at AT TIME ZONE %(zone)s)::date = day.yesterday AND {_MINE}),
      (SELECT count(*) FROM day, sales_quotes q
       WHERE (q.accepted_at AT TIME ZONE %(zone)s)::date = day.yesterday AND {_MINE}),
      (SELECT count(DISTINCT r.id) FROM day, sales_receipts r
       JOIN sales_shares s ON s.receipt_id = r.id JOIN sales_quotes q ON q.id = s.quote_id
       WHERE (r.created_at AT TIME ZONE %(zone)s)::date = day.yesterday AND {_MINE})
"""  # noqa: S608  # nosec B608  # fixed text


def _creators(scope: SummaryScope) -> frozenset[str] | None:
    """Whose quotations the summary covers: only the person's own, not covered ones (R-Q5)."""
    return None if scope.everyone else frozenset({scope.person})


def _params(scope: SummaryScope) -> dict[str, object]:
    creators = _creators(scope)
    return {"creators": None if creators is None else sorted(creators), "zone": scope.timezone}


def _joined(items: Sequence[str], texts: Mapping[str, str], total: int | None = None) -> str:
    """The first entries of ``total`` (default: all of ``items``), then how many are left (VE-537)."""
    text = ", ".join(items[:_NAMED])
    rest = (len(items) if total is None else total) - _NAMED
    return f"{text} {texts['VE-537'].format(n=rest)}" if rest > 0 else text


async def _rows(conn: AsyncConnection[Any], sql: str, scope: SummaryScope) -> list[tuple[Any, ...]]:
    return await (await conn.execute(sql, _params(scope))).fetchall()


async def _lapsed(conn: AsyncConnection[Any], scope: SummaryScope) -> list[tuple[Any, ...]]:
    """The quotations that lapsed today; none when the ``lapsed`` route is ``off`` (R-Q3)."""
    if route_of(scope.settings, _LAPSED_NOTICE) != SUMMARY:
        return []
    return await _rows(conn, _LAPSED_TODAY_SQL, scope)


async def _draft_line(conn: AsyncConnection[Any], scope: SummaryScope) -> SummaryLine | None:
    """VE-401 / VE-402 naming who has them for the admin, VE-407 / VE-408 for anyone else."""
    found = await _rows(conn, _DRAFTS_SQL, scope)
    if not found:
        return None
    people: dict[str, None] = {}
    if scope.everyone:
        names = await records.people_names(conn)
        people = dict.fromkeys(names[by][:_NAME_MAX] for _, _, by in found if by in names)
    one = len(found) == 1
    if not people:
        return SummaryLine("VE-407") if one else SummaryLine("VE-408", {"n": len(found)})
    values: dict[str, object] = {"people": _joined(list(people), scope.texts)}
    return SummaryLine("VE-401", values) if one else SummaryLine("VE-402", values | {"n": len(found)})


async def _owed_line(conn: AsyncConnection[Any], scope: SummaryScope) -> SummaryLine | None:
    """VE-405 with a VE-519 entry per owed quotation, oldest first."""
    creators = _creators(scope)
    shown = await records.list_owed(conn, creators, 0, _NAMED)
    if not shown:
        return None
    entries = []
    for quote in shown:
        customer = await catalog_api.get_customer(conn, frozenset({ids.AREA}), quote.customer_id)
        entries.append(
            scope.texts["VE-519"].format(
                owed=drafts.money(quote.currency, await payments.owed(conn, quote)),
                customer="" if customer is None else customer.short_name[:_NAME_MAX],
                number=quote.number,
            )
        )
    total = await records.count_owed(conn, creators)
    return SummaryLine("VE-405", {"items": _joined(entries, scope.texts, total)})


class SalesSummary:
    """The drafts, what lapsed today, what is owed and yesterday's work."""

    async def lines(self, conn: AsyncConnection[Any], scope: SummaryScope) -> Sequence[SummaryLine]:
        """Return VE-401 to VE-408, each only when it has something to say."""
        said = [await _draft_line(conn, scope)]
        if numbers := [number for _, number in await _lapsed(conn, scope)]:
            text_id = "VE-403" if len(numbers) == 1 else "VE-404"
            said.append(SummaryLine(text_id, {"numbers": _joined(numbers, scope.texts)}))
        said.append(await _owed_line(conn, scope))
        sent, accepted, paid = (await _rows(conn, _YESTERDAY_SQL, scope))[0]
        if sent or accepted or paid:
            said.append(SummaryLine("VE-406", {"sent": sent, "accepted": accepted, "paid": paid}))
        return [line for line in said if line is not None]

    async def pending(self, conn: AsyncConnection[Any], scope: SummaryScope) -> Sequence[PendingItem]:
        """Return a row per draft and lapsed quotation, opening its card, and per owed one."""
        rows = {quote_id: ("open", number) for quote_id, number, _ in await _rows(conn, _DRAFTS_SQL, scope)}
        rows |= {quote_id: ("open", number) for quote_id, number in await _lapsed(conn, scope)}
        for quote in await records.list_owed(conn, _creators(scope), 0, _NAMED):
            rows.setdefault(quote.id, ("owing", quote.number))
        return [
            PendingItem(number, button(screen, number, quote_id).id)
            for quote_id, (screen, number) in rows.items()
        ]
