"""R-Q70: "Llegó devolución", money the supplier returns on a request's expense."""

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
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    Paying,
    clean_paying,
    clean_purchases,
)
from integration.test_purchases_payments import ordered, pay
from integration.test_purchases_prices import _rows
from integration.test_purchases_supplier import _press, _titles
from invoicebot.store.db import Pool

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("clean_paying")]

_MOVED = "SELECT direction, amount, account_code FROM purchases_payments ORDER BY id"
_IN_EXPENSE = "SELECT direction, amount FROM expenses_payments ORDER BY id"
_PROOF = ("devolucion.jpg", "image/jpeg", b"refund")


async def refund(chat: CatalogChat, request: int, amount: str, account: str = "Banco A") -> Replies:
    """Answer every question of a refund and send the proof."""
    await chat.press(f"com_refund_{request}")
    replies = await chat.send(amount)
    if account != "Banco A":
        replies = await chat.press(_press(replies, "Otra cuenta"))
    await chat.press(_press(replies, account))
    return await chat.send_file(*_PROOF)


async def _paid(chat: CatalogChat, pool: Pool, amount: str = "10") -> int:
    request = await ordered(chat, pool)
    await pay(chat, request, amount)
    return request


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_partial_then_a_full_refund_write_money_in(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q70: CP-068, CP-069, the proof and CP-070; nothing left to return, no button."""
    chat = Paying(db_pool, tmp_path).chat(channel)
    request = await _paid(chat, db_pool)
    card = await chat.press(f"com_card_{request}")

    asked = await chat.press(_press(card, "Llegó devolución"))
    accounts = await chat.send("4")
    proof = await chat.press(_press(accounts, "Banco A"))
    first = await chat.send_file(*_PROOF)
    second = await refund(chat, request, "6")
    after = await chat.press(f"com_card_{request}")

    assert [asked[-1].rule_id, accounts[-1].rule_id, proof[-1].rule_id] == ["CP-068", "CP-069", "CP-051"]
    assert first[-1].rule_id == second[-1].rule_id == "CP-070"
    assert "Devolución de S/ 4.00" in first[-1].text
    assert [row[:2] for row in await _rows(db_pool, _MOVED)] == [
        ("out", Decimal("10.00")),
        ("in", Decimal("4.00")),
        ("in", Decimal("6.00")),
    ]
    assert await _rows(db_pool, _IN_EXPENSE) == [
        ("out", Decimal("10.00")),
        ("in", Decimal("4.00")),
        ("in", Decimal("6.00")),
    ]
    assert "Llegó devolución" not in _titles(after)


async def test_a_refund_in_cash_asks_for_the_signed_receipt(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q70: cash is an account like in a payment, with CP-052."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await _paid(chat, db_pool)
    await chat.press(f"com_refund_{request}")
    accounts = await chat.send("4")
    others = await chat.press(_press(accounts, "Otra cuenta"))

    proof = await chat.press(_press(others, "Efectivo"))
    saved = await chat.send_file(*_PROOF)

    assert others[-1].rule_id == "CP-069"
    assert proof[-1].rule_id == "CP-052"
    assert saved[-1].rule_id == "CP-070"
    assert (await _rows(db_pool, _MOVED))[-1] == ("in", Decimal("4.00"), "CASH")


async def test_a_second_proof_and_an_old_account_button_return_once(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q70: the draft closes with the first proof."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await _paid(chat, db_pool)
    await chat.press(f"com_refund_{request}")
    accounts = await chat.send("4")
    await chat.press(_press(accounts, "Banco A"))
    await chat.send_file(*_PROOF)

    await chat.send_file(*_PROOF)
    old = await chat.press(_press(accounts, "Banco A"))

    assert old[-1].rule_id == "CP-093"
    assert [row[0] for row in await _rows(db_pool, _MOVED)] == ["out", "in"]


async def test_more_than_was_paid_is_asked_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q70, E-D386: a refund is at most what was paid and has not come back."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await _paid(chat, db_pool)
    await chat.press(f"com_refund_{request}")

    again = await chat.send("10.01")

    assert again[-1].rule_id == "CP-068"
    assert [row[0] for row in await _rows(db_pool, _MOVED)] == ["out"]


async def test_a_refund_saved_meanwhile_lowers_the_most_at_the_proof(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q70, E-D386: the amount is checked again under the request's lock."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await _paid(chat, db_pool)
    await chat.press(f"com_refund_{request}")
    accounts = await chat.send("8")
    await chat.press(_press(accounts, "Banco A"))
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO purchases_payments (request_id, direction, amount, currency, paid_on,"
            " account_code, account_amount, created_by)"
            " SELECT request_id, 'in', 5, currency, paid_on, account_code, 5, created_by"
            " FROM purchases_payments"
        )

    again = await chat.send_file(*_PROOF)

    assert again[-1].rule_id == "CP-068"
    assert [row[:2] for row in await _rows(db_pool, _IN_EXPENSE)] == [("out", Decimal("10.00"))]


async def test_a_cancelled_request_still_takes_its_refund(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q70, R-Q75: money of a cancelled purchase comes back on the same expense."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await _paid(chat, db_pool)
    asked = await chat.press(f"com_cancel_{request}")
    await chat.press(_press(asked, "Devolución"))
    card = await chat.press(f"com_card_{request}")

    saved = await refund(chat, request, "10")

    assert card[-1].rule_id == "CP-189"
    assert "Llegó devolución" in _titles(card)
    assert saved[-1].rule_id == "CP-070"


async def test_a_cancelled_expense_takes_no_refund(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q70: CP-172, and nothing is written."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await _paid(chat, db_pool)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE expenses_expenses SET state = 'cancelled', cancelled_at = now()")

    refused = await refund(chat, request, "4")

    assert refused[-1].rule_id == "CP-172"
    assert [row[0] for row in await _rows(db_pool, _MOVED)] == ["out"]


async def test_a_request_with_nothing_paid_offers_no_refund(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q70: a forged press shows the card."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)

    card = await chat.press(f"com_refund_{request}")

    assert card[-1].rule_id == "CP-093"
    assert "Llegó devolución" not in _titles(card)


async def test_without_gastos_there_is_no_refund(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q77: a ``compras``-only person gets the card."""
    world = Paying(db_pool, tmp_path)
    request = await _paid(world.chat(), db_pool)
    chat = world.chat(sender="daniel")
    await chat.ready()
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE purchases_requests SET created_by = 'daniel'")
        await conn.execute("DELETE FROM k_grants WHERE profile_id = 'daniel' AND area = 'gastos'")

    card = await chat.press(f"com_refund_{request}")

    assert card[-1].rule_id == "CP-093"
    assert "Llegó devolución" not in _titles(card)
