"""R-G64, R-G65: a captured receipt's payment picked from a list, from the task's message to its expense.

The factura FF02-2830 of 112.80 of 29/10/2026 and a statement of October with several lines that could
pay it: the task lists them (GA-636, or GA-637 with a tip), and the owner taps a row or "Ninguno de
esos". The company, its chat and its tasks are ``test_expenses_capture_flow``'s.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    DB_CHATTER,
    OWNER,
    clean_catalog_chat,
)
from integration.test_expenses_after import Pool
from integration.test_expenses_capture_flow import (  # noqa: F401  _clean is autouse once imported
    HOME,
    ISSUED,
    PAID,
    RUC,
    SOLES,
    TOTAL,
    VENDOR,
    _button,
    _clean,
    _Company,
    _first_category,
    _rules,
    _waiting,
)
from invoicebot.channels.base import OutboundMessage
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.bank.lines import Line
from invoicebot.modules.expenses import capture_pick

pytestmark = pytest.mark.asyncio(loop_scope="session")

NONE = "Ninguno de esos"
#: October's lines, as a list's row names them and as a receipt holds them.
FIRST, SECOND, THIRD = (f"BA-PEN:2026-10:{nn}" for nn in (1, 2, 3))
SECOND_KEY = ("BA-PEN", 2026, 10, 2)
#: How GA-617 names a payment of the receipt's total from the bank account.
BANK_PAID = "el 29/10/2026: S/ 112.80. "


def _line(amount: Decimal = TOTAL) -> Line:
    """A purchase of ``amount`` on the receipt's date."""
    return Line(ISSUED, "COMPRA POS RESTAURANTE", "out", amount)


async def _listed(company: _Company, amount: Decimal = TOTAL) -> tuple[int, list[OutboundMessage]]:
    """Take FF02-2830 with two lines of ``amount`` on its date in; return its id and the task's list."""
    await company.statement(10, _line(amount), _line(amount))
    await company.statement(11)
    await company.task("capture")
    invoice_id = await company.receipt("2830")
    return invoice_id, await company.task("capture")


def _row(listed: list[OutboundMessage], position: int) -> str:
    """Return the button of the list's row at ``position``, the first being 1."""
    return listed[-1].buttons[position - 1].id


async def _new_line(company: _Company, nn: int) -> None:
    """Add an open line of the receipt's total and date to October's matched statement."""
    async with company.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO bank_lines (account_code, year, month, nn, day, description, direction, amount) "
            "VALUES ('BA-PEN', 2026, 10, %s, %s, 'COMPRA POS RESTAURANTE', 'out', %s)",
            (nn, ISSUED, TOTAL),
        )


async def _link_second_line(company: _Company) -> None:
    """Link the second line to a book row typed by hand, as the sync does for another purchase's payment."""
    async with company.pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, row_date, date_text, concept, "
            "out_pen, state, kind) "
            "VALUES ('owner', %s, 'BA S/', %s, 'x', 'Almuerzo', %s, 'present', 'expense') RETURNING id",
            (uuid4().hex, ISSUED, TOTAL),
        )
        [(row_id,)] = await cur.fetchall()
        assert await bank_api.link_line(conn, SECOND_KEY, row_id)


# --- A tap on a row ---


async def test_a_tap_on_a_row_opens_a_known_vendors_expense(db_pool: Pool, tmp_path: Path) -> None:
    """R-G64: two lines of the total, GA-636, a vendor with its usual category: one tap on the second row
    opens the expense paid by that line, GA-617 names it, and the other line stays open."""
    company = _Company(db_pool, tmp_path)
    await company.vendor()
    invoice_id, told = await _listed(company)

    opened = await company.chat.press(_row(told, 2))

    assert _rules(told) == ["GA-636"]
    assert [button.id for button in told[-1].buttons] == [
        f"gas_capline_{invoice_id}_{FIRST}",
        f"gas_capline_{invoice_id}_{SECOND}",
        f"gas_capnone_{invoice_id}_{capture_pick.offer_mark((FIRST, SECOND))}",
    ]
    assert set(_rules(opened)) == {"GA-617"}
    assert BANK_PAID in opened.texts_with("GA-617")[0]
    [_, expense] = await company.expenses()
    [payment] = await company.payments(expense)
    assert (payment.account_code, payment.amount, payment.paid_on) == ("BA-PEN", TOTAL, ISSUED)
    captured = await company.captured(invoice_id)
    assert (captured.state, captured.line, captured.by_hand) == ("done", SECOND_KEY, False)
    assert await company.rows("SELECT nn FROM bank_lines WHERE book_row_id IS NOT NULL") == [(2,)]


async def test_a_tap_on_a_row_of_the_tip_list_opens_the_expense_with_its_tip(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G64: two lines of 115.80 on the receipt's date, GA-637: the tapped one pays it with 3.00 of tip,
    and the book row ends " [+3 DE PROPINA]"."""
    company = _Company(db_pool, tmp_path)
    await company.vendor()
    invoice_id, told = await _listed(company, PAID)

    opened = await company.chat.press(_row(told, 1))

    assert _rules(told) == ["GA-637"]
    assert set(_rules(opened)) == {"GA-617"}
    [_, expense] = await company.expenses()
    assert expense.tip == Decimal("3.00")
    [row] = await company.book_rows()
    assert row.out_pen == PAID
    assert row.concept.endswith(" [+3 DE PROPINA]")
    assert (await company.captured(invoice_id)).state == "done"


async def test_a_tap_on_a_row_asks_a_new_vendors_category_and_name(db_pool: Pool, tmp_path: Path) -> None:
    """R-G64: the tap is GA-612's "Registrar" for that line: the category, the short name, the expense."""
    company = _Company(db_pool, tmp_path)
    invoice_id, told = await _listed(company)

    category = await company.chat.press(_row(told, 2))
    name = await company.chat.press(_first_category(category))
    opened = await company.chat.press(_button(name, "Usar ese nombre"))

    assert (_rules(category), _rules(name)) == (["GA-007"], ["GA-614"])
    assert set(_rules(opened)) == {"GA-617"}
    assert await company.rows("SELECT short_name FROM catalog_parties WHERE ruc = %s", RUC) == [(VENDOR,)]
    [expense] = await company.expenses()
    [payment] = await company.payments(expense)
    assert (payment.account_code, payment.amount) == ("BA-PEN", TOTAL)
    captured = await company.captured(invoice_id)
    assert (captured.state, captured.line) == ("done", SECOND_KEY)


async def test_a_tap_on_a_row_linked_meanwhile_says_it_is_no_longer_free(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G64: the tapped line got a book row since the list: GA-625, no expense, and the next run asks
    GA-612 about the line that is left."""
    company = _Company(db_pool, tmp_path)
    invoice_id, told = await _listed(company)
    await _link_second_line(company)

    taken = await company.chat.press(_row(told, 2))
    waiting = await company.captured(invoice_id)
    asked = await company.task("capture")

    assert _rules(taken) == ["GA-625"]
    assert (waiting.state, waiting.line, waiting.told) == ("waiting", None, "GA-625")
    assert await company.expenses() == []
    assert (_rules(asked), asked[0].profile_id) == (["GA-612"], OWNER)
    row = await company.captured(invoice_id)
    assert (row.state, row.line) == ("asked", ("BA-PEN", 2026, 10, 1))


async def test_a_row_under_the_no_payment_text_opens_a_line_that_now_fits(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G65: told GA-615, then a line of the total arrives: a row that names it goes on as a list's does."""
    company = _Company(db_pool, tmp_path)
    invoice_id, told = await _waiting(company)
    await _new_line(company, 1)

    category = await company.chat.press(f"gas_capline_{invoice_id}_{FIRST}")

    assert (_rules(told), _rules(category)) == (["GA-615"], ["GA-007"])
    assert (await company.captured(invoice_id)).state == "waiting"


# --- A row that is an old button ---


async def test_a_row_of_a_line_the_list_did_not_show_is_an_old_button(db_pool: Pool, tmp_path: Path) -> None:
    """R-G64: a third line of the total came after the list: a row naming it answers with the home."""
    company = _Company(db_pool, tmp_path)
    invoice_id, _ = await _listed(company)
    await _new_line(company, 3)
    before = await company.captured(invoice_id)

    replies = await company.chat.press(f"gas_capline_{invoice_id}_{THIRD}")

    assert _rules(replies) == HOME
    assert await company.captured(invoice_id) == before


async def test_a_row_under_the_no_payment_text_of_no_open_line_is_an_old_button(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G65: told GA-615, a row whose key is no open line: the home, and the receipt waits as it was."""
    company = _Company(db_pool, tmp_path)
    invoice_id, _ = await _waiting(company)
    before = await company.captured(invoice_id)

    replies = await company.chat.press(f"gas_capline_{invoice_id}_{FIRST}")

    assert _rules(replies) == HOME
    assert await company.captured(invoice_id) == before


@pytest.mark.parametrize("state", ["asked", "ready", "done"])
async def test_the_list_of_a_receipt_that_no_longer_waits_is_old(
    db_pool: Pool, tmp_path: Path, state: str
) -> None:
    """R-G64: the receipt got a line, or its expense, since the list: a row and "Ninguno de esos" answer
    with the home and change nothing."""
    company = _Company(db_pool, tmp_path)
    invoice_id, told = await _listed(company)
    changed = await company.change(invoice_id, state=state, line=("BA-PEN", 2026, 10, 1), person=OWNER)

    replies = [await company.chat.press(_row(told, 2)), await company.chat.press(_button(told, NONE))]

    assert [_rules(each) for each in replies] == [HOME, HOME]
    assert await company.captured(invoice_id) == changed
    assert await company.expenses() == []


async def test_another_holder_of_gastos_does_not_answer_the_list(db_pool: Pool, tmp_path: Path) -> None:
    """R-G64: neither the sender nor an admin: a row and "Ninguno de esos" answer with the home."""
    company = _Company(db_pool, tmp_path, sender=DB_CHATTER)
    invoice_id, told = await _listed(company)
    before = await company.captured(invoice_id)

    replies = [await company.chat.press(_row(told, 2)), await company.chat.press(_button(told, NONE))]

    assert [_rules(each) for each in replies] == [HOME, HOME]
    assert await company.captured(invoice_id) == before


async def test_the_sender_who_holds_gastos_answers_the_list(db_pool: Pool, tmp_path: Path) -> None:
    """R-G64: the receipt's sender, holding the area, is asked the category after the tap."""
    company = _Company(db_pool, tmp_path, sender=DB_CHATTER)
    invoice_id, told = await _listed(company)
    await company.change(invoice_id, sender=await company.chat.ready())

    replies = await company.chat.press(_row(told, 2))

    assert _rules(replies) == ["GA-007"]


@pytest.mark.parametrize(
    "button",
    [
        "gas_capline_{id}_no-line",
        "gas_capline_x_BA-PEN:2026-10:1",
        "gas_capline_999999999999_BA-PEN:2026-10:1",
        "gas_capnone_{id}_{mark}0",
        "gas_capnone_{id}_",
        "gas_capnone_999999999999_{mark}",
    ],
)
async def test_a_button_that_names_no_receipt_or_no_line_is_an_old_one(
    db_pool: Pool, tmp_path: Path, button: str
) -> None:
    """R-G64: a button's id comes from the channel: one that is not a list's answers with the home."""
    company = _Company(db_pool, tmp_path)
    invoice_id, _ = await _listed(company)
    before = await company.captured(invoice_id)
    mark = capture_pick.offer_mark((FIRST, SECOND))

    replies = await company.chat.press(button.format(id=invoice_id, mark=mark))

    assert _rules(replies) == HOME
    assert await company.captured(invoice_id) == before


# --- "Ninguno de esos" ---


async def test_ninguno_de_esos_refuses_every_line_the_list_showed(db_pool: Pool, tmp_path: Path) -> None:
    """R-G64: both lines are refused and the answer is GA-646; with the statements in the next run says
    GA-615, once, and neither line is proposed again or taken from an old row."""
    company = _Company(db_pool, tmp_path)
    invoice_id, told = await _listed(company)

    none = await company.chat.press(_button(told, NONE))
    refused = await company.captured(invoice_id)
    no_payment = await company.task("capture")
    again = await company.task("capture")
    old_row = await company.chat.press(_row(told, 1))

    assert _rules(none) == ["GA-646"]
    assert (refused.state, refused.line, refused.told) == ("waiting", None, "GA-646")
    assert refused.refused == (FIRST, SECOND)
    assert (_rules(no_payment), again) == (["GA-615"], [])
    assert _rules(old_row) == HOME
    assert (await company.captured(invoice_id)).refused == (FIRST, SECOND)
    assert await company.expenses() == []


async def test_ninguno_de_esos_of_a_list_said_again_since_refuses_nothing(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G64: a third line makes the list be said again: the first message's button answers with the home
    and refuses nothing; the second message's refuses the three."""
    company = _Company(db_pool, tmp_path)
    invoice_id, first = await _listed(company)
    await _new_line(company, 3)
    second = await company.task("capture")

    old = await company.chat.press(_button(first, NONE))
    unchanged = await company.captured(invoice_id)
    new = await company.chat.press(_button(second, NONE))

    assert (_rules(second), _rules(old), _rules(new)) == (["GA-636"], HOME, ["GA-646"])
    assert (unchanged.refused, unchanged.told) == ((), "GA-636")
    assert (await company.captured(invoice_id)).refused == (FIRST, SECOND, THIRD)


# --- The cash button of an older message ---


async def test_an_old_cash_button_does_nothing_while_the_list_stands(db_pool: Pool, tmp_path: Path) -> None:
    """R-G62, R-G64: GA-623's "Fue en efectivo" after the statements brought two lines that fit: the home;
    no cash expense is opened and the list still stands."""
    company = _Company(db_pool, tmp_path)
    invoice_id, waiting = await _waiting(company, statements=False)
    await company.statement(10, _line(), _line())
    await company.statement(11)
    listed = await company.task("capture")
    before = await company.captured(invoice_id)

    replies = await company.chat.press(_button(waiting, SOLES))

    assert (_rules(waiting), _rules(listed), _rules(replies)) == (["GA-623"], ["GA-636"], HOME)
    assert await company.captured(invoice_id) == before
    assert await company.expenses() == []
