"""R-I10, R-I12: a mail's files filed on an expense through the expenses door."""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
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
from integration.expenses_fakes import SETTINGS as SECTION
from integration.expenses_fakes import FakeFolders, FakeSheet
from invoicebot.kernel.files import FileText, MediaFile
from invoicebot.modules.expenses import api, expenses, mail_filing
from invoicebot.modules.expenses.records import ExpensesEnv
from invoicebot.modules.expenses.settings import ExpenseSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
Conn = AsyncConnection[Any]

NOW = datetime(2026, 11, 14, 15, 0, tzinfo=UTC)
GASTOS = {"gastos"}
RUC = "20000000001"
XML = FileText("", doc="F001-123", total=Decimal("1200.00"), currency="PEN", issuer=RUC, kind="factura")
PDF_FILE = MediaFile(b"%PDF-1.4 invoice", "application/octet-stream", "F001-123.pdf")
XML_FILE = MediaFile(b"<Invoice/>", "text/xml", "F001-123.xml")


class _Reader:
    """An XML says what the test gives it; any other file says nothing."""

    def __init__(self, xml: FileText) -> None:
        self.xml = xml

    async def read(self, file: MediaFile) -> FileText:
        return self.xml if file.mime == "application/xml" else FileText("")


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


def _env(tmp_path: Path, xml: FileText = XML) -> ExpensesEnv:
    folders = FakeFolders()
    folders.mkdir("root/2026/11/Compras - Pagos")
    return ExpensesEnv(
        folders,
        FakeSheet(),
        ExpenseSettings.model_validate(SECTION),
        tmp_path,
        ZoneInfo("America/Lima"),
        asyncio.Lock(),
        asyncio.Lock(),
        reader=_Reader(xml),
    )


async def _expense(conn: Conn, env: ExpensesEnv, *, ruc: str | None = RUC) -> int:
    party = await add_party(conn, "Grifo Sur")
    await conn.execute("UPDATE catalog_parties SET ruc = %s WHERE id = %s", (ruc, party))
    expense, _ = await api.create_expense(
        conn,
        GASTOS,
        env,
        person="ana",
        opened_at=NOW,
        party_id=party,
        short_name="Grifo Sur",
        category_id=await category_id(conn, "Combustible"),
        now=NOW,
    )
    return expense.id


async def _file(
    conn: Conn, env: ExpensesEnv, expense_id: int, *files: MediaFile, as_invoice: bool = True
) -> api.MailFiled:
    return await api.file_mail(
        conn,
        GASTOS,
        env,
        person="ana",
        expense_id=expense_id,
        files=files,
        as_invoice=as_invoice,
        now=NOW,
    )


async def _state(conn: Conn, expense_id: int) -> str:
    expense = await expenses.get(conn, expense_id)
    assert expense is not None
    return expense.invoice_state


async def test_file_mail_asked_and_readable_files_the_invoice_first(conn: Conn, tmp_path: Path) -> None:
    """R-I12: the PDF an XML describes is the invoice, whatever the order; the XML is another document."""
    env = _env(tmp_path)
    expense_id = await _expense(conn, env)

    filed = await _file(conn, env, expense_id, XML_FILE, PDF_FILE)

    assert filed.invoice
    assert len(filed.saved) == 2
    assert filed.saved[0].endswith(".pdf")
    assert "F001-123" in filed.saved[0]
    assert filed.skipped == ()
    assert await _state(conn, expense_id) == "filed"


async def test_file_mail_not_asked_files_every_file_as_other(conn: Conn, tmp_path: Path) -> None:
    """R-I12: nothing is the invoice unless the admin says so."""
    env = _env(tmp_path)
    expense_id = await _expense(conn, env)

    filed = await _file(conn, env, expense_id, PDF_FILE, XML_FILE, as_invoice=False)

    assert not filed.invoice
    assert len(filed.saved) == 2
    assert await _state(conn, expense_id) == "missing"


@pytest.mark.parametrize(
    "xml",
    [
        FileText("", doc="F001-123", issuer=RUC, kind="factura"),
        FileText("", doc="F001-123", total=Decimal(5), currency="PEN", issuer="20999999999", kind="factura"),
    ],
    ids=["no-total", "another-issuer"],
)
async def test_file_mail_unreadable_invoice_is_filed_as_other(
    conn: Conn, tmp_path: Path, xml: FileText
) -> None:
    """R-I12: without number, total and currency of the vendor's XML the invoice stays to be attached."""
    env = _env(tmp_path, xml)
    expense_id = await _expense(conn, env)

    filed = await _file(conn, env, expense_id, PDF_FILE, XML_FILE)

    assert not filed.invoice
    assert len(filed.saved) == 2
    assert await _state(conn, expense_id) == "missing"


async def test_file_mail_number_on_another_expense_is_not_filed_twice(conn: Conn, tmp_path: Path) -> None:
    """R-I12: a vendor's number that another expense holds is filed as another document."""
    env = _env(tmp_path)
    first = await _expense(conn, env, ruc=None)
    await _file(conn, env, first, PDF_FILE, XML_FILE)
    party = await expenses.get(conn, first)
    assert party is not None
    second, _ = await api.create_expense(
        conn,
        GASTOS,
        env,
        person="ana",
        opened_at=NOW,
        party_id=party.party_id,
        short_name="Grifo Sur",
        category_id=party.category_id,
        now=NOW,
    )

    filed = await _file(conn, env, second.id, PDF_FILE, XML_FILE)

    assert not filed.invoice


async def test_file_mail_skips_other_types_and_oversize_files(conn: Conn, tmp_path: Path) -> None:
    """R-I10: the bytes decide the type; a file over the limit is left out and named."""
    env = _env(tmp_path)
    expense_id = await _expense(conn, env)
    program = MediaFile(b"MZ\x90", "application/pdf", "factura.pdf")
    huge = MediaFile(b"%PDF-" + b"0" * mail_filing.MAX_BYTES, "application/pdf", "grande.pdf")

    filed = await _file(conn, env, expense_id, program, huge, as_invoice=True)

    assert filed == api.MailFiled((), False, ("factura.pdf", "grande.pdf"))


async def test_file_mail_two_files_of_one_name_keep_both(conn: Conn, tmp_path: Path) -> None:
    """R-I10: two attachments with the same name are two documents, and a path in a name stays a name."""
    env = _env(tmp_path)
    expense_id = await _expense(conn, env)
    one = MediaFile(b"%PDF-1", "application/pdf", "../../guia.pdf")
    two = MediaFile(b"%PDF-2", "application/pdf", "guia.pdf")

    filed = await _file(conn, env, expense_id, one, two, as_invoice=False)

    assert len(set(filed.saved)) == 2
    assert all("/" not in name for name in filed.saved)


async def test_file_mail_without_the_area_is_denied(conn: Conn, tmp_path: Path) -> None:
    """R-G23: a person who may not change the expense files nothing."""
    env = _env(tmp_path)
    expense_id = await _expense(conn, env)

    with pytest.raises(api.ExpensesDenied):
        await api.file_mail(
            conn,
            {"ventas"},
            env,
            person="eva",
            expense_id=expense_id,
            files=[PDF_FILE],
            as_invoice=False,
            now=NOW,
        )
