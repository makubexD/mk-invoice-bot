"""What an operation's documents say: ``exports_documents`` and ``exports_weights`` (mvp3 spec §4).

Every function takes the caller's connection and never commits; a change writes its audit row.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection, sql
from psycopg.rows import class_row
from psycopg.types.json import Jsonb

from invoicebot.modules.exports import records
from invoicebot.modules.exports.audit import By, audit_change


@dataclass(frozen=True, slots=True)
class Documents:
    """The row of one operation; every fact is None until it happens."""

    operation_id: int
    ticket_kg: Decimal | None = None
    ticket_at: datetime | None = None
    packing_list_at: datetime | None = None
    packing_sheet_id: str | None = None
    #: When the PDF "Correcto" may confirm was drawn; None once it no longer stands.
    packing_printed_at: datetime | None = None
    #: The Sheet's lines are of an older ticket weight or version.
    packing_stale: bool = False
    invoice_ok_at: datetime | None = None
    invoice_ok_by: str | None = None
    sent_at: datetime | None = None
    sent_by: str | None = None
    #: The last BL draft's comparison: its ``file`` id and one row per fact.
    bl_checks: dict[str, Any] | None = None
    bl_approved_at: datetime | None = None
    bl_approved_by: str | None = None
    bl_asked_at: datetime | None = None
    sailed_on: date | None = None
    vessel: str | None = None
    arrives_on: date | None = None
    closed_at: datetime | None = None

    @property
    def unsent(self) -> bool:
        """Whether the forwarder lacks the documents: never sent, or the list is being or was redone."""
        if self.sent_at is None or self.packing_list_at is None:
            return True
        return self.sent_at < self.packing_list_at


#: The facts a change to the list clears: it is drawn and confirmed again.
LIST_UNDONE: Mapping[str, object] = {"packing_list_at": None, "packing_printed_at": None}
BL_UNAPPROVED: Mapping[str, object] = {"bl_approved_at": None, "bl_approved_by": None}

_COLUMNS = tuple(name for name in Documents.__slots__)
_SELECT = sql.SQL("SELECT {} FROM exports_documents WHERE operation_id = %s").format(
    sql.SQL(", ").join(map(sql.Identifier, _COLUMNS))
)


async def get(conn: AsyncConnection[Any], operation_id: int) -> Documents:
    """The operation's documents; an empty row while nothing of them is known."""
    async with conn.cursor(row_factory=class_row(Documents)) as cur:
        await cur.execute(_SELECT, (operation_id,))
        return await cur.fetchone() or Documents(operation_id)


async def save(
    conn: AsyncConnection[Any], by: By, operation: records.Operation, changes: Mapping[str, object]
) -> None:
    """Write the facts in ``changes``; what they do not name stays. A None clears a fact.

    Raises:
        ValueError: ``changes`` is empty or names a column this may not write.
    """
    if not changes or set(changes) - set(_COLUMNS[1:]):
        raise ValueError(f"cannot write {sorted(changes)} of an operation's documents")
    columns = [sql.Identifier(column) for column in changes]
    query = sql.SQL(
        "INSERT INTO exports_documents (operation_id, {}) VALUES ({}, {}) "
        "ON CONFLICT (operation_id) DO UPDATE SET {}"
    ).format(
        sql.SQL(", ").join(columns),
        sql.Literal(operation.id),
        sql.SQL(", ").join(sql.Placeholder(column) for column in changes),
        sql.SQL(", ").join(sql.SQL("{} = excluded.{}").format(c, c) for c in columns),
    )
    values = {name: Jsonb(value) if isinstance(value, dict) else value for name, value in changes.items()}
    await conn.execute(query, values)
    fields = {name: _audited(value) for name, value in changes.items()}
    await audit_change(conn, by, "documents", operation.number, fields)


async def weights(conn: AsyncConnection[Any], operation_id: int) -> dict[int, Decimal]:
    """The net weights only the operation holds, by line position (R-E22)."""
    cur = await conn.execute(
        "SELECT position, net_kg FROM exports_weights WHERE operation_id = %s", (operation_id,)
    )
    return dict(await cur.fetchall())


async def save_weight(
    conn: AsyncConnection[Any], by: By, operation: records.Operation, position: int, net_kg: Decimal
) -> None:
    """Keep one line's net weight on the operation."""
    await conn.execute(
        "INSERT INTO exports_weights (operation_id, position, net_kg) VALUES (%s, %s, %s) "
        "ON CONFLICT (operation_id, position) DO UPDATE SET net_kg = excluded.net_kg",
        (operation.id, position, net_kg),
    )
    await audit_change(conn, by, "weight", operation.number, {str(position): str(net_kg)})


async def drop_weights(conn: AsyncConnection[Any], operation_id: int) -> None:
    """Forget the kept weights: they belong to the lines of the version agreed until now (E-D455).

    A made list's lines are of that version too, so they are marked out of date.
    """
    await conn.execute("DELETE FROM exports_weights WHERE operation_id = %s", (operation_id,))
    await conn.execute(
        "UPDATE exports_documents SET packing_stale = true WHERE operation_id = %s", (operation_id,)
    )


def _audited(value: object) -> str | None:
    """``value`` as the audit row holds it; of a comparison, only which file it is of."""
    if isinstance(value, dict):
        return f"archivo {value['file']}"
    return None if value is None else str(value)
