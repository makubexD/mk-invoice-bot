"""A product's prices from the chat: the history, a new price and a correction, on both channels."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
import pytest
import pytest_asyncio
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
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.catalog import api, parties, prices, products
from invoicebot.modules.catalog.format import strike

pytestmark = pytest.mark.asyncio(loop_scope="session")

type Pool = AsyncConnectionPool[AsyncConnection[Any]]

FACTORIES = {**AVAILABLE, "catalog": api.build}
NAME = "Panetón 900 g · caja x6"
SENT_AT = datetime(2026, 11, 20, 15, 0, tzinfo=UTC)
CORRECTED_AT = datetime(2026, 11, 3, 15, 0, tzinfo=UTC)
_TEXT_MAX = 1024
_SUPPLIER_RUCS = {"Dulces Ejemplo": "20000000001", "Panificadora Ejemplo": "20000000010"}


@dataclass(frozen=True)
class Seeded:
    """The ids the cases press."""

    product: int
    dulces: int
    panificadora: int


@pytest.fixture
def chat(db_pool: Pool, tmp_path: Path, channel: Channel) -> CatalogChat:
    deps = ModuleDeps(sunat=catalog_fake_sunat(), company_ruc=COMPANY_RUC)
    return CatalogChat(db_pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=OWNER)


@pytest_asyncio.fixture(loop_scope="session", autouse=True)
async def seeded(clean_catalog_chat: None, db_pool: Pool) -> Seeded:  # noqa: F811
    """The product and its two suppliers, with no price yet."""
    async with db_pool.connection() as conn:
        group = next(g for g in await parties.groups(conn) if g.name == SEEDED_GROUPS[0])
        category = await parties.add_category(conn, group.id, "Panetones", actor=OWNER, now=SENT_AT)
        new = products.NewProduct(NAME, category.id, "caja", "caja", 6, "paneton", "typed", None)
        product = await products.add_product(conn, new, actor=OWNER, now=SENT_AT)
        ids = []
        for name, ruc in _SUPPLIER_RUCS.items():
            supplier = parties.NewSupplier(
                ruc=ruc,
                short_name=name,
                legal_name=None,
                estado=None,
                condicion=None,
                address=None,
                verification="unverified",
                checked_at=None,
                category_ids=(category.id,),
            )
            ids.append((await parties.add_supplier(conn, supplier, actor=OWNER, now=SENT_AT)).id)
    return Seeded(product.id, *ids)


def _row(seeded: Seeded, party: int, amount: str, priced_on: date) -> prices.NewPrice:
    return prices.NewPrice(seeded.product, party, Decimal(amount), "PEN", "caja", priced_on, "typed", None)


async def _price(conn: AsyncConnection[Any], row: prices.NewPrice) -> int:
    """Store a price as Daniel wrote it on 3 November."""
    return (await prices.add_price(conn, row, actor=SENDER, now=CORRECTED_AT)).id


@pytest_asyncio.fixture(loop_scope="session")
async def history(db_pool: Pool, seeded: Seeded) -> None:
    """Prices of every kind, one of them corrected."""
    async with db_pool.connection() as conn:
        october = date(2025, 10, 6)
        quoted = _row(seeded, seeded.dulces, "118.00", date(2026, 9, 2))
        await _price(conn, replace(quoted, source="quotation", source_ref="RK-2026-009"))
        invoiced = _row(seeded, seeded.dulces, "112.50", october)
        await _price(conn, replace(invoiced, source="invoice", source_ref="E001-31"))
        wrong = await _price(conn, _row(seeded, seeded.panificadora, "12.15", october))
        right = _row(seeded, seeded.panificadora, "121.50", october)
        await _price(conn, replace(right, corrects_id=wrong))


async def _stored(pool: Pool, product_id: int) -> list[prices.Price]:
    async with pool.connection() as conn:
        return await prices.prices_for(conn, product_id)


async def _up_to_amount(chat: CatalogChat, seeded: Seeded) -> Replies:
    await chat.press(f"cat_prices_{seeded.product}")
    await chat.press(f"cat_pricenew_{seeded.product}")
    return await chat.press(f"cat_pricesup_{seeded.product}_{seeded.dulces}")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_history_names_each_source_and_strikes_the_corrected_row(
    chat: CatalogChat, seeded: Seeded, history: None
) -> None:
    """R-C17: every price shows under its supplier with where it came from."""
    [shown] = await chat.press(f"cat_prices_{seeded.product}")

    assert shown.rule_id == "CA-180"
    assert shown.text == (
        f"Catálogo · {NAME} · precios\n"
        "Dulces Ejemplo\n"
        "· S/ 118.00 · 09/2026 · respuesta a RK-2026-009\n"
        "· S/ 112.50 · 10/2025 · factura E001-31\n"
        "Panificadora Ejemplo\n"
        "· S/ 121.50 · 10/2025 · escrito por Daniel\n"
        f"· {strike('S/ 12.15')} · 10/2025 · corregido por Daniel el 03/11"
    )
    assert [b.title for b in shown.buttons] == ["Agregar precio", "Corregir", "Volver"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_typed_price_is_added_for_a_picked_supplier(
    chat: CatalogChat, db_pool: Pool, seeded: Seeded, history: None
) -> None:
    """R-C17: a typed price is stored without IGV in the supplier's currency."""
    await chat.press(f"cat_prices_{seeded.product}")
    [offered] = await chat.press(f"cat_pricenew_{seeded.product}")
    [asked] = await chat.press(f"cat_pricesup_{seeded.product}_{seeded.dulces}")

    chat.at(SENT_AT)
    saved, shown = await chat.send("119.90")

    [added] = [p for p in await _stored(db_pool, seeded.product) if p.amount == Decimal("119.9")]
    assert "¿Proveedor?" in offered.text
    assert [b.title for b in offered.buttons] == [
        "Dulces Ejemplo",
        "Panificadora Ejemplo",
        "Otro proveedor",
        "Volver",
    ]
    assert "Precio por caja, sin IGV, en soles:" in asked.text
    assert "Guardado: Dulces Ejemplo · S/ 119.90 · 11/2026 · escrito por Dueño." in saved.text
    assert shown.rule_id == "CA-180"
    assert (str(added.amount), added.includes_igv, added.source) == ("119.9000", False, "typed")
    assert (added.unit, added.currency, added.priced_on) == ("caja", "PEN", date(2026, 11, 20))


@pytest.mark.parametrize("channel", CHANNELS)
async def test_text_that_is_no_price_is_asked_again(chat: CatalogChat, db_pool: Pool, seeded: Seeded) -> None:
    """R-C17: only a number above zero, under 10^8 and with at most 4 decimals, is a price."""
    await _up_to_amount(chat, seeded)

    refused = [
        await chat.send(text)
        for text in ("abc", "0", "-5", "1e3", "100000000", "1.23456", "119,90", "12,50.00")
    ]

    assert [[sent.rule_id for sent in replies] for replies in refused] == [["CA-185"]] * 8
    assert "Escribe solo el precio, por ejemplo 119.90." in refused[0][0].text
    assert await _stored(db_pool, seeded.product) == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_currency_mark_is_dropped_from_the_price(
    chat: CatalogChat, db_pool: Pool, seeded: Seeded
) -> None:
    """R-C17: "S/ 31.20" is the price 31.20."""
    await _up_to_amount(chat, seeded)

    await chat.send("S/ 31.20")

    assert [p.amount for p in await _stored(db_pool, seeded.product)] == [Decimal("31.2")]


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize(("typed", "stored"), [("2,500.00", "2500"), ("2,500", "2500"), ("2.500", "2.5")])
async def test_a_comma_groups_thousands_and_a_point_marks_decimals(
    chat: CatalogChat, db_pool: Pool, seeded: Seeded, typed: str, stored: str
) -> None:
    """R-C17: "2,500" is two thousand five hundred, and "2.500" is two and a half."""
    await _up_to_amount(chat, seeded)

    await chat.send(typed)

    assert [p.amount for p in await _stored(db_pool, seeded.product)] == [Decimal(stored)]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_other_supplier_is_found_by_name(chat: CatalogChat, seeded: Seeded) -> None:
    """R-C17: a supplier with no price yet is picked by searching."""
    await chat.press(f"cat_prices_{seeded.product}")
    await chat.press(f"cat_pricenew_{seeded.product}")
    [ask] = await chat.press("cat_pricesearch")

    [found] = await chat.send("panificadora")
    [amount] = await chat.press(f"cat_pricesup_{seeded.product}_{seeded.panificadora}")

    assert "Escribe parte del nombre del proveedor." in ask.text
    assert [b.title for b in found.buttons] == ["Panificadora Ejemplo", "Volver"]
    assert amount.rule_id == "CA-184"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_correction_strikes_the_wrong_price(chat: CatalogChat, db_pool: Pool, seeded: Seeded) -> None:
    """R-C17: a correction is a new row; the wrong one stays, struck through."""
    await _up_to_amount(chat, seeded)
    chat.at(SENT_AT)
    await chat.send("119.90")
    [wrong] = await _stored(db_pool, seeded.product)
    [choose] = await chat.press(f"cat_pricefix_{seeded.product}")
    [asked] = await chat.press(f"cat_pricerow_{wrong.id}")

    chat.at(SENT_AT)
    corrected, shown = await chat.send("118.90")

    assert "¿Qué precio corriges?\n1. Dulces Ejemplo · S/ 119.90 · 11/2026" in choose.text
    assert "Precio correcto por caja, sin IGV, en soles:" in asked.text
    assert "Corregido: Dulces Ejemplo · S/ 118.90 · 11/2026. El anterior queda tachado." in corrected.text
    assert f"· {strike('S/ 119.90')} · 11/2026 · corregido por Dueño el 20/11" in shown.text
    new, old = await _stored(db_pool, seeded.product)
    assert (new.corrects_id, old.corrected_by) == (wrong.id, new.id)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_old_correct_button_adds_no_second_correction(
    chat: CatalogChat, db_pool: Pool, seeded: Seeded
) -> None:
    """R-C17: a price already corrected cannot be corrected again."""
    await _up_to_amount(chat, seeded)
    await chat.send("119.90")
    [wrong] = await _stored(db_pool, seeded.product)
    await chat.press(f"cat_pricefix_{seeded.product}")
    await chat.press(f"cat_pricerow_{wrong.id}")
    await chat.send("118.90")
    await chat.press(f"cat_pricefix_{seeded.product}")

    await chat.press(f"cat_pricerow_{wrong.id}")
    await chat.send("1.00")

    assert len(await _stored(db_pool, seeded.product)) == 2


@pytest.mark.parametrize("channel", CHANNELS)
async def test_product_without_prices_says_so(chat: CatalogChat, seeded: Seeded) -> None:
    """R-C17: with no price there is nothing to correct."""
    [shown] = await chat.press(f"cat_prices_{seeded.product}")

    assert shown.rule_id == "CA-181"
    assert "Sin precios aún." in shown.text
    assert [b.title for b in shown.buttons] == ["Agregar precio", "Volver"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_long_history_fits_the_channel_and_counts_what_is_left(
    chat: CatalogChat, db_pool: Pool, seeded: Seeded
) -> None:
    """R-C22: a text with buttons holds 1024 characters, each strike mark one of them."""
    async with db_pool.connection() as conn:
        for day in range(1, 21):
            priced_on = date(2025, 10, day)
            wrong = await _price(conn, _row(seeded, seeded.dulces, "118.00", priced_on))
            right = _row(seeded, seeded.dulces, "119.00", priced_on)
            await _price(conn, replace(right, corrects_id=wrong))

    [shown] = await chat.press(f"cat_prices_{seeded.product}")

    rows = [line for line in shown.text.splitlines() if line.startswith("· ")]
    assert len(shown.text) <= _TEXT_MAX
    assert shown.text.endswith(f"\n…y {40 - len(rows)} más.")
    assert "corregido por Daniel" in shown.text


@pytest.mark.parametrize("channel", CHANNELS)
async def test_prices_stay_append_only(
    chat: CatalogChat, db_pool: Pool, seeded: Seeded, history: None
) -> None:
    """R-C17: after these flows the database still refuses to change a price."""
    await _up_to_amount(chat, seeded)
    await chat.send("119.90")

    async with db_pool.connection() as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="append-only"):
            await conn.execute("UPDATE catalog_prices SET amount = 1")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_another_products_supplier_row_asks_no_price(
    chat: CatalogChat, db_pool: Pool, seeded: Seeded
) -> None:
    """R-C17: a supplier row offered for one product asks no price once another one is on screen."""
    async with db_pool.connection() as conn:
        first = await products.get_product(conn, seeded.product)
        assert first is not None
        new = products.NewProduct("Otro", first.category_id, "caja", "caja", 1, "otro", "typed", None)
        other = await products.add_product(conn, new, actor=OWNER, now=SENT_AT)
    await chat.press(f"cat_pricenew_{seeded.product}")
    [found] = await chat.send("Dulces")
    await chat.press(f"cat_pricenew_{other.id}")

    replies = await chat.press(found.buttons[0].id)

    assert "CA-184" not in [sent.rule_id for sent in replies]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_supplier_picker_marks_a_flagged_supplier(
    chat: CatalogChat, db_pool: Pool, seeded: Seeded, history: None
) -> None:
    """R-C7: the offered suppliers and the search of the price picker carry the mark."""
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE catalog_parties SET sunat_estado = 'ACTIVO', sunat_condicion = 'NO HABIDO' WHERE id = %s",
            (seeded.panificadora,),
        )
    await chat.press(f"cat_prices_{seeded.product}")
    [offered] = await chat.press(f"cat_pricenew_{seeded.product}")
    await chat.press("cat_pricesearch")
    [found] = await chat.send("panificadora")

    assert [b.title for b in offered.buttons if b.title.startswith("⚠ Panificadora")]
    assert found.buttons[0].title.startswith("⚠ Panificadora")


async def _up_to_supplier_search(chat: CatalogChat, seeded: Seeded) -> Replies:
    await chat.press(f"cat_prices_{seeded.product}")
    await chat.press(f"cat_pricenew_{seeded.product}")
    return await chat.press("cat_pricesearch")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_supplier_search_volver_opens_the_price_history(chat: CatalogChat, seeded: Seeded) -> None:
    """R-K46: CA-183 shows "Volver" last and it opens the product's price history."""
    [asked] = await _up_to_supplier_search(chat, seeded)

    [history] = await chat.press(asked.buttons[-1].id)

    assert asked.rule_id == "CA-183"
    assert asked.buttons[-1].title == "Volver"
    assert history.rule_id == "CA-181"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_price_volver_asks_the_supplier_search_then_opens_the_history(
    chat: CatalogChat, seeded: Seeded
) -> None:
    """R-K46: CA-184's "Volver" asks CA-183 again; CA-183's next "Volver" opens the history."""
    await _up_to_supplier_search(chat, seeded)
    [found] = await chat.send("Dulces")
    [amount] = await chat.press(found.buttons[0].id)

    [search] = await chat.press(amount.buttons[-1].id)
    [history] = await chat.press(search.buttons[-1].id)

    assert amount.rule_id == "CA-184"
    assert amount.buttons[-1].title == "Volver"
    assert search.rule_id == "CA-183"
    assert search.buttons[-1].title == "Volver"
    assert history.rule_id == "CA-181"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_price_volver_with_no_question_before_opens_the_history(
    chat: CatalogChat, seeded: Seeded
) -> None:
    """R-K46: CA-184 reached from the supplier list is the first question and "Volver" opens the history."""
    [asked] = await _up_to_amount(chat, seeded)

    [history] = await chat.press(asked.buttons[-1].id)

    assert asked.rule_id == "CA-184"
    assert asked.buttons[-1].title == "Volver"
    assert history.rule_id == "CA-181"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_wrong_price_volver_asks_the_question_before(chat: CatalogChat, seeded: Seeded) -> None:
    """R-K46: CA-185 keeps the trail, so its "Volver" asks CA-183 again."""
    await _up_to_supplier_search(chat, seeded)
    [found] = await chat.send("Dulces")
    await chat.press(found.buttons[0].id)
    [wrong] = await chat.send("abc")

    [again] = await chat.press(wrong.buttons[-1].id)

    assert wrong.rule_id == "CA-185"
    assert wrong.buttons[-1].title == "Volver"
    assert again.rule_id == "CA-183"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_wrong_price_keeps_its_supplier_answer(
    chat: CatalogChat, db_pool: Pool, seeded: Seeded
) -> None:
    """R-K46: CA-185 keeps the draft, so typing the price again stores it for the same supplier."""
    await _up_to_amount(chat, seeded)
    [wrong] = await chat.send("abc")

    saved, shown = await chat.send("119.90")

    assert wrong.rule_id == "CA-185"
    assert "Guardado: Dulces Ejemplo · S/ 119.90" in saved.text
    assert shown.rule_id == "CA-180"
    assert [(p.party_id, p.amount) for p in await _stored(db_pool, seeded.product)] == [
        (seeded.dulces, Decimal("119.9"))
    ]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_correct_amount_volver_opens_the_price_history(
    chat: CatalogChat, db_pool: Pool, seeded: Seeded
) -> None:
    """R-K46: CA-187 shows "Volver" last and it opens the product's price history."""
    await _up_to_amount(chat, seeded)
    chat.at(SENT_AT)
    await chat.send("119.90")
    [wrong] = await _stored(db_pool, seeded.product)
    await chat.press(f"cat_pricefix_{seeded.product}")
    [asked] = await chat.press(f"cat_pricerow_{wrong.id}")

    [history] = await chat.press(asked.buttons[-1].id)

    assert asked.rule_id == "CA-187"
    assert asked.buttons[-1].title == "Volver"
    assert history.rule_id == "CA-180"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_wrong_correction_volver_opens_the_price_history(
    chat: CatalogChat, db_pool: Pool, seeded: Seeded
) -> None:
    """R-K46: CA-185 in a correction is the first question and "Volver" opens the price history."""
    await _up_to_amount(chat, seeded)
    await chat.send("119.90")
    [wrong] = await _stored(db_pool, seeded.product)
    await chat.press(f"cat_pricefix_{seeded.product}")
    await chat.press(f"cat_pricerow_{wrong.id}")
    [refused] = await chat.send("abc")

    [history] = await chat.press(refused.buttons[-1].id)

    assert refused.rule_id == "CA-185"
    assert refused.buttons[-1].title == "Volver"
    assert history.rule_id == "CA-180"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_stale_volver_on_the_price_question_asks_it_again(chat: CatalogChat, seeded: Seeded) -> None:
    """R-K46: "Volver" of another token on CA-184 asks the price question again."""
    await _up_to_supplier_search(chat, seeded)
    [found] = await chat.send("Dulces")
    [amount] = await chat.press(found.buttons[0].id)
    step, _, token = amount.buttons[-1].id.removeprefix("cat_back_1.").rpartition("_")

    [again] = await chat.press(f"cat_back_1.{step}_{int(token) + 1}")

    assert again.rule_id == "CA-184"
    assert again.buttons[-1].title == "Volver"
