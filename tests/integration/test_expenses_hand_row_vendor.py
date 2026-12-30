"""R-G71, E-D869: a hand-typed row whose vendor is not in the catalog asks who it is, then goes on.

One walk per real shape of row, each from an EMPTY catalog to the filed label, with the row keeping its id.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from integration.catalog_chat import OWNER, CatalogChat, clean_catalog_chat  # noqa: F401  autouse once imported
from integration.expenses_db import add_party, category_id
from integration.expenses_fakes import FakeFolders, FakeSheet
from integration.test_expenses_hand_rewrite import (
    BOOK,
    PDF,
    Pool,
    _clean,  # noqa: F401  autouse fixture
    _concept,
    _expense_id,
    _HandWorld,
    env_now,
)
from invoicebot.kernel import store
from invoicebot.modules.expenses import book_owner, expenses
from invoicebot.modules.expenses.records import NewExpense

pytestmark = pytest.mark.asyncio(loop_scope="session")

MONTH = "root/2026/12/Compras - Pagos"
ROW = 12


@pytest.fixture
def world(db_pool: Pool, tmp_path: Path) -> _HandWorld:
    return _HandWorld(db_pool, tmp_path, FakeFolders("root"), FakeSheet())


async def _book(world: _HandWorld, concept: str, amount: str = "118.00") -> tuple[CatalogChat, int]:
    """One owner row with ``concept`` read into the book; the catalog stays empty."""
    world.sheet.seed(
        *BOOK,
        ROW,
        ["A S/", "05/12/2026", concept, None, Decimal(amount), None, None, None, None, None, None],
    )
    chat = world.chat()
    env = await world.env(chat)
    await book_owner.sync_owner_rows(
        world.pool.connection, world.sheet, env.settings.book, env_now(), "owner"
    )
    async with world.pool.connection() as conn:
        cur = await conn.execute("SELECT id FROM expenses_book_rows WHERE origin = 'owner'")
        [(row_id,)] = await cur.fetchall()
    return chat, int(row_id)


async def _type_the_vendor(chat: CatalogChat, name: str) -> None:
    """Answer the vendor question as "Nuevo gasto" does: a name, "Sin RUC", a short name, the category."""
    asked = await chat.send(name)
    assert asked[-1].rule_id == "GA-006"
    await chat.press(chat.button_for("gas_sinruc_si"))
    category = await chat.send(name)
    assert category[-1].rule_id == "GA-007"
    done = await chat.press(next(b.id for b in category[-1].buttons if "handpick" in b.id))
    assert done[-1].rule_id == "GA-669", [(m.rule_id, m.text) for m in done]


async def _row_state(world: _HandWorld) -> list[tuple[int, str, str]]:
    async with world.pool.connection() as conn:
        cur = await conn.execute("SELECT id, state, concept FROM expenses_book_rows ORDER BY id")
        return [(int(r[0]), str(r[1]), str(r[2])) for r in await cur.fetchall()]


async def _expense_folder(world: _HandWorld) -> str:
    async with world.pool.connection() as conn:
        cur = await conn.execute("SELECT folder_name FROM expenses_expenses WHERE adopted")
        [(name,)] = await cur.fetchall()
    return str(name)


async def _file_from_folder(chat: CatalogChat, expense_id: int) -> None:
    listed = await chat.press(f"gas_handfolder_{expense_id}")
    await chat.press(next(b.id for b in listed[-1].buttons if "handfile" in b.id))
    await chat.send("118")


async def _pick_from_list(chat: CatalogChat, row_id: int) -> None:
    await chat.send("/gastos")
    asked = await chat.press(f"gas_handpick_{row_id}")
    assert asked[-1].rule_id == "GA-668"


async def test_shape_1_the_mark_is_inside_the_brackets_and_the_name_is_a_purpose(world: _HandWorld) -> None:
    """R-G71, E-D869: `-- PENDIENTE COMPROBANTE` leaves the key and the folder name; the vendor is asked."""
    folder = world.folders.mkdir(f"{MONTH}/06_Purpose-Words -- PENDIENTE COMPROBANTE")
    await world.folders.put_file(folder, "F001-123.pdf", PDF, "application/pdf")
    chat, row_id = await _book(world, "(06_Purpose-Words -- PENDIENTE COMPROBANTE)")
    before = await _row_state(world)

    await _pick_from_list(chat, row_id)
    await _type_the_vendor(chat, "Acme Fuel")
    assert await _expense_folder(world) == "06_Purpose-Words"
    await _file_from_folder(chat, await _expense_id(world))

    assert _concept(world, ROW) == "(06_Purpose-Words) -- F001-123"
    assert [r[:2] for r in await _row_state(world)] == [r[:2] for r in before]


async def test_shape_2_a_name_with_a_dash_the_vendor_would_never_be_called(world: _HandWorld) -> None:
    """R-G71, E-D869: the hand folder is found by the row's own name, not by the vendor's short name."""
    folder = world.folders.mkdir(f"{MONTH}/05_Vendor Name - GOODS -- FACTURA PENDIENTE")
    await world.folders.put_file(folder, "F001-123.pdf", PDF, "application/pdf")
    chat, row_id = await _book(world, "(05_Vendor Name - GOODS  -- FACTURA PENDIENTE)")

    await _pick_from_list(chat, row_id)
    await _type_the_vendor(chat, "Vendor Name")
    assert await _expense_folder(world) == "05_Vendor Name - GOODS"
    await _file_from_folder(chat, await _expense_id(world))

    assert _concept(world, ROW) == "(05_Vendor Name - GOODS) -- F001-123"


@pytest.mark.parametrize(
    ("concept", "amount", "folder"),
    [
        ("(06_Comida_Vendor) -- F001-123  __PENDING", "118.00", "06_Comida_Vendor"),
        ("(07_Comida_Vendor) -- FE01-123  __PENDING [118.7 + 3 propina]", "121.70", "07_Comida_Vendor"),
    ],
)
async def test_shape_3_a_row_that_cites_a_document_is_found_by_other_row(
    world: _HandWorld, concept: str, amount: str, folder: str
) -> None:
    """R-G70, R-G71, E-D869: "Otra fila" finds it; the vendor is asked; the folder keeps no mark."""
    world.folders.mkdir(f"{MONTH}/{folder}")
    chat, row_id = await _book(world, concept, amount)

    await chat.send("/gastos")
    await chat.press("gas_handother")
    found = await chat.send("Vendor")
    asked = await chat.press(next(b.id for b in found[-1].buttons if f"handpick_{row_id}" in b.id))
    assert asked[-1].rule_id == "GA-668"
    await _type_the_vendor(chat, "Vendor")

    assert await _expense_folder(world) == folder
    await chat.press(f"gas_noinv_{await _expense_id(world)}")
    assert _concept(world, ROW) == f"({folder}) -- SIN FACTURA"


async def test_shape_4_no_brackets_no_folder_the_bot_makes_one(world: _HandWorld) -> None:
    """R-G71, GA-676, E-D869: a row with only words asks the vendor, then the bot names the folder."""
    chat, row_id = await _book(world, "Mantenimiento __PENDING")

    await _pick_from_list(chat, row_id)
    await _type_the_vendor(chat, "Taller Uno")

    assert await _expense_folder(world) == "01_Taller Uno"
    await chat.press(f"gas_noinv_{await _expense_id(world)}")
    assert _concept(world, ROW) == "(01_Taller Uno) -- SIN FACTURA"


async def test_backing_out_at_the_first_question_leaves_nothing(world: _HandWorld, db_pool: Pool) -> None:
    """R-G71, E-D869: "Volver" at GA-668 adopts nothing and adds no vendor."""
    chat, row_id = await _book(world, "Mantenimiento __PENDING")

    await _pick_from_list(chat, row_id)
    await chat.press("gas_hand_0")

    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT (SELECT count(*) FROM expenses_expenses), (SELECT count(*) FROM catalog_parties)"
        )
        assert await cur.fetchone() == (0, 0)


async def test_backing_out_after_the_vendor_leaves_the_row_free(world: _HandWorld, db_pool: Pool) -> None:
    """R-G71, E-D869: "Volver" at the category adopts nothing; the vendor the steps added stays."""
    chat, row_id = await _book(world, "Mantenimiento __PENDING")

    await _pick_from_list(chat, row_id)
    await chat.send("Taller Uno")
    await chat.press(chat.button_for("gas_sinruc_si"))
    category = await chat.send("Taller Uno")
    assert category[-1].rule_id == "GA-007"
    page = category
    while more := next(
        (b.id for b in page[-1].buttons if "handcat_" in b.id and "_0" not in b.id[-3:]), None
    ):
        page = await chat.press(more)  # every page of the list fits the channel's ten rows
        assert len(page[-1].buttons) <= 10
    back = next(b.id for b in category[-1].buttons if b.id == "gas_hand_0")
    listed = await chat.press(back)

    assert listed[-1].rule_id == "GA-667"
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT expense_id FROM expenses_book_rows WHERE id = %s", (row_id,))
        assert await cur.fetchone() == (None,)
        cur = await conn.execute("SELECT count(*) FROM expenses_expenses")
        assert await cur.fetchone() == (0,)


async def test_a_vendor_with_an_earlier_expense_goes_straight_on(world: _HandWorld, db_pool: Pool) -> None:
    """R-G71, E-D869: a typed name the catalog has, with a category before, adopts with no question."""
    folder = world.folders.mkdir(f"{MONTH}/06_Purpose-Words -- PENDIENTE COMPROBANTE")
    chat, row_id = await _book(world, "(06_Purpose-Words -- PENDIENTE COMPROBANTE)")
    async with db_pool.connection() as conn:
        party = await add_party(conn, "Acme")
        category = await category_id(conn, "Combustible")
        new = NewExpense(2026, 11, frozenset(), party, "Acme", category, True, None)
        await expenses.open_expense(conn, new, actor=OWNER, now=await store.db_now(conn))

    await _pick_from_list(chat, row_id)
    done = await chat.send("Acme")

    assert done[-1].rule_id == "GA-669"
    assert "06_Purpose-Words -- PENDIENTE COMPROBANTE" in done[-1].text  # GA-675 names the folder as it is
    assert world.folders.files_in(folder) == {}


async def test_volver_from_the_ruc_question_asks_for_the_vendor_again(world: _HandWorld) -> None:
    """R-G71, E-D869: "Volver" at GA-006 comes back to GA-668 with the row still free."""
    chat, row_id = await _book(world, "Mantenimiento __PENDING")

    await _pick_from_list(chat, row_id)
    asked = await chat.send("Taller Uno")
    assert asked[-1].rule_id == "GA-006"
    back = next(b.id for b in asked[-1].buttons if b.id.startswith("gas_back_"))
    again = await chat.press(back)

    assert again[-1].rule_id == "GA-668"
