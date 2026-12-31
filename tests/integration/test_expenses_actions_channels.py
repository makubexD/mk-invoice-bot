""" "Registrar pago", "Cambiar categoría" and "Anular" on both channels (R-G12, R-G14, D8)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    DB_CHATTER,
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
from invoicebot.modules.expenses import changes, expenses, screens_actions
from invoicebot.modules.expenses.records import Expense, InvoiceFile, NewExpense, NewPayment
from invoicebot.modules.expenses.settings import Account

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

FACTORIES = {name: AVAILABLE[name] for name in ("admin", "catalog", "expenses")}
BANK = {"accounts": [{"code": "BA-PEN", "name": "Banco A", "currency": "PEN", "sheet_code": "A S/"}]}
OPENED = datetime(2026, 11, 14, 15, 0, tzinfo=UTC)
OTHER = "luis"
PROOF = b"second proof"
PROOF_TEXT = "Monto: S/ 300.00\nFecha: 20/11/2026\nPara: OTRO NOMBRE"
FEE_PROOF = b"proof with a fee"
FEE_TEXT = "Monto: S/ 300.00\nComisión: S/ 3.50\nFecha: 20/11/2026"
PAID = NewPayment(
    Decimal("1200.00"),
    "PEN",
    date(2026, 11, 14),
    Account(code="BA-PEN", name="Banco A", currency="PEN", sheet_code="A S/"),
    "jpg",
)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    """Expenses point at catalog parties, so they go before and after each test."""
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


@dataclass(frozen=True)
class _Fakes:
    folders: FakeFolders = field(default_factory=lambda: FakeFolders("root"))
    sheet: FakeSheet = field(default_factory=FakeSheet)


def _chat(
    pool: Pool, tmp_path: Path, channel: Channel, *, sender: str = OWNER, fakes: _Fakes | None = None
) -> CatalogChat:
    fakes = fakes or _Fakes()
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=fakes.folders,
        sheets=fakes.sheet,
        reader=FakeReader({PROOF: FileText(PROOF_TEXT), FEE_PROOF: FileText(FEE_TEXT)}),
        media=FakeMedia(),
        data_dir=tmp_path,
    )
    chat = CatalogChat(pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=sender)
    chat.erp_modules = {"expenses": SETTINGS, "bank": BANK}
    return chat


async def _expense(pool: Pool, *, creator: str = OWNER, paid: bool = False) -> Expense:
    async with pool.connection() as conn:
        party = await add_party(conn, "Grifo Sur")
        category = await category_id(conn, "Combustible")
        new = NewExpense(2026, 11, (), party, "Grifo Sur", category, True, PAID if paid else None)
        return await expenses.open_expense(conn, new, actor=creator, now=OPENED)


async def _stored(pool: Pool, expense: Expense) -> Expense:
    async with pool.connection() as conn:
        found = await expenses.get(conn, expense.id)
    assert found is not None
    return found


async def _pay(chat: CatalogChat, expense: Expense) -> Replies:
    await chat.press(f"gas_pay_{expense.id}")
    return await chat.send_file("proof.jpg", "image/jpeg", PROOF)


def _titles(replies: Replies) -> list[str]:
    return [b.title for b in replies[-1].buttons]


async def _cover(pool: Pool, holder: str) -> None:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT now()")
        row = await cur.fetchone()
        assert row is not None
        cover = store.Cover(holder, OTHER, frozenset({"gastos"}), row[0] + timedelta(days=1))
        await store.add_cover(conn, cover, OWNER, row[0])


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_second_payment_adds_its_proof_and_book_row(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G14: GA-015, ``Pago_02.jpg``, a second sheet row and both payments on the card."""
    expense = await _expense(db_pool, paid=True)
    fakes = _Fakes()
    chat = _chat(db_pool, tmp_path, channel, fakes=fakes)

    replies = await _pay(chat, expense)

    assert [r.rule_id for r in replies] == ["GA-015", "GA-009"]
    assert replies[0].text == (
        "Gastos · G-2026-11-01\n"
        "Pago de S/ 300.00 registrado (Banco A · PEN, 20/11/2026). Fila agregada al libro de bancos."
    )
    assert "(pagado S/ 1,500.00)" in replies[1].text
    proofs = fakes.folders.mkdir(
        "root/2026/11/Compras - Pagos/01_Grifo Sur -- FACTURA PENDIENTE/Comprobantes"
    )
    assert fakes.folders.files_in(proofs)["Pago_02.jpg"] == PROOF
    assert len(fakes.sheet.writes) == 2
    async with db_pool.connection() as conn:
        assert len(await expenses.book_rows(conn, expense.id)) == 2


async def test_a_currency_with_no_account_asks_the_amount_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-G7: GA-036 and GA-004, never another currency's account."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path, "telegram")
    await chat.press(f"gas_pay_{expense.id}")
    asked = await chat.send_file("proof.jpg", "image/jpeg", b"unread proof")
    await chat.send("US$ 500")
    replies = await chat.send("20/11/2026")

    assert [r.rule_id for r in asked] == ["GA-004"]
    assert [r.rule_id for r in replies] == ["GA-036", "GA-004"]


async def test_paying_over_the_invoice_total_says_so(db_pool: Pool, tmp_path: Path) -> None:
    """R-G14: ``pagado de más`` against the invoice total."""
    expense = await _expense(db_pool, paid=True)
    invoice = InvoiceFile("factura", "F001-1", Decimal("1200.00"), "PEN", "file", "Factura F001-1.pdf")
    async with db_pool.connection() as conn:
        await changes.file_invoice(conn, expense.id, invoice, actor=OWNER, now=OPENED)
    chat = _chat(db_pool, tmp_path, "telegram")

    replies = await _pay(chat, expense)

    assert "(pagado de más)" in replies[-1].text


@pytest.mark.parametrize("channel", CHANNELS)
async def test_text_instead_of_the_proof_asks_again(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G14: GA-011 until a file comes."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path, channel)

    asked = await chat.press(f"gas_pay_{expense.id}")
    again = await chat.send("ya pagué")

    assert [r.rule_id for r in (*asked, *again)] == ["GA-011", "GA-011"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_changing_the_category_shows_it_and_audits_both(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G12, R-G25: the new category on the card, old and new in the audit row."""
    expense = await _expense(db_pool)
    async with db_pool.connection() as conn:
        tolls = await category_id(conn, "Peajes y estacionamiento")
    chat = _chat(db_pool, tmp_path, channel)

    page = await chat.press(f"gas_recat_{expense.id}")
    while not any(b.id.startswith(f"gas_setcat_{tolls}_") for b in page[0].buttons):
        page = await chat.press(next(b.id for b in page[0].buttons if b.id.startswith("gas_recats_")))
    card = await chat.press(next(b.id for b in page[0].buttons if b.id.startswith(f"gas_setcat_{tolls}_")))

    assert "Grifo Sur · Peajes y estacionamiento" in card[0].text
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT detail FROM k_audit WHERE action = 'category_changed'")
        rows = await cur.fetchall()
    assert rows == [({"old": {"category_id": expense.category_id}, "fields": {"category_id": tolls}},)]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_cancelling_keeps_the_number_and_leaves_pending(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G12: GA-016, then the card says it is cancelled and it is no longer pending."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path, channel)

    asked = await chat.press(f"gas_void_{expense.id}")
    card = await chat.choose("gas_voidok_si")
    pending = await chat.press("gas_pending")

    assert asked[0].rule_id == "GA-016"
    assert _titles(asked) == ["Anular", "Volver"]
    assert card[0].text.endswith("\nAnulado")
    assert _titles(card) == ["Volver"]
    assert [r.rule_id for r in pending] == ["GA-035"]
    stored = await _stored(db_pool, expense)
    assert (stored.state, stored.number, stored.folder_name) == (
        "cancelled",
        expense.number,
        expense.folder_name,
    )


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_stale_cancel_of_a_paid_expense_shows_its_card(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G12: nothing is cancelled once a payment exists."""
    expense = await _expense(db_pool, paid=True)
    chat = _chat(db_pool, tmp_path, channel)

    replies = await chat.press(f"gas_void_{expense.id}")

    assert [r.rule_id for r in replies] == ["GA-009"]
    assert "Anular" not in _titles(replies)
    assert (await _stored(db_pool, expense)).state == "open"


async def test_a_payment_between_the_question_and_the_answer_stops_the_cancel(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G12: the confirmation checks the payments again."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path, "telegram")
    asked = await chat.press(f"gas_void_{expense.id}")
    async with db_pool.connection() as conn:
        await changes.add_payment(conn, expense.id, PAID, actor=OWNER, now=OPENED)

    replies = await chat.press(asked[0].buttons[0].id)

    assert [r.rule_id for r in replies] == ["GA-009"]
    assert (await _stored(db_pool, expense)).state == "open"


async def test_the_void_confirm_losing_to_a_payment_shows_the_card(
    db_pool: Pool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-G12: when the cancelled check is stale, the confirm shows the current card, not K-001."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path, "telegram")
    asked = await chat.press(f"gas_void_{expense.id}")
    async with db_pool.connection() as conn:
        await changes.add_payment(conn, expense.id, PAID, actor=OWNER, now=OPENED)

    async def stale_unpaid(ctx: Any, expense_id: int | None) -> Expense | None:
        return await screens_actions.allowed_expense(ctx, expense_id, "cancel")

    monkeypatch.setattr(screens_actions, "_unpaid", stale_unpaid)
    replies = await chat.press(asked[0].buttons[0].id)

    assert [r.rule_id for r in replies] == ["GA-009"]
    assert "Anular" not in _titles(replies)
    assert (await _stored(db_pool, expense)).state == "open"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_ga011_of_pay_shows_the_card(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-K46: GA-011 of "Registrar pago" has "Volver" that shows the card."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path, channel)

    asked = await chat.press(f"gas_pay_{expense.id}")
    back = next(b for b in asked[-1].buttons if b.title == "Volver")
    card = await chat.press(back.id)

    assert [r.rule_id for r in asked] == ["GA-011"]
    assert back.id == f"gas_card_{expense.id}"
    assert [r.rule_id for r in card] == ["GA-009"]
    assert expense.number in card[0].text


async def test_volver_on_the_payment_account_question_asks_ga011_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: GA-005 "Volver" asks GA-011 again."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path, "telegram")
    chat.erp_modules["bank"] = {
        "accounts": [
            {"code": "BA-PEN", "name": "Banco A", "currency": "PEN", "sheet_code": "A S/"},
            {"code": "BCP-PEN", "name": "Banco B", "currency": "PEN", "sheet_code": "B S/"},
        ]
    }
    await chat.press(f"gas_pay_{expense.id}")

    asked = await chat.send_file("proof.jpg", "image/jpeg", PROOF)
    back = next(b for b in asked[-1].buttons if b.title == "Volver")
    again = await chat.press(back.id)

    assert [r.rule_id for r in asked] == ["GA-005"]
    assert [r.rule_id for r in again] == ["GA-011"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_ga004_of_pay_asks_ga011_again(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: "Volver" on GA-004 of "Registrar pago" asks GA-011 again."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path, channel)
    await chat.press(f"gas_pay_{expense.id}")

    asked = await chat.send_file("proof.jpg", "image/jpeg", b"unread proof")
    back = next(b.id for b in asked[-1].buttons if b.title == "Volver")
    again = await chat.press(back)

    assert [r.rule_id for r in asked] == ["GA-004"]
    assert [r.rule_id for r in again] == ["GA-011"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_change_category_goes_to_the_card_and_later_page_to_page_one(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: GA-007 page 1 "Volver" goes to the card; page 2 "Volver" goes to page 1."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path, channel)

    first = await chat.press(f"gas_recat_{expense.id}")
    root = first[-1].buttons[-1]
    more = next(b for b in first[-1].buttons if b.title == "Más")
    later = await chat.press(more.id)
    page_back = later[-1].buttons[-1]
    first_again = await chat.press(page_back.id)
    card = await chat.press(root.id)
    token = more.id.rsplit("_", 1)[1]

    assert [r.rule_id for r in first] == ["GA-007"]
    assert len(first[-1].buttons) <= 10
    assert (root.title, root.id) == ("Volver", f"gas_card_{expense.id}")
    assert len(later[-1].buttons) <= 10
    assert (page_back.title, page_back.id) == ("Volver", f"gas_recats_0_{token}")
    assert [r.rule_id for r in first_again] == ["GA-007"]
    assert [b.id for b in first_again[-1].buttons] == [b.id for b in first[-1].buttons]
    assert [r.rule_id for r in card] == ["GA-009"]
    assert expense.number in card[0].text


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_cover_pays_but_may_not_change_the_category(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G23: a ``gastos`` cover registers a payment; "Cambiar categoría" is K-002."""
    expense = await _expense(db_pool, creator=OTHER)
    chat = _chat(db_pool, tmp_path, channel, sender=DB_CHATTER)
    await _cover(db_pool, await chat.ready())

    paid = await _pay(chat, expense)
    refused = await chat.press(f"gas_recat_{expense.id}")

    assert [r.rule_id for r in paid] == ["GA-015", "GA-009"]
    assert [r.rule_id for r in refused] == ["K-002"]


async def test_a_payment_amount_read_among_several_is_saved_only_after_a_yes(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G4, E-D885: with one account nothing else is asked in "Registrar pago", so GA-731 comes first."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path, "telegram")
    await chat.press(f"gas_pay_{expense.id}")

    asked = await chat.send_file("proof.jpg", "image/jpeg", FEE_PROOF)
    async with db_pool.connection() as conn:
        unsaved = await expenses.book_rows(conn, expense.id)
    saved = await chat.press(next(b.id for b in asked[-1].buttons if b.title == "Sí"))

    assert [r.rule_id for r in asked] == ["GA-731"]
    assert unsaved == []
    assert "Pago de S/ 300.00 registrado" in saved[0].text


async def test_a_typed_payment_amount_is_the_one_saved(db_pool: Pool, tmp_path: Path) -> None:
    """R-G4, E-D885: an amount typed at GA-731 in "Registrar pago" is saved, not the one read."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path, "telegram")
    await chat.press(f"gas_pay_{expense.id}")

    await chat.send_file("proof.jpg", "image/jpeg", FEE_PROOF)
    saved = await chat.send("303.50")

    assert "Pago de S/ 303.50 registrado" in saved[0].text
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT amount, currency FROM expenses_payments WHERE expense_id = %s", (expense.id,)
        )
        assert await cur.fetchall() == [(Decimal("303.50"), "PEN")]
        assert len(await expenses.book_rows(conn, expense.id)) == 1


_TWO_ACCOUNTS = {
    "accounts": [
        {"code": "BA-PEN", "name": "Banco A", "currency": "PEN", "sheet_code": "A S/"},
        {"code": "BCP-PEN", "name": "Banco B", "currency": "PEN", "sheet_code": "B S/"},
    ]
}


async def _overpaid_expense(pool: Pool) -> Expense:
    """An expense paid 300.00 whose invoice is 250.00: 50.00 over."""
    expense = await _expense(pool, paid=True)
    async with pool.connection() as conn:
        invoice = InvoiceFile("factura", "FF02-2830", Decimal("250.00"), "PEN", "file-1", "Factura.pdf")
        await changes.file_invoice(conn, expense.id, invoice, actor=OWNER, now=OPENED)
    return expense


async def test_the_refund_asks_which_account_it_arrived_in(db_pool: Pool, tmp_path: Path) -> None:
    """R-G7: the refund's account question is GA-748, and a typed word asks it again."""
    expense = await _overpaid_expense(db_pool)
    chat = _chat(db_pool, tmp_path, "telegram")
    chat.erp_modules["bank"] = _TWO_ACCOUNTS
    amount = await chat.press(f"gas_refund_{expense.id}")
    assert [r.rule_id for r in amount] == ["GA-734"]

    asked = await chat.press(amount[-1].buttons[0].id)

    assert [r.rule_id for r in asked] == ["GA-748"]
    assert asked[0].text.endswith("¿A qué cuenta llegó la devolución?")
    typed = await chat.send("hola")
    assert [r.rule_id for r in typed] == ["GA-748"]


async def test_the_payment_flows_still_ask_ga005(db_pool: Pool, tmp_path: Path) -> None:
    """R-G7: "Registrar pago" keeps "¿De qué cuenta salió el pago?"."""
    expense = await _expense(db_pool, paid=True)
    chat = _chat(db_pool, tmp_path, "telegram")
    chat.erp_modules["bank"] = _TWO_ACCOUNTS
    await chat.press(f"gas_pay_{expense.id}")

    asked = await chat.send_file("proof.jpg", "image/jpeg", PROOF)

    assert [r.rule_id for r in asked] == ["GA-005"]
    assert asked[0].text.endswith("¿De qué cuenta salió el pago?")
