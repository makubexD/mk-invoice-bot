"""A new product from the chat: matched first, then its category, units and factor, on both channels."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, SEEDED_GROUPS, catalog_fake_sunat
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.catalog import api, doubts, parties, products
from invoicebot.modules.catalog.normalize import load_dictionary
from invoicebot.modules.catalog.settings import CatalogSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

type Pool = AsyncConnectionPool[AsyncConnection[Any]]

FACTORIES = {**AVAILABLE, "catalog": api.build}
NOW = datetime(2026, 11, 30, 15, 0, tzinfo=UTC)
CATEGORY = "Panetones y dulces"
P1 = "INCA KOLA 500ML PQ X 12"
P2 = "Kola Inglesa 2.25 L · caja x6"


@pytest.fixture
def chat(db_pool: Pool, tmp_path: Path, channel: Channel) -> CatalogChat:
    deps = ModuleDeps(sunat=catalog_fake_sunat(), company_ruc=COMPANY_RUC)
    return CatalogChat(db_pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=OWNER)


@pytest_asyncio.fixture(loop_scope="session", autouse=True)
async def existing(clean_catalog_chat: None, db_pool: Pool) -> dict[str, int]:  # noqa: F811
    """The category and the two products every case starts with; their ids by name."""
    matching = api.Matching(CatalogSettings(), load_dictionary(None))
    async with db_pool.connection() as conn:
        group = next(g for g in await parties.groups(conn) if g.name == SEEDED_GROUPS[0])
        category = await parties.add_category(conn, group.id, CATEGORY, actor=OWNER, now=NOW)
        found = {}
        for name in (P1, P2):
            request = api.ProductRequest(name, category.id, "caja", "caja", 1, "typed", None)
            product, _ = await api.create_product(
                conn, {"admin"}, request, matching=matching, actor=OWNER, now=NOW
            )
            found[name] = product.id
        return found


async def _products(pool: Pool) -> list[products.Product]:
    async with pool.connection() as conn:
        return await products.list_products(conn, limit=50)


async def _new_ones(pool: Pool) -> list[products.Product]:
    return [product for product in await _products(pool) if product.name not in (P1, P2)]


async def _open_doubts(pool: Pool) -> int:
    async with pool.connection() as conn:
        return await doubts.count_open(conn)


def _rules(replies: Replies) -> list[str | None]:
    return [sent.rule_id for sent in replies]


async def _start(chat: CatalogChat) -> Replies:
    """Press "Nuevo producto" on the product list."""
    await chat.press("cat_products")
    return await chat.press("cat_newproduct")


async def _choose_category(chat: CatalogChat, asked: Replies) -> Replies:
    [question] = asked
    [row] = [b for b in question.buttons if b.title.startswith("Panetones")]
    return await chat.press(row.id)


async def _up_to_export(chat: CatalogChat, name: str, unit: str) -> Replies:
    """Answer name, category and purchase unit; return the "¿Cómo lo exportas?" reply."""
    await _start(chat)
    await _choose_category(chat, await chat.send(name))
    return await chat.choose(f"cat_prodbuy_{unit}")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_searched_text_becomes_a_new_product(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C12: from "No tengo …" the product is asked in order and stored with its factor."""
    await chat.press("cat_home")
    [missing] = await chat.send("turron 450")
    [name] = await chat.press("cat_create")
    [category] = await chat.send("Turrón 450 g")
    [buy] = await _choose_category(chat, Replies([category]))
    [export] = await chat.choose("cat_prodbuy_unidad")
    [factor] = await chat.choose("cat_prodexport_master")
    [created] = await chat.send("30")

    [product] = await _new_ones(db_pool)

    assert _rules(Replies([missing, name, category, buy, export, factor])) == [
        "CA-013",
        "CA-161",
        "CA-163",
        "CA-164",
        "CA-165",
        "CA-167",
    ]
    assert "Nombre completo:" in name.text
    assert [b.title for b in name.buttons] == ["turron 450", "Volver"]
    assert [b.title for b in buy.buttons] == ["Caja", "Paquete", "Unidad", "Volver"]
    assert [b.title for b in export.buttons] == ["Igual", "Caja master", "Otro", "Volver"]
    assert "¿Cuántas unidades por caja master?" in factor.text
    assert created.rule_id == "CA-014"
    assert "Catálogo · Turrón 450 g" in created.text
    assert f"Creado en {CATEGORY}. Compra: unidad · Exporta: caja master x30." in created.text
    assert [b.title for b in created.buttons] == ["Volver"]
    assert (product.name, product.purchase_unit, product.export_unit, product.factor) == (
        "Turrón 450 g",
        "unidad",
        "caja master",
        30,
    )


@pytest.mark.parametrize("channel", CHANNELS)
async def test_offered_searched_text_is_taken_as_the_name(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C12: the button beside "Nombre completo:" takes the searched text."""
    await chat.press("cat_home")
    await chat.send("turron 450")
    [name] = await chat.press("cat_create")

    [category] = await chat.press(name.buttons[0].id)
    await _choose_category(chat, Replies([category]))
    await chat.choose("cat_prodbuy_unidad")
    await chat.choose("cat_prodexport_same")

    [product] = await _new_ones(db_pool)
    assert category.rule_id == "CA-163"
    assert product.name == "turron 450"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_same_export_unit_asks_no_factor(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C12: "Igual" stores factor 1 and asks nothing more."""
    await _up_to_export(chat, "Turrón 450 g", "unidad")

    [created] = await chat.choose("cat_prodexport_same")

    [product] = await _new_ones(db_pool)
    assert created.rule_id == "CA-014"
    assert "Compra: unidad · Exporta: unidad." in created.text
    assert (product.export_unit, product.factor) == ("unidad", 1)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_typed_export_unit_is_lower_cased_and_counted(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C12: "Otro" takes a typed unit; the factor is a whole number from 1 to 10000."""
    await _up_to_export(chat, "Turrón 450 g", "unidad")
    [unit] = await chat.choose("cat_prodexport_other")
    [factor] = await chat.send("Pallet")

    refused = [await chat.send(text) for text in ("treinta", "0", "10001", "9" * 40)]

    assert (unit.rule_id, factor.rule_id) == ("CA-166", "CA-167")
    assert "¿Cuántas unidades por pallet?" in factor.text
    assert [_rules(replies) for replies in refused] == [["CA-168"]] * 4
    assert "Escribe un número entero, por ejemplo 30." in refused[0][0].text
    assert await _new_ones(db_pool) == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_packages_are_counted_in_the_masculine(chat: CatalogChat) -> None:
    """R-C12: the factor question agrees with the unit bought."""
    await _up_to_export(chat, "Turrón 450 g", "paquete")

    [factor] = await chat.choose("cat_prodexport_master")

    assert "¿Cuántos paquetes por caja master?" in factor.text


@pytest.mark.parametrize("channel", CHANNELS)
async def test_name_out_of_bounds_is_asked_again(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C12: a name has 2 to 80 characters."""
    await _start(chat)

    refused = [await chat.send(text) for text in ("x", "x" * 81)]

    assert [_rules(replies) for replies in refused] == [["CA-161"]] * 2
    assert await _new_ones(db_pool) == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_known_name_is_not_added_again(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C14: an exact match says so before anything is asked."""
    await _start(chat)

    replies = await chat.send("Inca Kola 500 ml paquete x12")

    assert replies[0].rule_id == "CA-162"
    assert f'Ya lo tengo: "{P1}".' in replies[0].text
    assert "CA-163" not in _rules(replies)
    assert await _new_ones(db_pool) == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_close_spelling_becomes_an_alias(
    chat: CatalogChat, db_pool: Pool, existing: dict[str, int]
) -> None:
    """R-C14: an alias match adds the typed text to the product it stands for."""
    await _start(chat)

    replies = await chat.send("Kola Inglés 2.25 L x6")

    async with db_pool.connection() as conn:
        known = await products.aliases(conn, existing[P2])
    assert f'Ya lo tengo: "{P2}".' in replies[0].text
    assert [(a.raw, a.source) for a in known] == [(P2, "typed"), ("Kola Inglés 2.25 L x6", "typed")]
    assert await _new_ones(db_pool) == []


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize(
    ("name", "resembles"),
    [("FANTA KOLA INGLESA X 2.25 LT X 6 UN", P2), ("Inca Kola 500 ml caja x24", P1)],
)
async def test_new_product_like_another_raises_a_doubt(
    chat: CatalogChat, db_pool: Pool, name: str, resembles: str
) -> None:
    """R-C14, R-C15: a name close to another is a new product with a doubt to review."""
    await _up_to_export(chat, name, "unidad")

    replies = await chat.choose("cat_prodexport_same")

    [product] = await _new_ones(db_pool)
    assert _rules(replies) == ["CA-014", "CA-169"]
    assert f'Se parece a "{resembles}"; quedó como duda en Catálogo → Revisar dudas.' in replies[1].text
    assert [b.title for b in replies[1].buttons] == ["Volver"]
    assert product.name == name
    assert await _open_doubts(db_pool) == 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_categories_page_by_eight(chat: CatalogChat, db_pool: Pool) -> None:
    """R-K45, R-C11, R-C22: up to 8 categories show at once; page 2 has "Volver" to the first."""
    async with db_pool.connection() as conn:
        group = next(g for g in await parties.groups(conn) if g.name == SEEDED_GROUPS[1])
        for number in range(9):
            await parties.add_category(conn, group.id, f"Cat {number}", actor=OWNER, now=NOW)
    await _start(chat)

    [first] = await chat.send("Turrón 450 g")
    [second] = await chat.choose("cat_prodcat_page1")
    [again] = await chat.choose("cat_prodcat_page0")

    assert [b.title for b in first.buttons][-2:] == ["Más", "Volver"]
    assert len(first.buttons) <= 10
    assert len(first.buttons) == 10
    assert len(second.buttons) <= 10
    assert len(second.buttons) == 3
    assert [b.title for b in second.buttons][-1] == "Volver"
    assert [b.id for b in again.buttons] == [b.id for b in first.buttons]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_press_after_saving_adds_nothing_more(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C12: a second press of the last button finds no draft and shows the product list."""
    export = await _up_to_export(chat, "Turrón 450 g", "unidad")
    same = export[0].buttons[0].id
    await chat.press(same)

    replies = await chat.press(same)

    assert _rules(replies) == ["CA-105"]
    assert len(await _new_ones(db_pool)) == 1


async def _to_question(chat: CatalogChat, name: str, question: str) -> Replies:
    """Start a new product and answer up to ``question``; return that question's reply."""
    await _start(chat)
    asked = await chat.send(name)
    if question != "category":
        asked = await _choose_category(chat, asked)
    if question == "export":
        asked = await chat.choose("cat_prodbuy_unidad")
    return asked


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize(
    ("question", "rule"), [("category", "CA-163"), ("purchase", "CA-164"), ("export", "CA-165")]
)
async def test_a_button_of_another_new_product_asks_again(
    chat: CatalogChat, db_pool: Pool, question: str, rule: str
) -> None:
    """R-C22: the first new product's button, with a second one at the same question, asks again."""
    first = await _to_question(chat, "Turrón 450 g", question)
    stale = first[0].buttons[0].id
    second = await _to_question(chat, "Chocolate 100 g", question)

    replies = await chat.press(stale)

    assert _rules(replies) == [rule]
    assert replies[0].buttons == second[0].buttons
    assert await _new_ones(db_pool) == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_category_button_at_the_purchase_question_saves_nothing(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C22: an older question's button of the same flow does not advance it; the list opens."""
    asked = await _to_question(chat, "Turrón 450 g", "category")
    category_button = next(b.id for b in asked[0].buttons if b.title.startswith("Panetones"))
    await _choose_category(chat, asked)

    replies = await chat.press(category_button)

    assert _rules(replies) == ["CA-105"]
    assert await _new_ones(db_pool) == []


async def _offer(chat: CatalogChat, searched: str) -> Replies:
    """Search for ``searched`` and press "create"; return the name question."""
    await chat.press("cat_home")
    await chat.send(searched)
    return await chat.press("cat_create")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_old_searched_text_button_asks_the_current_name_again(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C22: the first search's button, after a second search, takes neither text."""
    [first] = await _offer(chat, "aceite girasol")
    [second] = await _offer(chat, "turron 450")

    [replies] = await chat.press(first.buttons[0].id)

    assert replies.rule_id == "CA-161"
    assert replies.buttons == second.buttons
    assert await _new_ones(db_pool) == []
    await _choose_category(chat, await chat.press(replies.buttons[0].id))
    await chat.choose("cat_prodbuy_unidad")
    await chat.choose("cat_prodexport_same")
    [product] = await _new_ones(db_pool)
    assert product.name == "turron 450"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_old_searched_text_button_with_nothing_searched_asks_the_name(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C22: with a new product that offers no text, the old button asks its name again."""
    [first] = await _offer(chat, "aceite girasol")
    await _start(chat)

    [replies] = await chat.press(first.buttons[0].id)

    assert replies.rule_id == "CA-161"
    assert [b.title for b in replies.buttons] == ["Volver"]
    assert await _new_ones(db_pool) == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_name_question_volver_opens_the_products_list(chat: CatalogChat, db_pool: Pool) -> None:
    """R-K46: CA-161 ends with "Volver" to the products list and leaves the flow."""
    name = await _start(chat)
    assert _rules(name) == ["CA-161"]
    assert [b.title for b in name[0].buttons] == ["Volver"]

    listed = await chat.press(name[0].buttons[-1].id)
    typed = await chat.send("Turrón 450 g")

    assert _rules(listed) == ["CA-105"]
    assert _rules(typed) == ["CA-013"]
    assert await _new_ones(db_pool) == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_walks_the_new_product_questions_back(chat: CatalogChat, db_pool: Pool) -> None:
    """R-K46: each new product question's "Volver" asks the field before, down to the list."""
    await _start(chat)
    category = await chat.send("Turrón 450 g")
    buy = await _choose_category(chat, category)
    export = await chat.choose("cat_prodbuy_unidad")
    typed = await chat.choose("cat_prodexport_other")
    factor = await chat.send("Pallet")

    back_to_export = await chat.press(factor[0].buttons[-1].id)
    back_to_choose_export = await chat.press(back_to_export[0].buttons[-1].id)
    back_to_buy = await chat.press(back_to_choose_export[0].buttons[-1].id)
    back_to_category = await chat.press(back_to_buy[0].buttons[-1].id)
    back_to_name = await chat.press(back_to_category[0].buttons[-1].id)
    listed = await chat.press(back_to_name[0].buttons[-1].id)

    assert [_rules(sent) for sent in (category, buy, export, typed, factor)] == [
        ["CA-163"],
        ["CA-164"],
        ["CA-165"],
        ["CA-166"],
        ["CA-167"],
    ]
    for sent in (category, buy, export, typed, factor):
        assert sent[0].buttons[-1].title == "Volver"
    assert [_rules(sent) for sent in (back_to_export, back_to_choose_export)] == [
        ["CA-166"],
        ["CA-165"],
    ]
    assert [_rules(sent) for sent in (back_to_buy, back_to_category, back_to_name)] == [
        ["CA-164"],
        ["CA-163"],
        ["CA-161"],
    ]
    assert _rules(listed) == ["CA-105"]
    assert await _new_ones(db_pool) == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_from_category_asks_name_and_a_new_name_asks_categories_again(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-K46: CA-163's "Volver" asks CA-161 again; a typed name asks the categories again."""
    await _start(chat)
    category = await chat.send("Turrón 450 g")

    back = await chat.press(category[0].buttons[-1].id)
    again = await chat.send("Alfajor 50 g")

    assert _rules(back) == ["CA-161"]
    assert _rules(again) == ["CA-163"]
    assert await _new_ones(db_pool) == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_typed_export_unit_retry_volver_asks_export_again(chat: CatalogChat, db_pool: Pool) -> None:
    """R-K46: CA-166's retry keeps "Volver" to the export question."""
    await _up_to_export(chat, "Turrón 450 g", "unidad")
    await chat.choose("cat_prodexport_other")

    refused = await chat.send("x" * 21)
    back = await chat.press(refused[0].buttons[-1].id)

    assert _rules(refused) == ["CA-166"]
    assert refused[0].buttons[-1].title == "Volver"
    assert _rules(back) == ["CA-165"]
    assert await _new_ones(db_pool) == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_factor_retry_volver_asks_the_export_unit_again(chat: CatalogChat, db_pool: Pool) -> None:
    """R-K46: CA-168 keeps "Volver" to the export unit question, not to an earlier retry."""
    await _up_to_export(chat, "Turrón 450 g", "unidad")
    await chat.choose("cat_prodexport_other")
    await chat.send("Pallet")

    refused = await chat.send("treinta")
    back = await chat.press(refused[0].buttons[-1].id)

    assert _rules(refused) == ["CA-168"]
    assert refused[0].buttons[-1].title == "Volver"
    assert _rules(back) == ["CA-166"]
    assert await _new_ones(db_pool) == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_stale_volver_on_a_product_question_asks_the_open_question(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-K46: a second press of CA-164's "Volver" asks the open category question, not twice back."""
    buy = await _to_question(chat, "Turrón 450 g", "purchase")
    pressed = buy[0].buttons[-1].id

    once = await chat.press(pressed)
    twice = await chat.press(pressed)

    assert once[0].rule_id == "CA-163"
    assert twice[0].rule_id == "CA-163"
    assert twice[0].buttons[-1].title == "Volver"
    assert await _new_ones(db_pool) == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_old_volver_after_saving_opens_the_products_list(chat: CatalogChat, db_pool: Pool) -> None:
    """R-K46: a product saved by the last question ends the flow; an old "Volver" opens the list."""
    await _up_to_export(chat, "Turrón 450 g", "unidad")
    factor = await chat.choose("cat_prodexport_master")
    old_back = factor[0].buttons[-1].id
    created = await chat.send("30")
    [product] = await _new_ones(db_pool)

    listed = await chat.press(old_back)

    assert _rules(created) == ["CA-014"]
    assert _rules(listed) == ["CA-105"]
    assert await _new_ones(db_pool) == [product]
