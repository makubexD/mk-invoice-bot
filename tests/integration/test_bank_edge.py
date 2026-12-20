"""R-G33, R-G29: the bank's chat intake and screens under empty, oversized, duplicate and odd input."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from bank_pdfs import month_lines_of, statement_pdf
from integration.catalog_chat import clean_catalog_chat  # noqa: F401  autouse once imported
from integration.expenses_db import clear_expenses
from integration.test_bank_intake import (
    BA_PEN,
    BB_USD,
    HEADING,
    NAME_PEN,
    _Bank,
    _pen,
    _usd,
)
from integration.test_bank_intake import bank as _intake_bank
from invoicebot.kernel.pdf_unlock import PdfUnreadable
from invoicebot.modules.bank import ids

Pool = AsyncConnectionPool[AsyncConnection[Any]]

bank = _intake_bank  # the same open waiting step, under the name the tests ask for

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_an_empty_file_is_not_a_statement(bank: _Bank) -> None:
    """R-G33, D13: zero bytes are refused with BA-006 and "Es una factura"; nothing is kept."""
    replies = await bank.send(b"")

    assert [r.rule_id for r in replies] == ["BA-006"]
    assert [b.title for b in replies[0].buttons] == ["Es una factura", "Más tarde"]
    assert (bank.uploads(), await bank.rows()) == ([], {})
    assert await bank.focus() == ids.WAITING


async def test_a_file_over_the_pdf_cap_is_not_a_statement(bank: _Bank) -> None:
    """R-G33, D13: an unlocker that refuses the size (PdfUnreadable) gets BA-006, not K-001."""
    bank.unlocker.error = PdfUnreadable("the PDF is larger than the limit")

    replies = await bank.send(_pen())

    assert [r.rule_id for r in replies] == ["BA-006"]
    assert (bank.uploads(), await bank.rows()) == ([], {})


async def test_a_file_the_channel_refuses_is_not_a_statement(bank: _Bank) -> None:
    """R-G33, D13: a file the channel will not hand over (too big) gets BA-006 and the capture button."""
    bank.media.fail(refused=True)

    replies = await bank.send(_pen())

    assert [r.rule_id for r in replies] == ["BA-006"]
    assert [b.title for b in replies[0].buttons] == ["Es una factura", "Más tarde"]
    assert bank.unlocker.calls == 0


async def test_a_file_the_channel_cannot_give_now_is_answered_and_sent_again(bank: _Bank) -> None:
    """R-K14, D10: MediaUnavailable is answered K-001 with nothing kept; sending it again files it."""
    bank.media.fail()

    failed = await bank.send(_pen())
    again = await bank.send(_pen())

    assert [r.rule_id for r in failed] == ["K-001"]
    assert [r.rule_id for r in again] == ["BA-002"]
    assert list(await bank.rows()) == ["BA-PEN"]


async def test_an_english_statement_is_not_a_statement(bank: _Bank) -> None:
    """R-G33, D14: a statement worded in another language has no period the bank can read, so BA-006."""
    english = statement_pdf(
        ["ACCOUNT STATEMENT", "Account: 191-****1234", "Currency: SOLES", "Period: 01/11/2026 to 30/11/2026"]
    )

    replies = await bank.send(english)

    assert [r.rule_id for r in replies] == ["BA-006"]
    assert (bank.uploads(), await bank.rows()) == ([], {})


async def test_a_month_statement_naming_two_months_says_which_it_read(bank: _Bank) -> None:
    """R-G33: two months in the period line are BA-007 with the months read, nothing kept."""
    lines = month_lines_of("5678", "USD", "NOVIEMBRE Y DICIEMBRE", 2026)

    replies = await bank.send(statement_pdf(lines))

    assert [r.text for r in replies] == [
        f"{HEADING}Es de Banco B · dólares, pero su periodo (noviembre y diciembre 2026) "
        "no es un mes completo. Envíame el del mes."
    ]
    assert bank.uploads() == []


async def test_a_statement_with_no_readable_period_is_not_a_statement(bank: _Bank) -> None:
    """R-G33, D13: the account and currency match but no month can be read, so BA-006."""
    lines = [line for line in month_lines_of("5678", "USD", "NOVIEMBRE", 2026) if not line.startswith("Mes")]

    replies = await bank.send(statement_pdf(lines))

    assert [r.rule_id for r in replies] == ["BA-006"]
    assert bank.uploads() == []


async def test_statements_sent_out_of_order_are_each_filed_once(bank: _Bank) -> None:
    """R-G33, D9: the dollar account first, then soles; the last one closes the step."""
    first = await bank.send(_usd())
    second = await bank.send(_pen())

    assert [r.rule_id for r in first] == ["BA-002"]
    assert [r.rule_id for r in second] == ["BA-011"]
    assert sorted(await bank.rows()) == ["BA-PEN", "BB-USD"]
    assert await bank.focus() is None


async def test_the_same_pdf_delivered_twice_at_once_is_filed_once(bank: _Bank) -> None:
    """R-G33: two copies of one month in flight make one upload and one row; the second hears BA-008."""
    last_id = await bank.last_outbox_id()

    await bank.deliver([bank.message(_pen()), bank.message(_pen())])
    await bank.settle()

    replies = await bank.queued_after(last_id)
    assert sorted(r.rule_id or "" for r in replies) == ["BA-002", "BA-008"]
    assert [args[1] for args in bank.uploads()] == [NAME_PEN]
    assert list(await bank.rows()) == ["BA-PEN"]


async def test_a_statement_older_than_the_first_month_is_filed_and_leaves_the_gap(bank: _Bank) -> None:
    """R-G31, R-G33: an October file for an account that starts in November adds no gap and removes none."""
    october = statement_pdf(month_lines_of("5678", "USD", "OCTUBRE", 2026))

    replies = await bank.send(october)

    assert [r.rule_id for r in replies] == ["BA-002"]
    assert "Por enviar: 2." in replies[0].text
    assert await bank.focus() == ids.WAITING


async def test_with_every_account_inactive_nothing_is_missing(db_pool: Pool, tmp_path: Path) -> None:
    """R-G29: no active account means no gap; the screen says all is filed and opens no wait."""
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    idle = _Bank(db_pool, tmp_path)
    idle.chat.erp_modules = {
        "bank": {
            "statements_folder_id": "root",
            "accounts": [{**account, "active": False} for account in (BA_PEN, BB_USD)],
        }
    }

    await idle.open()
    replies = await idle.chat.press(ids.OPEN)

    assert [r.rule_id for r in replies] == ["BA-004"]
    assert await idle.focus() is None
