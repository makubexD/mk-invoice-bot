"""R-G3, R-G6, R-G21 to R-G23: who sees which expenses, and the lists built from them."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import clear_catalog
from integration.expenses_db import add_party, category_id, clear_expenses
from invoicebot.kernel import store
from invoicebot.modules.expenses import changes, expenses, queries
from invoicebot.modules.expenses.records import Expense, InvoiceFile, NewExpense
from invoicebot.modules.expenses.rights import ExpensesDenied, allowed, require

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
Conn = AsyncConnection[Any]

NOW = datetime(2026, 11, 30, 15, 0, tzinfo=UTC)
# Covers are judged by the database clock, so their ends are relative to the real one.
TOMORROW = datetime.now(UTC) + timedelta(days=1)
YESTERDAY = datetime.now(UTC) - timedelta(days=1)
OWNER = "yo"


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> None:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)
        await conn.execute("DELETE FROM k_grants")


@pytest_asyncio.fixture(loop_scope="session")
async def conn(db_pool: Pool) -> AsyncIterator[Conn]:
    """Yield a connection whose writes are all rolled back."""
    async with db_pool.connection() as connection, connection.transaction(force_rollback=True):
        yield connection


async def _party(conn: Conn, short_name: str) -> int:
    cur = await conn.execute("SELECT id FROM catalog_parties WHERE short_name = %s", (short_name,))
    row = await cur.fetchone()
    return int(row[0]) if row else await add_party(conn, short_name)


async def _open(conn: Conn, creator: str, minute: int, *, category: str = "Combustible") -> Expense:
    new = NewExpense(
        year=2026,
        month=11,
        folder_nns=frozenset(),
        party_id=await _party(conn, "Grifo Sur"),
        short_name="Grifo Sur",
        category_id=await category_id(conn, category),
        invoice_expected=True,
        payment=None,
    )
    return await expenses.open_expense(conn, new, actor=creator, now=NOW + timedelta(minutes=minute))


async def _fill(conn: Conn) -> dict[str, Expense]:
    """Ana: a1, a2 missing their invoice, a3 complete, a4 cancelled (the latest); luis: l1 missing."""
    for person in ("ana", "luis", "marta"):
        await store.grant(conn, person, "gastos", OWNER, NOW)
    found = {
        "a1": await _open(conn, "ana", 1),
        "a2": await _open(conn, "ana", 2),
        "l1": await _open(conn, "luis", 3),
        "a3": await _open(conn, "ana", 4),
        "a4": await _open(conn, "ana", 5, category="Otros"),
    }
    invoice = InvoiceFile("factura", "F001-1", Decimal("10.00"), "PEN", "f-1", "Factura_F001-1.pdf")
    await changes.file_invoice(conn, found["a3"].id, invoice, actor="ana", now=NOW)
    await changes.cancel(conn, found["a4"].id, actor="ana", now=NOW)
    await store.add_cover(conn, store.Cover("marta", "ana", frozenset({"gastos"}), TOMORROW), OWNER, NOW)
    return found


async def test_rights_follow_the_creator_and_the_cover() -> None:
    """R-G23: view and change reach covered people's expenses; cancel and category do not."""
    gastos = {"gastos"}
    assert not allowed(gastos, "view", person="luis", created_by="ana")
    assert allowed(gastos, "view", person="ana", created_by="ana")
    assert allowed(gastos, "view", person="marta", created_by="ana", covered={"ana"})
    assert not allowed(gastos, "cancel", person="marta", created_by="ana", covered={"ana"})
    assert not allowed(gastos, "change_category", person="marta", created_by="ana", covered={"ana"})
    assert allowed(gastos, "create", person="luis")
    assert all(
        allowed({"admin"}, a, person="yo", created_by="ana") for a in ("create", "view", "change", "cancel")
    )
    assert not allowed({"ventas"}, "create", person="luis")


async def test_require_raises_with_the_action() -> None:
    """R-G23: a refused action is named in the error."""
    with pytest.raises(ExpensesDenied) as denied:
        require({"gastos"}, "cancel", person="luis", created_by="ana")
    assert denied.value.action == "cancel"


async def test_pending_is_scoped_oldest_first_and_counted(conn: Conn) -> None:
    """R-G3, R-G23: each person's pending list, the cover's, and the owner's."""
    found = await _fill(conn)
    ana = await queries.scope(conn, "ana", {"gastos"})
    rows = await queries.pending(conn, ana)
    assert [r.expense_id for r in rows] == [found["a1"].id, found["a2"].id]
    assert all(r.missing == ("factura",) and r.short_name == "Grifo Sur" for r in rows)
    assert await queries.count_pending(conn, ana) == 2
    luis = await queries.scope(conn, "luis", {"gastos"})
    assert [r.expense_id for r in await queries.pending(conn, luis)] == [found["l1"].id]
    marta = await queries.scope(conn, "marta", {"gastos"})
    assert [r.expense_id for r in await queries.pending(conn, marta)] == [found["a1"].id, found["a2"].id]
    owner = await queries.scope(conn, OWNER, {"admin"})
    assert len(await queries.pending(conn, owner)) == 3


async def test_scope_after_the_cover_ends_is_only_the_holders_own(conn: Conn) -> None:
    """R-G23, R-K20: a cover that ended by the database clock shows nothing, whatever the caller's time."""
    assert YESTERDAY > NOW  # to a caller still at NOW the cover would look running
    await _fill(conn)
    await store.add_cover(conn, store.Cover("marta", "ana", frozenset({"gastos"}), YESTERDAY), OWNER, NOW)
    marta = await queries.scope(conn, "marta", {"gastos"})
    assert marta.creators == frozenset({"marta"})
    assert await queries.pending(conn, marta) == []


@pytest.mark.parametrize("area", ["ventas", "compras"])
async def test_a_cover_of_another_area_shows_no_expense(conn: Conn, area: str) -> None:
    """R-G23: a cover grants only the areas it names, so one without gastos shows none of ana's expenses."""
    await _open(conn, "ana", 0)
    await store.add_cover(conn, store.Cover("marta", "ana", frozenset({area}), TOMORROW), OWNER, NOW)
    marta = await queries.scope(conn, "marta", {"gastos"})
    assert marta.creators == frozenset({"marta"})
    assert await queries.pending(conn, marta) == []


async def test_pending_pages_of_eight(conn: Conn) -> None:
    """R-G3: eleven pending expenses make a page of eight and a page of three."""
    for index in range(11):
        await _open(conn, "ana", index)
    ana = await queries.scope(conn, "ana", {"gastos"})
    assert len(await queries.pending(conn, ana, offset=0)) == 8
    assert len(await queries.pending(conn, ana, offset=8)) == 3


async def test_visible_hides_other_creators_expenses(conn: Conn) -> None:
    """R-G23: luis cannot open ana's expense."""
    found = await _fill(conn)
    luis = await queries.scope(conn, "luis", {"gastos"})
    assert await queries.visible(conn, luis, found["a1"].id) is None
    assert await queries.visible(conn, luis, found["l1"].id) == found["l1"]


async def test_of_parties_lists_newest_first_with_cancelled_ones(conn: Conn) -> None:
    """R-G22: a payee's expenses of the person, newest first, the cancelled one included."""
    found = await _fill(conn)
    ana = await queries.scope(conn, "ana", {"gastos"})
    rows = await queries.of_parties(conn, ana, [found["a1"].party_id])
    assert [r.expense_id for r in rows] == [found[k].id for k in ("a4", "a3", "a2", "a1")]
    assert rows[0].missing == ()


async def test_missing_by_creator_groups_oldest_first(conn: Conn) -> None:
    """R-G21: what each creator still owes."""
    found = await _fill(conn)
    grouped = await queries.missing_by_creator(conn)
    assert {who: [r.expense_id for r in rows] for who, rows in grouped.items()} == {
        "ana": [found["a1"].id, found["a2"].id],
        "luis": [found["l1"].id],
    }


async def test_last_category_is_the_latest_expenses(conn: Conn) -> None:
    """R-G6: the payee's latest category, or None for an unknown payee."""
    found = await _fill(conn)
    assert await queries.last_category(conn, found["a1"].party_id) == await category_id(conn, "Otros")
    assert await queries.last_category(conn, 0) is None
