"""R-G63: a captured receipt's PDF becomes the invoice of the expense that waits for it, on real Postgres."""

# ruff: noqa: F811  # pytest passes the imported ``search`` fixture by its parameter name

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from typing import Any

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    DB_CHATTER,
    OWNER,
    clean_catalog_chat,
)
from integration.test_expenses_after import NOW
from integration.test_expenses_invoices import (  # noqa: F401  the fixtures of the invoice search
    _ARRIVED,
    _no_expenses,
    _rules,
    _Search,
    search,
)
from integration.test_kernel_capture_lookup import _RUC, clean  # noqa: F401  autouse
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel.registry import TaskContext
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.expenses import capture_attach, capture_store, drive
from invoicebot.modules.expenses.capture_store import Captured
from invoicebot.modules.expenses.records import Expense

pytestmark = pytest.mark.asyncio(loop_scope="session")

INVOICE_ID = 109
DOC = "F001-5"
PDF = b"%PDF-1.4 the receipt"
RECEIPT = Captured(
    invoice_id=INVOICE_ID,
    state="waiting",
    sender=OWNER,
    ruc=_RUC,
    issuer_name="Grifo Sur S.A.C.",
    kind="factura",
    doc=DOC,
    total=Decimal("1200.00"),
    currency="PEN",
    issued_on=_ARRIVED,
)


async def _waiting(search: _Search, *, copy: bool = True, **changes: Any) -> None:
    """Save the waiting receipt of the vendor's ``F001-5``, with Gastos's copy of its PDF unless not."""
    async with search.world.pool.connection() as conn:
        await capture_store.save(conn, replace(RECEIPT, **changes))
    if copy:
        source = search.world.tmp_path / "capture.pdf"
        source.write_bytes(PDF)
        assert drive.keep_captured(search.env.data_dir, INVOICE_ID, source)


async def _attach(
    search: _Search,
    expense: Expense,
    person: str | None = None,
) -> tuple[bool | StorageUnavailable, list[OutboundMessage]]:
    """Run ``attach`` as a task; return its result, or the Drive error it raised, and what it sent."""
    outcome: list[bool | StorageUnavailable] = []

    async def job(task: TaskContext) -> None:
        try:
            outcome.append(
                await capture_attach.attach(search.env, task, INVOICE_ID, expense.id, person=person)
            )
        except StorageUnavailable as err:
            outcome.append(err)

    sent = await search.world.run(search.world.chat(), job)
    return outcome[0], sent


async def _receipt(search: _Search) -> Captured:
    async with search.world.pool.connection() as conn:
        row = await capture_store.get(conn, INVOICE_ID)
    assert row is not None
    return row


async def _pay_in_dollars(search: _Search, expense: Expense, amount: str) -> None:
    async with search.world.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO expenses_payments (expense_id, account_code, paid_on, amount, currency, direction, "
            "created_by, created_at) VALUES (%s, 'BA-USD', %s, %s, 'USD', 'out', %s, %s)",
            (expense.id, _ARRIVED, Decimal(amount), OWNER, NOW),
        )


async def test_a_certain_receipt_is_filed_alone(search: _Search) -> None:
    """R-G63, R-G20: the vendor's only waiting expense, paid the total: filed, the row rewritten, GA-019."""
    creator = await search.world.chat(DB_CHATTER).ready()
    expense = await search.expense(creator=creator)
    await _waiting(search)

    filed, sent = await _attach(search, expense)

    assert filed is True
    found = await search.get(expense)
    assert (found.invoice_state, found.invoice_doc) == ("filed", DOC)
    [(state, concept)] = await search.world.book_states()
    assert (state, concept.endswith(f"-- {DOC}")) == ("present", True)
    assert _rules(sent) == ["GA-019", "GA-019"]
    assert {message.profile_id for message in sent} == {creator, OWNER}
    receipt = await _receipt(search)
    assert (receipt.state, receipt.expense_id) == ("done", expense.id)


async def test_an_unpaid_expense_is_not_filed_without_a_person(search: _Search) -> None:
    """R-G63: paid nothing is not certain: nothing is filed alone and the receipt still waits."""
    expense = await search.expense(amount=None)
    await _waiting(search)

    filed, sent = await _attach(search, expense)

    assert (filed, sent) == (False, [])
    assert (await search.get(expense)).invoice_state == "missing"
    assert (await _receipt(search)).state == "waiting"


async def test_a_persons_choice_is_filed_in_their_name(search: _Search) -> None:
    """R-G63: "Sí, adjuntarla" needs no certainty: filed by that person, who also gets GA-019."""
    person = await search.world.chat(DB_CHATTER).ready()
    expense = await search.expense(amount=None)
    await _waiting(search)

    filed, sent = await _attach(search, expense, person)

    assert filed is True
    assert (await search.get(expense)).invoice_doc == DOC
    async with search.world.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT actor_profile_id FROM k_audit "
            "WHERE module = 'expenses' AND action = 'invoice_filed' AND subject = %s",
            (f"expense:{expense.number}",),
        )
        assert await cur.fetchall() == [(person,)]
    assert _rules(sent) == ["GA-019", "GA-019"]
    assert {message.profile_id for message in sent} == {person, OWNER}
    assert (await _receipt(search)).state == "done"


async def test_a_receipt_of_unknown_currency_takes_the_one_the_expense_was_paid_in(
    search: _Search,
) -> None:
    """R-G63: no currency on the receipt, every payment in dollars: filed in dollars, and the row says so."""
    expense = await search.expense(amount=None)
    await _pay_in_dollars(search, expense, "1200.00")
    await _waiting(search, currency=None)

    filed, _sent = await _attach(search, expense, OWNER)

    assert filed is True
    found = await search.get(expense)
    assert (found.invoice_doc, found.invoice_currency) == (DOC, "USD")
    receipt = await _receipt(search)
    assert (receipt.state, receipt.currency) == ("done", "USD")


@pytest.mark.parametrize(
    ("copy", "changes"),
    [(True, {"currency": None}), (False, {}), (True, {"state": "asked"})],
    ids=["no-currency-known", "no-copy-of-the-pdf", "asked-about-a-bank-line"],
)
async def test_a_receipt_that_cannot_be_filed_is_left_as_it_is(
    search: _Search,
    copy: bool,
    changes: dict[str, Any],
) -> None:
    """R-G63: with no currency to file in, no PDF kept, or a receipt that no longer waits: nothing."""
    expense = await search.expense(amount=None)
    await _waiting(search, copy=copy, **changes)

    filed, sent = await _attach(search, expense, OWNER)

    assert (filed, sent) == (False, [])
    assert (await search.get(expense)).invoice_state == "missing"
    assert (await _receipt(search)).state == changes.get("state", "waiting")


@pytest.mark.parametrize("by_a_person", [True, False], ids=["a-tap", "alone"])
async def test_a_receipt_refused_for_that_expense_is_not_filed_on_it(
    search: _Search, by_a_person: bool
) -> None:
    """R-G63: "No, es otro gasto" was said of the pair: nothing is filed, by a tap or alone."""
    expense = await search.expense()
    await _waiting(search, refused_expenses=(expense.id,))

    filed, sent = await _attach(search, expense, OWNER if by_a_person else None)

    assert (filed, sent) == (False, [])
    assert (await search.get(expense)).invoice_state == "missing"
    assert await _receipt(search) == replace(RECEIPT, refused_expenses=(expense.id,))


async def test_a_number_already_on_another_expense_is_not_filed_again(search: _Search) -> None:
    """R-G63, R-G20: the vendor's other expense has that number: nothing is filed on this one."""
    other, expense = await search.expense(), await search.expense()
    async with search.world.pool.connection() as conn:
        await conn.execute(
            "UPDATE expenses_expenses SET invoice_state = 'filed', invoice_doc = %s, "
            "invoice_file_id = 'invoice-file' WHERE id = %s",
            (DOC, other.id),
        )
    await _waiting(search)

    filed, sent = await _attach(search, expense, OWNER)

    assert (filed, sent) == (False, [])
    assert (await search.get(expense)).invoice_state == "missing"
    assert (await _receipt(search)).state == "waiting"


async def test_drive_down_raises_and_records_nothing(search: _Search) -> None:
    """R-G63: the upload fails: the error reaches the caller, no invoice is recorded, the receipt waits."""
    expense = await search.expense()
    await _waiting(search)
    search.world.folders.fail("put_file")

    filed, sent = await _attach(search, expense)

    assert isinstance(filed, StorageUnavailable)
    assert sent == []
    assert (await search.get(expense)).invoice_state == "missing"
    assert (await _receipt(search)).state == "waiting"
