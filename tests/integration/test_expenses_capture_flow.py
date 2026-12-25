"""R-G57 to R-G59, R-G20: a captured company receipt, from the registered task to its expense, on fakes.

The worked example: the factura FF02-2830 of 112.80, paid on 29/10/2026 with a bank line of 115.80. The
task the module registers takes it, the owner answers its questions in the chat, and the rest of Gastos
(the sync, the daily run, the monthly check, a hand attachment and a reimbursement claim) then treats
the document as filed.
"""

from __future__ import annotations

import copy
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    DB_PERSON,
    OWNER,
    CatalogChat,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import category_id, clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeReader, FakeSheet
from integration.test_expenses_after import Pool, _World
from integration.test_live_run_expenses import _At
from invoicebot.channels.base import OutboundMessage
from invoicebot.extract.fields import Field, Reading
from invoicebot.kernel import capture_lookup
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import ReadReceipt
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.bank import store as bank_store
from invoicebot.modules.bank.lines import Line, Read
from invoicebot.modules.expenses import expenses, month_check
from invoicebot.modules.expenses.records import BookRow, Expense, NewExpense
from invoicebot.modules.receipts import claims
from invoicebot.pipeline.chat_docs import keep_documents
from invoicebot.states import DONE
from invoicebot.store.invoices import create_invoice, save_reading, set_state

pytestmark = pytest.mark.asyncio(loop_scope="session")

FACTORIES = {name: AVAILABLE[name] for name in ("admin", "catalog", "expenses", "receipts")}
ACCOUNT = {"code": "BA-PEN", "name": "Banco A", "currency": "PEN", "sheet_code": "BA S/"}
#: The tasks run in December, when October's statement is in.
NOW = datetime(2026, 12, 2, 15, 0, tzinfo=UTC)
#: Whose capture invoices the receipts are; nobody chats as it.
CAPTURER = "capture-flow-test"
RUC = "20000000001"
ISSUER = "RESTAURANTE EJEMPLO SAC"
VENDOR = "Restaurante Ejemplo"
DOC = "FF02-2830"
TOTAL = Decimal("112.80")
PAID = Decimal("115.80")
ISSUED = date(2026, 10, 29)
LINE_KEY = ("BA-PEN", 2026, 10, 1)
MONTH = "root/2026/10/Compras - Pagos"
FOLDER = f"09_{VENDOR}"
CONCEPT = f"({FOLDER}) -- {DOC} [+3 DE PROPINA]"
BOOK = ("book-sheet-id", "2026")
#: A scan: the reader gives no text for it, so the currency comes from the bank line.
PDF = b"%PDF-1.4 a scan of the receipt"
#: What the owner would be told if Gastos lost track of the row, or asked about the bank line again.
ROW_TROUBLE = {"GA-021", "GA-022", "GA-580"}
SEARCH = {"GA-019", "GA-020"}


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> AsyncIterator[None]:
    """Expenses point at catalog parties, so they go before and after each test."""

    async def wipe() -> None:
        async with db_pool.connection() as conn:
            await clear_expenses(conn)
            await conn.execute(
                "DELETE FROM files WHERE invoice_id IN (SELECT id FROM invoices WHERE profile_id = %s)",
                (CAPTURER,),
            )
            await conn.execute("DELETE FROM invoices WHERE profile_id = %s", (CAPTURER,))

    await wipe()
    yield
    await wipe()


async def _no_release(conn: AsyncConnection[Any], invoice_id: int) -> None:
    """The receipts module's way to hand a refused photo back to capture; no test here refuses one."""


@dataclass
class _Company:
    """One Drive, one book and the owner's chat; the tasks run are the ones the built module registers."""

    pool: Pool
    tmp_path: Path
    folders: FakeFolders = field(default_factory=lambda: FakeFolders("root"))
    sheet: FakeSheet = field(default_factory=FakeSheet)
    chat: CatalogChat = field(init=False)

    def __post_init__(self) -> None:
        deps = ModuleDeps(
            sunat=catalog_fake_sunat(),
            company_ruc=COMPANY_RUC,
            folders=self.folders,
            sheets=self.sheet,
            reader=FakeReader({}),
            media=FakeMedia(),
            data_dir=self.tmp_path,
            receipt_release=_no_release,
        )
        self.chat = CatalogChat(
            self.pool, self.tmp_path, "telegram", factories=FACTORIES, deps=deps, sender=OWNER
        )
        self.chat.erp_modules = {"expenses": SETTINGS, "receipts": {}, "bank": {"accounts": [ACCOUNT]}}

    async def task(self, key: str) -> list[OutboundMessage]:
        """Run the expenses task registered as ``key`` with the clock at ``NOW``; return what it queued."""
        module = await self.chat.module("expenses")
        [found] = [each for each in (*module.daily, *module.periodic) if each.key == key]
        jobs = _World(self.pool, self.tmp_path, self.folders, self.sheet)
        return await jobs.run(self.chat, lambda task: found.run(_At(task, NOW)))

    async def october(self) -> None:
        """Eight folders made by hand, and October's statement with the payment answered as an expense."""
        for nn in range(1, 9):
            self.folders.mkdir(f"{MONTH}/{nn:02d}_A mano {nn}")
        line = Line(ISSUED, "COMPRA POS RESTAURANTE", "out", PAID)
        read = Read(lines=(line,), total_in=Decimal("0.00"), total_out=PAID, closing=-PAID)
        async with self.pool.connection() as conn:
            await bank_store.record_statement(
                conn,
                account_code="BA-PEN",
                year=2026,
                month=10,
                file_id="BA-PEN-10",
                file_name="2026-10.pdf",
                total_in=read.total_in,
                total_out=read.total_out,
                closing_balance=read.closing,
                filed_by=OWNER,
            )
            assert await bank_store.save_lines(conn, "BA-PEN", 2026, 10, read)
            assert await bank_store.save_matches(conn, "BA-PEN", 2026, 10, {})
            assert await bank_api.answer_line(conn, LINE_KEY, "expense")

    async def receipt(self, numero: str) -> int:
        """Create a delivered factura FF02-``numero`` of the issuer, as capture stores it, with its PDF."""
        values = {
            "ruc_emisor": RUC,
            "tipo": "01",
            "serie": "FF02",
            "numero": numero,
            "fecha_emision": ISSUED.isoformat(),
            "total": str(TOTAL),
            "num_doc_adq": COMPANY_RUC,
            "nombre_emisor": ISSUER,
        }
        fields = {name: Field(value=value, source="qr", confidence=1.0) for name, value in values.items()}
        async with self.pool.connection() as conn:
            invoice_id = await create_invoice(conn, CAPTURER, "telegram")
            await save_reading(conn, invoice_id, Reading(fields=fields, document_url=None))
            await set_state(conn, invoice_id, DONE)
        keep_documents(self.tmp_path, invoice_id, [("factura.pdf", PDF)])
        return invoice_id

    async def rows(self, sql: str, *params: object) -> list[tuple[Any, ...]]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(sql, params)  # type: ignore[arg-type]  # fixed test queries
            return await cur.fetchall()

    async def expenses(self) -> list[Expense]:
        """Return every expense, oldest first."""
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT id FROM expenses_expenses ORDER BY id")
            found = [await expenses.get(conn, int(row[0])) for row in await cur.fetchall()]
        return [expense for expense in found if expense is not None]

    async def book_rows(self) -> list[BookRow]:
        """Return the book rows of every expense."""
        async with self.pool.connection() as conn:
            return [row for each in await self.expenses() for row in await expenses.book_rows(conn, each.id)]

    async def other_expense(self) -> Expense:
        """Open a second expense of the vendor in October, with no payment and no invoice."""
        async with self.pool.connection() as conn:
            [(party,)] = await self.rows("SELECT id FROM catalog_parties WHERE ruc = %s", RUC)
            category = await category_id(conn, "Combustible")
            new = NewExpense(2026, 10, range(1, 10), party, VENDOR, category, True, None)
            return await expenses.open_expense(
                conn, new, actor=OWNER, now=datetime(2026, 10, 30, 15, 0, tzinfo=UTC)
            )


def _rules(sent: list[Any]) -> list[str | None]:
    return [message.rule_id for message in sent]


def _button(sent: list[Any], title: str) -> str:
    return next(button.id for button in sent[-1].buttons if button.title == title)


@dataclass(frozen=True)
class _Walk:
    """What the worked example said on its way, and what it left."""

    before: list[OutboundMessage]
    invoice_id: int
    asked: list[OutboundMessage]
    category: Replies
    name: Replies
    opened: Replies
    expense: Expense


async def _walk(company: _Company) -> _Walk:
    """Play the worked example: the task's first run, the receipt, the question and the three answers."""
    await company.october()
    await company.receipt("2829")
    before = await company.task("capture")
    invoice_id = await company.receipt("2830")

    asked = await company.task("capture")
    category = await company.chat.press(_button(asked, "Sí, con propina"))
    name = await company.chat.press(
        next(b.id for b in category[-1].buttons if b.id.startswith("gas_capcat_"))
    )
    opened = await company.chat.press(_button(name, "Usar ese nombre"))

    [expense] = await company.expenses()
    return _Walk(before, invoice_id, asked, category, name, opened, expense)


async def test_a_receipt_from_before_the_first_run_is_never_taken(db_pool: Pool, tmp_path: Path) -> None:
    """R-G57: the first run only sets the start; an earlier factura gets no row and no message."""
    company = _Company(db_pool, tmp_path)

    walk = await _walk(company)

    assert walk.before == []
    assert await company.rows("SELECT capture_id FROM expenses_captured") == [(walk.invoice_id,)]
    assert await company.task("capture") == []


async def test_one_tap_a_category_and_a_name_open_the_expense(db_pool: Pool, tmp_path: Path) -> None:
    """R-G58, R-G59: expense 09 of October with its PDF, one row of 115.80 with the tip, the line linked."""
    company = _Company(db_pool, tmp_path)

    walk = await _walk(company)

    assert (_rules(walk.asked), walk.asked[0].profile_id) == (["GA-613"], OWNER)
    assert [button.title for button in walk.asked[0].buttons] == [
        "Sí, con propina",
        "No es ese pago",
        "Después",
    ]
    assert (_rules(walk.category), _rules(walk.name)) == (["GA-007"], ["GA-614"])
    assert set(_rules(walk.opened)) == {"GA-617"}
    expense = walk.expense
    assert (expense.number, expense.folder_name) == ("G-2026-10-09", FOLDER)
    assert (expense.invoice_state, expense.invoice_doc, expense.tip) == ("filed", DOC, Decimal("3.00"))
    assert company.folders.files_in(company.folders.mkdir(f"{MONTH}/{FOLDER}")) == {f"Factura_{DOC}.pdf": PDF}
    [row] = await company.book_rows()
    assert (row.row_date, row.out_pen, row.concept, row.state) == (ISSUED, PAID, CONCEPT, "present")
    assert row.sheet_row is not None
    written = company.sheet.grid[BOOK][row.sheet_row]
    assert written[:3] == ["BA S/", "29/10/2026", CONCEPT]
    assert await company.rows(
        "SELECT book_row_id FROM bank_lines WHERE account_code = %s AND year = %s AND month = %s AND nn = %s",
        *LINE_KEY,
    ) == [(row.id,)]
    card = await company.chat.press(f"gas_card_{expense.id}")
    assert "(pagado)" in card[-1].text
    assert await company.rows("SELECT state FROM expenses_captured") == [("done",)]


async def test_the_sync_and_the_daily_run_leave_the_opened_expense_alone(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G57: no row changes, no GA-021, GA-022 or line question, and October does not call it overpaid."""
    company = _Company(db_pool, tmp_path)
    walk = await _walk(company)
    rows, book = await company.book_rows(), copy.deepcopy(company.sheet.grid[BOOK])

    synced = await company.task("sync")
    daily = await company.task("daily")
    captured = await company.task("capture")

    assert not ROW_TROUBLE & set(_rules([*synced, *daily]))
    assert captured == []
    assert await company.book_rows() == rows
    assert company.sheet.grid[BOOK] == book
    erp = ErpConfig(enabled=("expenses",), modules={"expenses": SETTINGS})
    async with db_pool.connection() as conn:
        found = await month_check.run(conn, erp, "root", company.folders.children, 2026, 10)
    assert found.overpaid == ()
    assert FOLDER not in found.unpaid
    assert await company.expenses() == [walk.expense]


async def test_the_same_pdf_attached_by_hand_to_another_expense_is_refused(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G57: FF02-2830 typed for a second expense of the vendor answers GA-055 and files nothing."""
    company = _Company(db_pool, tmp_path)
    await _walk(company)
    other = await company.other_expense()
    await company.chat.press(f"gas_attach_{other.id}")
    await company.chat.choose("gas_kind_invoice")
    await company.chat.send_file("scan.pdf", "application/pdf", PDF)

    await company.chat.send(DOC)
    refused = await company.chat.send(str(TOTAL))

    assert _rules(refused) == ["GA-055", "GA-012"]
    assert [each.invoice_state for each in await company.expenses()] == ["filed", "missing"]


async def test_the_daily_search_does_not_offer_the_filed_receipt_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-G20: another open expense of the vendor with no invoice is neither offered nor given FF02-2830."""
    company = _Company(db_pool, tmp_path)
    walk = await _walk(company)
    await company.other_expense()
    pdf = tmp_path / "delivered.pdf"
    pdf.write_bytes(PDF)
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO files (invoice_id, kind, local_path, sha256, size) VALUES (%s, 'pdf', %s, 'x', 1)",
            (walk.invoice_id, str(pdf)),
        )

        still_delivered = await capture_lookup.delivered(conn, RUC, ISSUED)

    daily = await company.task("daily")

    assert [each.doc for each in still_delivered] == [DOC]  # capture still has it to offer
    assert not SEARCH & set(_rules(daily))
    assert [each.invoice_state for each in await company.expenses()] == ["filed", "missing"]


async def test_a_reimbursement_claim_of_the_same_document_is_refused(db_pool: Pool, tmp_path: Path) -> None:
    """R-G57: a claim whose number is written 2830, as capture stores it, opens no second expense."""
    company = _Company(db_pool, tmp_path)
    await _walk(company)
    (tmp_path / "receipts").mkdir(exist_ok=True)
    (tmp_path / "receipts" / "claim.jpg").write_bytes(b"synthetic")
    async with db_pool.connection() as conn:
        photo = await create_invoice(conn, CAPTURER, "telegram")
        receipt = ReadReceipt(
            invoice_id=photo,
            sender=DB_PERSON,
            ruc=RUC,
            tipo="01",
            serie="FF02",
            numero="2830",
            vendor=ISSUER,
            total=TOTAL,
            currency="PEN",
            sha256="digest-claim",
            file_name="claim.jpg",
            mime="image/jpeg",
            seen_in_capture=False,
        )
        await claims.add(conn, receipt)
    [(claim_id,)] = await company.rows("SELECT id FROM receipts_claims WHERE invoice_id = %s", photo)
    async with db_pool.connection() as conn:
        await claims.set_paid(conn, claim_id, True)
        await claims.submit(conn, claim_id, "Almuerzo")

    asked = await company.chat.press(f"rc_ok_{claim_id}")
    refused = await company.chat.press(
        next(b.id for sent in asked for b in sent.buttons if b.id.startswith("rc_cat_"))
    )

    assert _rules(refused) == ["RC-016"]
    assert len(await company.expenses()) == 1
    assert await company.rows("SELECT state FROM receipts_claims") == [("pending",)]
