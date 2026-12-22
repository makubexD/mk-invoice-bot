"""Tests for the mailbox filing planner: batch files, message plans and book cells (R-9.16)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from invoicebot.modules.expenses.mailbox_dry_run import Row
from invoicebot.modules.expenses.mailbox_filing_plan import (
    BatchError,
    BookCells,
    FilePlan,
    Refused,
    plan_message,
    read_batch,
)
from invoicebot.modules.expenses.settings import Account

_MESSAGE_ID = "msg-1"
_RUC = "20000000001"
_DOC = "F001-123"
_RECEIVED = date(2026, 11, 4)
_FOLDER = "Empresa/Facturas/2026"
_NAME = "Factura_F001-123.pdf"
_SHEET_CODE = "BCP-SOL"
_TOTAL = Decimal("1180.00")
_PEN_ACCOUNT = Account(code="BCP", name="Banco Uno", currency="PEN", sheet_code=_SHEET_CODE)
_USD_ACCOUNT = Account(code="BCP-USD", name="Banco Dos", currency="USD", sheet_code="BCP-USD")


def _invoice_row() -> Row:
    return Row(
        message_id=_MESSAGE_ID,
        received=_RECEIVED,
        sender_domain="proveedor.example",
        attachment_kind="invoice",
        proposed_folder=_FOLDER,
        proposed_name=_NAME,
        status="ok",
        reason="",
        issuer=_RUC,
        file_position=0,
        doc=_DOC,
        total=_TOTAL,
        currency="PEN",
    )


def _statement_row() -> Row:
    return Row(
        message_id=_MESSAGE_ID,
        received=_RECEIVED,
        sender_domain="banco.example",
        attachment_kind="statement",
        proposed_folder="Empresa/EECC/2026",
        proposed_name="2026-01_BANCO-A_SOL_1234.pdf",
        status="ok",
        reason="",
        file_position=1,
    )


def _guia_row() -> Row:
    return Row(
        message_id=_MESSAGE_ID,
        received=_RECEIVED,
        sender_domain="proveedor.example",
        attachment_kind="guia",
        proposed_folder=_FOLDER,
        proposed_name="Guia_EG01-5.pdf",
        status="ok",
        reason="guia of invoice",
        file_position=1,
        guia="EG01-5",
    )


def test_read_batch_returns_two_ids() -> None:
    """R-9.16: a valid batch file returns its two message ids in order."""
    assert read_batch("msg-1\nmsg_2\n") == ["msg-1", "msg_2"]


def test_read_batch_ignores_blank_lines_and_surrounding_spaces() -> None:
    """R-9.16: blank lines and surrounding spaces of an id are ignored."""
    assert read_batch("\n  msg-1  \n\n\tmsg-2\t\n") == ["msg-1", "msg-2"]


def test_read_batch_refuses_more_than_500_ids() -> None:
    """R-9.16: a batch of 501 ids is refused."""
    text = "\n".join(f"msg-{index}" for index in range(501))

    with pytest.raises(BatchError):
        read_batch(text)


def test_read_batch_refuses_an_id_with_a_space() -> None:
    """R-9.16: an id with an inner space is refused."""
    with pytest.raises(BatchError):
        read_batch("msg 1\n")


def test_read_batch_refuses_an_id_with_a_slash() -> None:
    """R-9.16: an id with a slash is refused."""
    with pytest.raises(BatchError):
        read_batch("msg/1\n")


def test_read_batch_refuses_a_duplicate_id() -> None:
    """R-9.16: a batch naming the same id twice is refused."""
    with pytest.raises(BatchError):
        read_batch("msg-1\nmsg-1\n")


def test_read_batch_refuses_a_file_over_64_kib() -> None:
    """R-9.16: a batch file of 65537 bytes of valid ids is refused."""
    ids = [f"{index:04d}" + "x" * 196 for index in range(327)]
    ids[0] = "x" * 11
    text = "\n".join(ids)
    assert len(text.encode("utf-8")) == 65537

    with pytest.raises(BatchError):
        read_batch(text)


def test_read_batch_refuses_an_empty_file() -> None:
    """R-9.16: a batch file with no id is refused."""
    with pytest.raises(BatchError):
        read_batch("")


def test_stored_equal_to_fresh_gives_plans() -> None:
    """R-9.16: a message whose fresh rows equal the stored ok rows gets one plan per ok row."""
    stored = [_invoice_row()]

    plans = plan_message(_MESSAGE_ID, stored, stored, [_PEN_ACCOUNT])

    assert plans == [
        FilePlan(
            message_id=_MESSAGE_ID,
            kind="invoice",
            folder=_FOLDER,
            name=_NAME,
            file_position=0,
            book=BookCells(
                sheet_code=_SHEET_CODE,
                date_text="04/11/2026",
                concept="(20000000001) -- F001-123",
                out_pen=_TOTAL,
                out_usd=None,
                issuer=_RUC,
                doc=_DOC,
                received=_RECEIVED,
            ),
            book_skip="",
        )
    ]


def test_fresh_row_with_a_different_name_is_changed() -> None:
    """R-9.16: a fresh ok row whose proposed name differs from the stored one is refused changed."""
    fresh = [replace(_invoice_row(), proposed_name="Factura_F999-999.pdf")]

    with pytest.raises(Refused) as error:
        plan_message(_MESSAGE_ID, [_invoice_row()], fresh, [_PEN_ACCOUNT])

    assert error.value.reason == "changed"


def test_fresh_extra_ok_row_is_changed() -> None:
    """R-9.16: a fresh ok row with no stored counterpart is refused changed."""
    fresh = [_invoice_row(), replace(_invoice_row(), proposed_name="Factura_F002-456.pdf", file_position=1)]

    with pytest.raises(Refused) as error:
        plan_message(_MESSAGE_ID, [_invoice_row()], fresh, [_PEN_ACCOUNT])

    assert error.value.reason == "changed"


def test_no_stored_rows_is_unknown() -> None:
    """R-9.16: a message with no stored ok row is refused unknown."""
    with pytest.raises(Refused) as error:
        plan_message(_MESSAGE_ID, [], [_invoice_row()], [_PEN_ACCOUNT])

    assert error.value.reason == "unknown"


def test_duplicate_and_needs_human_rows_are_not_planned() -> None:
    """R-9.16: duplicate and needs-human rows are ignored and only the ok row becomes a plan."""
    ok = _invoice_row()
    duplicate = replace(ok, proposed_name="Factura_F002-000.pdf", status="duplicate", reason="inventory")
    needs_human = replace(
        ok,
        proposed_folder=None,
        proposed_name="att-1.pdf",
        status="needs-human",
        reason="no xml",
        issuer=None,
        file_position=None,
        doc=None,
        total=None,
        currency=None,
    )
    rows = [ok, duplicate, needs_human]

    plans = plan_message(_MESSAGE_ID, rows, rows, [_PEN_ACCOUNT])

    assert [plan.name for plan in plans] == [_NAME]


def test_invoice_book_cells_carry_issuer_doc_and_received() -> None:
    """R-9.16: an ok invoice row's book cells carry its issuer, doc and received date."""
    plans = plan_message(_MESSAGE_ID, [_invoice_row()], [_invoice_row()], [_PEN_ACCOUNT])

    book = plans[0].book
    assert book is not None
    assert (book.issuer, book.doc, book.received) == (_RUC, _DOC, _RECEIVED)


def test_pen_invoice_book_cells_put_the_total_in_column_e() -> None:
    """R-9.16: a PEN invoice fills A=sheet code, B=date, C=concept and the total in column E."""
    plans = plan_message(_MESSAGE_ID, [_invoice_row()], [_invoice_row()], [_PEN_ACCOUNT])

    assert plans[0].book is not None
    assert plans[0].book.cells() == [
        _SHEET_CODE,
        "04/11/2026",
        "(20000000001) -- F001-123",
        None,
        _TOTAL,
        None,
        None,
    ]


def test_usd_invoice_book_cells_put_the_total_in_column_g() -> None:
    """R-9.16: a USD invoice puts its total in column G and leaves column E empty."""
    row = replace(_invoice_row(), currency="USD")

    plans = plan_message(_MESSAGE_ID, [row], [row], [_PEN_ACCOUNT, _USD_ACCOUNT])

    assert plans[0].book is not None
    assert plans[0].book.cells() == [
        "BCP-USD",
        "04/11/2026",
        "(20000000001) -- F001-123",
        None,
        None,
        None,
        _TOTAL,
    ]


def test_no_account_for_the_currency_skips_the_book_row() -> None:
    """R-9.16: an invoice with no active account in its currency has no book row, skipped no book row."""
    row = replace(_invoice_row(), currency="USD")

    plans = plan_message(_MESSAGE_ID, [row], [row], [_PEN_ACCOUNT])

    assert plans[0].book is None
    assert plans[0].book_skip == "no book row"


def test_two_active_accounts_in_a_currency_give_book_cells_with_every_code() -> None:
    """R-9.16: with two active accounts in the currency the cells carry every code and no sheet code."""
    second = Account(code="IBK", name="Banco Dos", currency="PEN", sheet_code="IBK S/")
    row = _invoice_row()

    plans = plan_message(_MESSAGE_ID, [row], [row], [_PEN_ACCOUNT, second])

    book = plans[0].book
    assert book is not None
    assert (book.sheet_code, book.account_codes) == ("", (_SHEET_CODE, "IBK S/"))
    assert plans[0].book_skip == ""


def test_statement_gives_no_book_cells_and_no_skip_reason() -> None:
    """R-9.16: a statement plan has no book cells and an empty skip reason."""
    plan = plan_message(_MESSAGE_ID, [_statement_row()], [_statement_row()], [_PEN_ACCOUNT])[0]

    assert plan.book is None
    assert plan.book_skip == ""


def test_invoice_with_guias_names_them_on_the_concept() -> None:
    """R-9.16: an invoice row with guia_docs names the sorted guía numbers after its doc."""
    invoice = replace(_invoice_row(), doc="F001-1", proposed_name="Factura_F001-1.pdf")
    fresh = replace(invoice, guia_docs=("EG01-9", "EG01-5"))

    plans = plan_message(_MESSAGE_ID, [invoice], [fresh], [_PEN_ACCOUNT])

    assert plans[0].book is not None
    assert plans[0].book.concept == "(20000000001) -- F001-1, EG01-5, EG01-9"


def test_invoice_book_cells_keep_its_guia_docs() -> None:
    """R-9.16: an invoice row's book cells carry its guía numbers for a link to name them."""
    invoice = replace(_invoice_row(), doc="F001-1", proposed_name="Factura_F001-1.pdf")
    fresh = replace(invoice, guia_docs=("EG01-9", "EG01-5"))

    plans = plan_message(_MESSAGE_ID, [invoice], [fresh], [_PEN_ACCOUNT])

    assert plans[0].book is not None
    assert plans[0].book.guia_docs == ("EG01-9", "EG01-5")


def test_guia_row_has_no_book_cells_and_no_skip_reason() -> None:
    """R-9.16: a guía row is a file only: no book cells and an empty skip reason."""
    plan = plan_message(_MESSAGE_ID, [_guia_row()], [_guia_row()], [_PEN_ACCOUNT])[0]

    assert plan.book is None
    assert plan.book_skip == ""


def test_message_with_invoice_and_guia_plans_two_files_and_one_book() -> None:
    """R-9.16: a message with an invoice and its guía plans both files and only the invoice's book."""
    invoice = _invoice_row()
    stored = [invoice, _guia_row()]
    fresh = [replace(invoice, guia_docs=("EG01-5",)), _guia_row()]

    plans = plan_message(_MESSAGE_ID, stored, fresh, [_PEN_ACCOUNT])

    assert [plan.name for plan in plans] == [_NAME, "Guia_EG01-5.pdf"]
    assert [plan.book is not None for plan in plans] == [True, False]
    assert plans[0].book is not None
    assert plans[0].book.concept == "(20000000001) -- F001-123, EG01-5"
