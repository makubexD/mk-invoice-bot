"""R-G24: the expenses api other modules call, with the rights of R-G23 and Drive failures (R-G8, R-G11)."""

from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import clear_catalog
from integration.expenses_db import add_party, category_id, clear_expenses
from integration.expenses_fakes import FakeFolders, FakeSheet
from invoicebot.modules.expenses import api, drive, expenses
from invoicebot.modules.expenses.records import ExpensesEnv, NewPayment
from invoicebot.modules.expenses.settings import Account, ExpenseSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
Conn = AsyncConnection[Any]

NOW = datetime(2026, 11, 14, 15, 0, tzinfo=UTC)
ACCOUNT = Account(code="BA-PEN", name="Banco A soles", currency="PEN", sheet_code="BCP S/")
SETTINGS = ExpenseSettings.model_validate(
    {"facturas_folder_id": "root", "book": {"spreadsheet_id": "s", "tab": "2026"}}
)
GASTOS = {"gastos"}
INVOICE = ("factura", "F001-123", Decimal("1200.00"), "PEN")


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


@pytest.fixture
def folders() -> FakeFolders:
    fake = FakeFolders()
    fake.mkdir("root/2026/11/Compras - Pagos/01_Otro")
    fake.mkdir("root/2026/11/Compras - Pagos/02_X")
    return fake


@pytest.fixture
def env(folders: FakeFolders, tmp_path: Path) -> ExpensesEnv:
    return ExpensesEnv(folders, FakeSheet(), SETTINGS, tmp_path, ZoneInfo("America/Lima"))


def _payment(proof_ext: str | None = "jpg") -> NewPayment:
    return NewPayment(Decimal("1200.00"), "PEN", date(2026, 11, 14), ACCOUNT, proof_ext)


async def _create(
    conn: Conn, env: ExpensesEnv, areas: set[str] = GASTOS, *, person: str = "ana", with_payment: bool = False
) -> Any:
    return await api.create_expense(
        conn,
        areas,
        env,
        person=person,
        opened_at=NOW,
        party_id=await add_party(conn, "Grifo Sur"),
        short_name="Grifo Sur",
        category_id=await category_id(conn, "Combustible"),
        payment=_payment() if with_payment else None,
        proof=b"proof" if with_payment else None,
        now=NOW,
    )


async def test_create_expense_numbers_after_the_folders_and_stages_the_proof(
    conn: Conn, env: ExpensesEnv, folders: FakeFolders
) -> None:
    """R-G8: the number follows the Drive folders; the proof waits on disk and Drive is untouched."""
    writes = len(folders.calls)
    expense = await _create(conn, env, with_payment=True)
    proof = next(d for d in await expenses.documents(conn, expense.id) if d.kind == "payment_proof")
    assert expense.number == "G-2026-11-03"
    assert drive.stage_path(env.data_dir, proof.id, "jpg").read_bytes() == b"proof"
    assert [c for c in folders.calls[writes:] if c[0] in ("ensure_folder", "put_file")] == []


async def test_create_expense_without_the_area_is_denied(conn: Conn, env: ExpensesEnv) -> None:
    """R-G23: a person without gastos or admin cannot create."""
    with pytest.raises(api.ExpensesDenied, match="create"):
        await _create(conn, env, {"ventas"})


async def test_create_expense_when_drive_is_down_writes_nothing(
    conn: Conn, env: ExpensesEnv, folders: FakeFolders
) -> None:
    """R-G8: StorageUnavailable on the folder read leaves no expense and no used number."""
    folders.fail("child")
    with pytest.raises(api.StorageUnavailable):
        await _create(conn, env)
    cur = await conn.execute("SELECT COUNT(*) FROM expenses_expenses")
    assert (await cur.fetchone()) == (0,)
    cur = await conn.execute("SELECT COUNT(*) FROM expenses_months")
    assert (await cur.fetchone()) == (0,)


@pytest.mark.parametrize(
    ("areas", "person", "allowed"),
    [(GASTOS, "ana", True), (GASTOS, "luis", False), ({"admin"}, "yo", True)],
)
async def test_add_payment_follows_the_rights(
    conn: Conn, env: ExpensesEnv, areas: set[str], person: str, allowed: bool
) -> None:
    """R-G23: the creator and the owner may add a payment; another gastos person may not."""
    expense = await _create(conn, env)
    call = api.add_payment(
        conn, areas, env, person=person, expense_id=expense.id, payment=_payment(None), proof=None, now=NOW
    )
    if allowed:
        assert (await call).expense_id == expense.id
    else:
        with pytest.raises(api.ExpensesDenied, match="change"):
            await call


async def test_file_document_invoice_goes_in_the_expense_folder(
    conn: Conn, env: ExpensesEnv, folders: FakeFolders
) -> None:
    """R-G10, R-G11: the invoice is saved as Factura_<doc>.pdf, then recorded as filed."""
    expense = await _create(conn, env)
    document = await api.file_document(
        conn, GASTOS, env, person="ana", expense_id=expense.id, kind="invoice", label=None,
        data=b"%PDF", ext="pdf", mime="application/pdf", invoice=INVOICE, now=NOW,
    )  # fmt: skip
    folder_id = (await expenses.get(conn, expense.id)).folder_id  # type: ignore[union-attr]
    assert document.file_name == "Factura_F001-123.pdf"
    assert folders.files_in(str(folder_id)) == {"Factura_F001-123.pdf": b"%PDF"}
    assert (await expenses.get(conn, expense.id)).invoice_state == "filed"  # type: ignore[union-attr]


async def test_file_document_invoice_when_drive_fails_stays_missing(
    conn: Conn, env: ExpensesEnv, folders: FakeFolders
) -> None:
    """R-G11: no invoice is filed unless its PDF is in the folder."""
    expense = await _create(conn, env)
    folders.fail("put_file")
    with pytest.raises(api.StorageUnavailable):
        await api.file_document(
            conn, GASTOS, env, person="ana", expense_id=expense.id, kind="invoice", label=None,
            data=b"%PDF", ext="pdf", mime="application/pdf", invoice=INVOICE, now=NOW,
        )  # fmt: skip
    assert (await expenses.get(conn, expense.id)).invoice_state == "missing"  # type: ignore[union-attr]


async def test_file_document_guia_goes_under_guias(
    conn: Conn, env: ExpensesEnv, folders: FakeFolders
) -> None:
    """R-G10: a guía is saved under Guias/ as Guia_01.pdf."""
    expense = await _create(conn, env)
    document = await api.file_document(
        conn, GASTOS, env, person="ana", expense_id=expense.id, kind="guia", label=None,
        data=b"g", ext="pdf", mime="application/pdf", invoice=None, now=NOW,
    )  # fmt: skip
    folder_id = (await expenses.get(conn, expense.id)).folder_id  # type: ignore[union-attr]
    guias = await folders.child(str(folder_id), "Guias")
    assert guias is not None
    assert document.file_name == "Guia_01.pdf"
    assert folders.files_in(guias.id) == {"Guia_01.pdf": b"g"}


async def test_get_expense_hides_other_creators(conn: Conn, env: ExpensesEnv) -> None:
    """R-G23: another gastos person sees none; the owner sees it."""
    expense = await _create(conn, env)
    assert await api.get_expense(conn, GASTOS, person="luis", expense_id=expense.id, now=NOW) is None
    seen = await api.get_expense(conn, {"admin"}, person="yo", expense_id=expense.id, now=NOW)
    assert seen is not None
    assert seen.id == expense.id


async def test_open_expenses_lists_only_the_persons_own(conn: Conn, env: ExpensesEnv) -> None:
    """R-G3, R-G23: ana's list holds her pending expenses, not luis's."""
    mine = await _create(conn, env)
    await _create(conn, env, person="luis")
    rows = await api.open_expenses(conn, GASTOS, person="ana", now=NOW)
    assert [row.expense_id for row in rows] == [mine.id]
