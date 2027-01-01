"""List the address a receipt from abroad came from on its seller (R-G81, E-D894).

The admin's "Sí" on a mail's receipt is the act of listing; this module carries it out through the catalog.
A refusal never reaches the caller as an error: the expense that came with the address is already saved.
"""

from __future__ import annotations

from collections.abc import Set as AbstractSet
from datetime import datetime
from typing import Any, Final

from psycopg import AsyncConnection

from invoicebot.modules.catalog import api as catalog
from invoicebot.modules.expenses.audit import audit_change
from invoicebot.modules.expenses.records import Expense

#: The catalog refused the address for a reason that is not a full list or another vendor's address.
REFUSED: Final = "refused"

#: The results that leave the address on the seller's list.
LISTED_OK: Final = frozenset({catalog.ADDRESS_LISTED, catalog.ADDRESS_ALREADY})

#: How the address came to be listed: the first "Sí" of R-G80, or the pass over mails linked earlier.
VIA_FIRST_YES: Final = "abroad_mail"
VIA_PICKUP: Final = "pickup"


async def list_address(  # noqa: PLR0913  # one act, each value is needed by its audit line
    conn: AsyncConnection[Any],
    areas: AbstractSet[str],
    expense: Expense,
    sender: str,
    *,
    entry_id: int,
    actor: str,
    now: datetime,
    via: str,
) -> str:
    """List ``sender`` on the seller of ``expense``; say what came of it (``catalog.ADDRESS_*``, ``REFUSED``).

    The listing runs in its own savepoint, so a failure of it leaves the caller's transaction as it was.
    An audit line says what happened, the address never (E-D890).
    """
    detail = {"mail": entry_id, "expense": expense.number}
    try:
        async with conn.transaction():
            return await catalog.list_receipt_address(
                conn, areas, expense.party_id, sender, actor=actor, now=now, via=via, detail=detail
            )
    except (catalog.CatalogDenied, ValueError):
        await audit_change(
            conn, now, actor, "abroad_address_not_listed", expense.number, {**detail, "via": via}
        )
        return REFUSED
