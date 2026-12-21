"""Integration tests for copying a past quotation in the partner builder (R-PD5).

R-PD2, R-PD5, R-Q26.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from itertools import count
from typing import Any

import pytest
import pytest_asyncio
from code_key import CODE_KEY
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import COMPANY_RUC, SEEDED_GROUPS, catalog_fake_sunat, clear_catalog
from invoicebot.channels.base import InboundMessage, OutboundMessage
from invoicebot.kernel import numbers
from invoicebot.kernel import store as kernel_store
from invoicebot.kernel.access import Roles
from invoicebot.kernel.amounts import money
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.context import DEFAULT_CHANNEL, KernelServices
from invoicebot.kernel.front_door import FrontDoor
from invoicebot.kernel.menu import MenuSlot
from invoicebot.kernel.people import DbSenders
from invoicebot.kernel.registry import Module, Registry
from invoicebot.kernel.texts import LiveTexts
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.catalog import parties, prices, products
from invoicebot.modules.catalog.normalize import load_dictionary, normalize
from invoicebot.modules.partner import ids, store, texts_es
from invoicebot.modules.partner import module as partner_module
from invoicebot.modules.sales import api as sales_api

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2027, 1, 14, 12, 0, tzinfo=UTC)
PERSON = "p-partner-build-copy"
SERIES = numbers.Series("COT", "America/Lima", ())
DICTIONARY = load_dictionary(None)
_external_ids = count(1)
Pool = AsyncConnectionPool[AsyncConnection[Any]]
_TABLES = (
    "sales_lines",
    "sales_versions",
    "sales_quotes",
    "k_numbers",
    "k_audit",
    "partner_operations",
    "partner_companies",
)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Pool) -> AsyncIterator[None]:
    """Start each test with no partner data, quotation, number, focus or catalog product of the person."""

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
            for table in _TABLES:
                await conn.execute(f"DELETE FROM {table}")  # noqa: S608  fixed table names above
            await conn.execute("DELETE FROM partner_emails")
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
        external_id=f"partner-build-copy-{next(_external_ids)}",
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


async def _category(pool: Pool) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT id FROM catalog_groups WHERE name = %s", (SEEDED_GROUPS[0],))
        row = await cur.fetchone()
        assert row is not None
        category = await parties.add_category(conn, int(row[0]), "Bebidas", actor="ana", now=NOW)
        await conn.commit()
    return category.id


async def _supplier(pool: Pool, category_id: int) -> int:
    async with pool.connection() as conn:
        supplier = parties.NewSupplier(
            ruc="20000000001",
            short_name="Proveedor Copia Ejemplo",
            legal_name=None,
            estado=None,
            condicion=None,
            address=None,
            verification="unverified",
            checked_at=None,
            category_ids=[category_id],
        )
        added = await parties.add_supplier(conn, supplier, actor="ana", now=NOW)
        await conn.commit()
    return added.id


async def _product(pool: Pool, category_id: int, name: str) -> int:
    async with pool.connection() as conn:
        added = await products.add_product(
            conn,
            products.NewProduct(
                name=name,
                category_id=category_id,
                purchase_unit="caja",
                export_unit="caja",
                factor=1,
                merge_key=normalize(name, DICTIONARY).key,
                source="typed",
                party_id=None,
            ),
            actor="ana",
            now=NOW,
        )
        await conn.commit()
    return added.id


async def _price(pool: Pool, product_id: int, supplier_id: int, amount: str, day: int) -> None:
    async with pool.connection() as conn:
        await prices.add_price(
            conn,
            prices.NewPrice(
                product_id=product_id,
                party_id=supplier_id,
                amount=Decimal(amount),
                currency="PEN",
                unit="caja",
                priced_on=date(2027, 1, day),
                source="typed",
                source_ref=None,
            ),
            actor="ana",
            now=NOW,
        )
        await conn.commit()


async def _old_quote(
    pool: Pool, operation_id: int, customer_id: int, lines: list[sales_api.Line]
) -> tuple[int, str]:
    """A past quotation of the operation."""
    async with pool.connection() as conn:
        quote = await sales_api.start_quote(
            conn,
            "otro-colaborador",
            NOW,
            SERIES,
            customer_id=customer_id,
            operation_id=operation_id,
            lines=lines,
        )
        await conn.commit()
        return quote.id, quote.number


def _button_id(reply: OutboundMessage, title: str) -> str:
    found = [b.id for b in reply.buttons if b.title == title]
    assert found, f"no button {title!r} in {[b.title for b in reply.buttons]}"
    return found[0]


async def _start_copy(pool: Pool, door: FrontDoor) -> OutboundMessage:
    """Open PD-020 for the person's one operation and press Copiar una anterior."""
    replies = await _send(pool, door, _msg(button_id=f"{ids.PREFIX}new_0"))
    [start] = replies
    assert start.rule_id == texts_es.HOW_TO_START
    copy_id = _button_id(start, texts_es.PARTNER.text(texts_es.COPY_BUTTON))
    replies = await _send(pool, door, _msg(button_id=copy_id))
    [listed] = replies
    return listed


async def _new_quote_id(pool: Pool, old_id: int) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT id FROM sales_quotes WHERE id <> %s", (old_id,))
        rows = await cur.fetchall()
    assert len(rows) == 1
    return int(rows[0][0])


async def _new_lines(pool: Pool, quote_id: int) -> list[tuple[Any, ...]]:
    async with pool.connection() as conn:
        cur = await conn.execute(
            """
            SELECT l.text, l.quantity, l.product_id, l.price, l.cost_pen, l.cost_old, l.markup_pct
            FROM sales_lines l
            JOIN sales_versions v ON v.id = l.version_id
            JOIN sales_quotes q ON q.id = v.quote_id AND v.version = q.current_version
            WHERE q.id = %s
            ORDER BY l.position
            """,
            (quote_id,),
        )
        return list(await cur.fetchall())


async def _quote_count(pool: Pool) -> int:
    async with pool.connection() as conn:
        row = await (await conn.execute("SELECT count(*) FROM sales_quotes")).fetchone()
        assert row is not None
        return int(row[0])


async def test_copy_keeps_text_and_quantity_and_keeps_old_cost_without_source(db_pool: Pool) -> None:
    """R-PD5: copying keeps description and quantity and marks the copied cost when no source is found."""
    company_id = await _person_with_company(db_pool, "Empresa Copia Simple Inventada S.A.C.")
    operation_id, _ = await _operation(db_pool, company_id, 9601)
    category_id = await _category(db_pool)
    unpriced = await _product(db_pool, category_id, "Producto Sin Precio Copia Ejemplo")
    old_id, old_number = await _old_quote(
        db_pool,
        operation_id,
        9601,
        [
            sales_api.Line("Mantel ejemplo", Decimal("3"), cost_pen=Decimal("3100.00")),
            sales_api.Line(
                "Servilleta ejemplo",
                Decimal("2.5"),
                product_id=unpriced,
                cost_pen=Decimal("10.50"),
            ),
        ],
    )
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE sales_versions SET total = %s WHERE quote_id = %s AND version = 1",
            (Decimal("4820.00"), old_id),
        )
        await conn.commit()
    door = _door(_module())

    listed = await _start_copy(db_pool, door)

    assert listed.rule_id == texts_es.PICK_PAST
    assert old_number in listed.text
    assert "Cliente 9601" in listed.text
    assert money(Decimal("4820.00"), "USD") in listed.text
    old_button = _button_id(listed, old_number)
    assert old_button == f"{ids.PREFIX}pastpick_{operation_id}_{old_id}"

    replies = await _send(db_pool, door, _msg(button_id=old_button))

    assert [reply.rule_id for reply in replies] == [texts_es.KEPT_COSTS, texts_es.ASK_METHOD]
    assert "Mantel ejemplo" in replies[0].text
    assert "Servilleta ejemplo" in replies[0].text
    new_id = await _new_quote_id(db_pool, old_id)
    lines = await _new_lines(db_pool, new_id)
    assert lines == [
        ("Mantel ejemplo", Decimal("3"), None, None, Decimal("3100.0000"), True, None),
        ("Servilleta ejemplo", Decimal("2.5"), unpriced, None, Decimal("10.5000"), True, None),
    ]
    async with db_pool.connection() as conn:
        row = await (
            await conn.execute(
                "SELECT operation_id, customer_id, currency, created_by FROM sales_quotes WHERE id = %s",
                (new_id,),
            )
        ).fetchone()
    assert row == (operation_id, 9601, "USD", PERSON)


async def test_copy_takes_a_newer_catalog_cost_for_a_product(db_pool: Pool) -> None:
    """R-PD5, R-Q26: a copied line with a catalog product takes the newest catalog cost, not old."""
    company_id = await _person_with_company(db_pool, "Empresa Copia Costo Nuevo Inventada S.A.C.")
    operation_id, _ = await _operation(db_pool, company_id, 9602)
    category_id = await _category(db_pool)
    supplier_id = await _supplier(db_pool, category_id)
    product_id = await _product(db_pool, category_id, "Mantel Nuevo Copia Ejemplo")
    await _price(db_pool, product_id, supplier_id, "15.00", 2)
    await _price(db_pool, product_id, supplier_id, "25.00", 10)
    old_id, old_number = await _old_quote(
        db_pool,
        operation_id,
        9602,
        [
            sales_api.Line(
                "Mantel nuevo ejemplo",
                Decimal("4"),
                product_id=product_id,
                unit="caja",
                cost_pen=Decimal("99.00"),
            )
        ],
    )
    door = _door(_module())
    listed = await _start_copy(db_pool, door)

    replies = await _send(db_pool, door, _msg(button_id=_button_id(listed, old_number)))

    assert [reply.rule_id for reply in replies] == [texts_es.ASK_METHOD]
    new_id = await _new_quote_id(db_pool, old_id)
    lines = await _new_lines(db_pool, new_id)
    assert len(lines) == 1
    text, quantity, copied_product, price, cost_pen, cost_old, markup_pct = lines[0]
    assert (text, quantity, copied_product, price, cost_old, markup_pct) == (
        "Mantel nuevo ejemplo",
        Decimal("4"),
        product_id,
        None,
        False,
        None,
    )
    assert cost_pen == Decimal("25.0000")


async def test_copy_drops_the_old_markup_and_rate(db_pool: Pool) -> None:
    """R-PD5: copying never copies the old quotation's markup or rate."""
    company_id = await _person_with_company(db_pool, "Empresa Copia Sin Margen Inventada S.A.C.")
    operation_id, _ = await _operation(db_pool, company_id, 9603)
    old_id, old_number = await _old_quote(
        db_pool,
        operation_id,
        9603,
        [sales_api.Line("Copa ejemplo", Decimal("2"), cost_pen=Decimal("5.00"))],
    )
    async with db_pool.connection() as conn:
        row = await (
            await conn.execute("SELECT id FROM sales_versions WHERE quote_id = %s AND version = 1", (old_id,))
        ).fetchone()
        assert row is not None
        version_id = int(row[0])
        await sales_api.set_markup(conn, version_id, "on_total", Decimal("15.0"), [])
        await conn.execute("UPDATE sales_versions SET rate = %s WHERE id = %s", (Decimal("3.75"), version_id))
        await conn.execute(
            "UPDATE sales_lines SET price = %s, markup_pct = %s WHERE version_id = %s",
            (Decimal("20.00"), Decimal("15.0"), version_id),
        )
        await conn.commit()
    door = _door(_module())
    listed = await _start_copy(db_pool, door)

    await _send(db_pool, door, _msg(button_id=_button_id(listed, old_number)))

    new_id = await _new_quote_id(db_pool, old_id)
    async with db_pool.connection() as conn:
        row = await (
            await conn.execute(
                """
                SELECT v.markup_method, v.markup_pct, v.rate, v.rate_source, v.rate_date,
                       v.approved_by, v.state
                FROM sales_versions v
                JOIN sales_quotes q ON q.id = v.quote_id AND v.version = q.current_version
                WHERE q.id = %s
                """,
                (new_id,),
            )
        ).fetchone()
    assert row == (None, None, None, None, None, None, "draft")
    lines = await _new_lines(db_pool, new_id)
    assert [(line[3], line[6]) for line in lines] == [(None, None)]


async def test_another_company_quotation_is_not_listed_and_its_id_answers_pd070(db_pool: Pool) -> None:
    """R-PD2, R-PD5: a foreign quotation is hidden from the list and a stale pick answers PD-070."""
    company_id = await _person_with_company(db_pool, "Empresa Copia Propia Inventada S.A.C.")
    operation_id, _ = await _operation(db_pool, company_id, 9604)
    own_id, own_number = await _old_quote(
        db_pool,
        operation_id,
        9604,
        [sales_api.Line("Propia línea ejemplo", Decimal("1"), cost_pen=Decimal("1"))],
    )
    async with db_pool.connection() as conn:
        foreign_company = await store.create_company(conn, "Empresa Copia Ajena Inventada S.A.C.")
        foreign_operation, _ = await store.create_operation(conn, foreign_company, 9605)
        await conn.commit()
    foreign_id, foreign_number = await _old_quote(
        db_pool,
        foreign_operation,
        9605,
        [sales_api.Line("Ajena línea ejemplo", Decimal("1"), cost_pen=Decimal("1"))],
    )
    door = _door(_module())
    listed = await _start_copy(db_pool, door)

    assert listed.rule_id == texts_es.PICK_PAST
    assert own_number in listed.text
    assert foreign_number not in listed.text
    assert foreign_number not in [b.title for b in listed.buttons]

    replies = await _send(db_pool, door, _msg(button_id=f"{ids.PREFIX}pastpick_{operation_id}_{foreign_id}"))

    [refused] = replies
    assert refused.rule_id == texts_es.OWNER_ONLY
    assert await _quote_count(db_pool) == 2
    assert own_id != foreign_id


async def test_no_past_quotations_answers_pd027(db_pool: Pool) -> None:
    """R-PD5: a company with no past quotation to copy answers PD-027 and creates nothing."""
    company_id = await _person_with_company(db_pool, "Empresa Copia Vacia Inventada S.A.C.")
    await _operation(db_pool, company_id, 9606)
    door = _door(_module())

    listed = await _start_copy(db_pool, door)

    assert listed.rule_id == texts_es.NOTHING_TO_COPY
    assert await _quote_count(db_pool) == 0


async def test_past_quotations_are_listed_five_to_a_page_with_mas_and_volver(db_pool: Pool) -> None:
    """R-PD5: past quotations are newest first, five to a page, with Más and Volver."""
    company_id = await _person_with_company(db_pool, "Empresa Copia Varias Inventada S.A.C.")
    operation_id, _ = await _operation(db_pool, company_id, 9607)
    created = []
    for index in range(6):
        created.append(
            await _old_quote(
                db_pool,
                operation_id,
                9607,
                [sales_api.Line(f"Línea ejemplo {index}", Decimal("1"), cost_pen=Decimal("1"))],
            )
        )
    door = _door(_module())

    listed = await _start_copy(db_pool, door)

    assert listed.rule_id == texts_es.PICK_PAST
    newest_five = [number for _, number in reversed(created)][:5]
    oldest = created[0][1]
    for number in newest_five:
        assert number in listed.text
        assert number in [b.title for b in listed.buttons]
    assert oldest not in listed.text
    assert [b.title for b in listed.buttons][-2:] == [
        texts_es.PARTNER.text(texts_es.MORE),
        texts_es.PARTNER.text(texts_es.BACK),
    ]

    more_id = _button_id(listed, texts_es.PARTNER.text(texts_es.MORE))
    replies = await _send(db_pool, door, _msg(button_id=more_id))

    [second] = replies
    assert second.rule_id == texts_es.PICK_PAST
    assert oldest in second.text
    assert [b.title for b in second.buttons] == [oldest, texts_es.PARTNER.text(texts_es.BACK)]
    assert operation_id
