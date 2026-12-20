""" "Nueva cotización" on both channels, against real Postgres (R-Q22, R-Q23)."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    CatalogChat,
    Channel,
    clean_catalog_chat,
)
from integration.expenses_fakes import FakeFolders, FakeSheet
from integration.mail_rig import FakeMail
from integration.sales_chat import OPERATIONS, add_category, sales_chat, sales_deps
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean_sales(db_pool: Pool) -> AsyncIterator[None]:
    """No quotation or number left from another test."""
    tables = ("sales_lines", "sales_versions", "sales_quotes", "k_numbers")
    for _ in range(2):
        async with db_pool.connection() as conn:
            for table in tables:
                await conn.execute(f"DELETE FROM {table}")  # noqa: S608  fixed table names above
        if _ == 0:
            yield


async def _party(pool: Pool, name: str, kind: str = "customer", ruc: str | None = None) -> None:
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO catalog_parties (kind, short_name, currency, country, ruc, verification) "
            "VALUES (%s, %s, 'USD', 'España', %s, %s)",
            (kind, name, ruc, None if ruc is None else "unverified"),
        )


async def _quotes(pool: Pool) -> list[tuple[Any, ...]]:
    async with pool.connection() as conn:
        cursor = await conn.execute(
            "SELECT q.number, q.currency, v.terms, v.validity_days FROM sales_quotes q "
            "JOIN sales_versions v ON v.quote_id = q.id ORDER BY q.id"
        )
        return await cursor.fetchall()


async def _search(chat: CatalogChat, text: str) -> Any:
    await chat.send("/ventas")
    await chat.press("ven_new")
    return await chat.send(text)


def _button(replies: Any, title: str) -> str:
    return next(b.id for b in replies[-1].buttons if b.title == title)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_one_match_is_confirmed_and_makes_the_draft(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q23: VE-003, "Es este" creates number, record and file, then VE-006."""
    folders, sheet = FakeFolders(OPERATIONS), FakeSheet()
    folders.add_top_folder("example-operations-folder-id")
    chat = sales_chat(db_pool, tmp_path, channel, deps=sales_deps(folders, sheet))
    await _party(db_pool, "Cliente Uno SL")

    replies = await _search(chat, "uno")
    assert replies[-1].rule_id == "VE-003"
    assert "Cliente Uno SL (España)" in replies[-1].text
    pick = _button(replies, "Es este")

    replies = await chat.press(pick)

    assert replies[-1].rule_id == "VE-006"
    [(number, currency, terms, days)] = await _quotes(db_pool)
    assert re.fullmatch(r"COT-\d{4}-001", number)
    assert (currency, terms, days) == ("USD", "50 % adelanto, 50 % antes del embarque", 2)
    assert f"Ventas · {number}" in replies[-1].text
    assert [name for _, name in sheet.named].count("lines") == 1


async def test_a_customer_with_an_address_gets_the_gmail_draft_at_once(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q23, E-D358: "Es este" writes the file and leaves the Gmail draft."""
    folders, mail = FakeFolders(OPERATIONS), FakeMail()
    folders.add_top_folder("example-operations-folder-id")
    chat = sales_chat(db_pool, tmp_path, "telegram", deps=sales_deps(folders, FakeSheet(), mail))
    await _party(db_pool, "Cliente Uno SL")
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE catalog_parties SET emails = ARRAY['cliente@example.com']")

    await chat.press(_button(await _search(chat, "uno"), "Es este"))

    async with db_pool.connection() as conn:
        row = await (await conn.execute("SELECT draft_id FROM sales_versions")).fetchone()
    assert row is not None
    assert row[0] is not None


async def test_a_second_press_makes_no_second_record(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q22: "Es este" twice takes one number."""
    chat = sales_chat(db_pool, tmp_path, "telegram")
    await _party(db_pool, "Cliente Uno SL")
    pick = _button(await _search(chat, "uno"), "Es este")

    await chat.press(pick)
    await chat.press(pick)

    assert len(await _quotes(db_pool)) == 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_several_matches_are_a_list_with_mas(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-K45, R-K46, R-Q23, R-Q19: eight rows, "Más" and "Volver"; page 2 has one "Volver" to the first."""
    chat = sales_chat(db_pool, tmp_path, channel)
    for n in range(11):
        await _party(db_pool, f"Cliente {n:02d}")

    first = await _search(chat, "cliente")

    assert first[-1].rule_id == "VE-004"
    assert len(first[-1].buttons) <= 10
    assert [b.title for b in first[-1].buttons] == [f"Cliente {n:02d}" for n in range(8)] + ["Más", "Volver"]
    later = await chat.press(_button(first, "Más"))
    assert len(later[-1].buttons) <= 10
    assert [b.title for b in later[-1].buttons] == ["Cliente 08", "Cliente 09", "Cliente 10", "Volver"]
    assert [b.title for b in later[-1].buttons].count("Volver") == 1
    back = await chat.press(_button(later, "Volver"))
    assert [b.id for b in back[-1].buttons] == [b.id for b in first[-1].buttons]
    replies = await chat.press(_button(back, "Más"))
    replies = await chat.press(_button(replies, "Cliente 10"))
    assert replies[-1].rule_id == "VE-003"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_the_customer_question_opens_the_menu(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: VE-002 carries "Volver", which answers VE-001."""
    chat = sales_chat(db_pool, tmp_path, channel)
    await chat.send("/ventas")

    asked = await chat.press("ven_new")
    home = await chat.press(_button(asked, "Volver"))

    assert asked[-1].rule_id == "VE-002"
    assert [b.title for b in asked[-1].buttons] == ["Volver"]
    assert [r.rule_id for r in home] == ["VE-001"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_no_customer_found_opens_the_menu(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: VE-005 carries "Volver", which answers VE-001."""
    chat = sales_chat(db_pool, tmp_path, channel)
    await _party(db_pool, "Cliente Uno SL")

    missed = await _search(chat, "nadie")
    home = await chat.press(_button(missed, "Volver"))

    assert missed[-1].rule_id == "VE-005"
    assert [b.title for b in missed[-1].buttons] == ["Volver"]
    assert [r.rule_id for r in home] == ["VE-001"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_ve_004_page_one_offers_volver_to_the_customer_question(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: VE-004 page 1 ends with "Volver" to VE-002 and has at most 10 rows."""
    chat = sales_chat(db_pool, tmp_path, channel)
    for n in range(11):
        await _party(db_pool, f"Cliente {n:02d}")

    first = await _search(chat, "cliente")
    asked = await chat.press(_button(first, "Volver"))

    assert first[-1].rule_id == "VE-004"
    assert len(first[-1].buttons) <= 10
    assert [b.title for b in first[-1].buttons] == [f"Cliente {n:02d}" for n in range(8)] + ["Más", "Volver"]
    assert first[-1].buttons[-1].id == "ven_new"
    assert [r.rule_id for r in asked] == ["VE-002"]


async def _category_list(pool: Pool, tmp_path: Path, channel: Channel, count: int) -> tuple[CatalogChat, Any]:
    """A draft with an unknown line; return the chat and its VE-011 list of ``count`` categories."""
    for n in range(count):
        await add_category(pool, f"Categoria {n:02d}")
    folders = FakeFolders(OPERATIONS)
    folders.add_top_folder("example-operations-folder-id")
    chat = sales_chat(pool, tmp_path, channel, deps=sales_deps(folders, FakeSheet()))
    await _party(pool, "Cliente Uno SL")
    await chat.send("/ventas")
    await chat.press("ven_new")
    replies = await chat.press(_button(await chat.send("uno"), "Es este"))
    assert replies[-1].rule_id == "VE-006"
    replies = await chat.send("10 producto raro")
    assert replies[-1].rule_id == "VE-009"
    replies = await chat.press(_button(replies, "Crear producto"))
    assert replies[-1].rule_id == "VE-010"
    return chat, await chat.send("Producto raro 1 kg")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_later_new_product_category_page_has_volver_to_the_first_page(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K45: VE-011 page 2 has "Volver" to page 1, and no page has over 10 rows."""
    chat, first = await _category_list(db_pool, tmp_path, channel, 10)

    assert first[-1].rule_id == "VE-011"
    assert len(first[-1].buttons) <= 10
    titles = [f"Categoria {n:02d}" for n in range(8)] + ["Más", "Volver"]
    assert [b.title for b in first[-1].buttons] == titles
    later = await chat.press(_button(first, "Más"))
    assert len(later[-1].buttons) <= 10
    assert [b.title for b in later[-1].buttons] == ["Categoria 08", "Categoria 09", "Volver"]
    back = await chat.press(_button(later, "Volver"))
    assert [b.id for b in back[-1].buttons] == [b.id for b in first[-1].buttons]


async def test_no_match_asks_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q23: VE-005, and the next text is searched too."""
    chat = sales_chat(db_pool, tmp_path, "telegram")
    await _party(db_pool, "Cliente Uno SL")

    assert (await _search(chat, "nadie"))[-1].rule_id == "VE-005"
    assert (await chat.send("uno"))[-1].rule_id == "VE-003"


async def test_matching_suppliers_do_not_hide_the_customer(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q18, E-D271: only customers are searched."""
    chat = sales_chat(db_pool, tmp_path, "telegram")
    for n in range(9):
        await _party(db_pool, f"Alfa {n}", kind="supplier", ruc=f"2099999990{n}")
    await _party(db_pool, "Alfa Cliente")

    replies = await _search(chat, "alfa")

    assert replies[-1].rule_id == "VE-003"
    assert "Alfa Cliente" in replies[-1].text


async def test_unreadable_folder_names_make_no_record(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q22: without the names there is no number."""
    folders = FakeFolders(OPERATIONS)
    folders.fail("children")
    chat = sales_chat(db_pool, tmp_path, "telegram", deps=sales_deps(folders))
    await _party(db_pool, "Cliente Uno SL")

    confirm = _button(await _search(chat, "uno"), "Es este")
    replies = await chat.press(confirm)

    assert replies[-1].rule_id == "VE-092"
    assert await _quotes(db_pool) == []
    assert await chat.press(confirm), "a second press is answered, not ignored"


async def test_long_legal_names_are_cut_in_the_list(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q19: a button description over the channel's limit does not stop the screen."""
    chat = sales_chat(db_pool, tmp_path, "whatsapp", deps=sales_deps(FakeFolders(OPERATIONS)))
    for word in ("Alfa", "Beta"):
        await _party(db_pool, f"Comercializadora {word}")
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE catalog_parties SET legal_name = repeat('Internacional ', 6)")

    replies = await _search(chat, "comercializadora")

    assert max(len(button.description or "") for button in replies[-1].buttons) == 72


async def test_a_drive_failure_keeps_the_record(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q30: the record stays and the lines are still asked."""
    folders = FakeFolders(OPERATIONS)
    folders.add_top_folder("example-operations-folder-id")
    folders.fail("copy_file")
    chat = sales_chat(db_pool, tmp_path, "telegram", deps=sales_deps(folders))
    await _party(db_pool, "Cliente Uno SL")

    replies = await chat.press(_button(await _search(chat, "uno"), "Es este"))

    assert replies[-1].rule_id == "VE-006"
    assert len(await _quotes(db_pool)) == 1
