"""Who sees and changes which quotations (R-Q49): one predicate for every screen and button."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel import store
from invoicebot.modules.sales import ids


async def creators(
    conn: AsyncConnection[Any], person: str, areas: frozenset[str], now: datetime
) -> frozenset[str] | None:
    """Whose quotations ``person`` may see and change; None means everyone's (the admin).

    A person's own, and those of a person they cover for ``ventas`` (R-K20).
    """
    if "admin" in areas:
        return None
    covered = (c.covered for c in await store.covers_of(conn, person, now) if ids.AREA in c.areas)
    return frozenset((person, *covered))


def allowed(visible: frozenset[str] | None, created_by: str) -> bool:
    """Whether a quotation of ``created_by`` is among ``visible`` (:func:`creators`)."""
    return visible is None or created_by in visible
