"""The product card: its facts and prices, rename, units, category and merge, on both channels."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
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
from invoicebot.modules.catalog import api, parties, prices, products
from invoicebot.modules.catalog.normalize import load_dictionary, normalize

pytestmark = pytest.mark.asyncio(loop_scope="session")

type Pool = AsyncConnectionPool[AsyncConnection[Any]]

FACTORIES = {**AVAILABLE, "catalog": api.build}
NOW = datetime(2026, 11, 30, 15, 0, tzinfo=UTC)
CATEGORY = "Gaseosas"
OTHER_CATEGORY = "Aguas"
KEPT = "Kola Inglesa 2.25 L · caja x6"
OTHER = "Kola Inglesa 2,25 L paquete"
ALIASES = ("Kola Inglés 2.25 L x6", "Kola inglesa 2,25 L")
CLASH_CARD = "Arroz Demo 1 kg"
CLASH_HOLDER = "Fideo Demo 1 kg"
CLASH_FREE = "Arroz Cambiado 1 kg"
DICTIONARY = load_dictionary(None)
#: Each supplier's RUC, then its prices of the kept product and of the other one.
SUPPLIERS = {
    "Bebidas Ejemplo": ("20000000001", [(date(2026, 9, 4), "31.20")], []),
    "Distribuidora Norte": ("20000000010", [(date(2026, 6, 10), "32.00")], []),
    "Comercial Ejemplo": ("20000000028", [], [(date(2026, 10, 2), "29.90"), (date(2026, 7, 8), "30.40")]),
}


@dataclass(frozen=True)
class Seeded:
    """The ids the cases press."""

    kept: int
    other: int
    other_category: int


@pytest.fixture
def chat(db_pool: Pool, tmp_path: Path, channel: Channel) -> CatalogChat:
    deps = ModuleDeps(sunat=catalog_fake_sunat(), company_ruc=COMPANY_RUC)
    return CatalogChat(db_pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=OWNER)


async def _add_product(conn: AsyncConnection[Any], name: str, category_id: int) -> int:
    new = products.NewProduct(
        name, category_id, "caja", "caja", 6, normalize(name, DICTIONARY).key, "typed", None
    )
    return (await products.add_product(conn, new, actor=OWNER, now=NOW)).id


async def _add_supplier_prices(
    conn: AsyncConnection[Any], name: str, category_id: int, product_ids: tuple[int, int]
) -> None:
    ruc, *priced = SUPPLIERS[name]
    new = parties.NewSupplier(
        ruc=ruc,
        short_name=name,
        legal_name=None,
        estado=None,
        condicion=None,
        address=None,
        verification="unverified",
        checked_at=None,
        category_ids=(category_id,),
    )
    party = await parties.add_supplier(conn, new, actor=OWNER, now=NOW)
    for product_id, rows in zip(product_ids, priced, strict=True):
        for priced_on, amount in rows:
            price = prices.NewPrice(
                product_id, party.id, Decimal(amount), "PEN", "caja", priced_on, "typed", None
            )
            await prices.add_price(conn, price, actor=OWNER, now=NOW)


@pytest_asyncio.fixture(loop_scope="session", autouse=True)
async def seeded(clean_catalog_chat: None, db_pool: Pool) -> Seeded:  # noqa: F811
    """Two spellings of one drink as two products, with their aliases and three suppliers' prices."""
    async with db_pool.connection() as conn:
        group = next(g for g in await parties.groups(conn) if g.name == SEEDED_GROUPS[0])
        category = await parties.add_category(conn, group.id, CATEGORY, actor=OWNER, now=NOW)
        second = await parties.add_category(conn, group.id, OTHER_CATEGORY, actor=OWNER, now=NOW)
        kept = await _add_product(conn, KEPT, category.id)
        for raw in ALIASES:
            alias = products.NewAlias(raw, raw.lower(), "typed")
            await products.add_alias(conn, kept, alias, actor=OWNER, now=NOW)
        other = await _add_product(conn, OTHER, category.id)
        for name in SUPPLIERS:
            await _add_supplier_prices(conn, name, category.id, (kept, other))
    return Seeded(kept, other, second.id)


async def _product(pool: Pool, product_id: int) -> products.Product:
    async with pool.connection() as conn:
        found = await products.get_product(conn, product_id)
        assert found is not None
        return found


async def _audit_actions(pool: Pool, action: str) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_audit WHERE action = %s", (action,))
        row = await cur.fetchone()
        assert row is not None
        return int(row[0])


def _rules(replies: Replies) -> list[str | None]:
    return [sent.rule_id for sent in replies]


async def _up_to_confirm(chat: CatalogChat, seeded: Seeded) -> Replies:
    await chat.press(f"cat_product_{seeded.kept}")
    await chat.press(f"cat_prodmerge_{seeded.kept}")
    await chat.send("kola 2,25")
    return await chat.press(f"cat_prodother_{seeded.other}")


async def _add_clash_pair(db_pool: Pool, seeded: Seeded) -> tuple[int, int]:
    """Add a card product and another one to rename it against, with keys of their own."""
    category_id = (await _product(db_pool, seeded.kept)).category_id
    async with db_pool.connection() as conn:
        card = await _add_product(conn, CLASH_CARD, category_id)
        holder = await _add_product(conn, CLASH_HOLDER, category_id)
    return card, holder


async def _rename_to_clash(chat: CatalogChat, card_id: int, holder_name: str) -> Replies:
    """Start renaming the card's product and type the other product's name in another case."""
    await chat.press(f"cat_product_{card_id}")
    await chat.press(f"cat_prodrename_{card_id}")
    return await chat.send(holder_name.upper())


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_forged_page_number_at_the_merge_search_shows_the_first_page(
    chat: CatalogChat, seeded: Seeded
) -> None:
    """R-C4: a page number that is not 1 to 4 digits opens the first page, not a failed message."""
    await chat.press(f"cat_product_{seeded.kept}")
    await chat.press(f"cat_prodmerge_{seeded.kept}")
    [found] = await chat.send("kola 2,25")

    [forged] = await chat.press(f"cat_prodfound_page_{'9' * 20}")

    assert (forged.rule_id, forged.text, forged.buttons) == (found.rule_id, found.text, found.buttons)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_card_shows_aliases_and_each_suppliers_latest_price(chat: CatalogChat, seeded: Seeded) -> None:
    """R-C16, R-C17: the card lists the other spellings and one latest price per supplier."""
    [card] = await chat.press(f"cat_product_{seeded.kept}")

    assert card.rule_id == "CA-170"
    assert f"Catálogo · {KEPT}" in card.text
    assert f"Categoría: {CATEGORY}\nCompra: caja · Exporta: caja · factor 6\n" in card.text
    assert 'También escrito como: "Kola Inglés 2.25 L x6", "Kola inglesa 2,25 L"\n' in card.text
    assert "Bebidas Ejemplo · S/ 31.20 (09/2026)\nDistribuidora Norte · S/ 32.00 (06/2026)" in card.text
    assert [b.title for b in card.buttons] == [
        "Precios",
        "Cambiar nombre",
        "Unidades",
        "Categoría",
        "Unir con otro",
        "Otros nombres",
        "Ocultar",
        "Historial",
        "Volver",
    ]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_merge_moves_aliases_and_prices_to_the_kept_product(
    chat: CatalogChat, db_pool: Pool, seeded: Seeded
) -> None:
    """R-C16: a confirmed merge keeps the card's product, which reads the other's prices."""
    await chat.press(f"cat_product_{seeded.kept}")
    [asked] = await chat.press(f"cat_prodmerge_{seeded.kept}")
    [found] = await chat.send("kola 2,25")
    [confirm] = await chat.press(f"cat_prodother_{seeded.other}")

    united, card = await chat.press(f"cat_produnite_{seeded.other}")
    [listed] = await chat.press("cat_products")

    async with db_pool.connection() as conn:
        count = await prices.count_prices(conn, seeded.kept)
    assert "¿Con cuál? Escribe parte del nombre." in asked.text
    assert found.rule_id == "CA-174"
    assert f"Productos:\n1. {OTHER}" in found.text
    assert [b.id for b in found.buttons] == [
        f"cat_prodother_{seeded.other}",
        f"cat_product_{seeded.kept}",
    ]
    assert (
        f'Queda "{KEPT}". El otro nombre pasa a alias y su historial (precios: 2) se suma al de este. ¿Unir?'
        in confirm.text
    )
    assert [b.title for b in confirm.buttons] == ["Unir", "Cancelar"]
    assert united.rule_id == "CA-021"
    assert f'Unidos como "{KEPT}".' in united.text
    assert card.rule_id == "CA-170"
    assert "Comercial Ejemplo · S/ 29.90 (10/2026)" in card.text
    assert "Productos: 1." in listed.text
    assert count == 4


@pytest.mark.parametrize("channel", CHANNELS)
async def test_cancelled_merge_changes_nothing(chat: CatalogChat, db_pool: Pool, seeded: Seeded) -> None:
    """R-C16: "Cancelar" shows the card again, and the old "Unir" button then merges nothing."""
    await _up_to_confirm(chat, seeded)

    [card] = await chat.press(f"cat_product_{seeded.kept}")
    await chat.press(f"cat_produnite_{seeded.other}")

    assert card.rule_id == "CA-170"
    assert (await _product(db_pool, seeded.other)).merged_into is None
    assert await _audit_actions(db_pool, "product_merged") == 0


@pytest.mark.parametrize("channel", CHANNELS)
async def test_search_without_other_matches_says_so(chat: CatalogChat, seeded: Seeded) -> None:
    """R-C16: the card's own product is never offered to merge with."""
    await chat.press(f"cat_product_{seeded.kept}")
    await chat.press(f"cat_prodmerge_{seeded.kept}")

    # Only the card's own product is bought by the "caja".
    [nothing] = await chat.send("caja")

    assert nothing.rule_id == "CA-103"
    assert [b.id for b in nothing.buttons] == [f"cat_product_{seeded.kept}"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_rename_keeps_the_old_name_as_an_alias(
    chat: CatalogChat, db_pool: Pool, seeded: Seeded
) -> None:
    """R-C16: after a rename the old name still finds the product."""
    await chat.press(f"cat_product_{seeded.kept}")
    [asked] = await chat.press(f"cat_prodrename_{seeded.kept}")

    renamed, card = await chat.send("Kola Inglesa 2.25 L x6")
    await chat.press("cat_home")
    [found] = await chat.send("2.25 L · caja")

    assert "Nuevo nombre:" in asked.text
    assert 'Ahora se llama "Kola Inglesa 2.25 L x6". El nombre anterior queda como alias.' in renamed.text
    assert "Catálogo · Kola Inglesa 2.25 L x6" in card.text
    assert f"cat_product_{seeded.kept}" in [b.id for b in found.buttons]
    assert (await _product(db_pool, seeded.kept)).name == "Kola Inglesa 2.25 L x6"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_units_are_asked_again_and_stored(chat: CatalogChat, db_pool: Pool, seeded: Seeded) -> None:
    """R-C12: "Unidades" asks the same questions under the product's name."""
    await chat.press(f"cat_product_{seeded.kept}")
    [buy] = await chat.press(f"cat_produnits_{seeded.kept}")
    [export] = await chat.choose("cat_prodbuy_paquete")

    saved, card = await chat.choose("cat_prodexport_same")

    assert [f"Catálogo · {KEPT}" in sent.text for sent in (buy, export, saved)] == [True] * 3
    assert saved.rule_id == "CA-121"
    assert "Compra: paquete · Exporta: paquete · factor 1" in card.text
    assert await _audit_actions(db_pool, "product_edited") == 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_new_factor_is_stored(chat: CatalogChat, db_pool: Pool, seeded: Seeded) -> None:
    """R-C12: a different export unit asks the factor and stores it."""
    await chat.press(f"cat_produnits_{seeded.kept}")
    await chat.choose("cat_prodbuy_caja")
    await chat.choose("cat_prodexport_master")

    replies = await chat.send("8")

    product = await _product(db_pool, seeded.kept)
    assert _rules(replies) == ["CA-121", "CA-170"]
    assert (product.export_unit, product.factor) == ("caja master", 8)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_category_is_changed_from_the_card(chat: CatalogChat, db_pool: Pool, seeded: Seeded) -> None:
    """R-C11: "Categoría" moves the product and shows its card."""
    await chat.press(f"cat_product_{seeded.kept}")
    [asked] = await chat.press(f"cat_prodcategory_{seeded.kept}")

    saved, card = await chat.choose(f"cat_prodcat_pick{seeded.other_category}")

    assert asked.rule_id == "CA-163"
    assert saved.rule_id == "CA-121"
    assert f"Categoría: {OTHER_CATEGORY}\n" in card.text
    assert (await _product(db_pool, seeded.kept)).category_id == seeded.other_category


@pytest.mark.parametrize("channel", CHANNELS)
async def test_known_name_shows_that_products_card(chat: CatalogChat, seeded: Seeded) -> None:
    """R-C14: a new product already known shows the card of the one it is."""
    await chat.press("cat_newproduct")

    said, card = await chat.send(KEPT)

    assert said.rule_id == "CA-162"
    assert card.rule_id == "CA-170"
    assert f"Catálogo · {KEPT}" in card.text


def _button_id(replies: Replies, base: str) -> str:
    """Return the id of the button of ``replies`` that is ``base_<digits>``."""
    pattern = re.compile(re.escape(base) + "_[0-9]+")
    [found] = [b.id for sent in replies for b in sent.buttons if pattern.fullmatch(b.id)]
    return found


async def _unchanged(db_pool: Pool, seeded: Seeded, before: list[products.Product]) -> None:
    after = [await _product(db_pool, seeded.kept), await _product(db_pool, seeded.other)]
    assert after == before
    assert await _audit_actions(db_pool, "product_edited") == 0


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_old_unit_button_changes_no_units(chat: CatalogChat, db_pool: Pool, seeded: Seeded) -> None:
    """R-C22: a unit button of an earlier question, pressed on the category question, opens the list."""
    before = [await _product(db_pool, seeded.kept), await _product(db_pool, seeded.other)]
    units = await chat.press(f"cat_produnits_{seeded.kept}")
    old_buy = _button_id(units, "cat_prodbuy_paquete")
    old_export = _button_id(await chat.press(old_buy), "cat_prodexport_same")
    await chat.press(f"cat_prodcategory_{seeded.kept}")

    replies = [await chat.press(old_buy), await chat.press(old_export)]

    assert [[sent.rule_id for sent in each] for each in replies] == [["CA-105"], ["CA-105"]]
    await _unchanged(db_pool, seeded, before)


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize(
    ("question", "rule", "answers"),
    [
        ("prodbuy", "CA-164", ()),
        ("prodexport", "CA-165", ("cat_prodbuy_paquete",)),
    ],
)
async def test_a_button_of_another_products_units_asks_again(
    chat: CatalogChat, db_pool: Pool, seeded: Seeded, question: str, rule: str, answers: tuple[str, ...]
) -> None:
    """R-C22: A's unit button, pressed while B's units are asked, answers nothing."""
    before = [await _product(db_pool, seeded.kept), await _product(db_pool, seeded.other)]
    first = await chat.press(f"cat_produnits_{seeded.kept}")
    for base in answers:
        first = await chat.choose(base)
    stale = first[0].buttons[0].id
    second = await chat.press(f"cat_produnits_{seeded.other}")
    for base in answers:
        second = await chat.choose(base)

    replies = await chat.press(stale)

    assert stale.startswith(f"cat_{question}_")
    assert [sent.rule_id for sent in replies] == [rule]
    assert replies[0].buttons == second[0].buttons
    assert f"Catálogo · {OTHER}" in replies[0].text
    await _unchanged(db_pool, seeded, before)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_category_button_of_another_product_asks_again(
    chat: CatalogChat, db_pool: Pool, seeded: Seeded
) -> None:
    """R-C22: A's category button, pressed while B's category is asked, moves nothing."""
    before = [await _product(db_pool, seeded.kept), await _product(db_pool, seeded.other)]
    first = await chat.press(f"cat_prodcategory_{seeded.kept}")
    stale = _button_id(first, f"cat_prodcat_pick{seeded.other_category}")
    second = await chat.press(f"cat_prodcategory_{seeded.other}")

    replies = await chat.press(stale)

    assert [sent.rule_id for sent in replies] == ["CA-163"]
    assert replies[0].buttons == second[0].buttons
    await _unchanged(db_pool, seeded, before)


async def _merged(pool: Pool, seeded: Seeded) -> None:
    async with pool.connection() as conn:
        await products.merge_products(conn, seeded.kept, seeded.other, actor=OWNER, now=NOW)


async def _listed_names(chat: CatalogChat, seeded: Seeded) -> Replies:
    await chat.press(f"cat_product_{seeded.kept}")
    return await chat.press(f"cat_prodnames_{seeded.kept}")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_merge_is_undone_from_otros_nombres(chat: CatalogChat, db_pool: Pool, seeded: Seeded) -> None:
    """R-C16: "Separar" brings the merged product back to the product list."""
    await _merged(db_pool, seeded)
    [listed] = await _listed_names(chat, seeded)
    [asked] = await chat.press(f"cat_prodpart_{seeded.other}")

    separated = await chat.press(f"cat_prodsep_{seeded.other}")

    assert listed.rule_id == "CA-231"
    assert f"{OTHER} (unido)" in listed.text
    assert asked.rule_id == "CA-232"
    assert [b.title for b in asked.buttons] == ["Separar", "Cancelar"]
    assert _rules(separated) == ["CA-233", "CA-170"]
    assert (await _product(db_pool, seeded.other)).merged_into is None
    assert await _audit_actions(db_pool, "product_unmerged") == 1
    async with db_pool.connection() as conn:
        assert {p.id for p in await products.list_products(conn)} == {seeded.kept, seeded.other}


@pytest.mark.parametrize("channel", CHANNELS)
async def test_prices_open_after_separating_a_price_corrected_while_merged(
    chat: CatalogChat, db_pool: Pool, seeded: Seeded
) -> None:
    """R-C16, R-C17: the struck price still says who corrected it, though the correction stayed behind."""
    await _merged(db_pool, seeded)
    async with db_pool.connection() as conn:
        old = next(p for p in await prices.prices_for(conn, seeded.kept) if p.product_id == seeded.other)
        fix = prices.NewPrice(
            seeded.kept, old.party_id, Decimal("99.00"), "PEN", "caja", old.priced_on, "typed", None,
            corrects_id=old.id,
        )  # fmt: skip
        await prices.add_price(conn, fix, actor=OWNER, now=NOW)
    await _listed_names(chat, seeded)
    await chat.press(f"cat_prodpart_{seeded.other}")
    await chat.press(f"cat_prodsep_{seeded.other}")

    await chat.press(f"cat_product_{seeded.other}")
    [history] = await chat.press(f"cat_prices_{seeded.other}")

    assert history.rule_id == "CA-180"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_cancelling_keeps_the_merge(chat: CatalogChat, db_pool: Pool, seeded: Seeded) -> None:
    """R-C16: "Cancelar" shows the card and separates nothing."""
    await _merged(db_pool, seeded)
    await _listed_names(chat, seeded)
    await chat.press(f"cat_prodpart_{seeded.other}")

    [card] = await chat.press(f"cat_product_{seeded.kept}")

    assert card.rule_id == "CA-170"
    assert (await _product(db_pool, seeded.other)).merged_into == seeded.kept


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_old_separar_asks_again(chat: CatalogChat, db_pool: Pool, seeded: Seeded) -> None:
    """R-C16: "Separar" kept from an earlier question separates nothing."""
    await _merged(db_pool, seeded)
    await _listed_names(chat, seeded)
    await chat.press(f"cat_prodpart_{seeded.other}")
    await chat.press(f"cat_product_{seeded.kept}")

    again = await chat.press(f"cat_prodsep_{seeded.other}")

    assert _rules(again) == ["CA-232"]
    assert (await _product(db_pool, seeded.other)).merged_into == seeded.kept


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_product_no_longer_merged_shows_the_card(
    chat: CatalogChat, db_pool: Pool, seeded: Seeded
) -> None:
    """R-C16: a button for a product already separated shows the card, with no error."""
    await _listed_names(chat, seeded)

    pressed = await chat.press(f"cat_prodsep_{seeded.other}")

    assert _rules(pressed) == ["CA-170"]
    assert KEPT in pressed[0].text


@pytest.mark.parametrize("channel", CHANNELS)
async def test_otros_nombres_with_nothing_to_list_says_so(chat: CatalogChat, seeded: Seeded) -> None:
    """R-C16: a product with only its own name has nothing to separate or remove."""
    await chat.press(f"cat_product_{seeded.other}")
    [empty] = await chat.press(f"cat_prodnames_{seeded.other}")

    assert empty.rule_id == "CA-230"
    assert [b.title for b in empty.buttons] == ["Volver"]


async def _alias_id(pool: Pool, product_id: int, raw: str) -> int:
    async with pool.connection() as conn:
        return next(a.id for a in await products.aliases(conn, product_id) if a.raw == raw)


async def _names_of(pool: Pool, product_id: int) -> set[str]:
    async with pool.connection() as conn:
        return {a.raw for a in await products.aliases(conn, product_id)}


async def _choices(chat: CatalogChat, pool: Pool, seeded: Seeded) -> tuple[str, Replies]:
    pair = f"{seeded.kept}_{await _alias_id(pool, seeded.kept, ALIASES[0])}"
    await _listed_names(chat, seeded)
    return pair, await chat.press(f"cat_prodalias_{pair}")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_name_offers_to_become_a_product_to_go_or_to_stay(
    chat: CatalogChat, db_pool: Pool, seeded: Seeded
) -> None:
    """R-C16: a name's screen says what each choice does; "Cancelar" changes nothing."""
    [listed] = await _listed_names(chat, seeded)
    _, [offered] = await _choices(chat, db_pool, seeded)
    [card] = await chat.press(f"cat_product_{seeded.kept}")

    assert f"{ALIASES[0]} (escrito)" in listed.text
    assert offered.rule_id == "CA-234"
    assert [b.title for b in offered.buttons] == ["Hacer producto", "Quitar", "Cancelar", "Volver"]
    assert "se quedan en este producto" in offered.text
    assert card.rule_id == "CA-170"
    assert await _names_of(db_pool, seeded.kept) == {KEPT, *ALIASES}


@pytest.mark.parametrize("channel", CHANNELS)
async def test_quitar_removes_only_the_name(chat: CatalogChat, db_pool: Pool, seeded: Seeded) -> None:
    """R-C16: "Quitar" removes the name and shows the card."""
    pair, _ = await _choices(chat, db_pool, seeded)

    removed = await chat.press(f"cat_aliasdel_{pair}")

    assert _rules(removed) == ["CA-235", "CA-170"]
    assert await _names_of(db_pool, seeded.kept) == {KEPT, ALIASES[1]}
    assert await _audit_actions(db_pool, "alias_removed") == 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_hacer_producto_makes_the_name_its_own_product(
    chat: CatalogChat, db_pool: Pool, seeded: Seeded
) -> None:
    """R-C16: "Hacer producto" names the new product and shows the origin's card."""
    pair, _ = await _choices(chat, db_pool, seeded)

    made = await chat.press(f"cat_aliassplit_{pair}")

    assert _rules(made) == ["CA-236", "CA-170"]
    assert ALIASES[0] in made[0].text
    assert KEPT in made[1].text
    async with db_pool.connection() as conn:
        assert ALIASES[0] in {p.name for p in await products.list_products(conn)}


@pytest.mark.parametrize("choice", ["aliasdel", "aliassplit"])
@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_old_name_button_asks_again(
    chat: CatalogChat, db_pool: Pool, seeded: Seeded, choice: str
) -> None:
    """R-C16: a choice kept from an earlier question changes nothing."""
    pair, _ = await _choices(chat, db_pool, seeded)
    await chat.press(f"cat_product_{seeded.kept}")

    again = await chat.press(f"cat_{choice}_{pair}")

    assert _rules(again) == ["CA-234"]
    assert await _names_of(db_pool, seeded.kept) == {KEPT, *ALIASES}


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_name_removed_meanwhile_shows_the_list(
    chat: CatalogChat, db_pool: Pool, seeded: Seeded
) -> None:
    """R-C16: a button for a name already gone lists what is left."""
    pair, _ = await _choices(chat, db_pool, seeded)
    await chat.press(f"cat_aliasdel_{pair}")

    pressed = await chat.press(f"cat_aliasdel_{pair}")

    assert _rules(pressed) == ["CA-231"]
    assert ALIASES[0] not in pressed[0].text


@pytest.mark.parametrize("channel", CHANNELS)
async def test_merged_products_and_long_names_share_two_pages(
    chat: CatalogChat, db_pool: Pool, seeded: Seeded
) -> None:
    """R-C4, R-C22: merged products and names page together and a full page fits one message."""
    await _merged(db_pool, seeded)
    long_names = [f"Bebida de ejemplo con un nombre muy largo y repetido {n} " + "x" * 40 for n in range(8)]
    async with db_pool.connection() as conn:
        for raw in long_names:
            alias = products.NewAlias(raw, raw.lower(), "first_load")
            await products.add_alias(conn, seeded.kept, alias, actor=OWNER, now=NOW)

    [first] = await _listed_names(chat, seeded)
    [second] = await chat.press(f"cat_prodnames_p1_{seeded.kept}")

    assert f"{OTHER} (unido)" in first.text
    assert [b.title for b in first.buttons][-2:] == ["Más", "Volver"]
    assert len(first.buttons) == 10
    assert len(first.text) <= 1024
    assert second.rule_id == "CA-231"
    assert "(carga inicial)" in second.text


@pytest.mark.parametrize("channel", CHANNELS)
async def test_rename_to_the_other_name_is_refused_and_a_free_name_renames(
    chat: CatalogChat, db_pool: Pool, seeded: Seeded
) -> None:
    """R-C16: a rename to another product's name in another case is refused; a free name then renames."""
    card_id, holder_id = await _add_clash_pair(db_pool, seeded)
    before = [await _product(db_pool, card_id), await _product(db_pool, holder_id)]

    [refused] = await _rename_to_clash(chat, card_id, CLASH_HOLDER)

    assert refused.rule_id == "CA-175"
    assert refused.text == (
        f'Catálogo · {CLASH_CARD}\nEse nombre ya es de "{CLASH_HOLDER}". Escribe otro nombre.'
    )
    assert [b.title for b in refused.buttons] == ["Unir", "Cancelar"]
    assert [b.id for b in refused.buttons] == [
        f"cat_prodclash_{holder_id}",
        f"cat_product_{card_id}",
    ]
    assert [await _product(db_pool, card_id), await _product(db_pool, holder_id)] == before
    assert await _audit_actions(db_pool, "product_renamed") == 0

    renamed, card = await chat.send(CLASH_FREE)

    assert renamed.rule_id == "CA-172"
    assert f'Ahora se llama "{CLASH_FREE}".' in renamed.text
    assert card.rule_id == "CA-170"
    assert f"Catálogo · {CLASH_FREE}" in card.text
    assert (await _product(db_pool, card_id)).name == CLASH_FREE
    assert (await _product(db_pool, holder_id)).name == CLASH_HOLDER


@pytest.mark.parametrize("channel", CHANNELS)
async def test_unir_on_the_refusal_keeps_the_holder_and_merges_the_card_product(
    chat: CatalogChat, db_pool: Pool, seeded: Seeded
) -> None:
    """R-C16: "Unir" on the refusal keeps the holder; confirming merges the card's product into it."""
    card_id, holder_id = await _add_clash_pair(db_pool, seeded)
    [refused] = await _rename_to_clash(chat, card_id, CLASH_HOLDER)
    assert refused.rule_id == "CA-175"

    [confirm] = await chat.press(f"cat_prodclash_{holder_id}")

    assert confirm.rule_id == "CA-015"
    assert (
        f'Queda "{CLASH_HOLDER}". El otro nombre pasa a alias '
        "y su historial (precios: 0) se suma al de este. ¿Unir?"
    ) in confirm.text
    assert [b.title for b in confirm.buttons] == ["Unir", "Cancelar"]
    assert [b.id for b in confirm.buttons] == [
        f"cat_produnite_{card_id}",
        f"cat_product_{holder_id}",
    ]

    united, card = await chat.press(f"cat_produnite_{card_id}")

    assert united.rule_id == "CA-021"
    assert f'Unidos como "{CLASH_HOLDER}".' in united.text
    assert card.rule_id == "CA-170"
    assert f"Catálogo · {CLASH_HOLDER}" in card.text
    assert (await _product(db_pool, card_id)).merged_into == holder_id
    assert (await _product(db_pool, holder_id)).merged_into is None
    assert await _audit_actions(db_pool, "product_merged") == 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_rename_to_the_products_own_name_in_another_case_is_allowed(
    chat: CatalogChat, db_pool: Pool, seeded: Seeded
) -> None:
    """R-C16: a name whose merge key the product itself already has is allowed."""
    await chat.press(f"cat_product_{seeded.kept}")
    await chat.press(f"cat_prodrename_{seeded.kept}")
    new_name = "KOLA INGLESA 2.25 L · CAJA X6"

    renamed, card = await chat.send(new_name)

    assert renamed.rule_id == "CA-172"
    assert f'Ahora se llama "{new_name}".' in renamed.text
    assert card.rule_id == "CA-170"
    assert f"Catálogo · {new_name}" in card.text
    assert (await _product(db_pool, seeded.kept)).name == new_name
    assert (await _product(db_pool, seeded.other)).name == OTHER
    assert await _audit_actions(db_pool, "product_renamed") == 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_hidden_holder_is_refused_and_unir_keeps_the_card_product(
    chat: CatalogChat, db_pool: Pool, seeded: Seeded
) -> None:
    """R-C16: a hidden holder still refuses the rename, and "Unir" keeps the card's product."""
    card_id, holder_id = await _add_clash_pair(db_pool, seeded)
    async with db_pool.connection() as conn:
        await products.hide_product(conn, holder_id, True, actor=OWNER, now=NOW)

    [refused] = await _rename_to_clash(chat, card_id, CLASH_HOLDER)
    assert refused.rule_id == "CA-175"
    assert refused.text == (
        f'Catálogo · {CLASH_CARD}\nEse nombre ya es de "{CLASH_HOLDER}". Escribe otro nombre.'
    )
    assert [b.id for b in refused.buttons] == [
        f"cat_prodclash_{holder_id}",
        f"cat_product_{card_id}",
    ]

    [confirm] = await chat.press(f"cat_prodclash_{holder_id}")

    assert confirm.rule_id == "CA-015"
    assert (
        f'Queda "{CLASH_CARD}". El otro nombre pasa a alias '
        "y su historial (precios: 0) se suma al de este. ¿Unir?"
    ) in confirm.text
    assert [b.id for b in confirm.buttons] == [
        f"cat_produnite_{holder_id}",
        f"cat_product_{card_id}",
    ]

    united, card = await chat.press(f"cat_produnite_{holder_id}")

    assert united.rule_id == "CA-021"
    assert f'Unidos como "{CLASH_CARD}".' in united.text
    assert card.rule_id == "CA-170"
    assert f"Catálogo · {CLASH_CARD}" in card.text
    assert (await _product(db_pool, card_id)).merged_into is None
    assert (await _product(db_pool, holder_id)).merged_into == card_id
    assert await _audit_actions(db_pool, "product_merged") == 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_old_unir_button_from_the_refusal_merges_nothing(
    chat: CatalogChat, db_pool: Pool, seeded: Seeded
) -> None:
    """R-C16: the refusal's "Unir" pressed after the rename question opens the list and merges nothing."""
    card_id, holder_id = await _add_clash_pair(db_pool, seeded)
    [refused] = await _rename_to_clash(chat, card_id, CLASH_HOLDER)
    old_unir = refused.buttons[0].id
    await chat.press(f"cat_product_{card_id}")

    pressed = await chat.press(old_unir)

    assert old_unir == f"cat_prodclash_{holder_id}"
    assert _rules(pressed) == ["CA-105"]
    assert (await _product(db_pool, card_id)).merged_into is None
    assert (await _product(db_pool, holder_id)).merged_into is None
    assert await _audit_actions(db_pool, "product_merged") == 0


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_old_unir_button_after_cancel_and_another_rename_merges_nothing(
    chat: CatalogChat, db_pool: Pool, seeded: Seeded
) -> None:
    """R-C16: a refusal's "Unir", kept after cancelling and renaming another product, opens the list."""
    card_id, holder_id = await _add_clash_pair(db_pool, seeded)
    [refused] = await _rename_to_clash(chat, card_id, CLASH_HOLDER)
    old_unir = refused.buttons[0].id
    cancel = next(b.id for b in refused.buttons if b.title == "Cancelar")
    await chat.press(cancel)
    await chat.press(f"cat_product_{seeded.kept}")
    await chat.press(f"cat_prodrename_{seeded.kept}")

    pressed = await chat.press(old_unir)

    assert old_unir == f"cat_prodclash_{holder_id}"
    assert _rules(pressed) == ["CA-105"]
    assert (await _product(db_pool, card_id)).merged_into is None
    assert (await _product(db_pool, holder_id)).merged_into is None
    assert await _audit_actions(db_pool, "product_merged") == 0


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_old_unir_button_for_the_previous_holder_merges_nothing(
    chat: CatalogChat, db_pool: Pool, seeded: Seeded
) -> None:
    """R-C16: a refusal against an earlier holder merges nothing after the same question refuses another."""
    card_id, first_holder = await _add_clash_pair(db_pool, seeded)
    category_id = (await _product(db_pool, card_id)).category_id
    async with db_pool.connection() as conn:
        second_holder = await _add_product(conn, "Galleta Demo 1 kg", category_id)
    [first] = await _rename_to_clash(chat, card_id, CLASH_HOLDER)
    old_unir = first.buttons[0].id
    [second] = await chat.send("GALLETA DEMO 1 KG")

    pressed = await chat.press(old_unir)

    assert first.rule_id == "CA-175"
    assert old_unir == f"cat_prodclash_{first_holder}"
    assert second.rule_id == "CA-175"
    assert f"cat_prodclash_{second_holder}" in [b.id for b in second.buttons]
    assert _rules(pressed) == ["CA-105"]
    assert (await _product(db_pool, card_id)).merged_into is None
    assert (await _product(db_pool, first_holder)).merged_into is None
    assert (await _product(db_pool, second_holder)).merged_into is None
    assert await _audit_actions(db_pool, "product_merged") == 0


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_clash_names_the_lowest_id_holder(chat: CatalogChat, db_pool: Pool, seeded: Seeded) -> None:
    """R-C16: when two unmerged products hold the typed key, CA-175 names the one with the lowest id."""
    category_id = (await _product(db_pool, seeded.kept)).category_id
    async with db_pool.connection() as conn:
        card_id = await _add_product(conn, CLASH_CARD, category_id)
        low = await _add_product(conn, CLASH_HOLDER, category_id)
        high = await _add_product(conn, "FIDEO DEMO 1 KG", category_id)

    [refused] = await _rename_to_clash(chat, card_id, CLASH_HOLDER)

    assert low < high
    assert refused.rule_id == "CA-175"
    assert refused.text == (
        f'Catálogo · {CLASH_CARD}\nEse nombre ya es de "{CLASH_HOLDER}". Escribe otro nombre.'
    )
    assert [b.id for b in refused.buttons] == [
        f"cat_prodclash_{low}",
        f"cat_product_{card_id}",
    ]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_alias_of_a_merged_away_product_is_not_a_holder(
    chat: CatalogChat, db_pool: Pool, seeded: Seeded
) -> None:
    """R-C16: a merged-away product's alias never makes it a rename holder, named or offered."""
    category_id = (await _product(db_pool, seeded.kept)).category_id
    async with db_pool.connection() as conn:
        card_id = await _add_product(conn, CLASH_CARD, category_id)
        kept_id = await _add_product(conn, "Galleta Base 1 kg", category_id)
        doomed_id = await _add_product(conn, "Helado Demo 1 kg", category_id)
        await products.merge_products(conn, kept_id, doomed_id, actor=OWNER, now=NOW)
        raw = "Galleta Demo 1 kg"
        alias = products.NewAlias(raw, normalize(raw, DICTIONARY).key, "typed")
        await products.add_alias(conn, doomed_id, alias, actor=OWNER, now=NOW)

    replies = await _rename_to_clash(chat, card_id, raw)

    assert _rules(replies) == ["CA-172", "CA-170"]
    assert f'Ahora se llama "{raw.upper()}".' in replies[0].text
    assert (await _product(db_pool, card_id)).name == raw.upper()
    assert (await _product(db_pool, doomed_id)).merged_into == kept_id


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_size_only_name_is_accepted_even_when_another_product_has_it(
    chat: CatalogChat, db_pool: Pool, seeded: Seeded
) -> None:
    """R-C16: a name with only a size has no item word, so it is accepted even if another product has it."""
    kept = await _product(db_pool, seeded.kept)
    async with db_pool.connection() as conn:
        await _add_product(conn, "1 kg", kept.category_id)
    await chat.press(f"cat_product_{seeded.kept}")
    await chat.press(f"cat_prodrename_{seeded.kept}")

    replies = await chat.send("1 kg")

    assert _rules(replies) == ["CA-172", "CA-170"]
    assert "Catálogo · 1 kg" in replies[1].text
    assert (await _product(db_pool, seeded.kept)).name == "1 kg"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_rename_volver_opens_the_card_and_changes_nothing(
    chat: CatalogChat, db_pool: Pool, seeded: Seeded
) -> None:
    """R-K46: CA-171's "Volver" opens the product card; a text typed afterwards renames nothing."""
    await chat.press(f"cat_product_{seeded.kept}")
    [asked] = await chat.press(f"cat_prodrename_{seeded.kept}")
    before = await _product(db_pool, seeded.kept)

    card = await chat.press(asked.buttons[-1].id)
    typed = await chat.send("Otro nombre")

    assert asked.rule_id == "CA-171"
    assert asked.buttons[-1].title == "Volver"
    assert [r.rule_id for r in card] == ["CA-170"]
    assert f"Catálogo · {KEPT}" in card[0].text
    assert _rules(typed) == ["CA-170"]
    assert await _product(db_pool, seeded.kept) == before
    assert await _audit_actions(db_pool, "product_renamed") == 0


@pytest.mark.parametrize("channel", CHANNELS)
async def test_merge_search_volver_opens_the_card_and_changes_nothing(
    chat: CatalogChat, db_pool: Pool, seeded: Seeded
) -> None:
    """R-K46: CA-173's "Volver" opens the product card; a text typed afterwards merges nothing."""
    before = [await _product(db_pool, seeded.kept), await _product(db_pool, seeded.other)]
    await chat.press(f"cat_product_{seeded.kept}")
    [asked] = await chat.press(f"cat_prodmerge_{seeded.kept}")

    card = await chat.press(asked.buttons[-1].id)
    typed = await chat.send("kola 2,25")

    assert asked.rule_id == "CA-173"
    assert asked.buttons[-1].title == "Volver"
    assert [r.rule_id for r in card] == ["CA-170"]
    assert f"Catálogo · {KEPT}" in card[0].text
    assert _rules(typed) == ["CA-170"]
    assert [await _product(db_pool, seeded.kept), await _product(db_pool, seeded.other)] == before
    assert await _audit_actions(db_pool, "product_merged") == 0


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_stale_rename_volver_asks_the_open_question(chat: CatalogChat, seeded: Seeded) -> None:
    """R-K46: an old CA-171 "Volver" re-asks the product rename question now open."""
    await chat.press(f"cat_product_{seeded.kept}")
    [first] = await chat.press(f"cat_prodrename_{seeded.kept}")
    await chat.press(f"cat_product_{seeded.other}")
    await chat.press(f"cat_prodrename_{seeded.other}")

    again = await chat.press(first.buttons[-1].id)

    assert again[0].rule_id == "CA-171"
    assert f"Catálogo · {OTHER}" in again[0].text
    assert again[0].buttons[-1].title == "Volver"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_stale_merge_search_volver_asks_the_open_question(chat: CatalogChat, seeded: Seeded) -> None:
    """R-K46: an old CA-173 "Volver" re-asks the open merge search, or its matches again."""
    await chat.press(f"cat_product_{seeded.kept}")
    [first] = await chat.press(f"cat_prodmerge_{seeded.kept}")
    await chat.press(f"cat_product_{seeded.other}")
    await chat.press(f"cat_prodmerge_{seeded.other}")

    again = await chat.press(first.buttons[-1].id)

    assert again[0].rule_id == "CA-173"
    assert f"Catálogo · {OTHER}" in again[0].text
    assert again[0].buttons[-1].title == "Volver"

    [shown] = await chat.send("kola")
    results = await chat.press(first.buttons[-1].id)

    assert shown.rule_id == "CA-174"
    assert [r.rule_id for r in results] == ["CA-174"]
    assert f"Catálogo · {OTHER}" in results[0].text
