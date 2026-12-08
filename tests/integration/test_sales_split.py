"""More than is owed: shared among the customer's quotations, or kept in favour (R-Q42)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.expenses_fakes import FakeFolders, FakeSheet
from integration.sales_chat import sales_deps
from integration.sales_pay_chat import (  # noqa: F401  clean_payments is autouse once imported
    add_customer,
    add_quote,
    ask_payment,
    clean_payments,
    pay_chat,
    rows,
)
from invoicebot.modules.sales import payments
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

_SHARES = (
    "SELECT q.number, s.amount, q.pay_state, q.favor_amount FROM sales_shares s "
    "JOIN sales_quotes q ON q.id = s.quote_id ORDER BY q.id"
)


def _chat(pool: Pool, tmp_path: Path, channel: Channel = "telegram") -> CatalogChat:
    folders = FakeFolders("root")
    folders.add_top_folder("example-operations-folder-id")
    return pay_chat(pool, tmp_path, channel, deps=sales_deps(folders, FakeSheet()))


async def _owed(pool: Pool, *totals: str) -> list[int]:
    """Accepted quotations of one customer, oldest first."""
    customer = await add_customer(pool)
    return [
        await add_quote(pool, f"COT-2027-00{n}", total, customer_id=customer, state="accepted")
        for n, total in enumerate(totals, start=1)
    ]


def _press(replies: Replies, title: str) -> str:
    return next(b.id for b in replies[-1].buttons if b.title == title)


async def _over(chat: CatalogChat, quote_id: int, amount: str) -> Replies:
    shown = await ask_payment(chat, quote_id, amount)
    return await chat.press(_press(shown, "Confirmar"))


@pytest.mark.parametrize("channel", CHANNELS)
async def test_split_between_two(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q42: one receipt, a share each, one book row naming both."""
    first, _ = await _owed(db_pool, "1000", "600")
    chat = _chat(db_pool, tmp_path, channel)
    asked = await _over(chat, first, "1600")
    assert asked[-1].rule_id == "VE-063"
    assert [b.title for b in asked[-1].buttons] == ["Repartir", "Queda a favor", "Corregir monto"]
    part = await chat.press(_press(asked, "Repartir"))
    assert part[-1].rule_id == "VE-064"
    check = await chat.send("1000")
    assert check[-1].rule_id == "VE-065"

    done = await chat.press(_press(check, "Confirmar"))

    assert [r.rule_id for r in done if r.rule_id in ("VE-062", "VE-061")] == ["VE-062", "VE-062"]
    assert await rows(db_pool, _SHARES) == [
        ("COT-2027-001", Decimal("1000.00"), "paid", None),
        ("COT-2027-002", Decimal("600.00"), "paid", None),
    ]
    [(concept, amount)] = await rows(db_pool, "SELECT concept, in_usd FROM expenses_book_rows")
    assert concept.endswith("COT-2027-001, COT-2027-002")
    assert amount == Decimal("1600.00")
    assert await rows(db_pool, "SELECT count(*) FROM sales_shares WHERE file_id IS NULL") == [(0,)]


async def test_split_among_three(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q42: asked quotation by quotation; the last takes the rest."""
    first, _, _ = await _owed(db_pool, "1000", "600", "500")
    chat = _chat(db_pool, tmp_path)
    await chat.press(_press(await _over(chat, first, "1900"), "Repartir"))
    again = await chat.send("1000")
    assert again[-1].rule_id == "VE-064"
    check = await chat.send("500")

    await chat.press(_press(check, "Confirmar"))

    assert [row[1] for row in await rows(db_pool, _SHARES)] == [
        Decimal("1000.00"),
        Decimal("500.00"),
        Decimal("400.00"),
    ]


async def test_parts_that_do_not_add_up_are_asked_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q42: VE-066, and nothing is saved; a part above what that one owes is refused."""
    first, _ = await _owed(db_pool, "1000", "600")
    chat = _chat(db_pool, tmp_path)
    await chat.press(_press(await _over(chat, first, "1500"), "Repartir"))

    assert (await chat.send("1001"))[-1].rule_id == "VE-064"
    assert (await chat.send("800"))[-1].rule_id == "VE-066"
    assert await rows(db_pool, "SELECT count(*) FROM sales_receipts") == [(0,)]


async def test_the_other_paid_meanwhile_asks_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q42: a share that no longer fits is not written."""
    first, second = await _owed(db_pool, "1000", "600")
    chat = _chat(db_pool, tmp_path)
    await chat.press(_press(await _over(chat, first, "1600"), "Repartir"))
    check = await chat.send("1000")
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE sales_quotes SET pay_state = 'closed' WHERE id = %s", (second,))

    replies = await chat.press(_press(check, "Confirmar"))

    assert replies[-1].rule_id == "VE-063"
    assert "Repartir" not in [b.title for b in replies[-1].buttons]
    assert await rows(db_pool, "SELECT count(*) FROM sales_receipts") == [(0,)]


async def test_extra_stays_in_favour(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q42: the share is what was owed, the extra is "a favor" and the row has it all."""
    [first] = await _owed(db_pool, "1000")
    chat = _chat(db_pool, tmp_path)
    asked = await _over(chat, first, "1050")
    assert [b.title for b in asked[-1].buttons] == ["Queda a favor", "Corregir monto"]

    done = await chat.press(_press(asked, "Queda a favor"))

    assert done[-1].rule_id == "VE-067"
    assert "USD 50.00" in done[-1].text
    assert await rows(db_pool, _SHARES) == [("COT-2027-001", Decimal("1000.00"), "paid", Decimal("50.00"))]
    assert await rows(db_pool, "SELECT in_usd FROM expenses_book_rows") == [(Decimal("1050.00"),)]


async def test_correct_amount_asks_the_amount(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q42: "Corregir monto" starts the payment again from the amount."""
    [first] = await _owed(db_pool, "1000")
    chat = _chat(db_pool, tmp_path)
    asked = await _over(chat, first, "1050")

    replies = await chat.press(_press(asked, "Corregir monto"))

    assert replies[-1].rule_id == "VE-054"


async def test_split_pressed_after_the_other_closed(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q42: "Repartir" with nothing else owed any more asks again, without it."""
    first, second = await _owed(db_pool, "1000", "600")
    chat = _chat(db_pool, tmp_path)
    asked = await _over(chat, first, "1600")
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE sales_quotes SET pay_state = 'closed' WHERE id = %s", (second,))

    replies = await chat.press(_press(asked, "Repartir"))

    assert replies[-1].rule_id == "VE-063"
    assert "Repartir" not in [b.title for b in replies[-1].buttons]


async def test_confirm_of_an_older_split_writes_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q42: after "Cambiar", the older "Confirmar" does not confirm the new parts."""
    first, _ = await _owed(db_pool, "1000", "600")
    chat = _chat(db_pool, tmp_path)
    await chat.press(_press(await _over(chat, first, "1600"), "Repartir"))
    older = await chat.send("1000")
    await chat.press(_press(older, "Cambiar"))
    await chat.send("1000")

    await chat.press(_press(older, "Confirmar"))

    assert await rows(db_pool, "SELECT count(*) FROM sales_receipts") == [(0,)]


async def test_a_replaced_evidence_is_not_marked_as_saved(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q44: an upload that finishes after a correction leaves the new evidence waiting."""
    [first] = await _owed(db_pool, "1000")
    chat = _chat(db_pool, tmp_path)
    await _over(chat, first, "400")
    [(receipt, name)] = await rows(db_pool, "SELECT id, evidence_name FROM sales_receipts")
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE sales_shares SET file_id = NULL")
        await conn.execute("UPDATE sales_receipts SET evidence_name = 'pago_02.jpg'")
        await payments.set_evidence_file(conn, receipt, first, name, "old-file")

    assert await rows(db_pool, "SELECT file_id FROM sales_shares") == [(None,)]
