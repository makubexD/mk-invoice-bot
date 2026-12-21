"""Integration tests for the partner module's screens and menu (R-PD1, R-PD2, R-PD3, R-PD12, R-PD13)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from itertools import count
from typing import Any

import pytest
import pytest_asyncio
from code_key import CODE_KEY
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat, clear_catalog
from invoicebot.channels.base import InboundMessage, OutboundMessage
from invoicebot.kernel import store as kernel_store
from invoicebot.kernel.access import Roles, areas_for
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.context import DEFAULT_CHANNEL, KernelServices
from invoicebot.kernel.front_door import FrontDoor
from invoicebot.kernel.menu import MenuSlot, module_entries
from invoicebot.kernel.people import DbSenders
from invoicebot.kernel.registry import Module, ModuleOff, ModuleProblem, Registry
from invoicebot.kernel.texts import LiveTexts
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.partner import ids, store, texts_es
from invoicebot.modules.partner import module as partner_module

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2027, 1, 14, 12, 0, tzinfo=UTC)
PERSON = "p-partner-screens"
_external_ids = count(1)
Pool = AsyncConnectionPool[AsyncConnection[Any]]


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Pool) -> AsyncIterator[None]:
    """Start each test with no partner data, grant, focus, outbox row or catalog product of the person."""

    async def wipe() -> None:
        async with db_pool.connection() as conn:
            await conn.execute("DELETE FROM k_grants WHERE profile_id = %s", (PERSON,))
            await conn.execute("DELETE FROM k_focus WHERE profile_id = %s", (PERSON,))
            await conn.execute('DELETE FROM outbox WHERE "to" = %s', (PERSON,))
            await conn.execute("DELETE FROM messages WHERE profile_id = %s", (PERSON,))
            await conn.execute("DELETE FROM k_people WHERE profile_id = %s", (PERSON,))
            await conn.execute(
                "UPDATE k_people SET partner_company_id = NULL WHERE partner_company_id IS NOT NULL"
            )
            await conn.execute("DELETE FROM partner_operations")
            await conn.execute("DELETE FROM partner_emails")
            await conn.execute("DELETE FROM partner_companies")
            await clear_catalog(conn)

    await wipe()
    yield
    await wipe()


def _module() -> Module:
    deps = ModuleDeps(sunat=catalog_fake_sunat(), company_ruc=COMPANY_RUC)
    return partner_module.build(ErpConfig(enabled=("catalog", "partner")), Roles("owner", frozenset()), deps)


def _door(module: Module) -> FrontDoor:
    registry = Registry.build([module], frozenset({"pendientes", "ayuda", "start"}))
    senders = DbSenders()
    senders.add(kernel_store.DbPerson(PERSON, "Pablo Ejemplo", 1, None))
    services = KernelServices(
        senders, lambda _id: DEFAULT_CHANNEL, lambda _c, _s: False, "UTC", MenuSlot(), code_key=CODE_KEY
    )
    return FrontDoor(registry, timedelta(minutes=120), LiveTexts(registry.catalogs()), services)


def _msg(text: str = "", *, button_id: str | None = None) -> InboundMessage:
    return InboundMessage(
        channel="telegram",
        external_id=f"partner-screens-{next(_external_ids)}",
        profile_id=PERSON,
        sender_role="sender",
        text=text,
        button_id=button_id,
        received_at=NOW,
    )


async def _send(pool: Pool, door: FrontDoor, msg: InboundMessage) -> list[OutboundMessage]:
    """Grant the area, hand ``msg`` to the door and return what it queued for the person."""
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT coalesce(max(id), 0) FROM outbox")
        row = await cur.fetchone()
        assert row is not None
        last_id = row[0]
        await kernel_store.grant(conn, PERSON, ids.AREA, "owner", NOW)
        await conn.commit()
        assert await door(conn, msg)
        cur = await conn.execute(
            'SELECT payload_json FROM outbox WHERE id > %s AND "to" = %s ORDER BY id',
            (last_id, PERSON),
        )
        return [OutboundMessage.model_validate(row[0]) for row in await cur.fetchall()]


async def _person_with_company(pool: Pool, name: str) -> int:
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_people (profile_id, display_name, source) VALUES (%s, %s, 'db')",
            (PERSON, "Pablo Ejemplo"),
        )
        company_id = await store.create_company(conn, name)
        await store.set_person_company(conn, PERSON, company_id)
        await conn.commit()
    return company_id


async def _operation(pool: Pool, company_id: int, customer_id: int) -> tuple[int, str]:
    async with pool.connection() as conn:
        operation_id, number = await store.create_operation(conn, company_id, customer_id)
        await conn.commit()
    return operation_id, number


async def _product_with_cost(pool: Pool, name: str, cost: str) -> int:
    """Insert one supplier, product and cost price with plain SQL; return the product id."""
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT id FROM catalog_groups ORDER BY id LIMIT 1")
        row = await cur.fetchone()
        assert row is not None
        group_id = int(row[0])
        cur = await conn.execute(
            "INSERT INTO catalog_categories (group_id, name) VALUES (%s, %s) RETURNING id",
            (group_id, "Categoría Ejemplo"),
        )
        row = await cur.fetchone()
        assert row is not None
        category_id = int(row[0])
        cur = await conn.execute(
            "INSERT INTO catalog_parties (kind, short_name, ruc, verification) "
            "VALUES ('supplier', %s, %s, 'unverified') RETURNING id",
            ("Proveedor Ejemplo", "20000000001"),
        )
        row = await cur.fetchone()
        assert row is not None
        supplier_id = int(row[0])
        cur = await conn.execute(
            "INSERT INTO catalog_products "
            "(name, category_id, purchase_unit, export_unit, factor, created_by) "
            "VALUES (%s, %s, 'caja', 'caja', 1, 'partner-screens') RETURNING id",
            (name, category_id),
        )
        row = await cur.fetchone()
        assert row is not None
        product_id = int(row[0])
        await conn.execute(
            "INSERT INTO catalog_prices "
            "(product_id, party_id, amount, currency, priced_on, source, created_by) "
            "VALUES (%s, %s, %s, 'PEN', date '2026-12-01', 'typed', 'partner-screens')",
            (product_id, supplier_id, cost),
        )
        await conn.commit()
    return product_id


async def test_the_command_opens_the_partner_menu_without_other_areas(db_pool: Pool) -> None:
    """R-PD3: PD-010 has Nueva cotización, Mis cotizaciones, Operaciones and Catálogo only, no bank."""
    await _person_with_company(db_pool, "Empresa Pantalla Menú S.A.C.")
    module = _module()
    door = _door(module)

    replies = await _send(db_pool, door, _msg(f"/{ids.COMMAND}"))

    [menu] = replies
    assert menu.rule_id == texts_es.HELLO
    assert "Pablo Ejemplo" in menu.text
    assert "Empresa Pantalla Menú S.A.C." in menu.text
    assert [b.title for b in menu.buttons] == [
        texts_es.PARTNER.text(texts_es.NEW_QUOTE_BUTTON),
        texts_es.PARTNER.text(texts_es.MINE_BUTTON),
        texts_es.PARTNER.text(texts_es.OPERATIONS_BUTTON),
        texts_es.PARTNER.text(texts_es.CATALOG_BUTTON),
    ]
    areas = areas_for("sender", frozenset({ids.AREA}))
    assert module_entries(door.registry, areas) == [(ids.COMMAND, texts_es.PARTNER.text(texts_es.MENU))]


async def test_operations_lists_only_the_own_company_operations(db_pool: Pool) -> None:
    """R-PD2: Operaciones lists the own company's operations and never another company's."""
    company_a = await _person_with_company(db_pool, "Empresa Pantalla A S.A.C.")
    async with db_pool.connection() as conn:
        company_b = await store.create_company(conn, "Empresa Pantalla B S.A.C.")
        await conn.commit()
    _, own_number = await _operation(db_pool, company_a, 501)
    _, foreign_number = await _operation(db_pool, company_b, 502)
    door = _door(_module())
    await _send(db_pool, door, _msg(f"/{ids.COMMAND}"))

    replies = await _send(db_pool, door, _msg(button_id=f"{ids.PREFIX}operations_0"))

    [page] = replies
    assert page.rule_id == texts_es.OPERATIONS
    assert own_number in page.text
    assert foreign_number not in page.text


async def test_a_stale_button_of_another_company_answers_pd070(db_pool: Pool) -> None:
    """R-PD2: a stale button naming another company's operation answers PD-070 and shows no number."""
    await _person_with_company(db_pool, "Empresa Pantalla Propia S.A.C.")
    async with db_pool.connection() as conn:
        company_b = await store.create_company(conn, "Empresa Pantalla Ajena S.A.C.")
        await conn.commit()
    foreign_id, foreign_number = await _operation(db_pool, company_b, 503)
    door = _door(_module())
    await _send(db_pool, door, _msg(f"/{ids.COMMAND}"))

    replies = await _send(db_pool, door, _msg(button_id=f"{ids.PREFIX}operation_{foreign_id}"))

    [refused] = replies
    assert refused.rule_id == texts_es.OWNER_ONLY
    assert foreign_number not in refused.text
    assert texts_es.PARTNER.text(texts_es.OWNER_ONLY, action="ver eso") in refused.text


async def test_catalog_shows_a_product_with_its_cost_and_offers_no_edits(db_pool: Pool) -> None:
    """R-PD3: the catalog list shows a product with its cost price and no add or edit button."""
    await _person_with_company(db_pool, "Empresa Pantalla Catálogo S.A.C.")
    product_id = await _product_with_cost(db_pool, "Producto Ejemplo", "10.00")
    assert product_id > 0
    door = _door(_module())
    await _send(db_pool, door, _msg(f"/{ids.COMMAND}"))

    replies = await _send(db_pool, door, _msg(button_id=f"{ids.PREFIX}catalog_0"))

    [page] = replies
    assert page.rule_id == texts_es.CATALOG
    assert "Producto Ejemplo · S/ 10.00" in page.text
    assert [b.title for b in page.buttons] == [texts_es.PARTNER.text(texts_es.BACK)]


async def test_a_deactivated_company_answers_k006_on_the_next_tap(db_pool: Pool) -> None:
    """R-PD12: a person whose company is deactivated is answered K-006 on the next tap."""
    company_id = await _person_with_company(db_pool, "Empresa Pantalla Inactiva S.A.C.")
    door = _door(_module())
    await _send(db_pool, door, _msg(f"/{ids.COMMAND}"))
    async with db_pool.connection() as conn:
        await store.deactivate_company(conn, company_id)
        await conn.commit()

    replies = await _send(db_pool, door, _msg(button_id=f"{ids.PREFIX}operations_0"))

    [refused] = replies
    assert refused.rule_id == "K-006"
    assert "Aún no tienes áreas" in refused.text


async def test_the_owner_and_a_config_admin_never_get_the_partner_command(db_pool: Pool) -> None:
    """R-PD1: the owner and a config admin never get the partner command in their menu."""
    module = _module()
    registry = Registry.build([module], frozenset())
    granted = frozenset({ids.AREA})

    for role in ("owner", "admin"):
        areas = areas_for(role, granted)
        assert ids.AREA not in areas
        assert module_entries(registry, areas) == []
    assert module_entries(registry, areas_for("sender", granted)) == [
        (ids.COMMAND, texts_es.PARTNER.text(texts_es.MENU))
    ]


async def test_build_without_catalog_raises_module_off(db_pool: Pool) -> None:
    """R-PD13: the partner module does not start while catalog is off."""
    erp = ErpConfig(enabled=("partner",))

    with pytest.raises(ModuleOff, match="catalog is not enabled") as caught:
        partner_module.build(erp, Roles("owner", frozenset()), None)

    assert caught.value.problem == ModuleProblem("needs", ("catalog",))
