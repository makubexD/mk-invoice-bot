"""The terms, the send card and "Editar" on both channels (R-Q28, R-Q29, R-Q32, R-Q34)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    SENDER,
    CatalogChat,
    Channel,
    clean_catalog_chat,
)
from integration.expenses_fakes import FakeFolders, FakeSheet
from integration.sales_chat import OPERATIONS, add_category, add_product, sales_chat, sales_deps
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


async def _row(pool: Pool, sql: str) -> tuple[Any, ...]:
    async with pool.connection() as conn:
        row = await (await conn.execute(sql)).fetchone()
    assert row is not None
    return row


async def _setup(pool: Pool, name: str = "Cliente Uno SL") -> None:
    category = await add_category(pool)
    await add_product(pool, "Gaseosa Ejemplo 500 ml", category)
    await add_product(pool, "Agua Ejemplo 1 L", category)
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO catalog_parties (kind, short_name, currency, country) "
            "VALUES ('customer', %s, 'PEN', 'España')",
            (name,),
        )


def _folders() -> FakeFolders:
    folders = FakeFolders(OPERATIONS)
    folders.add_top_folder("example-operations-folder-id")
    return folders


async def _at_terms(chat: CatalogChat, search: str = "uno") -> Any:
    """A draft of one line, priced at 2.00 each; returns the replies that ask the terms."""
    await chat.send("/ventas")
    await chat.press("ven_new")
    replies = await chat.send(search)
    await chat.press(_button(replies, "Es este"))
    replies = await chat.send("10 agua ejemplo 1 l")
    await chat.press(_button(replies, "Poner precios ya"))
    return await chat.send("2")


async def _card(pool: Pool, tmp_path: Path, channel: Channel, sheet: FakeSheet) -> tuple[CatalogChat, Any]:
    await _setup(pool)
    chat = sales_chat(pool, tmp_path, channel, deps=sales_deps(_folders(), sheet))
    replies = await _at_terms(chat)
    return chat, await chat.press(_button(replies, "Usar estas"))


async def _edit(chat: CatalogChat, card: Any, title: str) -> Any:
    replies = await chat.press(_button(card, "Editar"))
    assert replies[-1].rule_id == "VE-033"
    return await chat.press(_button(replies, title))


@pytest.mark.parametrize("channel", CHANNELS)
async def test_terms_then_the_card(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q28, R-Q32: VE-029, VE-031, then VE-032 with "Enviar", "Editar", "Ver PDF" and "Volver"."""
    chat, replies = await _card(db_pool, tmp_path, channel, FakeSheet())

    assert [reply.rule_id for reply in replies] == ["VE-031", "VE-032"]
    card = replies[-1]
    assert "Cliente Uno SL · S/ 20.00" in card.text
    assert "https://drive.google.com/file/d/" in card.text
    assert [b.title for b in card.buttons] == ["Enviar", "Editar", "Ver PDF", "Volver"]
    link = await chat.press(_button(replies, "Ver PDF"))
    assert [reply.rule_id for reply in link] == ["VE-043"]


async def test_changed_terms_and_validity_rewrite_the_file(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q28, R-Q34: this quotation only; each edit rewrites the named ranges."""
    sheet = FakeSheet()
    chat, card = await _card(db_pool, tmp_path, CHANNELS[0], sheet)

    assert (await _edit(chat, card, "Condiciones de pago"))[-1].rule_id == "VE-030"
    replies = await chat.send("Pago al contado")
    assert replies[-1].rule_id == "VE-032"
    assert "Pago al contado" in replies[-1].text
    (file_id,) = await _row(db_pool, "SELECT file_id FROM sales_versions")
    assert sheet.named[file_id, proforma.TERMS] == [["Pago al contado"]]
    before = sheet.named[file_id, proforma.VALID_UNTIL]

    assert (await _edit(chat, replies, "Validez"))[-1].rule_id == "VE-034"
    assert (await chat.send("mucho"))[-1].rule_id == "VE-034"
    replies = await chat.send("30")

    assert replies[-1].rule_id == "VE-032"
    assert sheet.named[file_id, proforma.VALID_UNTIL] != before
    assert await _row(db_pool, "SELECT validity_days FROM sales_versions") == (30,)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_changed_quantities_keep_the_price(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q32: the lines typed again; a product that stays keeps its price."""
    chat, card = await _card(db_pool, tmp_path, channel, FakeSheet())

    assert (await _edit(chat, card, "Cantidades"))[-1].rule_id == "VE-036"
    replies = await chat.send("25 agua ejemplo 1 l")

    assert replies[-1].rule_id == "VE-032"
    assert "S/ 50.00" in replies[-1].text


async def test_changed_prices_return_to_the_terms(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q32: "Precios" asks VE-023, then the total and the terms again."""
    chat, card = await _card(db_pool, tmp_path, CHANNELS[0], FakeSheet())

    assert (await _edit(chat, card, "Precios"))[-1].rule_id == "VE-023"
    replies = await chat.send("agua a 3")

    assert [reply.rule_id for reply in replies] == ["VE-026", "VE-029"]
    assert await _row(db_pool, "SELECT total::text FROM sales_versions") == ("30.00",)


async def test_a_line_without_a_price_gets_no_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q29: VE-027, with "Escribir precio", "Quitar línea" and "Volver"."""
    chat, card = await _card(db_pool, tmp_path, CHANNELS[0], FakeSheet())
    await _edit(chat, card, "Cantidades")
    replies = await chat.send("10 agua ejemplo 1 l\n5 gaseosa ejemplo 500 ml")
    assert replies[-1].rule_id == "VE-007"
    (quote_id,) = await _row(db_pool, "SELECT id FROM sales_quotes")

    replies = await chat.press(f"ven_card_{quote_id}")
    assert replies[-1].rule_id == "VE-027"
    assert [b.title for b in replies[-1].buttons] == ["Escribir precio", "Quitar línea", "Volver"]
    asked = await chat.press(_button(replies, "Escribir precio"))
    assert asked[-1].rule_id == "VE-028"

    replies = await chat.press(_button(replies, "Quitar línea"))
    assert replies[-1].rule_id == "VE-032"


async def test_a_hand_edit_met_by_a_chat_edit_wins(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q31: VE-090, nothing written over the file and no card."""
    sheet = FakeSheet()
    chat, card = await _card(db_pool, tmp_path, CHANNELS[0], sheet)
    (file_id,) = await _row(db_pool, "SELECT file_id FROM sales_versions")
    sheet.named[file_id, proforma.TERMS] = [["Escrito a mano"]]
    await _edit(chat, card, "Condiciones de pago")

    replies = await chat.send("Pago al contado")

    assert [reply.rule_id for reply in replies] == ["VE-090"]
    assert not replies[-1].buttons
    assert sheet.named[file_id, proforma.TERMS] == [["Escrito a mano"]]
    assert await _row(db_pool, "SELECT terms FROM sales_versions") == ("Escrito a mano",)


async def test_another_language_is_a_new_copy(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q32: offered only with a second template; the copy is written and the card shown."""
    await _setup(db_pool)
    folders = _folders()
    chat = sales_chat(db_pool, tmp_path, CHANNELS[0], deps=sales_deps(folders, FakeSheet()))
    chat.erp_modules["sales"] = {
        **chat.erp_modules["sales"],
        "proforma_templates": {"es": "example-template-es-id", "en": "example-template-en-id"},
    }
    replies = await _at_terms(chat)
    card = await chat.press(_button(replies, "Usar estas"))
    (first,) = await _row(db_pool, "SELECT file_id FROM sales_versions")

    replies = await _edit(chat, card, "Idioma del PDF")
    assert replies[-1].rule_id == "VE-035"
    replies = await chat.press(_button(replies, "Inglés"))

    assert replies[-1].rule_id == "VE-032"
    language, second = await _row(db_pool, "SELECT language, file_id FROM sales_versions")
    assert language == "en"
    assert second != first
    names = [args[2] for call, args in folders.calls if call == "copy_file"]
    assert names[-1].endswith("_en")  # E-D278: a copy of its own


async def test_an_unreadable_hand_edit_is_told(db_pool: Pool, tmp_path: Path) -> None:
    """E-D272, R-Q31: a file that cannot be read answers VE-093 to a chat edit."""
    sheet = FakeSheet()
    chat, card = await _card(db_pool, tmp_path, CHANNELS[0], sheet)
    (file_id,) = await _row(db_pool, "SELECT file_id FROM sales_versions")
    sheet.named[file_id, proforma.TERMS] = [["Escrito a mano"], ["y otra fila"]]
    await _edit(chat, card, "Condiciones de pago")

    replies = await chat.send("Pago al contado")

    assert [reply.rule_id for reply in replies] == ["VE-093"]


async def test_the_card_leads_back_to_sending_and_the_thread(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q48: VE-051's "Enviar" shows the send card; "Ver hilo" answers once a thread exists."""
    chat, _ = await _card(db_pool, tmp_path, CHANNELS[0], FakeSheet())
    (quote_id,) = await _row(db_pool, "SELECT id FROM sales_quotes")

    shown = await chat.press(f"ven_open_{quote_id}")
    assert "Ver hilo" not in [b.title for b in shown[-1].buttons]
    replies = await chat.press(_button(shown, "Enviar"))
    assert replies[-1].rule_id == "VE-032"

    async with db_pool.connection() as conn:
        await conn.execute("UPDATE sales_quotes SET thread_id = 'thread-1' WHERE id = %s", (quote_id,))
    shown = await chat.press(f"ven_open_{quote_id}")
    replies = await chat.press(_button(shown, "Ver hilo"))
    assert replies[-1].rule_id == "VE-016"


async def test_one_template_offers_no_language(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q32: five choices without "Idioma del PDF"."""
    chat, card = await _card(db_pool, tmp_path, CHANNELS[0], FakeSheet())

    replies = await chat.press(_button(card, "Editar"))

    titles = [b.title for b in replies[-1].buttons]
    assert titles == ["Precios", "Cantidades", "Condiciones de pago", "Validez", "Volver"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_longest_card_fits_a_message_with_buttons(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q32: a long customer name and the longest terms stay within 1024 characters."""
    await _setup(db_pool, "Cliente " + "L" * 112)
    chat = sales_chat(db_pool, tmp_path, channel, deps=sales_deps(_folders(), FakeSheet()))
    replies = await _at_terms(chat, "cliente")
    await chat.press(_button(replies, "Cambiar texto"))

    replies = await chat.send("c" * 500)

    assert replies[-1].rule_id == "VE-032"
    assert len(replies[-1].text) <= 1024


async def test_the_admin_edits_another_persons_draft(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q32, R-Q49: the card and its edits answer the admin."""
    chat, card = await _card(db_pool, tmp_path, CHANNELS[0], FakeSheet())
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE sales_quotes SET created_by = %s", (SENDER,))

    assert (await _edit(chat, card, "Validez"))[-1].rule_id == "VE-034"
    assert (await chat.send("5"))[-1].rule_id == "VE-032"


async def test_volver_on_ve_029_shows_the_edit_menu(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: VE-029 ends with "Volver", which shows VE-033."""
    await _setup(db_pool)
    chat = sales_chat(db_pool, tmp_path, CHANNELS[0], deps=sales_deps(_folders(), FakeSheet()))
    replies = await _at_terms(chat)
    assert replies[-1].rule_id == "VE-029"
    assert [b.title for b in replies[-1].buttons] == ["Usar estas", "Cambiar texto", "Volver"]

    back = await chat.press(_button(replies, "Volver"))

    assert back[-1].rule_id == "VE-033"


@pytest.mark.parametrize(
    ("title", "question"),
    [("Condiciones de pago", "VE-030"), ("Validez", "VE-034"), ("Cantidades", "VE-036")],
)
async def test_volver_on_the_edit_questions_shows_the_edit_menu(
    db_pool: Pool, tmp_path: Path, title: str, question: str
) -> None:
    """R-K46: VE-030, VE-034 and VE-036 end with "Volver", which shows VE-033."""
    chat, card = await _card(db_pool, tmp_path, CHANNELS[0], FakeSheet())

    replies = await _edit(chat, card, title)
    assert replies[-1].rule_id == question
    assert [b.title for b in replies[-1].buttons] == ["Volver"]
    back = await chat.press(_button(replies, "Volver"))

    assert back[-1].rule_id == "VE-033"


async def test_volver_on_ve_035_shows_the_edit_menu(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: VE-035 puts "Volver" after the language rows, and it shows VE-033."""
    await _setup(db_pool)
    chat = sales_chat(db_pool, tmp_path, CHANNELS[0], deps=sales_deps(_folders(), FakeSheet()))
    chat.erp_modules["sales"] = {
        **chat.erp_modules["sales"],
        "proforma_templates": {"es": "example-template-es-id", "en": "example-template-en-id"},
    }
    card = await chat.press(_button(await _at_terms(chat), "Usar estas"))

    replies = await _edit(chat, card, "Idioma del PDF")
    assert replies[-1].rule_id == "VE-035"
    assert [b.title for b in replies[-1].buttons] == ["Inglés", "Español", "Volver"]
    back = await chat.press(_button(replies, "Volver"))

    assert back[-1].rule_id == "VE-033"


async def test_volver_from_ve_030_leaves_the_terms_unchanged(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: after "Volver" from VE-030, a typed text does not change the terms."""
    chat, card = await _card(db_pool, tmp_path, CHANNELS[0], FakeSheet())
    (terms,) = await _row(db_pool, "SELECT terms FROM sales_versions")

    replies = await _edit(chat, card, "Condiciones de pago")
    assert replies[-1].rule_id == "VE-030"
    assert (await chat.press(_button(replies, "Volver")))[-1].rule_id == "VE-033"
    later = await chat.send("Pago al contado")

    assert "VE-032" not in [r.rule_id for r in later]
    assert await _row(db_pool, "SELECT terms FROM sales_versions") == (terms,)


async def test_volver_from_ve_034_leaves_the_days_unchanged(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: after "Volver" from VE-034, a typed number does not change the validity days."""
    chat, card = await _card(db_pool, tmp_path, CHANNELS[0], FakeSheet())
    (days,) = await _row(db_pool, "SELECT validity_days FROM sales_versions")

    replies = await _edit(chat, card, "Validez")
    assert replies[-1].rule_id == "VE-034"
    assert (await chat.press(_button(replies, "Volver")))[-1].rule_id == "VE-033"
    later = await chat.send("30")

    assert "VE-032" not in [r.rule_id for r in later]
    assert await _row(db_pool, "SELECT validity_days FROM sales_versions") == (days,)


async def test_volver_on_the_card_shows_the_list(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: VE-032 ends with "Volver", which shows VE-052."""
    chat, card = await _card(db_pool, tmp_path, CHANNELS[0], FakeSheet())

    back = await chat.press(_button(card, "Volver"))

    assert back[-1].rule_id == "VE-052"


async def test_volver_on_ve_027_shows_the_card_and_removes_no_line(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: VE-027 ends with "Volver", which shows VE-051 and keeps the lines."""
    chat, card = await _card(db_pool, tmp_path, CHANNELS[0], FakeSheet())
    await _edit(chat, card, "Cantidades")
    replies = await chat.send("10 agua ejemplo 1 l\n5 gaseosa ejemplo 500 ml")
    assert replies[-1].rule_id == "VE-007"
    (quote_id,) = await _row(db_pool, "SELECT id FROM sales_quotes")
    lines = await _row(db_pool, "SELECT count(*) FROM sales_lines")

    replies = await chat.press(f"ven_card_{quote_id}")
    assert replies[-1].rule_id == "VE-027"
    back = await chat.press(_button(replies, "Volver"))

    assert back[-1].rule_id == "VE-051"
    assert await _row(db_pool, "SELECT count(*) FROM sales_lines") == lines
