""" "Llegó devolución" on an expense paid above its invoice (R-G77, E-D885, R-Q16)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    DB_CHATTER,
    OWNER,
    CatalogChat,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import add_party, category_id, clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeReader, FakeSheet
from invoicebot.kernel.files import FileText
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.expenses import changes, expenses, month_check
from invoicebot.modules.expenses.records import Expense, InvoiceFile, NewExpense, NewPayment
from invoicebot.modules.expenses.settings import Account

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

FACTORIES = {name: AVAILABLE[name] for name in ("admin", "catalog", "expenses")}
BANK = {"accounts": [{"code": "BA-PEN", "name": "Banco A", "currency": "PEN", "sheet_code": "A S/"}]}
OPENED = datetime(2026, 11, 14, 15, 0, tzinfo=UTC)
PROOF = b"the transfer proof"
ACCOUNT = Account(code="BA-PEN", name="Banco A", currency="PEN", sheet_code="A S/")
#: Paid 1,200.00 against an invoice of 1,000.00: 200.00 above it, as a vendor owes back.
PAID = NewPayment(Decimal("1200.00"), "PEN", date(2026, 11, 14), ACCOUNT, "jpg")
INVOICE = InvoiceFile("factura", "F001-1", Decimal("1000.00"), "PEN", "file", "Factura F001-1.pdf")
SETTLED = InvoiceFile("factura", "F001-2", Decimal("1200.00"), "PEN", "file2", "Factura F001-2.pdf")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


@dataclass(frozen=True)
class _Fakes:
    folders: FakeFolders = field(default_factory=lambda: FakeFolders("root"))
    sheet: FakeSheet = field(default_factory=FakeSheet)


def _chat(pool: Pool, tmp_path: Path, *, sender: str = OWNER, fakes: _Fakes | None = None) -> CatalogChat:
    fakes = fakes or _Fakes()
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=fakes.folders,
        sheets=fakes.sheet,
        reader=FakeReader({PROOF: FileText("Monto: S/ 200.00")}),
        media=FakeMedia(),
        data_dir=tmp_path,
    )
    chat = CatalogChat(pool, tmp_path, "telegram", factories=FACTORIES, deps=deps, sender=sender)
    chat.erp_modules = {"expenses": SETTINGS, "bank": BANK}
    return chat


async def _expense(pool: Pool, *, invoice: InvoiceFile | None = INVOICE, creator: str = OWNER) -> Expense:
    async with pool.connection() as conn:
        party = await add_party(conn, "Grifo Sur")
        category = await category_id(conn, "Combustible")
        new = NewExpense(2026, 11, (), party, "Grifo Sur", category, True, PAID)
        expense = await expenses.open_expense(conn, new, actor=creator, now=OPENED)
        if invoice is not None:
            await changes.file_invoice(conn, expense.id, invoice, actor=creator, now=OPENED)
    return expense


async def _tap(chat: CatalogChat, replies: Replies, prefix: str) -> Replies:
    """Press the button of the last reply whose id starts with ``prefix``."""
    return await chat.press(next(b.id for b in replies[-1].buttons if b.id.startswith(prefix)))


def _ids(replies: Replies) -> list[str]:
    return [b.id for b in replies[-1].buttons]


async def _refunds(pool: Pool, expense: Expense) -> list[tuple[str, Decimal, date]]:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT direction, amount, paid_on FROM expenses_payments "
            "WHERE expense_id = %s AND direction = 'in'",
            (expense.id,),
        )
        return [(str(d), Decimal(a), p) for d, a, p in await cur.fetchall()]


async def test_the_card_offers_the_refund_only_when_paid_over(db_pool: Pool, tmp_path: Path) -> None:
    """R-G77: "Llegó devolución" is on the card of an expense paid above its invoice, and only there."""
    over = await _expense(db_pool)
    even = await _expense(db_pool, invoice=SETTLED)
    chat = _chat(db_pool, tmp_path)

    over_card = await chat.press(f"gas_card_{over.id}")
    even_card = await chat.press(f"gas_card_{even.id}")

    assert f"gas_refund_{over.id}" in _ids(over_card)
    assert f"gas_refund_{even.id}" not in _ids(even_card)


async def test_the_overpaid_amount_in_one_tap_writes_the_refund(db_pool: Pool, tmp_path: Path) -> None:
    """R-G77: the tap, the day, no proof: one payment in, one book row in, the card no longer paid over."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path)

    asked = await chat.press(f"gas_refund_{expense.id}")
    tap = next(b for b in asked[-1].buttons if b.id.startswith("gas_refamt_"))
    day = await chat.press(tap.id)
    proof = await chat.send("20/11/2026")
    done = await _tap(chat, proof, "gas_refskip_")

    assert [r.rule_id for r in asked] == ["GA-732"]
    assert tap.title == "S/ 200.00"
    assert [r.rule_id for r in day] == ["GA-734"]
    assert [r.rule_id for r in proof] == ["GA-735"]
    assert [r.rule_id for r in done] == ["GA-737", "GA-009"]
    assert "(pagado de más)" not in done[-1].text
    assert await _refunds(db_pool, expense) == [("in", Decimal("200.00"), date(2026, 11, 20))]
    async with db_pool.connection() as conn:
        rows = [r for r in await expenses.book_rows(conn, expense.id) if r.in_pen is not None]
        stored = await expenses.get(conn, expense.id)
        assert stored is not None
        assert expense.number not in await month_check._overpaid(conn, [stored])  # GA-514's own test
    assert [(r.in_pen, r.row_date) for r in rows] == [(Decimal("200.00"), date(2026, 11, 20))]


async def test_a_proof_is_filed_as_a_refund_proof(db_pool: Pool, tmp_path: Path) -> None:
    """R-G77, R-Q16: a proof sent at the last question is the refund's own, ``Devolucion_01.jpg``."""
    expense = await _expense(db_pool)
    fakes = _Fakes()
    chat = _chat(db_pool, tmp_path, fakes=fakes)

    asked = await chat.press(f"gas_refund_{expense.id}")
    await _tap(chat, asked, "gas_refamt_")
    await chat.send("20/11/2026")
    done = await chat.send_file("proof.jpg", "image/jpeg", PROOF)

    assert [r.rule_id for r in done] == ["GA-737", "GA-009"]
    folder = fakes.folders.mkdir("root/2026/11/Compras - Pagos/01_Grifo Sur/Comprobantes")
    assert fakes.folders.files_in(folder)["Devolucion_01.jpg"] == PROOF


async def test_a_typed_amount_is_capped_at_the_overpaid_amount(db_pool: Pool, tmp_path: Path) -> None:
    """R-G77: more than what is paid above is GA-733 and asks again; a smaller one leaves the rest owed."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path)

    await chat.press(f"gas_refund_{expense.id}")
    refused = await chat.send("S/ 250")
    await chat.send("50")
    proof = await chat.send("20/11/2026")
    done = await _tap(chat, proof, "gas_refskip_")

    assert [r.rule_id for r in refused] == ["GA-733"]
    assert await _refunds(db_pool, expense) == [("in", Decimal("50.00"), date(2026, 11, 20))]
    assert "(pagado de más)" in done[-1].text
    again = await chat.press(f"gas_card_{expense.id}")
    assert f"gas_refund_{expense.id}" in _ids(again)


async def test_a_day_that_is_not_a_date_is_asked_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-G77: a text that is no past day asks for the day again; nothing is written."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path)

    asked = await chat.press(f"gas_refund_{expense.id}")
    await _tap(chat, asked, "gas_refamt_")
    again = await chat.send("ayer")

    assert [r.rule_id for r in again] == ["GA-734"]
    assert await _refunds(db_pool, expense) == []


async def test_a_person_who_cannot_see_the_expense_cannot_record_a_refund(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G23, R-G77: the press of someone with no right on the expense writes nothing."""
    expense = await _expense(db_pool, creator="luis")
    chat = _chat(db_pool, tmp_path, sender=DB_CHATTER)

    refused = await chat.press(f"gas_refund_{expense.id}")

    assert [r.rule_id for r in refused] == ["GA-017"]
    assert await _refunds(db_pool, expense) == []


async def test_a_refund_after_the_expense_is_settled_says_so(db_pool: Pool, tmp_path: Path) -> None:
    """R-G77: the button of an old card, once nothing is paid above the invoice, answers GA-738."""
    expense = await _expense(db_pool, invoice=SETTLED)
    chat = _chat(db_pool, tmp_path)

    refused = await chat.press(f"gas_refund_{expense.id}")

    assert [r.rule_id for r in refused] == ["GA-738", "GA-009"]
    assert await _refunds(db_pool, expense) == []
