"""The catalog's suppliers and customers, with their categories, contacts, branches and representatives.

Every function takes the caller's connection and never commits. Every write takes ``actor``
and ``now`` and writes its audit row in the same transaction (R-C19).
"""

import unicodedata
from collections.abc import Collection, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, Final

from psycopg import AsyncConnection, sql
from psycopg.errors import UniqueViolation
from psycopg.rows import class_row, dict_row
from psycopg.types.json import Jsonb

from invoicebot.modules.catalog.audit import audit_change, subject_of

# The only columns ``update_party`` may write (R-C8, R-C10).
_EDITABLE_FIELDS = frozenset(
    {
        "short_name",
        "legal_name",
        "country",
        "tax_id",
        "address",
        "currency",
        "terms",
        "quote_email",
        "bank",
        "emails",
        "sunat_estado",
        "sunat_condicion",
        "sunat_checked_at",
        "verification",
    }
)
ACCOUNT_SHOWN: Final = 4
_PRIVATE_FIELDS: Final = frozenset({"email", "phone", "quote_email", "emails"})
_NOT_RECORDED: Final = "(not recorded)"
_SUPPLIER_CURRENCY = "PEN"
_PAGE_SIZE = 9

_SELECT_PARTY = sql.SQL(
    "SELECT id, kind, short_name, legal_name, ruc, country, tax_id, address, currency, terms, "
    "quote_email, emails, bank, sunat_estado, sunat_condicion, sunat_checked_at, verification, "
    "created_by, created_at, hidden_at FROM catalog_parties "
)
_SELECT_CONTACT = sql.SQL("SELECT id, party_id, name, role, email, phone, hidden_at FROM catalog_contacts ")
_SELECT_BRANCH = sql.SQL(
    "SELECT id, party_id, name, address, anexo_code, services, hidden_at FROM catalog_branches "
)
_SELECT_CATEGORY = sql.SQL(
    "SELECT c.id, c.group_id, g.name AS group_name, c.name, g.purpose, c.hidden_at "
    "FROM catalog_categories c JOIN catalog_groups g ON g.id = c.group_id "
)
_CATEGORY_ORDER = sql.SQL("ORDER BY catalog_fold(g.name), catalog_fold(c.name), c.id")


@dataclass(frozen=True)
class Bank:
    """A party's bank account."""

    bank: str
    account: str
    currency: str


@dataclass(frozen=True)
class Party:
    """A supplier or a customer: one ``catalog_parties`` row."""

    id: int
    kind: str
    short_name: str
    legal_name: str | None
    ruc: str | None
    country: str | None
    tax_id: str | None
    address: str | None
    currency: str
    terms: str | None
    quote_email: str | None
    emails: tuple[str, ...]
    bank: Bank | None
    sunat_estado: str | None
    sunat_condicion: str | None
    sunat_checked_at: datetime | None
    verification: str | None
    created_by: str | None
    created_at: datetime
    hidden_at: datetime | None


@dataclass(frozen=True)
class Contact:
    """A person to reach at a party (R-C9)."""

    id: int
    party_id: int
    name: str
    role: str | None
    email: str | None
    phone: str | None
    hidden_at: datetime | None


@dataclass(frozen=True)
class Branch:
    """A party's site, with its SUNAT anexo code when it has one (R-C9)."""

    id: int
    party_id: int
    name: str
    address: str | None
    anexo_code: str | None
    services: tuple[str, ...]
    hidden_at: datetime | None


@dataclass(frozen=True)
class Group:
    """The first category level; ``purpose`` says where its categories are offered (R-C11)."""

    id: int
    name: str
    purpose: str
    hidden_at: datetime | None


@dataclass(frozen=True)
class Category:
    """The second category level, with its group's name and purpose (R-C11)."""

    id: int
    group_id: int
    group_name: str
    name: str
    purpose: str
    hidden_at: datetime | None


@dataclass(frozen=True)
class NewSupplier:
    """The facts of a supplier to add; ``checked_at`` is the time SUNAT answered (R-C8)."""

    ruc: str
    short_name: str
    legal_name: str | None
    estado: str | None
    condicion: str | None
    address: str | None
    verification: str
    checked_at: datetime | None
    category_ids: Sequence[int]


@dataclass(frozen=True)
class NewVendor:
    """The facts of a vendor to add; only the short name is required (E-D046)."""

    short_name: str
    ruc: str | None = None
    legal_name: str | None = None
    estado: str | None = None
    condicion: str | None = None
    address: str | None = None
    verification: str | None = None
    checked_at: datetime | None = None


@dataclass(frozen=True)
class NewCustomer:
    """The facts of a customer to add (R-C10)."""

    short_name: str
    country: str | None
    tax_id: str | None
    address: str | None
    currency: str


@dataclass(frozen=True)
class NewContact:
    """The facts of a contact to add; only the name is required (R-C9)."""

    name: str
    role: str | None = None
    email: str | None = None
    phone: str | None = None


@dataclass(frozen=True)
class NewBranch:
    """The facts of a branch to add; ``anexo_code`` is None while it has no anexo (R-C9)."""

    name: str
    address: str | None
    services: Sequence[str]
    anexo_code: str | None


# --- Parties -----------------------------------------------------------------------------


async def add_supplier(
    conn: AsyncConnection[Any], supplier: NewSupplier, *, actor: str, now: datetime
) -> Party:
    """Add a supplier in PEN with its categories (R-C8).

    Raises:
        ValueError: ``category_ids`` is empty.
        psycopg.errors.UniqueViolation: the RUC is already in the catalog.
    """
    category_ids = _required_categories(supplier.category_ids)
    cur = await conn.execute(
        "INSERT INTO catalog_parties (kind, short_name, legal_name, ruc, address, currency, "
        "sunat_estado, sunat_condicion, sunat_checked_at, verification, created_by, created_at) "
        "VALUES ('supplier', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (
            supplier.short_name,
            supplier.legal_name,
            supplier.ruc,
            supplier.address,
            _SUPPLIER_CURRENCY,
            supplier.estado,
            supplier.condicion,
            supplier.checked_at,
            supplier.verification,
            actor,
            now,
        ),
    )
    party_id = _new_id(await cur.fetchone())
    await _link_categories(conn, party_id, category_ids)
    detail = {**asdict(supplier), "category_ids": category_ids}
    await _audit(conn, now, actor, "supplier_added", subject_of("supplier", party_id), detail)
    return await _stored_party(conn, party_id)


async def add_vendor(conn: AsyncConnection[Any], vendor: NewVendor, *, actor: str, now: datetime) -> Party:
    """Add a vendor in PEN, with no category, for whoever a business expense is paid to (E-D046).

    Raises:
        psycopg.errors.UniqueViolation: the RUC is already in the catalog.
    """
    cur = await conn.execute(
        "INSERT INTO catalog_parties (kind, short_name, legal_name, ruc, address, currency, "
        "sunat_estado, sunat_condicion, sunat_checked_at, verification, created_by, created_at) "
        "VALUES ('vendor', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (
            vendor.short_name,
            vendor.legal_name,
            vendor.ruc,
            vendor.address,
            _SUPPLIER_CURRENCY,
            vendor.estado,
            vendor.condicion,
            vendor.checked_at,
            vendor.verification,
            actor,
            now,
        ),
    )
    party_id = _new_id(await cur.fetchone())
    detail = asdict(vendor)
    await _audit(conn, now, actor, "vendor_added", subject_of("vendor", party_id), detail)
    return await _stored_party(conn, party_id)


async def add_customer(
    conn: AsyncConnection[Any], customer: NewCustomer, *, actor: str, now: datetime
) -> Party:
    """Add a customer; there is no SUNAT lookup (R-C10)."""
    cur = await conn.execute(
        "INSERT INTO catalog_parties (kind, short_name, country, tax_id, address, currency, "
        "created_by, created_at) VALUES ('customer', %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (
            customer.short_name,
            customer.country,
            customer.tax_id,
            customer.address,
            customer.currency,
            actor,
            now,
        ),
    )
    party_id = _new_id(await cur.fetchone())
    await _audit(conn, now, actor, "customer_added", subject_of("customer", party_id), asdict(customer))
    return await _stored_party(conn, party_id)


async def party_by_ruc(conn: AsyncConnection[Any], ruc: str) -> Party | None:
    """Return the party with ``ruc``, hidden or not (R-C6)."""
    parties = await _parties(conn, sql.SQL("WHERE ruc = %s"), (ruc,))
    return parties[0] if parties else None


async def customers_with_email(conn: AsyncConnection[Any], email: str) -> list[Party]:
    """Return the visible customers whose card lists ``email``, compared without case (R-Q24)."""
    clause = sql.SQL(
        "WHERE kind = 'customer' AND hidden_at IS NULL "
        "AND lower(%s) IN (SELECT lower(address) FROM unnest(emails) AS address) ORDER BY id"
    )
    return await _parties(conn, clause, (email,))


async def get_party(conn: AsyncConnection[Any], party_id: int) -> Party | None:
    """Return the party ``party_id``, hidden or not."""
    parties = await _parties(conn, sql.SQL("WHERE id = %s"), (party_id,))
    return parties[0] if parties else None


async def update_party(
    conn: AsyncConnection[Any],
    party_id: int,
    fields: Mapping[str, object],
    *,
    actor: str,
    now: datetime,
) -> None:
    """Set the given columns of a party (R-C8, R-C10); ``bank`` takes a ``Bank`` or None.

    Raises:
        ValueError: ``fields`` is empty or names a column that cannot be edited.
        LookupError: there is no such party.
    """
    refused = set(fields) - _EDITABLE_FIELDS
    if refused or not fields:
        raise ValueError(f"cannot edit party fields: {sorted(refused) or 'none given'}")
    assignments = sql.SQL(", ").join(sql.SQL("{} = %s").format(sql.Identifier(name)) for name in fields)
    query = sql.SQL("UPDATE catalog_parties SET {} WHERE id = %s RETURNING kind").format(assignments)
    values = [_column_value(value) for value in fields.values()]
    cur = await conn.execute(query, (*values, party_id))
    kind = _found_kind(await cur.fetchone(), party_id)
    if "emails" in fields:
        # E-D894: an address that leaves the list, by any path, takes its moment of listing with it, so
        # putting it back later starts a new moment and mail that came in between is never automatic.
        kept = [address.lower() for address in fields["emails"]]  # type: ignore[attr-defined]  # a tuple of str
        await conn.execute(
            "DELETE FROM catalog_vendor_mail_listed WHERE party_id = %s AND NOT (address = ANY(%s))",
            (party_id, kept),
        )
    await _audit(conn, now, actor, f"{kind}_edited", subject_of(kind, party_id), fields)


async def add_email(
    conn: AsyncConnection[Any], party_id: int, email: str, *, actor: str, now: datetime
) -> None:
    """Add an address to a party's list, in lower case; one already there writes nothing (R-C10).

    The party stays locked until the caller commits, so two additions cannot drop each other.

    Raises:
        LookupError: there is no such party.
    """
    cur = await conn.execute("SELECT emails FROM catalog_parties WHERE id = %s FOR UPDATE", (party_id,))
    row = await cur.fetchone()
    if row is None:
        raise LookupError(f"no party {party_id}")
    emails = tuple(row[0])
    if email.lower() not in emails:
        await update_party(conn, party_id, {"emails": (*emails, email.lower())}, actor=actor, now=now)


async def correct_email(
    conn: AsyncConnection[Any],
    party_id: int,
    email: str,
    *,
    bounced: Collection[str],
    actor: str,
    now: datetime,
) -> None:
    """Add an address; it replaces the party's only one when that one is in ``bounced`` (R-Q46).

    The party stays locked until the caller commits.

    Raises:
        LookupError: there is no such party.
    """
    cur = await conn.execute("SELECT emails FROM catalog_parties WHERE id = %s FOR UPDATE", (party_id,))
    row = await cur.fetchone()
    if row is None:
        raise LookupError(f"no party {party_id}")
    emails, new = tuple(row[0]), email.lower()
    if new in emails:
        return
    gone = len(emails) == 1 and emails[0] in {address.lower() for address in bounced}
    kept = () if gone else emails
    await update_party(conn, party_id, {"emails": (*kept, new)}, actor=actor, now=now)


async def remove_email(
    conn: AsyncConnection[Any], party_id: int, email: str, *, actor: str, now: datetime
) -> bool:
    """Take an address off a party's list and say whether it was there (R-C10).

    The party stays locked until the caller commits.

    Raises:
        LookupError: there is no such party.
    """
    cur = await conn.execute("SELECT emails FROM catalog_parties WHERE id = %s FOR UPDATE", (party_id,))
    row = await cur.fetchone()
    if row is None:
        raise LookupError(f"no party {party_id}")
    kept = tuple(address for address in row[0] if address.lower() != email.lower())
    if len(kept) == len(row[0]):
        return False
    await update_party(conn, party_id, {"emails": kept}, actor=actor, now=now)
    return True


async def make_supplier(
    conn: AsyncConnection[Any], party_id: int, category_ids: Sequence[int], *, actor: str, now: datetime
) -> None:
    """Turn a vendor into a supplier with its categories (R-C6, R-C8).

    Raises:
        LookupError: there is no such vendor.
        ValueError: ``category_ids`` is empty.
    """
    chosen = _required_categories(category_ids)
    cur = await conn.execute(
        # A supplier must say how it was checked; the recheck picks "unverified" up (R-C7).
        "UPDATE catalog_parties SET kind = 'supplier', verification = COALESCE(verification, 'unverified') "
        "WHERE id = %s AND kind = 'vendor'",
        (party_id,),
    )
    if not cur.rowcount:
        raise LookupError(f"no vendor {party_id}")
    await _link_categories(conn, party_id, chosen)
    detail = {"kind": "supplier", "category_ids": chosen}
    await _audit(conn, now, actor, "supplier_edited", subject_of("supplier", party_id), detail)


async def list_parties(
    conn: AsyncConnection[Any],
    kind: str,
    *,
    hidden: bool = False,
    offset: int = 0,
    limit: int = _PAGE_SIZE,
) -> list[Party]:
    """Return one page of the visible parties of ``kind``, or of the hidden ones (R-C4, R-C16).

    Ordered by short name without accents or case.
    """
    clause = sql.SQL(
        "WHERE kind = %s AND (hidden_at IS NOT NULL) = %s "
        "ORDER BY catalog_fold(short_name), id OFFSET %s LIMIT %s"
    )
    return await _parties(conn, clause, (kind, hidden, offset, limit))


async def count_parties(conn: AsyncConnection[Any], kind: str) -> int:
    """Return how many visible parties of ``kind`` there are (R-C3)."""
    cur = await conn.execute(
        "SELECT count(*) FROM catalog_parties WHERE kind = %s AND hidden_at IS NULL", (kind,)
    )
    return _count(await cur.fetchone())


async def unverified_suppliers(conn: AsyncConnection[Any]) -> list[Party]:
    """Return every unverified supplier or vendor, hidden ones included, oldest id first (R-C21)."""
    clause = sql.SQL("WHERE kind IN ('supplier', 'vendor') AND verification = 'unverified' ORDER BY id")
    return await _parties(conn, clause, ())


async def hide_party(
    conn: AsyncConnection[Any], party_id: int, hidden: bool, *, actor: str, now: datetime
) -> None:
    """Hide a party from lists, or show it again; its history stays (R-C16).

    Raises:
        LookupError: there is no such party.
    """
    hidden_at = now if hidden else None
    cur = await conn.execute(
        "UPDATE catalog_parties SET hidden_at = %s WHERE id = %s RETURNING kind", (hidden_at, party_id)
    )
    kind = _found_kind(await cur.fetchone(), party_id)
    action = "hidden" if hidden else "shown"
    await _audit(conn, now, actor, action, subject_of(kind, party_id), {"hidden_at": hidden_at})


async def history_counts(conn: AsyncConnection[Any], party_id: int) -> dict[str, int]:
    """Return how much history a party has, per kind of record (R-C16)."""
    cur = await conn.execute("SELECT count(*) FROM catalog_prices WHERE party_id = %s", (party_id,))
    return {"prices": _count(await cur.fetchone())}


# --- Contacts, branches and representatives ----------------------------------------------


async def add_contact(
    conn: AsyncConnection[Any], party_id: int, contact: NewContact, *, actor: str, now: datetime
) -> Contact:
    """Add a contact to a party (R-C9).

    Raises:
        LookupError: there is no such party.
    """
    kind = await _party_kind(conn, party_id)
    cur = await conn.execute(
        "INSERT INTO catalog_contacts (party_id, name, role, email, phone) "
        "VALUES (%s, %s, %s, %s, %s) RETURNING id",
        (party_id, contact.name, contact.role, contact.email, contact.phone),
    )
    contact_id = _new_id(await cur.fetchone())
    await _audit(conn, now, actor, "contact_added", subject_of(kind, party_id), asdict(contact))
    return Contact(id=contact_id, party_id=party_id, hidden_at=None, **asdict(contact))


async def contacts(conn: AsyncConnection[Any], party_id: int) -> list[Contact]:
    """Return a party's visible contacts, oldest first (R-C9)."""
    query = _SELECT_CONTACT + sql.SQL("WHERE party_id = %s AND hidden_at IS NULL ORDER BY id")
    async with conn.cursor(row_factory=class_row(Contact)) as cur:
        await cur.execute(query, (party_id,))
        return await cur.fetchall()


def _require_still_visible(updated: int, kind: str, row_id: int) -> None:
    """Raise when the row was removed between the read and the write, by another transaction."""
    if updated == 0:
        raise LookupError(f"{kind} {row_id} was removed meanwhile")


async def update_contact(
    conn: AsyncConnection[Any],
    party_id: int,
    contact_id: int,
    contact: NewContact,
    *,
    actor: str,
    now: datetime,
) -> None:
    """Replace a visible contact's facts; the audit row names the changed fields only (R-C9, R-C19).

    Raises:
        LookupError: the party has no visible contact with this id.
    """
    old = _visible(await contacts(conn, party_id), "contact", party_id, contact_id)
    cur = await conn.execute(
        "UPDATE catalog_contacts SET name = %s, role = %s, email = %s, phone = %s "
        "WHERE id = %s AND hidden_at IS NULL",
        (contact.name, contact.role, contact.email, contact.phone, contact_id),
    )
    _require_still_visible(cur.rowcount, "contact", contact_id)
    changed = [name for name, value in asdict(contact).items() if getattr(old, name) != value]
    detail = {"id": contact_id, "changed": changed}
    await _audit_row_change(conn, now, actor, "contact_edited", party_id, detail)


async def hide_contact(
    conn: AsyncConnection[Any], party_id: int, contact_id: int, *, actor: str, now: datetime
) -> None:
    """Remove a contact from the party; the row stays (R-C9).

    Raises:
        LookupError: the party has no visible contact with this id.
    """
    _visible(await contacts(conn, party_id), "contact", party_id, contact_id)
    cur = await conn.execute(
        "UPDATE catalog_contacts SET hidden_at = %s WHERE id = %s AND hidden_at IS NULL", (now, contact_id)
    )
    _require_still_visible(cur.rowcount, "contact", contact_id)
    await _audit_row_change(conn, now, actor, "contact_removed", party_id, {"id": contact_id})


async def add_branch(
    conn: AsyncConnection[Any], party_id: int, branch: NewBranch, *, actor: str, now: datetime
) -> Branch:
    """Add a branch to a party (R-C9).

    Raises:
        LookupError: there is no such party.
    """
    kind = await _party_kind(conn, party_id)
    services = list(branch.services)
    cur = await conn.execute(
        "INSERT INTO catalog_branches (party_id, name, address, services, anexo_code) "
        "VALUES (%s, %s, %s, %s, %s) RETURNING id",
        (party_id, branch.name, branch.address, services, branch.anexo_code),
    )
    branch_id = _new_id(await cur.fetchone())
    detail = {**asdict(branch), "services": services}
    await _audit(conn, now, actor, "branch_added", subject_of(kind, party_id), detail)
    return Branch(
        id=branch_id,
        party_id=party_id,
        name=branch.name,
        address=branch.address,
        anexo_code=branch.anexo_code,
        services=tuple(services),
        hidden_at=None,
    )


async def branches(conn: AsyncConnection[Any], party_id: int) -> list[Branch]:
    """Return a party's visible branches, oldest first (R-C9)."""
    query = _SELECT_BRANCH + sql.SQL("WHERE party_id = %s AND hidden_at IS NULL ORDER BY id")
    return await _branches(conn, query, (party_id,))


async def branches_with_service(conn: AsyncConnection[Any], services: Sequence[str]) -> list[Branch]:
    """Return the visible branches of visible parties with any of ``services``, by name (R-C9)."""
    query = _SELECT_BRANCH + sql.SQL(
        "WHERE hidden_at IS NULL AND services && %s::text[] AND party_id IN "
        "(SELECT id FROM catalog_parties WHERE hidden_at IS NULL) ORDER BY catalog_fold(name), id"
    )
    return await _branches(conn, query, (list(services),))


async def get_branch(conn: AsyncConnection[Any], branch_id: int) -> Branch | None:
    """Return the branch ``branch_id``, hidden or not."""
    found = await _branches(conn, _SELECT_BRANCH + sql.SQL("WHERE id = %s"), (branch_id,))
    return found[0] if found else None


async def _branches(
    conn: AsyncConnection[Any], query: sql.Composed, params: tuple[object, ...]
) -> list[Branch]:
    cur = await conn.execute(query, params)
    return [
        Branch(
            id=row[0],
            party_id=row[1],
            name=row[2],
            address=row[3],
            anexo_code=row[4],
            services=tuple(row[5]),
            hidden_at=row[6],
        )
        for row in await cur.fetchall()
    ]


async def update_branch(
    conn: AsyncConnection[Any],
    party_id: int,
    branch_id: int,
    branch: NewBranch,
    *,
    actor: str,
    now: datetime,
) -> None:
    """Replace a visible branch's facts; the audit row names the changed fields only (R-C9, R-C19).

    Raises:
        LookupError: the party has no visible branch with this id.
    """
    old = _visible(await branches(conn, party_id), "branch", party_id, branch_id)
    new = {**asdict(branch), "services": tuple(branch.services)}
    cur = await conn.execute(
        "UPDATE catalog_branches SET name = %s, address = %s, services = %s, anexo_code = %s "
        "WHERE id = %s AND hidden_at IS NULL",
        (branch.name, branch.address, list(branch.services), branch.anexo_code, branch_id),
    )
    _require_still_visible(cur.rowcount, "branch", branch_id)
    changed = [name for name, value in new.items() if getattr(old, name) != value]
    detail = {"id": branch_id, "changed": changed}
    await _audit_row_change(conn, now, actor, "branch_edited", party_id, detail)


async def hide_branch(
    conn: AsyncConnection[Any], party_id: int, branch_id: int, *, actor: str, now: datetime
) -> None:
    """Remove a branch from the party; the row stays (R-C9).

    Raises:
        LookupError: the party has no visible branch with this id.
    """
    _visible(await branches(conn, party_id), "branch", party_id, branch_id)
    cur = await conn.execute(
        "UPDATE catalog_branches SET hidden_at = %s WHERE id = %s AND hidden_at IS NULL", (now, branch_id)
    )
    _require_still_visible(cur.rowcount, "branch", branch_id)
    await _audit_row_change(conn, now, actor, "branch_removed", party_id, {"id": branch_id})


async def set_reps(
    conn: AsyncConnection[Any], party_id: int, profile_ids: Sequence[str], *, actor: str, now: datetime
) -> None:
    """Replace a customer's representatives (R-C10).

    Raises:
        LookupError: there is no such party.
        psycopg.errors.ForeignKeyViolation: a profile id is not a known person.
    """
    kind = await _party_kind(conn, party_id)
    unique_ids = sorted(set(profile_ids))
    await conn.execute("DELETE FROM catalog_customer_reps WHERE party_id = %s", (party_id,))
    for profile_id in unique_ids:
        await conn.execute(
            "INSERT INTO catalog_customer_reps (party_id, profile_id) VALUES (%s, %s)",
            (party_id, profile_id),
        )
    await _audit(conn, now, actor, "reps_set", subject_of(kind, party_id), {"reps": unique_ids})


async def reps(conn: AsyncConnection[Any], party_id: int) -> list[str]:
    """Return the profile ids of a customer's representatives, sorted (R-C10)."""
    cur = await conn.execute(
        "SELECT profile_id FROM catalog_customer_reps WHERE party_id = %s ORDER BY profile_id", (party_id,)
    )
    return [row[0] for row in await cur.fetchall()]


# --- Categories --------------------------------------------------------------------------


async def groups(conn: AsyncConnection[Any], purpose: str | None = None) -> list[Group]:
    """Return the visible groups by name, of one purpose when given (R-C11)."""
    async with conn.cursor(row_factory=class_row(Group)) as cur:
        await cur.execute(
            "SELECT id, name, purpose, hidden_at FROM catalog_groups "
            "WHERE hidden_at IS NULL AND (%(purpose)s::text IS NULL OR purpose = %(purpose)s) "
            "ORDER BY catalog_fold(name), id",
            {"purpose": purpose},
        )
        return await cur.fetchall()


async def categories(conn: AsyncConnection[Any], *, purpose: str = "catalog") -> list[Category]:
    """Return the visible categories of the visible groups of ``purpose`` (R-C11).

    Ordered by group name, then category name.
    """
    clause = sql.SQL("WHERE g.purpose = %s AND g.hidden_at IS NULL AND c.hidden_at IS NULL ")
    return await _categories(conn, clause + _CATEGORY_ORDER, (purpose,))


async def hidden_categories(conn: AsyncConnection[Any]) -> list[Category]:
    """Return the catalog groups' hidden categories, ordered as ``categories`` (R-C11, R-C16)."""
    clause = sql.SQL("WHERE g.purpose = 'catalog' AND g.hidden_at IS NULL AND c.hidden_at IS NOT NULL ")
    return await _categories(conn, clause + _CATEGORY_ORDER, ())


async def category_suppliers(conn: AsyncConnection[Any], category_id: int) -> int:
    """Return how many visible suppliers have the category (R-C11)."""
    cur = await conn.execute(
        "SELECT count(*) FROM catalog_party_categories l JOIN catalog_parties p ON p.id = l.party_id "
        "WHERE l.category_id = %s AND p.kind = 'supplier' AND p.hidden_at IS NULL",
        (category_id,),
    )
    return _count(await cur.fetchone())


async def party_categories(conn: AsyncConnection[Any], party_id: int) -> list[Category]:
    """Return every category of a party, hidden ones included, so none is lost (R-C16)."""
    clause = sql.SQL("WHERE c.id IN (SELECT category_id FROM catalog_party_categories WHERE party_id = %s) ")
    return await _categories(conn, clause + _CATEGORY_ORDER, (party_id,))


async def set_party_categories(
    conn: AsyncConnection[Any], party_id: int, category_ids: Sequence[int], *, actor: str, now: datetime
) -> None:
    """Replace a supplier's categories with one or more others (R-C8).

    Raises:
        ValueError: ``category_ids`` is empty.
        LookupError: there is no such party.
    """
    unique_ids = _required_categories(category_ids)
    kind = await _party_kind(conn, party_id)
    await conn.execute("DELETE FROM catalog_party_categories WHERE party_id = %s", (party_id,))
    await _link_categories(conn, party_id, unique_ids)
    subject = subject_of(kind, party_id)
    await _audit(conn, now, actor, "supplier_categories", subject, {"category_ids": unique_ids})


async def add_category(
    conn: AsyncConnection[Any], group_id: int, name: str, *, actor: str, now: datetime
) -> Category:
    """Add a category to a group (R-C11).

    Raises:
        psycopg.errors.UniqueViolation: the group already has a category of that name.
    """
    await require_free_name(conn, group_id, name)
    cur = await conn.execute(
        "INSERT INTO catalog_categories (group_id, name) VALUES (%s, %s) RETURNING id", (group_id, name)
    )
    category_id = _new_id(await cur.fetchone())
    detail = {"group_id": group_id, "name": name}
    await _audit(conn, now, actor, "category_added", subject_of("category", category_id), detail)
    found = await _categories(conn, sql.SQL("WHERE c.id = %s"), (category_id,))
    return found[0]


async def rename_category(
    conn: AsyncConnection[Any], category_id: int, name: str, *, actor: str, now: datetime
) -> None:
    """Rename a category (R-C11).

    Raises:
        LookupError: there is no such category.
        psycopg.errors.UniqueViolation: the group already has a category of that name.
    """
    cur = await conn.execute("SELECT group_id FROM catalog_categories WHERE id = %s", (category_id,))
    row = await cur.fetchone()
    if row is not None:
        await require_free_name(conn, row[0], name, own=category_id)
    cur = await conn.execute("UPDATE catalog_categories SET name = %s WHERE id = %s", (name, category_id))
    _require_category(cur.rowcount, category_id)
    subject = subject_of("category", category_id)
    await _audit(conn, now, actor, "category_renamed", subject, {"name": name})


async def move_category(
    conn: AsyncConnection[Any], category_id: int, group_id: int, *, actor: str, now: datetime
) -> None:
    """Move a category to another group (R-C11).

    Raises:
        LookupError: there is no such category.
        psycopg.errors.UniqueViolation: the new group already has a category of that name.
    """
    cur = await conn.execute("SELECT name FROM catalog_categories WHERE id = %s", (category_id,))
    row = await cur.fetchone()
    if row is not None:
        await require_free_name(conn, group_id, row[0], own=category_id)
    cur = await conn.execute(
        "UPDATE catalog_categories SET group_id = %s WHERE id = %s", (group_id, category_id)
    )
    _require_category(cur.rowcount, category_id)
    subject = subject_of("category", category_id)
    await _audit(conn, now, actor, "category_moved", subject, {"group_id": group_id})


async def hide_category(
    conn: AsyncConnection[Any], category_id: int, hidden: bool, *, actor: str, now: datetime
) -> None:
    """Hide a category from lists, or show it again (R-C11, R-C16).

    Raises:
        LookupError: there is no such category.
    """
    hidden_at = now if hidden else None
    cur = await conn.execute(
        "UPDATE catalog_categories SET hidden_at = %s WHERE id = %s", (hidden_at, category_id)
    )
    _require_category(cur.rowcount, category_id)
    action = "hidden" if hidden else "shown"
    await _audit(conn, now, actor, action, subject_of("category", category_id), {"hidden_at": hidden_at})


async def product_counts(conn: AsyncConnection[Any]) -> dict[int, int]:
    """Return the visible, unmerged products per category id; empty categories are absent (R-C16)."""
    cur = await conn.execute(
        "SELECT category_id, count(*) FROM catalog_products "
        "WHERE hidden_at IS NULL AND merged_into IS NULL GROUP BY category_id"
    )
    return {row[0]: row[1] for row in await cur.fetchall()}


# --- Helpers -----------------------------------------------------------------------------


async def _parties(conn: AsyncConnection[Any], clause: sql.SQL, params: tuple[object, ...]) -> list[Party]:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(_SELECT_PARTY + clause, params)
        return [_party_from_row(row) for row in await cur.fetchall()]


def _party_from_row(row: Mapping[str, Any]) -> Party:
    bank = row["bank"]
    values = {**row, "emails": tuple(row["emails"]), "bank": None if bank is None else Bank(**bank)}
    return Party(**values)


def _visible[Row: (Contact, Branch)](rows: Sequence[Row], what: str, party_id: int, row_id: int) -> Row:
    """Return the row ``row_id`` of a party's visible ones."""
    found = next((row for row in rows if row.id == row_id), None)
    if found is None:
        raise LookupError(f"party {party_id} has no visible {what} {row_id}")
    return found


async def _audit_row_change(
    conn: AsyncConnection[Any],
    now: datetime,
    actor: str,
    action: str,
    party_id: int,
    detail: dict[str, object],
) -> None:
    """Audit a change to one of a party's rows; its values, an email or a phone, stay out."""
    kind = await _party_kind(conn, party_id)
    await audit_change(conn, now, actor, action, subject_of(kind, party_id), detail)


async def _stored_party(conn: AsyncConnection[Any], party_id: int) -> Party:
    party = await get_party(conn, party_id)
    if party is None:
        raise LookupError(f"no party {party_id}")
    return party


async def _party_kind(conn: AsyncConnection[Any], party_id: int) -> str:
    cur = await conn.execute("SELECT kind FROM catalog_parties WHERE id = %s", (party_id,))
    return _found_kind(await cur.fetchone(), party_id)


def _found_kind(row: Sequence[Any] | None, party_id: int) -> str:
    if row is None:
        raise LookupError(f"no party {party_id}")
    kind: str = row[0]
    return kind


async def _categories(
    conn: AsyncConnection[Any], clause: sql.Composable, params: tuple[object, ...]
) -> list[Category]:
    async with conn.cursor(row_factory=class_row(Category)) as cur:
        await cur.execute(_SELECT_CATEGORY + clause, params)
        return await cur.fetchall()


_TILDE: Final = "\u0303"


def category_key(name: str) -> str:
    """The key two names share when they differ only by case, accents, width or spacing (R-C11).

    The tilde of "ñ" stays, so "n" and "ñ" are different letters.
    """
    kept: list[str] = []
    folded = " ".join(unicodedata.normalize("NFKC", name).split())
    for char in unicodedata.normalize("NFD", folded.casefold()):
        if unicodedata.combining(char) and not (char == _TILDE and kept and kept[-1] == "n"):
            continue
        kept.append(char)
    return "".join(kept)


async def require_free_name(
    conn: AsyncConnection[Any], group_id: int, name: str, *, own: int | None = None
) -> None:
    """Refuse a name the group already has in any case or accents, hidden categories included (R-C11).

    The group stays locked until the caller commits, so two chats cannot both take a name.

    Raises:
        psycopg.errors.UniqueViolation: the name is taken.
    """
    await conn.execute("SELECT 1 FROM catalog_groups WHERE id = %s FOR UPDATE", (group_id,))
    cur = await conn.execute(
        "SELECT name FROM catalog_categories WHERE group_id = %s AND id IS DISTINCT FROM %s",
        (group_id, own),
    )
    wanted = category_key(name)
    if any(category_key(taken) == wanted for (taken,) in await cur.fetchall()):
        raise UniqueViolation(f"the group {group_id} already has a category of that name")


def _require_category(rowcount: int, category_id: int) -> None:
    if rowcount == 0:
        raise LookupError(f"no category {category_id}")


def _required_categories(category_ids: Sequence[int]) -> list[int]:
    if not category_ids:
        raise ValueError("a supplier needs at least one category")
    return sorted(set(category_ids))


async def _link_categories(conn: AsyncConnection[Any], party_id: int, category_ids: Sequence[int]) -> None:
    for category_id in category_ids:
        await conn.execute(
            "INSERT INTO catalog_party_categories (party_id, category_id) VALUES (%s, %s)",
            (party_id, category_id),
        )


def _new_id(row: Sequence[Any] | None) -> int:
    if row is None:
        raise RuntimeError("INSERT ... RETURNING id returned no row")
    new_id: int = row[0]
    return new_id


def _count(row: Sequence[Any] | None) -> int:
    if row is None:
        raise RuntimeError("SELECT count(*) returned no row")
    count: int = row[0]
    return count


def _column_value(value: object) -> object:
    """Return ``value`` as psycopg must receive it for a party column."""
    if isinstance(value, Bank):
        return Jsonb(asdict(value))
    # psycopg adapts a tuple as a record, not as an array.
    if isinstance(value, tuple):
        return list(value)
    return value


def _json_value(value: object) -> object:
    """Return ``value`` as the audit row's JSON detail can hold it."""
    if isinstance(value, Bank):
        return {
            "bank": value.bank,
            "currency": value.currency,
            "account_last4": value.account[-ACCOUNT_SHOWN:],
        }
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def _audit_value(name: str, value: object) -> object:
    """Return a field's audit value: an email or a phone is never kept, only that it was given."""
    if name in _PRIVATE_FIELDS and value:
        return _NOT_RECORDED
    return _json_value(value)


async def _audit(
    conn: AsyncConnection[Any],
    now: datetime,
    actor: str,
    action: str,
    subject: str,
    fields: Mapping[str, object],
) -> None:
    detail = {"fields": {name: _audit_value(name, value) for name, value in fields.items()}}
    await audit_change(conn, now, actor, action, subject, detail)
