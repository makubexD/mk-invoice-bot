"""R-Q64, R-Q65: paying a supplier, and the expense the payment opens and feeds."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    Paying,
    clean_paying,
    clean_purchases,
    purchases_chat,
)
from integration.test_purchases_prices import _draft, _rows
from integration.test_purchases_supplier import _press, _seed, _titles
from invoicebot.modules.purchases import payments
from invoicebot.store.db import Pool

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("clean_paying")]

_PAYMENTS = (
    "SELECT amount, currency, account_code, account_amount, expense_payment_id IS NOT NULL"
    " FROM purchases_payments ORDER BY id"
)
_EXPENSE_PAYMENTS = "SELECT amount, currency FROM expenses_payments ORDER BY id"
_PROOF = ("constancia.jpg", "image/jpeg", b"proof")


async def ordered(chat: CatalogChat, pool: Pool, quantity: int = 10) -> int:
    """A request the owner has priced at 2 soles a unit without IGV and confirmed: 23.60 for ten."""
    (supplier,), (product,) = await _seed(pool, ["Bebidas Alfa"], ["Gaseosa A 500 ml"])
    request = await _draft(pool, OWNER, supplier, [product], quantity)
    asked = await chat.press(f"com_price_{request}")
    await chat.press(_press(asked, "Sin IGV"))
    replies = await chat.send("2")
    offered = await chat.press(_press(replies, "No dice"))
    await chat.press(_press(offered, "Solo pagar"))
    return request


async def pay(
    chat: CatalogChat, request: int, amount: str, account: str = "Banco A", converted: str | None = None
) -> Replies:
    """Answer every question of a payment and send the proof."""
    await chat.press(f"com_pay_{request}")
    replies = await chat.send(amount)
    if account != "Banco A":
        replies = await chat.press(_press(replies, "Otra cuenta"))
    await chat.press(_press(replies, account))
    if converted is not None:
        await chat.send(converted)
    return await chat.send_file(*_PROOF)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_two_payments_feed_one_expense(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q65: the first payment opens the expense, the next joins it as Pago_02 with its own row."""
    world = Paying(db_pool, tmp_path)
    chat = world.chat(channel)
    request = await ordered(chat, db_pool)

    first = await pay(chat, request, "5")
    second = await pay(chat, request, "18.60")

    assert "Faltan S/ 18.60" in first[0].text
    assert "Pago_01.jpg" in first[1].text
    assert "como Pago_02" in first[1].text
    assert "Pagado completo" in second[0].text
    assert "Pago_02.jpg" in second[1].text
    assert await _rows(db_pool, "SELECT count(*) FROM expenses_expenses") == [(1,)]
    assert await _rows(db_pool, _PAYMENTS) == [
        (Decimal("5.00"), "PEN", "BA-PEN", Decimal("5.00"), True),
        (Decimal("18.60"), "PEN", "BA-PEN", Decimal("18.60"), True),
    ]
    assert (
        len([row for key, rows in world.sheet.grid.items() if key[0] == "book-sheet-id" for row in rows]) == 2
    )


async def test_another_currency_credits_the_request_and_pays_from_the_account(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-Q64: a dollar account on a soles request also asks the dollar amount."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)

    await pay(chat, request, "10", "Banco B", converted="2.70")

    assert await _rows(db_pool, _PAYMENTS) == [(Decimal("10.00"), "PEN", "BB-USD", Decimal("2.70"), True)]
    assert await _rows(db_pool, _EXPENSE_PAYMENTS) == [(Decimal("2.70"), "USD")]


async def test_cash_asks_for_the_signed_receipt(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q64: cash is offered for soles, with its own evidence question."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)
    await chat.press(f"com_pay_{request}")
    replies = await chat.send("10")
    others = await chat.press(_press(replies, "Otra cuenta"))

    asked = await chat.press(_press(others, "Efectivo"))

    assert "recibo firmado" in asked[-1].text


async def test_a_bad_amount_and_a_wrong_file_save_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q64: nothing is saved before a good last answer."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)
    await chat.press(f"com_pay_{request}")
    bad = await chat.send("mucho")
    replies = await chat.send("10")
    await chat.press(_press(replies, "Banco A"))

    refused = await chat.send_file("pago.xml", "application/xml", b"<x/>")

    assert "¿Cuánto pagaste" in bad[-1].text
    assert "este archivo" in refused[-1].text
    assert await _rows(db_pool, _PAYMENTS) == []


async def test_drive_down_saves_nothing_and_the_proof_can_come_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q65: with Drive down the expense is not opened; the same question stays."""
    world = Paying(db_pool, tmp_path)
    chat = world.chat()
    request = await ordered(chat, db_pool)
    world.folders.fail("child")

    failed = await pay(chat, request, "10")
    saved = await chat.send_file(*_PROOF)

    assert failed[-1].rule_id == "CP-174"
    assert "Pago_01.jpg" in saved[-1].text
    assert len(await _rows(db_pool, _PAYMENTS)) == 1


async def test_a_proof_sent_while_both_slots_are_busy_is_asked_again_not_refused(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-Q65: a busy moment is not a bad file; the same proof works afterwards."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)
    await chat.press(f"com_pay_{request}")
    replies = await chat.send("10")
    await chat.press(_press(replies, "Banco A"))

    async with chat.slots.hold(), chat.slots.hold():
        busy = await chat.send_file(*_PROOF)
    saved = await chat.send_file(*_PROOF)

    assert [sent.rule_id for sent in busy] == ["CP-174"]
    assert "Pago_01.jpg" in saved[-1].text
    assert len(await _rows(db_pool, _PAYMENTS)) == 1


async def test_a_second_proof_pays_once(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q65: the question closes with the first proof."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)
    await pay(chat, request, "10")

    await chat.send_file(*_PROOF)

    assert len(await _rows(db_pool, _PAYMENTS)) == 1


async def test_a_cancelled_expense_takes_no_payment(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q65: a payment on a cancelled expense says why and saves nothing."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)
    await pay(chat, request, "10")
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE expenses_expenses SET state = 'cancelled', cancelled_at = now()")

    replies = await pay(chat, request, "5")

    assert "anulado" in replies[-1].text
    assert len(await _rows(db_pool, _PAYMENTS)) == 1


async def test_a_payment_losing_to_a_cancel_says_the_expense_is_cancelled(
    db_pool: Pool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-Q65: a cancel committed after the check makes the payment say CP-172, not K-001."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)
    await pay(chat, request, "10")
    await chat.press(f"com_pay_{request}")
    replies = await chat.send("5")
    await chat.press(_press(replies, "Banco A"))
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE expenses_expenses SET state = 'cancelled', cancelled_at = now()")

    real_shown = payments.expenses_api.shown

    async def stale_shown(conn: Any, expense_id: int, payment: Any = None) -> Any:
        return replace(await real_shown(conn, expense_id, payment), cancelled=False)

    monkeypatch.setattr(payments.expenses_api, "shown", stale_shown)
    refused = await chat.send_file(*_PROOF)

    assert refused[-1].rule_id == "CP-172"
    assert len(await _rows(db_pool, _PAYMENTS)) == 1


async def test_without_expenses_there_is_no_pay_row(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q64: with no expenses module a forged "Pagar" shows the card, which offers none."""
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    request = await ordered(chat, db_pool)

    card = await chat.press(f"com_pay_{request}")

    assert "Pagar" not in _titles(card)
    assert "¿Cuánto pagaste" not in card[-1].text


async def test_saved_payment_and_next_row_keep_a_button_to_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: CP-055 and CP-056 keep "Listo" to the request card."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)

    first = await pay(chat, request, "5")
    second = await pay(chat, request, "18.60")
    card = await chat.press(_press(first, "Listo"))

    assert first[1].rule_id == "CP-055"
    assert second[1].rule_id == "CP-056"
    assert "Listo" in _titles(first)
    assert "Listo" in _titles(second)
    assert card[-1].rule_id == "CP-093"
