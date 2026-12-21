"""R-E23, R-E37: the packing list made in the chat, its data Sheet and its PDF."""

from __future__ import annotations

from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path

import pypdfium2 as pdfium
import pytest
import pytest_asyncio

from integration.catalog_chat import (
    CatalogChat,
    Replies,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.expenses_fakes import FakeFolders, NewFileSheets
from integration.exports_chat import clean_exports, exports_chat  # noqa: F401  autouse once imported
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from integration.sales_chat import OPERATIONS, sales_deps, with_data_dir
from integration.test_exports_guide import _one, _operation
from invoicebot.kernel import store
from invoicebot.kernel.storage import Cell, StorageRefused
from invoicebot.kernel.text_store import StoredText, delete_text, save_text
from invoicebot.modules.exports import documents, records
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

_TAB = "Hoja 1"


@pytest_asyncio.fixture(loop_scope="session", autouse=True)
async def seller(db_pool: Pool) -> AsyncIterator[None]:
    """P4: the seller is filled; the other tests of the session see the default again."""
    async with db_pool.connection() as conn:
        await save_text(conn, StoredText("EM-304", "Empresa Ejemplo SAC", "o", await store.db_now(conn)))
    yield
    async with db_pool.connection() as conn:
        await delete_text(conn, "EM-304")


class _List:
    """An operation with a ticket, and the fakes that hold its files."""

    def __init__(self, pool: Pool, tmp_path: Path) -> None:
        self.pool = pool
        self.folders = FakeFolders(OPERATIONS)
        self.sheets = NewFileSheets()
        deps = with_data_dir(sales_deps(self.folders, self.sheets), tmp_path)
        self.chat: CatalogChat = exports_chat(pool, tmp_path, "telegram", deps=deps)
        self.id = 0
        #: The "Correcto" of the last list shown.
        self.correct = ""

    async def start(self) -> Replies:
        """Weigh the one line: the list is made."""
        self.id = await _operation(self.pool, self.chat, {"container": "ABCU1234567", "pallets": "20"})
        async with self.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO exports_documents (operation_id, ticket_kg) VALUES (%s, 22100)", (self.id,)
            )
            await conn.execute("UPDATE sales_lines SET quantity = 1000")
        await self.chat.press(f"emb_packing_{self.id}")
        return self._noting(await self.chat.send("7.5"))

    async def press(self, name: str) -> Replies:
        return self._noting(await self.chat.press(f"emb_{name}_{self.id}"))

    def _noting(self, replies: Replies) -> Replies:
        for reply in replies:
            if reply.rule_id == "EM-045":
                self.correct = reply.buttons[0].id
        return replies

    async def confirm(self) -> Replies:
        """ "Correcto" on the last list shown."""
        return await self.chat.press(self.correct)

    def made(self, method: str) -> list[tuple[object, ...]]:
        return [args for called, args in self.folders.calls if called == method]

    def files(self) -> dict[str, bytes]:
        [(folder_id, _)] = self.made("create_spreadsheet")
        return self.folders.files_in(str(folder_id))

    def printed(self, name: str = "COT-2027-001_packing_list.pdf") -> str:
        return pdfium.PdfDocument(self.files()[name])[0].get_textpage().get_text_bounded()

    def row(self, name: str) -> list[Cell]:
        [rows] = self.sheets.grid.values()
        return next(row for row in rows.values() if row and row[0] == name)

    async def names(self) -> list[str]:
        async with self.pool.connection() as conn:
            return [file.name for file in await records.files_of(conn, self.id)]


async def test_the_first_list_makes_one_sheet_and_one_pdf(db_pool: Pool, tmp_path: Path) -> None:
    """R-E23: both files in 4_Documentos, and EM-045 with their links."""
    packing = _List(db_pool, tmp_path)

    shown = _one(await packing.start(), "EM-045")

    assert sorted(packing.files()) == ["COT-2027-001_packing_list.pdf", "COT-2027-001_packing_list_datos"]
    assert "Packing list (20 pallets)" in shown.text
    assert "bruto 22,100" in shown.text
    assert "https://docs.google.com/spreadsheets/d/" in shown.text
    assert "https://drive.google.com/file/d/" in shown.text
    assert "⚠" not in shown.text
    assert [b.title for b in shown.buttons] == ["Correcto", "Nuevo PDF", "Corregir", "Volver"]
    assert "Empresa Ejemplo SAC" in packing.printed()
    assert "ABCU1234567" in packing.printed()


async def test_nuevo_pdf_prints_an_edit_made_in_the_sheet(db_pool: Pool, tmp_path: Path) -> None:
    """R-E37: the Sheet is read again, and the same PDF replaced."""
    packing = _List(db_pool, tmp_path)
    await packing.start()
    packing.row("Observaciones")[1] = "Carga revisada"

    _one(await packing.press("repdf"), "EM-045")

    assert "Carga revisada" in packing.printed()
    assert await packing.names() == ["COT-2027-001_packing_list.pdf"]


async def test_nuevo_pdf_after_the_sheet_went_to_the_bin_makes_a_new_sheet(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E37: a Sheet in the Drive bin is not an error; the list is made again from the weights."""
    packing = _List(db_pool, tmp_path)
    await packing.start()
    async with db_pool.connection() as conn:
        sheet_id = (await documents.get(conn, packing.id)).packing_sheet_id
    assert sheet_id is not None
    packing.folders.facts[sheet_id] = None  # the bin: look finds nothing

    shown = _one(await packing.press("repdf"), "EM-045")

    assert len(packing.made("create_spreadsheet")) == 2
    assert "https://docs.google.com/spreadsheets/d/" in shown.text


async def test_nuevo_pdf_after_the_sheet_was_deleted_for_good_makes_a_new_sheet(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E37: Drive refusing the Sheet (emptied bin, access lost) is as gone as a binned one."""
    packing = _List(db_pool, tmp_path)
    await packing.start()
    packing.folders.fail("look", times=2, error=StorageRefused)

    _one(await packing.press("repdf"), "EM-045")

    assert len(packing.made("create_spreadsheet")) == 2


async def test_nuevo_pdf_while_drive_cannot_answer_says_so_and_makes_no_sheet(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E23: EM-064, not EM-083; nothing is made until Drive answers."""
    packing = _List(db_pool, tmp_path)
    await packing.start()
    packing.folders.fail("look", times=2)

    _one(await packing.press("repdf"), "EM-064")

    assert len(packing.made("create_spreadsheet")) == 1


async def test_a_bad_cell_keeps_the_old_pdf(db_pool: Pool, tmp_path: Path) -> None:
    """R-E37: EM-083 names the cell and nothing is drawn."""
    packing = _List(db_pool, tmp_path)
    await packing.start()
    before = packing.files()
    packing.row("Línea")[1] = "muchas"

    refused = _one(await packing.press("repdf"), "EM-083")

    assert "Línea: Cantidad" in refused.text
    assert packing.files() == before


async def test_a_typed_total_that_differs_is_warned_and_printed(db_pool: Pool, tmp_path: Path) -> None:
    """R-E37: EM-084."""
    packing = _List(db_pool, tmp_path)
    await packing.start()
    packing.row("Peso bruto total (kg)")[1] = Decimal(23000)

    shown = _one(await packing.press("repdf"), "EM-045")

    assert "El bruto total (23,000 kg) no es la suma de las líneas (22,100 kg)" in shown.text
    assert "bruto 23,000" in shown.text


@pytest.mark.parametrize("method", ["create_spreadsheet", "ensure_folder", "put_file"])
async def test_a_retry_after_drive_failed_makes_no_second_file(
    db_pool: Pool, tmp_path: Path, method: str
) -> None:
    """R-E23: EM-064, then "Nuevo PDF" makes the one Sheet and the one PDF."""
    packing = _List(db_pool, tmp_path)
    packing.folders.fail(method)

    _one(await packing.start(), "EM-064")
    _one(await packing.press("repdf"), "EM-045")

    assert await packing.names() == ["COT-2027-001_packing_list.pdf"]
    assert len(set(packing.made("create_spreadsheet"))) == 1


async def test_a_retry_after_the_sheet_could_not_be_filled_one_sheet_in_the_end(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E23: a Sheet made but not filled is the one the retry fills."""
    packing = _List(db_pool, tmp_path)
    packing.sheets.fail("replace_tab")

    _one(await packing.start(), "EM-064")
    _one(await packing.press("repdf"), "EM-045")

    assert await packing.names() == ["COT-2027-001_packing_list.pdf"]
    assert len(set(packing.made("create_spreadsheet"))) == 1
    assert len(packing.sheets.grid) == 1


async def test_a_sent_list_is_kept_and_the_next_is_numbered(db_pool: Pool, tmp_path: Path) -> None:
    """R-E23: what was sent stays as it was."""
    packing = _List(db_pool, tmp_path)
    await packing.start()
    sent = packing.files()["COT-2027-001_packing_list.pdf"]
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE exports_documents SET sent_at = now()")
    packing.row("Observaciones")[1] = "Otra"

    await packing.press("repdf")
    await packing.press("repdf")

    assert await packing.names() == ["COT-2027-001_packing_list.pdf", "COT-2027-001_packing_list_2.pdf"]
    assert packing.files()["COT-2027-001_packing_list.pdf"] == sent


async def test_corregir_keeps_an_edited_word(db_pool: Pool, tmp_path: Path) -> None:
    """R-E37: only the lines and the gross total are written again."""
    packing = _List(db_pool, tmp_path)
    await packing.start()
    packing.row("Título")[1] = "Lista de empaque"

    await packing.press("reweigh")
    _one(await packing.chat.send("8"), "EM-045")

    assert packing.row("Título")[1] == "Lista de empaque"
    assert packing.row("Línea")[3] == Decimal(8)
    assert "Lista de empaque" in packing.printed()


async def test_correcto_records_the_list(db_pool: Pool, tmp_path: Path) -> None:
    """R-E23: the person's yes is kept."""
    packing = _List(db_pool, tmp_path)
    await packing.start()

    _one(await packing.confirm(), "EM-011")

    async with db_pool.connection() as conn:
        assert (await documents.get(conn, packing.id)).packing_list_at is not None


async def test_without_the_seller_the_sheet_is_made_and_the_pdf_waits(db_pool: Pool, tmp_path: Path) -> None:
    """R-E37, P4: the seller may not be "-"."""
    async with db_pool.connection() as conn:
        await delete_text(conn, "EM-304")
    packing = _List(db_pool, tmp_path)

    refused = _one(await packing.start(), "EM-083")

    assert "Vendedor" in refused.text
    packing.row("Vendedor")[1] = "Empresa Ejemplo SAC"
    _one(await packing.press("repdf"), "EM-045")


async def test_a_new_ticket_weight_rewrites_the_lines_and_the_old_correcto_does_nothing(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E23, R-E37: the same weight keeps what was typed; another one writes the lines again."""
    packing = _List(db_pool, tmp_path)
    await packing.start()
    packing.row("Observaciones")[1] = "Carga revisada"
    first = packing.correct
    await packing.press("reticket")
    await packing.chat.send("21000")

    async with db_pool.connection() as conn:
        noted = await documents.get(conn, packing.id)
    assert (noted.packing_stale, noted.packing_printed_at) == (True, None)
    await packing.chat.press(first)
    async with db_pool.connection() as conn:
        assert (await documents.get(conn, packing.id)).packing_list_at is None

    shown = _one(await packing.press("packing"), "EM-045")

    assert "bruto 21,000" in shown.text
    assert "Carga revisada" in packing.printed()


async def test_a_list_follows_the_saved_look(db_pool: Pool, tmp_path: Path) -> None:
    """R-E49: a saved choice counts for the lists made after it."""
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_settings (key, value, changed_by, changed_at) "
            "VALUES ('exports.packing_font', '\"times\"', 'o', now())"
        )
    packing = _List(db_pool, tmp_path)
    try:
        await packing.start()
    finally:
        async with db_pool.connection() as conn:
            await conn.execute("DELETE FROM k_settings WHERE key = 'exports.packing_font'")

    pdf = packing.files()["COT-2027-001_packing_list.pdf"]
    assert b"LiberationSerif" in pdf
    assert b"Carlito" not in pdf


async def test_the_net_weight_ask_ends_in_volver_to_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: EM-043 ends in "Volver", which opens the card with the focus closed."""
    packing = _List(db_pool, tmp_path)
    packing.id = await _operation(db_pool, packing.chat, {"container": "ABCU1234567", "pallets": "20"})
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO exports_documents (operation_id, ticket_kg) VALUES (%s, 22100)",
            (packing.id,),
        )
        await conn.execute("UPDATE sales_lines SET quantity = 1000")

    asked = _one(await packing.chat.press(f"emb_packing_{packing.id}"), "EM-043")

    assert asked.buttons[-1].id == f"emb_back_{packing.id}"
    assert asked.buttons[-1].title == "Volver"
    card = _one(await packing.chat.press(asked.buttons[-1].id), "EM-011")
    assert "COT-2027-001" in card.text
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_focus")
        assert await cur.fetchone() == (0,)


async def test_a_stale_volver_leaves_another_operations_question_open(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: a stale "Volver" of another operation shows its card and leaves the open question."""
    packing = _List(db_pool, tmp_path)
    first = await _operation(db_pool, packing.chat, {"container": "ABCU1234567", "pallets": "20"})
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE sales_quotes SET number = 'COT-2027-000' WHERE number = 'COT-2027-001'")
        await conn.execute("UPDATE catalog_parties SET ruc = '20000000002' WHERE ruc = '20000000001'")
        await conn.execute("UPDATE catalog_categories SET name = 'Aguas' WHERE name = 'Bebidas'")
    second = await _operation(db_pool, packing.chat, {"container": "ABCU1234568", "pallets": "10"})
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO exports_documents (operation_id, ticket_kg) VALUES (%s, 22100)",
            (second,),
        )
        await conn.execute("UPDATE sales_lines SET quantity = 1000")

    asked = _one(await packing.chat.press(f"emb_packing_{second}"), "EM-043")
    assert asked.buttons[-1].id == f"emb_back_{second}"
    card = _one(await packing.chat.press(f"emb_back_{first}"), "EM-011")
    assert any(b.id == f"emb_files_{first}" for b in card.buttons)
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_focus")
        assert await cur.fetchone() == (1,)


async def test_the_packing_error_result_ends_in_volver_to_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: EM-083 ends in "Volver", which opens the card with the focus closed."""
    packing = _List(db_pool, tmp_path)
    await packing.start()
    packing.row("Línea")[1] = "muchas"

    refused = _one(await packing.press("repdf"), "EM-083")

    assert refused.buttons[-1].id == f"emb_back_{packing.id}"
    assert refused.buttons[-1].title == "Volver"
    card = _one(await packing.chat.press(refused.buttons[-1].id), "EM-011")
    assert "COT-2027-001" in card.text
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_focus")
        assert await cur.fetchone() == (0,)
