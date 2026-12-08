"""Correcting an export invoice with a credit note (R-E25), against real Postgres."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from integration.catalog_chat import (
    CatalogChat,
    Replies,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.exports_chat import clean_exports  # noqa: F401  autouse once imported
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from integration.test_exports_guide import _one
from integration.test_exports_invoice_chat import _PDF, _XML, _noted, _ready, _upload
from invoicebot.kernel.files import FileText
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

_NOTE = b"%PDF-1.4 note"


async def _invoiced(pool: Pool, tmp_path: Path) -> tuple[CatalogChat, dict[bytes, FileText], int, FileText]:
    """An operation whose matching invoice E001-12 was accepted."""
    chat, files, operation_id, matching = await _ready(pool, tmp_path)
    files[_XML] = matching
    _one(await _upload(chat, operation_id, _XML), "EM-048")
    return chat, files, operation_id, matching


async def _correct(chat: CatalogChat, operation_id: int) -> Replies:
    _one(await chat.press(f"emb_correct_{operation_id}"), "EM-050")
    return await chat.send_file("nota.pdf", "application/pdf", _NOTE)


def _note(total: Decimal | None) -> FileText:
    stated = "" if total is None else f"\nImporte Total : {total:,.2f}"
    return FileText(f"NOTA DE CREDITO E001-3\nDocumento que modifica: E001-12{stated}")


async def test_a_note_and_a_new_invoice_that_add_up_are_accepted(db_pool: Pool, tmp_path: Path) -> None:
    """R-E25: invoices less notes equal the proforma total."""
    chat, files, operation_id, matching = await _invoiced(db_pool, tmp_path)
    files[_NOTE] = _note(matching.stated_total)

    asked = _one(await _correct(chat, operation_id), "EM-051")
    assert (await _noted(db_pool, operation_id)).invoice_ok_at is None
    _one(await chat.press(asked.buttons[0].id), "EM-017")
    files[_XML] = replace(matching, doc="E001-13")
    said = _one(await chat.send_file("f.xml", "application/xml", _XML), "EM-052")

    assert said.text.endswith("Coincide")
    assert (await _noted(db_pool, operation_id)).invoice_ok_at is not None


async def test_a_new_invoice_that_does_not_add_up_is_not(db_pool: Pool, tmp_path: Path) -> None:
    """R-E25: the verdict says so and the step stays open."""
    chat, files, operation_id, matching = await _invoiced(db_pool, tmp_path)
    files[_NOTE] = _note(matching.stated_total)
    _one(await _correct(chat, operation_id), "EM-051")
    files[_XML] = replace(matching, doc="E001-13", stated_total=Decimal("1.00"))

    said = _one(await _upload(chat, operation_id, _XML), "EM-052")

    assert said.text.endswith("No coincide")
    assert (await _noted(db_pool, operation_id)).invoice_ok_at is None


async def test_a_note_with_no_new_invoice_is_summed(db_pool: Pool, tmp_path: Path) -> None:
    """R-E25: "No" says what is left."""
    chat, files, operation_id, matching = await _invoiced(db_pool, tmp_path)
    files[_NOTE] = _note(matching.stated_total)
    asked = _one(await _correct(chat, operation_id), "EM-051")

    said = _one(await chat.press(asked.buttons[1].id), "EM-052")

    assert "0.00" in said.text
    assert said.text.endswith("No coincide")


async def test_an_unread_total_is_asked(db_pool: Pool, tmp_path: Path) -> None:
    """R-E25: EM-067 until an amount is typed."""
    chat, files, operation_id, matching = await _invoiced(db_pool, tmp_path)
    files[_NOTE] = _note(None)

    _one(await _correct(chat, operation_id), "EM-067")
    _one(await chat.send("nada"), "EM-066")
    asked = _one(await chat.send(f"{matching.stated_total:,.2f}"), "EM-051")

    assert "0.00" in _one(await chat.press(asked.buttons[1].id), "EM-052").text


async def test_an_unread_note_asks_its_number_first(db_pool: Pool, tmp_path: Path) -> None:
    """R-E25: the number, then the total."""
    chat, files, operation_id, _ = await _invoiced(db_pool, tmp_path)
    files[_NOTE] = FileText("")

    _one(await _correct(chat, operation_id), "EM-065")
    _one(await chat.send("E001-3"), "EM-067")
    _one(await chat.send("10"), "EM-051")


async def test_an_old_accept_does_nothing_after_a_note(db_pool: Pool, tmp_path: Path) -> None:
    """R-E24, R-E25: "Está bien" of an invoice that a note corrects is stale."""
    chat, files, operation_id, matching = await _ready(db_pool, tmp_path)
    files[_PDF] = FileText("")
    wrong = _one(await _upload(chat, operation_id, _PDF), "EM-049")
    files[_NOTE] = _note(matching.stated_total)
    _one(await chat.press(wrong.buttons[0].id), "EM-050")
    await chat.send_file("nota.pdf", "application/pdf", _NOTE)

    await chat.press(wrong.buttons[2].id)

    assert (await _noted(db_pool, operation_id)).invoice_ok_at is None


async def test_mas_offers_the_correction_once_there_is_an_invoice(db_pool: Pool, tmp_path: Path) -> None:
    """R-E25: "Corregir factura" applies only to an invoice."""
    chat, files, operation_id, matching = await _ready(db_pool, tmp_path)
    [before] = await chat.press(f"emb_more_{operation_id}")
    files[_XML] = matching
    await _upload(chat, operation_id, _XML)
    [after] = await chat.press(f"emb_more_{operation_id}")

    assert "Corregir factura" not in [b.title for b in before.buttons]
    assert "Corregir factura" in [b.title for b in after.buttons]
