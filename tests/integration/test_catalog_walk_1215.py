"""R-C1 to R-C27: wrong turns across catalog screens, on both channels (the catalog walk of 2026-12-15).

Each test starts a flow, leaves it or repeats a press, then presses a button or sends text from the old
screen. What is stored is counted in the database, because a stale press must write nothing.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    SENDER,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from invoicebot.kernel.store import db_now, grant
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.catalog import api, parties, prices, products

pytestmark = pytest.mark.asyncio(loop_scope="session")

type Pool = AsyncConnectionPool[AsyncConnection[Any]]

FACTORIES = {**AVAILABLE, "catalog": api.build}
NOW = datetime(2026, 12, 15, 15, 0, tzinfo=UTC)
CATEGORY = "Bebidas"
PRODUCT = "Kola Ejemplo 2.25 L"
SUPPLIER = "Distribuidora Este"


@pytest.fixture
def chat(db_pool: Pool, tmp_path: Path, channel: Channel) -> CatalogChat:
    deps = ModuleDeps(sunat=catalog_fake_sunat(), company_ruc=COMPANY_RUC)
    return CatalogChat(db_pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=OWNER)


@pytest.fixture
def cleaner(db_pool: Pool, tmp_path: Path, channel: Channel) -> CatalogChat:
    """A person given "Catálogo" and not ``admin``."""
    deps = ModuleDeps(sunat=catalog_fake_sunat(), company_ruc=COMPANY_RUC)
    return CatalogChat(db_pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=SENDER)


def _rules(replies: Replies) -> list[str | None]:
    return [sent.rule_id for sent in replies]


def _titles(replies: Replies) -> list[str]:
    return [b.title for sent in replies for b in sent.buttons]


def _button(replies: Replies, title: str) -> str:
    found = [b.id for sent in replies for b in sent.buttons if b.title == title]
    assert found, f"no button {title!r} in {_titles(replies)}"
    return found[0]


async def _count(pool: Pool, sql: str) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute(sql)
        row = await cur.fetchone()
        assert row is not None
        return int(row[0])


async def _seed_category(pool: Pool) -> int:
    async with pool.connection() as conn:
        group = (await parties.groups(conn))[0]
        return (await parties.add_category(conn, group.id, CATEGORY, actor=OWNER, now=NOW)).id


async def _seed_product(pool: Pool, name: str = PRODUCT, key: str = "kola ejemplo") -> int:
    async with pool.connection() as conn:
        categories = await parties.categories(conn)
        category = categories[0].id if categories else None
    if category is None:
        category = await _seed_category(pool)
    async with pool.connection() as conn:
        new = products.NewProduct(name, category, "caja", "caja", 6, key, "typed", None)
        return (await products.add_product(conn, new, actor=OWNER, now=NOW)).id


async def _seed_supplier(pool: Pool, ruc: str = "20000000001", name: str = SUPPLIER) -> int:
    async with pool.connection() as conn:
        categories = await parties.categories(conn)
    category = categories[0].id if categories else await _seed_category(pool)
    async with pool.connection() as conn:
        new = parties.NewSupplier(ruc, name, None, None, None, None, "unverified", None, (category,))
        return (await parties.add_supplier(conn, new, actor=OWNER, now=NOW)).id


async def _seed_price(pool: Pool, product: int, supplier: int, amount: str = "31.20") -> None:
    async with pool.connection() as conn:
        new = prices.NewPrice(
            product, supplier, Decimal(amount), "PEN", "caja", date(2026, 9, 1), "typed", OWNER
        )
        await prices.add_price(conn, new, actor=OWNER, now=NOW)


# --- a flow left with Salir or the command, then its old buttons ---


@pytest.mark.parametrize("channel", CHANNELS)
async def test_product_flow_left_with_salir_writes_nothing_from_its_old_buttons(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C22, R-C8: after Salir, the category and unit buttons of the unfinished product make nothing."""
    await _seed_category(db_pool)
    await chat.press("cat_newproduct")
    categories = await chat.send("Caja demo 450")
    units = await chat.press(_button(categories, CATEGORY))
    left = await chat.press("cat_exit")

    stale = [await chat.press(b.id) for sent in (*categories, *units) for b in sent.buttons]

    assert _rules(categories) == ["CA-163"]
    assert _rules(units) == ["CA-164"]
    assert _rules(left) == ["CA-210"]
    assert all("CA-014" not in _rules(replies) for replies in stale)
    assert all(replies for replies in stale)
    assert await _count(db_pool, "SELECT count(*) FROM catalog_products") == 0


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_name_typed_after_the_command_is_a_search_not_a_product(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C4: the command ends a product flow, so the name typed again is searched on the home."""
    await _seed_category(db_pool)
    await chat.press("cat_newproduct")
    await chat.send("Caja demo 450")
    home = await chat.send("/catalogo")
    typed = await chat.send("Caja demo 450")

    assert _rules(home) == ["CA-001"]
    assert _rules(typed) == ["CA-013"]
    assert await _count(db_pool, "SELECT count(*) FROM catalog_products") == 0


@pytest.mark.parametrize("channel", CHANNELS)
async def test_supplier_flow_left_by_the_command_saves_nothing_from_old_buttons(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C6, R-C22: the suggested name and "Escribir otro" of a left supplier flow save nothing."""
    await _seed_category(db_pool)
    await chat.press("cat_newsupplier")
    asked = await chat.send("20000000001")
    await chat.send("/catalogo")

    stale = [await chat.press(b.id) for sent in asked for b in sent.buttons]
    typed = await chat.send("Cajas demo")

    assert _rules(asked) == ["CA-010"]
    assert all(replies for replies in stale)
    assert all("CA-011" not in _rules(replies) for replies in stale)
    assert "CA-011" not in _rules(typed)
    assert await _count(db_pool, "SELECT count(*) FROM catalog_parties") == 0


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_category_flow_left_with_salir_creates_nothing_when_the_name_is_typed(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C11: Salir ends "Nueva categoría"; the name typed afterwards is not a category."""
    categories = await chat.press("cat_categories")
    group = await chat.press(_button(categories, "Nueva categoría"))
    await chat.press("cat_exit")

    typed = await chat.send("Embalaje demo")
    old_group = [await chat.press(b.id) for sent in group for b in sent.buttons]

    assert _rules(group) == ["CA-191"]
    assert "CA-192" not in _rules(typed)
    assert all("CA-192" not in _rules(replies) for replies in old_group)
    assert await _count(db_pool, "SELECT count(*) FROM catalog_categories WHERE name = 'Embalaje demo'") == 0


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_customer_flow_left_by_the_command_saves_nothing_from_old_buttons(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C10, R-C22: the country and currency buttons of a left new customer save nothing."""
    await chat.press("cat_newcustomer")
    country = await chat.send("Hostelería Ejemplo SL")
    await chat.send("/catalogo")

    stale = [await chat.press(b.id) for sent in country for b in sent.buttons]
    await chat.send("Hostelería Ejemplo SL")

    assert _rules(country) == ["CA-151"]
    assert all(replies for replies in stale)
    assert await _count(db_pool, "SELECT count(*) FROM catalog_parties") == 0


# --- prices: cancel, leave, repeat ---


@pytest.mark.parametrize("channel", CHANNELS)
async def test_leaving_a_price_correction_stores_nothing_for_the_amount_typed_after(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C17: "Volver" and the command both end a correction; the amount typed after adds no row."""
    product = await _seed_product(db_pool)
    supplier = await _seed_supplier(db_pool)
    await _seed_price(db_pool, product, supplier)

    pick = await chat.press(f"cat_pricefix_{product}")
    row = await chat.press(pick[0].buttons[0].id)
    back = await chat.press(f"cat_prices_{product}")
    typed_after_back = await chat.send("50")
    pick_again = await chat.press(f"cat_pricefix_{product}")
    await chat.press(pick_again[0].buttons[0].id)
    await chat.send("/catalogo")
    typed_after_command = await chat.send("50")
    old_row = await chat.press(pick_again[0].buttons[0].id)

    assert _rules(pick) == ["CA-186"]
    assert _rules(row) == ["CA-187"]
    assert "CA-188" not in _rules(back) + _rules(typed_after_back)
    assert "CA-188" not in _rules(typed_after_command) + _rules(old_row)
    assert await _count(db_pool, "SELECT count(*) FROM catalog_prices") == 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_price_amount_typed_after_leaving_the_amount_question_adds_nothing(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C17: with the command sent at the amount question, the number typed next is not a price."""
    product = await _seed_product(db_pool)
    supplier = await _seed_supplier(db_pool)
    await _seed_price(db_pool, product, supplier)

    suppliers = await chat.press(f"cat_pricenew_{product}")
    amount = await chat.press(_button(suppliers, SUPPLIER))
    await chat.send("/catalogo")
    typed = await chat.send("45.50")
    old_supplier = await chat.press(_button(suppliers, SUPPLIER))

    assert _rules(amount) == ["CA-184"]
    assert "CA-016" not in _rules(typed) + _rules(old_supplier)
    assert await _count(db_pool, "SELECT count(*) FROM catalog_prices") == 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_repeated_amount_adds_one_price_and_the_second_text_is_not_a_price(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C17: after the price is saved the focus is the history, so the same amount sent again adds none."""
    product = await _seed_product(db_pool)
    await _seed_supplier(db_pool)

    suppliers = await chat.press(f"cat_pricenew_{product}")
    # No priced supplier yet: the supplier is found by name.
    found = await chat.press(_button(suppliers, "Otro proveedor"))
    picked = await chat.send("Distribuidora")
    await chat.press(_button(picked, SUPPLIER))
    first = await chat.send("45.50")
    second = await chat.send("45.50")

    assert _rules(found) == ["CA-183"]
    assert "CA-016" in _rules(first)
    assert "CA-016" not in _rules(second)
    assert await _count(db_pool, "SELECT count(*) FROM catalog_prices") == 1


# --- hide, show, restore, merge: repeated presses ---


@pytest.mark.parametrize("channel", CHANNELS)
async def test_showing_twice_and_hiding_twice_change_the_record_once(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C16, R-C27: a repeated "Ocultar" or "Mostrar" writes no second audit row or version."""
    supplier = await _seed_supplier(db_pool)

    await chat.press(f"cat_suphide_{supplier}")
    await chat.press(f"cat_suphide_yes_{supplier}")
    again = await chat.press(f"cat_suphide_yes_{supplier}")
    hidden_rows = await _count(db_pool, "SELECT count(*) FROM k_audit WHERE action = 'hidden'")
    await chat.press(f"cat_suphide_show_{supplier}")
    shown_again = await chat.press(f"cat_suphide_show_{supplier}")
    shown_rows = await _count(db_pool, "SELECT count(*) FROM k_audit WHERE action = 'shown'")

    assert _rules(again) == ["CA-012"]
    assert hidden_rows == 1
    assert shown_rows == 1
    assert "CA-196" in _rules(shown_again)
    assert await _count(db_pool, "SELECT count(*) FROM catalog_parties WHERE hidden_at IS NOT NULL") == 0


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_second_unir_press_merges_once(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C16: "Unir" pressed twice, or sent again by the channel, merges one pair and writes one row."""
    kept = await _seed_product(db_pool)
    other = await _seed_product(db_pool, "Kola Ejemplo 2.25", "kola ejemplo b")

    await chat.press(f"cat_prodmerge_{kept}")
    matches = await chat.send("Kola")
    await chat.press(_button(matches, "Kola Ejemplo 2.25"))
    first = await chat.press(f"cat_produnite_{other}")
    second = await chat.press(f"cat_produnite_{other}")
    redelivered = await chat.redeliver()

    assert "CA-021" in _rules(first)
    assert "CA-021" not in _rules(second)
    assert redelivered == []
    assert await _count(db_pool, "SELECT count(*) FROM k_audit WHERE action = 'product_merged'") == 1
    assert await _count(db_pool, "SELECT count(*) FROM catalog_products WHERE merged_into IS NOT NULL") == 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_merge_confirmation_survives_the_command_but_not_a_changed_pair(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C16: after the command, an old "Unir" asks nothing and merges nothing."""
    kept = await _seed_product(db_pool)
    other = await _seed_product(db_pool, "Kola Ejemplo 2.25", "kola ejemplo b")

    await chat.press(f"cat_prodmerge_{kept}")
    matches = await chat.send("Kola")
    await chat.press(_button(matches, "Kola Ejemplo 2.25"))
    await chat.send("/catalogo")
    stale = await chat.press(f"cat_produnite_{other}")

    assert "CA-021" not in _rules(stale)
    assert stale
    assert await _count(db_pool, "SELECT count(*) FROM catalog_products WHERE merged_into IS NOT NULL") == 0


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_restore_confirmed_twice_restores_once(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C27: after a restore, a second "Sí, restaurar" asks again: no version, no later change undone."""
    supplier = await _seed_supplier(db_pool)
    await chat.press(f"cat_suphide_{supplier}")
    await chat.press(f"cat_suphide_yes_{supplier}")

    history = await chat.press(f"cat_history_supplier_{supplier}")
    newest = await chat.press(history[0].buttons[0].id)
    asked = await chat.press(_button(newest, "Restaurar versión"))
    done = await chat.press(_button(asked, "Sí, restaurar"))
    versions = await _count(db_pool, "SELECT count(*) FROM catalog_versions")
    async with db_pool.connection() as conn:
        # Another person hides it again before the second press arrives.
        await parties.hide_party(conn, supplier, True, actor=OWNER, now=NOW)
    versions += 1
    again = await chat.press(_button(asked, "Sí, restaurar"))

    assert _rules(asked) == ["CA-558"]
    assert "CA-559" in _rules(done)
    assert _rules(again) == ["CA-558"]
    assert await _count(db_pool, "SELECT count(*) FROM catalog_versions") == versions
    assert await _count(db_pool, "SELECT count(*) FROM catalog_parties WHERE hidden_at IS NOT NULL") == 1


# --- a person who may do only part ---


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_cleaner_walks_the_catalog_but_not_the_bank_or_the_owners_back_button(
    cleaner: CatalogChat, db_pool: Pool
) -> None:
    """R-C18: with "Catálogo" alone, the home ends in Salir and a typed bank press is refused to the home."""
    await cleaner.ready()
    async with db_pool.connection() as conn:
        await grant(conn, SENDER, "catalogo", OWNER, await db_now(conn))
    supplier = await _seed_supplier(db_pool)

    home = await cleaner.send("/catalogo")
    card = await cleaner.press(f"cat_supplier_{supplier}")
    bank = await cleaner.press(f"cat_supbankcur_{supplier}_pen")

    assert _titles(home)[-1] == "Salir"
    assert _rules(card) == ["CA-120"]
    assert "Cuenta bancaria" not in " ".join(_titles(card))
    assert _rules(bank) == ["CA-219", "CA-001"]
