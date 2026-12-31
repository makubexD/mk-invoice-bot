"""The catalog's home, search and lists on both channels, against real Postgres (R-C3, R-C4)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from code_key import CODE_KEY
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
from integration.catalog_db import COMPANY_RUC, SEEDED_GROUPS, catalog_fake_sunat
from invoicebot.config.loader import load_config
from invoicebot.kernel import store as kernel_store
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.wiring import ModuleDeps, erp_wiring
from invoicebot.modules import AVAILABLE
from invoicebot.modules.catalog import api, doubts, parties, products
from invoicebot.modules.catalog.back import REASK
from invoicebot.modules.catalog.match import DoubtCandidate
from invoicebot.modules.catalog.normalize import load_dictionary, normalize
from invoicebot.modules.catalog.rights import CatalogDenied

pytestmark = pytest.mark.asyncio(loop_scope="session")

FACTORIES = {**AVAILABLE, "catalog": api.build}
NOW = datetime(2026, 12, 1, tzinfo=UTC)
_EXAMPLE_CONFIG = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
_PRODUCT_NAMES = ("INCA KOLA 500ML PQ X 12", "Kola Inglesa 2.25 L · caja x6", "Panetón 900 g caja x6")


def _deps() -> ModuleDeps:
    return ModuleDeps(sunat=catalog_fake_sunat(), company_ruc=COMPANY_RUC)


def _supplier(
    ruc: str, short_name: str, category_id: int, *, condicion: str = "HABIDO"
) -> parties.NewSupplier:
    return parties.NewSupplier(
        ruc=ruc,
        short_name=short_name,
        legal_name=f"{short_name} S.A.C.",
        estado="ACTIVO",
        condicion=condicion,
        address=None,
        verification="verified",
        checked_at=NOW,
        category_ids=(category_id,),
    )


async def _add_category(conn: AsyncConnection[Any], name: str) -> int:
    group = next(g for g in await parties.groups(conn) if g.name == SEEDED_GROUPS[0])
    return (await parties.add_category(conn, group.id, name, actor=OWNER, now=NOW)).id


async def _add_product(conn: AsyncConnection[Any], name: str, category_id: int) -> int:
    key = normalize(name, load_dictionary(None))
    new = products.NewProduct(name, category_id, None, None, 1, key.key, "typed", None)
    return (await products.add_product(conn, new, actor=OWNER, now=NOW)).id


@pytest_asyncio.fixture(loop_scope="session")
async def seeded(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """Two suppliers, one customer, a "Bebidas" category with two products, a third and one doubt."""
    async with db_pool.connection() as conn:
        drinks = await _add_category(conn, "Bebidas")
        for ruc, name in (("20000000001", "Bebidas Ejemplo"), ("20000000028", "Cajas Ejemplo")):
            await parties.add_supplier(conn, _supplier(ruc, name, drinks), actor=OWNER, now=NOW)
        customer = parties.NewCustomer("Cliente Ejemplo", "Chile", None, None, "USD")
        await parties.add_customer(conn, customer, actor=OWNER, now=NOW)
        sweets = await _add_category(conn, "Dulces")
        first = await _add_product(conn, _PRODUCT_NAMES[0], drinks)
        second = await _add_product(conn, _PRODUCT_NAMES[1], drinks)
        await _add_product(conn, _PRODUCT_NAMES[2], sweets)
        await doubts.add_doubts(conn, first, [DoubtCandidate(second, 0.8, "size")])


@pytest.fixture
def chat(db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, channel: Channel) -> CatalogChat:
    return CatalogChat(db_pool, tmp_path, channel, factories=FACTORIES, deps=_deps(), sender=OWNER)


def _only(replies: Replies) -> tuple[str | None, str, list[str]]:
    """Return the one reply's rule id, text and row titles, checking the channel limits (R-C22)."""
    assert len(replies) == 1
    sent = replies[0]
    titles = [button.title for button in sent.buttons]
    assert len(titles) <= 10
    assert all(len(title) <= 20 for title in titles)
    assert not sent.buttons or len(sent.text) <= 1024
    return sent.rule_id, sent.text, titles


@pytest.mark.parametrize("channel", CHANNELS)
async def test_home_shows_counts_and_sections(chat: CatalogChat, seeded: None) -> None:
    """R-C3: the home counts the records and lists the seven rows, and "Volver" goes to admin."""
    replies = await chat.press("cat_open")

    rule_id, text, titles = _only(replies)
    assert rule_id == "CA-001"
    assert text == ("Catálogo\nProveedores: 2 · Clientes: 1 · Productos: 3 · Dudas por revisar: 1")
    assert titles == [
        "Proveedores",
        "Clientes",
        "Productos",
        "Categorías",
        "Revisar dudas (1)",
        "Correos de facturas",
        "Historial",
        "Volver",
    ]
    assert replies[0].buttons[-1].id == "ad_menu"
    assert _only(await chat.press("ad_menu"))[0] == "AD-001"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_typed_text_lists_the_hits(chat: CatalogChat, seeded: None) -> None:
    """R-C4: typed text finds suppliers and categories and offers a new supplier."""
    await chat.press("cat_open")

    rule_id, text, titles = _only(await chat.send("bebidas"))

    assert rule_id == "CA-101"
    assert text.endswith("Encontré:\n1. Proveedor · Bebidas Ejemplo\n2. Categoría · Bebidas (productos: 2)")
    assert titles == ["Bebidas Ejemplo", "Bebidas", "Nuevo proveedor", "Volver"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_typed_text_leaves_vendors_out(
    chat: CatalogChat, seeded: None, db_pool: AsyncConnectionPool[AsyncConnection[Any]]
) -> None:
    """R-C4: a vendor has no catalog card, so the home lists the other hits and does not fail on it."""
    vendor = parties.NewVendor("Taxi Bebidas")
    async with db_pool.connection() as conn:
        await parties.add_vendor(conn, vendor, actor=OWNER, now=NOW)
    await chat.press("cat_open")

    rule_id, _, titles = _only(await chat.send("bebidas"))

    assert rule_id == "CA-101"
    assert titles == ["Bebidas Ejemplo", "Bebidas", "Nuevo proveedor", "Volver"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_unknown_text_offers_to_create_or_search_similar(chat: CatalogChat, seeded: None) -> None:
    """R-C4: a text nothing holds offers "Crear producto" and "Buscar parecido"."""
    await chat.press("cat_open")

    rule_id, text, titles = _only(await chat.send("zzz"))

    assert rule_id == "CA-013"
    assert text.endswith('No tengo "zzz". ¿Lo creo?')
    assert titles == ["Crear producto", "Buscar parecido"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_search_similar_ranks_close_names(chat: CatalogChat, seeded: None) -> None:
    """R-C4: "Buscar parecido" lists names scoring at least 0.5, best first."""
    await chat.press("cat_open")
    assert _only(await chat.send("kola inca 600 ml"))[0] == "CA-013"

    rule_id, text, titles = _only(await chat.press("cat_similar"))

    assert rule_id == "CA-102"
    assert text.endswith(f'Parecidos a "kola inca 600 ml":\n1. {_PRODUCT_NAMES[0]}\n2. {_PRODUCT_NAMES[1]}')
    assert titles == ["INCA KOLA 500ML PQ…", "Kola Inglesa 2.25 L…", "Volver"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_search_similar_with_nothing_close(chat: CatalogChat, seeded: None) -> None:
    """R-C4: with nothing close, "Buscar parecido" offers to create the product."""
    await chat.press("cat_open")
    await chat.send("qqqqqqqq")

    rule_id, _, titles = _only(await chat.press("cat_similar"))

    assert rule_id == "CA-103"
    assert titles == ["Crear producto", "Volver"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_one_character_asks_for_more(chat: CatalogChat, seeded: None) -> None:
    """R-C4: under 2 characters nothing is searched."""
    await chat.press("cat_open")

    assert _only(await chat.send("x"))[0] == "CA-104"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_search_words_question_shows_volver_to_the_menu(
    chat: CatalogChat, seeded: None, db_pool: AsyncConnectionPool[AsyncConnection[Any]]
) -> None:
    """R-K46: CA-104 ends with "Volver"; pressing it opens the catalog menu and ends the question."""
    await chat.press("cat_open")
    question = await chat.send("x")
    rule_id, _, titles = _only(question)
    assert (rule_id, titles) == ("CA-104", ["Volver"])

    pressed = await chat.press(question[0].buttons[-1].id)
    async with db_pool.connection() as conn:
        focus = await kernel_store.get_focus(conn, OWNER)

    assert _only(pressed)[0] == "CA-001"
    assert focus is not None
    assert focus.step == "home"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_word_typed_at_the_search_question_searches(chat: CatalogChat, seeded: None) -> None:
    """R-K46, R-C4: a word typed at the CA-104 question searches the screen it came from."""
    await chat.press("cat_open")
    assert _only(await chat.send("x"))[0] == "CA-104"

    rule_id, _, titles = _only(await chat.send("bebidas"))
    assert rule_id == "CA-101"
    assert titles == ["Bebidas Ejemplo", "Bebidas", "Nuevo proveedor", "Volver"]

    await chat.press("cat_suppliers")
    assert _only(await chat.send("x"))[0] == "CA-104"
    rule_id, _, titles = _only(await chat.send("bebidas"))
    assert (rule_id, titles) == ("CA-101", ["Bebidas Ejemplo", "Nuevo proveedor", "Volver"])


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_stale_volver_on_the_search_question_asks_it_again(chat: CatalogChat, seeded: None) -> None:
    """R-K46: "Volver" of another token on CA-104 asks the search question again."""
    await chat.press("cat_open")
    asked = await chat.send("x")
    pressed_id = asked[0].buttons[-1].id
    step, _, token = pressed_id.removeprefix("cat_back_0.").rpartition("_")

    replies = await chat.press(f"cat_back_0.{step}_{int(token) + 1}")

    rule_id, _, titles = _only(replies)
    assert (rule_id, titles) == ("CA-104", ["Volver"])


async def test_the_search_words_reask_checks_the_typed_steps_right() -> None:
    """R-K46, R-C18: re-asking CA-104 checks the right of the typed step it came from."""
    step = "search"
    state: dict[str, Any] = {
        "screen": "suppliers",
        "ask": 1,
        "field": step,
        "draft": {"ask": 1},
    }
    ctx: Any = SimpleNamespace(areas=frozenset())

    with pytest.raises(CatalogDenied):
        await REASK[step](ctx, SimpleNamespace(), state)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_supplier_list_pages_and_marks_flagged(
    chat: CatalogChat, db_pool: AsyncConnectionPool[AsyncConnection[Any]]
) -> None:
    """R-C7: 12 suppliers show 6 at a time, a flagged one marked, a cut name written out."""
    rucs = [f"2000000{n:04d}" for n in range(12)]
    async with db_pool.connection() as conn:
        category = await _add_category(conn, "Varios")
        flagged = _supplier(rucs[0], "Proveedor 00 de nombre largo", category, condicion="NO HABIDO")
        await parties.add_supplier(conn, flagged, actor=OWNER, now=NOW)
        for number, ruc in enumerate(rucs[1:], start=1):
            await parties.add_supplier(
                conn, _supplier(ruc, f"Proveedor {number:02d}", category), actor=OWNER, now=NOW
            )
    await chat.press("cat_open")

    first = await chat.press("cat_suppliers")
    rule_id, text, titles = _only(first)

    assert rule_id == "CA-105"
    assert text.endswith(
        "Proveedores: 12. Escribe parte de un nombre para buscar.\nProveedor 00 de nombre largo"
    )
    assert titles == [
        "⚠ Proveedor 00 de n…",
        *(f"Proveedor {n:02d}" for n in range(1, 6)),
        "Más",
        "Nuevo proveedor",
        "Ocultos",
        "Volver",
    ]
    more = first[0].buttons[6]
    assert _only(await chat.press(more.id))[2] == [
        *(f"Proveedor {n:02d}" for n in range(6, 12)),
        "Nuevo proveedor",
        "Ocultos",
        "Volver",
    ]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_search_hits_mark_a_flagged_supplier(
    chat: CatalogChat, db_pool: AsyncConnectionPool[AsyncConnection[Any]]
) -> None:
    """R-C7: a search result carries the mark on its row and its line; an active, found one does not."""
    async with db_pool.connection() as conn:
        category = await _add_category(conn, "Varios")
        bad = _supplier("20000000001", "Aviso Uno", category, condicion="NO HABIDO")
        await parties.add_supplier(conn, bad, actor=OWNER, now=NOW)
        await parties.add_supplier(
            conn, _supplier("20000000002", "Aviso Dos", category), actor=OWNER, now=NOW
        )
    await chat.press("cat_open")

    rule_id, text, titles = _only(await chat.send("aviso"))

    assert rule_id == "CA-101"
    assert "Proveedor · Aviso Uno ⚠ no habido" in text
    assert "Proveedor · Aviso Dos\n" in f"{text}\n"
    assert titles[:2] == ["Aviso Dos", "⚠ Aviso Uno"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_home_search_pages_by_seven_and_list_search_keeps_its_kind(
    chat: CatalogChat, db_pool: AsyncConnectionPool[AsyncConnection[Any]]
) -> None:
    """R-C4: "Más" gives the next 7 hits of the same text; a list searches its own kind only."""
    async with db_pool.connection() as conn:
        category = await _add_category(conn, "Varios")
        for number in range(9):
            await _add_product(conn, f"Galleta {number}", category)
        await parties.add_supplier(
            conn, _supplier("20000000001", "Galleta SAC", category), actor=OWNER, now=NOW
        )
    await chat.press("cat_open")

    first = await chat.send("galleta")
    assert _only(first)[2][-3:] == ["Más", "Nuevo proveedor", "Volver"]
    assert len(first[0].buttons) == 10
    second = await chat.press(first[0].buttons[7].id)
    assert _only(second)[2] == ["Galleta 6", "Galleta 7", "Galleta 8", "Nuevo proveedor", "Volver"]

    await chat.press("cat_suppliers")
    assert _only(await chat.send("galleta"))[2] == ["Galleta SAC", "Nuevo proveedor", "Volver"]
    rule_id, _, titles = _only(await chat.send("zzz"))
    assert (rule_id, titles) == ("CA-103", ["Nuevo proveedor", "Volver"])


@pytest.mark.parametrize("channel", CHANNELS)
async def test_non_admin_cannot_open_the_catalog(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, channel: Channel
) -> None:
    """R-C18: a person without the admin area gets K-002."""
    daniel = CatalogChat(db_pool, tmp_path, channel, factories=FACTORIES, deps=_deps(), sender=SENDER)

    replies = await daniel.press("cat_open")

    assert [sent.rule_id for sent in replies] == ["K-002"]


async def test_build_without_deps_is_refused() -> None:
    """R-C1: the catalog needs the SUNAT port."""
    erp = ErpConfig(enabled=("catalog",))

    with pytest.raises(ValueError, match="SUNAT port"):
        api.build(erp, Roles(None, frozenset()), None)


async def test_missing_dictionary_is_a_value_error() -> None:
    """R-C1: a dictionary that cannot be read turns the modules off, not the app."""
    erp = ErpConfig(enabled=("catalog",), modules={"catalog": {"dictionary": "/nonexistent.yaml"}})

    with pytest.raises(ValueError, match="catalog dictionary"):
        api.build(erp, Roles(None, frozenset()), _deps())


async def test_dictionary_that_is_not_yaml_is_a_value_error(tmp_path: Path) -> None:
    """R-K17: a broken dictionary file turns the modules off, not the app."""
    broken = tmp_path / "dictionary.yaml"
    broken.write_text("units: [", encoding="utf-8")
    erp = ErpConfig(enabled=("catalog",), modules={"catalog": {"dictionary": str(broken)}})

    with pytest.raises(ValueError, match="not valid YAML"):
        api.build(erp, Roles(None, frozenset()), _deps())


async def test_bad_settings_leave_erp_off(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-C1: a bad threshold in erp.yaml turns ERP off."""
    (tmp_path / "erp.yaml").write_text(
        "enabled: [catalog]\nmodules: {catalog: {alias_threshold: 2}}\n", encoding="utf-8"
    )

    wiring = await erp_wiring(
        db_pool, tmp_path, load_config(_EXAMPLE_CONFIG), FACTORIES, deps=_deps(), code_key=CODE_KEY
    )

    assert wiring is None


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_forged_page_number_opens_the_first_page(
    chat: CatalogChat, db_pool: AsyncConnectionPool[AsyncConnection[Any]]
) -> None:
    """R-C4: a page number of 20 digits in a button id answers the first page, never an error."""
    async with db_pool.connection() as conn:
        category = await _add_category(conn, "Varios")
        await _add_product(conn, "Galleta Uno", category)
        await parties.add_supplier(
            conn, _supplier("20000000001", "Galleta SAC", category), actor=OWNER, now=NOW
        )
    await chat.press("cat_open")
    forged = "9" * 20

    suppliers = _only(await chat.press("cat_suppliers"))
    assert _only(await chat.press(f"cat_suppliers_page_{forged}")) == suppliers
    products = _only(await chat.press("cat_products"))
    assert _only(await chat.press(f"cat_products_page_{forged}")) == products
    await chat.press("cat_home")
    found = _only(await chat.send("galleta"))
    assert _only(await chat.press(f"cat_home_found_{forged}")) == found


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_second_page_of_seven_suppliers_shows_the_seventh(
    chat: CatalogChat, db_pool: AsyncConnectionPool[AsyncConnection[Any]]
) -> None:
    """R-C4: a real page number still pages: page 1 of 7 suppliers shows the seventh."""
    async with db_pool.connection() as conn:
        category = await _add_category(conn, "Varios")
        for number in range(7):
            await parties.add_supplier(
                conn,
                _supplier(f"2000000{number:04d}", f"Proveedor {number:02d}", category),
                actor=OWNER,
                now=NOW,
            )
    await chat.press("cat_open")

    assert _only(await chat.press("cat_suppliers_page_1"))[2][0] == "Proveedor 06"
