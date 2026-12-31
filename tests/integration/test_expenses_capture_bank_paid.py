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
    """Tap the bank button, the receipt's total, then the first category, then the proposed name."""
    category = await company.chat.press(_button(await company.chat.press(_button(told, BANK)), "S/ 112.80"))
    name = await company.chat.press(_first_category(category))
    return await company.chat.press(_button(name, "Usar ese nombre"))


async def _unmatched_statement(company: _Company, line: Line, month: int = 10) -> None:
    """File the statement of ``month`` (October) of the account with ``line``, read and not yet matched."""
    read = Read(lines=(line,), total_in=Decimal("0.00"), total_out=line.amount, closing=-line.amount)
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
        assert await bank_store.save_lines(conn, "BA-PEN", 2026, month, read)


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
    charge = await company.chat.press(_button(asked, "Banco B"))
    category = await company.chat.press(_button(charge, "S/ 112.80"))
    name = await company.chat.press(_first_category(category))
    opened = await company.chat.press(_button(name, "Usar ese nombre"))

    assert _rules(asked) == ["GA-722"]
    assert _rules(charge) == ["GA-749"]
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


async def _charged(company: _Company, told: list, typed: str) -> list:
    """Tap the bank button and write what the bank charged; return GA-749's answer."""
    asked = await company.chat.press(_button(told, BANK))
    assert _rules(asked) == ["GA-749"]
    return await company.chat.send(typed)


async def _finish_after_charge(company: _Company, answer: list) -> list:
    """Answer the category and the proposed name that follow the amount."""
    name = await company.chat.press(_first_category(answer))
    return await company.chat.press(_button(name, "Usar ese nombre"))


async def test_an_amount_with_a_tip_within_the_limit_is_the_payment_and_the_difference_its_tip(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G76: the bank charged 117.80 for 112.80: one payment of 117.80, 5.00 of it tip; the line links."""
    company = _with_bank(_Company(db_pool, tmp_path))
    invoice_id, told = await _told(company)

    category = await _charged(company, told, "117.80")
    opened = await _finish_after_charge(company, category)

    assert _rules(category) == ["GA-661"]
    assert set(_rules(opened)) == {"GA-617", "GA-664"}
    [expense] = await company.expenses()
    [payment] = await company.payments(expense)
    assert (payment.account_code, payment.amount, payment.paid_on) == ("BA-PEN", Decimal("117.80"), ISSUED)
    assert expense.tip == Decimal("5.00")
    assert (await company.captured(invoice_id)).charged == Decimal("117.80")
    await _unmatched_statement(company, Line(ISSUED, "COMPRA POS RESTAURANTE", "out", Decimal("117.80")))
    await company.task("sync")
    [row] = await company.book_rows()
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM bank_lines WHERE book_row_id = %s", (row.id,))
        assert await cur.fetchone() == (1,)


async def test_the_total_written_is_the_total_tapped_with_no_tip(db_pool: Pool, tmp_path: Path) -> None:
    """R-G76: writing the receipt's own total opens the same expense as the tap: no tip, nothing kept."""
    company = _Company(db_pool, tmp_path)
    invoice_id, told = await _told(company)

    category = await _charged(company, told, "S/ 112.80")
    await _finish_after_charge(company, category)

    [expense] = await company.expenses()
    [payment] = await company.payments(expense)
    assert (payment.amount, expense.tip) == (TOTAL, None)
    assert (await company.captured(invoice_id)).charged is None


async def test_an_amount_above_the_limit_or_below_the_total_is_refused_and_asked_again(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G76: 15% of 112.80 is 129.72: 140.00 and 100.00 are answered GA-750 and nothing opens."""
    company = _Company(db_pool, tmp_path)
    _, told = await _told(company)

    above = await _charged(company, told, "140.00")
    below = await company.chat.send("100.00")
    edge = await company.chat.send("129.72")

    assert _rules(above) == ["GA-750"]
    assert _rules(below) == ["GA-750"]
    assert _rules(edge) == ["GA-661"]
    assert await company.expenses() == []
    assert "S/ 129.72" in above[0].text


async def test_text_that_is_no_amount_or_names_another_currency_asks_again(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G76: "gracias" and "USD 117.80" are no amount of the account's currency: GA-749 again."""
    company = _Company(db_pool, tmp_path)
    _, told = await _told(company)

    thanks = await _charged(company, told, "gracias")
    dollars = await company.chat.send("USD 117.80")

    assert _rules(thanks) == ["GA-749"]
    assert _rules(dollars) == ["GA-749"]
    assert await company.expenses() == []


async def test_the_day_the_bank_paid_is_the_payment_and_the_statement_line_links_by_itself(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G76: the receipt is of 29/10 and the bank paid on 02/11, 4 days later and in the next month: the
    payment and its book row are of 02/11, and November's line of that day links with no question."""
    company = _with_bank(_Company(db_pool, tmp_path))
    invoice_id, told = await _told(company)

    category = await _charged(company, told, "02/11")
    opened = await _finish_after_charge(company, category)

    assert set(_rules(opened)) == {"GA-617", "GA-664"}
    paid = date(2026, 11, 2)
    [expense] = await company.expenses()
    [payment] = await company.payments(expense)
    assert (payment.amount, payment.paid_on, expense.tip) == (TOTAL, paid, None)
    assert "el 02/11/2026: S/ 112.80" in opened.texts_with("GA-617")[0]
    assert (expense.year, expense.month) == (2026, 11)
    captured = await company.captured(invoice_id)
    assert (captured.paid_on, captured.charged) == (paid, None)
    [row] = await company.book_rows()
    assert company.sheet.grid[BOOK][row.sheet_row][1] == "02/11/2026"
    await _unmatched_statement(company, Line(paid, "COMPRA POS RESTAURANTE", "out", TOTAL), month=11)
    await company.task("sync")
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM bank_lines WHERE book_row_id = %s", (row.id,))
        assert await cur.fetchone() == (1,)


async def test_the_receipts_own_day_is_the_tap(db_pool: Pool, tmp_path: Path) -> None:
    """R-G76: writing 29/10, the receipt's date, keeps no other day: the same expense as the tap."""
    company = _Company(db_pool, tmp_path)
    invoice_id, told = await _told(company)

    await _finish_after_charge(company, await _charged(company, told, "29/10"))

    assert (await company.captured(invoice_id)).paid_on is None
    [expense] = await company.expenses()
    [payment] = await company.payments(expense)
    assert (payment.amount, payment.paid_on) == (TOTAL, ISSUED)


async def test_a_day_may_come_with_the_amount(db_pool: Pool, tmp_path: Path) -> None:
    """R-G76: "117.80 31/10" is the amount with its tip and the day, in one message."""
    company = _Company(db_pool, tmp_path)
    invoice_id, told = await _told(company)

    await _finish_after_charge(company, await _charged(company, told, "117.80 31/10"))

    captured = await company.captured(invoice_id)
    assert (captured.paid_on, captured.charged) == (date(2026, 10, 31), Decimal("117.80"))
    [expense] = await company.expenses()
    [payment] = await company.payments(expense)
    assert (payment.amount, payment.paid_on, expense.tip) == (
        Decimal("117.80"),
        date(2026, 10, 31),
        Decimal("5.00"),
    )


async def test_a_day_before_the_receipt_or_in_the_future_is_asked_again(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G76: 28/10 is before the receipt's 29/10 and 01/01/2099 is after today: GA-751, nothing opens."""
    company = _Company(db_pool, tmp_path)
    _, told = await _told(company)

    before = await _charged(company, told, "28/10")
    future = await company.chat.send("01/01/2099")
    again = await company.chat.send("30/10")

    assert _rules(before) == ["GA-751"]
    assert _rules(future) == ["GA-751"]
    assert "29/10/2026" in before[0].text
    assert _rules(again) == ["GA-661"]
    assert await company.expenses() == []


async def test_a_day_kept_while_the_amount_above_the_limit_is_asked_again(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G76: "500 02/11" is answered GA-750; the amount written next opens it on 02/11."""
    company = _Company(db_pool, tmp_path)
    invoice_id, told = await _told(company)

    refused = await _charged(company, told, "500 02/11")
    await _finish_after_charge(company, await company.chat.send("117.80"))

    assert _rules(refused) == ["GA-750"]
    captured = await company.captured(invoice_id)
    assert (captured.paid_on, captured.charged) == (date(2026, 11, 2), Decimal("117.80"))


async def test_a_day_with_dashes_is_no_day_and_asks_the_amount_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-G76: only dd/mm and dd/mm/yyyy are days; "02-11" is no amount either: GA-749 again."""
    company = _Company(db_pool, tmp_path)
    _, told = await _told(company)

    assert _rules(await _charged(company, told, "02-11")) == ["GA-749"]


async def test_a_book_row_on_the_day_the_bank_paid_stops_a_second_row(db_pool: Pool, tmp_path: Path) -> None:
    """R-G61, R-G76: the owner typed the payment on 02/11; the receipt of 29/10 paid that day waits."""
    company = _Company(db_pool, tmp_path)
    invoice_id, told = await _told(company)
    company.sheet.seed(*BOOK, 40, ["BA S/", "02/11/2026", "Almuerzo", None, TOTAL, None, None])
    await company.task("sync")

    await _finish_after_charge(company, await _charged(company, told, "02/11"))

    assert await company.expenses() == []
    assert (await company.captured(invoice_id)).state == "waiting"
