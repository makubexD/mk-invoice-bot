"""Integration tests for the partner quotation builder: start choice, operations and blank lines.

R-PD2, R-PD5.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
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
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.context import DEFAULT_CHANNEL, KernelServices
from invoicebot.kernel.front_door import FrontDoor
from invoicebot.kernel.menu import MenuSlot
from invoicebot.kernel.people import DbSenders
from invoicebot.kernel.registry import Module, Registry
from invoicebot.kernel.texts import LiveTexts
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.partner import ids, store, texts_es
from invoicebot.modules.partner import module as partner_module

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2027, 1, 14, 12, 0, tzinfo=UTC)
PERSON = "p-partner-build"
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
        external_id=f"partner-build-{next(_external_ids)}",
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


async def _counts(pool: Pool) -> tuple[int, int]:
    """The number of quotations and of numbers taken."""
    async with pool.connection() as conn:
        quotes = await (await conn.execute("SELECT count(*) FROM sales_quotes")).fetchone()
        numbers = await (await conn.execute("SELECT count(*) FROM k_numbers")).fetchone()
        assert quotes is not None
        assert numbers is not None
        return int(quotes[0]), int(numbers[0])


async def _focus(pool: Pool) -> tuple[str, dict[str, Any]] | None:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT step, state FROM k_focus WHERE profile_id = %s", (PERSON,))
        row = await cur.fetchone()
        return None if row is None else (str(row[0]), dict(row[1]))


def _button_id(reply: OutboundMessage, title: str) -> str:
    found = [b.id for b in reply.buttons if b.title == title]
    assert found, f"no button {title!r} in {[b.title for b in reply.buttons]}"
    return found[0]


async def _start_blank(pool: Pool, door: FrontDoor, operation_id: int) -> OutboundMessage:
    """Open PD-020 for one operation and press En blanco; return the PD-023 reply."""
    replies = await _send(pool, door, _msg(button_id=f"{ids.PREFIX}new_0"))
    [start] = replies
    blank_id = _button_id(start, texts_es.PARTNER.text(texts_es.BLANK_BUTTON))
    replies = await _send(pool, door, _msg(button_id=blank_id))
    [asked] = replies
    return asked


async def test_menu_offers_new_quote_and_one_operation_goes_straight_to_pd020(db_pool: Pool) -> None:
    """R-PD2, R-PD5: PD-010 offers Nueva cotización; one operation skips the picker and shows PD-020."""
    company_id = await _person_with_company(db_pool, "Empresa Arranque Inventada S.A.C.")
    operation_id, _ = await _operation(db_pool, company_id, 9101)
    door = _door(_module())

    menu_replies = await _send(db_pool, door, _msg(f"/{ids.COMMAND}"))
    [menu] = menu_replies
    assert menu.rule_id == texts_es.HELLO
    assert [b.title for b in menu.buttons] == [
        texts_es.PARTNER.text(texts_es.NEW_QUOTE_BUTTON),
        texts_es.PARTNER.text(texts_es.MINE_BUTTON),
        texts_es.PARTNER.text(texts_es.OPERATIONS_BUTTON),
        texts_es.PARTNER.text(texts_es.CATALOG_BUTTON),
    ]

    start_replies = await _send(
        db_pool, door, _msg(button_id=_button_id(menu, texts_es.PARTNER.text(texts_es.NEW_QUOTE_BUTTON)))
    )
    [start] = start_replies
    assert start.rule_id == texts_es.HOW_TO_START
    assert [b.title for b in start.buttons] == [
        texts_es.PARTNER.text(texts_es.COPY_BUTTON),
        texts_es.PARTNER.text(texts_es.BLANK_BUTTON),
        texts_es.PARTNER.text(texts_es.SUPPLIER_BUTTON),
    ]
    assert all(b.id.endswith(f"_{operation_id}") for b in start.buttons)
    assert await _counts(db_pool) == (0, 0)
    assert await _focus(db_pool) is None


async def test_several_operations_are_listed_five_to_a_page_with_volver(db_pool: Pool) -> None:
    """R-PD2: with several operations PD-029 lists five at a time, with Más and Volver."""
    company_id = await _person_with_company(db_pool, "Empresa Varias Inventada S.A.C.")
    async with db_pool.connection() as conn:
        other_company = await store.create_company(conn, "Empresa Ajena Lista Inventada S.A.C.")
        await conn.commit()
    operations = [await _operation(db_pool, company_id, 9200 + index) for index in range(6)]
    _, foreign_number = await _operation(db_pool, other_company, 9299)
    door = _door(_module())

    first_replies = await _send(db_pool, door, _msg(button_id=f"{ids.PREFIX}new_0"))
    [first] = first_replies
    assert first.rule_id == texts_es.PICK_OPERATION
    assert foreign_number not in first.text
    assert len(first.buttons) == 7  # five operations, Más and Volver
    titles = [b.title for b in first.buttons]
    assert titles[-2:] == [texts_es.PARTNER.text(texts_es.MORE), texts_es.PARTNER.text(texts_es.BACK)]
    shown = [number for _, number in reversed(operations)][:5]
    oldest = operations[0][1]
    for number in shown:
        assert number in first.text
        assert number in titles
    assert oldest not in first.text

    more_replies = await _send(
        db_pool, door, _msg(button_id=_button_id(first, texts_es.PARTNER.text(texts_es.MORE)))
    )
    [second] = more_replies
    assert second.rule_id == texts_es.PICK_OPERATION
    assert oldest in second.text
    assert [b.title for b in second.buttons] == [oldest, texts_es.PARTNER.text(texts_es.BACK)]

    picked_id = _button_id(second, oldest)
    picked_replies = await _send(db_pool, door, _msg(button_id=picked_id))
    [picked] = picked_replies
    assert picked.rule_id == texts_es.HOW_TO_START
    assert picked.buttons[1].id == f"{ids.PREFIX}blank_{operations[0][0]}"


async def test_a_bad_blank_line_answers_pd025_and_creates_nothing(db_pool: Pool) -> None:
    """R-PD5: a line that does not have the three well-formed fields answers PD-025 and stays out."""
    company_id = await _person_with_company(db_pool, "Empresa Blanca Mala Inventada S.A.C.")
    operation_id, _ = await _operation(db_pool, company_id, 9301)
    door = _door(_module())
    await _start_blank(db_pool, door, operation_id)

    bad_lines = [
        "sin separadores",
        "Mantel ejemplo; 0; 3100",
        "Mantel ejemplo; 3; -1",
        "Mantel ejemplo; 3; 3100.123",
        "Mantel ejemplo; 3.12345; 3100",
        "Mantel ejemplo; 3; 3100; extra",
        f"{'x' * 121}; 3; 3100",
    ]
    for bad in bad_lines:
        replies = await _send(db_pool, door, _msg(bad))
        [answer] = replies
        assert answer.rule_id == texts_es.BAD_LINE
        assert await _counts(db_pool) == (0, 0)
        assert (await _focus(db_pool)) is not None


async def test_blank_lines_create_one_quote_then_append_and_listo_closes_the_focus(db_pool: Pool) -> None:
    """R-PD2, R-PD5: the first valid line creates the USD draft and later lines append to it."""
    company_id = await _person_with_company(db_pool, "Empresa Blanca Inventada S.A.C.")
    operation_id, _ = await _operation(db_pool, company_id, 9401)
    door = _door(_module())
    asked = await _start_blank(db_pool, door, operation_id)
    assert asked.rule_id == texts_es.ASK_LINE
    assert [b.title for b in asked.buttons] == [texts_es.PARTNER.text(texts_es.DONE_BUTTON)]

    first_replies = await _send(db_pool, door, _msg("Mantel ejemplo; 3; 3100"))
    [first] = first_replies
    assert first.rule_id == texts_es.LINE_ADDED
    assert "1" in first.text
    assert "Mantel ejemplo" in first.text
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT id, operation_id, customer_id, currency, state, created_by, number FROM sales_quotes"
        )
        rows = await cur.fetchall()
        assert len(rows) == 1
        quote_id, stored_operation, customer_id, currency, state, created_by, number = rows[0]
        assert (stored_operation, customer_id, currency, state, created_by) == (
            operation_id,
            9401,
            "USD",
            "draft",
            PERSON,
        )
        assert number == "COT-2027-001"
        cur = await conn.execute(
            "SELECT version, state, total FROM sales_versions WHERE quote_id = %s", (quote_id,)
        )
        assert await cur.fetchone() == (1, "draft", Decimal("0.00"))

    second_replies = await _send(db_pool, door, _msg("Servilleta ejemplo; 2,5; 10,50"))
    [second] = second_replies
    assert second.rule_id == texts_es.LINE_ADDED
    assert "2" in second.text
    third_replies = await _send(db_pool, door, _msg("Copa ejemplo; 1.25; 0.00"))
    [third] = third_replies
    assert third.rule_id == texts_es.LINE_ADDED
    assert "3" in third.text

    assert await _counts(db_pool) == (1, 1)
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            """
            SELECT l.position, l.text, l.quantity, l.cost_pen, l.price, l.cost_old
            FROM sales_lines l
            JOIN sales_versions v ON v.id = l.version_id
            JOIN sales_quotes q ON q.id = v.quote_id AND v.version = q.current_version
            WHERE q.id = %s
            ORDER BY l.position
            """,
            (quote_id,),
        )
        lines = await cur.fetchall()
    assert lines == [
        (1, "Mantel ejemplo", Decimal("3"), Decimal("3100"), None, False),
        (2, "Servilleta ejemplo", Decimal("2.5"), Decimal("10.5"), None, False),
        (3, "Copa ejemplo", Decimal("1.25"), Decimal("0"), None, False),
    ]

    done_id = _button_id(third, texts_es.PARTNER.text(texts_es.DONE_BUTTON))
    done_replies = await _send(db_pool, door, _msg(button_id=done_id))
    [ask] = done_replies
    assert ask.rule_id == texts_es.ASK_METHOD
    assert "COT-2027-001" in ask.text
    assert [b.title for b in ask.buttons] == [
        texts_es.PARTNER.text(texts_es.PER_LINE_BUTTON),
        texts_es.PARTNER.text(texts_es.ON_TOTAL_BUTTON),
    ]
    assert all(b.id.endswith(f"_{quote_id}") for b in ask.buttons)
    assert await _focus(db_pool) is None
    assert await _counts(db_pool) == (1, 1)


async def test_listo_without_lines_answers_pd028_and_closes_the_focus(db_pool: Pool) -> None:
    """R-PD5: Listo with no lines yet answers PD-028 and creates nothing."""
    company_id = await _person_with_company(db_pool, "Empresa Listo Vacio Inventada S.A.C.")
    operation_id, _ = await _operation(db_pool, company_id, 9501)
    door = _door(_module())
    asked = await _start_blank(db_pool, door, operation_id)

    done_replies = await _send(
        db_pool, door, _msg(button_id=_button_id(asked, texts_es.PARTNER.text(texts_es.DONE_BUTTON)))
    )
    [done] = done_replies
    assert done.rule_id == texts_es.NOTHING_TO_SUBMIT
    assert await _focus(db_pool) is None
    assert await _counts(db_pool) == (0, 0)


async def test_copy_and_supplier_stubs_reply_pd027_and_create_nothing(db_pool: Pool) -> None:
    """R-PD5: the copy and supplier buttons exist now and answer PD-027 until steps 9 and 10."""
    company_id = await _person_with_company(db_pool, "Empresa Copia Inventada S.A.C.")
    _operation_id, _ = await _operation(db_pool, company_id, 9601)
    door = _door(_module())
    replies = await _send(db_pool, door, _msg(button_id=f"{ids.PREFIX}new_0"))
    [start] = replies

    for title in (texts_es.COPY_BUTTON, texts_es.SUPPLIER_BUTTON):
        answers = await _send(db_pool, door, _msg(button_id=_button_id(start, texts_es.PARTNER.text(title))))
        [answer] = answers
        assert answer.rule_id == texts_es.NOTHING_TO_COPY
    assert await _counts(db_pool) == (0, 0)
    assert await _focus(db_pool) is None


async def test_a_foreign_or_stale_operation_answers_pd070_and_creates_nothing(db_pool: Pool) -> None:
    """R-PD2: every builder button checks the operation belongs to the company; else PD-070."""
    await _person_with_company(db_pool, "Empresa Propia Alcance Inventada S.A.C.")
    async with db_pool.connection() as conn:
        foreign_company = await store.create_company(conn, "Empresa Ajena Alcance Inventada S.A.C.")
        await conn.commit()
    foreign_id, _ = await _operation(db_pool, foreign_company, 9701)
    door = _door(_module())

    for name in ("blank", "copy", "supplier", "pick", "done"):
        replies = await _send(db_pool, door, _msg(button_id=f"{ids.PREFIX}{name}_{foreign_id}"))
        [refused] = replies
        assert refused.rule_id == texts_es.OWNER_ONLY
        replies = await _send(db_pool, door, _msg(button_id=f"{ids.PREFIX}{name}_999999"))
        [stale] = replies
        assert stale.rule_id == texts_es.OWNER_ONLY
    assert await _counts(db_pool) == (0, 0)
    assert await _focus(db_pool) is None


async def test_the_typed_step_rechecks_the_operation_belongs_to_the_company(db_pool: Pool) -> None:
    """R-PD2: a line typed after the operation is gone answers PD-070 and creates nothing."""
    company_id = await _person_with_company(db_pool, "Empresa Paso Borrado Inventada S.A.C.")
    operation_id, _ = await _operation(db_pool, company_id, 9801)
    door = _door(_module())
    await _start_blank(db_pool, door, operation_id)
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM partner_operations WHERE id = %s", (operation_id,))
        await conn.commit()

    replies = await _send(db_pool, door, _msg("Mantel ejemplo; 3; 3100"))
    [refused] = replies
    assert refused.rule_id == texts_es.OWNER_ONLY
    assert await _counts(db_pool) == (0, 0)
    assert await _focus(db_pool) is None


async def test_a_deactivated_company_answers_k006_on_the_builder_press(db_pool: Pool) -> None:
    """R-PD12: a press after the company is deactivated answers K-006 and creates nothing."""
    company_id = await _person_with_company(db_pool, "Empresa Apagada Builder Inventada S.A.C.")
    operation_id, _ = await _operation(db_pool, company_id, 9901)
    door = _door(_module())
    async with db_pool.connection() as conn:
        await store.deactivate_company(conn, company_id)
        await conn.commit()

    replies = await _send(db_pool, door, _msg(button_id=f"{ids.PREFIX}blank_{operation_id}"))
    [refused] = replies
    assert refused.rule_id == "K-006"
    assert await _counts(db_pool) == (0, 0)
    assert await _focus(db_pool) is None
