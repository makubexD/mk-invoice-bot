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
from integration.expenses_fakes import FakeReader, NewFileSheets
from integration.exports_chat import (
    clean_exports,  # noqa: F401  autouse once imported
    exports_chat,
)
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from integration.sales_chat import sales_deps, with_data_dir
from integration.test_exports_guide import _one
from integration.test_exports_invoice_chat import _PDF, _XML, _noted, _ready, _upload
from invoicebot.kernel.files import FileText
from invoicebot.kernel.store import By, db_now
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.exports import records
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
    async with db_pool.connection() as conn:
        filed = [f.name for f in await records.files_of(conn, operation_id) if f.kind == "credit_note"]
    assert [name.endswith("_E001-3.pdf") for name in filed] == [True], filed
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


async def test_a_total_typed_after_the_file_was_read_meanwhile_is_not_applied(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E25: the question is about a file that has its total since; the typed number goes nowhere."""
    chat, files, operation_id, _ = await _invoiced(db_pool, tmp_path)
    files[_NOTE] = _note(None)
    _one(await _correct(chat, operation_id), "EM-067")
    async with db_pool.connection() as conn:
        [note] = [f for f in await records.files_of(conn, operation_id) if f.kind != "invoice"]
        await records.set_read(conn, By("x", await db_now(conn)), note.id, None, Decimal("25.00"))

    replies = await chat.send("999")

    assert "EM-066" not in [sent.rule_id for sent in replies]
    async with db_pool.connection() as conn:
        [note] = [f for f in await records.files_of(conn, operation_id) if f.kind != "invoice"]
    assert note.total == Decimal("25.00")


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


async def _holder(pool: Pool, tmp_path: Path, deps: ModuleDeps | None = None) -> CatalogChat:
    """Someone with `embarques` and not the admin."""
    other = exports_chat(pool, tmp_path, "telegram", sender="daniel", deps=deps)
    await other.ready()
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_grants (profile_id, area, granted_by, granted_at) "
            "VALUES ('daniel', 'embarques', 'o', now())"
        )
    return other


async def _unread_note(pool: Pool, tmp_path: Path) -> tuple[CatalogChat, int, str]:
    """A note whose total was not read, and the amount that makes a second invoice add up."""
    chat, files, operation_id, matching = await _invoiced(pool, tmp_path)
    files[_XML] = replace(matching, doc="E001-13")
    await _upload(chat, operation_id, _XML)
    files[_NOTE] = _note(None)
    _one(await _correct(chat, operation_id), "EM-067")
    return chat, operation_id, f"{matching.stated_total:,.2f}"


async def test_a_total_typed_by_a_holder_waits_for_the_admin(db_pool: Pool, tmp_path: Path) -> None:
    """R-E2, R-E25: the sum matches, the step stays open until the admin confirms from the card."""
    chat, operation_id, amount = await _unread_note(db_pool, tmp_path)
    other = await _holder(db_pool, tmp_path)
    _one(await other.press(f"emb_nonew_{operation_id}"), "EM-067")

    asked = _one(await other.send(amount), "EM-051")
    waits = _one(await other.press(asked.buttons[1].id), "EM-068")

    assert [b.title for b in waits.buttons] == ["Volver"]
    assert (await _noted(db_pool, operation_id)).invoice_ok_at is None
    card = _one(await chat.press(f"emb_open_{operation_id}"), "EM-011")
    assert card.buttons[0].title == "Confirmar importes"
    shown = _one(await chat.press(card.buttons[0].id), "EM-068")
    await other.press(shown.buttons[0].id)
    assert (await _noted(db_pool, operation_id)).invoice_ok_at is None

    said = _one(await chat.press(shown.buttons[0].id), "EM-052")

    assert said.text.endswith("Coincide")
    noted = await _noted(db_pool, operation_id)
    assert noted.invoice_ok_at is not None
    assert noted.invoice_ok_by != "daniel"


async def test_a_total_the_admin_types_settles_at_once(db_pool: Pool, tmp_path: Path) -> None:
    """R-E25: nothing to confirm."""
    chat, operation_id, amount = await _unread_note(db_pool, tmp_path)
    asked = _one(await chat.send(amount), "EM-051")

    said = _one(await chat.press(asked.buttons[1].id), "EM-052")

    assert said.text.endswith("Coincide")
    assert (await _noted(db_pool, operation_id)).invoice_ok_at is not None


async def test_a_typed_total_that_does_not_add_up_says_so(db_pool: Pool, tmp_path: Path) -> None:
    """R-E25: nothing to confirm while the sum is wrong."""
    chat, operation_id, _ = await _unread_note(db_pool, tmp_path)
    other = await _holder(db_pool, tmp_path)
    await other.press(f"emb_nonew_{operation_id}")

    asked = _one(await other.send("1.00"), "EM-051")
    said = _one(await other.press(asked.buttons[1].id), "EM-052")

    assert said.text.endswith("No coincide")
    card = _one(await chat.press(f"emb_open_{operation_id}"), "EM-011")
    assert "Confirmar importes" not in [b.title for b in card.buttons]


async def test_a_number_typed_by_a_holder_waits_too(db_pool: Pool, tmp_path: Path) -> None:
    """R-E25: a typed number that repeats another's changes the sum, so it settles nothing."""
    chat, files, operation_id, matching = await _invoiced(db_pool, tmp_path)
    files[_NOTE] = FileText(f"NOTA DE CREDITO\nImporte Total : {matching.stated_total:,.2f}")
    _one(await _correct(chat, operation_id), "EM-065")
    files[_XML] = replace(matching, doc="E001-13")
    await _upload(chat, operation_id, _XML)
    other = await _holder(db_pool, tmp_path)
    _one(await other.press(f"emb_nonew_{operation_id}"), "EM-065")

    _one(await other.send("E001-3"), "EM-068")

    assert (await _noted(db_pool, operation_id)).invoice_ok_at is None


async def test_a_number_asked_after_a_passing_check_waits_for_the_admin(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E25, question 46: a holder's typed number does not close the step; the admin confirms it."""
    chat, files, operation_id, matching = await _ready(db_pool, tmp_path)
    files[_XML] = replace(matching, doc=None)
    reading = replace(with_data_dir(sales_deps(sheet=NewFileSheets()), tmp_path), reader=FakeReader(files))
    other = await _holder(db_pool, tmp_path, reading)
    _one(await _upload(other, operation_id, _XML), "EM-065")

    waits = _one(await other.send("e001-13"), "EM-068")

    assert [b.title for b in waits.buttons] == ["Volver"]
    assert (await _noted(db_pool, operation_id)).invoice_ok_at is None
    card = _one(await chat.press(f"emb_open_{operation_id}"), "EM-011")
    assert card.buttons[0].title == "Confirmar importes"
    shown = _one(await chat.press(card.buttons[0].id), "EM-068")
    _one(await chat.press(shown.buttons[0].id), "EM-052")
    assert (await _noted(db_pool, operation_id)).invoice_ok_at is not None


async def test_a_confirm_is_stale_once_another_file_arrives(db_pool: Pool, tmp_path: Path) -> None:
    """R-E25: the admin confirms what was shown, nothing filed after it."""
    chat, operation_id, amount = await _unread_note(db_pool, tmp_path)
    other = await _holder(db_pool, tmp_path)
    await other.press(f"emb_nonew_{operation_id}")
    asked = _one(await other.send(amount), "EM-051")
    await other.press(asked.buttons[1].id)
    shown = _one(await chat.press(f"emb_totals_{operation_id}"), "EM-068")
    await _correct(chat, operation_id)

    await chat.press(shown.buttons[0].id)

    assert (await _noted(db_pool, operation_id)).invoice_ok_at is None
