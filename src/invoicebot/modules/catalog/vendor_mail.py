"""The addresses a Gastos vendor's mailed invoices come from (E-D888, E-D890)."""

from __future__ import annotations

from collections.abc import Set as AbstractSet
from datetime import datetime
from typing import Any, Final

from psycopg import AsyncConnection

from invoicebot.kernel.mail_address import is_mail_address
from invoicebot.modules.catalog import parties
from invoicebot.modules.catalog.rights import require

#: The most addresses one vendor lists; each registers invoices by itself (R-I22), so the list stays short.
MAX_ADDRESSES: Final = 10


class TooManyAddresses(ValueError):
    """The vendor already lists ``MAX_ADDRESSES`` addresses."""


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


async def _listed_vendor(conn: AsyncConnection[Any], party_id: int, *, needs_ruc: bool) -> parties.Party:
    vendor = await parties.get_party(conn, party_id)
    if vendor is None or vendor.kind != "vendor" or vendor.hidden_at is not None:
        raise ValueError(f"party {party_id} is not a vendor")
    if needs_ruc and not vendor.ruc:
        raise ValueError(f"vendor {party_id} has no RUC")
    return vendor


async def add_email(
    conn: AsyncConnection[Any],
    areas: AbstractSet[str],
    party_id: int,
    email: str,
    *,
    actor: str,
    now: datetime,
) -> bool:
    """Add one address to the vendor's list in lower case; say whether it was new (E-D890).

    The vendor row stays locked until the caller commits, so two people adding at once lose neither address.

    Raises:
        CatalogDenied: the areas are not the admin's.
        TooManyAddresses: the vendor already lists ``MAX_ADDRESSES``.
        ValueError: ``email`` is not one address, ``party_id`` is not a visible vendor, or it has no RUC.
    """
    require(areas, "edit_vendor_email")
    if not is_mail_address(email):
        raise ValueError("not an email address")
    await _listed_vendor(conn, party_id, needs_ruc=True)
    cur = await conn.execute("SELECT emails FROM catalog_parties WHERE id = %s FOR UPDATE", (party_id,))
    row = await cur.fetchone()
    if row is None:
        raise ValueError(f"party {party_id} is not a vendor")
    emails, new = tuple(row[0]), email.lower()
    if new in {address.lower() for address in emails}:
        return False
    if len(emails) >= MAX_ADDRESSES:
        raise TooManyAddresses(f"vendor {party_id} lists {MAX_ADDRESSES} addresses")
    await parties.update_party(conn, party_id, {"emails": (*emails, new)}, actor=actor, now=now)
    return True


async def remove_email(
    conn: AsyncConnection[Any],
    areas: AbstractSet[str],
    party_id: int,
    email: str,
    *,
    actor: str,
    now: datetime,
) -> bool:
    """Take one address off the vendor's list and say whether it was there (E-D890).

    Raises:
        CatalogDenied: the areas are not the admin's.
        ValueError: ``party_id`` is not a visible vendor.
    """
    require(areas, "edit_vendor_email")
    await _listed_vendor(conn, party_id, needs_ruc=False)
    return await parties.remove_email(conn, party_id, email, actor=actor, now=now)
