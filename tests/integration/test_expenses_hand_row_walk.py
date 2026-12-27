"""R-G70 to R-G73: one walk per real case of "Fila pendiente"; each ends on the sheet and the sync."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from integration.catalog_chat import CatalogChat, clean_catalog_chat  # noqa: F401  autouse once imported
from integration.expenses_fakes import FakeFolders, FakeSheet
from integration.test_expenses_hand_rewrite import (
    BOOK,
    HAND,
    PDF,
    Pool,
    _clean,  # noqa: F401  autouse fixture
    _concept,
    _expense_id,
    _HandWorld,
    _picked,
    env_now,
)
from invoicebot.modules.expenses import book_owner

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest.fixture
def world(db_pool: Pool, tmp_path: Path) -> _HandWorld:
    return _HandWorld(db_pool, tmp_path, FakeFolders("root"), FakeSheet())


async def _book_rows(world: _HandWorld) -> list[tuple[int, str]]:
    async with world.pool.connection() as conn:
        cur = await conn.execute("SELECT id, state FROM expenses_book_rows ORDER BY id")
        return [(int(found[0]), str(found[1])) for found in await cur.fetchall()]


async def _after_sync(world: _HandWorld, chat: CatalogChat) -> list[tuple[int, str]]:
    env = await world.env(chat)
    await book_owner.sync_owner_rows(
        world.pool.connection, world.sheet, env.settings.book, env_now(), "owner"
    )
    return await _book_rows(world)


async def _file_from_folder(chat: CatalogChat, expense_id: int, total: str) -> None:
    listed = await chat.press(f"gas_handfolder_{expense_id}")
    await chat.press(next(b.id for b in listed[-1].buttons if "handfile" in b.id))
    await chat.send(total)


async def test_case_1_invoice_in_the_folder(world: _HandWorld) -> None:
    """R-G71, R-G73: pick, "Facturas carpeta", the file: label fixed, same row, no second book row."""
    folder = world.folders.mkdir(HAND)
    await world.folders.put_file(folder, "F001-123.pdf", PDF, "application/pdf")
    chat, _row = await _picked(world, 12)
    before = await _book_rows(world)

    await _file_from_folder(chat, await _expense_id(world), "118")

    assert _concept(world, 12) == "(07_Acme) -- F001-123"
    assert await _after_sync(world, chat) == before


async def test_case_2_no_invoice(world: _HandWorld) -> None:
    """R-G73: "Sin factura" ends the row `-- SIN FACTURA` and the sync keeps it."""
    chat, _row = await _picked(world, 12)
    before = await _book_rows(world)

    await chat.press(f"gas_noinv_{await _expense_id(world)}")

    assert _concept(world, 12) == "(07_Acme) -- SIN FACTURA"
    assert await _after_sync(world, chat) == before


async def test_case_3_wrong_number_corrected_from_the_file(world: _HandWorld) -> None:
    """R-G70, R-G73: "Otra fila" finds a row citing a wrong number; the folder's invoice corrects it."""
    folder = world.folders.mkdir(HAND)
    await world.folders.put_file(folder, "F001-123.pdf", PDF, "application/pdf")
    chat, _row = await _picked(world, 12)
    await chat.press(f"gas_handcancel_{await _expense_id(world)}")
    world.sheet.seed(*BOOK, 12, _cells("(07_Acme) -- F001-99"))
    before = await _after_sync(world, chat)
    await chat.press("gas_handother")
    found = await chat.send("acme")
    pick = next(b.id for b in found[-1].buttons if "handpick" in b.id)
    await chat.press(pick)

    await _file_from_folder(chat, await _expense_id(world), "118")

    assert _concept(world, 12) == "(07_Acme) -- F001-123"
    assert len(await _after_sync(world, chat)) == len(before)


async def test_case_4_proof_alone(world: _HandWorld) -> None:
    """R-G72: the proof goes to `Comprobantes`, the label and the invoice state stay."""
    chat, _row = await _picked(world, 12)
    await chat.press(f"gas_attach_{await _expense_id(world)}")
    await chat.send_file("proof.jpg", "image/jpeg", b"proof")
    await chat.choose("gas_kind_payment_proof")

    proofs = await world.folders.ensure_folder(world.folders.mkdir(HAND), "Comprobantes")
    assert world.folders.files_in(proofs) == {"Pago_01.jpg": b"proof"}
    assert _concept(world, 12) == "(07_Acme) -- FACTURA PENDIENTE"


async def test_two_rows_one_invoice(world: _HandWorld) -> None:
    """R-G73: two rows whose sum is the total file one invoice and both labels are rewritten."""
    folder = world.folders.mkdir(HAND)
    await world.folders.put_file(folder, "F001-123.pdf", PDF, "application/pdf")
    chat, _first = await _picked(world, 12, 13, amount="59.00")
    expense = await _expense_id(world)
    await chat.press(f"gas_handcancel_{expense}")
    pair = await chat.press("gas_handtwo_0")
    first_pick = next(b.id for b in pair[-1].buttons if "handsec" in b.id)
    second = await chat.press(first_pick)
    await chat.press(next(b.id for b in second[-1].buttons if "handpick" in b.id))

    await _file_from_folder(chat, await _expense_id(world), "118")

    assert _concept(world, 12) == "(07_Acme) -- F001-123"
    assert _concept(world, 13) == "(07_Acme) -- F001-123"


def _cells(concept: str) -> list[object]:
    return ["A S/", "05/12/2026", concept, None, Decimal("118.00"), None, None, None, None, None, None]
