"""The ``exports_`` records and who may change them (R-E2, R-E3), against real Postgres."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.modules.exports import records, rights
from invoicebot.modules.exports.audit import By

pytestmark = pytest.mark.asyncio(loop_scope="session")

Conn = AsyncConnection[Any]
_ANA = By("ana", datetime(2026, 12, 8, 15, 0, tzinfo=UTC))


@pytest_asyncio.fixture(loop_scope="session")
async def conn(db_pool: AsyncConnectionPool[Conn]) -> AsyncIterator[Conn]:
    """Yield a connection whose writes are all rolled back."""
    async with db_pool.connection() as connection, connection.transaction(force_rollback=True):
        yield connection


async def _operation(conn: Conn, quote_id: int = 1) -> records.Operation:
    operation = await records.create_operation(conn, _ANA, quote_id, f"RK-2026-00{quote_id}", 7)
    assert operation is not None
    return operation


async def _audited(conn: Conn, number: str) -> list[str]:
    cur = await conn.execute(
        "SELECT action FROM k_audit WHERE module = 'exports' AND subject = %s ORDER BY id",
        (f"export:{number}",),
    )
    return [row[0] for row in await cur.fetchall()]


async def test_create_operation_second_for_a_quotation_is_refused(conn: Conn) -> None:
    """R-E3: a quotation has at most one operation that is not cancelled."""
    first = await _operation(conn)

    second = await records.create_operation(conn, _ANA, 1, first.number, 7)

    assert second is None
    assert (first.state, first.confirmed_by) == ("open", "ana")
    assert await records.live_operation(conn, 1) == first
    assert await _audited(conn, first.number) == ["confirm"]


async def test_create_operation_after_a_cancelled_one_makes_a_new_one(conn: Conn) -> None:
    """R-E3, R-E8: cancelling frees the quotation; the cancelled one stays."""
    first = await _operation(conn)
    assert await records.cancel_operation(conn, _ANA, first)
    assert not await records.cancel_operation(conn, _ANA, first)

    second = await _operation(conn)

    assert second.id != first.id
    assert await records.open_operations(conn) == [second]
    kept = await records.get_operation(conn, first.id, lock=True)
    assert kept is not None
    assert kept.state == "cancelled"
    assert await _audited(conn, first.number) == ["confirm", "cancel", "confirm"]


async def test_update_operation_writes_the_loading_facts(conn: Conn) -> None:
    """R-E11: booking, date and time are kept and audited."""
    operation = await _operation(conn)
    changes = {"booking": "BK1", "load_date": date(2027, 1, 14), "load_time": time(7, 30)}

    await records.update_operation(conn, _ANA, operation, changes)

    saved = await records.get_operation(conn, operation.id)
    assert saved is not None
    assert (saved.booking, saved.load_date, saved.load_time) == ("BK1", date(2027, 1, 14), time(7, 30))
    assert await _audited(conn, operation.number) == ["confirm", "update"]


@pytest.mark.parametrize("changes", [{}, {"state": "closed"}, {"quote_id": 2}])
async def test_update_operation_refuses_other_columns(conn: Conn, changes: dict[str, object]) -> None:
    """R-E3: neither the quotation nor the state is changed this way."""
    operation = await _operation(conn)

    with pytest.raises(ValueError, match="cannot write"):
        await records.update_operation(conn, _ANA, operation, changes)


async def test_save_unit_keeps_what_it_does_not_name(conn: Conn) -> None:
    """R-E13: unit data arrives in pieces."""
    operation = await _operation(conn)
    assert await records.get_unit(conn, operation.id) is None

    await records.save_unit(conn, _ANA, operation, {"container": "ABCU1234567", "tare_kg": Decimal("3800")})
    await records.save_unit(conn, _ANA, operation, {"seal_line": "L1"})

    unit = await records.get_unit(conn, operation.id)
    assert unit is not None
    assert (unit.container, unit.tare_kg, unit.seal_line) == ("ABCU1234567", Decimal("3800"), "L1")
    with pytest.raises(ValueError, match="cannot write"):
        await records.save_unit(conn, _ANA, operation, {"guide_done_at": _ANA.at})


async def test_add_file_lists_the_operations_files_oldest_first(conn: Conn) -> None:
    """R-E10: each file is recorded with who added it."""
    operation = await _operation(conn)
    other = await _operation(conn, quote_id=2)
    await records.add_file(conn, _ANA, operation, records.NewFile("booking", "f1", "booking.pdf"))
    await records.add_file(conn, _ANA, operation, records.NewFile("guide", "f2", "guide.pdf", doc="T001-1"))
    await records.add_file(conn, _ANA, other, records.NewFile("booking", "f3", "booking.pdf"))

    files = await records.files_of(conn, operation.id)

    assert [(f.file_id, f.doc, f.added_by) for f in files] == [("f1", None, "ana"), ("f2", "T001-1", "ana")]


async def test_remember_keeps_the_last_value(conn: Conn) -> None:
    """R-E14: a corrected value replaces the remembered one."""
    operation = await _operation(conn)
    await records.remember(conn, _ANA, operation, "driver", "Q00000000", "00000000")
    await records.remember(conn, _ANA, operation, "driver", "Q00000000", "11111111")

    assert await records.remembered(conn, "driver", "Q00000000") == "11111111"
    assert await records.remembered(conn, "vehicle", "Q00000000") is None


@pytest.mark.parametrize(
    ("areas", "action", "expected"),
    [
        ({"admin"}, "confirm", True),
        ({"admin"}, "cancel", True),
        ({"admin"}, "see_collected", True),
        ({"embarques"}, "work", True),
        ({"embarques"}, "confirm", False),
        ({"embarques"}, "cancel", False),
        ({"embarques"}, "see_collected", False),
        ({"ventas", "contenedor"}, "work", False),
    ],
)
async def test_rights_leave_the_admins_actions_to_the_admin(
    areas: set[str], action: rights.Action, expected: bool
) -> None:
    """R-E2: ``embarques`` works on operations but confirms and cancels none."""
    assert rights.allowed(frozenset(areas), action) is expected


async def test_what_a_document_states_is_audited(conn: Conn) -> None:
    """R-E1: the number and total read from a file write an audit row."""
    operation = await _operation(conn)
    added = await records.add_file(conn, _ANA, operation, records.NewFile("invoice", "f1", "f.pdf"))

    await records.set_read(conn, _ANA, added.id, "F001-1", Decimal("10.50"))
    await records.set_read(conn, _ANA, added.id, None, None)  # nothing to keep

    assert await _audited(conn, operation.number) == ["confirm", "file", "file read"]


async def test_a_remembered_value_is_audited_when_it_changes(conn: Conn) -> None:
    """R-E1: a new or other remembered value writes an audit row; the same one again does not."""
    operation = await _operation(conn)

    for value in ("00000000", "00000000", "11111111"):
        await records.remember(conn, _ANA, operation, "driver", "Q00000000", value)

    assert await _audited(conn, operation.number) == ["confirm", "remember", "remember"]


async def test_the_history_keeps_no_driver_licence_or_dni(conn: Conn) -> None:
    """R-E1: the rows of "unit" and "remember" name a driver's fields and hold neither value."""
    operation = await _operation(conn)
    unit = {"driver_name": "Juan Ejemplo", "driver_dni": "00000001", "driver_licence": "Q00000001"}

    await records.save_unit(conn, _ANA, operation, unit)
    await records.remember(conn, _ANA, operation, "driver", "Q00000001", "00000001")
    await records.save_unit(conn, _ANA, operation, {"driver_dni": None})

    cur = await conn.execute(
        "SELECT detail FROM k_audit WHERE module = 'exports' AND subject = %s"
        " AND action IN ('unit', 'remember') ORDER BY id",
        (f"export:{operation.number}",),
    )
    assert [row[0] for row in await cur.fetchall()] == [
        {"driver_name": "Juan Ejemplo", "driver_dni": "(no se guarda)", "driver_licence": "(no se guarda)"},
        {"kind": "driver", "driver_dni": "(no se guarda)", "driver_licence": "(no se guarda)"},
        {"driver_dni": None},
    ]
    assert await records.remembered(conn, "driver", "Q00000001") == "00000001"
