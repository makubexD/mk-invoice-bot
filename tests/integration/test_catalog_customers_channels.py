"""Customers: adding one, its card, emails and representatives, on both channels (R-C10)."""

from __future__ import annotations

from datetime import UTC, datetime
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
    Sent,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from invoicebot.kernel import store
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.catalog import api, parties

pytestmark = pytest.mark.asyncio(loop_scope="session")

type Pool = AsyncConnectionPool[AsyncConnection[Any]]

FACTORIES = {**AVAILABLE, "catalog": api.build}
NAME = "Hostelería Ejemplo SL"
NOW = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)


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
    await chat.choose("cat_cuscountry_es")
    await chat.send("B00000000")
    await chat.send("Calle Ejemplo 10, Madrid")
    return await chat.choose("cat_cuscur_usd")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_new_customer_says_what_it_lacks(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C10: a customer is saved without any SUNAT lookup and says what is missing."""
    [saved] = await _add_spanish(chat)
    customer = await _only_customer(db_pool)

    [card] = await chat.press(f"cat_customer_{customer.id}")

    assert saved.rule_id == "CA-156"
    assert f"Catálogo · {NAME}" in saved.text
    assert "Guardado. Falta: correos y representante." in saved.text
    assert [b.title for b in saved.buttons] == ["Agregar correo", "Representante", "Listo", "Volver"]
    assert (customer.country, customer.tax_id, customer.currency) == ("España", "B00000000", "USD")
    assert "HOSTELERÍA EJEMPLO SL · España · NIF B00000000\nCalle Ejemplo 10, Madrid\n" in card.text
    assert "Moneda: USD · Incoterm en cotizaciones: EXW" in card.text
    assert "Correos: —\nRepresentante: —" in card.text
    assert [b.title for b in card.buttons] == [
        "Editar",
        "Correos",
        "Representante",
        "Ocultar cliente",
        "Historial",
        "Volver",
    ]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_emails_screen_lists_them_and_offers_to_add(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C22, R-C10: "Correos" lists the emails with "Agregar correo", "Quitar" and "Volver"."""
    await _add_spanish(chat)
    customer = await _only_customer(db_pool)
    await chat.press(f"cat_cusaddemail_{customer.id}")
    await chat.send("compras@hosteleria-ejemplo.example")

    [listed] = await chat.press(f"cat_cusemails_{customer.id}")

    assert listed.rule_id == "CA-158"
    assert "compras@hosteleria-ejemplo.example" in listed.text
    assert [b.title for b in listed.buttons] == ["Agregar correo", "Quitar", "Volver"]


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

    [marked] = await chat.choose(f"cat_cusrep_toggle0x{place}")
    saved = await chat.choose("cat_cusrep_done")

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
    await chat.choose("cat_cuscountry_other")
    await chat.send("Chile")
    await chat.send("no")
    await chat.send("Av. Ejemplo 1, Santiago")
    await chat.choose("cat_cuscur_eur")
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

    saved = await chat.choose("cat_cuscur_eur")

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


async def _new_customer_at_country(chat: CatalogChat, name: str) -> Replies:
    """Start a new customer, give its name and return the country question."""
    await chat.press("cat_newcustomer")
    return await chat.send(name)


async def _to_currency(chat: CatalogChat) -> Replies:
    """Answer the country, tax number and address of the customer asked; return the currency question."""
    await chat.choose("cat_cuscountry_es")
    await chat.send("B00000000")
    return await chat.send("Calle 1")


def _button_id(replies: Replies, base: str) -> str:
    return next(b.id for sent in replies for b in sent.buttons if b.id.startswith(f"{base}_"))


def _title_button(sent: Sent, title: str) -> str:
    return next(b.id for b in sent.buttons if b.title == title)


async def _add_people(pool: Pool, count: int) -> None:
    async with pool.connection() as conn:
        for number in range(count):
            await store.add_db_person(conn, f"Persona {number:02d}", now=NOW)


async def _second_customer(pool: Pool) -> int:
    new = parties.NewCustomer(
        short_name="Segundo", country="Chile", tax_id=None, address="Av. 2", currency="EUR"
    )
    async with pool.connection() as conn:
        return (await parties.add_customer(conn, new, actor=OWNER, now=NOW)).id


async def _customers(pool: Pool) -> list[parties.Party]:
    async with pool.connection() as conn:
        return await parties.list_parties(conn, "customer")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_buttons_of_an_earlier_new_customer_ask_the_second_one_again(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C22, R-C10: a country and a currency button of one new customer save nothing on the next one."""
    old_country = _button_id(await _new_customer_at_country(chat, "Uno"), "cat_cuscountry_es")
    old_currency = _button_id(await _to_currency(chat), "cat_cuscur_usd")
    await _new_customer_at_country(chat, "Dos")

    [country_again] = await chat.press(old_country)
    await _to_currency(chat)
    [currency_again] = await chat.press(old_currency)

    assert (country_again.rule_id, currency_again.rule_id) == ("CA-151", "CA-155")
    assert await _customers(db_pool) == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_field_buttons_of_another_customer_leave_this_one_unchanged(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C22, R-C10: a country and a currency button of customer A pressed while editing B change nothing."""
    await _add_spanish(chat)
    first = await _only_customer(db_pool)
    second_id = await _second_customer(db_pool)
    await chat.press(f"cat_cusedit_{first.id}")
    old_country = _button_id(await chat.press(f"cat_cusfield_country_{first.id}"), "cat_cuscountry_es")
    await chat.press(f"cat_cusedit_{first.id}")
    old_currency = _button_id(await chat.press(f"cat_cusfield_currency_{first.id}"), "cat_cuscur_usd")
    await chat.press(f"cat_cusedit_{second_id}")
    await chat.press(f"cat_cusfield_country_{second_id}")

    [country_again] = await chat.press(old_country)
    await chat.press(f"cat_cusedit_{second_id}")
    await chat.press(f"cat_cusfield_currency_{second_id}")
    [currency_again] = await chat.press(old_currency)

    assert (country_again.rule_id, currency_again.rule_id) == ("CA-151", "CA-155")
    second = next(c for c in await _customers(db_pool) if c.id == second_id)
    assert (second.country, second.currency) == ("Chile", "EUR")
    assert await _edit_rows(db_pool) == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_done_of_another_customers_representatives_saves_nothing(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C22, R-C10: "Listo" of customer A's list pressed on B's leaves B's representatives as they are."""
    await _add_spanish(chat)
    first = await _only_customer(db_pool)
    second_id = await _second_customer(db_pool)
    old_done = _button_id(await chat.press(f"cat_cusreps_{first.id}"), "cat_cusrep_done")
    [second_people] = await chat.press(f"cat_cusreps_{second_id}")
    place = [b.title for b in second_people.buttons].index(DB_PERSON_NAME)
    await chat.choose(f"cat_cusrep_toggle0x{place}")

    [again] = await chat.press(old_done)

    assert again.rule_id == "CA-160"
    async with db_pool.connection() as conn:
        assert await parties.reps(conn, second_id) == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_country_button_at_the_currency_question_opens_the_list(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C22, R-C10: a country button pressed at the currency question opens the list; nothing is saved."""
    old_country = _button_id(await _new_customer_at_country(chat, "Uno"), "cat_cuscountry_es")
    await _to_currency(chat)

    [listed] = await chat.press(old_country)

    assert listed.rule_id != "CA-155"
    assert await _customers(db_pool) == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_editing_the_tax_number_shows_the_stored_one_first(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C10, D3: the edit says what the tax number is now, and says it again after a bad answer."""
    await _add_spanish(chat)
    customer = await _only_customer(db_pool)

    asked = await chat.press(f"cat_cusfield_tax_{customer.id}")
    refused = await chat.send("x" * 21)

    assert _rules(asked) == ["CA-242", "CA-153"]
    assert f"Catálogo · {NAME}" in asked[0].text
    assert "Ahora: B00000000" in asked[0].text
    assert _rules(refused) == ["CA-242", "CA-153"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_new_customer_or_one_without_a_tax_number_shows_no_current_line(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C10, D3: nothing is shown while adding a customer, or when the edited one has no tax number."""
    await chat.press("cat_newcustomer")
    await chat.send("Importadora Ejemplo")
    await chat.choose("cat_cuscountry_other")
    adding = await chat.send("Chile")
    await chat.send("no")
    await chat.send("Av. Ejemplo 1, Santiago")
    await chat.choose("cat_cuscur_eur")
    customer = await _only_customer(db_pool)

    editing = await chat.press(f"cat_cusfield_tax_{customer.id}")

    assert _rules(adding) == ["CA-153"]
    assert _rules(editing) == ["CA-153"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_quitar_removes_the_picked_email_only(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C10: "Quitar" on "Correos" takes off the picked address and keeps the others."""
    await _add_spanish(chat)
    customer = await _only_customer(db_pool)
    for address in ("compras@example.com", "mal@example.com"):
        await chat.press(f"cat_cusaddemail_{customer.id}")
        await chat.send(address)
    [listed] = await chat.press(f"cat_cusemails_{customer.id}")

    [picker] = await chat.press(f"cat_cusdelpick_{customer.id}")
    replies = await chat.press(picker.buttons[1].id)

    assert "Quitar" in [b.title for b in listed.buttons]
    assert picker.rule_id == "CA-576"
    assert replies[0].rule_id == "CA-577"
    assert "mal@example.com" in replies[0].text
    assert (await _only_customer(db_pool)).emails == ("compras@example.com",)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_representative_page_has_volver_and_keeps_the_picks(chat: CatalogChat, db_pool: Pool) -> None:
    """R-K45, R-C10: CA-160's first page has no extra row; the next page's "Volver" goes back."""

    await _add_spanish(chat)
    customer = await _only_customer(db_pool)
    await _add_people(db_pool, 10)
    async with db_pool.connection() as conn:
        people = [person.display_name for person in await store.list_people(conn)]
    [first] = await chat.press(f"cat_cusreps_{customer.id}")

    assert first.rule_id == "CA-160"
    assert len(first.buttons) <= 10
    assert [b.title for b in first.buttons] == [*people[:7], "Más", "Listo"]
    assert "Volver" not in [b.title for b in first.buttons]
    [marked_first] = await chat.press(first.buttons[0].id)
    assert marked_first.buttons[0].title == f"✓ {people[0]}"
    [later] = await chat.press(_title_button(marked_first, "Más"))

    assert later.rule_id == "CA-160"
    assert len(later.buttons) <= 10
    assert [b.title for b in later.buttons] == [*people[7:], "Volver", "Listo"]
    [marked_later] = await chat.press(later.buttons[0].id)
    assert marked_later.buttons[0].title == f"✓ {people[7]}"
    [back] = await chat.press(_title_button(marked_later, "Volver"))

    assert back.rule_id == "CA-160"
    assert len(back.buttons) <= 10
    assert [b.id for b in back.buttons] == [b.id for b in marked_first.buttons]
    assert [b.title for b in back.buttons] == [b.title for b in marked_first.buttons]
    [again] = await chat.press(_title_button(back, "Más"))

    assert again.buttons[0].title == f"✓ {people[7]}"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_new_customer_volver_asks_the_field_before_and_drops_later_answers(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-K46: a new customer's "Volver" walks the fields back, dropping the answers after."""
    first = await chat.press("cat_newcustomer")
    country = await chat.send(NAME)
    tax = await chat.choose("cat_cuscountry_es")
    address = await chat.send("B00000000")
    back_tax = await chat.press(address[0].buttons[-1].id)
    back_country = await chat.press(back_tax[0].buttons[-1].id)
    await chat.choose("cat_cuscountry_es")
    await chat.send("B11111111")
    await chat.send("Calle Nueva 2")
    saved = await chat.choose("cat_cuscur_usd")

    assert first[0].rule_id == "CA-150"
    assert first[0].buttons[-1].title == "Volver"
    assert country[0].rule_id == "CA-151"
    assert country[0].buttons[-1].title == "Volver"
    assert tax[0].rule_id == "CA-153"
    assert tax[0].buttons[-1].title == "Volver"
    assert address[0].rule_id == "CA-154"
    assert address[0].buttons[-1].title == "Volver"
    assert _rules(back_tax) == ["CA-153"]
    assert _rules(back_country) == ["CA-151"]
    assert _rules(saved) == ["CA-156"]
    customer = await _only_customer(db_pool)
    assert (customer.short_name, customer.tax_id, customer.address) == (
        NAME,
        "B11111111",
        "Calle Nueva 2",
    )


@pytest.mark.parametrize("channel", CHANNELS)
async def test_typed_country_volver_asks_the_country_choice(chat: CatalogChat, db_pool: Pool) -> None:
    """R-K46: CA-152's "Volver" asks the country choice and a new answer asks the typed question again."""
    await chat.press("cat_newcustomer")
    await chat.send("Importadora Ejemplo")
    typed = await chat.choose("cat_cuscountry_other")
    back = await chat.press(typed[0].buttons[-1].id)
    asked_again = await chat.choose("cat_cuscountry_other")
    after = await chat.send("Chile")

    assert typed[0].rule_id == "CA-152"
    assert typed[0].buttons[-1].title == "Volver"
    assert back[0].rule_id == "CA-151"
    assert back[0].buttons[-1].title == "Volver"
    assert asked_again[0].rule_id == "CA-152"
    assert asked_again[0].buttons[-1].title == "Volver"
    assert after[0].rule_id == "CA-153"
    assert await _customers(db_pool) == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_edit_first_field_volver_opens_the_customer_card(chat: CatalogChat, db_pool: Pool) -> None:
    """R-K46: an edit's first question ends with "Volver" to the customer's card."""
    await _add_spanish(chat)
    customer = await _only_customer(db_pool)
    asked = await chat.press(f"cat_cusfield_name_{customer.id}")
    card = await chat.press(asked[0].buttons[-1].id)

    assert asked[0].rule_id == "CA-150"
    assert asked[0].buttons[-1].title == "Volver"
    assert [r.rule_id for r in card] == ["CA-157"]
    assert await _edit_rows(db_pool) == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_add_email_and_retry_volver_open_the_customer_card(chat: CatalogChat, db_pool: Pool) -> None:
    """R-K46: CA-159 and its retry CA-123 end with "Volver" to the customer's card."""
    await _add_spanish(chat)
    customer = await _only_customer(db_pool)
    asked = await chat.press(f"cat_cusaddemail_{customer.id}")
    refused = await chat.send("no-es-correo")
    card = await chat.press(refused[0].buttons[-1].id)

    assert asked[0].rule_id == "CA-159"
    assert asked[0].buttons[-1].title == "Volver"
    assert _rules(refused) == ["CA-123"]
    assert refused[0].buttons[-1].title == "Volver"
    assert [r.rule_id for r in card] == ["CA-157"]
    assert (await _only_customer(db_pool)).emails == ()


@pytest.mark.parametrize("channel", CHANNELS)
async def test_saved_customer_volver_opens_the_card_and_saves_nothing(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-K46: CA-156 ends with "Volver" to the customer's card; pressing it creates nothing."""
    saved = await _add_spanish(chat)
    card = await chat.press(saved[0].buttons[-1].id)

    assert saved[0].rule_id == "CA-156"
    assert saved[0].buttons[-1].title == "Volver"
    assert [r.rule_id for r in card] == ["CA-157"]
    assert len(await _customers(db_pool)) == 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_stale_customer_volver_asks_the_open_question(chat: CatalogChat, db_pool: Pool) -> None:
    """R-K46: a second press of a customer question's "Volver" asks the open question, not twice back."""
    await chat.press("cat_newcustomer")
    country = await chat.send(NAME)
    pressed = country[0].buttons[-1].id
    once = await chat.press(pressed)
    twice = await chat.press(pressed)

    assert once[0].rule_id == "CA-150"
    assert twice[0].rule_id == "CA-150"
    assert twice[0].buttons[-1].title == "Volver"
    assert await _customers(db_pool) == []
