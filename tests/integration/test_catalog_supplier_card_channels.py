"""The supplier card and its fields, on both channels, against real Postgres (R-C7, R-C8)."""

from __future__ import annotations

from dataclasses import replace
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
    CatalogChat,
    Channel,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, SEEDED_GROUPS, catalog_fake_sunat
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.catalog import api, parties, prices, products

pytestmark = pytest.mark.asyncio(loop_scope="session")

type Pool = AsyncConnectionPool[AsyncConnection[Any]]

FACTORIES = {**AVAILABLE, "catalog": api.build}
NOW = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
# Midday UTC, so the owner's calendar shows the same day.
CHECKED = datetime(2026, 11, 28, 17, 0, tzinfo=UTC)
CARD_ROWS = [
    "Editar",
    "Contactos",
    "Sedes",
    "Categorías",
    "Productos y precios",
    "Correo cotizaciones",
    "Moneda y términos",
    "Cuenta bancaria",
    "Ocultar proveedor",
    "Volver",
]


@pytest.fixture
def chat(db_pool: Pool, tmp_path: Path, channel: Channel) -> CatalogChat:
    deps = ModuleDeps(sunat=catalog_fake_sunat(), company_ruc=COMPANY_RUC)
    return CatalogChat(db_pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=OWNER)


async def _category(conn: AsyncConnection[Any], name: str) -> int:
    group = next(g for g in await parties.groups(conn) if g.name == SEEDED_GROUPS[1])
    return (await parties.add_category(conn, group.id, name, actor=OWNER, now=NOW)).id


def _facts(category_id: int) -> parties.NewSupplier:
    return parties.NewSupplier(
        ruc="20000000010",
        short_name="Bebidas Ejemplo",
        legal_name="BEBIDAS EJEMPLO S.A.C.",
        estado="ACTIVO",
        condicion="HABIDO",
        address="Av. Ejemplo 1, Lima",
        verification="verified",
        checked_at=CHECKED,
        category_ids=[category_id],
    )


async def _price(conn: AsyncConnection[Any], party_id: int, category_id: int, name: str) -> int:
    new = products.NewProduct(name, category_id, "caja", "caja", 1, name.lower(), "typed", None)
    product = await products.add_product(conn, new, actor=OWNER, now=NOW)
    price = prices.NewPrice(
        product.id, party_id, Decimal("31.20"), "PEN", "caja", date(2026, 9, 15), "typed", None
    )
    await prices.add_price(conn, price, actor=OWNER, now=NOW)
    return product.id


async def _supplier(pool: Pool) -> tuple[int, int]:
    """Store the card's supplier; return its id and its one priced product's."""
    async with pool.connection() as conn:
        category_id = await _category(conn, "Bebidas")
        party = await parties.add_supplier(conn, _facts(category_id), actor=OWNER, now=NOW)
        contact = parties.NewContact("Eva", "Ventas")
        await parties.add_contact(conn, party.id, contact, actor=OWNER, now=NOW)
        branch = parties.NewBranch("Norte", None, [], "0003")
        await parties.add_branch(conn, party.id, branch, actor=OWNER, now=NOW)
        product_id = await _price(conn, party.id, category_id, "Agua 500 ml")
    return party.id, product_id


async def _edits(pool: Pool) -> list[dict[str, Any]]:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT detail FROM k_audit WHERE action = 'supplier_edited' ORDER BY id")
        return [row[0] for row in await cur.fetchall()]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_card_shows_every_field_and_ten_rows(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C8: the card has one line per field and its ten rows."""
    party_id, _ = await _supplier(db_pool)

    [card] = await chat.press(f"cat_supplier_{party_id}")

    assert card.rule_id == "CA-120"
    for line in (
        "BEBIDAS EJEMPLO S.A.C. · RUC 20000000010",
        "SUNAT: activo, habido (revisado 28/11)",
        "Categorías: Bebidas",
        "Cotizaciones: —",
        "Moneda: soles · Condiciones: —",
        "Cuenta bancaria: — (opcional)",
        "Contactos: Eva (ventas)",
        "Sedes: Norte (anexo 0003)",
        "Productos: 1 · último precio 09/2026",
    ):
        assert line in card.text
    assert "⚠" not in card.text
    assert [b.title for b in card.buttons] == CARD_ROWS


@pytest.mark.parametrize("channel", CHANNELS)
async def test_flagged_supplier_is_marked_on_card_and_list(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C7: a no-habido supplier carries the mark on its card and its list row."""
    async with db_pool.connection() as conn:
        facts = replace(_facts(await _category(conn, "Bebidas")), condicion="NO HABIDO")
        party = await parties.add_supplier(conn, facts, actor=OWNER, now=NOW)

    [card] = await chat.press(f"cat_supplier_{party.id}")
    [listed] = await chat.press("cat_suppliers")

    assert "⚠ no habido\nBEBIDAS EJEMPLO" in card.text
    assert listed.buttons[0].title.startswith("⚠ ")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_unverified_supplier_card_says_so(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C8: a supplier saved without any answer shows its RUC alone and is not verified."""
    async with db_pool.connection() as conn:
        facts = replace(
            _facts(await _category(conn, "Bebidas")),
            legal_name=None,
            estado=None,
            condicion=None,
            address=None,
            verification="unverified",
            checked_at=None,
        )
        party = await parties.add_supplier(conn, facts, actor=OWNER, now=NOW)

    [card] = await chat.press(f"cat_supplier_{party.id}")

    assert "RUC 20000000010\nSUNAT: sin verificar\n" in card.text
    assert card.text.endswith("Productos: 0")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_quote_email_is_checked_saved_and_audited(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C19: a bad address is asked again; a good one is saved lower-cased with one audit row."""
    party_id, _ = await _supplier(db_pool)
    await chat.press(f"cat_supemail_{party_id}")

    refused = await chat.send("no-es-correo")
    saved = await chat.send("Ventas@bebidas-ejemplo.example")

    assert [sent.rule_id for sent in refused] == ["CA-123"]
    assert [sent.rule_id for sent in saved] == ["CA-121", "CA-120"]
    assert "Cotizaciones: ventas@bebidas-ejemplo.example" in saved[1].text
    assert await _edits(db_pool) == [{"fields": {"quote_email": "(not recorded)"}}]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_currency_and_terms_are_saved_together(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C8: the currency and the terms are one save, and "no" clears the terms."""
    party_id, _ = await _supplier(db_pool)

    [asked] = await chat.press(f"cat_supterms_{party_id}")
    await chat.choose("cat_supcur_usd")
    saved = await chat.send("50 % adelanto, saldo a la entrega")

    assert [b.title for b in asked.buttons] == ["Soles", "Dólares", "Euros", "Volver"]
    assert "Moneda: dólares · Condiciones: 50 % adelanto, saldo a la entrega" in saved[1].text
    assert len(await _edits(db_pool)) == 1

    await chat.press(f"cat_supterms_{party_id}")
    await chat.choose("cat_supcur_pen")
    cleared = await chat.send("No")

    assert "Moneda: soles · Condiciones: —" in cleared[1].text


async def _focus_text(pool: Pool) -> str:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT coalesce(string_agg(state::text, ' '), '') FROM k_focus")
        row = await cur.fetchone()
    assert row is not None
    return str(row[0])


@pytest.mark.parametrize("channel", CHANNELS)
async def test_bank_account_is_asked_last_and_shows_its_last_digits(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C19: the bank, the currency, then the number; the card shows only the last four digits."""
    party_id, _ = await _supplier(db_pool)

    [bank_q] = await chat.press(f"cat_supbank_{party_id}")
    [currency_q] = await chat.send("Banco A")
    [account_q] = await chat.choose("cat_supbankcur_pen")
    assert "0011001234" not in await _focus_text(db_pool)
    saved = await chat.send("0011001234")

    assert [bank_q.rule_id, currency_q.rule_id, account_q.rule_id] == ["CA-126", "CA-128", "CA-127"]
    assert "Cuenta bancaria: Banco A ···1234" in saved[1].text
    assert "0011001234" not in saved[1].text
    assert len(await _edits(db_pool)) == 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_bank_typed_currency_is_asked_again(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C19: typed text where the currency buttons are asks the currency again."""
    party_id, _ = await _supplier(db_pool)
    await chat.press(f"cat_supbank_{party_id}")
    await chat.send("Banco A")

    [again] = await chat.send("soles")

    assert again.rule_id == "CA-128"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_bank_account_too_long_is_asked_again_and_never_kept_in_focus(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C19: a number over 34 characters asks it again; no focus state holds a number."""
    party_id, _ = await _supplier(db_pool)
    await chat.press(f"cat_supbank_{party_id}")
    await chat.send("Banco A")
    await chat.choose("cat_supbankcur_usd")
    too_long = "1" * 35

    [again] = await chat.send(too_long)
    saved = await chat.send("0011001234")

    assert again.rule_id == "CA-127"
    assert too_long not in await _focus_text(db_pool)
    assert "Banco A ···1234" in saved[1].text
    assert "0011001234" not in await _focus_text(db_pool)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_new_short_name_changes_the_heading(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C8: "Editar" renames the supplier; a too long name is asked again."""
    party_id, _ = await _supplier(db_pool)
    await chat.press(f"cat_supedit_{party_id}")

    refused = await chat.send("x" * 41)
    saved = await chat.send("Bebidas Norte")

    assert [sent.rule_id for sent in refused] == ["CA-112"]
    assert "Catálogo · Bebidas Norte" in saved[1].text


@pytest.mark.parametrize("channel", CHANNELS)
async def test_categories_edit_keeps_a_hidden_one(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C16: editing the categories keeps one that is hidden and so has no toggle."""
    party_id, _ = await _supplier(db_pool)
    async with db_pool.connection() as conn:
        added = await _category(conn, "Embalaje")
        old = await _category(conn, "Antigua")
        marked = [c.id for c in await parties.party_categories(conn, party_id)]
        await parties.set_party_categories(conn, party_id, [*marked, old], actor=OWNER, now=NOW)
        await parties.hide_category(conn, old, True, actor=OWNER, now=NOW)

    [toggles] = await chat.press(f"cat_supcats_{party_id}")
    await chat.choose(f"cat_supcat_toggle{added}")
    saved = await chat.choose("cat_supcat_done")

    assert "✓ Bebidas" in [b.title for b in toggles.buttons]
    assert [sent.rule_id for sent in saved] == ["CA-121", "CA-120"]
    async with db_pool.connection() as conn:
        names = {c.name for c in await parties.party_categories(conn, party_id)}
    assert names == {"Antigua", "Bebidas", "Embalaje"}


@pytest.mark.parametrize("channel", CHANNELS)
async def test_products_row_lists_the_priced_products(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C17: "Productos y precios" has one row per product, which opens its card."""
    party_id, product_id = await _supplier(db_pool)

    [listed] = await chat.press(f"cat_supprices_{party_id}")

    assert listed.rule_id == "CA-129"
    assert [b.id for b in listed.buttons] == [
        f"cat_product_{product_id}",
        f"cat_supplier_{party_id}",
    ]


async def _second_supplier(pool: Pool) -> int:
    """Store a second supplier, "Otro Proveedor", and return its id."""
    async with pool.connection() as conn:
        category_id = await _category(conn, "Otros")
        facts = replace(_facts(category_id), ruc="20000000029", short_name="Otro Proveedor")
        return (await parties.add_supplier(conn, facts, actor=OWNER, now=NOW)).id


@pytest.mark.parametrize("channel", CHANNELS)
async def test_terms_currency_of_another_supplier_asks_this_one_again(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C22, R-C8: supplier A's currency button pressed on supplier B's question asks B's again."""
    first_id, _ = await _supplier(db_pool)
    second_id = await _second_supplier(db_pool)
    [first] = await chat.press(f"cat_supterms_{first_id}")
    old = next(b.id for b in first.buttons if b.id.startswith("cat_supcur_usd_"))
    await chat.press(f"cat_supterms_{second_id}")

    [again] = await chat.press(old)

    assert again.rule_id == "CA-124"
    assert "Otro Proveedor" in again.text
    assert [b.title for b in again.buttons] == ["Soles", "Dólares", "Euros", "Volver"]
    await chat.choose("cat_supcur_eur")
    saved = await chat.send("30 días")
    assert "Moneda: euros · Condiciones: 30 días" in saved[1].text


@pytest.mark.parametrize("channel", CHANNELS)
async def test_bank_currency_of_another_supplier_asks_this_one_again(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C22, R-C19: supplier A's bank currency button pressed on supplier B's question asks B's again."""
    first_id, _ = await _supplier(db_pool)
    second_id = await _second_supplier(db_pool)
    await chat.press(f"cat_supbank_{first_id}")
    [first] = await chat.send("Banco A")
    old = next(b.id for b in first.buttons if b.id.startswith("cat_supbankcur_usd_"))
    await chat.press(f"cat_supbank_{second_id}")
    await chat.send("Banco B")

    [again] = await chat.press(old)

    assert again.rule_id == "CA-128"
    assert [b.title for b in again.buttons] == ["Soles", "Dólares", "Euros", "Volver"]
    await chat.choose("cat_supbankcur_pen")
    saved = await chat.send("0011001234")
    assert "Cuenta bancaria: Banco B ···1234" in saved[1].text


@pytest.mark.parametrize("channel", CHANNELS)
async def test_terms_currency_after_the_flow_moved_on_opens_the_list(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C22, R-C8: a currency button pressed at the terms question opens the list; nothing is saved."""
    party_id, _ = await _supplier(db_pool)
    [asked] = await chat.press(f"cat_supterms_{party_id}")
    old = next(b.id for b in asked.buttons if b.id.startswith("cat_supcur_usd_"))
    await chat.choose("cat_supcur_pen")

    [listed] = await chat.press(old)

    assert listed.rule_id == "CA-105"
    assert await _edits(db_pool) == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_bank_currency_at_the_number_question_opens_the_list(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C22, R-C19: a bank currency button pressed at the number question opens the list, saving nothing."""
    party_id, _ = await _supplier(db_pool)
    await chat.press(f"cat_supbank_{party_id}")
    [asked] = await chat.send("Banco A")
    old = next(b.id for b in asked.buttons if b.id.startswith("cat_supbankcur_usd_"))
    await chat.choose("cat_supbankcur_pen")

    [listed] = await chat.press(old)

    assert listed.rule_id == "CA-105"
    assert await _edits(db_pool) == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_terms_question_shows_the_stored_terms_first(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C8, D3: the edit says what the terms are now, and says it again after a bad answer."""
    party_id, _ = await _supplier(db_pool)
    async with db_pool.connection() as conn:
        fields = {"terms": "50 % adelanto"}
        await parties.update_party(conn, party_id, fields, actor=OWNER, now=NOW)
    await chat.press(f"cat_supterms_{party_id}")

    asked = await chat.choose("cat_supcur_usd")
    refused = await chat.send("x" * 201)

    assert [sent.rule_id for sent in asked] == ["CA-242", "CA-125"]
    assert "Ahora: 50 % adelanto" in asked[0].text
    assert "Catálogo · Bebidas Ejemplo" in asked[0].text
    assert [sent.rule_id for sent in refused] == ["CA-242", "CA-125"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_terms_question_without_stored_terms_shows_no_current_line(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C8, D3: nothing is shown when the supplier has no terms."""
    party_id, _ = await _supplier(db_pool)
    await chat.press(f"cat_supterms_{party_id}")

    asked = await chat.choose("cat_supcur_usd")

    assert [sent.rule_id for sent in asked] == ["CA-125"]
