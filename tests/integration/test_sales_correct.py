"""Correcting a payment and its book row (R-Q44)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    SENDER,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.expenses_fakes import FakeFolders, FakeSheet
from integration.sales_chat import sales_deps
from integration.sales_pay_chat import (  # noqa: F401  clean_payments is autouse once imported
    PHOTO,
    add_customer,
    add_quote,
    ask_payment,
    clean_payments,
    pay_chat,
    rows,
)
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.sales import payments, records
from invoicebot.modules.sales.audit import By
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

_RECEIPT = "SELECT amount, arrived_on, account_code, evidence_name FROM sales_receipts"
_QUOTE = "SELECT pay_state, favor_amount FROM sales_quotes WHERE id = %s"
_SHARES = "SELECT quote_id, amount FROM sales_shares ORDER BY quote_id"
_BOOK = "SELECT sheet_code, row_date, in_pen, in_usd FROM expenses_book_rows"


def _chat(pool: Pool, tmp_path: Path, channel: Channel = "telegram") -> CatalogChat:
    folders = FakeFolders("root")
    folders.add_top_folder("example-operations-folder-id")
    return pay_chat(pool, tmp_path, channel, deps=sales_deps(folders, FakeSheet()))


def _button(replies: Replies, title: str) -> str:
    return next(b.id for reply in replies for b in reply.buttons if b.title == title)


async def _confirm(chat: CatalogChat, shown: Replies) -> Replies:
    return await chat.press(_button(shown, "Confirmar"))


async def _paid(chat: CatalogChat, quote_id: int, amount: str = "600") -> str:
    """Register a partial payment; return its "Corregir monto" button."""
    answered = await _confirm(chat, await ask_payment(chat, quote_id, amount))
    return _button(answered, "Corregir monto")


async def _again(chat: CatalogChat, fix: str, amount: str, account: str = "usd") -> Replies:
    """From "Corregir monto" to the card of VE-059."""
    asked = await chat.press(fix)
    assert asked[-1].rule_id == "VE-075"
    accounts = await chat.send(amount)
    replies = await chat.press(next(b.id for b in accounts[-1].buttons if b.id.endswith(f"_{account}")))
    if replies[-1].rule_id == "VE-056":
        replies = await chat.send(amount)
    return await chat.send_file("voucher2.jpg", "image/jpeg", PHOTO)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_correct_amount(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q44: the receipt, its share, the pay state and the book row change; the evidence is the next."""
    quote_id = await add_quote(db_pool, "COT-2027-001")
    chat = _chat(db_pool, tmp_path, channel)
    fix = await _paid(chat, quote_id)
    done = await _confirm(chat, await _again(chat, fix, "1000"))
    assert done[-1].rule_id == "VE-076"
    assert "1,000" in done[-1].text
    [(amount, _, account, name)] = await rows(db_pool, _RECEIPT)
    assert (amount, account, name) == (Decimal(1000), "usd", "pago_02.jpg")
    assert await rows(db_pool, _SHARES) == [(quote_id, Decimal(1000))]
    assert await rows(db_pool, _QUOTE, (quote_id,)) == [("paid", None)]
    assert [row[3] for row in await rows(db_pool, _BOOK)] == [Decimal(1000)]


async def test_correct_date_and_account(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q44: the row moves to the other account's column and the typed day."""
    quote_id = await add_quote(db_pool, "COT-2027-001")
    chat = _chat(db_pool, tmp_path)
    fix = await _paid(chat, quote_id)
    shown = await _again(chat, fix, "600", account="pen")
    await chat.press(_button(shown, "Cambiar fecha"))
    shown = await chat.send("02/01/2026")
    done = await _confirm(chat, shown)
    assert done[-1].rule_id == "VE-076"
    assert await rows(db_pool, _BOOK) == [("BANCOA", date(2026, 1, 2), Decimal(600), None)]


async def test_row_not_found(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q44: a row that is not there is reported; the payment is still corrected."""
    quote_id = await add_quote(db_pool, "COT-2027-001")
    chat = _chat(db_pool, tmp_path)
    fix = await _paid(chat, quote_id)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE expenses_book_rows SET state = 'gone'")
    done = await _confirm(chat, await _again(chat, fix, "700"))
    assert done[-1].rule_id == "VE-077"
    assert await rows(db_pool, _SHARES) == [(quote_id, Decimal(700))]


async def test_another_person_refused(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q44: only the registrar and the admin."""
    quote_id = await add_quote(db_pool, "COT-2027-001")
    chat = _chat(db_pool, tmp_path)
    fix = await _paid(chat, quote_id)
    other = pay_chat(db_pool, tmp_path, "telegram", sender=SENDER)
    person = await other.ready()
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_grants (profile_id, area, granted_by, granted_at) "
            "VALUES (%s, 'ventas', %s, now())",
            (person, person),
        )
        # The quotation is theirs to see; the payment is not theirs to correct.
        await conn.execute("UPDATE sales_quotes SET created_by = %s", (person,))
    replies = await other.press(fix)
    assert replies[-1].rule_id == "VE-051"


async def test_favor_appears_and_goes(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q44, R-Q42: correcting above the total keeps the extra; correcting down takes it back."""
    quote_id = await add_quote(db_pool, "COT-2027-001")
    chat = _chat(db_pool, tmp_path)
    fix = await _paid(chat, quote_id)
    over = await _confirm(chat, await _again(chat, fix, "1200"))
    assert over[-1].rule_id == "VE-063"
    done = await chat.press(_button(over, "Queda a favor"))
    assert done[-1].rule_id == "VE-076"
    assert await rows(db_pool, _QUOTE, (quote_id,)) == [("paid", Decimal(200))]
    await _confirm(chat, await _again(chat, fix, "500"))
    assert await rows(db_pool, _QUOTE, (quote_id,)) == [("partial", None)]


async def test_split_receipt_is_asked_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q44: a split payment asks its parts again and settles both quotations."""
    customer = await add_customer(db_pool)
    first = await add_quote(db_pool, "COT-2027-001", customer_id=customer, state="accepted")
    second = await add_quote(db_pool, "COT-2027-002", "600", customer_id=customer, state="accepted")
    chat = _chat(db_pool, tmp_path)
    over = await _confirm(chat, await ask_payment(chat, first, "1200"))
    await chat.press(_button(over, "Repartir"))
    answered = await _confirm(chat, await chat.send("1000"))
    fix = _button([reply for reply in answered if reply.rule_id == "VE-061"], "Corregir monto")
    asked = await _confirm(chat, await _again(chat, fix, "900"))
    assert asked[-1].rule_id == "VE-064"
    done = await _confirm(chat, await chat.send("500"))
    assert done[-1].rule_id == "VE-076"
    # The button is under the part-paid second quotation, so it is the one asked first.
    assert await rows(db_pool, _SHARES) == [(first, Decimal(400)), (second, Decimal(500))]


async def test_a_payment_that_settles_at_once_is_corrected(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q44, E-D341: VE-062 carries "Corregir monto" alone."""
    quote_id = await add_quote(db_pool, "COT-2027-001")
    chat = _chat(db_pool, tmp_path)
    answered = await _confirm(chat, await ask_payment(chat, quote_id, "1000"))
    assert answered[-1].rule_id == "VE-062"
    assert [b.title for b in answered[-1].buttons] == ["Corregir monto", "Volver"]
    done = await _confirm(chat, await _again(chat, answered[-1].buttons[0].id, "900"))
    assert done[-1].rule_id == "VE-076"
    assert await rows(db_pool, _QUOTE, (quote_id,)) == [("partial", None)]


async def test_a_payment_above_the_total_is_corrected(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q44, E-D341: VE-067 carries it too."""
    quote_id = await add_quote(db_pool, "COT-2027-001")
    chat = _chat(db_pool, tmp_path)
    over = await _confirm(chat, await ask_payment(chat, quote_id, "1200"))
    answered = await chat.press(_button(over, "Queda a favor"))
    assert answered[-1].rule_id == "VE-067"
    assert [b.title for b in answered[-1].buttons] == ["Corregir monto", "Volver"]
    done = await _confirm(chat, await _again(chat, answered[-1].buttons[0].id, "1000"))
    assert done[-1].rule_id == "VE-076"
    assert await rows(db_pool, _QUOTE, (quote_id,)) == [("paid", None)]


async def _two_with_favor(pool: Pool, chat: CatalogChat) -> tuple[int, str]:
    """1,000 owed: 600, then 600 that leaves 200 in favour; the first one's "Corregir monto"."""
    quote_id = await add_quote(pool, "COT-2027-001")
    fix = await _paid(chat, quote_id)
    over = await _confirm(chat, await ask_payment(chat, quote_id, "600"))
    await chat.press(_button(over, "Queda a favor"))
    return quote_id, fix


@pytest.mark.parametrize(
    ("amount", "second", "state", "favor"),
    [("300", 600, "partial", None), ("500", 500, "paid", Decimal(100))],
)
async def test_correcting_an_earlier_payment_uses_the_favor(
    db_pool: Pool, tmp_path: Path, amount: str, second: int, state: str, favor: Decimal | None
) -> None:
    """R-Q44, R-Q42, E-D343: no money stays in favour while the quotation owes."""
    chat = _chat(db_pool, tmp_path)
    quote_id, fix = await _two_with_favor(db_pool, chat)
    done = await _confirm(chat, await _again(chat, fix, amount))
    assert done[-1].rule_id == "VE-076"
    shares = "SELECT amount FROM sales_shares ORDER BY receipt_id"
    assert await rows(db_pool, shares) == [(Decimal(amount),), (Decimal(second),)]
    assert await rows(db_pool, _QUOTE, (quote_id,)) == [(state, favor)]


async def test_a_correction_that_waited_reads_the_moved_favor(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q44, E-D343: the receipt read before another correction moved its favour is not trusted."""
    chat = _chat(db_pool, tmp_path)
    quote_id, fix = await _two_with_favor(db_pool, chat)
    [(second_id,)] = await rows(db_pool, "SELECT max(id) FROM sales_receipts")
    async with db_pool.connection() as conn:
        stale = await payments.get_receipt(conn, second_id)
    assert stale is not None
    await _confirm(chat, await _again(chat, fix, "300"))
    account = expenses_api.Account(code="usd", name="USD", currency="USD", sheet_code="BANCOB")
    income = expenses_api.NewIncome(account, stale.arrived_on, Decimal(600), "USD", "pago")
    async with db_pool.connection() as conn:
        quote = await records.get_quote(conn, quote_id, lock=True)
        assert quote is not None
        new = payments.NewReceipt(Decimal(600), "jpg", income, (payments.Share(quote, Decimal(600)),))
        await payments.rewrite(conn, By(stale.created_by, datetime.now(UTC)), stale, new)
    assert await rows(db_pool, _QUOTE, (quote_id,)) == [("partial", None)]


async def test_the_favor_of_two_payments_is_used_in_their_order(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q44, E-D343: the first registered gives first, no more than is owed; the money is unchanged."""
    chat = _chat(db_pool, tmp_path)
    quote_id = await add_quote(db_pool, "COT-2027-001")
    first = await _paid(chat, quote_id, "300")
    second = await _paid(chat, quote_id, "300")
    over = await _confirm(chat, await ask_payment(chat, quote_id, "600"))
    await chat.press(_button(over, "Queda a favor"))
    raised = await _confirm(chat, await _again(chat, second, "500"))
    await chat.press(_button(raised, "Queda a favor"))
    await _confirm(chat, await _again(chat, first, "50"))
    amounts = "SELECT amount FROM sales_receipts ORDER BY id"
    assert await rows(db_pool, amounts) == [(Decimal(50),), (Decimal(500),), (Decimal(600),)]
    shares = "SELECT amount FROM sales_shares ORDER BY receipt_id"
    assert await rows(db_pool, shares) == [(Decimal(50),), (Decimal(500),), (Decimal(450),)]
    assert await rows(db_pool, _QUOTE, (quote_id,)) == [("paid", Decimal(150))]
    moved = "SELECT detail->>'amount' FROM k_audit WHERE action = 'favor_applied' ORDER BY id"
    assert await rows(db_pool, moved) == [("200.00",), ("50.00",)]


async def _move(pool: Pool, receipt_id: int, to_quote: int, amount: str, part: str) -> None:
    """Correct a receipt so that ``to_quote`` is its only share."""
    account = expenses_api.Account(code="usd", name="USD", currency="USD", sheet_code="BANCOB")
    async with pool.connection() as conn:
        old = await payments.get_receipt(conn, receipt_id, lock=True)
        quote = await records.get_quote(conn, to_quote, lock=True)
        assert old is not None
        assert quote is not None
        income = expenses_api.NewIncome(account, old.arrived_on, Decimal(amount), "USD", "pago")
        shares = (payments.Share(quote, Decimal(part)),)
        new = payments.NewReceipt(Decimal(amount), "jpg", income, shares)
        await payments.rewrite(conn, By(old.created_by, datetime.now(UTC)), old, new)


async def test_a_removed_quotation_loses_its_favor(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q44, R-Q42: the favour leaves with the payment; the quotation that takes it keeps the extra."""
    chat = _chat(db_pool, tmp_path)
    customer = await add_customer(db_pool)
    first = await add_quote(db_pool, "COT-2027-001", customer_id=customer)
    second = await add_quote(db_pool, "COT-2027-002", "600", customer_id=customer)
    over = await _confirm(chat, await ask_payment(chat, first, "1200"))
    await chat.press(_button(over, "Queda a favor"))
    [(receipt_id,)] = await rows(db_pool, "SELECT id FROM sales_receipts")
    await _move(db_pool, receipt_id, second, "1200", "600")
    assert await rows(db_pool, _SHARES) == [(second, Decimal(600))]
    assert await rows(db_pool, _QUOTE, (first,)) == [("pending", None)]
    assert await rows(db_pool, _QUOTE, (second,)) == [("paid", Decimal(600))]


async def test_a_removed_quotation_loses_a_partly_moved_favor(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q44, E-D343: favour already moved into the removed share leaves with it, and so does the rest."""
    chat = _chat(db_pool, tmp_path)
    first, fix = await _two_with_favor(db_pool, chat)
    await _confirm(chat, await _again(chat, fix, "500"))  # 100 of the 200 moves into the second share
    second = await add_quote(db_pool, "COT-2027-002", "500", customer_id=await add_customer(db_pool, "Dos"))
    [(receipt_id,)] = await rows(db_pool, "SELECT max(id) FROM sales_receipts")
    await _move(db_pool, receipt_id, second, "600", "500")
    assert await rows(db_pool, _SHARES) == [(first, Decimal(500)), (second, Decimal(500))]
    assert await rows(db_pool, _QUOTE, (first,)) == [("partial", None)]
    assert await rows(db_pool, _QUOTE, (second,)) == [("paid", Decimal(100))]
