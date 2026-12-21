"""Zero or negative typed amounts asked again in Compras (R-Q64, R-Q70, R-Q71)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CatalogChat,
    clean_catalog_chat,
)
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    Paying,
    clean_paying,
    clean_purchases,
)
from integration.test_purchases_payments import ordered, pay
from invoicebot.store.db import Pool

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("clean_paying")]

_PDF = ("nota.pdf", "application/pdf", b"%PDF-1.4 note")
_MOVED = "SELECT direction, amount FROM purchases_payments ORDER BY id"
_PAYMENTS = "SELECT count(*) FROM purchases_payments"
_NOTES = "SELECT count(*) FROM purchases_credit_notes"


async def _rows(pool: Pool, query: str) -> list[tuple[Any, ...]]:
    async with pool.connection() as conn:
        return await (await conn.execute(query)).fetchall()


async def _paid(chat: CatalogChat, pool: Pool, amount: str = "10") -> int:
    request = await ordered(chat, pool)
    await pay(chat, request, amount)
    return request


async def _overpaid(chat: CatalogChat, pool: Pool) -> int:
    """30 paid on an order of 23.60: the supplier owes 6.40 back."""
    request = await ordered(chat, pool)
    await pay(chat, request, "30")
    return request


@pytest.mark.parametrize("amount", ["0", "-5"])
async def test_a_payment_amount_of_zero_or_less_is_asked_again(
    db_pool: Pool, tmp_path: Path, amount: str
) -> None:
    """R-Q64: CP-049 again for an amount not above zero; no payment is written."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)
    await chat.press(f"com_pay_{request}")

    again = await chat.send(amount)

    assert again[-1].rule_id == "CP-049"
    assert await _rows(db_pool, _PAYMENTS) == [(0,)]


@pytest.mark.parametrize("amount", ["0", "-5"])
async def test_a_refund_amount_of_zero_or_less_is_asked_again(
    db_pool: Pool, tmp_path: Path, amount: str
) -> None:
    """R-Q70: CP-068 again for an amount not above zero; only the payment stays."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await _paid(chat, db_pool)
    await chat.press(f"com_refund_{request}")

    again = await chat.send(amount)

    assert again[-1].rule_id == "CP-068"
    assert await _rows(db_pool, _MOVED) == [("out", Decimal("10.00"))]


@pytest.mark.parametrize("amount", ["0", "-5"])
async def test_a_credit_note_amount_of_zero_or_less_is_asked_again(
    db_pool: Pool, tmp_path: Path, amount: str
) -> None:
    """R-Q71: CP-072 again for an amount not above zero; no credit note is saved."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await _overpaid(chat, db_pool)
    await chat.press(f"com_creditnote_{request}")
    await chat.send_file(*_PDF)
    asked = await chat.send("fc01-0008")
    assert asked[-1].rule_id == "CP-072"

    again = await chat.send(amount)

    assert again[-1].rule_id == "CP-072"
    assert await _rows(db_pool, _NOTES) == [(0,)]
