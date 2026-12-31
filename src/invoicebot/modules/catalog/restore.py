"""Putting a catalog record back as a stored version had it (R-C27).

Nothing is deleted: a contact or a branch added since is hidden, not removed, and the restore is itself a
new version with its audit row. Does not commit.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, Final

from psycopg import AsyncConnection, sql
from psycopg.types.json import Jsonb

from invoicebot.modules.catalog import history, parties
from invoicebot.modules.catalog.audit import audit_change, subject_of

#: The columns a restore writes on the record's own row, by the table that holds it.
_COLUMNS: Final = {
    "catalog_parties": [
        *("short_name", "legal_name", "ruc", "country", "tax_id", "address", "currency", "terms"),
        *("quote_email", "emails", "hidden_at"),
    ],
    "catalog_products": [
        *("name", "category_id", "purchase_unit", "export_unit", "factor", "merged_into"),
        *("hidden_at", "net_weight_kg"),
    ],
    "catalog_categories": ["group_id", "name", "hidden_at"],
}
#: What SUNAT said is a fact about today, not an edit: a restore leaves it as it is. A customer's
#: address is typed; a supplier's or vendor's name and address are SUNAT's.
_FROM_SUNAT: Final = frozenset({"legal_name", "address"})
#: The bank account is restored only for a person who holds the bank right (R-C18).
_BANK: Final = "bank"
PARTY_KINDS: Final = frozenset({"supplier", "customer", "vendor"})
_CONTACT_COLUMNS: Final = ["name", "role", "email", "phone", "hidden_at"]
_BRANCH_COLUMNS: Final = ["name", "address", "anexo_code", "services", "hidden_at"]


async def restore_version(
    conn: AsyncConnection[Any], version: history.Version, *, actor: str, now: datetime, with_bank: bool
) -> None:
    """Put the record back as it was after ``version``, and store that as a new version.

    Raises:
        LookupError: the record is gone.
        ValueError: ``version`` is of a kind that has no versions.
        psycopg.errors.UniqueViolation: another record holds the RUC or name the version had.
    """
    state = version.after
    if version.kind == "product":
        columns = await _product_columns(conn, version.record_id, state)
        await _restore_row(conn, "catalog_products", version.record_id, state, columns)
    elif version.kind == "category":
        await parties.require_free_name(conn, state["group_id"], state["name"], own=version.record_id)
        await _restore_row(
            conn, "catalog_categories", version.record_id, state, _COLUMNS["catalog_categories"]
        )
    elif version.kind in PARTY_KINDS:
        await _restore_party(conn, version, now, with_bank=with_bank)
    else:
        raise ValueError(f"no versions of kind {version.kind!r}")
    detail = {"version": version.id}
    await audit_change(conn, now, actor, "restored", subject_of(version.kind, version.record_id), detail)


async def _restore_row(
    conn: AsyncConnection[Any], table: str, record_id: int, state: Mapping[str, Any], columns: Sequence[str]
) -> None:
    sets = sql.SQL(", ").join(sql.SQL("{c} = r.{c}").format(c=sql.Identifier(c)) for c in columns)
    query = sql.SQL(
        "UPDATE {table} AS t SET {sets} FROM jsonb_populate_record(NULL::{table}, %s) AS r WHERE t.id = %s"
    ).format(table=sql.Identifier(table), sets=sets)
    cur = await conn.execute(query, (Jsonb(state), record_id))
    if cur.rowcount == 0:
        raise LookupError(f"{table} {record_id} is gone")


async def _product_columns(
    conn: AsyncConnection[Any], product_id: int, state: Mapping[str, Any]
) -> list[str]:
    """Return the product columns to restore; the merge is left as it is when it would break the chain."""
    columns = _COLUMNS["catalog_products"]
    target = state["merged_into"]
    if target is None:
        return columns
    cur = await conn.execute(
        "SELECT (SELECT merged_into IS NULL FROM catalog_products WHERE id = %(target)s) "
        "AND NOT EXISTS (SELECT 1 FROM catalog_products WHERE merged_into = %(id)s)",
        {"target": target, "id": product_id},
    )
    row = await cur.fetchone()
    if row is not None and row[0]:
        return columns
    return [column for column in columns if column != "merged_into"]


async def _restore_party(
    conn: AsyncConnection[Any], version: history.Version, now: datetime, *, with_bank: bool
) -> None:
    party_id, state = version.record_id, version.after
    cur = await conn.execute("SELECT kind FROM catalog_parties WHERE id = %s FOR UPDATE", (party_id,))
    row = await cur.fetchone()
    # A vendor made a supplier has no way back: its old versions hold no categories.
    if row is None or row[0] != version.kind:
        raise LookupError(f"no {version.kind} {party_id}")
    columns = [c for c in _COLUMNS["catalog_parties"] if version.kind == "customer" or c not in _FROM_SUNAT]
    if version.kind == "vendor":
        # A vendor's address decides what registers by itself (R-I22): only the admin sets it (E-D888).
        columns = [c for c in columns if c not in ("emails", "quote_email")]
        held = await conn.execute(
            "SELECT cardinality(emails) FROM catalog_parties WHERE id = %s", (party_id,)
        )
        held_row = await held.fetchone()
        if held_row is not None and held_row[0]:
            # A listed address registers by RUC while visible: a restore must not move either.
            columns = [c for c in columns if c not in ("ruc", "hidden_at")]
    await _restore_row(conn, "catalog_parties", party_id, state, [*columns, _BANK] if with_bank else columns)
    await _restore_children(conn, "catalog_contacts", _CONTACT_COLUMNS, party_id, state["contacts"], now)
    await _restore_children(conn, "catalog_branches", _BRANCH_COLUMNS, party_id, state["branches"], now)
    category_ids: Sequence[int] = state["category_ids"]
    await conn.execute(
        "DELETE FROM catalog_party_categories WHERE party_id = %s AND NOT category_id = ANY(%s)",
        (party_id, list(category_ids)),
    )
    await conn.execute(
        "INSERT INTO catalog_party_categories (party_id, category_id) "
        "SELECT %s, id FROM catalog_categories WHERE id = ANY(%s) ON CONFLICT DO NOTHING",
        (party_id, list(category_ids)),
    )
    rep_ids: Sequence[str] = state["rep_ids"]
    await conn.execute(
        "DELETE FROM catalog_customer_reps WHERE party_id = %s AND NOT profile_id = ANY(%s)",
        (party_id, list(rep_ids)),
    )
    # A person who has left k_people cannot be a rep again.
    await conn.execute(
        "INSERT INTO catalog_customer_reps (party_id, profile_id) "
        "SELECT %s, profile_id FROM k_people WHERE profile_id = ANY(%s) ON CONFLICT DO NOTHING",
        (party_id, list(rep_ids)),
    )


async def _restore_children(
    conn: AsyncConnection[Any],
    table: str,
    columns: Sequence[str],
    party_id: int,
    rows: Sequence[Mapping[str, Any]],
    now: datetime,
) -> None:
    """Restore a party's contacts or branches; those added since the version are hidden."""
    sets = sql.SQL(", ").join(sql.SQL("{c} = r.{c}").format(c=sql.Identifier(c)) for c in columns)
    update = sql.SQL(
        "UPDATE {table} AS t SET {sets} FROM jsonb_populate_record(NULL::{table}, %s) AS r "
        "WHERE t.id = %s AND t.party_id = %s"
    ).format(table=sql.Identifier(table), sets=sets)
    for row in rows:
        await conn.execute(update, (Jsonb(row), row["id"], party_id))
    hide = sql.SQL(
        "UPDATE {table} SET hidden_at = %s WHERE party_id = %s AND NOT id = ANY(%s) AND hidden_at IS NULL"
    ).format(table=sql.Identifier(table))
    await conn.execute(hide, (now, party_id, [row["id"] for row in rows]))
