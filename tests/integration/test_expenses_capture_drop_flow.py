"""R-G68: "No es un gasto" on a captured receipt, from the tap to the dropped row, on fakes.

The factura FF02-2830 of 112.80 of 29/10/2026, taken by the task and told or asked about in the chat.
One tap on the last button of any of its messages drops it: nothing is registered, and neither the
task nor an older button brings it back. The company, its chat and its tasks are
``test_expenses_capture_flow``'s.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    DB_CHATTER,
    OWNER,
    clean_catalog_chat,
)
from integration.test_expenses_after import Pool
from integration.test_expenses_capture_flow import (  # noqa: F401  _clean is autouse once imported
    DOC,
    DROP,
    HOME,
    ISSUED,
    ISSUER,
    LINE_KEY,
    PDF,
    RUC,
    SOLES,
    TOTAL,
    _asked_about,
    _button,
    _clean,
    _Company,
    _filing_job,
    _first_category,
    _listed,
    _rules,
    _waiting,
)
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel import store
from invoicebot.modules.bank.lines import Line
from invoicebot.modules.expenses import capture_store, drive

pytestmark = pytest.mark.asyncio(loop_scope="session")

#: The button under an admin's GA-655: the same for every receipt of the vendor.
EVERY = "Ninguno es un gasto"
YES, NOT_THIS = "Sí, con propina", "No es ese pago"
#: What GA-654 and GA-655 say of the dropped receipt.
SAID = f"la factura {DOC} de {ISSUER} no es un gasto de la empresa"
#: A receipt's messages: its id and what the bot last sent about it.
Told = tuple[int, list[OutboundMessage]]


def _drop(invoice_id: int) -> str:
    """Return the id of the receipt's "No es un gasto"."""
    return f"gas_capdrop_{invoice_id}"


async def _written(company: _Company) -> list[tuple[Any, ...]]:
    """Return how many expenses, payments and book rows there are."""
    return await company.rows(
        "SELECT (SELECT count(*) FROM expenses_expenses), (SELECT count(*) FROM expenses_payments), "
        "(SELECT count(*) FROM expenses_book_rows)"
    )


async def _asked(company: _Company) -> Told:
    """Take FF02-2830 with October's line of 115.80 in: the owner is asked GA-613 about that line."""
    await company.october()
    await company.task("capture")
    invoice_id = await company.receipt("2830")
    return invoice_id, await company.task("capture")


async def _file_document(company: _Company, expense_id: int) -> None:
    """Put FF02-2830 on that expense, as a filing or a person with "/gastos" leaves it."""
    async with company.pool.connection() as conn:
        await conn.execute(
            "UPDATE expenses_expenses SET invoice_state = 'filed', invoice_doc = %s, invoice_file_id = 'x' "
            "WHERE id = %s",
            (DOC, expense_id),
        )


async def test_the_sender_drops_a_receipt_told_it_has_no_payment(db_pool: Pool, tmp_path: Path) -> None:
    """R-G68: told GA-615, the sender taps: dropped in the sender's name, GA-654 with no button, and no
    expense, payment or book row is written."""
    company = _Company(db_pool, tmp_path, sender=DB_CHATTER)
    sender = await company.chat.ready()
    await company.vendor()
    invoice_id, told = await _waiting(company, currency="PEN")
    await company.change(invoice_id, sender=sender)
    before = await _written(company)

    answer = await company.chat.press(_button(told, DROP))

    assert _rules(told) == ["GA-615"]
    assert (_rules(answer), answer[-1].buttons) == (["GA-654"], ())
    assert SAID in answer[-1].text
    row = await company.captured(invoice_id)
    assert (row.state, row.person, row.line, row.tapped) == ("dropped", sender, None, False)
    assert await _written(company) == before


async def test_an_admin_drops_a_receipt_another_person_sent(db_pool: Pool, tmp_path: Path) -> None:
    """R-G68: the row keeps the admin as who dropped it; GA-655 offers the vendor, and the sender is not
    told."""
    company = _Company(db_pool, tmp_path)
    sender = await company.chat_of(DB_CHATTER).ready()
    await company.vendor()
    invoice_id, told = await _waiting(company, currency="PEN")
    await company.change(invoice_id, sender=sender)

    answer = await company.chat.press(_button(told, DROP))

    assert _rules(answer) == ["GA-655"]
    assert SAID in answer[-1].text
    assert [(button.id, button.title) for button in answer[-1].buttons] == [
        (f"gas_capnever_{invoice_id}", EVERY)
    ]
    row = await company.captured(invoice_id)
    assert (row.state, row.person, row.sender) == ("dropped", OWNER, sender)
    assert await company.sent_to("GA-655") == [OWNER]
    assert await company.sent_to("GA-654") == []


@pytest.mark.parametrize("asked", [True, False], ids=["filed on the asked expense", "written since"])
async def test_a_receipt_gastos_has_by_then_is_closed_as_known(
    db_pool: Pool, tmp_path: Path, asked: bool
) -> None:
    """R-G68, R-G57: told GA-631 and filed on that expense, the row not yet done, or told GA-615 and an
    expense written with that number since: the tap saves ``known`` and answers GA-626, never GA-654."""
    company = _Company(db_pool, tmp_path)
    if asked:
        expense_id, invoice_id, told = await _asked_about(company)
    else:
        await company.vendor()
        invoice_id, told = await _waiting(company, currency="PEN")
        expense_id = await company.awaiting(nn=4)
    await _file_document(company, expense_id)

    answer = await company.chat.press(_button(told, DROP))

    assert _rules(told) == ["GA-631" if asked else "GA-615"]
    assert _rules(answer) == ["GA-626"]
    row = await company.captured(invoice_id)
    assert (row.state, row.line, row.tapped, row.person) == ("known", None, False, None)
    assert [await company.sent_to(text) for text in ("GA-654", "GA-655")] == [[], []]


async def test_an_admin_asked_about_a_bank_line_drops_the_receipt_and_frees_the_line(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G68: asked GA-612: dropped with no line, GA-655 with "Ninguno es un gasto"; no receipt holds a
    line, and the next run says nothing and leaves the row as it is."""
    company = _Company(db_pool, tmp_path)
    await company.vendor()
    await company.statement(10, Line(ISSUED, "COMPRA POS RESTAURANTE", "out", TOTAL))
    await company.task("capture")
    invoice_id = await company.receipt("2830")
    asked = await company.task("capture")
    before = await company.captured(invoice_id)

    answer = await company.chat.press(_button(asked, DROP))
    dropped = await company.captured(invoice_id)
    async with db_pool.connection() as conn:
        held = await capture_store.held_lines(conn)
    again = await company.task("capture")

    assert (_rules(asked), before.state, before.line) == (["GA-612"], "asked", LINE_KEY)
    assert _rules(answer) == ["GA-655"]
    assert [button.title for button in answer[-1].buttons] == [EVERY]
    assert (dropped.state, dropped.line, dropped.person) == ("dropped", None, OWNER)
    assert held == frozenset()
    assert again == []
    assert await company.captured(invoice_id) == dropped
    # The vendor's expense of September is the only one.
    assert len(await company.expenses()) == 1


async def _no_statement(company: _Company) -> Told:
    """GA-623: no statement is in."""
    return await _waiting(company, statements=False)


async def _book_row(company: _Company) -> Told:
    """GA-627: the cash tap named a row of the book that could be the payment."""
    invoice_id, told = await _waiting(company, statements=False)
    await company.hand_row()
    return invoice_id, list(await company.chat.press(_button(told, SOLES)))


async def _by_hand(company: _Company) -> Told:
    """GA-616: an expense of the vendor waits, and the receipt's currency is not known."""
    await company.awaiting()
    return await _waiting(company, statements=False)


async def _expense_question(company: _Company) -> Told:
    """GA-631: an expense of the vendor waits for its invoice."""
    _, invoice_id, asked = await _asked_about(company)
    return invoice_id, asked


async def _not_this_payment(company: _Company) -> Told:
    """GA-624, which has no button: the first message's are the ones in the chat."""
    invoice_id, asked = await _asked(company)
    await company.chat.press(_button(asked, NOT_THIS))
    return invoice_id, asked


async def _no_ruc(company: _Company) -> Told:
    """GA-619, which has no button: SUNAT refused the vendor's RUC at the name question."""
    invoice_id, told = await _waiting(company)
    await company.change(invoice_id, told="GA-619")
    return invoice_id, told


@pytest.mark.parametrize(
    ("told_by", "text"),
    [
        (_no_statement, "GA-623"),
        (_book_row, "GA-627"),
        (_by_hand, "GA-616"),
        (_expense_question, "GA-631"),
        (_listed, "GA-636"),
        (_not_this_payment, "GA-624"),
        (_no_ruc, "GA-619"),
    ],
    ids=["GA-623", "GA-627", "GA-616", "GA-631", "GA-636", "GA-624", "GA-619"],
)
async def test_the_tap_drops_the_receipt_whatever_text_was_told_last(
    db_pool: Pool, tmp_path: Path, told_by: Callable[[_Company], Awaitable[Told]], text: str
) -> None:
    """R-G68: the button of each text about a waiting receipt drops it; after GA-624 and GA-619, which
    carry none, the button of the first message does."""
    company = _Company(db_pool, tmp_path)
    invoice_id, told = await told_by(company)
    before = await company.captured(invoice_id)

    answer = await company.chat.press(_button(told, DROP))

    assert (before.state, before.told) == ("waiting", text)
    assert _rules(answer) == ["GA-655"]
    row = await company.captured(invoice_id)
    assert (row.state, row.person, row.told) == ("dropped", OWNER, text)
    assert (row.refused, row.asked_expense) == (before.refused, before.asked_expense)


@pytest.mark.parametrize(
    "changes",
    [
        {"state": "ready", "line": LINE_KEY, "person": OWNER},
        {"state": "opened", "line": LINE_KEY, "person": OWNER},
        {"state": "done"},
        {"state": "known"},
        {"state": "dropped", "person": OWNER},
    ],
    ids=["ready", "opened", "done", "known", "dropped"],
)
async def test_a_receipt_with_its_expense_or_closed_is_not_dropped(
    db_pool: Pool, tmp_path: Path, changes: dict[str, Any]
) -> None:
    """R-G68: the expense exists or is being opened, or the receipt is closed: the home, the row as it
    was."""
    company = _Company(db_pool, tmp_path)
    invoice_id, told = await _waiting(company)
    changed = await company.change(invoice_id, **changes)

    replies = await company.chat.press(_button(told, DROP))

    assert _rules(replies) == HOME
    assert await company.captured(invoice_id) == changed


async def test_another_holder_of_gastos_does_not_drop_the_receipt(db_pool: Pool, tmp_path: Path) -> None:
    """R-G68: neither the sender nor an admin: the home, and the receipt still waits."""
    company = _Company(db_pool, tmp_path, sender=DB_CHATTER)
    invoice_id, told = await _waiting(company)
    before = await company.captured(invoice_id)

    replies = await company.chat.press(_button(told, DROP))

    assert _rules(replies) == HOME
    assert await company.captured(invoice_id) == before


async def test_the_sender_who_lost_gastos_does_not_drop_the_receipt(db_pool: Pool, tmp_path: Path) -> None:
    """R-G68: the sender no longer holds the area: K-002, the front door's answer, and the receipt still
    waits."""
    company = _Company(db_pool, tmp_path, sender=DB_CHATTER)
    sender = await company.chat.ready()
    invoice_id, told = await _waiting(company)
    before = await company.change(invoice_id, sender=sender)
    async with db_pool.connection() as conn:
        assert await store.revoke(conn, sender, "gastos")

    replies = await company.chat.press(_button(told, DROP))

    assert _rules(replies) == ["K-002"]
    assert await company.captured(invoice_id) == before


@pytest.mark.parametrize(
    "button",
    ["gas_capdrop_", "gas_capdrop_x", "gas_capdrop_{id}_PEN", "gas_capdrop_{id}0000000000000000000"],
    ids=["empty", "a word", "a cash button's", "too long"],
)
async def test_a_drop_button_that_names_no_receipt_does_nothing(
    db_pool: Pool, tmp_path: Path, button: str
) -> None:
    """R-G68: an arg that is not a receipt's id, or an id with no row: the home, the receipt waits."""
    company = _Company(db_pool, tmp_path)
    invoice_id, _ = await _waiting(company)
    before = await company.captured(invoice_id)

    taps = [await company.chat.press(each) for each in (button.format(id=invoice_id), _drop(invoice_id + 1))]

    assert [_rules(tap) for tap in taps] == [HOME, HOME]
    assert await company.captured(invoice_id) == before


async def test_the_drop_ends_the_category_question_of_who_dropped(db_pool: Pool, tmp_path: Path) -> None:
    """R-G68, R-G60: "Sí, con propina", then "No es un gasto" on the first message: dropped, the focus is
    closed, text written next gets no answer and a category tap shows the home."""
    company = _Company(db_pool, tmp_path)
    invoice_id, asked = await _asked(company)
    category = await company.chat.press(_button(asked, YES))

    answer = await company.chat.press(_button(asked, DROP))
    async with db_pool.connection() as conn:
        focus = await store.get_focus(conn, OWNER)
    typed = await company.chat.send("Restaurante Ejemplo")
    tap = await company.chat.press(_first_category(category))

    assert (_rules(category), _rules(answer), focus) == (["GA-007"], ["GA-655"], None)
    assert typed == []
    assert _rules(tap) == HOME
    assert (await company.captured(invoice_id)).state == "dropped"
    assert await company.rows("SELECT id FROM catalog_parties WHERE ruc = %s", RUC) == []
    assert await company.expenses() == []


async def test_an_admins_drop_ends_the_category_question_of_the_sender(db_pool: Pool, tmp_path: Path) -> None:
    """R-G68: the sender is asked the category when an admin drops the receipt: the sender's category tap
    shows the home, not GA-626, and nothing is registered."""
    company = _Company(db_pool, tmp_path, sender=DB_CHATTER)
    sender = await company.chat.ready()
    invoice_id, asked = await _asked(company)
    # As the task leaves a receipt whose sender holds the area: the question is the sender's.
    await company.change(invoice_id, sender=sender, person=sender)
    category = await company.chat.press(_button(asked, YES))

    dropped = await company.chat_of(OWNER).press(_button(asked, DROP))
    tap = await company.chat.press(_first_category(category))

    assert (_rules(category), _rules(dropped), _rules(tap)) == (["GA-007"], ["GA-655"], HOME)
    assert await company.sent_to("GA-626") == []
    row = await company.captured(invoice_id)
    assert (row.state, row.person) == ("dropped", OWNER)
    assert await company.expenses() == []


async def test_a_drop_before_the_filing_runs_stops_it(db_pool: Pool, tmp_path: Path) -> None:
    """R-G68, R-G63: "Sí, adjuntarla", then "No es un gasto" before the job: nothing is filed, and no
    GA-635 follows the GA-655."""
    company = _Company(db_pool, tmp_path)
    expense_id, invoice_id, asked = await _asked_about(company)
    jobs, job = await _filing_job(company, invoice_id, expense_id)

    answer = await company.chat.press(_button(asked, DROP))
    filed = await jobs.run(company.chat, job)

    assert (_rules(answer), filed) == (["GA-655"], [])
    assert (await company.expense(expense_id)).invoice_state == "missing"
    assert (await company.captured(invoice_id)).state == "dropped"
    assert [await company.sent_to(text) for text in ("GA-635", "GA-019")] == [[], []]


async def _no_payment_in_soles(company: _Company) -> Told:
    """GA-615 with "Elegir el pago" and "Fue en efectivo"."""
    return await _waiting(company, currency="PEN")


@pytest.mark.parametrize(
    ("told_by", "titles"),
    [
        (_no_payment_in_soles, ["Elegir el pago", "Fue en efectivo"]),
        (_listed, ["Ninguno de esos"]),
        (_expense_question, ["Sí, adjuntarla", "No, es otro gasto"]),
    ],
    ids=["GA-615", "GA-636", "GA-631"],
)
async def test_the_other_buttons_of_a_dropped_receipt_are_old_ones(
    db_pool: Pool, tmp_path: Path, told_by: Callable[[_Company], Awaitable[Told]], titles: list[str]
) -> None:
    """R-G68: after a drop "Fue en efectivo", "Elegir el pago", a list's row, "Ninguno de esos" and "Sí,
    adjuntarla" show the home, and the receipt stays dropped with nothing registered."""
    company = _Company(db_pool, tmp_path)
    invoice_id, told = await told_by(company)
    others = [button for button in told[-1].buttons if button.title != DROP]
    before = await _written(company)
    await company.chat.press(_button(told, DROP))
    dropped = await company.captured(invoice_id)

    taps = [await company.chat.press(button.id) for button in others]

    assert set(titles) <= {button.title for button in others}
    assert len(others) == len(told[-1].buttons) - 1
    assert [_rules(tap) for tap in taps] == [HOME] * len(others)
    assert dropped.state == "dropped"
    assert await company.captured(invoice_id) == dropped
    assert await _written(company) == before


async def test_the_next_run_removes_the_copy_and_the_document_sent_again_is_known(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G68, R-G61, R-G57: after a drop the task deletes the PDF copy, and FF02-2830 under a new capture
    invoice is saved ``known`` with nothing said."""
    company = _Company(db_pool, tmp_path)
    await company.vendor()
    invoice_id, told = await _waiting(company, currency="PEN")
    kept = drive.read_captured(tmp_path, invoice_id)
    await company.chat.press(_button(told, DROP))
    again_id = await company.receipt("2830")

    said = await company.task("capture")

    assert kept == PDF
    assert drive.read_captured(tmp_path, invoice_id) is None
    assert said == []
    assert (await company.captured(again_id)).state == "known"
    assert (await company.captured(invoice_id)).state == "dropped"
