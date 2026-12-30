"""R-G67: a captured receipt's payment picked from an account of another currency.

The factura FF02-2830, of USD 100.00 of 29/10/2026, told GA-615, in a company that pays from a soles
account and a dollar one: "Elegir el pago" ends with "Pagos en otra moneda", which lists the open lines
of the soles account (GA-649, or GA-650 with none). A tap on a row is confirmed with the rate the two
amounts imply (GA-651), and "Registrar" opens the expense, paid in soles (GA-652). The company, its chat
and its tasks are ``test_expenses_capture_flow``'s.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta
from decimal import Decimal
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
    ACCOUNT,
    ATTACH,
    BOOK,
    DOC,
    HAND_ROW,
    HOME,
    ISSUED,
    MONTH,
    PDF,
    _button,
    _clean,
    _Company,
    _first_category,
    _rules,
)
from integration.test_expenses_capture_pick_flow import (
    BACK,
    CHOOSE,
    DOLLAR_ACCOUNT,
    MORE,
    REACH,
    REGISTER,
    _filed_pdf,
    _link,
    _overpaid,
    _titles,
)
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel.store import db_now, grant, revoke
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.bank.lines import Line
from invoicebot.modules.expenses.records import Expense, Payment

pytestmark = pytest.mark.asyncio(loop_scope="session")

OTHER_CURRENCY = "Pagos en otra moneda"
CASH = "Fue en efectivo"
BANK = "Pagada por el banco"
#: The last button of every text about a receipt with no expense yet (R-G68).
DROP = "No es un gasto"
USD_TOTAL = Decimal("100.00")
#: What the row of a soles line of the receipt's day says under its title.
SOLES_ROW = "29/10/2026 · Banco A · PEN: COMPRA POS"
#: The payment in the other currency: S/ 375.00 the day after the receipt, 3.750 soles for each dollar.
PAID_ON = date(2026, 10, 30)
SOLES_PAID = Decimal("375.00")
#: October's first line of each account, as a row names it and as a receipt holds it.
SOLES_AT, DOLLARS_AT = "BA-PEN:2026-10:1", "BA-USD:2026-10:1"
SOLES_KEY = ("BA-PEN", 2026, 10, 1)
#: The bank lines that have a book row.
LINKED = "SELECT account_code, nn FROM bank_lines WHERE book_row_id IS NOT NULL"


def _out(amount: str, day: date = ISSUED) -> Line:
    """A purchase of ``amount`` on ``day``, the receipt's date unless said."""
    return Line(day, "COMPRA POS", "out", Decimal(amount))


async def _statements(
    company: _Company,
    soles: Sequence[Line] = (),
    dollars: Sequence[Line] = (),
    accounts: Sequence[dict[str, str]] = (ACCOUNT, DOLLAR_ACCOUNT),
) -> None:
    """Give the company those accounts; file October's statement of the soles and of the dollar one with
    those lines, and November's with none."""
    company.chat.erp_modules = {**company.chat.erp_modules, "bank": {"accounts": list(accounts)}}
    for code, lines in (("BA-PEN", soles), ("BA-USD", dollars)):
        await company.statement(10, *lines, code=code)
        await company.statement(11, code=code)


async def _arrives(
    company: _Company, total: Decimal = USD_TOTAL, currency: str | None = "USD", *, boleta: bool = False
) -> tuple[int, list[OutboundMessage]]:
    """Take the receipt numbered 2830 as one of ``total`` in ``currency``.

    The PDF is a scan, so the total and the currency are set on the row as a read PDF would have, and
    the task then says its text again. Return the receipt's id and that text.
    """
    await company.task("capture")
    invoice_id = await company.receipt("2830", boleta=boleta)
    await company.task("capture")
    await company.change(invoice_id, currency=currency, total=total, told=None)
    return invoice_id, await company.task("capture")


async def _receipt(
    company: _Company,
    soles: Sequence[Line] = (),
    dollars: Sequence[Line] = (),
    *,
    currency: str | None = "USD",
    total: Decimal = USD_TOTAL,
    accounts: Sequence[dict[str, str]] = (ACCOUNT, DOLLAR_ACCOUNT),
) -> tuple[int, list[OutboundMessage]]:
    """Take FF02-2830 as a receipt of ``total`` in ``currency``, with those lines of October in both accounts.

    None of the lines fits it. Return its id and the task's GA-615.
    """
    await _statements(company, soles, dollars, accounts)
    return await _arrives(company, total, currency)


def _other(invoice_id: int, start: int = 0) -> str:
    """Return the button "Pagos en otra moneda" of that receipt, or of the page that begins at ``start``."""
    return f"gas_capother_{invoice_id}_{start}"


async def _soles_line(
    company: _Company,
    nn: int,
    description: str = "COMPRA POS",
    direction: str = "out",
    amount: Decimal | None = None,
) -> None:
    """Add an open line on the receipt's date to October's soles statement: of ``amount``, or of S/ 10.00
    times ``nn``."""
    async with company.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO bank_lines (account_code, year, month, nn, day, description, direction, amount) "
            "VALUES ('BA-PEN', 2026, 10, %s, %s, %s, %s, %s)",
            (nn, ISSUED, description, direction, Decimal(10 * nn) if amount is None else amount),
        )


def _pick(invoice_id: int, screen: str = "capxline", key: str = SOLES_AT) -> str:
    """Return the button that names the line ``key`` for that receipt: a row of the list ("capxline") or
    the "Registrar" of its confirmation ("capcross")."""
    return f"gas_{screen}_{invoice_id}_{key}"


async def _dollar_line(company: _Company, nn: int) -> None:
    """Add an open line of USD 100.00 on the receipt's date to October's dollar statement."""
    async with company.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO bank_lines (account_code, year, month, nn, day, description, direction, amount) "
            "VALUES ('BA-USD', 2026, 10, %s, %s, 'COMPRA POS', 'out', %s)",
            (nn, ISSUED, USD_TOTAL),
        )


async def _opened(company: _Company) -> tuple[Expense, Payment]:
    """Return the last expense opened and its one payment."""
    expense = (await company.expenses())[-1]
    [payment] = await company.payments(expense)
    return expense, payment


# --- The door: a row of "Elegir el pago" ---


async def test_elegir_el_pago_ends_with_pagos_en_otra_moneda(db_pool: Pool, tmp_path: Path) -> None:
    """R-G67: a dollar receipt and a soles account: GA-640 shows the dollar line, then the row."""
    company = _Company(db_pool, tmp_path)
    invoice_id, told = await _receipt(company, dollars=[_out("50.00")])

    listed = await company.chat.press(_button(told, CHOOSE))

    assert (_rules(told), _rules(listed)) == (["GA-615"], ["GA-640"])
    assert _titles(listed) == ["29/10 USD 50.00", OTHER_CURRENCY]
    assert listed[-1].buttons[-1].id == _other(invoice_id)


async def test_elegir_el_pago_with_no_open_line_still_leads_to_the_other_currency(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G67: no open line in the dollar account: GA-641 carries the row."""
    company = _Company(db_pool, tmp_path)
    invoice_id, told = await _receipt(company)

    none = await company.chat.press(_button(told, CHOOSE))

    assert _rules(none) == ["GA-641"]
    assert [(button.id, button.title) for button in none[-1].buttons] == [
        (_other(invoice_id), OTHER_CURRENCY)
    ]


@pytest.mark.parametrize(
    "setting",
    [{"currency": None}, {"accounts": [DOLLAR_ACCOUNT]}],
    ids=["unknown-currency", "no-soles-account"],
)
async def test_without_an_account_of_another_currency_there_is_no_such_row(
    db_pool: Pool, tmp_path: Path, setting: dict[str, Any]
) -> None:
    """R-G67: a receipt of unknown currency already looks at every account, and a company with only a
    dollar account has no other: "Elegir el pago" has no such row, and its button is an old one."""
    company = _Company(db_pool, tmp_path)
    invoice_id, told = await _receipt(company, **setting)

    none = await company.chat.press(_button(told, CHOOSE))
    tap = await company.chat.press(_other(invoice_id))

    assert (_rules(none), _titles(none)) == (["GA-641"], [])
    assert _rules(tap) == HOME


async def test_the_second_page_of_elegir_el_pago_does_not_carry_the_row(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G67: ten dollar lines: the first page is eight rows, "Más" and the row; the second has no room."""
    company = _Company(db_pool, tmp_path)
    amounts = [*(f"{10 * n}.00" for n in range(1, 10)), "200.00"]
    _, told = await _receipt(company, dollars=[_out(amount) for amount in amounts])

    first = await company.chat.press(_button(told, CHOOSE))
    second = await company.chat.press(_button(first, MORE))

    assert (len(_titles(first)), _titles(first)[-2:]) == (10, [MORE, OTHER_CURRENCY])
    assert (len(_titles(second)), _titles(second)[-1]) == (3, BACK)
    assert OTHER_CURRENCY not in _titles(second)


# --- The list ---


async def test_pagos_en_otra_moneda_lists_the_soles_lines_the_nearest_day_first(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G67: soles lines of the 31st, the 27th and the 29th: GA-649 lists 29, 27, 31 between the two
    dates, each with its amount in soles and the soles account; "Volver" shows "Elegir el pago"."""
    company = _Company(db_pool, tmp_path)
    soles = [_out("300.00", date(2026, 10, 31)), _out("375.00", date(2026, 10, 27)), _out("380.00")]
    invoice_id, _ = await _receipt(company, soles)

    listed = await company.chat.press(_other(invoice_id))
    back = await company.chat.press(_button(listed, BACK))

    assert _rules(listed) == ["GA-649"]
    *rows, volver = listed[-1].buttons
    assert [(row.title, row.description) for row in rows] == [
        ("29/10 S/ 380.00", SOLES_ROW),
        ("27/10 S/ 375.00", SOLES_ROW.replace("29/10", "27/10")),
        ("31/10 S/ 300.00", SOLES_ROW.replace("29/10", "31/10")),
    ]
    assert all(row.id.startswith(f"gas_capxline_{invoice_id}_BA-PEN:2026-10:") for row in rows)
    assert f"en otra moneda, {REACH}. Toca el que pagó la factura FF02-2830 (USD 100.00)." in listed[-1].text
    assert (volver.id, volver.title) == (f"gas_capmore_{invoice_id}_0", BACK)
    assert _rules(back) == ["GA-641"]
    assert (await company.captured(invoice_id)).told == "GA-615"


async def test_ten_soles_lines_are_listed_eight_to_a_page(db_pool: Pool, tmp_path: Path) -> None:
    """R-G67: eight rows, "Más" and "Volver"; the second page has two and "Volver", which shows the first
    page; a page past the end is the first page too."""
    company = _Company(db_pool, tmp_path)
    invoice_id, told = await _receipt(company, [_out(f"{10 * n}.00") for n in range(1, 11)])
    titles = [f"29/10 S/ {10 * n}.00" for n in range(1, 11)]

    chosen = await company.chat.press(_button(told, CHOOSE))
    first = await company.chat.press(_button(chosen, OTHER_CURRENCY))
    second = await company.chat.press(_button(first, MORE))
    back = await company.chat.press(_button(second, BACK))
    past = await company.chat.press(_other(invoice_id, 50))

    assert _titles(first) == [*titles[:8], MORE, BACK]
    assert _titles(second) == [*titles[8:], BACK]
    assert _titles(back) == _titles(past) == _titles(first)
    assert {*_rules(first), *_rules(second), *_rules(back), *_rules(past)} == {"GA-649"}
    assert (await company.captured(invoice_id)).told == "GA-615"


async def test_pagos_en_otra_moneda_with_no_soles_line_says_so(db_pool: Pool, tmp_path: Path) -> None:
    """R-G67: no open line in the soles account: GA-650 with the two dates, and "Volver"."""
    company = _Company(db_pool, tmp_path)
    invoice_id, _ = await _receipt(company)

    none = await company.chat.press(_other(invoice_id))

    assert _rules(none) == ["GA-650"]
    assert none[-1].text.endswith(
        f"En los estados de cuenta que tengo no hay pagos sin registrar en otra moneda {REACH}."
    )
    assert [(button.id, button.title) for button in none[-1].buttons] == [
        (f"gas_capmore_{invoice_id}_0", BACK)
    ]


async def test_a_soles_line_that_may_not_be_named_is_not_listed(db_pool: Pool, tmp_path: Path) -> None:
    """R-G67, R-G65: a line the receipt refused, one another receipt holds, one 40 days away, money
    in, an ITF and a line of 0.00 are not listed. One answered "después" is, and so is one whose
    unknown-line question is open (E-D877)."""
    company = _Company(db_pool, tmp_path)
    await company.statement(9, _out("70.00", ISSUED - timedelta(days=40)))
    invoice_id, _ = await _receipt(company)
    for nn in (1, 2, 3, 6):
        await _soles_line(company, nn)
    await _soles_line(company, 4, direction="in")
    await _soles_line(company, 5, "IMPUESTO ITF")
    await _soles_line(company, 7, amount=Decimal("0.00"))
    other = await company.receipt("2831")
    await company.task("capture")
    await company.change(other, state="asked", line=("BA-PEN", 2026, 10, 2), person=OWNER)
    await company.change(invoice_id, refused=("BA-PEN:2026-10:1",))
    async with db_pool.connection() as conn:
        await bank_api.mark_asked(conn, ("BA-PEN", 2026, 10, 3))
        assert await bank_api.answer_line(conn, ("BA-PEN", 2026, 10, 6), "later")

    listed = await company.chat.press(_other(invoice_id))

    assert _rules(listed) == ["GA-649"]
    assert _titles(listed) == ["29/10 S/ 30.00", "29/10 S/ 60.00", BACK]


# --- Who may use it, and when ---


@pytest.mark.parametrize(
    "changes",
    [
        {"told": "GA-623"},
        {"told": "GA-627"},
        {"state": "asked", "line": ("BA-USD", 2026, 10, 1), "person": OWNER},
    ],
    ids=["told-GA-623", "told-GA-627", "asked"],
)
async def test_pagos_en_otra_moneda_is_of_the_no_payment_text_only(
    db_pool: Pool, tmp_path: Path, changes: dict[str, Any]
) -> None:
    """R-G67: told GA-623 or GA-627, or no longer waiting: the row of "Elegir el pago", a row of its list
    and that row's "Registrar" answer with the home."""
    company = _Company(db_pool, tmp_path)
    invoice_id, _ = await _receipt(company, [_out("375.00")], [_out("50.00")])
    changed = await company.change(invoice_id, **changes)
    buttons = [_other(invoice_id), _pick(invoice_id), _pick(invoice_id, "capcross")]

    taps = [await company.chat.press(button) for button in buttons]

    assert [_rules(tap) for tap in taps] == [HOME] * 3
    assert await company.captured(invoice_id) == changed


async def test_the_sender_who_is_not_an_admin_does_not_see_the_other_currency(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G67: the bank's open lines are an admin's to see: the receipt's sender, holding only ``gastos``,
    gets the home from the list, from a row of it and from that row's "Registrar"."""
    company = _Company(db_pool, tmp_path, sender=DB_CHATTER)
    invoice_id, _ = await _receipt(company, [_out("375.00")])
    before = await company.change(invoice_id, sender=await company.chat.ready())
    buttons = [_other(invoice_id), _pick(invoice_id), _pick(invoice_id, "capcross")]

    taps = [await company.chat.press(button) for button in buttons]

    assert [_rules(tap) for tap in taps] == [HOME] * 3
    assert await company.captured(invoice_id) == before
    assert await company.expenses() == []


async def test_the_admin_right_lost_while_the_category_is_asked_ends_the_pick(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G67: the person picked a soles line as an admin and lost ``admin`` before answering the category:
    the home, and nothing opens."""
    company = _Company(db_pool, tmp_path, sender=DB_CHATTER)
    invoice_id, _ = await _receipt(company, [_out("375.00", PAID_ON)])
    profile_id = await company.chat.ready()
    await company.change(invoice_id, sender=profile_id)
    async with db_pool.connection() as conn:
        await grant(conn, profile_id, "admin", OWNER, await db_now(conn))
    category = await company.chat.press(_pick(invoice_id, "capcross"))
    async with db_pool.connection() as conn:
        assert await revoke(conn, profile_id, "admin")

    ended = await company.chat.press(_first_category(category))

    assert (_rules(category), _rules(ended)) == (["GA-661"], HOME)
    row = await company.captured(invoice_id)
    assert (row.state, row.line) == ("waiting", None)
    assert await company.expenses() == []


@pytest.mark.parametrize(
    "button", ["gas_capother_{id}_", "gas_capother_{id}_12345", "gas_capother_999999999999_0"]
)
async def test_a_button_that_names_no_receipt_or_no_page_is_an_old_one(
    db_pool: Pool, tmp_path: Path, button: str
) -> None:
    """R-G67: a button's id comes from the channel: one that is not the list's answers with the home."""
    company = _Company(db_pool, tmp_path)
    invoice_id, _ = await _receipt(company, [_out("375.00")])

    replies = await company.chat.press(button.format(id=invoice_id))

    assert _rules(replies) == HOME


async def test_a_book_row_typed_since_is_named_before_the_other_currency_is_listed(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G67, R-G61: a row of USD 100.00 typed in the book after GA-615: the row answers GA-627 with the
    cash button, and the receipt is told that."""
    company = _Company(db_pool, tmp_path)
    invoice_id, _ = await _receipt(company, [_out("375.00")])
    company.sheet.seed(*BOOK, HAND_ROW, ["BU", "29/10/2026", "Almuerzo", None, None, None, USD_TOTAL])
    await company.task("sync")

    in_book = await company.chat.press(_other(invoice_id))

    assert _rules(in_book) == ["GA-627"]
    assert _titles(in_book) == [BANK, CASH, DROP]
    row = await company.captured(invoice_id)
    assert (row.state, row.line, row.told) == ("waiting", None, "GA-627")


# --- The pick, its confirmation and "Registrar" ---


async def test_a_tap_on_a_soles_line_is_confirmed_with_its_rate(db_pool: Pool, tmp_path: Path) -> None:
    """R-G67: a tap on S/ 375.00 of 30/10: GA-651 names both amounts, the soles account and 3.750 soles
    for one dollar, with "Registrar" and "Volver", which shows GA-649 again. Nothing is saved."""
    company = _Company(db_pool, tmp_path)
    invoice_id, _ = await _receipt(company, [_out("375.00", PAID_ON)])
    listed = await company.chat.press(_other(invoice_id))

    confirm = await company.chat.press(listed[-1].buttons[0].id)
    waiting = await company.captured(invoice_id)
    back = await company.chat.press(_button(confirm, BACK))

    assert _rules(confirm) == ["GA-651"]
    assert confirm[-1].text.endswith(
        "La factura FF02-2830 es de USD 100.00, del 29/10/2026. El pago que elegiste es de S/ 375.00, del "
        "30/10/2026, en Banco A · PEN: otra moneda, a un cambio de 3.750 soles por dólar. "
        "¿La registro con ese pago?"
    )
    assert [(button.id, button.title) for button in confirm[-1].buttons] == [
        (_pick(invoice_id, "capcross"), REGISTER),
        (_other(invoice_id), BACK),
    ]
    assert (waiting.state, waiting.line, waiting.told) == ("waiting", None, "GA-615")
    assert (_rules(back), _titles(back)) == (["GA-649"], ["30/10 S/ 375.00", BACK])


async def test_registrar_opens_a_known_vendors_expense_paid_in_soles(db_pool: Pool, tmp_path: Path) -> None:
    """R-G67: "Registrar", the vendor known with its usual category: the expense opens in 2026/10 with a
    payment of S/ 375.00 linked to the line and the invoice of USD 100.00; GA-652 names both, and no tip
    is offered (GA-643)."""
    company = _Company(db_pool, tmp_path)
    await company.vendor()
    invoice_id, _ = await _receipt(company, [_out("375.00", PAID_ON)])
    confirm = await company.chat.press(_pick(invoice_id))

    opened = await company.chat.press(_button(confirm, REGISTER))

    assert set(_rules(opened)) == {"GA-652", "GA-664"}
    [told] = opened.texts_with("GA-652")
    assert ", de USD 100.00, en " in told
    assert "Pago: Banco A · PEN el 30/10/2026: S/ 375.00." in told
    expense, payment = await _opened(company)
    assert expense.number.startswith("G-2026-10-")
    assert (expense.invoice_state, expense.invoice_total, expense.invoice_currency) == (
        "filed",
        USD_TOTAL,
        "USD",
    )
    assert (payment.account_code, payment.amount, payment.currency) == ("BA-PEN", SOLES_PAID, "PEN")
    assert payment.paid_on == PAID_ON
    captured = await company.captured(invoice_id)
    assert (captured.state, captured.line, captured.by_hand, captured.currency) == (
        "done",
        SOLES_KEY,
        True,
        "USD",
    )
    assert await company.rows(LINKED) == [("BA-PEN", 1)]


async def test_a_second_tap_on_registrar_opens_nothing_more(db_pool: Pool, tmp_path: Path) -> None:
    """R-G67: "Registrar" tapped twice: the second tap answers with the home, and there is one expense
    with one payment and one linked line."""
    company = _Company(db_pool, tmp_path)
    await company.vendor()
    invoice_id, _ = await _receipt(company, [_out("375.00", PAID_ON)])
    confirm = await company.chat.press(_pick(invoice_id))
    await company.chat.press(_button(confirm, REGISTER))
    opened = await company.expenses()

    again = await company.chat.press(_button(confirm, REGISTER))

    assert _rules(again) == HOME
    assert await company.expenses() == opened
    _, payment = await _opened(company)
    assert (payment.amount, payment.currency) == (SOLES_PAID, "PEN")
    assert await company.rows(LINKED) == [("BA-PEN", 1)]
    assert await company.sent_to("GA-652") == [OWNER]


async def test_registrar_asks_a_new_vendors_category_and_name(db_pool: Pool, tmp_path: Path) -> None:
    """R-G67: "Registrar" with a new vendor: the category, then the short name, then the same expense."""
    company = _Company(db_pool, tmp_path)
    invoice_id, _ = await _receipt(company, [_out("375.00", PAID_ON)])
    confirm = await company.chat.press(_pick(invoice_id))

    category = await company.chat.press(_button(confirm, REGISTER))
    waiting = await company.captured(invoice_id)
    name = await company.chat.press(_first_category(category))
    opened = await company.chat.press(_button(name, "Usar ese nombre"))

    assert (_rules(category), _rules(name)) == (["GA-661"], ["GA-614"])
    assert (waiting.state, waiting.line) == ("waiting", None)
    assert set(_rules(opened)) == {"GA-652", "GA-664"}
    [expense] = await company.expenses()
    [payment] = await company.payments(expense)
    assert (expense.invoice_total, expense.invoice_currency) == (USD_TOTAL, "USD")
    assert (payment.account_code, payment.amount, payment.currency) == ("BA-PEN", SOLES_PAID, "PEN")
    captured = await company.captured(invoice_id)
    assert (captured.state, captured.line, captured.by_hand) == ("done", SOLES_KEY, True)


async def test_a_soles_receipt_is_paid_with_a_dollar_line(db_pool: Pool, tmp_path: Path) -> None:
    """R-G67: the reverse, a receipt of S/ 375.00 and a dollar line of 100.00: GA-651 with the same 3.750,
    then the expense with a payment of USD 100.00 and the invoice of S/ 375.00."""
    company = _Company(db_pool, tmp_path)
    await company.vendor()
    invoice_id, told = await _receipt(
        company, dollars=[_out("100.00", PAID_ON)], currency="PEN", total=SOLES_PAID
    )

    listed = await company.chat.press(_other(invoice_id))
    confirm = await company.chat.press(listed[-1].buttons[0].id)
    opened = await company.chat.press(_button(confirm, REGISTER))

    assert (_rules(told), _titles(listed)) == (["GA-615"], ["30/10 USD 100.00", BACK])
    assert confirm[-1].text.endswith(
        "La factura FF02-2830 es de S/ 375.00, del 29/10/2026. El pago que elegiste es de USD 100.00, del "
        "30/10/2026, en Banco A · USD: otra moneda, a un cambio de 3.750 soles por dólar. "
        "¿La registro con ese pago?"
    )
    assert set(_rules(opened)) == {"GA-652", "GA-664"}
    [text] = opened.texts_with("GA-652")
    assert ", de S/ 375.00, en " in text
    assert "Pago: Banco A · USD el 30/10/2026: USD 100.00." in text
    expense, payment = await _opened(company)
    assert (expense.invoice_total, expense.invoice_currency) == (SOLES_PAID, "PEN")
    assert (payment.account_code, payment.amount, payment.currency) == ("BA-USD", USD_TOTAL, "USD")
    assert (await company.captured(invoice_id)).currency == "PEN"


async def test_a_row_or_a_registrar_of_a_line_not_listed_is_an_old_button(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G67, R-G65: a line of the receipt's own currency, one 40 days away, one the receipt refused, one
    another receipt holds and one of 0.00 are not picked here: their row and their "Registrar" answer
    with the home. Nor is a soles line GA-642's to register ("caphand")."""
    company = _Company(db_pool, tmp_path)
    await company.statement(9, _out("70.00", ISSUED - timedelta(days=40)))
    soles = [_out("10.00"), _out("20.00"), _out("375.00", PAID_ON), _out("0.00")]
    invoice_id, _ = await _receipt(company, soles, [_out("50.00")])
    other = await company.receipt("2831")
    await company.task("capture")
    await company.change(other, state="asked", line=("BA-PEN", 2026, 10, 2), person=OWNER)
    before = await company.change(invoice_id, refused=(SOLES_AT,))
    not_listed = [DOLLARS_AT, "BA-PEN:2026-09:1", SOLES_AT, "BA-PEN:2026-10:2", "BA-PEN:2026-10:4"]
    paid_at = "BA-PEN:2026-10:3"

    taps = [
        await company.chat.press(_pick(invoice_id, screen, key))
        for key in not_listed
        for screen in ("capxline", "capcross")
    ]
    by_hand = await company.chat.press(_pick(invoice_id, "caphand", paid_at))
    confirm = await company.chat.press(_pick(invoice_id, key=paid_at))

    assert [_rules(tap) for tap in taps] == [HOME] * 10
    assert _rules(by_hand) == HOME
    assert _rules(confirm) == ["GA-651"]
    assert await company.captured(invoice_id) == before
    assert await company.expenses() == []


async def test_a_line_linked_before_registrar_makes_it_an_old_button(db_pool: Pool, tmp_path: Path) -> None:
    """R-G67: the picked line got a book row between GA-651 and "Registrar": the home, and nothing opens."""
    company = _Company(db_pool, tmp_path)
    invoice_id, _ = await _receipt(company, [_out("375.00", PAID_ON)])
    confirm = await company.chat.press(_pick(invoice_id))
    before = await company.captured(invoice_id)
    await _link(company, SOLES_KEY, SOLES_PAID)

    replies = await company.chat.press(_button(confirm, REGISTER))

    assert (_rules(confirm), _rules(replies)) == (["GA-651"], HOME)
    assert await company.captured(invoice_id) == before
    assert await company.expenses() == []


async def test_a_line_linked_while_the_category_is_asked_is_lost(db_pool: Pool, tmp_path: Path) -> None:
    """R-G67: the picked line got a book row after "Registrar": the category answers GA-625, and the
    receipt waits, told GA-625."""
    company = _Company(db_pool, tmp_path)
    invoice_id, _ = await _receipt(company, [_out("375.00", PAID_ON)])
    category = await company.chat.press(_pick(invoice_id, "capcross"))
    await _link(company, SOLES_KEY, SOLES_PAID)

    lost = await company.chat.press(_first_category(category))

    assert (_rules(category), _rules(lost)) == (["GA-661"], ["GA-625"])
    row = await company.captured(invoice_id)
    assert (row.state, row.line, row.told) == ("waiting", None, "GA-625")
    assert await company.expenses() == []


async def test_a_list_said_since_ends_a_payment_picked_in_the_other_currency(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G67, R-G65: the soles line was picked and the category asked; then two dollar lines of the total
    arrive and the task lists them (GA-636). The category answers with the home, and the receipt waits
    on its list."""
    company = _Company(db_pool, tmp_path)
    invoice_id, _ = await _receipt(company, [_out("375.00", PAID_ON)])
    category = await company.chat.press(_pick(invoice_id, "capcross"))
    await _dollar_line(company, 1)
    await _dollar_line(company, 2)
    listed = await company.task("capture")

    ended = await company.chat.press(_first_category(category))

    assert (_rules(category), _rules(listed), _rules(ended)) == (["GA-661"], ["GA-636"], HOME)
    row = await company.captured(invoice_id)
    assert (row.state, row.line, row.told) == ("waiting", None, "GA-636")
    assert await company.expenses() == []


async def test_a_book_row_typed_since_is_named_before_registrar_takes_the_line(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G67, R-G61: a row of USD 100.00 typed in the book between GA-651 and "Registrar": GA-627 with the
    cash button, and nothing opens."""
    company = _Company(db_pool, tmp_path)
    invoice_id, _ = await _receipt(company, [_out("375.00", PAID_ON)])
    confirm = await company.chat.press(_pick(invoice_id))
    company.sheet.seed(*BOOK, HAND_ROW, ["BU", "29/10/2026", "Almuerzo", None, None, None, USD_TOTAL])
    await company.task("sync")

    in_book = await company.chat.press(_button(confirm, REGISTER))

    assert (_rules(confirm), _rules(in_book)) == (["GA-651"], ["GA-627"])
    assert _titles(in_book) == [BANK, CASH, DROP]
    row = await company.captured(invoice_id)
    assert (row.state, row.line, row.told) == ("waiting", None, "GA-627")
    assert await company.expenses() == []


async def test_an_expense_paid_in_soles_since_holds_the_receipt_at_registrar(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G67, R-G57: an expense of the vendor, paid only in soles and without its invoice, is written
    between GA-651 and "Registrar": nothing opens, GA-616 names that expense, the line stays free, and
    the next run asks GA-631."""
    company = _Company(db_pool, tmp_path)
    invoice_id, _ = await _receipt(company, [_out("375.00", PAID_ON)])
    confirm = await company.chat.press(_pick(invoice_id))
    await company.awaiting(SOLES_PAID)

    held = await company.chat.press(_button(confirm, REGISTER))
    row = await company.captured(invoice_id)
    asked = await company.task("capture")

    assert _rules(held) == ["GA-616"]
    assert "G-2026-09-03" in held[-1].text
    assert (row.state, row.line, row.told) == ("waiting", None, "GA-616")
    assert len(await company.expenses()) == 1
    assert await company.rows(LINKED) == []
    assert _rules(asked) == ["GA-631"]


# --- The worked examples, end to end ---

LINKS = "SELECT account_code, nn, book_row_id FROM bank_lines ORDER BY account_code, nn"
#: Two days after the receipt, still in October.
TWO_DAYS_LATER = ISSUED + timedelta(days=2)


async def test_a_dollar_factura_paid_in_soles_from_the_no_payment_text_to_the_expense(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G67: a factura of USD 100.00 of a known vendor, no dollar line that fits, and S/ 375.00 out of the
    soles account two days later. GA-615, "Elegir el pago", "Pagos en otra moneda", the row, "Registrar":
    the expense of October with its PDF, the soles line linked, 375.00 in the book's soles column with the
    usual concept, GA-652 with both amounts and the folder's and the book's links, the card with both, and
    October's check names nothing paid over."""
    company = _Company(db_pool, tmp_path)
    await company.vendor()
    invoice_id, told = await _receipt(company, [_out("375.00", TWO_DAYS_LATER)], [_out("50.00")])

    chosen = await company.chat.press(_button(told, CHOOSE))
    listed = await company.chat.press(_button(chosen, OTHER_CURRENCY))
    confirm = await company.chat.press(_button(listed, "31/10 S/ 375.00"))
    opened = await company.chat.press(_button(confirm, REGISTER))

    assert [_rules(said) for said in (told, chosen, listed, confirm)] == [
        ["GA-615"],
        ["GA-640"],
        ["GA-649"],
        ["GA-651"],
    ]
    assert _titles(chosen) == ["29/10 USD 50.00", OTHER_CURRENCY]
    assert "a un cambio de 3.750 soles por dólar" in confirm[-1].text
    assert set(_rules(opened)) == {"GA-652", "GA-664"}
    expense, payment = await _opened(company)
    [row] = await company.book_rows()
    concept = f"({expense.folder_name}) -- {DOC}"
    assert opened.texts_with("GA-652") == [
        f"Gastos · {expense.number}\n"
        f"Registré la factura {DOC} de Restaurante Ejemplo, de USD 100.00, "
        f"en Facturas/2026/10/Compras - Pagos/{expense.folder_name}. "
        f"Pago: Banco A · PEN el 31/10/2026: S/ 375.00. Fila {row.sheet_row} del libro: {concept}."
    ]
    [(payload,)] = await company.rows(
        "SELECT payload_json FROM outbox WHERE payload_json->>'rule_id' = %s", "GA-652"
    )
    assert [(link.title, link.url) for link in OutboundMessage.model_validate(payload).links] == [
        ("Abrir carpeta", f"https://drive.google.com/drive/folders/{expense.folder_id}"),
        ("Abrir libro", "https://docs.google.com/spreadsheets/d/book-sheet-id"),
    ]
    assert expense.number.startswith("G-2026-10-")
    assert (expense.invoice_state, expense.invoice_doc) == ("filed", DOC)
    assert (expense.invoice_total, expense.invoice_currency, expense.tip) == (USD_TOTAL, "USD", None)
    assert _filed_pdf(company, expense) == {f"Factura_{DOC}.pdf": PDF}
    assert (payment.account_code, payment.amount, payment.currency) == ("BA-PEN", SOLES_PAID, "PEN")
    assert payment.paid_on == TWO_DAYS_LATER
    assert (row.row_date, row.out_pen, row.out_usd) == (TWO_DAYS_LATER, SOLES_PAID, None)
    assert (row.concept, row.state) == (concept, "present")
    assert row.sheet_row is not None
    assert company.sheet.grid[BOOK][row.sheet_row][:3] == ["BA S/", "31/10/2026", concept]
    assert await company.rows(LINKS) == [("BA-PEN", 1, row.id), ("BA-USD", 1, None)]
    assert (await company.captured(invoice_id)).state == "done"
    card = await company.chat.press(f"gas_card_{expense.id}")
    assert card[-1].text.endswith(
        "Pagos: S/ 375.00 · 31/10/2026 (pagado S/ 375.00)\nFactura: FF02-2830 · USD 100.00"
        "\nFalta: constancia de pago"
    )
    assert await _overpaid(company) == ()


async def test_a_soles_boleta_paid_in_dollars_from_the_no_payment_text_to_the_expense(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G67: the other way round, a boleta of S/ 375.00, no soles line that fits, and USD 100.00 out of
    the dollar account two days later: the same taps end with the dollar line linked, 100.00 in the
    book's dollar column, GA-652 and the card with both amounts, and nothing paid over."""
    company = _Company(db_pool, tmp_path)
    await company.vendor()
    await _statements(company, [_out("50.00")], [_out("100.00", TWO_DAYS_LATER)])
    invoice_id, told = await _arrives(company, SOLES_PAID, "PEN", boleta=True)

    chosen = await company.chat.press(_button(told, CHOOSE))
    listed = await company.chat.press(_button(chosen, OTHER_CURRENCY))
    confirm = await company.chat.press(_button(listed, "31/10 USD 100.00"))
    opened = await company.chat.press(_button(confirm, REGISTER))

    assert [_rules(said) for said in (told, chosen, listed, confirm)] == [
        ["GA-615"],
        ["GA-640"],
        ["GA-649"],
        ["GA-651"],
    ]
    assert _titles(chosen) == ["29/10 S/ 50.00", OTHER_CURRENCY]
    assert "La boleta B001-2830 es de S/ 375.00, del 29/10/2026." in confirm[-1].text
    assert "a un cambio de 3.750 soles por dólar" in confirm[-1].text
    assert set(_rules(opened)) == {"GA-652", "GA-664"}
    [text] = opened.texts_with("GA-652")
    assert "Registré la boleta B001-2830 de Restaurante Ejemplo, de S/ 375.00, en " in text
    assert "Pago: Banco A · USD el 31/10/2026: USD 100.00." in text
    expense, payment = await _opened(company)
    assert expense.number.startswith("G-2026-10-")
    assert (expense.invoice_state, expense.invoice_doc) == ("filed", "B001-2830")
    assert (expense.invoice_total, expense.invoice_currency, expense.tip) == (SOLES_PAID, "PEN", None)
    assert _filed_pdf(company, expense) == {"Boleta_B001-2830.pdf": PDF}
    assert (payment.account_code, payment.amount, payment.currency) == ("BA-USD", USD_TOTAL, "USD")
    [row] = await company.book_rows()
    concept = f"({expense.folder_name}) -- B001-2830"
    assert (row.row_date, row.out_pen, row.out_usd) == (TWO_DAYS_LATER, None, USD_TOTAL)
    assert row.sheet_row is not None
    assert company.sheet.grid[BOOK][row.sheet_row][:3] == ["BU", "31/10/2026", concept]
    assert await company.rows(LINKS) == [("BA-PEN", 1, None), ("BA-USD", 1, row.id)]
    assert (await company.captured(invoice_id)).state == "done"
    card = await company.chat.press(f"gas_card_{expense.id}")
    assert card[-1].text.endswith(
        "Pagos: USD 100.00 · 31/10/2026 (pagado USD 100.00)\nFactura: B001-2830 · S/ 375.00"
        "\nFalta: constancia de pago"
    )
    assert await _overpaid(company) == ()


async def test_a_dollar_factura_of_an_expense_already_paid_in_soles_is_attached_to_it(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G67, R-G63: paid first, invoiced later. An expense of the vendor with S/ 375.00 paid and no
    invoice, both statements in; the factura of USD 100.00 arrives: GA-631, never GA-615, and "Sí,
    adjuntarla" files it on that expense, whose card shows both amounts."""
    company = _Company(db_pool, tmp_path)
    expense_id = await company.awaiting(SOLES_PAID)
    await company.task("capture")
    invoice_id = await company.receipt("2830")
    # The PDF is a scan: its first run knows no currency, so the statements come in after it. A receipt
    # read as dollars from the start meets them as the next run does.
    first = await company.task("capture")
    await _statements(company, dollars=[_out("50.00")])
    await company.change(invoice_id, currency="USD", total=USD_TOTAL, told=None)
    asked = await company.task("capture")

    filed = await company.chat.press(_button(asked, ATTACH))

    assert (_rules(first), _rules(asked), asked[0].profile_id) == (["GA-623"], ["GA-631"], OWNER)
    assert asked[0].text.endswith(
        "Llegó la factura FF02-2830 de RESTAURANTE EJEMPLO SAC: USD 100.00. El gasto G-2026-09-03 de ese "
        "proveedor espera su comprobante (pagado: S/ 375.00). ¿Es de ese gasto?"
    )
    assert await company.sent_to("GA-615") == []
    assert set(_rules(filed)) == {"GA-019"}
    expense = await company.expense(expense_id)
    assert (expense.invoice_state, expense.invoice_doc) == ("filed", DOC)
    assert (expense.invoice_total, expense.invoice_currency) == (USD_TOTAL, "USD")
    assert (await company.captured(invoice_id)).state == "done"
    assert await company.expenses() == [expense]
    card = await company.chat.press(f"gas_card_{expense_id}")
    assert card[-1].text.endswith(
        "Pagos: S/ 375.00 · 29/10/2026 (pagado S/ 375.00)\nFactura: FF02-2830 · USD 100.00"
    )
