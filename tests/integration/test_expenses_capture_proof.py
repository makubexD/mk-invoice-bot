"""R-G69: the payment proof asked for after the closing message of an expense opened from a capture.

The receipts, the statement and the opening are ``test_expenses_capture_open``'s.
"""
# ruff: noqa: F811  # pytest passes the imported ``world`` fixture by its parameter name

from __future__ import annotations

from collections.abc import Awaitable, Callable

import pytest

from integration.test_expenses_capture_open import (  # noqa: F401  _clean is autouse once imported
    CASH,
    HAND_KEY,
    IN_DOLLARS,
    NOW,
    OWNER,
    SOLES_KEY,
    _clean,
    _hand_line,
    _other_line,
    _ready,
    _rules,
    _two_currencies,
    _World,
    world,
)
from invoicebot.kernel import store as kernel_store
from invoicebot.modules.expenses import changes, expenses

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _without_the_pdf(world: _World) -> None:
    """A receipt with no copy of its PDF: the expense opens with its invoice missing (GA-618)."""
    await _ready(world, copy=False)


async def _in_another_currency(world: _World) -> None:
    """A receipt in dollars paid by a soles line a person named (GA-652)."""
    _two_currencies(world)
    await _ready(world, paid=_other_line("375.00"), line=SOLES_KEY, **IN_DOLLARS)


async def test_an_opening_paid_from_the_bank_is_asked_for_its_proof(world: _World) -> None:
    """R-G69: after GA-617 the person gets GA-664, whose one button names the expense."""
    await _ready(world)

    told, asked = await world.open()

    [expense] = await world.expenses()
    assert told.rule_id == "GA-617"
    assert (asked.rule_id, asked.profile_id) == ("GA-664", OWNER)
    assert asked.text == (
        "Gastos\n"
        f"Si tienes la constancia de pago del gasto {expense.number} (el voucher o la captura), "
        "toca el botón y envíamela. "
        "No es obligatoria: el gasto ya quedó registrado y puedes mandarla después."
    )
    assert [(button.id, button.title) for button in asked.buttons] == [
        (f"gas_capproof_{expense.id}", "Enviar constancia")
    ]


@pytest.mark.parametrize(
    ("arrange", "closing"),
    [(_without_the_pdf, "GA-618"), (_in_another_currency, "GA-652")],
    ids=["no-invoice-filed", "paid-in-another-currency"],
)
async def test_each_closing_of_a_bank_payment_is_followed_by_the_proofs_button(
    world: _World, arrange: Callable[[_World], Awaitable[None]], closing: str
) -> None:
    """R-G69: GA-618 and GA-652 are followed by GA-664 as GA-617 is."""
    await arrange(world)

    sent = await world.open()

    [expense] = await world.expenses()
    assert _rules(sent) == [closing, "GA-664"]
    assert [button.id for button in sent[1].buttons] == [f"gas_capproof_{expense.id}"]


async def test_a_receipt_paid_in_cash_is_not_asked_for_a_proof(world: _World) -> None:
    """R-G69: cash expects no proof: the closing message and no GA-664."""
    await _ready(world, **CASH)

    sent = await world.open()

    assert _rules(sent) == ["GA-617"]


async def test_the_proof_is_asked_for_before_the_tip_is_offered(world: _World) -> None:
    """R-G69, R-G66: by hand and paid above the invoice: the closing message, GA-664, then GA-643."""
    await _ready(world, paid=_hand_line("130.00"), line=HAND_KEY, by_hand=True)

    sent = await world.open()

    assert _rules(sent) == ["GA-617", "GA-664", "GA-643"]


async def test_asking_for_the_proof_opens_no_focus(world: _World) -> None:
    """R-G69: GA-664 leaves the person with no open step, so a photo sent next still goes to capture."""
    await _ready(world)

    sent = await world.open()

    async with world.pool.connection() as conn:
        focus = await kernel_store.get_focus(conn, OWNER)
    assert _rules(sent) == ["GA-617", "GA-664"]
    assert focus is None


async def test_a_proof_dropped_before_the_closing_message_is_not_asked_for(world: _World) -> None:
    """R-G69: the proof was dropped while the row waited for the sheet: the closing message and no GA-664."""
    await _ready(world)
    world.sheet.fail("write")
    assert await world.open() == []  # opened, its row not written yet: nothing is told
    [expense] = await world.expenses()
    async with world.pool.connection() as conn:
        [proof] = changes.waiting(await expenses.documents(conn, expense.id))
        assert await changes.drop_expected(conn, expense.id, proof.id, actor=OWNER, now=NOW)

    sent = await world.open()

    assert _rules(sent) == ["GA-617"]
