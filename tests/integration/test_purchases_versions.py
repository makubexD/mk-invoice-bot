"""R-Q63: a supplier's later quotation on an ordered request (E-D385)."""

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
from integration.test_purchases_pay import _asked_by_mail
from integration.test_purchases_payments import ordered, pay
from integration.test_purchases_prices import _rows
from integration.test_purchases_supplier import _press, _titles
from invoicebot.modules.purchases import api
from invoicebot.store.db import Pool

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("clean_paying")]

_FINAL = "SELECT final_version FROM purchases_requests"
_STATES = "SELECT version, state FROM purchases_versions WHERE version > 0 ORDER BY version"


async def _reprice(chat: CatalogChat, request: int, price: str) -> Replies:
    """Type a new price on an ordered request: the CP-042 replies."""
    asked = await chat.press(f"com_price_{request}")
    await chat.press(_press(asked, "Sin IGV"))
    replies = await chat.send(price)
    return await chat.press(_press(replies, "No dice"))


async def _cost(pool: Pool) -> Decimal:
    rows = await _rows(pool, "SELECT number FROM purchases_requests")
    async with pool.connection() as conn:
        (cost,) = (await api.costs(conn, rows[0][0], Decimal(18))).values()
    return cost.price


@pytest.mark.parametrize("channel", CHANNELS)
async def test_es_la_final_moves_the_order_and_its_cost(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q63: CP-042 compares both; "Es la final" once, and the cost follows."""
    chat = Paying(db_pool, tmp_path).chat(channel)
    request = await ordered(chat, db_pool)

    compared = await _reprice(chat, request, "3")
    assert "S/ 30.00" in compared[-1].text
    assert "S/ 20.00" in compared[-1].text
    assert await _rows(db_pool, _FINAL) == [(1,)]
    final = _press(compared, "Es la final")
    said = await chat.press(final)
    again = await chat.press(final)

    assert "versión 2" in said[0].text
    assert "versión 2" not in again[0].text
    assert await _rows(db_pool, _FINAL) == [(2,)]
    assert await _rows(db_pool, _STATES) == [(1, "open"), (2, "final")]
    assert await _cost(db_pool) == Decimal(3)


async def test_a_sales_purchase_says_the_new_cost(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q63: CP-043 for a sale's purchase."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE purchases_requests SET from_sale = true")

    said = await chat.press(_press(await _reprice(chat, request, "3"), "Es la final"))

    assert "El costo de la venta pasa a S/ 30.00" in said[0].text


async def test_rechazar_keeps_the_previous_version(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q63: CP-045; a turned down version cannot be made final afterwards."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)
    compared = await _reprice(chat, request, "3")

    said = await chat.press(_press(compared, "Rechazar"))
    await chat.press(_press(compared, "Es la final"))

    assert "sigue valiendo" in said[0].text
    assert await _rows(db_pool, _FINAL) == [(1,)]
    assert await _rows(db_pool, _STATES) == [(1, "final"), (2, "rejected")]
    assert await _cost(db_pool) == Decimal(2)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_cp_042_opens_the_card(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-K46: "Volver" on CP-042 opens the request card, with the channel's buttons rule."""
    world = Paying(db_pool, tmp_path)
    chat = world.chat(channel)
    request = await _asked_by_mail(world, chat)
    compared = await _reprice(chat, request, "3")

    back = await chat.press(_press(compared, "Volver"))

    assert compared[-1].rule_id == "CP-042"
    assert _titles(compared) == ["Es la final", "Pedir otro cambio", "Rechazar", "Volver"]
    assert back[-1].rule_id == "CP-093"


async def test_an_old_versions_button_changes_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """E-D385: only the newest version can be answered."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)
    older = await _reprice(chat, request, "3")
    await _reprice(chat, request, "4")

    await chat.press(_press(older, "Es la final"))

    assert await _rows(db_pool, _FINAL) == [(1,)]


async def test_a_lower_total_than_paid_is_claimed_back(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q63: CP-046 with what the supplier must return."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)
    await pay(chat, request, "23.60")

    said = await chat.press(_press(await _reprice(chat, request, "1"), "Es la final"))

    assert "debe devolver S/ 11.80" in said[0].text
    assert _titles(said) == ["Llegó devolución", "Nota de crédito", "Más tarde"]


async def test_another_change_can_be_asked_when_there_is_a_thread(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q63: "Pedir otro cambio" asks the line of CP-039; with no thread it is not offered."""
    world = Paying(db_pool, tmp_path)
    chat = world.chat()
    request = await _asked_by_mail(world, chat)

    compared = await _reprice(chat, request, "3")
    asked = await chat.press(_press(compared, "Pedir otro cambio"))

    assert "?" in asked[0].text
    assert await _rows(db_pool, _FINAL) == [(1,)]
