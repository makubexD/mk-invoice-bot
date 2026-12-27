"""R-G68: "No es un gasto" on a captured receipt, from the tap to the dropped row, on fakes.

The factura FF02-2830 of 112.80 of 29/10/2026, taken by the task and told or asked about in the chat.
One tap on the last button of any of its messages drops it: nothing is registered, and neither the
task nor an older button brings it back. The company, its chat and its tasks are
``test_expenses_capture_flow``'s.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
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
    MONTH,
    PDF,
    PDF_SOLES,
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
#: The button under GA-657: the vendor's later receipts are asked about again.
UNDO = "Deshacer"
#: Another vendor: a word about the issuer leaves its receipts alone.
OTHER_RUC, OTHER_ISSUER = "20000000002", "FERRETERIA EJEMPLO SAC"
#: A bank line of the receipt's exact total on its date.
EXACT = Line(ISSUED, "COMPRA POS RESTAURANTE", "out", TOTAL)
#: What GA-654 and GA-655 say of the dropped receipt.
SAID = f"la factura {DOC} de {ISSUER} no es un gasto de la empresa"
#: A receipt's messages: its id and what the bot last sent about it.
Told = tuple[int, list[OutboundMessage]]


def _drop(invoice_id: int) -> str:
    """Return the id of the receipt's "No es un gasto"."""
    return f"gas_capdrop_{invoice_id}"


def _never(invoice_id: int) -> str:
    """Return the id of the "Ninguno es un gasto" under the answer to that receipt's drop."""
    return f"gas_capnever_{invoice_id}"


def _undo(ruc: str) -> str:
    """Return the id of the "Deshacer" under the answer about that vendor."""
    return f"gas_capundo_{ruc}"


async def _remembered(company: _Company) -> list[tuple[Any, ...]]:
    """Return the vendors none of whose receipts is an expense, with the name and who said so."""
    return await company.rows("SELECT ruc, issuer_name, person FROM expenses_captured_dropped")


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

    assert (_rules(category), _rules(answer), focus) == (["GA-661"], ["GA-655"], None)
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

    assert (_rules(category), _rules(dropped), _rules(tap)) == (["GA-661"], ["GA-655"], HOME)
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


async def _offered(company: _Company, *lines: Line) -> Told:
    """The owner drops FF02-2829 of the vendor, with October's ``lines`` and November's statement in.

    Return that receipt's id and the GA-655 that answered, whose button is "Ninguno es un gasto".
    """
    await company.statement(10, *lines)
    await company.statement(11)
    await company.task("capture")
    invoice_id = await company.receipt("2829")
    told = await company.task("capture")
    return invoice_id, list(await company.chat.press(_button(told, DROP)))


async def test_ninguno_es_un_gasto_remembers_the_vendor_and_drops_its_open_receipts(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G68: the vendor's RUC is kept with its name and the admin; its receipt told GA-615 and the one
    asked GA-612 are dropped in the admin's name with no line; one that is ``ready`` and another
    vendor's are as they were; GA-657 offers "Deshacer"."""
    company = _Company(db_pool, tmp_path)
    first, offer = await _offered(company, EXACT)
    # FF02-2831 refuses the line, so it is told it has no payment; FF02-2830 is then asked about it.
    told_id = await company.receipt("2831")
    await company.chat.press(_button(await company.task("capture"), NOT_THIS))
    told = await company.task("capture")
    asked_id = await company.receipt("2830")
    asked = await company.task("capture")
    ready_id, other_id = [await company.receipt(numero) for numero in ("2832", "2833")]
    await company.task("capture")
    before = await company.captured(asked_id)
    ready = await company.change(ready_id, state="ready", cash=True, person=OWNER)
    other = await company.change(other_id, ruc=OTHER_RUC, issuer_name=OTHER_ISSUER)

    answer = await company.chat.press(_button(offer, EVERY))

    assert (_rules(asked), before.state, before.line) == (["GA-612"], "asked", LINE_KEY)
    assert (_rules(told), (await company.captured(other_id)).state) == (["GA-615"], "waiting")
    assert _rules(answer) == ["GA-657"]
    assert f"los comprobantes de {ISSUER}" in answer[-1].text
    assert [(button.id, button.title) for button in answer[-1].buttons] == [(_undo(RUC), UNDO)]
    assert await _remembered(company) == [(RUC, ISSUER, OWNER)]
    for invoice_id in (first, asked_id, told_id):
        row = await company.captured(invoice_id)
        assert (row.state, row.person, row.line, row.tapped) == ("dropped", OWNER, None, False)
    assert await company.captured(ready_id) == ready
    assert await company.captured(other_id) == other


async def test_ninguno_es_un_gasto_ends_the_admins_question_about_another_receipt(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G68, R-G60: "Registrar" on another receipt of the vendor, then "Ninguno es un gasto": that
    receipt is dropped, and the category tap after it shows the home with nothing registered."""
    company = _Company(db_pool, tmp_path)
    _, offer = await _offered(company, EXACT)
    invoice_id = await company.receipt("2830")
    asked = await company.task("capture")
    category = await company.chat.press(_button(asked, "Registrar"))

    answer = await company.chat.press(_button(offer, EVERY))
    tap = await company.chat.press(_first_category(category))

    assert (_rules(asked), _rules(category)) == (["GA-612"], ["GA-661"])
    assert (_rules(answer), _rules(tap)) == (["GA-657"], HOME)
    assert (await company.captured(invoice_id)).state == "dropped"
    assert await company.sent_to("GA-626") == []
    assert await company.rows("SELECT id FROM catalog_parties WHERE ruc = %s", RUC) == []
    assert await company.expenses() == []


@pytest.mark.parametrize("remembered", [True, False], ids=["remembered", "not remembered"])
async def test_a_remembered_vendors_receipt_that_would_open_alone_is_taken_in_silence(
    db_pool: Pool, tmp_path: Path, remembered: bool
) -> None:
    """R-G68, R-G60: a factura in soles of a vendor with a usual category, its exact line free: the task
    opens it alone (GA-617) unless the vendor is remembered; then it is saved ``dropped``, nothing is
    said, nothing opens, no copy is kept and the line stays free."""
    company = _Company(db_pool, tmp_path)
    await company.vendor()
    _, offer = await _offered(company, EXACT)
    if remembered:
        await company.chat.press(_button(offer, EVERY))
    before = await _written(company)
    invoice_id = await company.receipt("2830", pdf=PDF_SOLES)

    said = await company.task("capture")

    row = await company.captured(invoice_id)
    async with db_pool.connection() as conn:
        held = await capture_store.held_lines(conn)
    if not remembered:
        assert (_rules(said), row.state, row.line) == (["GA-617", "GA-664"], "done", LINE_KEY)
        return
    assert said == []
    assert (row.state, row.line, row.expense_id) == ("dropped", None, None)
    assert drive.read_captured(tmp_path, invoice_id) is None
    assert held == frozenset()
    assert await _written(company) == before


async def test_a_second_ninguno_es_un_gasto_is_an_old_button(db_pool: Pool, tmp_path: Path) -> None:
    """R-G68: the vendor is remembered already: the home, and one row in the table."""
    company = _Company(db_pool, tmp_path)
    _, offer = await _offered(company)
    first = await company.chat.press(_button(offer, EVERY))

    second = await company.chat.press(_button(offer, EVERY))

    assert (_rules(first), _rules(second)) == (["GA-657"], HOME)
    assert await _remembered(company) == [(RUC, ISSUER, OWNER)]


@pytest.mark.parametrize(
    ("sender", "state"),
    [(DB_CHATTER, "dropped"), (OWNER, "waiting"), (OWNER, "known")],
    ids=["not an admin", "waiting", "known"],
)
async def test_ninguno_es_un_gasto_needs_an_admin_and_a_dropped_receipt(
    db_pool: Pool, tmp_path: Path, sender: str, state: str
) -> None:
    """R-G68: a holder of ``gastos`` who is no admin, or a receipt that waits or is known: the home, no
    vendor is remembered and the row is as it was."""
    company = _Company(db_pool, tmp_path, sender=sender)
    invoice_id, _ = await _waiting(company)
    changed = await company.change(invoice_id, state=state)

    replies = await company.chat.press(_never(invoice_id))

    assert _rules(replies) == HOME
    assert await _remembered(company) == []
    assert await company.captured(invoice_id) == changed


async def test_deshacer_forgets_the_vendor_for_the_receipts_that_arrive_later(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G68: the table is empty and GA-658 names the vendor, with no button; the receipts dropped stay
    dropped; the next factura waits and is told as usual; a second tap is an old button's."""
    company = _Company(db_pool, tmp_path)
    first, offer = await _offered(company)
    open_id = await company.receipt("2831")
    await company.task("capture")
    vendor = await company.chat.press(_button(offer, EVERY))

    undone = await company.chat.press(_button(vendor, UNDO))
    again = await company.chat.press(_button(vendor, UNDO))
    next_id = await company.receipt("2830")
    told = await company.task("capture")

    assert (_rules(vendor), _rules(undone), _rules(again)) == (["GA-657"], ["GA-658"], HOME)
    assert f"los comprobantes de {ISSUER} que lleguen" in undone[-1].text
    assert not undone[-1].buttons
    assert await _remembered(company) == []
    assert [(await company.captured(each)).state for each in (first, open_id)] == ["dropped", "dropped"]
    assert ((await company.captured(next_id)).state, _rules(told)) == ("waiting", ["GA-615"])


@pytest.mark.parametrize(
    ("sender", "arg"),
    [(DB_CHATTER, RUC), (OWNER, RUC[:-1]), (OWNER, f"{RUC[:-1]}A"), (OWNER, f"{RUC}0"), (OWNER, OTHER_RUC)],
    ids=["not an admin", "ten digits", "a letter", "twelve digits", "another vendor"],
)
async def test_a_deshacer_that_is_not_an_admins_or_names_no_remembered_vendor_does_nothing(
    db_pool: Pool, tmp_path: Path, sender: str, arg: str
) -> None:
    """R-G68: a tap by a person who is no admin, or an arg that is not a remembered RUC: the home, and
    the vendor stays remembered."""
    company = _Company(db_pool, tmp_path, sender=sender)
    async with db_pool.connection() as conn:
        await capture_store.drop_vendor(conn, RUC, ISSUER, OWNER)

    replies = await company.chat.press(_undo(arg))

    assert _rules(replies) == HOME
    assert await _remembered(company) == [(RUC, ISSUER, OWNER)]


async def test_after_deshacer_the_first_answers_button_remembers_the_vendor_again(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G68: "Deshacer", a new factura that waits, then the "Ninguno es un gasto" of the first answer:
    GA-657, the vendor is remembered and that factura is dropped."""
    company = _Company(db_pool, tmp_path)
    _, offer = await _offered(company)
    vendor = await company.chat.press(_button(offer, EVERY))
    await company.chat.press(_button(vendor, UNDO))
    invoice_id = await company.receipt("2830")
    await company.task("capture")

    again = await company.chat.press(_button(offer, EVERY))

    assert _rules(again) == ["GA-657"]
    assert await _remembered(company) == [(RUC, ISSUER, OWNER)]
    row = await company.captured(invoice_id)
    assert (row.state, row.person) == ("dropped", OWNER)


@dataclass(frozen=True)
class _Example:
    """What R-G68's worked example said on its way; the receipts are named by the order they arrive."""

    first: int
    asked: list[OutboundMessage]
    dropped: list[OutboundMessage]
    quiet: list[list[OutboundMessage]]
    held: frozenset[Any]
    resent: tuple[int, list[OutboundMessage]]
    vendor: list[OutboundMessage]
    second: tuple[int, list[OutboundMessage]]
    undone: list[OutboundMessage]
    third: tuple[int, list[OutboundMessage]]


async def _example(company: _Company) -> _Example:
    """Play the worked example: the drop, the vendor's word and "Deshacer", with a factura after each.

    The vendor is in the catalog and October's statement has one payment of the receipt's total.
    """
    await company.vendor()
    await company.statement(10, EXACT)
    await company.statement(11)
    await company.task("capture")
    first = await company.receipt("2830")
    asked = await company.task("capture")
    dropped = list(await company.chat.press(_button(asked, DROP)))
    quiet = [await company.task("capture") for _ in range(3)]
    async with company.pool.connection() as conn:
        held = await capture_store.held_lines(conn)
    resent = (await company.receipt("2830"), await company.task("capture"))
    vendor = list(await company.chat.press(_button(dropped, EVERY)))
    second = (await company.receipt("2831"), await company.task("capture"))
    undone = list(await company.chat.press(_button(vendor, UNDO)))
    third = (await company.receipt("2832"), await company.task("capture"))
    return _Example(first, asked, dropped, quiet, held, resent, vendor, second, undone, third)


async def test_the_example_a_dropped_receipt_is_never_asked_about_again(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G68: GA-612 with three buttons, "No es un gasto", GA-655: three more runs say nothing, no
    receipt holds the bank line, the same document sent again is ``known`` in silence, and the copy of
    the PDF is gone."""
    company = _Company(db_pool, tmp_path)

    example = await _example(company)

    assert _rules(example.asked) == ["GA-612"]
    assert [button.title for button in example.asked[0].buttons] == ["Registrar", NOT_THIS, DROP]
    assert _rules(example.dropped) == ["GA-655"]
    assert SAID in example.dropped[-1].text
    assert (example.quiet, example.held) == ([[], [], []], frozenset())
    again_id, said = example.resent
    assert ((await company.captured(again_id)).state, said) == ("known", [])
    assert (await company.captured(example.first)).state == "dropped"
    assert drive.read_captured(tmp_path, example.first) is None


async def test_the_example_the_vendors_next_factura_is_taken_in_silence(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G68: "Ninguno es un gasto", GA-657: the next factura, its payment in the statement, is saved
    ``dropped``, nothing is said, and it holds no line."""
    company = _Company(db_pool, tmp_path)

    example = await _example(company)

    assert _rules(example.vendor) == ["GA-657"]
    assert [button.title for button in example.vendor[-1].buttons] == [UNDO]
    second_id, said = example.second
    row = await company.captured(second_id)
    assert (row.state, row.line, said) == ("dropped", None, [])
    assert drive.read_captured(tmp_path, second_id) is None


async def test_the_example_after_deshacer_the_next_factura_is_asked_and_nothing_was_written(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G68: "Deshacer", GA-658: the factura after it is asked GA-612 about the payment. In the whole
    example no expense, payment or book row was written and the month's folder got no order folder."""
    company = _Company(db_pool, tmp_path)

    example = await _example(company)

    assert _rules(example.undone) == ["GA-658"]
    third_id, asked = example.third
    row = await company.captured(third_id)
    assert (_rules(asked), row.state, row.line) == (["GA-612"], "asked", LINE_KEY)
    assert [button.title for button in asked[0].buttons] == ["Registrar", NOT_THIS, DROP]
    # The vendor's expense of September, which gives its usual category, is the only one.
    assert await _written(company) == [(1, 0, 0)]
    assert await company.folders.children(company.folders.mkdir(MONTH)) == []
    assert await company.sent_to("GA-617") == []
