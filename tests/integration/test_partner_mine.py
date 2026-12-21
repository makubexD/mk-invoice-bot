"""Integration tests for Mis cotizaciones and opening a quotation (R-PD2, R-PD4)."""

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

from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat, clear_catalog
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
from invoicebot.modules.partner import ids, store, texts_es
from invoicebot.modules.partner import module as partner_module
from invoicebot.modules.sales import api as sales_api

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2027, 1, 14, 12, 0, tzinfo=UTC)
TODAY = date(2027, 1, 14)
PERSON = "p-partner-mine"
SERIES = numbers.Series("COT", "America/Lima", ())
MANTEL = sales_api.Line("Mantel ejemplo", Decimal("3"), cost_pen=Decimal("3100"))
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
            await conn.commit()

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
        external_id=f"partner-mine-{next(_external_ids)}",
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


async def _operation(pool: Pool, company_id: int, customer_id: int) -> int:
    async with pool.connection() as conn:
        operation_id, _ = await store.create_operation(conn, company_id, customer_id)
        await conn.commit()
    return operation_id


async def _quote(
    pool: Pool,
    operation_id: int,
    customer_id: int,
    lines: list[sales_api.Line] | None = None,
    *,
    total: Decimal | None = None,
) -> tuple[int, int, str]:
    """Create a draft quotation, optionally with a fixed total; return id, version id and number."""
    async with pool.connection() as conn:
        quote = await sales_api.start_quote(
            conn,
            PERSON,
            NOW,
            SERIES,
            customer_id=customer_id,
            operation_id=operation_id,
            lines=lines if lines is not None else [MANTEL],
        )
        version = await sales_api.current_version(conn, quote.id)
        assert version is not None
        if total is not None:
            await conn.execute("UPDATE sales_versions SET total = %s WHERE id = %s", (total, version.id))
        await conn.commit()
        return quote.id, version.id, quote.number


async def _returned_quote(pool: Pool, operation_id: int, customer_id: int) -> tuple[int, int, str]:
    """A quotation the owner returned to draft with the note "Falta el flete"."""
    quote_id, version_id, number = await _quote(pool, operation_id, customer_id)
    async with pool.connection() as conn:
        await sales_api.set_markup(conn, version_id, "on_total", Decimal("15"), [])
        assert await sales_api.move(conn, version_id, "draft", "pending_approval")
        assert await sales_api.return_to_draft(conn, version_id, "Falta el flete")
        await conn.commit()
    return quote_id, version_id, number


async def test_mine_lists_only_the_companys_quotations_with_state_and_total(
    db_pool: Pool,
) -> None:
    """R-PD2: Mis cotizaciones lists the company's quotations with customer, state and total only."""
    company_id = await _person_with_company(db_pool, "Empresa Mías Inventada S.A.C.")
    async with db_pool.connection() as conn:
        foreign_company = await store.create_company(conn, "Empresa Ajena Mías Inventada S.A.C.")
        await conn.commit()
    operation_id = await _operation(db_pool, company_id, 9701)
    foreign_operation = await _operation(db_pool, foreign_company, 9702)
    draft_id, _draft_version, draft_number = await _quote(
        db_pool, operation_id, 9701, total=Decimal("4820.00")
    )
    pending_id, pending_version, pending_number = await _quote(db_pool, operation_id, 9701)
    async with db_pool.connection() as conn:
        assert await sales_api.move(conn, pending_version, "draft", "pending_approval")
        await conn.commit()
    _foreign_id, _foreign_version, foreign_number = await _quote(db_pool, foreign_operation, 9702)
    door = _door(_module())

    replies = await _send(db_pool, door, _msg(button_id=f"{ids.PREFIX}mine_0"))

    [listed] = replies
    assert listed.rule_id == texts_es.MINE
    assert draft_number in listed.text
    assert pending_number in listed.text
    assert "Cliente 9701" in listed.text
    assert texts_es.PARTNER.text(texts_es.STATE_DRAFT) in listed.text
    assert texts_es.PARTNER.text(texts_es.STATE_PENDING) in listed.text
    assert money(Decimal("4820.00"), "USD") in listed.text
    assert foreign_number not in listed.text
    buttons = [button for button in listed.buttons if button.title in {draft_number, pending_number}]
    assert {button.id for button in buttons} == {
        f"{ids.PREFIX}open_{draft_id}",
        f"{ids.PREFIX}open_{pending_id}",
    }
    assert listed.buttons[-1].title == texts_es.PARTNER.text(texts_es.BACK)


async def test_mine_pages_five_at_a_time_with_volver(db_pool: Pool) -> None:
    """R-PD2: Mis cotizaciones shows five quotations a page with Más and Volver."""
    company_id = await _person_with_company(db_pool, "Empresa Páginas Mías Inventada S.A.C.")
    operation_id = await _operation(db_pool, company_id, 9703)
    numbers_created = []
    for _ in range(6):
        _quote_id, _version_id, number = await _quote(db_pool, operation_id, 9703)
        numbers_created.append(number)
    door = _door(_module())

    [first] = await _send(db_pool, door, _msg(button_id=f"{ids.PREFIX}mine_0"))
    assert first.rule_id == texts_es.MINE
    quote_buttons = [b for b in first.buttons if b.id.startswith(f"{ids.PREFIX}open_")]
    assert len(quote_buttons) == 5
    assert any(b.title == texts_es.PARTNER.text(texts_es.MORE) for b in first.buttons)
    assert first.buttons[-1].title == texts_es.PARTNER.text(texts_es.BACK)
    assert numbers_created[0] not in first.text

    [second] = await _send(db_pool, door, _msg(button_id=f"{ids.PREFIX}mine_5"))
    assert second.rule_id == texts_es.MINE
    second_buttons = [b for b in second.buttons if b.id.startswith(f"{ids.PREFIX}open_")]
    assert len(second_buttons) == 1
    assert numbers_created[0] in second.text
    assert second.buttons[-1].title == texts_es.PARTNER.text(texts_es.BACK)


async def test_mine_without_quotations_answers_pd038_with_volver(db_pool: Pool) -> None:
    """R-PD2: Mis cotizaciones with no quotations answers PD-038 with Volver."""
    await _person_with_company(db_pool, "Empresa Vacía Mías Inventada S.A.C.")
    door = _door(_module())

    [empty] = await _send(db_pool, door, _msg(button_id=f"{ids.PREFIX}mine_0"))

    assert empty.rule_id == texts_es.NO_QUOTES
    assert [button.title for button in empty.buttons] == [texts_es.PARTNER.text(texts_es.BACK)]


async def test_open_a_returned_draft_shows_the_note_and_reaches_markup(db_pool: Pool) -> None:
    """R-PD4: the PD-045 Abrir button opens a returned draft with its note and the markup step."""
    company_id = await _person_with_company(db_pool, "Empresa Devuelta Mía Inventada S.A.C.")
    operation_id = await _operation(db_pool, company_id, 9704)
    quote_id, _version_id, number = await _returned_quote(db_pool, operation_id, 9704)
    door = _door(_module())

    replies = await _send(db_pool, door, _msg(button_id=f"{ids.PREFIX}open_{quote_id}"))

    assert [reply.rule_id for reply in replies] == [texts_es.QUOTE_CARD, texts_es.ASK_METHOD]
    card, markup = replies
    assert number in card.text
    assert "Cliente 9704" in card.text
    assert texts_es.PARTNER.text(texts_es.STATE_DRAFT) in card.text
    assert "Nota: Falta el flete" in card.text
    assert number in markup.text
    assert [button.title for button in markup.buttons] == [
        texts_es.PARTNER.text(texts_es.PER_LINE_BUTTON),
        texts_es.PARTNER.text(texts_es.ON_TOTAL_BUTTON),
    ]


@pytest.mark.parametrize(
    ("target_state", "state_text_id"),
    [
        ("pending_approval", texts_es.STATE_PENDING),
        ("approved", texts_es.STATE_APPROVED),
        ("rejected", texts_es.STATE_REJECTED),
    ],
)
async def test_open_a_locked_quotation_shows_its_state_without_an_edit_button(
    db_pool: Pool, target_state: str, state_text_id: str
) -> None:
    """R-PD4: opening a pending, approved or rejected quotation shows its state and no edit button."""
    company_id = await _person_with_company(db_pool, "Empresa Bloques Míos Inventada S.A.C.")
    operation_id = await _operation(db_pool, company_id, 9705)
    quote_id, version_id, number = await _quote(db_pool, operation_id, 9705)
    async with db_pool.connection() as conn:
        await sales_api.set_markup(conn, version_id, "on_total", Decimal("15"), [])
        assert await sales_api.move(conn, version_id, "draft", "pending_approval")
        if target_state == "approved":
            assert await sales_api.approve(
                conn,
                version_id,
                by="owner",
                rate=sales_api.Rate(Decimal("3.75"), TODAY, "sunat"),
                prices=[],
                total=Decimal("0"),
            )
        elif target_state == "rejected":
            assert await sales_api.reject(conn, version_id, quote_id)
        await conn.commit()
    door = _door(_module())

    replies = await _send(db_pool, door, _msg(button_id=f"{ids.PREFIX}open_{quote_id}"))

    [card] = replies
    assert card.rule_id == texts_es.QUOTE_CARD
    assert number in card.text
    assert texts_es.PARTNER.text(state_text_id) in card.text
    assert all(
        b.id not in {f"{ids.PREFIX}method_{quote_id}", f"{ids.PREFIX}perline_{quote_id}"}
        for b in card.buttons
    )
    assert not any(b.id.startswith(f"{ids.PREFIX}ontotal") for b in card.buttons)
    assert not any(b.id.startswith(f"{ids.PREFIX}submit") for b in card.buttons)


async def test_open_a_foreign_quotation_answers_pd070(db_pool: Pool) -> None:
    """R-PD2: opening another company's quotation answers PD-070 and shows nothing."""
    await _person_with_company(db_pool, "Empresa Propia Abrir Inventada S.A.C.")
    async with db_pool.connection() as conn:
        foreign_company = await store.create_company(conn, "Empresa Ajena Abrir Inventada S.A.C.")
        await conn.commit()
    foreign_operation = await _operation(db_pool, foreign_company, 9706)
    foreign_id, _version_id, foreign_number = await _quote(db_pool, foreign_operation, 9706)
    door = _door(_module())

    [refused] = await _send(db_pool, door, _msg(button_id=f"{ids.PREFIX}open_{foreign_id}"))

    assert refused.rule_id == texts_es.OWNER_ONLY
    assert foreign_number not in refused.text
    assert texts_es.PARTNER.text(texts_es.OWNER_ONLY, action="ver eso") in refused.text
