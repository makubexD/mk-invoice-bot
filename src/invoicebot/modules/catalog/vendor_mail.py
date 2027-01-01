"""The addresses a Gastos vendor's mailed invoices come from (E-D888, E-D890)."""

from __future__ import annotations

from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from psycopg import AsyncConnection

from invoicebot.kernel import store
from invoicebot.kernel.mail_address import is_mail_address
from invoicebot.modules.catalog import parties
from invoicebot.modules.catalog.rights import require

#: The most addresses one vendor lists; each registers invoices by itself (R-I22), so the list stays short.
#: Nine, not ten: the pick screen has a button each plus "Volver", and WhatsApp lists hold ten rows.
MAX_ADDRESSES: Final = 9


#: What :func:`list_for_receipt` did: it listed the address, it was listed already, or it was refused.
LISTED: Final = "listed"
ALREADY: Final = "already"
FULL: Final = "full"
ON_ANOTHER: Final = "on_another"
HAS_RUC: Final = "has_ruc"

_MODULE: Final = "catalog"


class TooManyAddresses(ValueError):
    """The vendor already lists ``MAX_ADDRESSES`` addresses."""


_INSERT_LISTED = (
    "INSERT INTO catalog_vendor_mail_listed (party_id, address, listed_at, listed_by, via)"
    " VALUES (%s, %s, %s, %s, %s) ON CONFLICT (party_id, address) "
)
_KEEP = "DO NOTHING"
_REPLACE = "DO UPDATE SET listed_at = EXCLUDED.listed_at, listed_by = EXCLUDED.listed_by, via = EXCLUDED.via"


async def _record_listed(  # noqa: PLR0913  # the row's own columns and whether it is new
    conn: AsyncConnection[Any],
    party_id: int,
    address: str,
    *,
    actor: str,
    now: datetime,
    via: str,
    fresh: bool = False,
) -> None:
    """Keep when the address was listed; an address with no row is never automatic.

    An address already listed keeps its first moment, unless ``fresh``: the address was just put on the
    list, so any moment left from an earlier listing is replaced by now.
    """
    conflict = _REPLACE if fresh else _KEEP
    await conn.execute(_INSERT_LISTED + conflict, (party_id, address, now, actor, via))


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
    cur = await conn.execute(
        "SELECT emails, kind, hidden_at, ruc FROM catalog_parties WHERE id = %s FOR UPDATE", (party_id,)
    )
    row = await cur.fetchone()
    if row is None or row[1] != "vendor" or row[2] is not None:
        raise ValueError(f"party {party_id} is not a vendor")
    if not row[3]:
        raise ValueError(f"vendor {party_id} has no RUC")
    emails, new = tuple(row[0]), email.lower()
    if new in {address.lower() for address in emails}:
        return False
    if len(emails) >= MAX_ADDRESSES:
        raise TooManyAddresses(f"vendor {party_id} lists {MAX_ADDRESSES} addresses")
    await parties.update_party(conn, party_id, {"emails": (*emails, new)}, actor=actor, now=now)
    await _record_listed(conn, party_id, new, actor=actor, now=now, via="admin", fresh=True)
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
    try:
        await _listed_vendor(conn, party_id, needs_ruc=False)
    except ValueError:  # hidden or no vendor: the listing still goes, so nothing picks the address up again
        await conn.execute(
            "DELETE FROM catalog_vendor_mail_listed WHERE party_id = %s AND address = %s",
            (party_id, email.lower()),
        )
        raise
    removed = await parties.remove_email(conn, party_id, email, actor=actor, now=now)
    if removed:
        await conn.execute(
            "DELETE FROM catalog_vendor_mail_listed WHERE party_id = %s AND address = %s",
            (party_id, email.lower()),
        )
    return removed


async def _on_another_vendor(conn: AsyncConnection[Any], party_id: int, address: str) -> bool:
    cur = await conn.execute(
        "SELECT 1 FROM catalog_parties WHERE kind = 'vendor' AND hidden_at IS NULL AND id <> %s"
        " AND %s IN (SELECT lower(a) FROM unnest(emails) AS a) LIMIT 1",
        (party_id, address),
    )
    return await cur.fetchone() is not None


async def listing_fits(conn: AsyncConnection[Any], party_id: int | None, email: str) -> bool:
    """Whether :func:`list_for_receipt` would list ``email`` for this vendor, or for a vendor not yet made.

    No when the address is on another visible vendor, when the vendor lists the most already, or when it is
    hidden, no vendor or has a RUC. Nothing is written.
    """
    address = email.lower()
    if party_id is None:
        return not await _on_another_vendor(conn, 0, address)
    cur = await conn.execute(
        "SELECT emails, kind, hidden_at, ruc FROM catalog_parties WHERE id = %s", (party_id,)
    )
    row = await cur.fetchone()
    if (
        row is None
        or row[1] != "vendor"
        or row[2] is not None
        or row[3] is not None  # a vendor with a RUC is never registered by itself (R-G81)
        or await _on_another_vendor(conn, party_id, address)
    ):
        return False
    listed = {each.lower() for each in row[0]}
    return address in listed or len(listed) < MAX_ADDRESSES


async def list_for_receipt(  # noqa: PLR0913  # one act, each value is needed by its audit line
    conn: AsyncConnection[Any],
    areas: AbstractSet[str],
    party_id: int,
    email: str,
    *,
    actor: str,
    now: datetime,
    via: str,
    detail: dict[str, Any],
) -> str:
    """List the address a receipt from abroad came from on its seller; say what happened (E-D894).

    The admin's own "Sí" on that receipt is the act, so a vendor with no RUC may list here; the invoice scan
    (R-I22) reads only vendors with a RUC and is not affected. A refusal is not raised, so the caller's
    expense still saves: ``FULL`` (the cap of :data:`MAX_ADDRESSES`), ``ON_ANOTHER`` (the address is on
    another visible vendor) and ``HAS_RUC`` (a vendor with a RUC is never registered by itself: a name
    printed in a paper must not widen the list the invoice scan trusts)
    are returned and audited as ``vendor_mail_not_listed``.
    Every result writes one audit line whose detail is ``detail`` and the way (``via``), never the address.

    Raises:
        CatalogDenied: the areas are not the admin's.
        ValueError: ``email`` is not one address, ``party_id`` is no visible vendor, or ``via`` is unknown.
    """
    require(areas, "edit_vendor_email")
    if via not in ("abroad_mail", "pickup"):
        raise ValueError(f"unknown way to list an address: {via!r}")
    if not is_mail_address(email):
        raise ValueError("not an email address")
    address = email.lower()
    cur = await conn.execute(
        "SELECT emails, kind, hidden_at, ruc FROM catalog_parties WHERE id = %s FOR UPDATE", (party_id,)
    )
    row = await cur.fetchone()
    if row is None or row[1] != "vendor" or row[2] is not None:
        raise ValueError(f"party {party_id} is not a vendor")
    emails = tuple(row[0])
    if row[3]:
        result = HAS_RUC
    elif await _on_another_vendor(conn, party_id, address):
        result = ON_ANOTHER
    elif address in {listed.lower() for listed in emails}:
        result = ALREADY
        await _record_listed(conn, party_id, address, actor=actor, now=now, via=via)
    elif len(emails) >= MAX_ADDRESSES:
        result = FULL
    else:
        await parties.update_party(conn, party_id, {"emails": (*emails, address)}, actor=actor, now=now)
        await _record_listed(conn, party_id, address, actor=actor, now=now, via=via, fresh=True)
        result = LISTED
    action = "vendor_mail_listed" if result in (LISTED, ALREADY) else "vendor_mail_not_listed"
    audit = store.AuditEntry(
        actor, _MODULE, action, f"vendor:{party_id}", {**detail, "via": via, "result": result}
    )
    await store.audit(conn, now, audit)
    return result


@dataclass(frozen=True)
class Holder:
    """A visible vendor that lists an address among its own (E-D894)."""

    party_id: int
    short_name: str
    legal_name: str | None
    has_ruc: bool
    #: When the address was listed, or None for an address no act of R-G81 or the admin control recorded.
    listed_at: datetime | None


async def holders_of(conn: AsyncConnection[Any], areas: AbstractSet[str], address: str) -> list[Holder]:
    """Return every visible vendor that lists ``address``, with the moment it was listed (E-D894).

    A vendor with a RUC counts too, so an address two vendors list is seen as such.

    Raises:
        CatalogDenied: the areas are not the admin's.
    """
    require(areas, "edit_vendor_email")
    cur = await conn.execute(
        "SELECT p.id, p.short_name, p.legal_name, p.ruc IS NOT NULL, l.listed_at FROM catalog_parties p"
        " LEFT JOIN catalog_vendor_mail_listed l ON l.party_id = p.id AND l.address = %(address)s"
        " WHERE p.kind = 'vendor' AND p.hidden_at IS NULL"
        " AND %(address)s IN (SELECT lower(a) FROM unnest(p.emails) AS a) ORDER BY p.id",
        {"address": address.lower()},
    )
    return [Holder(int(r[0]), str(r[1]), r[2], bool(r[3]), r[4]) for r in await cur.fetchall()]
