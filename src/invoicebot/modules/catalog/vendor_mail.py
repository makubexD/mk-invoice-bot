"""The one address a Gastos vendor's mailed invoices come from (E-D888)."""

from __future__ import annotations

from collections.abc import Set as AbstractSet
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel.mail_address import is_mail_address
from invoicebot.modules.catalog import parties
from invoicebot.modules.catalog.rights import require


async def set_email(
    conn: AsyncConnection[Any],
    areas: AbstractSet[str],
    party_id: int,
    email: str | None,
    *,
    actor: str,
    now: datetime,
) -> None:
    """Set the vendor's one address in lower case, or clear it with ``None``.

    The address goes in ``emails``, never ``quote_email``: it is not where quotes are sent. Mail from it
    registers the vendor's invoices by itself (R-I22), so only the admin may set it.

    Raises:
        CatalogDenied: the areas are not the admin's.
        ValueError: ``email`` is not one address, ``party_id`` is not a visible vendor, or it has no RUC.
    """
    require(areas, "edit_vendor_email")
    if email is not None and not is_mail_address(email):
        raise ValueError("not an email address")
    vendor = await parties.get_party(conn, party_id)
    if vendor is None or vendor.kind != "vendor" or vendor.hidden_at is not None:
        raise ValueError(f"party {party_id} is not a vendor")
    if email is not None and not vendor.ruc:
        raise ValueError(f"vendor {party_id} has no RUC")
    emails = () if email is None else (email.lower(),)
    await parties.update_party(conn, party_id, {"emails": emails}, actor=actor, now=now)
