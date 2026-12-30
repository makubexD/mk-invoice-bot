"""R-G76: a captured receipt the person says the bank paid is registered now, the statement confirms it later.

The boleta B001-457 of 112.80 of 29/10/2026, told GA-623 because October's statement is not in: the owner taps
"Pagada por el banco", answers the category and the name, and the expense opens with one payment from the
account and no bank line. The company, its chat and its tasks are ``test_expenses_capture_flow``'s.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from integration.catalog_chat import OWNER, clean_catalog_chat  # noqa: F401  autouse once imported
from integration.test_expenses_after import Pool
from integration.test_expenses_capture_flow import (  # noqa: F401  _clean is autouse once imported
    ACCOUNT,
    BANK,
    BOLETA,
    BOOK,
    DB_CHATTER,
    DROP,
    ISSUED,
    MONTH,
    PDF_BOLETA,
    TOTAL,
    VENDOR,
    _button,
    _clean,
    _Company,
    _first_category,
    _rules,
)
from integration.test_expenses_capture_pick_flow import _with_bank
from invoicebot.modules.bank import store as bank_store
from invoicebot.modules.bank.lines import Line, Read

pytestmark = pytest.mark.asyncio(loop_scope="session")

SECOND = {"code": "BB-PEN", "name": "Banco B", "currency": "PEN", "sheet_code": "BB S/"}


async def _told(company: _Company) -> tuple[int, list]:
    """Take the boleta with October's statement missing: the id and GA-623."""
    await company.task("capture")
    invoice_id = await company.receipt("457", boleta=True, pdf=PDF_BOLETA)
    return invoice_id, await company.task("capture")


async def _register(company: _Company, told: list) -> list:
    """Tap the bank button, then the first category, then the proposed name; return the last answer."""
    category = await company.chat.press(_button(told, BANK))
    name = await company.chat.press(_first_category(category))
    return await company.chat.press(_button(name, "Usar ese nombre"))


async def _unmatched_statement(company: _Company, line: Line) -> None:
    """File October's statement of the account with ``line``, read and not yet matched (the sync does it)."""
    read = Read(lines=(line,), total_in=Decimal("0.00"), total_out=line.amount, closing=-line.amount)
    async with company.pool.connection() as conn:
        await bank_store.record_statement(
            conn,
            account_code="BA-PEN",
            year=2026,
            month=10,
            file_id="BA-PEN-10",
            file_name="BA-PEN-2026-10.pdf",
            total_in=read.total_in,
            total_out=read.total_out,
            closing_balance=read.closing,
            filed_by=OWNER,
        )
        assert await bank_store.save_lines(conn, "BA-PEN", 2026, 10, read)


async def test_the_bank_button_opens_the_expense_paid_from_the_account_with_no_line(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G76: GA-623's third button: one account of the currency, no account question, one payment of the
    total on the receipt's date from it, no bank link, its PDF in the expense's folder."""
    company = _Company(db_pool, tmp_path)
    invoice_id, told = await _told(company)

    opened = await _register(company, told)

    assert _rules(told) == ["GA-623"]
    assert [button.title for button in told[0].buttons] == [BANK, "Fue en efectivo", DROP]
    assert set(_rules(opened)) == {"GA-617", "GA-664"}
    assert "Pago: Banco A · PEN el 29/10/2026: S/ 112.80. " in opened.texts_with("GA-617")[0]
    [expense] = await company.expenses()
    [payment] = await company.payments(expense)
    assert (payment.account_code, payment.amount, payment.currency) == ("BA-PEN", TOTAL, "PEN")
    assert (payment.paid_on, expense.tip) == (ISSUED, None)
    folder = f"01_{VENDOR}"
    assert company.folders.files_in(company.folders.mkdir(f"{MONTH}/{folder}")) == {
        f"Boleta_{BOLETA}.pdf": PDF_BOLETA
    }
    [row] = await company.book_rows()
    assert company.sheet.grid[BOOK][row.sheet_row][:3] == ["BA S/", "29/10/2026", f"({folder}) -- {BOLETA}"]
    captured = await company.captured(invoice_id)
    assert (captured.state, captured.cash, captured.bank_account, captured.line) == (
        "done",
        True,
        "BA-PEN",
        None,
    )


async def test_two_accounts_of_the_currency_ask_which_one_paid(db_pool: Pool, tmp_path: Path) -> None:
    """R-G76: two active accounts of the currency: GA-722 has a button for each and the one tapped pays."""
    company = _Company(db_pool, tmp_path)
    company.chat.erp_modules = {**company.chat.erp_modules, "bank": {"accounts": [ACCOUNT, SECOND]}}
    invoice_id, told = await _told(company)

    asked = await company.chat.press(_button(told, BANK))
    category = await company.chat.press(_button(asked, "Banco B"))
    name = await company.chat.press(_first_category(category))
    opened = await company.chat.press(_button(name, "Usar ese nombre"))

    assert _rules(asked) == ["GA-722"]
    assert [button.title for button in asked[0].buttons] == ["Banco A", "Banco B"]
    assert set(_rules(opened)) == {"GA-617", "GA-664"}
    [expense] = await company.expenses()
    [payment] = await company.payments(expense)
    assert payment.account_code == "BB-PEN"
    assert (await company.captured(invoice_id)).bank_account == "BB-PEN"


async def test_a_second_tap_after_the_expense_opened_is_answered_as_an_old_button(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G76, R-G62: the receipt is no longer waiting, so the same button opens nothing twice."""
    company = _Company(db_pool, tmp_path)
    _, told = await _told(company)
    await _register(company, told)

    again = await company.chat.press(_button(told, BANK))

    assert "GA-617" not in _rules(again)
    assert len(await company.expenses()) == 1


async def test_the_statement_that_comes_later_links_its_line_to_the_row(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G76, R-G58: the line of that account and amount links to the row the payment wrote: one row."""
    company = _with_bank(_Company(db_pool, tmp_path))
    _, told = await _told(company)
    await _register(company, told)

    await _unmatched_statement(company, Line(ISSUED, "COMPRA POS RESTAURANTE", "out", TOTAL))
    await company.task("sync")

    [row] = await company.book_rows()
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM bank_lines WHERE book_row_id = %s", (row.id,))
        linked = await cur.fetchone()
    assert linked == (1,)
    assert len(await company.book_rows()) == 1


async def test_a_line_with_a_tip_on_the_day_is_asked_by_the_bank_not_linked_alone(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G76: total plus a tip on the receipt's day is not the row's amount: the bank's difference question
    (E-D851) asks, and the row stays the one row."""
    company = _with_bank(_Company(db_pool, tmp_path))
    _, told = await _told(company)
    await _register(company, told)

    await _unmatched_statement(company, Line(ISSUED, "COMPRA POS RESTAURANTE", "out", Decimal("115.80")))
    await company.task("sync")

    [row] = await company.book_rows()
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT book_row_id, asked_row_id FROM bank_lines")
        pair = await cur.fetchone()
    assert pair == (None, row.id)
    assert len(await company.book_rows()) == 1


async def _statement(company: _Company, month: int, lines: tuple[Line, ...]) -> None:
    """File the account's statement of ``month`` 2026 with ``lines``, read and not yet matched."""
    out = sum((line.amount for line in lines), Decimal("0.00"))
    read = Read(lines=lines, total_in=Decimal("0.00"), total_out=out, closing=-out)
    async with company.pool.connection() as conn:
        await bank_store.record_statement(
            conn,
            account_code="BA-PEN",
            year=2026,
            month=month,
            file_id=f"BA-PEN-{month}",
            file_name=f"BA-PEN-2026-{month}.pdf",
            total_in=read.total_in,
            total_out=read.total_out,
            closing_balance=read.closing,
            filed_by=OWNER,
        )
        if lines:
            assert await bank_store.save_lines(conn, "BA-PEN", 2026, month, read)


async def test_statements_in_and_no_line_fits_tells_the_person_once(db_pool: Pool, tmp_path: Path) -> None:
    """R-G76: both months of the payment's window are in and no line holds the row: GA-723, said once."""
    company = _with_bank(_Company(db_pool, tmp_path))
    _, told = await _told(company)
    await _register(company, told)
    elsewhere = Line(ISSUED.replace(day=2), "OTRO COMERCIO", "out", Decimal("9.99"))
    await _statement(company, 10, (elsewhere,))
    await _statement(company, 11, (Line(date(2026, 11, 20), "OTRO", "out", Decimal("4.44")),))
    await company.task("sync")

    first = await company.task("capture")
    second = await company.task("capture")

    assert _rules(first) == ["GA-723"]
    assert "pagado por el banco" in first[0].text
    assert first[0].profile_id == OWNER
    assert _rules(second) == []


async def test_the_notice_waits_for_the_statements_and_stays_silent_when_a_line_fits(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G76: with a month of the window missing, or a fitting line linked, nothing is said."""
    company = _with_bank(_Company(db_pool, tmp_path))
    _, told = await _told(company)
    await _register(company, told)

    await _statement(company, 10, (Line(ISSUED, "COMPRA POS RESTAURANTE", "out", TOTAL),))
    await company.task("sync")
    missing_november = await company.task("capture")
    await _statement(company, 11, (Line(date(2026, 11, 20), "OTRO", "out", Decimal("4.44")),))
    await company.task("sync")
    linked = await company.task("capture")

    assert _rules(missing_november) == []
    assert _rules(linked) == []


async def test_a_bank_tap_naming_an_account_that_is_not_active_is_an_old_button(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G76: a button whose account code is no active account of the currency opens nothing."""
    company = _Company(db_pool, tmp_path)
    _, told = await _told(company)

    answer = await company.chat.press(f"{_button(told, BANK)}_GONE")

    assert "GA-617" not in _rules(answer)
    assert await company.expenses() == []


async def test_the_notice_goes_to_the_owner_when_the_person_does_not_hold_gastos(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G76: a person without the area is not told about an expense; the owner is."""
    company = _with_bank(_Company(db_pool, tmp_path))
    invoice_id, told = await _told(company)
    await _register(company, told)
    await company.change(invoice_id, person=DB_CHATTER)
    await _statement(company, 10, (Line(date(2026, 10, 2), "OTRO", "out", Decimal("9.99")),))
    await _statement(company, 11, (Line(date(2026, 11, 20), "OTRO", "out", Decimal("4.44")),))
    await company.task("sync")

    sent = await company.task("capture")

    assert _rules(sent) == ["GA-723"]
    assert sent[0].profile_id == OWNER
