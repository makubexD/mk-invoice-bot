"""Who sees and changes which purchases (R-Q77): one predicate for every screen and button."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel import store
from invoicebot.modules.purchases import ids


async def creators(
    conn: AsyncConnection[Any], person: str, areas: frozenset[str], now: datetime
) -> frozenset[str] | None:
    """Whose requests ``person`` may see and change; None means everyone's (the admin).

    A ``compras`` holder's own, and those of a person they cover for ``compras`` (R-K20);
    without the area, nobody's.
    """
    if "admin" in areas:
        return None
    if ids.AREA not in areas:
        return frozenset()
    covered = (c.covered for c in await store.covers_of(conn, person, now) if ids.AREA in c.areas)
    return frozenset((person, *covered))


def allowed(visible: frozenset[str] | None, created_by: str) -> bool:
    """Whether a request of ``created_by`` is among ``visible`` (:func:`creators`)."""
    return visible is None or created_by in visible


def may_pay(visible: frozenset[str] | None, areas: frozenset[str], created_by: str) -> bool:
    """Whether paying, refunds and credit notes are open: they also need ``gastos`` (R-Q77)."""
    return "gastos" in areas and allowed(visible, created_by)
