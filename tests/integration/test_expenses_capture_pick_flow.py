"""R-G64, R-G65: a captured receipt's payment picked from a list, from the task's message to its expense.

The factura FF02-2830 of 112.80 of 29/10/2026 and a statement of October with several lines that could
pay it: the task lists them (GA-636, or GA-637 with a tip), and the owner taps a row or "Ninguno de
esos". With no line that fits it, GA-615's "Elegir el pago" lists the bank's open lines, and one that
does not fit is confirmed with "Registrar" (GA-642). The company, its chat and its tasks are
``test_expenses_capture_flow``'s.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    DB_CHATTER,
    OWNER,
    clean_catalog_chat,
)
from integration.expenses_fakes import SETTINGS
from integration.test_expenses_after import Pool
from integration.test_expenses_capture_flow import (  # noqa: F401  _clean is autouse once imported
    ACCOUNT,
    BANK_SOLES,
    BOOK,
    DOC,
    DOLLARS,
    HAND_ROW,
    HOME,
    ISSUED,
    MONTH,
    PAID,
    PDF,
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
from invoicebot.kernel.config import ErpConfig
from invoicebot.modules import AVAILABLE
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.bank.lines import Line
from invoicebot.modules.expenses import capture_pick, month_check
from invoicebot.modules.expenses.records import Expense
from invoicebot.pdfunlock.unlock import HelperUnlocker
from invoicebot.queue.worker import HEAVY

pytestmark = pytest.mark.asyncio(loop_scope="session")

NONE = "Ninguno de esos"
#: The last button of every text about a receipt with no expense yet (R-G68).
DROP = "No es un gasto"
CHOOSE, REGISTER, BACK, MORE = "Elegir el pago", "Registrar", "Volver", "Más"
#: October's lines, as a list's row names them and as a receipt holds them.
FIRST, SECOND, THIRD = (f"BA-PEN:2026-10:{nn}" for nn in (1, 2, 3))
SECOND_KEY = ("BA-PEN", 2026, 10, 2)
#: How GA-617 names a payment of the receipt's total from the bank account.
BANK_PAID = "el 29/10/2026: S/ 112.80. "
#: Lines that do not fit the receipt: above the most a tip allows, below the total, and 20 days later.
OVER = Line(ISSUED, "COMPRA POS RESTAURANTE", "out", Decimal("130.00"))
UNDER = Line(ISSUED, "COMPRA POS RESTAURANTE", "out", Decimal("80.00"))
LATE = Line(ISSUED + timedelta(days=20), "TRANSFERENCIA A TERCEROS", "out", TOTAL)
#: Where ``_no_payment`` files them: October's two, in that order, and November's one.
OVER_AT, UNDER_AT, LATE_AT = "BA-PEN:2026-10:1", "BA-PEN:2026-10:2", "BA-PEN:2026-11:1"
#: The days "Elegir el pago" reaches: 31 before and after the receipt's date.
REACH = "entre el 28/09/2026 y el 29/11/2026"
DOLLAR_ACCOUNT = {"code": "BA-USD", "name": "Banco A", "currency": "USD", "sheet_code": "BU"}
#: A purchase 20% above the receipt's total, more than a tip is proposed for, and that difference.
GENEROUS = Line(ISSUED, "COMPRA POS RESTAURANTE", "out", Decimal("135.36"))
BIG_TIP = Decimal("22.56")
LINKS = "SELECT nn, book_row_id FROM bank_lines ORDER BY year, month, nn"
#: The account as the bank module's own settings hold it, and the text id of its unknown-line question.
BANK_ACCOUNT = {
    **ACCOUNT,
    "last4": "1234",
    "bank_folder": "Banco A",
    "currency_folder": "Soles",
    "format": "range",
    "first_month": "2026-09",
}
UNKNOWN_LINE = "GA-037"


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


async def _new_line(company: _Company, nn: int, amount: Decimal = TOTAL) -> None:
    """Add an open line of ``amount`` on the receipt's date to October's matched statement."""
    async with company.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO bank_lines (account_code, year, month, nn, day, description, direction, amount) "
            "VALUES ('BA-PEN', 2026, 10, %s, %s, 'COMPRA POS RESTAURANTE', 'out', %s)",
            (nn, ISSUED, amount),
        )


async def _link(company: _Company, key: bank_api.LineKey, amount: Decimal = TOTAL) -> None:
    """Link the line of ``key`` to a book row typed by hand, as the sync does for another purchase."""
    async with company.pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, row_date, date_text, concept, "
            "out_pen, state, kind) "
            "VALUES ('owner', %s, 'BA S/', %s, 'x', 'Almuerzo', %s, 'present', 'expense') RETURNING id",
            (uuid4().hex, ISSUED, amount),
        )
        [(row_id,)] = await cur.fetchall()
        assert await bank_api.link_line(conn, key, row_id)


async def _no_payment(
    company: _Company, october: Sequence[Line] = (), november: Sequence[Line] = ()
) -> tuple[int, list[OutboundMessage]]:
    """Take FF02-2830 with those lines in, none of which fits it; return its id and the task's GA-615."""
    await company.statement(10, *october)
    await company.statement(11, *november)
    return await _waiting(company, statements=False)


def _line_row(invoice_id: int, key: str) -> str:
    """Return the button of the row that names the line ``key`` for that receipt."""
    return f"gas_capline_{invoice_id}_{key}"


def _titles(sent: Sequence[Any]) -> list[str]:
    return [button.title for button in sent[-1].buttons]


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
        f"gas_capdrop_{invoice_id}",
    ]
    assert set(_rules(opened)) == {"GA-617", "GA-664"}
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
    assert set(_rules(opened)) == {"GA-617", "GA-664"}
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

    assert (_rules(category), _rules(name)) == (["GA-661"], ["GA-614"])
    assert set(_rules(opened)) == {"GA-617", "GA-664"}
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
    await _link(company, SECOND_KEY)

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

    assert (_rules(told), _rules(category)) == (["GA-615"], ["GA-661"])
    assert (await company.captured(invoice_id)).state == "waiting"


async def test_a_row_under_the_no_payment_text_that_fits_with_a_tip_is_confirmed(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G65, R-G66: told GA-615, then 125.00 of the receipt's date arrives. Nobody said the 12.20 are a
    tip: its row is confirmed with GA-642, "Registrar" opens the expense with no tip, and GA-643 offers it."""
    company = _Company(db_pool, tmp_path)
    await company.vendor()
    invoice_id, _ = await _waiting(company)
    await _new_line(company, 1, Decimal("125.00"))

    confirm = await company.chat.press(_line_row(invoice_id, FIRST))
    opened = await company.chat.press(_button(confirm, REGISTER))

    assert _rules(confirm) == ["GA-642"]
    assert set(_rules(opened)) == {"GA-617", "GA-664", "GA-643"}
    assert "Si los S/ 12.20 de más son propina" in opened.texts_with("GA-643")[0]
    [_, expense] = await company.expenses()
    [payment] = await company.payments(expense)
    assert (payment.amount, expense.tip) == (Decimal("125.00"), None)
    assert (await company.captured(invoice_id)).by_hand


async def test_a_row_under_the_no_payment_text_names_a_book_row_typed_since(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G65, R-G61: told GA-615, a line of the total arrives and 115.80 of that day is typed in the book:
    the line's row answers GA-627, as "Elegir el pago" does, and nothing is opened."""
    company = _Company(db_pool, tmp_path)
    await company.vendor()
    invoice_id, _ = await _waiting(company)
    await _new_line(company, 1)
    company.sheet.seed(*BOOK, HAND_ROW, ["BA S/", "29/10/2026", "Almuerzo", None, PAID, None, None])
    await company.task("sync")

    in_book = await company.chat.press(_line_row(invoice_id, FIRST))

    assert _rules(in_book) == ["GA-627"]
    row = await company.captured(invoice_id)
    assert (row.state, row.line, row.told) == ("waiting", None, "GA-627")
    assert len(await company.expenses()) == 1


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

    assert _rules(replies) == ["GA-661"]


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


# --- "Elegir el pago" ---


async def test_elegir_el_pago_lists_the_open_lines_the_nearest_amount_first(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G65: told GA-615 with open lines of 130.00, 80.00 and, 20 days later, 112.80: GA-640 lists them
    as 112.80, 130.00, 80.00 between the two dates, and the receipt stays told GA-615."""
    company = _Company(db_pool, tmp_path)
    invoice_id, told = await _no_payment(company, [OVER, UNDER], [LATE])

    listed = await company.chat.press(_button(told, CHOOSE))

    assert (_rules(told), _rules(listed)) == (["GA-615"], ["GA-640"])
    assert [(button.id, button.title) for button in listed[-1].buttons] == [
        (_line_row(invoice_id, LATE_AT), "18/11 S/ 112.80"),
        (_line_row(invoice_id, OVER_AT), "29/10 S/ 130.00"),
        (_line_row(invoice_id, UNDER_AT), "29/10 S/ 80.00"),
    ]
    assert f"{REACH}. Toca el que pagó la factura FF02-2830 (112.80)." in listed[-1].text
    assert (await company.captured(invoice_id)).told == "GA-615"


async def test_a_payment_of_another_day_is_confirmed_and_opens_the_expense_in_its_month(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G65: a tap on 112.80 of 18/11: GA-642; "Registrar" opens the expense in November, paid 112.80 on
    that day; GA-617 and no GA-643."""
    company = _Company(db_pool, tmp_path)
    await company.vendor()
    invoice_id, _ = await _no_payment(company, [OVER, UNDER], [LATE])

    confirm = await company.chat.press(_line_row(invoice_id, LATE_AT))
    waiting = await company.captured(invoice_id)
    opened = await company.chat.press(_button(confirm, REGISTER))

    assert _rules(confirm) == ["GA-642"]
    assert confirm[-1].text.endswith(
        "La factura FF02-2830 es de 112.80, del 29/10/2026. El pago que elegiste es de S/ 112.80, del "
        "18/11/2026, en Banco A · PEN. No coinciden. ¿La registro con ese pago?"
    )
    assert _titles(confirm) == [REGISTER, BACK]
    assert (waiting.state, waiting.line, waiting.told) == ("waiting", None, "GA-615")
    assert set(_rules(opened)) == {"GA-617", "GA-664"}
    [_, expense] = await company.expenses()
    assert expense.number.startswith("G-2026-11-")
    [payment] = await company.payments(expense)
    assert (payment.amount, payment.paid_on) == (TOTAL, LATE.day)
    captured = await company.captured(invoice_id)
    assert (captured.state, captured.line, captured.by_hand) == ("done", ("BA-PEN", 2026, 11, 1), True)


async def test_a_payment_above_the_total_opens_the_expense_and_offers_the_tip(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G65, R-G66: a tap on 130.00, "Registrar": the expense is paid 130.00; GA-617, then GA-643 naming
    the 17.20 above the invoice."""
    company = _Company(db_pool, tmp_path)
    await company.vendor()
    invoice_id, _ = await _no_payment(company, [OVER, UNDER], [LATE])

    confirm = await company.chat.press(_line_row(invoice_id, OVER_AT))
    opened = await company.chat.press(_button(confirm, REGISTER))

    rules = _rules(opened)
    assert set(rules) == {"GA-617", "GA-664", "GA-643"}
    assert rules.index("GA-617") < rules.index("GA-643")
    assert "Si los S/ 17.20 de más son propina" in opened.texts_with("GA-643")[0]
    [_, expense] = await company.expenses()
    [payment] = await company.payments(expense)
    assert (payment.amount, payment.paid_on, expense.tip) == (OVER.amount, ISSUED, None)


async def test_a_payment_below_the_total_opens_the_expense_paid_in_part(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G65: a tap on 80.00, "Registrar": the expense is paid 80.00, its card says "pago parcial", and no
    tip is offered."""
    company = _Company(db_pool, tmp_path)
    await company.vendor()
    invoice_id, _ = await _no_payment(company, [OVER, UNDER], [LATE])

    confirm = await company.chat.press(_line_row(invoice_id, UNDER_AT))
    opened = await company.chat.press(_button(confirm, REGISTER))

    assert set(_rules(opened)) == {"GA-617", "GA-664"}
    [_, expense] = await company.expenses()
    [payment] = await company.payments(expense)
    assert payment.amount == UNDER.amount
    card = await company.chat.press(f"gas_card_{expense.id}")
    assert "Pagos: S/ 80.00 · 29/10/2026 (pago parcial)" in card[-1].text


async def test_volver_on_the_confirmation_shows_the_list_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-G65: "Volver" on GA-642 is the list's first page, GA-640."""
    company = _Company(db_pool, tmp_path)
    invoice_id, _ = await _no_payment(company, [OVER, UNDER], [LATE])
    confirm = await company.chat.press(_line_row(invoice_id, OVER_AT))

    listed = await company.chat.press(_button(confirm, BACK))

    assert _rules(listed) == ["GA-640"]
    assert _titles(listed) == ["18/11 S/ 112.80", "29/10 S/ 130.00", "29/10 S/ 80.00"]


async def test_ten_open_lines_are_listed_eight_to_a_page(db_pool: Pool, tmp_path: Path) -> None:
    """R-G65: eight rows and "Más"; the second page has two and "Volver", which shows the first page; a
    page past the end is the first page too."""
    company = _Company(db_pool, tmp_path)
    amounts = [Decimal(10 * n) for n in range(1, 11)]
    invoice_id, told = await _no_payment(
        company, [Line(ISSUED, "COMPRA POS", "out", amount) for amount in amounts]
    )
    nearest_first = [f"29/10 S/ {amount:.2f}" for amount in reversed(amounts)]

    first = await company.chat.press(_button(told, CHOOSE))
    second = await company.chat.press(_button(first, MORE))
    back = await company.chat.press(_button(second, BACK))
    past = await company.chat.press(f"gas_capmore_{invoice_id}_50")

    assert _titles(first) == [*nearest_first[:8], MORE]
    assert _titles(second) == [*nearest_first[8:], BACK]
    assert _titles(back) == _titles(past) == _titles(first)
    assert {*_rules(first), *_rules(second), *_rules(back), *_rules(past)} == {"GA-640"}


async def test_elegir_el_pago_with_no_open_line_says_so(db_pool: Pool, tmp_path: Path) -> None:
    """R-G65: no line of money out near the receipt's date: GA-641 with the two dates, and no button for a
    receipt of unknown currency."""
    company = _Company(db_pool, tmp_path)
    invoice_id, told = await _no_payment(company)

    none = await company.chat.press(_button(told, CHOOSE))

    assert _rules(none) == ["GA-641"]
    assert none[-1].text.endswith(f"En los estados de cuenta que tengo no hay pagos sin registrar {REACH}.")
    assert _titles(none) == []
    assert (await company.captured(invoice_id)).told == "GA-615"


async def test_a_line_that_may_not_be_named_is_not_listed_and_its_buttons_are_old(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G65, R-G60: a line the receipt refused, one another receipt holds, one 40 days away and one of 0.00
    are not listed; a row or a "Registrar" that names one answers with the home. A line whose unknown-line
    question is open is listed (E-D877)."""
    company = _Company(db_pool, tmp_path)
    await company.statement(9, Line(ISSUED - timedelta(days=40), "COMPRA POS", "out", Decimal("133.00")))
    lines = [
        Line(ISSUED, "COMPRA POS", "out", Decimal(amount)) for amount in ("130", "131", "132", "90", "0")
    ]
    invoice_id, told = await _no_payment(company, lines)
    other = await company.receipt("2831")
    await company.task("capture")
    await company.change(other, state="asked", line=("BA-PEN", 2026, 10, 2), person=OWNER)
    before = await company.change(invoice_id, refused=("BA-PEN:2026-10:1",))
    async with db_pool.connection() as conn:
        await bank_api.mark_asked(conn, ("BA-PEN", 2026, 10, 3))
    not_listed = [f"BA-PEN:2026-10:{nn}" for nn in (1, 2, 5)] + ["BA-PEN:2026-09:1"]

    listed = await company.chat.press(_button(told, CHOOSE))
    taps = [
        await company.chat.press(f"gas_{screen}_{invoice_id}_{key}")
        for key in not_listed
        for screen in ("capline", "caphand")
    ]

    assert _titles(listed) == ["29/10 S/ 132.00", "29/10 S/ 90.00"]
    assert [_rules(tap) for tap in taps] == [HOME] * 8
    assert await company.captured(invoice_id) == before
    assert await company.expenses() == []


@pytest.mark.parametrize("tapped", [CHOOSE, REGISTER])
async def test_a_book_row_typed_since_is_named_before_a_payment_is_picked(
    db_pool: Pool, tmp_path: Path, tapped: str
) -> None:
    """R-G65, R-G61: a row of the receipt's total typed in the book after GA-615: "Elegir el pago", and
    "Registrar" on a GA-642 shown before it, answer GA-627 with the cash buttons; nothing is opened."""
    company = _Company(db_pool, tmp_path)
    invoice_id, told = await _no_payment(company, [OVER])
    confirm = await company.chat.press(_line_row(invoice_id, OVER_AT))
    await company.hand_row()

    in_book = await company.chat.press(_button(told if tapped == CHOOSE else confirm, tapped))

    assert _rules(in_book) == ["GA-627"]
    assert _titles(in_book) == [BANK_SOLES, SOLES, DOLLARS, DROP]
    row = await company.captured(invoice_id)
    assert (row.state, row.line, row.told) == ("waiting", None, "GA-627")
    assert await company.expenses() == []


async def test_a_dollar_line_picked_for_a_receipt_of_unknown_currency_opens_it_in_dollars(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G65: GA-642 names "USD" and the dollar account; "Registrar" is the word for the currency too:
    the expense is paid USD 100.00."""
    company = _Company(db_pool, tmp_path)
    company.chat.erp_modules = {**company.chat.erp_modules, "bank": {"accounts": [ACCOUNT, DOLLAR_ACCOUNT]}}
    await company.vendor()
    await company.statement(10, Line(ISSUED, "COMPRA POS", "out", Decimal("100.00")), code="BA-USD")
    await company.statement(11, code="BA-USD")
    invoice_id, told = await _no_payment(company)

    listed = await company.chat.press(_button(told, CHOOSE))
    confirm = await company.chat.press(listed[-1].buttons[0].id)
    opened = await company.chat.press(_button(confirm, REGISTER))

    assert _titles(listed) == ["29/10 USD 100.00"]
    assert "El pago que elegiste es de USD 100.00, del 29/10/2026, en Banco A · USD." in confirm[-1].text
    assert set(_rules(opened)) == {"GA-617", "GA-664"}
    [_, expense] = await company.expenses()
    [payment] = await company.payments(expense)
    assert (payment.account_code, payment.amount, payment.currency) == ("BA-USD", Decimal("100.00"), "USD")
    assert (await company.captured(invoice_id)).state == "done"


@pytest.mark.parametrize(
    "changes",
    [
        {"told": "GA-623"},
        {"told": "GA-627"},
        {"state": "asked", "line": ("BA-PEN", 2026, 10, 1), "person": OWNER},
    ],
    ids=["told-GA-623", "told-GA-627", "asked"],
)
async def test_elegir_el_pago_is_of_the_no_payment_text_only(
    db_pool: Pool, tmp_path: Path, changes: dict[str, Any]
) -> None:
    """R-G65: told GA-623 or GA-627, or no longer waiting: "Elegir el pago", a row under it and
    "Registrar" answer with the home."""
    company = _Company(db_pool, tmp_path)
    invoice_id, _ = await _no_payment(company, [OVER])
    changed = await company.change(invoice_id, **changes)

    taps = [
        await company.chat.press(f"gas_capmore_{invoice_id}_0"),
        await company.chat.press(_line_row(invoice_id, OVER_AT)),
        await company.chat.press(f"gas_caphand_{invoice_id}_{OVER_AT}"),
    ]

    assert [_rules(tap) for tap in taps] == [HOME] * 3
    assert await company.captured(invoice_id) == changed


async def test_another_holder_of_gastos_does_not_pick_the_payment(db_pool: Pool, tmp_path: Path) -> None:
    """R-G65: neither the sender nor an admin: "Elegir el pago" and "Registrar" answer with the home."""
    company = _Company(db_pool, tmp_path, sender=DB_CHATTER)
    invoice_id, _ = await _no_payment(company, [OVER])
    before = await company.captured(invoice_id)

    taps = [
        await company.chat.press(f"gas_capmore_{invoice_id}_0"),
        await company.chat.press(f"gas_caphand_{invoice_id}_{OVER_AT}"),
    ]

    assert [_rules(tap) for tap in taps] == [HOME, HOME]
    assert await company.captured(invoice_id) == before


async def test_the_sender_who_is_not_an_admin_does_not_pick_the_payment(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G65: the bank's open lines are an admin's to see. The receipt's sender, holding only ``gastos``,
    gets the home from "Elegir el pago", from a row under it and from "Registrar", though GA-615 was told."""
    company = _Company(db_pool, tmp_path, sender=DB_CHATTER)
    invoice_id, _ = await _no_payment(company, [OVER])
    before = await company.change(invoice_id, sender=await company.chat.ready())

    taps = [
        await company.chat.press(f"gas_capmore_{invoice_id}_0"),
        await company.chat.press(_line_row(invoice_id, OVER_AT)),
        await company.chat.press(f"gas_caphand_{invoice_id}_{OVER_AT}"),
    ]

    assert [_rules(tap) for tap in taps] == [HOME] * 3
    assert await company.captured(invoice_id) == before


async def test_the_sender_who_is_not_an_admin_still_says_it_was_cash(db_pool: Pool, tmp_path: Path) -> None:
    """R-G62, R-G65: told GA-647, the text with no "Elegir el pago", the sender's cash button goes on to
    the category."""
    company = _Company(db_pool, tmp_path, sender=DB_CHATTER)
    invoice_id, _ = await _no_payment(company, [OVER])
    await company.change(invoice_id, sender=await company.chat.ready(), told=None)

    told = await company.task("capture")
    category = await company.chat.press(_button(told, SOLES))

    assert (_rules(told), _titles(told)) == (["GA-647"], [BANK_SOLES, SOLES, DOLLARS, DROP])
    assert _rules(category) == ["GA-661"]


@pytest.mark.parametrize(
    "button",
    [
        "gas_capmore_{id}_",
        "gas_capmore_{id}_12345",
        "gas_capmore_999999999999_0",
        "gas_caphand_{id}_no-line",
        "gas_caphand_999999999999_BA-PEN:2026-10:1",
    ],
)
async def test_a_button_that_names_no_receipt_or_no_page_is_an_old_one(
    db_pool: Pool, tmp_path: Path, button: str
) -> None:
    """R-G65: a button's id comes from the channel: one that is not the list's answers with the home."""
    company = _Company(db_pool, tmp_path)
    invoice_id, _ = await _no_payment(company, [OVER])

    replies = await company.chat.press(button.format(id=invoice_id))

    assert _rules(replies) == HOME


async def test_a_line_linked_before_registrar_makes_it_an_old_button(db_pool: Pool, tmp_path: Path) -> None:
    """R-G65: the picked line got a book row between GA-642 and "Registrar": the home, and nothing opens."""
    company = _Company(db_pool, tmp_path)
    invoice_id, _ = await _no_payment(company, [OVER])
    confirm = await company.chat.press(_line_row(invoice_id, OVER_AT))
    before = await company.captured(invoice_id)
    await _link(company, ("BA-PEN", 2026, 10, 1), OVER.amount)

    replies = await company.chat.press(_button(confirm, REGISTER))

    assert _rules(replies) == HOME
    assert await company.captured(invoice_id) == before
    assert await company.expenses() == []


async def test_a_line_linked_while_the_category_is_asked_is_lost(db_pool: Pool, tmp_path: Path) -> None:
    """R-G65: the line picked by hand got a book row after "Registrar": the category answers GA-625, and
    the receipt waits, told GA-625."""
    company = _Company(db_pool, tmp_path)
    invoice_id, _ = await _no_payment(company, [OVER])
    confirm = await company.chat.press(_line_row(invoice_id, OVER_AT))
    category = await company.chat.press(_button(confirm, REGISTER))
    await _link(company, ("BA-PEN", 2026, 10, 1), OVER.amount)

    lost = await company.chat.press(_first_category(category))

    assert (_rules(category), _rules(lost)) == (["GA-661"], ["GA-625"])
    row = await company.captured(invoice_id)
    assert (row.state, row.line, row.told) == ("waiting", None, "GA-625")
    assert await company.expenses() == []


async def test_a_list_said_since_ends_a_payment_picked_by_hand(db_pool: Pool, tmp_path: Path) -> None:
    """R-G65: 130.00 was named by hand and the category asked; then two lines of the total arrive and the
    task lists them (GA-636). The category answers with the home, and the receipt waits on its list."""
    company = _Company(db_pool, tmp_path)
    invoice_id, _ = await _no_payment(company, [OVER])
    confirm = await company.chat.press(_line_row(invoice_id, OVER_AT))
    category = await company.chat.press(_button(confirm, REGISTER))
    await _new_line(company, 2)
    await _new_line(company, 3)
    listed = await company.task("capture")

    ended = await company.chat.press(_first_category(category))

    assert (_rules(category), _rules(listed), _rules(ended)) == (["GA-661"], ["GA-636"], HOME)
    row = await company.captured(invoice_id)
    assert (row.state, row.line, row.told) == ("waiting", None, "GA-636")
    assert await company.expenses() == []


async def test_a_book_row_named_since_ends_a_payment_picked_by_hand(db_pool: Pool, tmp_path: Path) -> None:
    """R-G65, R-G61: 130.00 was named by hand and the category asked; then the payment is typed in the
    book and the old cash button answers GA-627. The category answers with the home: nothing opens."""
    company = _Company(db_pool, tmp_path)
    invoice_id, told = await _no_payment(company, [OVER])
    confirm = await company.chat.press(_line_row(invoice_id, OVER_AT))
    category = await company.chat.press(_button(confirm, REGISTER))
    await company.hand_row()
    in_book = await company.chat.press(_button(told, SOLES))

    ended = await company.chat.press(_first_category(category))

    assert (_rules(in_book), _rules(ended)) == (["GA-627"], HOME)
    row = await company.captured(invoice_id)
    assert (row.state, row.line, row.told) == ("waiting", None, "GA-627")
    assert await company.expenses() == []


async def test_a_book_row_named_since_ends_a_row_of_the_exact_total(db_pool: Pool, tmp_path: Path) -> None:
    """R-G65, R-G61: a line of the total was picked under GA-615 and the category asked; then 115.80 is
    typed in the book and "Elegir el pago" answers GA-627. The category answers with the home."""
    company = _Company(db_pool, tmp_path)
    invoice_id, told = await _waiting(company)
    await _new_line(company, 1)
    category = await company.chat.press(_line_row(invoice_id, FIRST))
    company.sheet.seed(*BOOK, HAND_ROW, ["BA S/", "29/10/2026", "Almuerzo", None, PAID, None, None])
    await company.task("sync")
    in_book = await company.chat.press(_button(told, CHOOSE))

    ended = await company.chat.press(_first_category(category))

    assert (_rules(category), _rules(in_book), _rules(ended)) == (["GA-661"], ["GA-627"], HOME)
    assert await company.expenses() == []


async def test_a_list_said_since_ends_a_row_of_the_exact_total(db_pool: Pool, tmp_path: Path) -> None:
    """R-G65, R-G64: a line of the total was picked under GA-615 and the category asked; then a second
    line of the total arrives and the task lists both (GA-636). The category answers with the home, and
    the receipt waits on its list."""
    company = _Company(db_pool, tmp_path)
    invoice_id, _ = await _waiting(company)
    await _new_line(company, 1)
    category = await company.chat.press(_line_row(invoice_id, FIRST))
    await _new_line(company, 2)
    listed = await company.task("capture")

    ended = await company.chat.press(_first_category(category))

    assert (_rules(category), _rules(listed), _rules(ended)) == (["GA-661"], ["GA-636"], HOME)
    row = await company.captured(invoice_id)
    assert (row.state, row.line, row.told) == ("waiting", None, "GA-636")
    assert await company.expenses() == []


# --- The worked examples, end to end ---


def _filed_pdf(company: _Company, expense: Expense, month: str = MONTH) -> dict[str, bytes]:
    """Return the files in the expense's folder of ``month``."""
    return company.folders.files_in(company.folders.mkdir(f"{month}/{expense.folder_name}"))


async def _overpaid(company: _Company) -> tuple[str, ...]:
    """Return the expenses October's check names as paid above their invoice."""
    erp = ErpConfig(enabled=("expenses",), modules={"expenses": SETTINGS})
    async with company.pool.connection() as conn:
        found = await month_check.run(conn, erp, "root", company.folders.children, 2026, 10)
    return found.overpaid


def _with_bank(company: _Company) -> _Company:
    """Turn the bank module on for ``company``, as it is on the host.

    The sync then matches the statements and asks what their unknown lines are (R-G45).
    """
    unlocker = HelperUnlocker(read_password=lambda _name: "synthetic", slot=HEAVY)
    company.deps = replace(company.deps, pdf_unlocker=unlocker)
    company.chat = company.chat_of(OWNER)
    company.chat.add_module("bank", AVAILABLE["bank"])
    company.chat.erp_modules["bank"] = {"statements_folder_id": "root", "accounts": [BANK_ACCOUNT]}
    return company


async def test_two_equal_payments_on_one_day_from_the_list_to_the_expense(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G64, R-G45: two lines of the total on the receipt's date: GA-636 with two rows, and a sync
    meanwhile asks about neither line. One tap: the expense of October with its PDF, that line linked,
    GA-617; the next sync asks what the other line is."""
    company = _with_bank(_Company(db_pool, tmp_path))
    await company.vendor()
    invoice_id, told = await _listed(company)
    meanwhile = await company.task("sync")

    opened = await company.chat.press(_row(told, 1))
    after = await company.task("sync")

    assert _rules(told) == ["GA-636"]
    assert _titles(told) == ["29/10 S/ 112.80", "29/10 S/ 112.80 2", NONE, DROP]
    assert meanwhile == []
    assert set(_rules(opened)) == {"GA-617", "GA-664"}
    [_, expense] = await company.expenses()
    assert expense.number.startswith("G-2026-10-")
    assert (expense.invoice_state, expense.invoice_doc) == ("filed", DOC)
    assert _filed_pdf(company, expense) == {f"Factura_{DOC}.pdf": PDF}
    [row] = await company.book_rows()
    assert (row.row_date, row.out_pen, row.state) == (ISSUED, TOTAL, "present")
    assert await company.rows(LINKS) == [(1, row.id), (2, None)]
    assert (await company.captured(invoice_id)).state == "done"
    assert [(message.rule_id, message.profile_id) for message in after] == [(UNKNOWN_LINE, OWNER)]
    assert 'salida S/ 112.80\n"COMPRA POS RESTAURANTE"\n¿Qué es?' in after[0].text
    assert await company.rows("SELECT nn FROM bank_lines WHERE asked_at IS NOT NULL") == [(2,)]


async def test_two_receipts_and_two_equal_payments_take_one_line_each(db_pool: Pool, tmp_path: Path) -> None:
    """R-G64: two facturas of the same total and day, two lines: both are told GA-636. A tap on the first
    row for the first opens it; the next run asks GA-612 about the second and the line left, so its
    list's first row is an old button; "Registrar" opens it, and each line has its own book row."""
    company = _Company(db_pool, tmp_path)
    await company.vendor()
    await company.statement(10, _line(), _line())
    await company.statement(11)
    await company.task("capture")
    first, second = await company.receipt("2830"), await company.receipt("2831")
    told = await company.task("capture")
    lists = {invoice_id: [message] for invoice_id, message in zip((first, second), told, strict=True)}

    opened = await company.chat.press(_row(lists[first], 1))
    asked = await company.task("capture")
    old = await company.chat.press(_row(lists[second], 1))
    registered = await company.chat.press(_button(asked, REGISTER))

    assert _rules(told) == ["GA-636", "GA-636"]
    assert [[button.id for button in message.buttons[:2]] for message in told] == [
        [_line_row(invoice_id, FIRST), _line_row(invoice_id, SECOND)] for invoice_id in (first, second)
    ]
    assert set(_rules(opened)) == {"GA-617", "GA-664"}
    assert (_rules(asked), asked[0].profile_id) == (["GA-612"], OWNER)
    assert "la factura FF02-2831" in asked[0].text
    assert BANK_PAID in asked[0].text
    assert _rules(old) == HOME
    assert set(_rules(registered)) == {"GA-617", "GA-664"}
    [_, one, other] = await company.expenses()
    assert (one.invoice_doc, other.invoice_doc) == (DOC, "FF02-2831")
    [one_row, other_row] = await company.book_rows()
    assert await company.rows(LINKS) == [(1, one_row.id), (2, other_row.id)]
    captured = [await company.captured(invoice_id) for invoice_id in (first, second)]
    assert [(row.state, row.line) for row in captured] == [
        ("done", ("BA-PEN", 2026, 10, 1)),
        ("done", SECOND_KEY),
    ]


async def test_a_payment_of_another_day_from_the_no_payment_text_to_the_expense(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G65: GA-615, "Elegir el pago", the line of the total 20 days later, "Registrar": the expense of
    November with its PDF and its row on the sheet, that line linked, and GA-617."""
    company = _Company(db_pool, tmp_path)
    await company.vendor()
    invoice_id, told = await _no_payment(company, november=[LATE])

    listed = await company.chat.press(_button(told, CHOOSE))
    confirm = await company.chat.press(_button(listed, "18/11 S/ 112.80"))
    opened = await company.chat.press(_button(confirm, REGISTER))

    assert (_rules(told), _rules(listed), _rules(confirm)) == (["GA-615"], ["GA-640"], ["GA-642"])
    assert set(_rules(opened)) == {"GA-617", "GA-664"}
    [_, expense] = await company.expenses()
    assert expense.number == "G-2026-11-01"
    assert _filed_pdf(company, expense, "root/2026/11/Compras - Pagos") == {f"Factura_{DOC}.pdf": PDF}
    [row] = await company.book_rows()
    concept = f"({expense.folder_name}) -- {DOC}"
    assert (row.row_date, row.out_pen, row.concept, row.state) == (LATE.day, TOTAL, concept, "present")
    assert row.sheet_row is not None
    assert company.sheet.grid[BOOK][row.sheet_row][:3] == ["BA S/", "18/11/2026", concept]
    assert await company.rows(LINKS) == [(1, row.id)]
    assert (await company.captured(invoice_id)).state == "done"


async def test_a_bigger_tip_is_written_with_es_propina(db_pool: Pool, tmp_path: Path) -> None:
    """R-G65, R-G66, R-G59: GA-615, "Elegir el pago", a line 20% above the total, "Registrar", then "Es
    propina": GA-645 names S/ 22.56, the row ends with the tip in the book and on the sheet, and October's
    check no longer names the expense as paid over."""
    company = _Company(db_pool, tmp_path)
    await company.vendor()
    _, told = await _no_payment(company, [GENEROUS])
    listed = await company.chat.press(_button(told, CHOOSE))
    confirm = await company.chat.press(_button(listed, "29/10 S/ 135.36"))
    opened = await company.chat.press(_button(confirm, REGISTER))
    [_, expense] = await company.expenses()
    before = (expense.tip, await _overpaid(company))

    done = await company.chat.press(_button(opened, "Es propina"))

    assert _rules(told) == ["GA-615"]
    assert [rule for rule in _rules(opened) if rule in ("GA-617", "GA-643")] == ["GA-617", "GA-643"]
    assert before == (None, (expense.number,))
    assert done.texts_with("GA-645") == [
        f"Gastos\nListo: el gasto {expense.number} queda con S/ 22.56 de propina."
    ]
    assert (await company.expense(expense.id)).tip == BIG_TIP
    [row] = await company.book_rows()
    concept = f"({expense.folder_name}) -- {DOC} [+22.56 DE PROPINA]"
    assert (row.out_pen, row.concept, row.state) == (GENEROUS.amount, concept, "present")
    assert row.sheet_row is not None
    assert company.sheet.grid[BOOK][row.sheet_row][:3] == ["BA S/", "29/10/2026", concept]
    assert await _overpaid(company) == ()
