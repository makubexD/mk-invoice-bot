""" "Llegó devolución" on an expense paid above its invoice (R-G77, E-D886, R-Q16)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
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
    DB_CHATTER,
    OWNER,
    CatalogChat,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import add_party, category_id, clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeReader, FakeSheet
from integration.task_context import CFG, task_context
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel import line_holds
from invoicebot.kernel.files import FileText
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.bank import store as bank_store
from invoicebot.modules.bank.lines import Line, Read
from invoicebot.modules.expenses import changes, expenses, month_check, sync, unknown
from invoicebot.modules.expenses.records import Expense, ExpensesEnv, InvoiceFile, NewExpense, NewPayment
from invoicebot.modules.expenses.settings import Account, ExpenseSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

FACTORIES = {name: AVAILABLE[name] for name in ("admin", "catalog", "expenses", "bank")}
BANK = {"accounts": [{"code": "BA-PEN", "name": "Banco A", "currency": "PEN", "sheet_code": "A S/"}]}
OPENED = datetime(2026, 11, 14, 15, 0, tzinfo=UTC)
BANK_FULL = {
    "statements_folder_id": "root",
    "accounts": [
        {
            **BANK["accounts"][0],
            "last4": "1234",
            "bank_folder": "BancoA",
            "currency_folder": "Soles",
            "first_month": "2026-01",
        }
    ],
}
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
    chat.erp_modules = {"expenses": SETTINGS, "bank": BANK_FULL}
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

    assert [r.rule_id for r in asked] == ["GA-734"]
    assert tap.title == "S/ 200.00"
    assert [r.rule_id for r in day] == ["GA-736"]
    assert [r.rule_id for r in proof] == ["GA-737"]
    assert [r.rule_id for r in done] == ["GA-739", "GA-009"]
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

    assert [r.rule_id for r in done] == ["GA-739", "GA-009"]
    folder = fakes.folders.mkdir("root/2026/11/Compras - Pagos/01_Grifo Sur/Comprobantes")
    assert fakes.folders.files_in(folder)["Devolucion_01.jpg"] == PROOF


async def test_a_typed_amount_is_capped_at_the_overpaid_amount(db_pool: Pool, tmp_path: Path) -> None:
    """R-G77: more than what is paid above is GA-735 and asks again; a smaller one leaves the rest owed."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path)

    await chat.press(f"gas_refund_{expense.id}")
    refused = await chat.send("S/ 250")
    await chat.send("50")
    proof = await chat.send("20/11/2026")
    done = await _tap(chat, proof, "gas_refskip_")

    assert [r.rule_id for r in refused] == ["GA-735"]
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

    assert [r.rule_id for r in again] == ["GA-736"]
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
    """R-G77: the button of an old card, once nothing is paid above the invoice, answers GA-740."""
    expense = await _expense(db_pool, invoice=SETTLED)
    chat = _chat(db_pool, tmp_path)

    refused = await chat.press(f"gas_refund_{expense.id}")

    assert [r.rule_id for r in refused] == ["GA-740", "GA-009"]
    assert await _refunds(db_pool, expense) == []


async def _file_statement(pool: Pool, lines: tuple[Line, ...]) -> None:
    total_in = sum((line.amount for line in lines if line.direction == "in"), Decimal("0.00"))
    read = Read(lines=lines, total_in=total_in, total_out=Decimal("0.00"), closing=total_in)
    async with pool.connection() as conn:
        await bank_store.record_statement(
            conn,
            account_code="BA-PEN",
            year=2026,
            month=11,
            file_id="f1",
            file_name="2026-11.pdf",
            total_in=total_in,
            total_out=Decimal("0.00"),
            closing_balance=total_in,
            filed_by="yo",
        )
        assert await bank_store.save_lines(conn, "BA-PEN", 2026, 11, read)
        await conn.commit()


async def test_a_statement_inflow_links_to_the_refund_row_with_no_question(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G43, R-G77: the line of the same account, direction and amount, 2 days later, links by itself."""
    expense = await _expense(db_pool)
    fakes = _Fakes()
    chat = _chat(db_pool, tmp_path, fakes=fakes)
    chat.erp_modules = {"expenses": {**SETTINGS, "itf_start": "01/11/2026"}, "bank": BANK_FULL}
    asked = await chat.press(f"gas_refund_{expense.id}")
    day = await _tap(chat, asked, "gas_refamt_")
    assert [r.rule_id for r in day] == ["GA-736"]
    await _tap(chat, await chat.send("20/11/2026"), "gas_refskip_")
    settings = ExpenseSettings.model_validate(
        {**SETTINGS, "accounts": BANK["accounts"], "itf_start": "01/11/2026"}
    )
    env = ExpensesEnv(
        fakes.folders,
        fakes.sheet,
        settings,
        tmp_path,
        ZoneInfo("America/Lima"),
        asyncio.Lock(),
        asyncio.Lock(),
    )
    task = task_context(db_pool, await chat.module("expenses"), OPENED)
    await _file_statement(db_pool, (Line(date(2026, 11, 22), "TRAN.CTAS.TERC.BM", "in", Decimal("200.00")),))

    await sync.run(env, task, itf_on=True)

    async with db_pool.connection() as conn:
        refund_rows = [r.id for r in await expenses.book_rows(conn, expense.id) if r.in_pen is not None]
        assert len(refund_rows) == 1
        assert await bank_store.linked_rows(conn) == set(refund_rows)
        assert await bank_store.matched_months(conn) == {("BA-PEN", 2026, 11)}
        stored = await expenses.get(conn, expense.id)
        assert stored is not None
        assert expense.number not in await month_check._overpaid(conn, [stored])


LINE = Line(date(2026, 11, 22), "TRAN.CTAS.TERC.BM", "in", Decimal("200.00"))
KEY = ("BA-PEN", 2026, 11, 1)


async def _ask(
    db_pool: Pool, tmp_path: Path, chat: CatalogChat, line: Line | None = LINE
) -> list[OutboundMessage]:
    """File a statement of one inflow line, run the unknown-line pass and return what it queued."""
    fakes = _Fakes()
    chat.erp_modules = {"expenses": {**SETTINGS, "itf_start": "01/11/2026"}, "bank": BANK_FULL}
    settings = ExpenseSettings.model_validate(
        {**SETTINGS, "accounts": BANK["accounts"], "itf_start": "01/11/2026"}
    )
    env = ExpensesEnv(
        fakes.folders,
        fakes.sheet,
        settings,
        tmp_path,
        ZoneInfo("America/Lima"),
        asyncio.Lock(),
        asyncio.Lock(),
    )
    task = task_context(db_pool, await chat.module("expenses"), OPENED)
    if line is not None:
        await _file_statement(db_pool, (line,))
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_people (profile_id, display_name, source, active, created_at) "
            "VALUES (%s, %s, 'config', true, %s) ON CONFLICT (profile_id) DO UPDATE SET active = true",
            (CFG.owner.profile, "Dueño", OPENED),
        )
        if line is not None:
            assert await bank_store.save_matches(conn, "BA-PEN", 2026, 11, {})
            await conn.commit()
        before = (await (await conn.execute("SELECT coalesce(max(id), 0) FROM outbox")).fetchone() or (0,))[0]
    await unknown.ask_next(env, task)
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT payload_json FROM outbox WHERE id > %s ORDER BY id", (before,))
        return [OutboundMessage.model_validate(each[0]) for each in await cur.fetchall()]


def _button(sent: list[OutboundMessage], prefix: str) -> str | None:
    return next((b.id for m in sent for b in m.buttons if b.id.startswith(prefix)), None)


async def test_one_overpaid_expense_proposes_the_inflow_and_yes_links_one_row(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G77: one candidate: the proposal, held; yes writes the refund, links the line, no second row."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path)

    sent = await _ask(db_pool, tmp_path, chat)
    yes = _button(sent, "gas_lin_rfy:")
    assert yes is not None
    assert "¿Es la devolución de Grifo Sur por" in sent[0].text
    async with db_pool.connection() as conn:
        assert KEY in await line_holds.held(conn)
    done = await chat.press(yes)

    assert [r.rule_id for r in done] == ["GA-743"]
    assert await _refunds(db_pool, expense) == [("in", Decimal("200.00"), date(2026, 11, 22))]
    async with db_pool.connection() as conn:
        rows = [r for r in await expenses.book_rows(conn, expense.id) if r.in_pen is not None]
        assert len(rows) == 1
        assert await bank_store.linked_rows(conn) == {rows[0].id}
        assert KEY not in await line_holds.held(conn)
        stored = await expenses.get(conn, expense.id)
        assert stored is not None
        assert expense.number not in await month_check._overpaid(conn, [stored])


async def test_no_to_the_proposal_asks_the_plain_question_once(db_pool: Pool, tmp_path: Path) -> None:
    """R-G77: no writes nothing, lets the line go and asks it as an unknown line; it is not proposed again."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path)
    sent = await _ask(db_pool, tmp_path, chat)
    no = _button(sent, "gas_lin_rfn:")
    assert no is not None

    await chat.press(no)

    assert await _refunds(db_pool, expense) == []
    async with db_pool.connection() as conn:
        assert KEY not in await line_holds.held(conn)
        assert await bank_store.linked_rows(conn) == set()
        [stored] = await bank_store.open_lines(conn)
        assert stored.asked
    again = await _ask(db_pool, tmp_path, chat, None)  # the statement is already filed
    assert _button(again, "gas_lin_rf") is None
    assert again == []  # asked once: the plain question is not sent a second time


async def test_two_candidates_get_the_plain_question(db_pool: Pool, tmp_path: Path) -> None:
    """R-G77: never a guess: two expenses paid 200.00 above, or an inflow of another amount, is R-G45 only."""
    await _expense(db_pool)
    await _expense(db_pool)
    chat = _chat(db_pool, tmp_path)

    two = await _ask(db_pool, tmp_path, chat)

    assert _button(two, "gas_lin_rf") is None
    assert _button(two, "gas_lin_x:") is not None


async def test_an_inflow_of_another_amount_gets_the_plain_question(db_pool: Pool, tmp_path: Path) -> None:
    """R-G77: one candidate, but the line is 150.00 and not 200.00: R-G45 only."""
    await _expense(db_pool)
    chat = _chat(db_pool, tmp_path)

    sent = await _ask(db_pool, tmp_path, chat, Line(date(2026, 11, 22), "TRAN", "in", Decimal("150.00")))

    assert _button(sent, "gas_lin_rf") is None
    assert _button(sent, "gas_lin_x:") is not None


async def test_a_second_press_of_yes_is_stale_and_writes_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-G77: the proposal is answered once; a second press says GA-571 and adds no refund."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path)
    yes = _button(await _ask(db_pool, tmp_path, chat), "gas_lin_rfy:")
    assert yes is not None
    await chat.press(yes)

    again = await chat.press(yes)

    assert [r.rule_id for r in again] == ["GA-571"]
    assert len(await _refunds(db_pool, expense)) == 1


async def test_yes_after_the_expense_was_refunded_by_hand_adds_no_second_refund(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G77: a refund by hand came first: yes writes nothing and asks the plain question."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path)
    yes = _button(await _ask(db_pool, tmp_path, chat), "gas_lin_rfy:")
    assert yes is not None
    async with db_pool.connection() as conn:
        await changes.add_payment(
            conn,
            expense.id,
            NewPayment(Decimal("200.00"), "PEN", date(2026, 11, 21), ACCOUNT, None, "in"),
            actor=OWNER,
            now=OPENED,
        )
        await conn.commit()

    await chat.press(yes)

    assert len(await _refunds(db_pool, expense)) == 1
    async with db_pool.connection() as conn:
        assert await bank_store.linked_rows(conn) == set()
        [stored] = await bank_store.open_lines(conn)
        assert stored.asked


async def test_a_cancelled_expense_is_not_a_candidate(db_pool: Pool, tmp_path: Path) -> None:
    """R-G77: a cancelled expense is never proposed."""
    expense = await _expense(db_pool)
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE expenses_expenses SET state = 'cancelled', cancelled_at = now() WHERE id = %s",
            (expense.id,),
        )
        await conn.commit()
    chat = _chat(db_pool, tmp_path)

    sent = await _ask(db_pool, tmp_path, chat)

    assert _button(sent, "gas_lin_rf") is None
    assert _button(sent, "gas_lin_x:") is not None


async def test_yes_after_the_invoice_changed_currency_writes_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-G77: the account's currency must be the invoice's: otherwise no refund and the plain question."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path)
    yes = _button(await _ask(db_pool, tmp_path, chat), "gas_lin_rfy:")
    assert yes is not None
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE expenses_expenses SET invoice_currency = 'USD' WHERE id = %s", (expense.id,)
        )
        await conn.commit()

    await chat.press(yes)

    assert await _refunds(db_pool, expense) == []
    async with db_pool.connection() as conn:
        [stored] = await bank_store.open_lines(conn)
        assert stored.asked
