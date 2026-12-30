"""R-G57 to R-G59, R-G20, R-G62, R-G63: a captured company receipt, from the task to its expense, on fakes.

The worked example: the factura FF02-2830 of 112.80, paid on 29/10/2026 with a bank line of 115.80. The
task the module registers takes it, the owner answers its questions in the chat, and the rest of Gastos
(the sync, the daily run, the monthly check, a hand attachment and a reimbursement claim) then treats
the document as filed. The same factura with no bank line is opened on a person's word that it was paid
in cash (R-G62), or is put on the vendor's expense that waits for its invoice (R-G63).

The last tests are phase 3's worked examples, end to end: a new vendor's boleta paid in cash, and a
factura whose expense was written with "/gastos" before it arrived.
"""

from __future__ import annotations

import copy
from collections.abc import AsyncIterator
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import pytest_asyncio
from psycopg import AsyncConnection

from integration import expenses_pick_screens  # noqa: F401  importing it registers the tests' screens
from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    DB_CHATTER,
    DB_PERSON,
    OWNER,
    CatalogChat,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import add_party, category_id, clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeReader, FakeSheet
from integration.test_expenses_after import Pool, _World
from integration.test_live_run_expenses import _At, _pick_category
from invoicebot.channels.base import OutboundMessage
from invoicebot.extract.fields import Field, Reading
from invoicebot.kernel import capture_lookup
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.files import FileText
from invoicebot.kernel.registry import ReadReceipt
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.bank import store as bank_store
from invoicebot.modules.bank.lines import Line, Read
from invoicebot.modules.expenses import (
    after,
    capture_pick,
    capture_store,
    expenses,
    month_check,
    screens_captured,
)
from invoicebot.modules.expenses.capture_store import Captured
from invoicebot.modules.expenses.records import BookRow, Expense, NewExpense, Payment
from invoicebot.modules.expenses.settings import CASH_CODE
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
#: When the expense that waits was opened: R-G20's days before it take in the receipt's date.
OPENED_AT = datetime(2026, 9, 30, 15, 0, tzinfo=UTC)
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
#: The sheet row of a payment typed by hand, and how GA-617 names a cash payment of the receipt.
HAND_ROW = 7
CASH_PAID = "Pago: Efectivo el 29/10/2026: S/ 112.80. "
SOLES, DOLLARS = "Efectivo en soles", "Efectivo en dólares"
BANK, BANK_SOLES = "Pagada por el banco", "Banco en soles"
HOME = ["GA-001"]
ATTACH, OTHER = "Sí, adjuntarla", "No, es otro gasto"
#: The last button of every text about a receipt with no expense yet (R-G68).
DROP = "No es un gasto"
#: The "Después" of a first question sent before R-G68 took it off: the id ``later_button`` builds.
LATER_BEFORE = "gas_caplater"
BOLETA = "B001-457"
#: PDFs with text: the reader gives each the number and the total in soles, so its currency is read.
PDF_SOLES = b"%PDF-1.4 the factura, with its text"
PDF_BOLETA = b"%PDF-1.4 the boleta, with its text"
#: The proof of a transfer of the total to the vendor, as "Nuevo gasto" reads it.
PROOF = b"synthetic proof of a transfer"


def _pdf_text(title: str, number: str) -> FileText:
    """The text of a receipt of the issuer, made out to the company, for S/ 112.80."""
    return FileText(f"{title} {number}\nRUC {RUC}\nCliente RUC {COMPANY_RUC}\nImporte Total: S/ {TOTAL}")


TEXTS = {
    PDF_SOLES: _pdf_text("FACTURA ELECTRÓNICA", "FF02-0002830"),
    PDF_BOLETA: _pdf_text("BOLETA DE VENTA ELECTRÓNICA", "B001-0000457"),
    PROOF: FileText(f"Monto: S/ {TOTAL}\nFecha: {ISSUED:%d/%m/%Y}\nPara: {VENDOR.upper()}"),
}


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
    sender: str = OWNER
    chat: CatalogChat = field(init=False)
    deps: ModuleDeps = field(init=False)

    def __post_init__(self) -> None:
        self.deps = ModuleDeps(
            sunat=catalog_fake_sunat(),
            company_ruc=COMPANY_RUC,
            folders=self.folders,
            sheets=self.sheet,
            reader=FakeReader(TEXTS),
            media=FakeMedia(),
            data_dir=self.tmp_path,
            receipt_release=_no_release,
        )
        self.chat = self.chat_of(self.sender)

    def chat_of(self, sender: str) -> CatalogChat:
        """Return a chat of ``sender`` with this company: its Drive, its book and its settings."""
        chat = CatalogChat(
            self.pool, self.tmp_path, "telegram", factories=FACTORIES, deps=self.deps, sender=sender
        )
        chat.erp_modules = {"expenses": SETTINGS, "receipts": {}, "bank": {"accounts": [ACCOUNT]}}
        return chat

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
        await self.statement(10, Line(ISSUED, "COMPRA POS RESTAURANTE", "out", PAID))
        async with self.pool.connection() as conn:
            assert await bank_api.answer_line(conn, LINE_KEY, "expense")

    async def statement(self, month: int, *lines: Line, code: str = "BA-PEN") -> None:
        """File the account's statement of that month of 2026 with ``lines``, matched to nothing."""
        total_out = sum((line.amount for line in lines), Decimal("0.00"))
        read = Read(lines=lines, total_in=Decimal("0.00"), total_out=total_out, closing=-total_out)
        async with self.pool.connection() as conn:
            await bank_store.record_statement(
                conn,
                account_code=code,
                year=2026,
                month=month,
                file_id=f"{code}-{month}",
                file_name=f"{code}-2026-{month}.pdf",
                total_in=read.total_in,
                total_out=read.total_out,
                closing_balance=read.closing,
                filed_by=OWNER,
            )
            assert await bank_store.save_lines(conn, code, 2026, month, read)
            assert await bank_store.save_matches(conn, code, 2026, month, {})

    async def receipt(self, numero: str, *, boleta: bool = False, pdf: bytes = PDF) -> int:
        """Create a delivered factura FF02-``numero`` of the issuer, as capture stores it, with its PDF.

        With ``boleta`` it is the boleta B001-``numero``.
        """
        values = {
            "ruc_emisor": RUC,
            "tipo": "03" if boleta else "01",
            "serie": "B001" if boleta else "FF02",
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
        keep_documents(self.tmp_path, invoice_id, [("factura.pdf", pdf)])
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

    async def payments(self, expense: Expense) -> list[Payment]:
        async with self.pool.connection() as conn:
            return await expenses.payments(conn, expense.id)

    async def captured(self, invoice_id: int) -> Captured:
        async with self.pool.connection() as conn:
            row = await capture_store.get(conn, invoice_id)
        assert row is not None
        return row

    async def change(self, invoice_id: int, **changes: Any) -> Captured:
        """Save the receipt's row with ``changes``, as another run or tap would leave it; return it."""
        changed = replace(await self.captured(invoice_id), **changes)
        async with self.pool.connection() as conn:
            await capture_store.save(conn, changed)
        return changed

    async def vendor(self) -> None:
        """Add the issuer to the catalog, with a filed expense of September that gives its usual category."""
        async with self.pool.connection() as conn:
            party = await add_party(conn, VENDOR, ruc=RUC)
            await conn.execute(
                "INSERT INTO expenses_expenses (number, year, month, nn, party_id, category_id, folder_name, "
                "invoice_state, invoice_doc, invoice_file_id, created_by, created_at) VALUES "
                "('G-2026-09-01', 2026, 9, 1, %s, %s, '01_Antes', 'filed', 'F001-1', 'file-id', %s, now())",
                (party, await category_id(conn, "Combustible"), OWNER),
            )

    async def awaiting(self, paid: Decimal | None = None, *, created_by: str = OWNER, nn: int = 3) -> int:
        """Add an expense of the issuer, of September, whose invoice is missing, with ``paid`` paid on it.

        The first one adds the issuer to the catalog. Returns its id.
        """
        async with self.pool.connection() as conn:
            known = await self.rows("SELECT id FROM catalog_parties WHERE ruc = %s", RUC)
            party = known[0][0] if known else await add_party(conn, VENDOR, ruc=RUC)
            cur = await conn.execute(
                "INSERT INTO expenses_expenses (number, year, month, nn, party_id, category_id, folder_name, "
                "invoice_state, created_by, created_at) "
                "VALUES (%s, 2026, 9, %s, %s, %s, %s, 'missing', %s, %s) RETURNING id",
                (
                    f"G-2026-09-{nn:02d}",
                    nn,
                    party,
                    await category_id(conn, "Combustible"),
                    f"{nn:02d}_Espera",
                    created_by,
                    OPENED_AT,
                ),
            )
            found = await cur.fetchone()
            assert found is not None
            if paid is not None:
                await conn.execute(
                    "INSERT INTO expenses_payments (expense_id, account_code, paid_on, amount, currency, "
                    "direction, created_by, created_at) "
                    "VALUES (%s, 'BA-PEN', %s, %s, 'PEN', 'out', %s, now())",
                    (found[0], ISSUED, paid, OWNER),
                )
        return int(found[0])

    async def expense(self, expense_id: int) -> Expense:
        async with self.pool.connection() as conn:
            found = await expenses.get(conn, expense_id)
        assert found is not None
        return found

    async def sent_to(self, rule_id: str) -> list[str]:
        """Return who was sent the text ``rule_id`` in this test, in the order it was queued."""
        queued = [OutboundMessage.model_validate(row[0]) for row in await self.rows(_OUTBOX)]
        return [message.profile_id for message in queued if message.rule_id == rule_id]

    async def hand_row(self) -> None:
        """Type a payment of the receipt's total in the book, on the receipt's date; the sync reads it."""
        self.sheet.seed(*BOOK, HAND_ROW, ["BA S/", "29/10/2026", "Almuerzo", None, TOTAL, None, None])
        await self.task("sync")

    async def other_expense(self) -> Expense:
        """Open a second expense of the vendor in October, with no payment and no invoice."""
        async with self.pool.connection() as conn:
            [(party,)] = await self.rows("SELECT id FROM catalog_parties WHERE ruc = %s", RUC)
            category = await category_id(conn, "Combustible")
            new = NewExpense(2026, 10, range(1, 10), party, VENDOR, category, True, None)
            return await expenses.open_expense(
                conn, new, actor=OWNER, now=datetime(2026, 10, 30, 15, 0, tzinfo=UTC)
            )


_OUTBOX = "SELECT payload_json FROM outbox ORDER BY id"


def _rules(sent: list[Any]) -> list[str | None]:
    return [message.rule_id for message in sent]


def _button(sent: list[Any], title: str) -> str:
    return next(button.id for button in sent[-1].buttons if button.title == title)


def _first_category(replies: Replies) -> str:
    return next(button.id for button in replies[-1].buttons if button.id.startswith("gas_capcat_"))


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
    name = await company.chat.press(_first_category(category))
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
    """R-G58, R-G59, R-G68: expense 09 of October with its PDF, one row of 115.80 with the tip, the line
    linked; the question's third button is "No es un gasto"."""
    company = _Company(db_pool, tmp_path)

    walk = await _walk(company)

    assert (_rules(walk.asked), walk.asked[0].profile_id) == (["GA-613"], OWNER)
    assert [button.title for button in walk.asked[0].buttons] == [
        "Sí, con propina",
        "No es ese pago",
        DROP,
    ]
    assert (_rules(walk.category), _rules(walk.name)) == (["GA-661"], ["GA-614"])
    assert set(_rules(walk.opened)) == {"GA-617", "GA-664"}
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


async def test_the_despues_of_a_first_question_sent_before_still_answers(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G60, R-G68: the first question has no "Después" now; the button of one sent before still answers
    GA-601 and leaves the receipt asked, and the category question still carries it."""
    company = _Company(db_pool, tmp_path)
    await company.october()
    await company.task("capture")
    invoice_id = await company.receipt("2830")
    asked = await company.task("capture")

    later = await company.chat.press(LATER_BEFORE)
    after = await company.captured(invoice_id)
    category = await company.chat.press(_button(asked, "Sí, con propina"))

    assert "Después" not in [button.title for button in asked[0].buttons]
    assert _rules(later) == ["GA-601"]
    assert after.state == "asked"
    assert (_rules(category), category[-1].buttons[-1].title) == (["GA-661"], "Después")


async def test_the_category_question_names_the_receipt_on_every_page(db_pool: Pool, tmp_path: Path) -> None:
    """R-G60: GA-661 holds the receipt's kind, number and issuer, with "Después" last; the next page of
    categories and text written at the question ask the same."""
    company = _Company(db_pool, tmp_path)
    await company.october()
    await company.task("capture")
    await company.receipt("2830")
    asked = await company.task("capture")

    category = await company.chat.press(_button(asked, "Sí, con propina"))
    more = await company.chat.press(_button(category, "Más"))
    typed = await company.chat.send("comida")

    assert (_rules(category), category[-1].buttons[-1].title) == (["GA-661"], "Después")
    assert (_rules(more), _rules(typed)) == (["GA-661"], ["GA-661"])
    for sent in (category, more, typed):
        assert f"la factura {DOC} de {ISSUER}?" in sent[-1].text


async def test_a_category_question_opened_before_it_named_the_receipt_goes_on(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G60: a draft without the receipt, as one opened before GA-661, is asked GA-007 again, and a
    category picked from it goes on to the name."""
    company = _Company(db_pool, tmp_path)
    await company.october()
    await company.task("capture")
    await company.receipt("2830")
    asked = await company.task("capture")
    await company.chat.press(_button(asked, "Sí, con propina"))
    await company.rows(
        "UPDATE k_focus SET state = state - ARRAY['kind', 'doc', 'issuer'] WHERE profile_id = %s "
        "RETURNING profile_id",
        OWNER,
    )

    again = await company.chat.send("comida")
    name = await company.chat.press(_first_category(again))

    assert (_rules(again), _rules(name)) == (["GA-007"], ["GA-614"])


# --- A name the person writes is repeated back before it is saved (R-G60) ---

#: Two names a person writes for the new vendor, and a text that can be no name: it has parentheses.
TYPED, RETYPED, NO_NAME = "Resto Lima", "Resto Centro", "Resto (Lima)"
SAVE, USE, LATER = "Sí, guardar", "Usar ese nombre", "Después"


@dataclass(frozen=True)
class _NameAsked:
    """The worked example up to the name question: the receipt, its first question and the name question."""

    invoice_id: int
    asked: list[OutboundMessage]
    name: Replies


async def _name_asked(company: _Company, *, issuer: str = ISSUER) -> _NameAsked:
    """Play the worked example up to the name question, for a receipt whose issuer is named ``issuer``."""
    await company.october()
    await company.task("capture")
    invoice_id = await company.receipt("2830")
    asked = await company.task("capture")
    await company.change(invoice_id, issuer_name=issuer)
    category = await company.chat.press(_button(asked, "Sí, con propina"))
    return _NameAsked(invoice_id, asked, await company.chat.press(_first_category(category)))


async def _vendors(company: _Company) -> list[str]:
    """Return the short names the catalog holds for the issuer's RUC."""
    found = await company.rows("SELECT short_name FROM catalog_parties WHERE ruc = %s", RUC)
    return [name for (name,) in found]


async def test_a_written_name_is_repeated_back_and_not_saved(db_pool: Pool, tmp_path: Path) -> None:
    """R-G60: GA-659 with the issuer and the name written, "Sí, guardar" and "Después"; the catalog has
    no vendor yet and the receipt is still asked."""
    company = _Company(db_pool, tmp_path)
    at = await _name_asked(company)

    confirm = await company.chat.send(TYPED)

    assert _rules(confirm) == ["GA-659"]
    assert f'Voy a guardar a {ISSUER} como "{TYPED}".' in confirm[-1].text
    assert [button.title for button in confirm[-1].buttons] == [SAVE, LATER]
    assert await _vendors(company) == []
    assert (await company.captured(at.invoice_id)).state == "asked"


async def test_si_guardar_saves_the_written_name_and_opens_the_expense(db_pool: Pool, tmp_path: Path) -> None:
    """R-G60: the vendor is in the catalog under the name written, and the expense is opened (GA-617)."""
    company = _Company(db_pool, tmp_path)
    at = await _name_asked(company)
    confirm = await company.chat.send(TYPED)

    opened = await company.chat.press(_button(confirm, SAVE))

    assert set(_rules(opened)) == {"GA-617", "GA-664"}
    assert await _vendors(company) == [TYPED]
    [expense] = await company.expenses()
    assert expense.folder_name == f"09_{TYPED}"
    assert (await company.captured(at.invoice_id)).state == "done"


async def test_another_name_written_at_the_confirmation_is_the_one_saved(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G60: a second name is repeated back the same way, and its "Sí, guardar" saves that one."""
    company = _Company(db_pool, tmp_path)
    await _name_asked(company)
    await company.chat.send(TYPED)

    second = await company.chat.send(RETYPED)
    opened = await company.chat.press(_button(second, SAVE))

    assert _rules(second) == ["GA-659"]
    assert f'como "{RETYPED}"' in second[-1].text
    assert set(_rules(opened)) == {"GA-617", "GA-664"}
    assert await _vendors(company) == [RETYPED]


async def test_the_si_guardar_of_an_earlier_name_saves_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-G60: the button under the first name, pressed after a second was written, shows the second
    confirmation again."""
    company = _Company(db_pool, tmp_path)
    at = await _name_asked(company)
    first = await company.chat.send(TYPED)
    await company.chat.send(RETYPED)

    again = await company.chat.press(_button(first, SAVE))

    assert _rules(again) == ["GA-659"]
    assert f'como "{RETYPED}"' in again[-1].text
    assert await _vendors(company) == []
    assert (await company.captured(at.invoice_id)).state == "asked"


async def test_text_that_is_no_name_at_the_confirmation_asks_the_name_again(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G60: GA-614 again and nothing saved; the "Sí, guardar" of the name written before is then an
    old button."""
    company = _Company(db_pool, tmp_path)
    await _name_asked(company)
    confirm = await company.chat.send(TYPED)

    asked_again = await company.chat.send(NO_NAME)
    pressed = await company.chat.press(_button(confirm, SAVE))

    assert (_rules(asked_again), _rules(pressed)) == (["GA-614"], ["GA-614"])
    assert await _vendors(company) == []


async def test_a_receipt_that_lost_its_line_at_the_confirmation_gets_no_vendor(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G60: the receipt stops being asked meanwhile: "Sí, guardar" answers GA-625 and saves no vendor."""
    company = _Company(db_pool, tmp_path)
    at = await _name_asked(company)
    confirm = await company.chat.send(TYPED)
    # As a tap or a run leaves a receipt whose line went to another row.
    await company.change(at.invoice_id, state="waiting", line=None)

    reply = await company.chat.press(_button(confirm, SAVE))

    assert _rules(reply) == ["GA-625"]
    assert await _vendors(company) == []
    assert await company.expenses() == []


async def test_usar_ese_nombre_pressed_at_the_confirmation_shows_it_again(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G60: the name question's button is an old one once a name was written: GA-659 again, nothing
    saved."""
    company = _Company(db_pool, tmp_path)
    at = await _name_asked(company)
    await company.chat.send(TYPED)

    again = await company.chat.press(_button(at.name, USE))

    assert _rules(again) == ["GA-659"]
    assert f'como "{TYPED}"' in again[-1].text
    assert await _vendors(company) == []


async def test_despues_at_the_confirmation_ends_the_question(db_pool: Pool, tmp_path: Path) -> None:
    """R-G60: GA-601, nothing saved and the receipt still asked; text written next is not read as a name."""
    company = _Company(db_pool, tmp_path)
    at = await _name_asked(company)
    confirm = await company.chat.send(TYPED)

    later = await company.chat.press(_button(confirm, LATER))
    written = await company.chat.send(RETYPED)

    assert _rules(later) == ["GA-601"]
    assert not {"GA-659", "GA-614"} & set(_rules(written))
    assert await _vendors(company) == []
    assert (await company.captured(at.invoice_id)).state == "asked"


async def test_no_es_un_gasto_at_the_confirmation_drops_the_receipt(db_pool: Pool, tmp_path: Path) -> None:
    """R-G60, R-G68: the first question's button still drops the receipt; text written next is not read
    as a name."""
    company = _Company(db_pool, tmp_path)
    at = await _name_asked(company)
    await company.chat.send(TYPED)

    await company.chat.press(_button(at.asked, DROP))
    written = await company.chat.send(RETYPED)

    assert (await company.captured(at.invoice_id)).state == "dropped"
    assert not {"GA-659", "GA-614"} & set(_rules(written))
    assert await _vendors(company) == []


async def test_a_name_written_for_an_issuer_with_no_proposed_name_is_confirmed(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G60: asked GA-028, with no name to propose; the name written is repeated back, the issuer shown
    by its RUC, and "Sí, guardar" saves it."""
    company = _Company(db_pool, tmp_path)
    at = await _name_asked(company, issuer="")

    confirm = await company.chat.send(TYPED)
    opened = await company.chat.press(_button(confirm, SAVE))

    assert (_rules(at.name), _rules(confirm)) == (["GA-028"], ["GA-659"])
    assert f'Voy a guardar a {RUC} como "{TYPED}".' in confirm[-1].text
    assert set(_rules(opened)) == {"GA-617", "GA-664"}
    assert await _vendors(company) == [TYPED]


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


async def _waiting(
    company: _Company, *, statements: bool = True, currency: str | None = None
) -> tuple[int, list[OutboundMessage]]:
    """Take FF02-2830 with no bank line that pays it; return its id and what the task said of it.

    That is GA-615 with October's and November's statements in (a payment may be three days after
    29/10), else GA-623. The PDF is a scan, so a known ``currency`` is set on the row as a read PDF
    would have, and the task then says its text again, with that currency's one button.
    """
    if statements:
        await company.statement(10)
        await company.statement(11)
    await company.task("capture")
    invoice_id = await company.receipt("2830")
    told = await company.task("capture")
    if currency is not None:
        await company.change(invoice_id, currency=currency, told=None)
        told = await company.task("capture")
    return invoice_id, told


async def test_fue_en_efectivo_opens_a_known_vendors_expense_paid_in_cash(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G62, R-G68: told GA-615, whose cash button "No es un gasto" follows; one tap: the total on the
    receipt's date from the cash account, and GA-617."""
    company = _Company(db_pool, tmp_path)
    await company.vendor()
    invoice_id, told = await _waiting(company, currency="PEN")

    opened = await company.chat.press(_button(told, "Fue en efectivo"))

    assert _rules(told) == ["GA-615"]
    assert [button.title for button in told[0].buttons][-2:] == ["Fue en efectivo", DROP]
    assert set(_rules(opened)) == {"GA-617"}
    assert CASH_PAID in opened.texts_with("GA-617")[0]
    [_, expense] = await company.expenses()
    assert (expense.folder_name, expense.invoice_doc, expense.tip) == (f"01_{VENDOR}", DOC, None)
    [payment] = await company.payments(expense)
    assert (payment.account_code, payment.amount, payment.currency) == (CASH_CODE, TOTAL, "PEN")
    assert payment.paid_on == ISSUED
    [row] = await company.book_rows()
    assert (row.sheet_code, row.out_pen, row.concept) == ("Efectivo", TOTAL, f"(01_{VENDOR}) -- {DOC}")
    captured = await company.captured(invoice_id)
    assert (captured.state, captured.cash, captured.line, captured.person) == ("done", True, None, OWNER)


async def test_efectivo_en_dolares_opens_the_expense_in_dollars(db_pool: Pool, tmp_path: Path) -> None:
    """R-G62: with the currency unknown the tap says it: the expense's one payment is USD 112.80 in cash."""
    company = _Company(db_pool, tmp_path)
    await company.vendor()
    invoice_id, told = await _waiting(company)

    opened = await company.chat.press(_button(told, DOLLARS))

    assert [button.title for button in told[0].buttons][-3:] == [SOLES, DOLLARS, DROP]
    assert set(_rules(opened)) == {"GA-617"}
    [_, expense] = await company.expenses()
    [payment] = await company.payments(expense)
    assert (payment.account_code, payment.amount, payment.currency) == (CASH_CODE, TOTAL, "USD")
    [row] = await company.book_rows()
    assert (row.out_pen, row.out_usd) == (None, TOTAL)
    captured = await company.captured(invoice_id)
    assert (captured.state, captured.cash, captured.currency) == ("done", True, "USD")


async def test_a_new_vendors_cash_receipt_asks_the_category_and_the_name(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G62: the category, then the short name, as in R-G60; then the cash expense, its vendor added."""
    company = _Company(db_pool, tmp_path)
    invoice_id, told = await _waiting(company)

    category = await company.chat.press(_button(told, SOLES))
    waiting = await company.captured(invoice_id)
    name = await company.chat.press(_first_category(category))
    opened = await company.chat.press(_button(name, "Usar ese nombre"))

    assert (_rules(category), _rules(name)) == (["GA-661"], ["GA-614"])
    # The button holds nothing: until the last answer the receipt still looks for a bank line.
    assert (waiting.state, waiting.cash, waiting.person) == ("waiting", False, None)
    assert set(_rules(opened)) == {"GA-617"}
    assert await company.rows("SELECT short_name FROM catalog_parties WHERE ruc = %s", RUC) == [(VENDOR,)]
    [expense] = await company.expenses()
    [payment] = await company.payments(expense)
    assert (payment.account_code, payment.amount, payment.currency) == (CASH_CODE, TOTAL, "PEN")
    assert (await company.captured(invoice_id)).state == "done"


async def test_despues_at_the_category_leaves_the_cash_receipt_waiting(db_pool: Pool, tmp_path: Path) -> None:
    """R-G62: GA-601; the row waits and is not cash, and the first text's button starts again."""
    company = _Company(db_pool, tmp_path)
    invoice_id, told = await _waiting(company)
    before = await company.captured(invoice_id)
    category = await company.chat.press(_button(told, SOLES))

    later = await company.chat.press(_button(category, "Después"))
    after = await company.captured(invoice_id)
    again = await company.chat.press(_button(told, SOLES))

    assert _rules(later) == ["GA-601"]
    assert after == before
    assert (after.state, after.cash, after.told) == ("waiting", False, "GA-615")
    assert _rules(again) == ["GA-661"]
    assert await company.expenses() == []


async def test_a_tap_on_the_first_notice_names_the_book_row_first(db_pool: Pool, tmp_path: Path) -> None:
    """R-G62, R-G68: told GA-623 while the book has a row of 112.80: GA-627 with the cash buttons and "No
    es un gasto", then its tap opens."""
    company = _Company(db_pool, tmp_path)
    await company.vendor()
    invoice_id, told = await _waiting(company, statements=False)
    await company.hand_row()

    named = await company.chat.press(_button(told, SOLES))
    between = (await company.captured(invoice_id), len(await company.expenses()))
    opened = await company.chat.press(_button(named, SOLES))

    assert (_rules(told), _rules(named)) == (["GA-623"], ["GA-627"])
    assert f"una fila de S/ 112.80 del 29/10/2026 (fila {HAND_ROW})" in named[0].text
    assert [button.title for button in named[0].buttons] == [BANK_SOLES, SOLES, DOLLARS, DROP]
    assert (between[0].state, between[0].told, between[1]) == ("waiting", "GA-627", 1)
    assert set(_rules(opened)) == {"GA-617"}
    assert len(await company.expenses()) == 2


@pytest.mark.parametrize(
    "changes",
    [
        {"told": "GA-616"},
        {"told": "GA-631"},
        {"told": "GA-619"},
        {"state": "asked", "line": LINE_KEY, "person": OWNER},
        {"state": "ready", "line": LINE_KEY, "person": OWNER},
        {"state": "done"},
    ],
    ids=["GA-616", "GA-631", "GA-619", "asked", "ready", "done"],
)
async def test_a_cash_button_of_a_receipt_that_no_longer_waits_for_it_does_nothing(
    db_pool: Pool, tmp_path: Path, changes: dict[str, Any]
) -> None:
    """R-G62: the last text has no cash button, or the receipt has its question or its expense: the home."""
    company = _Company(db_pool, tmp_path)
    invoice_id, told = await _waiting(company)
    changed = await company.change(invoice_id, **changes)

    replies = await company.chat.press(_button(told, SOLES))

    assert _rules(replies) == HOME
    assert await company.captured(invoice_id) == changed
    assert await company.expenses() == []


async def test_another_holder_of_gastos_cannot_say_it_was_cash(db_pool: Pool, tmp_path: Path) -> None:
    """R-G62: neither the sender nor an admin: the home, and the receipt still waits."""
    company = _Company(db_pool, tmp_path, sender=DB_CHATTER)
    invoice_id, told = await _waiting(company)
    before = await company.captured(invoice_id)

    replies = await company.chat.press(_button(told, SOLES))

    assert _rules(replies) == HOME
    assert await company.captured(invoice_id) == before


async def test_the_sender_who_holds_gastos_says_it_was_cash(db_pool: Pool, tmp_path: Path) -> None:
    """R-G62: the receipt's sender, holding the area, is asked the category after the tap."""
    company = _Company(db_pool, tmp_path, sender=DB_CHATTER)
    invoice_id, told = await _waiting(company)
    await company.change(invoice_id, sender=await company.chat.ready())

    replies = await company.chat.press(_button(told, SOLES))

    assert _rules(replies) == ["GA-661"]


async def test_a_dollar_button_on_a_soles_receipt_does_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-G62: a button that names another currency than the receipt's is an old one: the home."""
    company = _Company(db_pool, tmp_path)
    invoice_id, _ = await _waiting(company, currency="PEN")
    before = await company.captured(invoice_id)

    replies = await company.chat.press(f"gas_capcash_{invoice_id}_USD")

    assert _rules(replies) == HOME
    assert await company.captured(invoice_id) == before
    assert await company.expenses() == []


async def test_a_bank_line_that_arrives_while_the_category_is_asked_wins(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G62: the task asks about the line meanwhile: the category opens nothing; that question works."""
    company = _Company(db_pool, tmp_path)
    invoice_id, told = await _waiting(company, statements=False)
    category = await company.chat.press(_button(told, SOLES))
    await company.october()
    asked = await company.task("capture")

    picked = await company.chat.press(_first_category(category))
    after = await company.captured(invoice_id)
    line = await company.chat.press(_button(asked, "Sí, con propina"))

    assert (_rules(asked), _rules(picked)) == (["GA-613"], HOME)
    assert (after.state, after.line, after.cash, after.category_id) == ("asked", LINE_KEY, False, None)
    assert await company.expenses() == []
    assert _rules(line) == ["GA-661"]


async def test_a_receipt_behind_another_question_with_its_line_in_cannot_be_said_cash(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G62: its line is in the statement but not asked about yet: the button is an old one, no cash."""
    company = _Company(db_pool, tmp_path)
    await company.task("capture")
    other = await company.receipt("2829")
    await company.task("capture")
    await company.change(other, total=Decimal("50.00"), currency="PEN", told=None)
    invoice_id, told = await _waiting(company, statements=False, currency="PEN")
    await company.statement(
        10,
        Line(ISSUED, "COMPRA POS RESTAURANTE", "out", Decimal("50.00")),
        Line(ISSUED, "COMPRA POS RESTAURANTE", "out", TOTAL),
    )
    asked = await company.task("capture")
    before = await company.captured(invoice_id)

    replies = await company.chat.press(_button(told, "Fue en efectivo"))

    assert (_rules(asked), _rules(told)) == (["GA-612"], ["GA-623"])
    assert (before.state, before.line, before.told) == ("waiting", None, "GA-623")
    assert _rules(replies) == HOME
    assert await company.captured(invoice_id) == before
    assert await company.expenses() == []
    assert await company.rows("SELECT id FROM expenses_book_rows") == []


async def test_two_lines_that_fit_make_the_cash_button_an_old_one(db_pool: Pool, tmp_path: Path) -> None:
    """R-G62, R-G64: told GA-623, then the statements come with two lines that fit: one of them may be
    its payment, so the cash button is an old one and nothing opens."""
    company = _Company(db_pool, tmp_path)
    invoice_id, told = await _waiting(company, statements=False, currency="PEN")
    line = Line(ISSUED, "COMPRA POS RESTAURANTE", "out", TOTAL)
    await company.statement(10, line, line)
    await company.statement(11)
    before = await company.captured(invoice_id)

    replies = await company.chat.press(_button(told, "Fue en efectivo"))

    assert _rules(told) == ["GA-623"]
    assert _rules(replies) == HOME
    assert await company.captured(invoice_id) == before
    assert await company.expenses() == []
    assert await company.rows("SELECT id FROM expenses_book_rows") == []


async def test_a_refused_line_asked_about_elsewhere_leaves_the_cash_button_standing(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G62, R-G58: the receipt refused its one line, now under the statement's own question: GA-615
    is told all the same and its tap opens in cash."""
    company = _Company(db_pool, tmp_path)
    await company.vendor()
    invoice_id, _ = await _waiting(company, statements=False, currency="PEN")
    # As "No es ese pago" leaves it: the line is free again and the receipt never gets it back.
    await company.change(invoice_id, refused=("BA-PEN:2026-10:1",))
    await company.statement(10, Line(ISSUED, "COMPRA POS RESTAURANTE", "out", TOTAL))
    await company.statement(11)
    async with company.pool.connection() as conn:
        await bank_api.mark_asked(conn, LINE_KEY)

    told = await company.task("capture")
    opened = await company.chat.press(_button(told, "Fue en efectivo"))

    assert _rules(told) == ["GA-615"]
    assert set(_rules(opened)) == {"GA-617"}
    [_, expense] = await company.expenses()
    [payment] = await company.payments(expense)
    assert (payment.account_code, payment.amount) == (CASH_CODE, TOTAL)
    assert (await company.captured(invoice_id)).state == "done"


async def test_a_tap_on_the_no_payment_notice_names_a_book_row_typed_since(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G62: told GA-615, then a row of 112.80 is typed: the tap answers GA-627, whose tap opens."""
    company = _Company(db_pool, tmp_path)
    await company.vendor()
    invoice_id, told = await _waiting(company, currency="PEN")
    await company.hand_row()

    named = await company.chat.press(_button(told, "Fue en efectivo"))
    between = (await company.captured(invoice_id), len(await company.expenses()))
    opened = await company.chat.press(_button(named, "Fue en efectivo"))

    assert (_rules(told), _rules(named)) == (["GA-615"], ["GA-627"])
    assert (between[0].state, between[0].told, between[1]) == ("waiting", "GA-627", 1)
    assert set(_rules(opened)) == {"GA-617"}
    assert len(await company.expenses()) == 2


async def _asked_about(
    company: _Company, paid: Decimal | None = None, *, created_by: str = OWNER
) -> tuple[int, int, list[OutboundMessage]]:
    """An expense of the vendor that waits for its invoice, then FF02-2830 in soles with no statement in.

    Return the expense's id, the receipt's, and the task's GA-631 about the two.
    """
    expense_id = await company.awaiting(paid, created_by=created_by)
    invoice_id, asked = await _waiting(company, statements=False, currency="PEN")
    return expense_id, invoice_id, asked


async def test_si_adjuntarla_files_the_receipt_on_the_expense_that_waits(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G63, R-G66: nothing paid, one tap: the invoice is on that expense, GA-019 to who tapped and its
    creator, and no tip is offered."""
    company = _Company(db_pool, tmp_path)
    # Another holder of the area created the expense: the owner is asked, and both are told.
    creator = await company.chat_of(DB_CHATTER).ready()
    expense_id, invoice_id, asked = await _asked_about(company, created_by=creator)

    filed = await company.chat.press(_button(asked, ATTACH))

    assert (_rules(asked), asked[0].profile_id) == (["GA-631"], OWNER)
    assert [button.title for button in asked[0].buttons] == [ATTACH, OTHER, DROP]
    assert set(_rules(filed)) == {"GA-019"}
    assert sorted(await company.sent_to("GA-019")) == sorted([OWNER, creator])
    assert await company.sent_to("GA-643") == []
    expense = await company.expense(expense_id)
    assert (expense.invoice_state, expense.invoice_doc) == ("filed", DOC)
    row = await company.captured(invoice_id)
    assert (row.state, row.expense_id) == ("done", expense_id)
    assert len(await company.expenses()) == 1


async def test_a_second_tap_on_si_adjuntarla_files_nothing_more(db_pool: Pool, tmp_path: Path) -> None:
    """R-G63: two taps in a row: one filing, GA-019 once for each person, and no GA-635."""
    company = _Company(db_pool, tmp_path)
    _, _, asked = await _asked_about(company)
    await company.chat.press(_button(asked, ATTACH))

    again = await company.chat.press(_button(asked, ATTACH))

    assert _rules(again) == HOME
    assert await company.sent_to("GA-019") == [OWNER]
    assert await company.sent_to("GA-635") == []


async def test_a_number_filed_on_another_expense_meanwhile_is_not_filed_twice(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G63: FF02-2830 reached another expense of the vendor after the question: GA-626, nothing filed."""
    company = _Company(db_pool, tmp_path)
    expense_id, invoice_id, asked = await _asked_about(company)
    other = await company.awaiting(nn=4)
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE expenses_expenses SET invoice_state = 'filed', invoice_doc = %s, invoice_file_id = 'x' "
            "WHERE id = %s",
            (DOC, other),
        )

    replies = await company.chat.press(_button(asked, ATTACH))

    assert _rules(replies) == ["GA-626"]
    assert (await company.expense(expense_id)).invoice_state == "missing"
    assert (await company.captured(invoice_id)).state == "waiting"


async def test_an_expense_paid_above_the_total_gets_the_invoice_and_its_tip_is_offered(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G63, R-G66: 115.80 paid for a receipt of 112.80: filed, the difference is not written as a tip,
    and who tapped is then offered the 3.00 as one, GA-643."""
    company = _Company(db_pool, tmp_path)
    expense_id, invoice_id, asked = await _asked_about(company, PAID)

    filed = await company.chat.press(_button(asked, ATTACH))

    assert (_rules(asked), _rules(filed)) == (["GA-631"], ["GA-019", "GA-643"])
    offer = filed[-1]
    assert await company.sent_to("GA-643") == [OWNER]
    assert "tiene pagado S/ 115.80" in offer.text
    assert "Si los S/ 3.00 de más son propina" in offer.text
    assert [(button.id, button.title) for button in offer.buttons] == [
        (f"gas_captip_{expense_id}_300", "Es propina")
    ]
    expense = await company.expense(expense_id)
    assert (expense.invoice_state, expense.invoice_doc, expense.tip) == ("filed", DOC, None)
    assert (await company.captured(invoice_id)).state == "done"


@pytest.mark.parametrize("title", [ATTACH, OTHER])
async def test_an_expense_that_got_its_invoice_by_hand_is_no_longer_asked_about(
    db_pool: Pool, tmp_path: Path, title: str
) -> None:
    """R-G63: the expense no longer waits, so both buttons of GA-631 are old ones: the home."""
    company = _Company(db_pool, tmp_path)
    expense_id, invoice_id, asked = await _asked_about(company)
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE expenses_expenses SET invoice_state = 'filed', invoice_doc = 'F001-9', "
            "invoice_file_id = 'x' WHERE id = %s",
            (expense_id,),
        )
    before = await company.captured(invoice_id)

    replies = await company.chat.press(_button(asked, title))

    assert _rules(replies) == HOME
    assert await company.captured(invoice_id) == before
    assert (await company.expense(expense_id)).invoice_doc == "F001-9"


async def test_drive_down_at_si_adjuntarla_says_so_and_the_button_works_again(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G63: GA-635 and the receipt still waits; the same button files it once Drive is back."""
    company = _Company(db_pool, tmp_path)
    expense_id, invoice_id, asked = await _asked_about(company)
    company.folders.fail("put_file")

    failed = await company.chat.press(_button(asked, ATTACH))
    between = (await company.captured(invoice_id), await company.expense(expense_id))
    filed = await company.chat.press(_button(asked, ATTACH))

    assert _rules(failed) == ["GA-635"]
    assert "G-2026-09-03" in failed[0].text
    assert (between[0].state, between[0].told, between[1].invoice_state) == ("waiting", "GA-631", "missing")
    assert set(_rules(filed)) == {"GA-019"}
    assert (await company.expense(expense_id)).invoice_doc == DOC


async def _filing_job(company: _Company, invoice_id: int, expense_id: int) -> tuple[_World, after.Job]:
    """Return what "Sí, adjuntarla" leaves to run after the commit, with the rows as they are now."""
    jobs = _World(company.pool, company.tmp_path, company.folders, company.sheet)
    row = await company.captured(invoice_id)
    async with company.pool.connection() as conn:
        ceiling = capture_pick.ceiling(row.total, 15)
        awaited = await capture_store.awaiting_invoice(conn, row, ceiling)
    assert awaited is not None
    assert awaited.expense_id == expense_id
    env = await jobs.env(company.chat)
    return jobs, screens_captured._attach_job(env, row, awaited, OWNER)


async def test_two_filings_of_one_tap_run_one_after_the_other_file_once(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G63: the second job finds the number on that expense: one GA-019, and no GA-635."""
    company = _Company(db_pool, tmp_path)
    expense_id, invoice_id, _ = await _asked_about(company)
    jobs, job = await _filing_job(company, invoice_id, expense_id)

    first = await jobs.run(company.chat, job)
    second = await jobs.run(company.chat, job)

    assert (_rules(first), second) == (["GA-019"], [])
    assert (await company.expense(expense_id)).invoice_doc == DOC


async def test_a_no_said_before_the_filing_runs_stops_it(db_pool: Pool, tmp_path: Path) -> None:
    """R-G63: "Sí" then "No" before the job: nothing is filed, and no GA-635 follows the GA-634."""
    company = _Company(db_pool, tmp_path)
    expense_id, invoice_id, asked = await _asked_about(company)
    jobs, job = await _filing_job(company, invoice_id, expense_id)

    answer = await company.chat.press(_button(asked, OTHER))
    filed = await jobs.run(company.chat, job)

    assert (_rules(answer), filed) == (["GA-634"], [])
    assert (await company.expense(expense_id)).invoice_state == "missing"
    row = await company.captured(invoice_id)
    assert (row.state, row.told, row.refused_expenses) == ("waiting", "GA-634", (expense_id,))


async def test_no_es_otro_gasto_frees_the_receipt_from_that_expense(db_pool: Pool, tmp_path: Path) -> None:
    """R-G63: GA-634; the expense is kept as refused, and the next run looks for the payment: GA-623."""
    company = _Company(db_pool, tmp_path)
    expense_id, invoice_id, asked = await _asked_about(company)

    answer = await company.chat.press(_button(asked, OTHER))
    refused = await company.captured(invoice_id)
    then = await company.task("capture")

    assert _rules(answer) == ["GA-634"]
    assert "no es del gasto G-2026-09-03" in answer[0].text
    assert (refused.state, refused.refused_expenses, refused.told) == ("waiting", (expense_id,), "GA-634")
    assert _rules(then) == ["GA-623"]
    assert (await company.expense(expense_id)).invoice_state == "missing"


async def _asked_about_in_dollars(company: _Company) -> tuple[int, int, list[OutboundMessage]]:
    """An expense that waits, paid S/ 375.00, then FF02-2830 as a receipt of USD 100.00, no statement in.

    Return the expense's id, the receipt's, and the task's GA-631 about the two (R-G67).
    """
    expense_id = await company.awaiting(Decimal("375.00"))
    invoice_id, _ = await _waiting(company, statements=False)
    await company.change(invoice_id, currency="USD", total=Decimal("100.00"), told=None)
    return expense_id, invoice_id, await company.task("capture")


async def test_si_adjuntarla_files_a_dollar_receipt_on_an_expense_paid_in_soles(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G67, R-G66: one tap files the invoice as USD 100.00, GA-019; the amounts are of two currencies,
    so no tip is offered."""
    company = _Company(db_pool, tmp_path)
    expense_id, invoice_id, asked = await _asked_about_in_dollars(company)

    filed = await company.chat.press(_button(asked, ATTACH))

    assert _rules(asked) == ["GA-631"]
    assert set(_rules(filed)) == {"GA-019"}
    assert await company.sent_to("GA-643") == []
    expense = await company.expense(expense_id)
    assert (expense.invoice_state, expense.invoice_doc) == ("filed", DOC)
    assert (expense.invoice_currency, expense.invoice_total) == ("USD", Decimal("100.00"))
    assert (await company.captured(invoice_id)).state == "done"


async def test_no_es_otro_gasto_frees_a_dollar_receipt_from_the_expense_paid_in_soles(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G67, R-G63: GA-634; the expense is kept as refused and the next run looks for the payment.

    The company has no dollar account whose statement could be missing, so that run says GA-615.
    """
    company = _Company(db_pool, tmp_path)
    expense_id, invoice_id, asked = await _asked_about_in_dollars(company)

    answer = await company.chat.press(_button(asked, OTHER))
    refused = await company.captured(invoice_id)
    then = await company.task("capture")

    assert (_rules(asked), _rules(answer)) == (["GA-631"], ["GA-634"])
    assert (refused.state, refused.refused_expenses, refused.told) == ("waiting", (expense_id,), "GA-634")
    assert _rules(then) == ["GA-615"]
    assert (await company.expense(expense_id)).invoice_state == "missing"


@pytest.mark.parametrize("button", ["capexp", "capnoexp"])
async def test_a_button_about_another_expense_than_the_one_asked_does_nothing(
    db_pool: Pool, tmp_path: Path, button: str
) -> None:
    """R-G63: the id of another waiting expense of the vendor in the button: the home, nothing changes."""
    company = _Company(db_pool, tmp_path)
    _, invoice_id, _ = await _asked_about(company)
    other = await company.awaiting(nn=4)
    before = await company.captured(invoice_id)

    replies = await company.chat.press(f"gas_{button}_{invoice_id}_{other}")

    assert _rules(replies) == HOME
    assert await company.captured(invoice_id) == before
    assert (await company.expense(other)).invoice_state == "missing"


@pytest.mark.parametrize("title", [ATTACH, OTHER])
async def test_a_receipt_that_no_longer_waits_is_not_put_on_the_expense(
    db_pool: Pool, tmp_path: Path, title: str
) -> None:
    """R-G63: the receipt was closed as known meanwhile: both buttons show the home."""
    company = _Company(db_pool, tmp_path)
    expense_id, invoice_id, asked = await _asked_about(company)
    known = await company.change(invoice_id, state="known")

    replies = await company.chat.press(_button(asked, title))

    assert _rules(replies) == HOME
    assert await company.captured(invoice_id) == known
    assert (await company.expense(expense_id)).invoice_state == "missing"


@pytest.mark.parametrize("title", [ATTACH, OTHER])
async def test_another_holder_of_gastos_does_not_answer_for_the_receipt(
    db_pool: Pool, tmp_path: Path, title: str
) -> None:
    """R-G63: who did not send the receipt has no right over it, even for an expense they created."""
    company = _Company(db_pool, tmp_path, sender=DB_CHATTER)
    expense_id, invoice_id, asked = await _asked_about(company, created_by=await company.chat.ready())
    before = await company.captured(invoice_id)

    replies = await company.chat.press(_button(asked, title))

    assert _rules(replies) == HOME
    assert await company.captured(invoice_id) == before
    assert (await company.expense(expense_id)).invoice_state == "missing"


async def test_the_sender_does_not_answer_for_an_expense_another_person_created(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G63, R-G23: the sender's taps on both buttons change nothing; the owner's tap files it."""
    company = _Company(db_pool, tmp_path, sender=DB_CHATTER)
    sender = await company.chat.ready()
    expense_id = await company.awaiting()
    invoice_id, _ = await _waiting(company, statements=False)
    await company.change(invoice_id, sender=sender, currency="PEN", told=None)
    asked = await company.task("capture")
    before = await company.captured(invoice_id)

    taps = [await company.chat.press(_button(asked, title)) for title in (ATTACH, OTHER)]
    after = (await company.captured(invoice_id), await company.expense(expense_id))
    filed = await company.chat_of(OWNER).press(_button(asked, ATTACH))

    assert (_rules(asked), asked[0].profile_id) == (["GA-631"], OWNER)
    assert [_rules(tap) for tap in taps] == [HOME, HOME]
    assert (after[0], after[1].invoice_state) == (before, "missing")
    assert set(_rules(filed)) == {"GA-019"}
    assert (await company.expense(expense_id)).invoice_doc == DOC


# --- A line the person picked, in the questions that follow (R-G64, R-G65) ---

#: The second of the two lines ``_listed`` files, as a list's row names it and as the receipt holds it.
PICKED = "BA-PEN:2026-10:2"
PICKED_KEY = ("BA-PEN", 2026, 10, 2)


def _pick(invoice_id: int) -> str:
    """Return the button that opens the draft of ``PICKED`` for that receipt."""
    return f"gas_testpick_{invoice_id}_{PICKED}"


async def _listed(company: _Company) -> tuple[int, list[OutboundMessage]]:
    """Take FF02-2830 with two lines of its total on its date in; return its id and the task's list."""
    line = Line(ISSUED, "COMPRA POS RESTAURANTE", "out", TOTAL)
    await company.statement(10, line, line)
    await company.statement(11)
    await company.task("capture")
    invoice_id = await company.receipt("2830")
    return invoice_id, await company.task("capture")


async def test_a_picked_line_opens_a_known_vendors_expense(db_pool: Pool, tmp_path: Path) -> None:
    """R-G64: a pick draft, a vendor with its usual category: the receipt is ready with that line, and its
    expense opens paid by it, GA-617; the other line stays open."""
    company = _Company(db_pool, tmp_path)
    await company.vendor()
    invoice_id, told = await _listed(company)

    opened = await company.chat.press(_pick(invoice_id))

    assert _rules(told) == ["GA-636"]
    assert set(_rules(opened)) == {"GA-617", "GA-664"}
    [_, expense] = await company.expenses()
    [payment] = await company.payments(expense)
    assert (payment.account_code, payment.amount, payment.paid_on) == ("BA-PEN", TOTAL, ISSUED)
    captured = await company.captured(invoice_id)
    assert (captured.state, captured.line, captured.by_hand) == ("done", PICKED_KEY, False)
    assert captured.person == OWNER
    assert await company.rows("SELECT nn FROM bank_lines WHERE book_row_id IS NOT NULL") == [(2,)]


async def test_a_line_picked_by_hand_makes_the_receipt_ready_by_hand(db_pool: Pool, tmp_path: Path) -> None:
    """R-G65: a pick draft with ``hand``, for a line of 130.00 ten days later: the receipt is by hand with
    that line, and its expense is paid the line's amount."""
    company = _Company(db_pool, tmp_path)
    await company.vendor()
    far = Line(ISSUED + timedelta(days=10), "TRANSFERENCIA A TERCEROS", "out", Decimal("130.00"))
    await company.statement(10)
    await company.statement(11, far)
    invoice_id, told = await _waiting(company, statements=False)

    opened = await company.chat.press(f"gas_testhand_{invoice_id}_BA-PEN:2026-11:1")

    assert _rules(told) == ["GA-615"]
    assert set(_rules(opened)) == {"GA-617", "GA-664", "GA-643"}
    [_, expense] = await company.expenses()
    [payment] = await company.payments(expense)
    assert (payment.amount, payment.paid_on) == (far.amount, far.day)
    captured = await company.captured(invoice_id)
    assert (captured.state, captured.line, captured.by_hand) == ("done", ("BA-PEN", 2026, 11, 1), True)


async def test_a_picked_line_of_a_new_vendor_asks_the_category_and_the_name(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G64: the category, then the short name, as in R-G60; then the expense paid by the picked line."""
    company = _Company(db_pool, tmp_path)
    invoice_id, _ = await _listed(company)

    category = await company.chat.press(_pick(invoice_id))
    waiting = await company.captured(invoice_id)
    name = await company.chat.press(_first_category(category))
    opened = await company.chat.press(_button(name, "Usar ese nombre"))

    assert (_rules(category), _rules(name)) == (["GA-661"], ["GA-614"])
    # The draft holds the line: until the last answer the receipt waits with none.
    assert (waiting.state, waiting.line, waiting.person) == ("waiting", None, None)
    assert set(_rules(opened)) == {"GA-617", "GA-664"}
    assert await company.rows("SELECT short_name FROM catalog_parties WHERE ruc = %s", RUC) == [(VENDOR,)]
    [expense] = await company.expenses()
    [payment] = await company.payments(expense)
    assert (payment.account_code, payment.amount) == ("BA-PEN", TOTAL)
    captured = await company.captured(invoice_id)
    assert (captured.state, captured.line) == ("done", PICKED_KEY)


async def test_despues_at_the_category_leaves_the_picked_line_unused(db_pool: Pool, tmp_path: Path) -> None:
    """R-G64: GA-601; the receipt waits with no line, as before the pick."""
    company = _Company(db_pool, tmp_path)
    invoice_id, _ = await _listed(company)
    before = await company.captured(invoice_id)
    category = await company.chat.press(_pick(invoice_id))

    later = await company.chat.press(_button(category, "Después"))

    assert _rules(later) == ["GA-601"]
    after = await company.captured(invoice_id)
    assert after == before
    assert (after.state, after.line) == ("waiting", None)
    assert await company.expenses() == []


async def test_a_picked_line_linked_while_the_category_is_asked_is_lost(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G64: another row takes the line meanwhile: the category answers GA-625, nothing opens and the
    receipt waits, told GA-625."""
    company = _Company(db_pool, tmp_path)
    invoice_id, _ = await _listed(company)
    category = await company.chat.press(_pick(invoice_id))
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, row_date, date_text, concept, "
            "out_pen, state, kind) "
            "VALUES ('owner', %s, 'BA S/', %s, 'x', 'Almuerzo', %s, 'present', 'expense') RETURNING id",
            (uuid4().hex, ISSUED, TOTAL),
        )
        [(row_id,)] = await cur.fetchall()
        assert await bank_api.link_line(conn, PICKED_KEY, row_id)

    picked = await company.chat.press(_first_category(category))

    assert _rules(picked) == ["GA-625"]
    assert await company.expenses() == []
    row = await company.captured(invoice_id)
    assert (row.state, row.line, row.told) == ("waiting", None, "GA-625")


async def test_a_receipt_asked_its_line_while_the_name_is_asked_ends_the_pick(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G64: the task asks about a line meanwhile: the name answers with the home, and nothing opens."""
    company = _Company(db_pool, tmp_path)
    invoice_id, _ = await _listed(company)
    category = await company.chat.press(_pick(invoice_id))
    name = await company.chat.press(_first_category(category))
    # As the task leaves a receipt it asks about its one line.
    await company.change(invoice_id, state="asked", line=LINE_KEY, person=OWNER)

    reply = await company.chat.press(_button(name, "Usar ese nombre"))

    assert (_rules(name), _rules(reply)) == (["GA-614"], HOME)
    assert await company.expenses() == []
    assert await company.rows("SELECT id FROM catalog_parties WHERE ruc = %s", RUC) == []
    row = await company.captured(invoice_id)
    assert (row.state, row.line) == ("asked", LINE_KEY)


async def test_a_receipt_asked_its_line_at_the_confirmation_ends_the_pick(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G60, R-G64: the task asks about a line while a written name waits for "Sí, guardar": it answers
    with the home, and no vendor is saved."""
    company = _Company(db_pool, tmp_path)
    invoice_id, _ = await _listed(company)
    category = await company.chat.press(_pick(invoice_id))
    await company.chat.press(_first_category(category))
    confirm = await company.chat.send(TYPED)
    # As the task leaves a receipt it asks about its one line.
    await company.change(invoice_id, state="asked", line=LINE_KEY, person=OWNER)

    reply = await company.chat.press(_button(confirm, SAVE))

    assert (_rules(confirm), _rules(reply)) == (["GA-659"], HOME)
    assert await _vendors(company) == []
    assert await company.expenses() == []


async def test_a_new_vendors_boleta_paid_in_cash_is_an_expense_with_its_row_and_its_pdf(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G61, R-G62: GA-623's "Fue en efectivo", a category and the name: expense 01 of October, in cash."""
    company = _Company(db_pool, tmp_path)
    await company.task("capture")
    invoice_id = await company.receipt("457", boleta=True, pdf=PDF_BOLETA)

    told = await company.task("capture")
    category = await company.chat.press(_button(told, "Fue en efectivo"))
    name = await company.chat.press(_first_category(category))
    opened = await company.chat.press(_button(name, "Usar ese nombre"))

    assert _rules(told) == ["GA-623"]
    assert "Llegó la boleta B001-457 de RESTAURANTE EJEMPLO SAC: S/ 112.80, del 29/10/2026." in told[0].text
    assert [button.title for button in told[0].buttons] == [BANK, "Fue en efectivo", DROP]
    assert (_rules(category), _rules(name)) == (["GA-661"], ["GA-614"])
    assert set(_rules(opened)) == {"GA-617"}
    assert CASH_PAID in opened.texts_with("GA-617")[0]
    folder = f"01_{VENDOR}"
    [expense] = await company.expenses()
    assert (expense.number, expense.folder_name) == ("G-2026-10-01", folder)
    assert (expense.invoice_state, expense.invoice_doc, expense.tip) == ("filed", BOLETA, None)
    [payment] = await company.payments(expense)
    assert (payment.account_code, payment.amount, payment.currency) == (CASH_CODE, TOTAL, "PEN")
    assert payment.paid_on == ISSUED
    assert company.folders.files_in(company.folders.mkdir(f"{MONTH}/{folder}")) == {
        f"Boleta_{BOLETA}.pdf": PDF_BOLETA
    }
    [row] = await company.book_rows()
    assert row.sheet_row is not None
    assert company.sheet.grid[BOOK][row.sheet_row][:3] == [
        "Efectivo",
        "29/10/2026",
        f"({folder}) -- {BOLETA}",
    ]
    assert (await company.captured(invoice_id)).state == "done"


async def _written_with_gastos(company: _Company, *, paid: bool) -> Expense:
    """Write an expense of the vendor in the chat, with "Nuevo gasto"; its invoice is missing.

    With ``paid`` a proof of a transfer of S/ 112.80 on 29/10/2026 is sent; else the vendor is typed.
    """
    async with company.pool.connection() as conn:
        await add_party(conn, VENDOR, ruc=RUC)
    chat = company.chat
    await chat.press(_button(await chat.send("/gastos"), "Nuevo gasto"))
    asked = await chat.send_file("proof.jpg", "image/jpeg", PROOF) if paid else await chat.send(VENDOR)
    saved = await _pick_category(chat, asked)
    assert _rules(saved) == ["GA-008" if paid else "GA-025"]
    # The chat's clock is the real one: R-G20's days count from when the expense was opened.
    async with company.pool.connection() as conn:
        await conn.execute("UPDATE expenses_expenses SET created_at = %s", (OPENED_AT,))
    [expense] = await company.expenses()
    return expense


async def _factura_arrives(company: _Company) -> tuple[int, list[OutboundMessage]]:
    """Capture delivers FF02-2830 with a PDF that says soles; return its id and what the task then said."""
    await company.task("capture")
    invoice_id = await company.receipt("2830", pdf=PDF_SOLES)
    return invoice_id, await company.task("capture")


async def test_an_expense_paid_the_total_with_gastos_gets_its_factura_with_no_question(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G63, R-G20, R-G66: only GA-019, with no tip offered for equal amounts; the expense has the
    invoice, and the daily search then sends nothing."""
    company = _Company(db_pool, tmp_path)
    written = await _written_with_gastos(company, paid=True)

    invoice_id, filed = await _factura_arrives(company)
    daily = await company.task("daily")

    assert (_rules(filed), filed[0].profile_id, filed[0].buttons) == (["GA-019"], OWNER, [])
    assert await company.sent_to("GA-643") == []
    assert f"({written.folder_name}) -- {DOC}" in filed[0].text
    expense = await company.expense(written.id)
    assert (expense.invoice_state, expense.invoice_doc, expense.tip) == ("filed", DOC, None)
    assert company.folders.files_in(written.folder_id) == {f"Factura_{DOC}.pdf": PDF_SOLES}
    [row] = await company.book_rows()
    assert (row.out_pen, row.concept) == (TOTAL, f"({written.folder_name}) -- {DOC}")
    captured = await company.captured(invoice_id)
    assert (captured.state, captured.expense_id) == ("done", written.id)
    assert daily == []
    assert await company.expenses() == [expense]


async def test_an_unpaid_expense_written_with_gastos_is_asked_about_then_gets_its_factura(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G63: nothing paid, so GA-631 asks; "Sí, adjuntarla" files the factura on that expense."""
    company = _Company(db_pool, tmp_path)
    written = await _written_with_gastos(company, paid=False)
    invoice_id, asked = await _factura_arrives(company)

    filed = await company.chat.press(_button(asked, ATTACH))

    assert (_rules(asked), asked[0].profile_id) == (["GA-631"], OWNER)
    assert f"El gasto {written.number} de ese proveedor espera su comprobante" in asked[0].text
    assert set(_rules(filed)) == {"GA-019"}
    expense = await company.expense(written.id)
    assert (expense.invoice_state, expense.invoice_doc) == ("filed", DOC)
    assert company.folders.files_in(written.folder_id) == {f"Factura_{DOC}.pdf": PDF_SOLES}
    captured = await company.captured(invoice_id)
    assert (captured.state, captured.expense_id) == ("done", written.id)
    assert await company.expenses() == [expense]


async def test_a_factura_that_is_not_the_waiting_expenses_gets_its_own_from_the_bank_line(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G63, R-G58: "No, es otro gasto", then a line of 112.80: GA-612, "Registrar", a second expense."""
    company = _Company(db_pool, tmp_path)
    written = await _written_with_gastos(company, paid=False)
    invoice_id, asked = await _factura_arrives(company)

    answer = await company.chat.press(_button(asked, OTHER))
    # November's statement is not in, and the payment could be there: the line is asked about, not taken.
    await company.statement(10, Line(ISSUED, "COMPRA POS RESTAURANTE", "out", TOTAL))
    proposed = await company.task("capture")
    opened = await company.chat.press(_button(proposed, "Registrar"))

    assert (_rules(answer), _rules(proposed)) == (["GA-634"], ["GA-612"])
    assert set(_rules(opened)) == {"GA-617", "GA-664"}
    first, own = await company.expenses()
    assert (first.id, first.invoice_state, first.invoice_doc) == (written.id, "missing", None)
    assert (own.number, own.invoice_state, own.invoice_doc) == ("G-2026-10-01", "filed", DOC)
    [payment] = await company.payments(own)
    assert (payment.account_code, payment.amount, payment.paid_on) == ("BA-PEN", TOTAL, ISSUED)
    assert await company.payments(first) == []
    captured = await company.captured(invoice_id)
    assert (captured.state, captured.expense_id, captured.refused_expenses) == ("done", own.id, (written.id,))
