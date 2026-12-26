"""The export invoice in the chat (R-E24), against real Postgres."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from integration.catalog_chat import (
    CatalogChat,
    Replies,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.expenses_fakes import FakeReader, NewFileSheets
from integration.exports_chat import clean_exports, exports_chat  # noqa: F401  autouse once imported
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from integration.sales_chat import sales_deps, with_data_dir
from integration.test_exports_guide import _SEALS, _UNIT, _one, _operation
from invoicebot.kernel.files import FileText, InvoiceLine
from invoicebot.modules.exports import documents, records
from invoicebot.modules.sales import api as sales_api
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

_XML = b"<Invoice/>"
_PDF = b"%PDF-1.4 invoice"
_TAX_ID = "12-3456789"


async def _ready(
    pool: Pool, tmp_path: Path, exports: dict[str, str] | None = None
) -> tuple[CatalogChat, dict[bytes, FileText], int, FileText]:
    """The admin's chat, what the reader will say, an operation and the XML that matches its proforma."""
    files: dict[bytes, FileText] = {}
    reader = FakeReader(files)
    deps = replace(with_data_dir(sales_deps(sheet=NewFileSheets()), tmp_path), reader=reader)
    chat = exports_chat(pool, tmp_path, "telegram", deps=deps)
    if exports:
        chat.erp_modules = {**chat.erp_modules, "exports": exports}
    operation_id = await _operation(pool, chat, _UNIT | _SEALS)
    return chat, files, operation_id, await _matching(pool, operation_id)


async def _matching(pool: Pool, operation_id: int) -> FileText:
    """Give the customer a tax id and return the XML that matches the proforma."""
    async with pool.connection() as conn:
        operation = await records.get_operation(conn, operation_id)
        assert operation is not None
        await conn.execute(
            "UPDATE catalog_parties SET tax_id = %s WHERE id = %s", (_TAX_ID, operation.customer_id)
        )
        sale = await sales_api.sale(conn, operation.quote_id)
        assert sale is not None
        assert sale.agreed_version is not None
        lines = await sales_api.sale_lines(conn, sale.id, sale.agreed_version)
        [total] = [v.total for v in await sales_api.sale_versions(conn, sale.id)]
    return FileText(
        "",
        doc="E001-12",
        buyer=_TAX_ID,
        stated_total=total,
        stated_currency=sale.currency,
        lines=tuple(
            InvoiceLine(line.text, line.quantity, sales_api.line_amount(line.quantity, line.price))
            for line in lines
            if line.price is not None
        ),
    )


async def _upload(chat: CatalogChat, operation_id: int, data: bytes) -> Replies:
    _one(await chat.press(f"emb_kind_{operation_id}_invoice"), "EM-017")
    name, mime = ("f.xml", "application/xml") if data == _XML else ("f.pdf", "application/pdf")
    return await chat.send_file(name, mime, data)


async def _noted(pool: Pool, operation_id: int) -> documents.Documents:
    async with pool.connection() as conn:
        return await documents.get(conn, operation_id)


async def _invoices(pool: Pool, operation_id: int) -> list[records.File]:
    async with pool.connection() as conn:
        return [f for f in await records.files_of(conn, operation_id) if f.kind == "invoice"]


async def test_the_data_to_type_in_sol_is_shown(db_pool: Pool, tmp_path: Path) -> None:
    """R-E24: EM-047 with the customer, the lines, the observation and "Subir factura"."""
    chat, _, operation_id, matching = await _ready(db_pool, tmp_path)

    data = _one(await chat.press(f"emb_invoice_{operation_id}"), "EM-047")

    [first, *_] = matching.lines
    for part in (_TAX_ID, first.description, "IGV 0.00", "CAJAS -- FOB CALLAO", "Forma de pago: Contado"):
        assert part in data.text
    assert [b.title for b in data.buttons] == ["Subir factura", "Volver"]


async def test_the_typed_data_takes_the_configured_terms(db_pool: Pool, tmp_path: Path) -> None:
    """R-E24: ``incoterm``, ``loading_port`` and ``payment_terms`` are what EM-047 says."""
    section = {"incoterm": "CIF", "loading_port": "PAITA", "payment_terms": "Crédito"}
    chat, _, operation_id, _ = await _ready(db_pool, tmp_path, section)

    data = _one(await chat.press(f"emb_invoice_{operation_id}"), "EM-047")

    assert "CAJAS -- CIF PAITA" in data.text
    assert "Forma de pago: Crédito" in data.text


async def test_a_matching_xml_is_accepted(db_pool: Pool, tmp_path: Path) -> None:
    """R-E24: all ``✓`` gives EM-048, and the number and total are kept with the file."""
    chat, files, operation_id, matching = await _ready(db_pool, tmp_path)
    files[_XML] = matching

    done = _one(await _upload(chat, operation_id, _XML), "EM-048")

    assert "E001-12 leída" in done.text
    assert (await _noted(db_pool, operation_id)).invoice_ok_at is not None
    [filed] = await _invoices(db_pool, operation_id)
    assert (filed.doc, filed.total) == ("E001-12", matching.stated_total)
    assert filed.name.endswith("_Factura_E001-12.xml"), filed.name


async def test_an_unread_number_is_asked(db_pool: Pool, tmp_path: Path) -> None:
    """R-E24: EM-065 until a number is typed."""
    chat, files, operation_id, matching = await _ready(db_pool, tmp_path)
    files[_XML] = replace(matching, doc=None)

    _one(await _upload(chat, operation_id, _XML), "EM-065")
    _one(await chat.send("?"), "EM-066")
    done = _one(await chat.send("e001-13"), "EM-048")

    assert "E001-13" in done.text
    assert [f.doc for f in await _invoices(db_pool, operation_id)] == ["E001-13"]


async def test_the_admin_may_accept_an_unread_photo(db_pool: Pool, tmp_path: Path) -> None:
    """R-E24, R-E2: ``?`` is EM-049; "Está bien" accepts it and asks the number."""
    chat, files, operation_id, _ = await _ready(db_pool, tmp_path)
    files[_PDF] = FileText("")

    asked = _one(await _upload(chat, operation_id, _PDF), "EM-049")
    assert "no lo pude leer" in asked.text
    assert [b.title for b in asked.buttons] == ["Nota de crédito", "Subir otro", "Está bien", "Volver"]
    assert (await _noted(db_pool, operation_id)).invoice_ok_at is None
    _one(await chat.press(asked.buttons[2].id), "EM-065")

    noted = await _noted(db_pool, operation_id)
    assert noted.invoice_ok_at is not None
    assert noted.invoice_ok_by is not None


async def test_a_stale_accept_does_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-E24: "Está bien" answers only the newest invoice."""
    chat, files, operation_id, _ = await _ready(db_pool, tmp_path)
    files[_PDF] = FileText("")
    first = _one(await _upload(chat, operation_id, _PDF), "EM-049")
    _one(await _upload(chat, operation_id, _PDF), "EM-049")

    _one(await chat.press(first.buttons[2].id), "EM-011")

    assert (await _noted(db_pool, operation_id)).invoice_ok_at is None


async def test_only_the_admin_may_accept(db_pool: Pool, tmp_path: Path) -> None:
    """R-E2: a holder of ``embarques`` is not offered "Está bien" and cannot press it."""
    _admin, files, operation_id, _ = await _ready(db_pool, tmp_path)
    files[_PDF] = FileText("")
    deps = replace(with_data_dir(sales_deps(sheet=NewFileSheets()), tmp_path), reader=FakeReader(files))
    chat = exports_chat(db_pool, tmp_path, "telegram", sender="daniel", deps=deps)
    await chat.ready()
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_grants (profile_id, area, granted_by, granted_at) "
            "VALUES ('daniel', 'embarques', 'o', now())"
        )

    asked = _one(await _upload(chat, operation_id, _PDF), "EM-049")
    [filed] = await _invoices(db_pool, operation_id)
    await chat.press(f"emb_invoiceok_{operation_id}_{filed.id}")

    assert [b.title for b in asked.buttons] == ["Nota de crédito", "Subir otro", "Volver"]
    assert (await _noted(db_pool, operation_id)).invoice_ok_at is None


async def test_a_wrong_invoice_undoes_an_accepted_one(db_pool: Pool, tmp_path: Path) -> None:
    """R-E24: the newest invoice is the one that counts."""
    chat, files, operation_id, matching = await _ready(db_pool, tmp_path)
    files[_XML] = matching
    _one(await _upload(chat, operation_id, _XML), "EM-048")
    files[_XML] = replace(matching, stated_currency="PEN")

    wrong = _one(await _upload(chat, operation_id, _XML), "EM-049")

    assert "✗ Moneda" in wrong.text
    assert (await _noted(db_pool, operation_id)).invoice_ok_at is None


async def test_a_number_typed_for_a_replaced_invoice_is_not_taken(db_pool: Pool, tmp_path: Path) -> None:
    """R-E24: another invoice was filed while EM-065 waited."""
    chat, files, operation_id, matching = await _ready(db_pool, tmp_path)
    files[_XML] = replace(matching, doc=None)
    _one(await _upload(chat, operation_id, _XML), "EM-065")
    async with db_pool.connection() as conn:  # another person's upload
        await conn.execute(
            "INSERT INTO exports_files (operation_id, kind, file_id, name, added_by)"
            " SELECT operation_id, kind, 'newer', 'newer.pdf', added_by FROM exports_files"
            " WHERE kind = 'invoice'"
        )

    _one(await chat.send("E001-13"), "EM-011")

    assert [f.doc for f in await _invoices(db_pool, operation_id)] == [None, None]


async def test_the_invoice_data_ends_in_volver_to_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: EM-047 ends in "Volver", which opens the card with the focus closed."""
    chat, _, operation_id, _ = await _ready(db_pool, tmp_path)

    data = _one(await chat.press(f"emb_invoice_{operation_id}"), "EM-047")

    assert data.buttons[-1].id == f"emb_back_{operation_id}"
    assert data.buttons[-1].title == "Volver"
    card = _one(await chat.press(data.buttons[-1].id), "EM-011")
    assert "COT-2027-001" in card.text
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_focus")
        assert await cur.fetchone() == (0,)


async def test_the_wrong_invoice_result_ends_in_volver_to_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: EM-049 ends in "Volver", which opens the card with the focus closed."""
    chat, files, operation_id, _ = await _ready(db_pool, tmp_path)
    files[_PDF] = FileText("")

    asked = _one(await _upload(chat, operation_id, _PDF), "EM-049")

    assert asked.buttons[-1].id == f"emb_back_{operation_id}"
    assert asked.buttons[-1].title == "Volver"
    card = _one(await chat.press(asked.buttons[-1].id), "EM-011")
    assert "COT-2027-001" in card.text
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_focus")
        assert await cur.fetchone() == (0,)


async def test_a_second_accept_changes_nothing_more(db_pool: Pool, tmp_path: Path) -> None:
    """R-E24: "Está bien" pressed twice accepts once; the second finds the invoice already standing."""
    chat, files, operation_id, _ = await _ready(db_pool, tmp_path)
    files[_PDF] = FileText("")
    asked = _one(await _upload(chat, operation_id, _PDF), "EM-049")
    await chat.press(asked.buttons[2].id)
    await chat.send("e001-13")
    first = await _noted(db_pool, operation_id)

    again = await chat.press(asked.buttons[2].id)

    assert "EM-048" not in [r.rule_id for r in again]
    assert "K-001" not in [r.rule_id for r in again]
    second = await _noted(db_pool, operation_id)
    assert (second.invoice_ok_at, second.invoice_ok_by) == (first.invoice_ok_at, first.invoice_ok_by)
    assert [f.doc for f in await _invoices(db_pool, operation_id)] == ["E001-13"]


@pytest.mark.parametrize("typed", ["", "   ", "?", "E0", "E001-" + "9" * 40, "٣٣٣", "E001-12😀", "x" * 2000])
async def test_a_typed_number_that_is_not_one_is_asked_again_and_keeps_nothing(
    db_pool: Pool, tmp_path: Path, typed: str
) -> None:
    """R-E24, R-E25, EM-066: empty, oversized or wrong-script text leaves the question open."""
    chat, files, operation_id, matching = await _ready(db_pool, tmp_path)
    files[_XML] = replace(matching, doc=None)
    _one(await _upload(chat, operation_id, _XML), "EM-065")

    replies = await chat.send(typed)

    assert "K-001" not in [r.rule_id for r in replies]
    assert "EM-048" not in [r.rule_id for r in replies]
    assert [f.doc for f in await _invoices(db_pool, operation_id)] == [None]
    _one(await chat.send("e001-13"), "EM-048")
    assert [f.doc for f in await _invoices(db_pool, operation_id)] == ["E001-13"]


async def test_a_full_width_number_is_read_as_the_plain_one(db_pool: Pool, tmp_path: Path) -> None:
    """R-E24, EM-048: full-width letters and digits are folded to plain ones."""
    chat, files, operation_id, matching = await _ready(db_pool, tmp_path)
    files[_XML] = replace(matching, doc=None)
    _one(await _upload(chat, operation_id, _XML), "EM-065")

    _one(await chat.send("ｅ００１-１２"), "EM-048")

    assert [f.doc for f in await _invoices(db_pool, operation_id)] == ["E001-12"]
