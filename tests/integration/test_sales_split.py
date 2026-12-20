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
    PHOTO,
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
    assert [b.title for b in asked[-1].buttons] == [
        "Repartir",
        "Queda a favor",
        "Corregir monto",
        "Cancelar",
    ]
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


async def test_split_that_stops_early_shows_ve_065_without_crashing(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: parts that cover the amount before the last quotation show VE-065 and save only those."""
    first, _, _, _ = await _owed(db_pool, "1000", "600", "400", "300")
    chat = _chat(db_pool, tmp_path)
    await chat.press(_press(await _over(chat, first, "1600"), "Repartir"))
    part = await chat.send("1000")
    assert part[-1].rule_id == "VE-064"

    check = await chat.send("600")

    assert check[-1].rule_id == "VE-065"
    assert "USD 1,000.00 a COT-2027-001" in check[-1].text
    assert "USD 600.00 a COT-2027-002" in check[-1].text
    assert "COT-2027-003" not in check[-1].text
    assert "COT-2027-004" not in check[-1].text
    again = await chat.send("hola")
    assert again[-1].rule_id == "VE-065"

    await chat.press(_press(again, "Confirmar"))

    assert await rows(db_pool, _SHARES) == [
        ("COT-2027-001", Decimal("1000.00"), "paid", None),
        ("COT-2027-002", Decimal("600.00"), "paid", None),
    ]
    assert await rows(db_pool, "SELECT number, pay_state FROM sales_quotes ORDER BY id") == [
        ("COT-2027-001", "paid"),
        ("COT-2027-002", "paid"),
        ("COT-2027-003", "pending"),
        ("COT-2027-004", "pending"),
    ]
    assert await rows(db_pool, "SELECT in_usd FROM expenses_book_rows") == [(Decimal("1600.00"),)]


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
    assert [b.title for b in asked[-1].buttons] == ["Queda a favor", "Corregir monto", "Cancelar"]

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


async def test_volver_on_the_first_part_shows_ve_063(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: "Volver" on the first part's VE-064 shows VE-063, with nothing saved."""
    first, _ = await _owed(db_pool, "1000", "600")
    chat = _chat(db_pool, tmp_path)
    part = await chat.press(_press(await _over(chat, first, "1600"), "Repartir"))
    assert part[-1].rule_id == "VE-064"
    assert [b.title for b in part[-1].buttons] == ["Volver"]

    back = await chat.press(_press(part, "Volver"))

    assert back[-1].rule_id == "VE-063"
    assert await rows(db_pool, "SELECT count(*) FROM sales_receipts") == [(0,)]


async def test_volver_on_the_second_part_asks_the_first_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: "Volver" on the second part's VE-064 asks the first part again and drops the second."""
    first, _, _ = await _owed(db_pool, "1000", "600", "500")
    chat = _chat(db_pool, tmp_path)
    await chat.press(_press(await _over(chat, first, "1900"), "Repartir"))
    asked_second = await chat.send("1000")
    assert asked_second[-1].rule_id == "VE-064"
    assert "¿Cuánto es para COT-2027-002?" in asked_second[-1].text

    asked_first = await chat.press(_press(asked_second, "Volver"))

    assert asked_first[-1].rule_id == "VE-064"
    assert "¿Cuánto es para COT-2027-001?" in asked_first[-1].text
    assert [b.title for b in asked_first[-1].buttons] == ["Volver"]
    again = await chat.send("400")
    assert again[-1].rule_id == "VE-064"
    assert "¿Cuánto es para COT-2027-002?" in again[-1].text
    assert await rows(db_pool, "SELECT count(*) FROM sales_receipts") == [(0,)]


async def test_cambiar_on_ve_065_then_volver_shows_ve_063(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: "Cambiar" on VE-065 asks the parts from the first; its "Volver" goes to VE-063."""
    first, _ = await _owed(db_pool, "1000", "600")
    chat = _chat(db_pool, tmp_path)
    await chat.press(_press(await _over(chat, first, "1600"), "Repartir"))
    check = await chat.send("1000")
    assert check[-1].rule_id == "VE-065"
    assert [b.title for b in check[-1].buttons] == ["Confirmar", "Cambiar", "Cancelar"]

    part = await chat.press(_press(check, "Cambiar"))
    assert part[-1].rule_id == "VE-064"
    back = await chat.press(_press(part, "Volver"))

    assert back[-1].rule_id == "VE-063"
    assert await rows(db_pool, "SELECT count(*) FROM sales_receipts") == [(0,)]


async def test_volver_on_ve_066_goes_before_the_first_part(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: "Volver" on VE-066 goes back to VE-063, before the first part."""
    first, _, _ = await _owed(db_pool, "1000", "600", "500")
    chat = _chat(db_pool, tmp_path)
    await chat.press(_press(await _over(chat, first, "1900"), "Repartir"))
    await chat.send("1000")
    wrong = await chat.send("300")
    assert wrong[-1].rule_id == "VE-066"
    assert [b.title for b in wrong[-1].buttons] == ["Volver"]

    back = await chat.press(_press(wrong, "Volver"))

    assert back[-1].rule_id == "VE-063"
    assert await rows(db_pool, "SELECT count(*) FROM sales_receipts") == [(0,)]


async def test_cancelar_on_ve_063_shows_the_card_and_writes_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: "Cancelar" on VE-063 shows the card and saves nothing."""
    first, _ = await _owed(db_pool, "1000", "600")
    chat = _chat(db_pool, tmp_path)
    over = await _over(chat, first, "1600")
    assert over[-1].rule_id == "VE-063"

    card = await chat.press(_press(over, "Cancelar"))

    assert card[-1].rule_id == "VE-051"
    assert await rows(db_pool, "SELECT count(*) FROM sales_receipts") == [(0,)]
    assert await rows(db_pool, "SELECT count(*) FROM k_focus") == [(0,)]


async def test_cancelar_on_ve_065_shows_the_card_and_writes_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: "Cancelar" on VE-065 shows the card and drops the draft."""
    first, _ = await _owed(db_pool, "1000", "600")
    chat = _chat(db_pool, tmp_path)
    await chat.press(_press(await _over(chat, first, "1600"), "Repartir"))
    check = await chat.send("1000")
    assert check[-1].rule_id == "VE-065"

    card = await chat.press(_press(check, "Cancelar"))

    assert card[-1].rule_id == "VE-051"
    assert await rows(db_pool, "SELECT count(*) FROM sales_receipts") == [(0,)]
    assert await rows(db_pool, "SELECT count(*) FROM k_focus") == [(0,)]


async def test_old_favor_and_confirm_after_changing_the_amount_write_nothing(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K46: after "Volver" and a changed amount, old "Queda a favor" and "Confirmar" write nothing."""
    first, _ = await _owed(db_pool, "1000", "600")
    chat = _chat(db_pool, tmp_path)
    old_over = await _over(chat, first, "1500")
    assert old_over[-1].rule_id == "VE-063"
    await chat.press(_press(old_over, "Repartir"))
    old_check = await chat.send("1000")
    assert old_check[-1].rule_id == "VE-065"
    assert "USD 1,500.00" in old_check[-1].text

    part_again = await chat.press(_press(old_check, "Cambiar"))
    assert part_again[-1].rule_id == "VE-064"
    over_again = await chat.press(_press(part_again, "Volver"))
    assert over_again[-1].rule_id == "VE-063"
    asked = await chat.press(_press(over_again, "Corregir monto"))
    assert asked[-1].rule_id == "VE-054"
    accounts = await chat.send("1550")
    evidence = await chat.press(next(b.id for b in accounts[-1].buttons if b.id.endswith("_usd")))
    assert evidence[-1].rule_id == "VE-057"
    shown = await chat.send_file("voucher.jpg", "image/jpeg", PHOTO)
    assert shown[-1].rule_id == "VE-059"
    new_over = await chat.press(_press(shown, "Confirmar"))
    assert new_over[-1].rule_id == "VE-063"

    stale_over = await chat.press(_press(old_over, "Queda a favor"))
    assert stale_over[-1].rule_id == "VE-063"
    assert await rows(db_pool, "SELECT count(*) FROM sales_receipts") == [(0,)]
    await chat.press(_press(stale_over, "Repartir"))
    new_check = await chat.send("1000")
    assert new_check[-1].rule_id == "VE-065"
    assert "USD 1,550.00" in new_check[-1].text

    stale_check = await chat.press(_press(old_check, "Confirmar"))

    assert stale_check[-1].rule_id == "VE-065"
    assert "USD 1,550.00" in stale_check[-1].text
    assert await rows(db_pool, "SELECT count(*) FROM sales_receipts") == [(0,)]


async def test_an_older_quotation_owed_at_ve_065_shows_ve_063(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: if what is owed changes while at VE-065, typed text shows VE-063 and writes nothing."""
    customer = await add_customer(db_pool)
    older = await add_quote(db_pool, "COT-2027-000", "400", customer_id=customer, state="sent")
    first = await add_quote(db_pool, "COT-2027-001", "1000", customer_id=customer, state="accepted")
    await add_quote(db_pool, "COT-2027-002", "600", customer_id=customer, state="accepted")
    chat = _chat(db_pool, tmp_path)
    await chat.press(_press(await _over(chat, first, "1600"), "Repartir"))
    check = await chat.send("1000")
    assert check[-1].rule_id == "VE-065"
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE sales_quotes SET state = 'accepted' WHERE id = %s", (older,))

    replies = await chat.send("600")

    assert replies[-1].rule_id == "VE-063"
    assert await rows(db_pool, "SELECT count(*) FROM sales_receipts") == [(0,)]
