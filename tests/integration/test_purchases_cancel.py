""" "Anular" on a request: each path with and without money paid (R-Q75)."""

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
from invoicebot.modules.purchases import api, records
from invoicebot.store.db import Pool

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("clean_paying")]

_STATE = "SELECT state, cancel_note, cancelled_at IS NOT NULL FROM purchases_requests"
_NOTES = (
    "SELECT subject, detail->>'note' FROM k_audit WHERE module = 'expenses' AND action = 'note' ORDER BY id"
)
_EXPENSE = "SELECT 'expense:' || number, state FROM expenses_expenses"
#: The audit outlives each test's cleanup, so a test counts from where it started.
_NOTE_COUNT = "SELECT count(*) FROM k_audit WHERE module = 'expenses' AND action = 'note'"


async def _ask(chat: CatalogChat, request: int) -> Replies:
    """From the card to the question "Anular" asks."""
    card = await chat.press(f"com_card_{request}")
    return await chat.press(_press(card, "Anular"))


@pytest.mark.parametrize("channel", CHANNELS)
async def test_cancel_with_nothing_paid(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q75: CP-080, "Solo anular", CP-084; the order leaves the sale's cost."""
    chat = Paying(db_pool, tmp_path).chat(channel)
    request = await ordered(chat, db_pool)
    ((number,),) = await _rows(db_pool, "SELECT number FROM purchases_requests")

    asked = await _ask(chat, request)
    assert asked[-1].rule_id == "CP-080"
    assert _titles(asked) == ["Solo anular", "Volver"]
    done = await chat.press(_press(asked, "Solo anular"))

    assert done[-1].rule_id == "CP-084"
    assert await _rows(db_pool, _STATE) == [("cancelled", None, True)]
    async with db_pool.connection() as conn:
        assert await api.costs(conn, number, Decimal(18)) == {}
        assert await records.asked_products(conn, number) == set()


async def test_a_second_press_shows_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q75: an old "Solo anular" cancels nothing twice."""
    chat = Paying(db_pool, tmp_path).chat()
    asked = await _ask(chat, await ordered(chat, db_pool))
    await chat.press(_press(asked, "Solo anular"))

    again = await chat.press(_press(asked, "Solo anular"))

    assert "Anulada" in again[-1].text
    assert "Anular" not in _titles(again)


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize(
    ("choice", "note"),
    [("Devolución", "devolución del proveedor"), ("Queda a favor", "queda a favor nuestro")],
)
async def test_cancel_with_money_paid(
    db_pool: Pool, tmp_path: Path, channel: Channel, choice: str, note: str
) -> None:
    """R-Q75: CP-082, then CP-083; the expense stays, with the note in its history."""
    chat = Paying(db_pool, tmp_path).chat(channel)
    request = await ordered(chat, db_pool)
    await pay(chat, request, "10")
    ((before,),) = await _rows(db_pool, _NOTE_COUNT)

    asked = await _ask(chat, request)
    assert asked[-1].rule_id == "CP-082"
    assert "S/ 10.00" in asked[-1].text
    done = await chat.press(_press(asked, choice))

    assert done[-1].rule_id == "CP-083"
    assert note in done[-1].text
    assert await _rows(db_pool, _STATE) == [("cancelled", note, True)]
    ((subject, state),) = await _rows(db_pool, _EXPENSE)
    assert state != "cancelled"
    assert (await _rows(db_pool, _NOTES))[before:] == [(subject, note)]
    card = await chat.press(f"com_card_{request}")
    assert card[-1].rule_id == "CP-189"
    assert f"Pagado S/ 10.00 · nota: {note}" in card[-1].text


async def test_cancel_with_a_typed_note(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q75: "Otro" asks for the note and keeps what is typed."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)
    await pay(chat, request, "10")
    asked = await _ask(chat, request)

    prompt = await chat.press(_press(asked, "Otro"))
    done = await chat.send("lo cambia por otra mercadería")

    assert prompt[-1].rule_id == "CP-186"
    assert done[-1].rule_id == "CP-083"
    assert await _rows(db_pool, _STATE) == [("cancelled", "lo cambia por otra mercadería", True)]


async def test_money_paid_after_the_question_is_asked_about(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q75: "Solo anular" never cancels a request that got a payment meanwhile."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)
    asked = await _ask(chat, request)
    await pay(chat, request, "10")

    replies = await chat.press(_press(asked, "Solo anular"))

    assert replies[-1].rule_id == "CP-082"
    assert await _rows(db_pool, _STATE) == [("accepted", None, False)]


async def test_a_cancelled_request_takes_no_payment(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q75: a payment begun before the cancellation saves nothing."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)
    await chat.press(f"com_pay_{request}")
    asked = await chat.press(f"com_cancel_{request}")
    await chat.press(_press(asked, "Solo anular"))

    replies = await chat.press(f"com_pay_{request}")

    assert replies[-1].rule_id != "CP-049"
    assert await _rows(db_pool, "SELECT count(*) FROM purchases_payments") == [(0,)]


async def test_an_invoiced_request_with_nothing_paid_notes_its_expense(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q75: the expense an invoice opened keeps a note that the request was cancelled."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)
    await chat.press(f"com_invhave_{request}")
    await chat.send_file("factura.pdf", "application/pdf", b"%PDF-1.4 factura")
    await chat.send("F001-123")
    await chat.send("23.60")
    ((subject, _),) = await _rows(db_pool, _EXPENSE)
    ((before,),) = await _rows(db_pool, _NOTE_COUNT)

    asked = await _ask(chat, request)
    done = await chat.press(_press(asked, "Solo anular"))

    assert done[-1].rule_id == "CP-084"
    assert (await _rows(db_pool, _NOTES))[before:] == [(subject, "Anulada")]
