"""R-G67: a captured receipt's payment picked from an account of another currency.

The factura FF02-2830, of USD 100.00 of 29/10/2026, told GA-615, in a company that pays from a soles
account and a dollar one: "Elegir el pago" ends with "Pagos en otra moneda", which lists the open lines
of the soles account (GA-649, or GA-650 with none). The company, its chat and its tasks are
``test_expenses_capture_flow``'s.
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
    BOOK,
    HAND_ROW,
    HOME,
    ISSUED,
    _button,
    _clean,
    _Company,
    _rules,
    _waiting,
)
from integration.test_expenses_capture_pick_flow import BACK, CHOOSE, DOLLAR_ACCOUNT, MORE, REACH, _titles
from invoicebot.channels.base import OutboundMessage
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.bank.lines import Line

pytestmark = pytest.mark.asyncio(loop_scope="session")

OTHER_CURRENCY = "Pagos en otra moneda"
CASH = "Fue en efectivo"
USD_TOTAL = Decimal("100.00")
#: What the row of a soles line of the receipt's day says under its title.
SOLES_ROW = "29/10/2026 · Banco A · PEN: COMPRA POS"


def _out(amount: str, day: date = ISSUED) -> Line:
    """A purchase of ``amount`` on ``day``, the receipt's date unless said."""
    return Line(day, "COMPRA POS", "out", Decimal(amount))


async def _receipt(
    company: _Company,
    soles: Sequence[Line] = (),
    dollars: Sequence[Line] = (),
    *,
    currency: str | None = "USD",
    accounts: Sequence[dict[str, str]] = (ACCOUNT, DOLLAR_ACCOUNT),
) -> tuple[int, list[OutboundMessage]]:
    """Take FF02-2830 as a receipt of 100.00 in ``currency``, with those lines of October in both accounts.

    None of the lines fits it. Return its id and the task's GA-615.
    """
    company.chat.erp_modules = {**company.chat.erp_modules, "bank": {"accounts": list(accounts)}}
    for code, lines in (("BA-PEN", soles), ("BA-USD", dollars)):
        await company.statement(10, *lines, code=code)
        await company.statement(11, code=code)
    invoice_id, _ = await _waiting(company, statements=False)
    await company.change(invoice_id, currency=currency, total=USD_TOTAL, told=None)
    return invoice_id, await company.task("capture")


def _other(invoice_id: int, start: int = 0) -> str:
    """Return the button "Pagos en otra moneda" of that receipt, or of the page that begins at ``start``."""
    return f"gas_capother_{invoice_id}_{start}"


async def _soles_line(
    company: _Company, nn: int, description: str = "COMPRA POS", direction: str = "out"
) -> None:
    """Add an open line of S/ 10.00 times ``nn`` on the receipt's date to October's soles statement."""
    async with company.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO bank_lines (account_code, year, month, nn, day, description, direction, amount) "
            "VALUES ('BA-PEN', 2026, 10, %s, %s, %s, %s, %s)",
            (nn, ISSUED, description, direction, Decimal(10 * nn)),
        )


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
    """R-G67, R-G65: a line the receipt refused, one another receipt holds, one whose unknown-line
    question is open, one 40 days away, money in and an ITF are not listed. One answered "después" is."""
    company = _Company(db_pool, tmp_path)
    await company.statement(9, _out("70.00", ISSUED - timedelta(days=40)))
    invoice_id, _ = await _receipt(company)
    for nn in (1, 2, 3, 6):
        await _soles_line(company, nn)
    await _soles_line(company, 4, direction="in")
    await _soles_line(company, 5, "IMPUESTO ITF")
    other = await company.receipt("2831")
    await company.task("capture")
    await company.change(other, state="asked", line=("BA-PEN", 2026, 10, 2), person=OWNER)
    await company.change(invoice_id, refused=("BA-PEN:2026-10:1",))
    async with db_pool.connection() as conn:
        await bank_api.mark_asked(conn, ("BA-PEN", 2026, 10, 3))
        assert await bank_api.answer_line(conn, ("BA-PEN", 2026, 10, 6), "later")

    listed = await company.chat.press(_other(invoice_id))

    assert _rules(listed) == ["GA-649"]
    assert _titles(listed) == ["29/10 S/ 60.00", BACK]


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
    """R-G67: told GA-623 or GA-627, or no longer waiting: the row answers with the home."""
    company = _Company(db_pool, tmp_path)
    invoice_id, _ = await _receipt(company, [_out("375.00")], [_out("50.00")])
    changed = await company.change(invoice_id, **changes)

    tap = await company.chat.press(_other(invoice_id))

    assert _rules(tap) == HOME
    assert await company.captured(invoice_id) == changed


async def test_the_sender_who_is_not_an_admin_does_not_see_the_other_currency(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G67: the bank's open lines are an admin's to see: the receipt's sender, holding only ``gastos``,
    gets the home."""
    company = _Company(db_pool, tmp_path, sender=DB_CHATTER)
    invoice_id, _ = await _receipt(company, [_out("375.00")])
    before = await company.change(invoice_id, sender=await company.chat.ready())

    tap = await company.chat.press(_other(invoice_id))

    assert _rules(tap) == HOME
    assert await company.captured(invoice_id) == before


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
    assert _titles(in_book) == [CASH]
    row = await company.captured(invoice_id)
    assert (row.state, row.line, row.told) == ("waiting", None, "GA-627")
