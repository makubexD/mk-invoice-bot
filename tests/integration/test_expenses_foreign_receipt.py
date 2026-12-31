"""A receipt from a seller abroad: its kind, and "Nuevo gasto" on both channels (R-G78, E-D887)."""

from __future__ import annotations

import asyncio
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

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import add_party, category_id, clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeReader, FakeSheet
from invoicebot.kernel import store
from invoicebot.kernel.files import FileText
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.expenses import api, expenses
from invoicebot.modules.expenses.records import Document, Expense, ExpensesEnv, NewExpense, NewPayment
from invoicebot.modules.expenses.settings import Account, ExpenseSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
Conn = AsyncConnection[Any]

NUMBER = "ab12cd34ab12cd34ab12cd34ab12cd34"
RECEIPT = b"%PDF-1.7 receipt"
NOW = datetime(2026, 12, 20, 15, 0, tzinfo=UTC)
DOLLARS = Account(code="BA-USD", name="Banco A dólares", currency="USD", sheet_code="BA US$")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    """Expenses point at catalog parties, so they go before and after each test."""
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


# --- The kind (R-G78) ---


async def _file(conn: Conn, env: ExpensesEnv, kind: str) -> tuple[int, Document]:
    """Open an expense paid in dollars and file its receipt as ``kind``."""
    expense, _ = await api.create_expense(
        conn,
        {"gastos"},
        env,
        person="ana",
        opened_at=NOW,
        party_id=await add_party(conn, "Nube Sur"),
        short_name="Nube Sur",
        category_id=await category_id(conn, "Combustible"),
        payment=NewPayment(Decimal("21.20"), "USD", date(2026, 12, 15), DOLLARS, None),
        now=NOW,
    )
    document = await api.file_document(
        conn,
        {"gastos"},
        env,
        person="ana",
        expense_id=expense.id,
        kind="invoice",
        label=None,
        data=RECEIPT,
        ext="pdf",
        mime="application/pdf",
        invoice=(kind, NUMBER, Decimal("21.20"), "USD"),
        now=NOW,
    )
    return expense.id, document


def _env(tmp_path: Path) -> ExpensesEnv:
    return ExpensesEnv(
        FakeFolders(),
        FakeSheet(),
        ExpenseSettings.model_validate(SETTINGS),
        tmp_path,
        ZoneInfo("America/Lima"),
        asyncio.Lock(),
        asyncio.Lock(),
    )


async def test_a_receipt_from_abroad_is_filed_as_the_document_of_its_expense(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G78: kind, number, total and currency are kept, the file and the pending row carry the number."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        expense_id, document = await _file(conn, _env(tmp_path), "recibo")
        expense = await expenses.get(conn, expense_id)
        rows = await expenses.book_rows(conn, expense_id)

    assert expense is not None
    assert (expense.invoice_state, expense.invoice_kind, expense.invoice_doc) == ("filed", "recibo", NUMBER)
    assert (expense.invoice_total, expense.invoice_currency) == (Decimal("21.20"), "USD")
    assert (document.kind, document.file_name) == ("invoice", f"Recibo_{NUMBER}.pdf")
    assert [(row.state, row.concept) for row in rows] == [("pending", f"(01_Nube Sur) -- {NUMBER}")]


async def test_an_unknown_invoice_kind_is_refused(db_pool: Pool, tmp_path: Path) -> None:
    """R-G78: only ``recibo`` joins the factura and the boleta."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        with pytest.raises(ValueError, match="unknown invoice kind 'ticket'"):
            await _file(conn, _env(tmp_path), "ticket")


# --- "Nuevo gasto" (R-G78) ---

FACTORIES = {name: AVAILABLE[name] for name in ("admin", "catalog", "expenses")}
RECEIPT_TEXT = (
    f"Receipt\nInvoice number {NUMBER}\nDate paid December 15, 2026\nSubtotal $20.00\n"
    "Total excluding tax $20.00\nTax $1.20\nTotal $21.20\nAmount paid $21.20"
)
#: The question for the seller, the number, the amount and the date of ``RECEIPT_TEXT``.
QUESTION = (
    "Gastos\n¿Es un recibo del exterior?\nNube Sur, recibo {number}\n{amount}, {date}\n"
    "Si el banco muestra otro monto u otra fecha, escribe el dato correcto."
)
ASKED = QUESTION.format(number=NUMBER, amount="USD 21.20", date="15/12/2026")


def _chat(
    pool: Pool, tmp_path: Path, channel: Channel, folders: FakeFolders | None = None, text: str = RECEIPT_TEXT
) -> CatalogChat:
    """Return a chat whose proof reads as ``text``, with one account in soles and one in dollars."""
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=folders or FakeFolders("root"),
        sheets=FakeSheet(),
        reader=FakeReader({RECEIPT: FileText(text)}),
        media=FakeMedia(),
        data_dir=tmp_path,
    )
    chat = CatalogChat(pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=OWNER)
    rows = [
        {"code": f"BA-{currency}", "name": "Banco A", "currency": currency, "sheet_code": f"BA {sign}"}
        for currency, sign in (("PEN", "S/"), ("USD", "US$"))
    ]
    chat.erp_modules = {"expenses": SETTINGS, "bank": {"accounts": rows}}
    return chat


def _button(replies: Replies, title: str) -> str:
    return next(b.id for b in replies[-1].buttons if b.title == title)


def _ids(replies: Replies) -> list[str | None]:
    return [reply.rule_id for reply in replies]


async def _ask(chat: CatalogChat, seller: str = "Nube Sur") -> Replies:
    """Send the receipt at "Nuevo gasto" and type its seller; return what follows."""
    await chat.send("/gastos")
    await chat.press("gas_new")
    unread = await chat.send_file("receipt.pdf", "application/pdf", RECEIPT)
    assert _ids(unread) == ["GA-004"]  # no such receipt labels its seller
    return await chat.send(seller)


async def _press_category(chat: CatalogChat, asked: Replies) -> Replies:
    """Press the first category of GA-003."""
    assert _ids(asked) == ["GA-003"]
    return await chat.press(asked[-1].buttons[0].id)


async def _saved(pool: Pool) -> list[Expense]:
    """Return every expense, oldest first."""
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT id FROM expenses_expenses ORDER BY id")
        found = [await expenses.get(conn, row[0]) for row in await cur.fetchall()]
    return [expense for expense in found if expense is not None]


async def _waiting_expense(pool: Pool) -> int:
    """Open an expense of Nube Sur that waits for its invoice and its payment (R-G75)."""
    async with pool.connection() as conn:
        party, category = await add_party(conn, "Nube Sur"), await category_id(conn, "Combustible")
        new = NewExpense(2026, 1, frozenset(), party, "Nube Sur", category, True, None)
        return (await expenses.open_expense(conn, new, actor=OWNER, now=await store.db_now(conn))).id


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_receipt_from_abroad_is_asked_once_and_filed(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G78: GA-744, no RUC question, one file, the payment with no proof, and GA-747."""
    folders = FakeFolders("root")
    chat = _chat(db_pool, tmp_path, channel, folders)

    asked = await _ask(chat)
    category = await chat.press(_button(asked, "Sí"))
    assert await _saved(db_pool) == []  # nothing before the category press
    done = await _press_category(chat, category)

    assert asked.texts_with("GA-744") == [ASKED]
    assert [b.title for b in asked[-1].buttons] == ["Sí", "No es del exterior", "Volver"]
    assert _ids(done) == ["GA-747"]
    (expense,) = await _saved(db_pool)
    assert (expense.invoice_state, expense.invoice_kind, expense.invoice_doc) == ("filed", "recibo", NUMBER)
    assert (expense.invoice_total, expense.invoice_currency) == (Decimal("21.20"), "USD")
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT kind, short_name, ruc FROM catalog_parties WHERE id = %s", (expense.party_id,)
        )
        assert await cur.fetchall() == [("vendor", "Nube Sur", None)]
        (payment,) = await expenses.payments(conn, expense.id)
        (document,) = await expenses.documents(conn, expense.id)
        (row,) = await expenses.book_rows(conn, expense.id)
    assert (payment.amount, payment.currency, payment.paid_on) == (
        Decimal("21.20"),
        "USD",
        date(2026, 12, 15),
    )
    assert (document.kind, document.file_name) == ("invoice", f"Recibo_{NUMBER}.pdf")
    assert row.concept == f"(01_Nube Sur) -- {NUMBER}"
    path = f"{expense.year}/{expense.month:02d}/Compras - Pagos/01_Nube Sur"
    assert f"Guardado en Facturas/{path}. " in done[-1].text
    assert row.concept in done[-1].text
    assert folders.files_in(folders.mkdir(f"root/{path}")) == {f"Recibo_{NUMBER}.pdf": RECEIPT}


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_banks_amount_and_date_replace_the_receipts(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G78: each typed value comes back in GA-744, a bare amount in the receipt's currency."""
    chat = _chat(db_pool, tmp_path, channel)
    await _ask(chat)

    other = await chat.send("no sé")
    amount = await chat.send("21.50")
    day = await chat.send("16/12/2026")
    done = await _press_category(chat, await chat.press(_button(day, "Sí")))

    assert other.texts_with("GA-744") == [ASKED]
    changed = QUESTION.format(number=NUMBER, amount="USD 21.50", date="{date}")
    assert amount.texts_with("GA-744") == [changed.format(date="15/12/2026")]
    assert day.texts_with("GA-744") == [changed.format(date="16/12/2026")]
    assert _ids(done) == ["GA-747"]
    (expense,) = await _saved(db_pool)
    async with db_pool.connection() as conn:
        (payment,) = await expenses.payments(conn, expense.id)
    assert (payment.amount, payment.paid_on) == (Decimal("21.50"), date(2026, 12, 16))
    assert expense.invoice_total == Decimal("21.50")


async def test_an_amount_typed_with_no_currency_is_shown_bare(db_pool: Pool, tmp_path: Path) -> None:
    """R-G78: an unread amount typed with no currency has none until the account gives it."""
    text = f"Invoice number {NUMBER}\nDate paid December 15, 2026\nAmount paid 21,20"
    chat = _chat(db_pool, tmp_path, "telegram", text=text)
    await chat.send("/gastos")
    await chat.press("gas_new")
    await chat.send_file("receipt.pdf", "application/pdf", RECEIPT)
    await chat.send("21.20")

    asked = await chat.send("Nube Sur")
    account = await chat.press(_button(asked, "Sí"))
    done = await _press_category(chat, await chat.press(_button(account, "Banco A · USD")))

    assert asked.texts_with("GA-744") == [QUESTION.format(number=NUMBER, amount="21.20", date="15/12/2026")]
    assert _ids(done) == ["GA-747"]
    (expense,) = await _saved(db_pool)
    assert expense.invoice_currency == "USD"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_proof_not_from_abroad_goes_on_as_before(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G78, R-G4: "No es del exterior" asks the amount (GA-731), then the RUC; the invoice is missing."""
    folders = FakeFolders("root")
    chat = _chat(db_pool, tmp_path, channel, folders)

    amount = await chat.press(_button(await _ask(chat), "No es del exterior"))
    unknown = await chat.press(_button(amount, "Sí"))
    await chat.press(_button(unknown, "Sin RUC"))
    done = await _press_category(chat, await chat.send("Nube Sur"))

    assert _ids(amount) == ["GA-731"]
    assert _ids(unknown) == ["GA-006"]
    assert _ids(done) == ["GA-008"]
    (expense,) = await _saved(db_pool)
    assert (expense.invoice_state, expense.invoice_doc) == ("missing", None)
    async with db_pool.connection() as conn:
        documents = await expenses.documents(conn, expense.id)
    assert [(d.kind, d.file_name) for d in documents if d.file_name] == [("payment_proof", "Pago_01.pdf")]


async def test_a_typed_amount_is_not_asked_again_when_not_from_abroad(db_pool: Pool, tmp_path: Path) -> None:
    """R-G78: "No es del exterior" after a typed amount goes straight on."""
    chat = _chat(db_pool, tmp_path, "telegram")
    await _ask(chat)

    unknown = await chat.press(_button(await chat.send("21.50"), "No es del exterior"))

    assert _ids(unknown) == ["GA-006"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_receipt_already_filed_for_the_seller_saves_nothing(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G78: GA-746 for the number the seller already has, with no second expense, payment or row."""
    folders = FakeFolders("root")
    chat = _chat(db_pool, tmp_path, channel, folders)
    await _press_category(chat, await chat.press(_button(await _ask(chat), "Sí")))
    uploads = [name for name, _ in folders.calls].count("put_file")

    again = await _press_category(chat, await chat.press(_button(await _ask(chat, "nube sur"), "Sí")))

    assert again.texts_with("GA-746") == [
        f"Gastos\nEl recibo {NUMBER} de Nube Sur ya está en otro gasto. No guardé nada."
    ]
    (expense,) = await _saved(db_pool)
    async with db_pool.connection() as conn:
        assert len(await expenses.payments(conn, expense.id)) == 1
        cur = await conn.execute("SELECT count(*) FROM expenses_book_rows")
        assert await cur.fetchall() == [(1,)]
        assert await store.get_focus(conn, await chat.ready()) is None
    assert [name for name, _ in folders.calls].count("put_file") == uploads


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_unreachable_drive_saves_nothing_of_the_receipt(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G78: all or nothing. K-001, and the same category press works once Drive is back.

    E-D887: the folder made before the failure stays empty, and the retry takes the next number.
    """
    folders = FakeFolders("root")
    chat = _chat(db_pool, tmp_path, channel, folders)
    category = await chat.press(_button(await _ask(chat), "Sí"))
    folders.fail("put_file")

    failed = await _press_category(chat, category)
    left = await _saved(db_pool)
    done = await _press_category(chat, category)

    assert _ids(failed) == ["K-001"]
    assert left == []
    assert _ids(done) == ["GA-747"]
    (expense,) = await _saved(db_pool)
    assert expense.folder_name == "02_Nube Sur"
    month = f"root/{expense.year}/{expense.month:02d}/Compras - Pagos"
    assert folders.files_in(folders.mkdir(f"{month}/01_Nube Sur")) == {}
    assert folders.files_in(folders.mkdir(f"{month}/02_Nube Sur")) == {f"Recibo_{NUMBER}.pdf": RECEIPT}


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_older_yes_shows_the_open_receipt_question(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G78, R-C22: a "Sí" given to the amount read does not accept the one typed since."""
    chat = _chat(db_pool, tmp_path, channel)
    asked = await _ask(chat)
    await chat.send("21.50")

    yes = await chat.press(_button(asked, "Sí"))
    no = await chat.press(_button(asked, "No es del exterior"))

    shown = QUESTION.format(number=NUMBER, amount="USD 21.50", date="15/12/2026")
    assert yes.texts_with("GA-744") == [shown]
    assert no.texts_with("GA-744") == [shown]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_after_the_yes_asks_the_receipt_question_again(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G78, R-K46: "Volver" at the category reopens GA-744, which can then be answered "No"."""
    chat = _chat(db_pool, tmp_path, channel)
    category = await chat.press(_button(await _ask(chat), "Sí"))

    back = await chat.press(_button(category, "Volver"))
    amount = await chat.press(_button(back, "No es del exterior"))

    assert back.texts_with("GA-744") == [ASKED]
    assert _ids(amount) == ["GA-731"]


async def test_a_seller_abroad_with_an_open_expense_is_not_asked_about_it(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G78, R-G75: the receipt is the document of its own expense."""
    await _waiting_expense(db_pool)
    chat = _chat(db_pool, tmp_path, "telegram")

    category = await chat.press(_button(await _ask(chat), "Sí"))

    assert _ids(category) == ["GA-003"]


async def test_none_of_the_sellers_listed_adds_the_one_typed_with_no_ruc_question(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G78, R-G5: "Ninguno" at GA-029 adds the seller typed and goes on to the category."""
    async with db_pool.connection() as conn:
        await add_party(conn, "Nube Sur Norte")
    chat = _chat(db_pool, tmp_path, "telegram")

    listed = await chat.press(_button(await _ask(chat), "Sí"))
    done = await _press_category(chat, await chat.press(_button(listed, "Ninguno")))

    assert _ids(listed) == ["GA-029"]
    assert _ids(done) == ["GA-747"]


async def test_a_sellers_name_with_parentheses_is_asked_a_short_one(db_pool: Pool, tmp_path: Path) -> None:
    """R-G78, R-G17: a name no folder can carry gets GA-028, then the category."""
    chat = _chat(db_pool, tmp_path, "telegram")

    short = await chat.press(_button(await _ask(chat, "Nube (Sur)"), "Sí"))
    category = await chat.send("Nube Sur")

    assert _ids(short) == ["GA-028"]
    assert _ids(category) == ["GA-003"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_payment_of_an_expense_asks_nothing_about_the_receipt(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G78: "Registrar pago" takes the receipt's amount and date, and files it as a proof."""
    expense_id = await _waiting_expense(db_pool)
    chat = _chat(db_pool, tmp_path, channel)
    await chat.press(f"gas_card_{expense_id}")
    await chat.press(f"gas_pay_{expense_id}")

    done = await chat.send_file("receipt.pdf", "application/pdf", RECEIPT)

    assert _ids(done) == ["GA-015", "GA-009"]
    async with db_pool.connection() as conn:
        (payment,) = await expenses.payments(conn, expense_id)
    assert (payment.amount, payment.currency) == (Decimal("21.20"), "USD")
    assert [expense.invoice_state for expense in await _saved(db_pool)] == ["missing"]


async def _vendors(pool: Pool) -> list[str]:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT short_name FROM catalog_parties WHERE short_name LIKE 'Nube%'")
        return [row[0] for row in await cur.fetchall()]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_seller_typed_another_way_is_still_the_one_with_the_receipt(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G78: the short name asked with GA-028 is looked up before a vendor is added, so GA-746 comes."""
    chat = _chat(db_pool, tmp_path, channel)
    await _press_category(chat, await chat.press(_button(await _ask(chat), "Sí")))

    name = await chat.press(_button(await _ask(chat, "Nube Sur (Irlanda)"), "Sí"))
    again = await _press_category(chat, await chat.send("Nube Sur"))

    assert _ids(name) == ["GA-028"]
    assert _ids(again) == ["GA-746"]
    assert len(await _saved(db_pool)) == 1
    assert await _vendors(db_pool) == ["Nube Sur"]


async def test_a_long_seller_name_is_added_once(db_pool: Pool, tmp_path: Path) -> None:
    """R-G78: the catalog keeps 40 characters of a name, and the second receipt finds that vendor."""
    chat = _chat(db_pool, tmp_path, "telegram")
    long_name = "Nube Sur Servicios Internacionales de Computo Limitada"
    await _press_category(chat, await chat.press(_button(await _ask(chat, long_name), "Sí")))

    again = await _press_category(chat, await chat.press(_button(await _ask(chat, long_name), "Sí")))

    assert _ids(again) == ["GA-746"]
    assert await _vendors(db_pool) == [long_name[:40].rstrip()]


async def test_a_receipt_number_in_capitals_is_the_same_number(db_pool: Pool, tmp_path: Path) -> None:
    """R-G78: a photo's reading of the number may differ in case from the PDF's."""
    first = _chat(db_pool, tmp_path, "telegram")
    await _press_category(first, await first.press(_button(await _ask(first), "Sí")))
    capitals = RECEIPT_TEXT.replace(NUMBER, NUMBER.upper())
    chat = _chat(db_pool, tmp_path, "telegram", text=capitals)

    again = await _press_category(chat, await chat.press(_button(await _ask(chat), "Sí")))

    assert _ids(again) == ["GA-746"]


async def test_an_older_button_at_the_ruc_question_adds_no_seller(db_pool: Pool, tmp_path: Path) -> None:
    """R-G78, R-K46: a refused RUC is asked again, never taken as "Sin RUC"."""
    chat = _chat(db_pool, tmp_path, "telegram")
    asked = await _ask(chat, "20000000002")
    await chat.press(_button(asked, "Sí"))
    refused = await chat.send("Nube Sur")

    stale = await chat.press(_button(asked, "Sí"))

    assert _ids(refused) == ["GA-048"]
    assert _ids(stale)[-1] == "GA-006"
    assert await _vendors(db_pool) == []


async def test_a_seller_of_one_letter_is_asked_for_a_longer_name(db_pool: Pool, tmp_path: Path) -> None:
    """R-G78: the catalog cannot find a one-letter name again, so it is not added."""
    chat = _chat(db_pool, tmp_path, "telegram")

    name = await chat.press(_button(await _ask(chat, "N"), "Sí"))

    assert _ids(name) == ["GA-028"]
    assert await _vendors(db_pool) == []


async def test_a_seller_read_from_the_file_is_shown_clean(db_pool: Pool, tmp_path: Path) -> None:
    """R-G78: invisible characters of the file's text do not reach the question."""
    text = RECEIPT_TEXT + "\nBeneficiario: Nube\u200b \u202eSur"
    chat = _chat(db_pool, tmp_path, "telegram", text=text)
    await chat.send("/gastos")
    await chat.press("gas_new")

    asked = await chat.send_file("receipt.pdf", "application/pdf", RECEIPT)

    assert asked.texts_with("GA-744") == [ASKED]
