"""Customers: adding one, its card, emails and representatives, on both channels (R-C10)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    DB_PERSON_NAME,
    OWNER,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.catalog import api, parties

pytestmark = pytest.mark.asyncio(loop_scope="session")

type Pool = AsyncConnectionPool[AsyncConnection[Any]]

FACTORIES = {**AVAILABLE, "catalog": api.build}
NAME = "Hostelería Ejemplo SL"


@pytest.fixture
def chat(db_pool: Pool, tmp_path: Path, channel: Channel) -> CatalogChat:
    deps = ModuleDeps(sunat=catalog_fake_sunat(), company_ruc=COMPANY_RUC)
    return CatalogChat(db_pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=OWNER)


async def _only_customer(pool: Pool) -> parties.Party:
    async with pool.connection() as conn:
        [customer] = await parties.list_parties(conn, "customer")
        return customer


async def _edit_rows(pool: Pool) -> list[dict[str, Any]]:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT detail FROM k_audit WHERE action = 'customer_edited' ORDER BY id")
        return [row[0] for row in await cur.fetchall()]


def _rules(replies: Replies) -> list[str | None]:
    return [sent.rule_id for sent in replies]


async def _add_spanish(chat: CatalogChat) -> Replies:
    """Add the Spanish customer and return the last reply."""
    await chat.press("cat_customers")
    await chat.press("cat_newcustomer")
    await chat.send(NAME)
    await chat.press("cat_cuscountry_es")
    await chat.send("B00000000")
    await chat.send("Calle Ejemplo 10, Madrid")
    return await chat.press("cat_cuscur_usd")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_new_customer_says_what_it_lacks(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C10: a customer is saved without any SUNAT lookup and says what is missing."""
    [saved] = await _add_spanish(chat)
    customer = await _only_customer(db_pool)

    [card] = await chat.press(f"cat_customer_{customer.id}")

    assert saved.rule_id == "CA-156"
    assert f"Catálogo · {NAME}" in saved.text
    assert "Guardado. Falta: correos y representante." in saved.text
    assert [b.title for b in saved.buttons] == ["Agregar correo", "Representante", "Listo"]
    assert (customer.country, customer.tax_id, customer.currency) == ("España", "B00000000", "USD")
    assert "HOSTELERÍA EJEMPLO SL · España · NIF B00000000\nCalle Ejemplo 10, Madrid\n" in card.text
    assert "Moneda: USD · Incoterm en cotizaciones: EXW" in card.text
    assert "Correos: —\nRepresentante: —" in card.text
    assert [b.title for b in card.buttons] == [
        "Editar",
        "Correos",
        "Representante",
        "Ocultar cliente",
        "Volver",
    ]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_email_and_representative_show_on_the_card(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C10: a checked email and a picked person are saved and shown."""
    await _add_spanish(chat)
    customer = await _only_customer(db_pool)
    await chat.press(f"cat_cusaddemail_{customer.id}")
    refused = await chat.send("no-es-correo")
    with_email = await chat.send("Compras@hosteleria-ejemplo.example")
    [people] = await chat.press(f"cat_cusreps_{customer.id}")
    place = [b.title for b in people.buttons].index(DB_PERSON_NAME)

    [marked] = await chat.press(f"cat_cusrep_toggle0_{place}")
    saved = await chat.press("cat_cusrep_done")

    assert _rules(refused) == ["CA-123"]
    assert "Correos: compras@hosteleria-ejemplo.example" in with_email[1].text
    assert marked.buttons[place].title == f"✓ {DB_PERSON_NAME}"
    assert _rules(saved) == ["CA-121", "CA-157"]
    assert f"Representante: {DB_PERSON_NAME}" in saved[1].text


@pytest.mark.parametrize("channel", CHANNELS)
async def test_other_country_without_tax_number(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C10: a typed country is taken, and without a tax number the card has no tax clause."""
    await chat.press("cat_newcustomer")
    await chat.send("Importadora Ejemplo")
    await chat.press("cat_cuscountry_other")
    await chat.send("Chile")
    await chat.send("no")
    await chat.send("Av. Ejemplo 1, Santiago")
    await chat.press("cat_cuscur_eur")
    customer = await _only_customer(db_pool)

    [card] = await chat.press(f"cat_customer_{customer.id}")

    assert "IMPORTADORA EJEMPLO · Chile\n" in card.text


@pytest.mark.parametrize("channel", CHANNELS)
async def test_editing_one_field_writes_one_audit_row(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C19: each edited field is saved with its own audit row."""
    await _add_spanish(chat)
    customer = await _only_customer(db_pool)
    [menu] = await chat.press(f"cat_cusedit_{customer.id}")
    await chat.press(f"cat_cusfield_currency_{customer.id}")

    saved = await chat.press("cat_cuscur_eur")

    assert [b.title for b in menu.buttons] == [
        "Nombre",
        "País",
        "Número fiscal",
        "Dirección",
        "Moneda",
        "Volver",
    ]
    assert "Moneda: EUR" in saved[1].text
    assert await _edit_rows(db_pool) == [{"fields": {"currency": "EUR"}}]
