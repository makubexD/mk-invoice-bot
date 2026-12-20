"""Typed lines and their products on both channels, against real Postgres (R-Q25)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    CatalogChat,
    Channel,
    clean_catalog_chat,
)
from integration.expenses_fakes import FakeFolders, FakeSheet
from integration.sales_chat import OPERATIONS, add_category, add_product, sales_chat, sales_deps
from invoicebot.kernel import store as kernel_store
from invoicebot.kernel import typed_lines
from invoicebot.modules.sales import proforma
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean_sales(db_pool: Pool) -> AsyncIterator[None]:
    """No quotation or number left from another test."""
    tables = ("sales_lines", "sales_versions", "sales_quotes", "k_numbers")
    for turn in range(2):
        async with db_pool.connection() as conn:
            for table in tables:
                await conn.execute(f"DELETE FROM {table}")  # noqa: S608  fixed table names above
        if turn == 0:
            yield


def _button(replies: Any, title: str) -> str:
    return next(b.id for b in replies[-1].buttons if b.title == title)


async def _product(pool: Pool, name: str) -> None:
    category = await add_category(pool, name)  # one each: a category name is unique
    await add_product(pool, name, category)


async def _lines(pool: Pool) -> list[tuple[str, str, bool]]:
    async with pool.connection() as conn:
        cursor = await conn.execute(
            "SELECT text, trim_scale(quantity)::text, product_id IS NOT NULL "
            "FROM sales_lines ORDER BY position"
        )
        return await cursor.fetchall()


async def _started(pool: Pool, tmp_path: Path, channel: Channel, sheet: FakeSheet) -> tuple[CatalogChat, Any]:
    """A chat with a new draft; return it with the VE-006 replies."""
    folders = FakeFolders(OPERATIONS)
    folders.add_top_folder("example-operations-folder-id")
    chat = sales_chat(pool, tmp_path, channel, deps=sales_deps(folders, sheet))
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO catalog_parties (kind, short_name, currency, country) "
            "VALUES ('customer', 'Cliente Uno SL', 'USD', 'España')"
        )
    await chat.send("/ventas")
    await chat.press("ven_new")
    replies = await chat.send("uno")
    replies = await chat.press(_button(replies, "Es este"))
    return chat, replies


async def _draft(pool: Pool, tmp_path: Path, channel: Channel, sheet: FakeSheet) -> CatalogChat:
    """A chat with a new draft, asked for its lines."""
    chat, replies = await _started(pool, tmp_path, channel, sheet)
    assert replies[-1].rule_id == "VE-006"
    return chat


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_the_lines_question_opens_the_menu_and_keeps_the_draft(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: VE-006 carries "Volver", which answers VE-001 and keeps the draft."""
    chat, replies = await _started(db_pool, tmp_path, channel, FakeSheet())
    assert replies[-1].rule_id == "VE-006"
    assert [b.title for b in replies[-1].buttons] == ["Volver"]

    home = await chat.press(_button(replies, "Volver"))

    assert [r.rule_id for r in home] == ["VE-001"]
    async with db_pool.connection() as conn:
        cursor = await conn.execute("SELECT state FROM sales_quotes")
        assert await cursor.fetchall() == [("draft",)]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_known_products_are_taken_and_shown(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q25: an exact hit is taken; VE-007 offers prices or leaving the draft."""
    await _product(db_pool, "Gaseosa Ejemplo 500 ml")
    chat = await _draft(db_pool, tmp_path, channel, FakeSheet())

    replies = await chat.send("200 gaseosa ejemplo 500 ml\nsin cantidad")

    assert [reply.rule_id for reply in replies] == ["VE-008", "VE-007"]
    assert "200 caja Gaseosa Ejemplo 500 ml" in replies[-1].text
    assert [b.title for b in replies[-1].buttons] == ["Poner precios ya", "Salir (borrador)", "Volver"]
    assert await _lines(db_pool) == [("Gaseosa Ejemplo 500 ml", "200", True)]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_two_unknown_products_are_asked_one_after_the_other(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q25: VE-009, create the first (VE-010, VE-011, VE-012), then remove the second."""
    await add_category(db_pool)
    chat = await _draft(db_pool, tmp_path, channel, FakeSheet())

    replies = await chat.send("10 arroz\n5 quinua")
    assert replies[-1].rule_id == "VE-009"
    assert "arroz" in replies[-1].text
    replies = await chat.press(_button(replies, "Crear producto"))
    assert replies[-1].rule_id == "VE-010"
    replies = await chat.send("Arroz Ejemplo 5 kg")
    assert replies[-1].rule_id == "VE-011"
    replies = await chat.press(replies[-1].buttons[0].id)

    assert [reply.rule_id for reply in replies] == ["VE-012", "VE-009"]
    assert "quinua" in replies[-1].text
    replies = await chat.press(_button(replies, "Quitar línea"))
    assert replies[-1].rule_id == "VE-007"
    assert await _lines(db_pool) == [("Arroz Ejemplo 5 kg", "10", True)]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_list_settles_a_line_after_the_chat_left(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q25: several candidates are listed; the draft and its question outlive "Salir"."""
    await _product(db_pool, "Gaseosa Ejemplo 500 ml")
    await _product(db_pool, "Gaseosa Ejemplo 3 L")
    chat = await _draft(db_pool, tmp_path, channel, FakeSheet())

    replies = await chat.send("10 gaseosa")
    assert replies[-1].rule_id == "VE-013"
    choice = _button(replies, "Gaseosa Ejemplo 3 L")
    await chat.press("ven_exit")
    replies = await chat.press(choice)

    assert replies[-1].rule_id == "VE-007"
    assert await _lines(db_pool) == [("Gaseosa Ejemplo 3 L", "10", True)]
    replies = await chat.press(choice)
    assert replies[-1].rule_id == "VE-007"
    assert await _lines(db_pool) == [("Gaseosa Ejemplo 3 L", "10", True)]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_similar_products_are_searched_by_word(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q25: "Buscar parecido" lists products sharing a word with the line."""
    await _product(db_pool, "Quinua Ejemplo")
    chat = await _draft(db_pool, tmp_path, channel, FakeSheet())

    replies = await chat.send("10 saco de quinua negra grande")
    if replies[-1].rule_id == "VE-009":
        replies = await chat.press(_button(replies, "Buscar parecido"))

    assert replies[-1].rule_id == "VE-013"
    assert any(b.title == "Quinua Ejemplo" for b in replies[-1].buttons)


async def test_a_hand_edit_is_taken_before_the_chat_change(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q31: the edited file wins, VE-090 says what it holds."""
    await _product(db_pool, "Gaseosa Ejemplo 500 ml")
    sheet = FakeSheet()
    chat = await _draft(db_pool, tmp_path, CHANNELS[0], sheet)
    await chat.send("200 gaseosa ejemplo 500 ml")
    async with db_pool.connection() as conn:
        row = await (await conn.execute("SELECT file_id FROM sales_versions")).fetchone()
    assert row is not None
    sheet.named[row[0], proforma.TERMS] = [["Pago al contado"]]

    replies = await chat.send("5 gaseosa ejemplo 500 ml")

    assert [reply.rule_id for reply in replies] == ["VE-090", "VE-007"]
    assert await _lines(db_pool) == [("Gaseosa Ejemplo 500 ml", "200", True)]


async def test_more_lines_than_the_file_holds_are_refused(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q25: VE-091 and nothing is kept."""
    chat = await _draft(db_pool, tmp_path, CHANNELS[0], FakeSheet())

    replies = await chat.send("\n".join(["1 caja"] * (typed_lines.LINE_ROWS + 1)))

    assert replies[-1].rule_id == "VE-091"
    assert await _lines(db_pool) == []


async def test_a_line_typed_into_the_file_finds_its_product(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q31: a known product added by hand in the file has its product; an unknown one has none."""
    await _product(db_pool, "Gaseosa Ejemplo 500 ml")
    await _product(db_pool, "Quinua Ejemplo")
    sheet = FakeSheet()
    chat = await _draft(db_pool, tmp_path, CHANNELS[0], sheet)
    await chat.send("200 gaseosa ejemplo 500 ml")
    async with db_pool.connection() as conn:
        row = await (await conn.execute("SELECT file_id FROM sales_versions")).fetchone()
    assert row is not None
    written = sheet.named[row[0], proforma.LINES]
    typed = [
        [Decimal(5), None, "quinua ejemplo", None],
        [Decimal(3), "saco", "gaseosa ejemplo 500ml", None],
        [Decimal(1), "caja", "algo nunca visto", None],
    ]
    sheet.named[row[0], proforma.LINES] = [written[0], *typed, *written[4:]]

    await chat.send("7 gaseosa ejemplo 500 ml")

    assert await _lines(db_pool) == [
        ("Gaseosa Ejemplo 500 ml", "200", True),
        ("quinua ejemplo", "5", True),
        ("gaseosa ejemplo 500ml", "3", False),
        ("algo nunca visto", "1", False),
    ]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_the_ready_lines_asks_ve_006_and_keeps_them(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: VE-007 carries "Volver", which asks VE-006 and leaves the saved lines."""
    await _product(db_pool, "Gaseosa Ejemplo 500 ml")
    chat = await _draft(db_pool, tmp_path, channel, FakeSheet())
    replies = await chat.send("200 gaseosa ejemplo 500 ml")
    assert replies[-1].rule_id == "VE-007"

    asked = await chat.press(_button(replies, "Volver"))

    assert asked[-1].rule_id == "VE-006"
    assert await _lines(db_pool) == [("Gaseosa Ejemplo 500 ml", "200", True)]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_the_unknown_line_asks_ve_006_and_keeps_it(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: VE-009 carries "Volver", which asks VE-006 and leaves the saved lines."""
    chat = await _draft(db_pool, tmp_path, channel, FakeSheet())
    replies = await chat.send("10 arroz")
    assert replies[-1].rule_id == "VE-009"

    asked = await chat.press(_button(replies, "Volver"))

    assert asked[-1].rule_id == "VE-006"
    assert await _lines(db_pool) == [("arroz", "10", False)]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_the_product_choices_asks_ve_006_and_keeps_the_line(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: VE-013 carries "Volver", which asks VE-006 and leaves the saved lines."""
    await _product(db_pool, "Gaseosa Ejemplo 500 ml")
    await _product(db_pool, "Gaseosa Ejemplo 3 L")
    chat = await _draft(db_pool, tmp_path, channel, FakeSheet())
    replies = await chat.send("10 gaseosa")
    assert replies[-1].rule_id == "VE-013"

    asked = await chat.press(_button(replies, "Volver"))

    assert asked[-1].rule_id == "VE-006"
    assert await _lines(db_pool) == [("gaseosa", "10", False)]


async def test_product_choices_with_eight_candidates_fit_ten_rows(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: VE-013 cuts candidates so "Crear", "Quitar" and "Volver" fit 10 rows."""
    for n in range(8):
        await _product(db_pool, f"Gaseosa Ejemplo {n}")
    chat = await _draft(db_pool, tmp_path, CHANNELS[0], FakeSheet())

    replies = await chat.send("10 gaseosa")

    assert replies[-1].rule_id == "VE-013"
    assert len(replies[-1].buttons) == 10
    assert [b.title for b in replies[-1].buttons][-3:] == ["Crear producto", "Quitar línea", "Volver"]


async def test_volver_on_a_quotation_no_longer_a_draft_shows_its_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: "Volver" on a quotation that is no longer a draft shows its card."""
    await _product(db_pool, "Gaseosa Ejemplo 500 ml")
    chat = await _draft(db_pool, tmp_path, CHANNELS[0], FakeSheet())
    replies = await chat.send("200 gaseosa ejemplo 500 ml")
    back = _button(replies, "Volver")
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE sales_quotes SET state = 'sent'")

    card = await chat.press(back)

    assert card[-1].rule_id == "VE-051"


async def _category_list(pool: Pool, tmp_path: Path, channel: Channel, count: int) -> tuple[CatalogChat, Any]:
    """A draft with an unknown line; return the chat and its VE-011 list of ``count`` categories."""
    for n in range(count):
        await add_category(pool, f"Categoria {n:02d}")
    chat = await _draft(pool, tmp_path, channel, FakeSheet())
    replies = await chat.send("10 producto raro")
    replies = await chat.press(_button(replies, "Crear producto"))
    assert replies[-1].rule_id == "VE-010"
    return chat, await chat.send("Producto raro 1 kg")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_the_product_name_asks_ve_006_and_the_next_text_is_lines(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: VE-010 carries "Volver" to VE-006; the next text is read as lines, not a product name."""
    await add_category(db_pool)
    chat = await _draft(db_pool, tmp_path, channel, FakeSheet())
    replies = await chat.send("10 arroz")
    replies = await chat.press(_button(replies, "Crear producto"))
    assert replies[-1].rule_id == "VE-010"
    assert [b.title for b in replies[-1].buttons] == ["Volver"]

    asked = await chat.press(_button(replies, "Volver"))

    assert asked[-1].rule_id == "VE-006"
    typed = await chat.send("5 quinua")
    assert typed[-1].rule_id == "VE-009"
    assert "arroz" in typed[-1].text
    assert await _lines(db_pool) == [("arroz", "10", False), ("quinua", "5", False)]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_the_product_name_retry_asks_ve_006(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: VE-010 sent again after a bad name carries "Volver" to VE-006."""
    await add_category(db_pool)
    chat = await _draft(db_pool, tmp_path, channel, FakeSheet())
    replies = await chat.press(_button(await chat.send("10 arroz"), "Crear producto"))
    assert replies[-1].rule_id == "VE-010"

    retried = await chat.send("x")

    assert retried[-1].rule_id == "VE-010"
    assert [b.title for b in retried[-1].buttons] == ["Volver"]
    assert (await chat.press(_button(retried, "Volver")))[-1].rule_id == "VE-006"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_the_first_category_page_asks_ve_006(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: VE-011 page 1 has "Volver" to VE-006 and at most 10 rows."""
    chat, first = await _category_list(db_pool, tmp_path, channel, 10)

    assert first[-1].rule_id == "VE-011"
    assert len(first[-1].buttons) <= 10
    assert [b.title for b in first[-1].buttons] == [f"Categoria {n:02d}" for n in range(8)] + [
        "Más",
        "Volver",
    ]
    assert (await chat.press(_button(first, "Volver")))[-1].rule_id == "VE-006"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_a_later_category_page_returns_to_page_one(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: VE-011 page 2 has one "Volver" to page 1; page 1 keeps its "Volver" to VE-006."""
    chat, first = await _category_list(db_pool, tmp_path, channel, 10)

    later = await chat.press(_button(first, "Más"))

    assert later[-1].rule_id == "VE-011"
    assert [b.title for b in later[-1].buttons] == ["Categoria 08", "Categoria 09", "Volver"]
    assert _button(later, "Volver") == "ven_cats_0"
    back = await chat.press(_button(later, "Volver"))
    assert back[-1].rule_id == "VE-011"
    assert [b.id for b in back[-1].buttons] == [b.id for b in first[-1].buttons]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_only_unreadable_lines_give_a_ve_008_with_volver(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: VE-008 carries "Volver" only when no line was readable."""
    chat = await _draft(db_pool, tmp_path, channel, FakeSheet())

    replies = await chat.send("zzzz")

    assert [r.rule_id for r in replies] == ["VE-008"]
    assert [b.title for b in replies[-1].buttons] == ["Volver"]
    assert (await chat.press(_button(replies, "Volver")))[-1].rule_id == "VE-006"

    mixed = await chat.send("zzzz\n10 arroz")

    assert [r.rule_id for r in mixed] == ["VE-008", "VE-009"]
    assert mixed[0].buttons == ()
    assert [b.title for b in mixed[-1].buttons][-1] == "Volver"


async def test_ask_next_keeps_another_modules_focus_with_no_lines(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: with no lines left, a sales line press does not take another module's focus."""
    chat = await _draft(db_pool, tmp_path, CHANNELS[0], FakeSheet())
    drop = _button(await chat.send("10 arroz"), "Quitar línea")
    assert (await chat.press(drop))[-1].rule_id == "VE-006"
    async with db_pool.connection() as conn:
        await kernel_store.set_focus(conn, OWNER, "catalog", "buscar", {}, await kernel_store.db_now(conn))

    left = await chat.press(drop)

    assert [reply.rule_id for reply in left] == ["VE-006"]
    async with db_pool.connection() as conn:
        focus = await kernel_store.get_focus(conn, OWNER)
    assert focus is not None
    assert (focus.module, focus.step) == ("catalog", "buscar")
    assert await _lines(db_pool) == []
