"""Integration test for the partner quotation flow end to end.

R-PD7, R-PD13, R-PD4.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import OWNER, CatalogChat, Replies, Sent
from integration.catalog_db import clear_catalog
from integration.expenses_fakes import FakeFolders, FakeSheet
from integration.mail_rig import FakeMail, clear_mail_tables
from integration.sales_chat import OPERATIONS, sales_chat, sales_deps
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel import readers
from invoicebot.kernel import store as kernel_store
from invoicebot.kernel.access import Roles
from invoicebot.kernel.amounts import money
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.admin.handler import (
    PARTNER_COMPANIES_BUTTON,
    PERMISSIONS_BUTTON,
    VIEW_BUTTON,
)
from invoicebot.modules.partner import ids, store, texts_es
from invoicebot.modules.partner import module as partner_module
from invoicebot.modules.sales import api as sales_api
from invoicebot.sunat.fake import FakeSunat

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2027, 1, 14, 12, 0, tzinfo=UTC)
TODAY = date(2027, 1, 14)
COMPANY = "Empresa Flujo Inventada S.A.C."
CUSTOMER_NAME = "Cliente Flujo SL"
CUSTOMER_EMAIL = "compras@example.com"
OPERATIONS_FOLDER = "example-operations-folder-id"
_TABLES = (
    "outbox",
    "k_grants",
    "k_audit",
    "k_focus",
    "k_people",
    "messages",
    "k_numbers",
    "partner_operations",
    "partner_emails",
    "partner_companies",
)
Pool = AsyncConnectionPool[AsyncConnection[Any]]


@dataclass(frozen=True)
class _Fakes:
    """The fake SUNAT, mail, Drive and Sheets the chats share."""

    mail: FakeMail
    folders: FakeFolders
    sheet: FakeSheet
    sunat: FakeSunat


@dataclass(frozen=True)
class _Quote:
    """One submitted partner quotation and its current version."""

    id: int
    number: str
    version_id: int


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Pool) -> AsyncIterator[None]:
    """Start each test with no quotation, partner data, grant, focus, outbox or catalog row."""

    async def wipe() -> None:
        await clear_mail_tables(db_pool)
        async with db_pool.connection() as conn:
            await conn.execute("TRUNCATE sales_quotes CASCADE")
            for table in _TABLES:
                await conn.execute(f"DELETE FROM {table}")  # noqa: S608  fixed table names above
            await conn.execute("DELETE FROM channel_windows")
            await conn.execute("DELETE FROM k_settings")
            await conn.execute("DELETE FROM k_texts")
            await clear_catalog(conn)
            await conn.commit()

    await wipe()
    yield
    await wipe()


def _deps(fakes: _Fakes) -> ModuleDeps:
    return replace(sales_deps(fakes.folders, fakes.sheet, fakes.mail), sunat=fakes.sunat)


def _open_chat(
    pool: Pool, path: Path, sender: str, fakes: _Fakes, *, with_partner: bool = True
) -> CatalogChat:
    """A chat with admin, catalog and sales; the partner module too unless it is disabled."""
    path.mkdir(parents=True, exist_ok=True)
    chat = sales_chat(pool, path, "telegram", sender=sender, deps=_deps(fakes))
    if with_partner:
        chat.add_module("partner", partner_module.build)
    return chat


async def _press(chat: CatalogChat, button_id: str) -> Replies:
    chat.at(NOW)
    return await chat.press(button_id)


async def _type(chat: CatalogChat, text: str) -> Replies:
    chat.at(NOW)
    return await chat.send(text)


def _reply(replies: Replies, rule_id: str) -> Sent:
    found = [reply for reply in replies if reply.rule_id == rule_id]
    assert len(found) == 1, [reply.rule_id for reply in replies]
    return found[0]


async def _sql(pool: Pool, statement: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    async with pool.connection() as conn:
        cur = await conn.execute(statement, params)
        return [] if cur.description is None else await cur.fetchall()


async def _outbox(pool: Pool, profile_id: str, rule_id: str) -> list[OutboundMessage]:
    """The queued messages for ``profile_id`` with ``rule_id``."""
    async with pool.connection() as conn:
        cur = await conn.execute('SELECT payload_json FROM outbox WHERE "to" = %s ORDER BY id', (profile_id,))
        rows = await cur.fetchall()
    found = [OutboundMessage.model_validate(row[0]) for row in rows]
    return [message for message in found if message.rule_id == rule_id]


async def _seed_company_and_customer(pool: Pool) -> tuple[int, int]:
    async with pool.connection() as conn:
        company_id = await store.create_company(conn, COMPANY)
        cur = await conn.execute(
            "INSERT INTO catalog_parties (kind, short_name, currency, country, emails)"
            " VALUES ('customer', %s, 'PEN', 'España', %s) RETURNING id",
            (CUSTOMER_NAME, [CUSTOMER_EMAIL]),
        )
        row = await cur.fetchone()
        assert row is not None
        await conn.commit()
    return company_id, int(row[0])


async def _assign_operation(pool: Pool, owner: CatalogChat, company_id: int, customer_id: int) -> int:
    """The owner creates an operation for the company through the admin-hosted owner screens."""
    menu = await _type(owner, "/admin")
    assert menu[0].rule_id == "AD-001"
    await _press(owner, PERMISSIONS_BUTTON)
    await _press(owner, VIEW_BUTTON)
    listed = await _press(owner, PARTNER_COMPANIES_BUTTON)
    assert listed[0].rule_id == texts_es.COMPANIES
    card = await _press(owner, f"{ids.OWNER_PREFIX}company_{company_id}")
    assert card[0].rule_id == texts_es.COMPANY_CARD
    asked = await _press(owner, f"{ids.OWNER_PREFIX}assign_{company_id}")
    assert asked[0].rule_id == texts_es.ASK_CUSTOMER
    found = await _type(owner, CUSTOMER_NAME)
    assert found[0].rule_id == texts_es.CHOOSE_CUSTOMER
    created = await _press(owner, f"{ids.OWNER_PREFIX}customer_{company_id}_{customer_id}")
    assert created[0].rule_id == texts_es.OPERATION_CREATED
    rows = await _sql(pool, "SELECT id FROM partner_operations WHERE company_id = %s", (company_id,))
    assert len(rows) == 1
    return int(rows[0][0])


async def _versions(pool: Pool, quote_id: int) -> tuple[str, Any, Any, Any, Any, Any]:
    rows = await _sql(
        pool,
        "SELECT state, rate, rate_date, rate_source, approved_by, total"
        " FROM sales_versions WHERE quote_id = %s AND version = 1",
        (quote_id,),
    )
    assert len(rows) == 1
    state, rate, rate_date, rate_source, approved_by, total = rows[0]
    return (
        str(state),
        None if rate is None else Decimal(rate),
        rate_date,
        None if rate_source is None else str(rate_source),
        None if approved_by is None else str(approved_by),
        Decimal(total),
    )


async def _build_and_submit(pool: Pool, chat: CatalogChat, operation_id: int) -> _Quote:
    """Start blank, add two lines, set a 12 % total markup, preview and submit to the owner."""
    new = await _press(chat, f"{ids.PREFIX}new_0")
    assert new[0].rule_id == texts_es.HOW_TO_START
    blank = await _press(chat, f"{ids.PREFIX}blank_{operation_id}")
    assert blank[0].rule_id == texts_es.ASK_LINE
    first = await _type(chat, "Mantel ejemplo; 3; 3100")
    assert _reply(first, texts_es.LINE_ADDED).rule_id == texts_es.LINE_ADDED
    second = await _type(chat, "Servilleta ejemplo; 2; 10.50")
    assert _reply(second, texts_es.LINE_ADDED).rule_id == texts_es.LINE_ADDED
    done = await _press(chat, f"{ids.PREFIX}done_{operation_id}")
    assert done[0].rule_id == texts_es.ASK_METHOD
    rows = await _sql(
        pool,
        "SELECT q.id, q.number, v.id FROM sales_quotes q"
        " JOIN sales_versions v ON v.quote_id = q.id AND v.version = q.current_version"
        " WHERE q.operation_id = %s",
        (operation_id,),
    )
    assert len(rows) == 1
    quote = _Quote(int(rows[0][0]), str(rows[0][1]), int(rows[0][2]))

    await _press(chat, f"{ids.PREFIX}ontotal_{quote.id}")
    preview = await _type(chat, "12")
    shown = _reply(preview, texts_es.PREVIEW)
    assert quote.number in shown.text
    assert "12 % sobre el total" in shown.text
    assert money(Decimal("9321.00"), "PEN") in shown.text
    assert money(Decimal("2783.89"), "USD") in shown.text
    assert "T.C. 3,75" in shown.text
    assert "borrador" in shown.text

    submitted = await _press(chat, f"{ids.PREFIX}submit_{quote.id}")
    assert _reply(submitted, texts_es.SUBMITTED).rule_id == texts_es.SUBMITTED
    assert (await _versions(pool, quote.id))[0] == "pending_approval"
    return quote


async def _refuse_owner_send_with_partner_off(pool: Pool, path: Path, quote: _Quote, fakes: _Fakes) -> None:
    """With the partner module disabled, Enviar before approval still sends nothing (R-PD13)."""
    owner_off = _open_chat(pool, path, OWNER, fakes, with_partner=False)
    refused = await _press(owner_off, f"ven_send_{quote.id}")
    assert [reply.rule_id for reply in refused] == ["VE-027"]
    assert fakes.mail.sent == []
    assert (await _versions(pool, quote.id))[0] == "pending_approval"
    async with pool.connection() as conn:
        assert await sales_api.guarded(conn, quote.id) is True


async def _refuse_collaborator_send(pool: Pool, chat: CatalogChat, quote: _Quote) -> None:
    """A collaborator pressing Enviar gets nothing sent (R-PD4)."""
    refused = await _press(chat, f"ven_send_{quote.id}")
    assert refused[0].rule_id == "K-006"
    assert (await _versions(pool, quote.id))[0] == "pending_approval"


async def _approve_and_check(pool: Pool, owner: CatalogChat, quote: _Quote) -> None:
    """The owner approves; the figures follow R-PD7 and the Reader lets the owner read PD-041/PD-042."""
    approved = await _press(owner, f"{ids.OWNER_PREFIX}approve_{quote.version_id}")
    approved_text = _reply(approved, texts_es.APPROVED_OWNER)
    assert "venta SUNAT" in approved_text.text
    assert "14/01/2027" in approved_text.text
    assert "3,7500" in approved_text.text
    assert money(Decimal("2783.89"), "USD") in approved_text.text

    state, rate, rate_date, rate_source, approved_by, total = await _versions(pool, quote.id)
    assert state == "approved"
    assert rate == Decimal("3.750")
    assert rate_date == TODAY
    assert rate_source == "sunat"
    assert approved_by == OWNER
    assert total == Decimal("2783.89")
    line_rows = await _sql(
        pool,
        "SELECT price FROM sales_lines WHERE version_id = %s ORDER BY position",
        (quote.version_id,),
    )
    assert [Decimal(row[0]) for row in line_rows] == [Decimal("925.87"), Decimal("3.14")]

    [ask] = await _outbox(pool, OWNER, texts_es.ASK_APPROVAL)
    [decision] = await _outbox(pool, OWNER, texts_es.APPROVED_OWNER)
    assert quote.number in ask.text
    assert money(Decimal("2783.89"), "USD") in ask.text
    assert all(button.id.startswith(ids.OWNER_PREFIX) for button in ask.buttons)

    await owner.ready()
    intake = owner._intake
    assert intake is not None
    assert intake.front_door is not None
    roles = Roles(OWNER, frozenset())
    async with pool.connection() as conn:
        owner_reader = await readers.reader(conn, OWNER, roles.of(OWNER), intake.front_door.registry.modules)
    for message in (ask, decision):
        assert message.rule_id is not None
        assert owner_reader.may_read(message.rule_id, [button.id for button in message.buttons]) is True


async def test_partner_flow_approval_send_and_the_gate_with_partner_off(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-PD7: builder, 12 % markup, approval, Reader notices and Enviar; R-PD13 and R-PD4 with partner off."""
    company_id, customer_id = await _seed_company_and_customer(db_pool)
    fakes = _Fakes(FakeMail(), FakeFolders(OPERATIONS), FakeSheet(), FakeSunat({}, {}))
    fakes.folders.add_top_folder(OPERATIONS_FOLDER)
    owner = _open_chat(db_pool, tmp_path / "owner", OWNER, fakes)
    operation_id = await _assign_operation(db_pool, owner, company_id, customer_id)

    ana_chat = _open_chat(db_pool, tmp_path / "ana", "ana", fakes)
    ana = await ana_chat.ready()
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM k_grants WHERE profile_id = %s", (ana,))
        await kernel_store.grant(conn, ana, ids.AREA, "owner", NOW)
        await store.set_person_company(conn, ana, company_id)
        await conn.commit()

    quote = await _build_and_submit(db_pool, ana_chat, operation_id)
    await _refuse_owner_send_with_partner_off(db_pool, tmp_path / "owner-off", quote, fakes)
    assert fakes.mail.sent == []
    await _refuse_collaborator_send(db_pool, ana_chat, quote)
    assert fakes.mail.sent == []

    await _approve_and_check(db_pool, owner, quote)

    sent = await _press(owner, f"ven_send_{quote.id}")
    assert _reply(sent, "VE-038").rule_id == "VE-038"
    assert len(fakes.mail.sent) == 1
    assert fakes.mail.sent[0].to == (CUSTOMER_EMAIL,)
    quotes = await _sql(db_pool, "SELECT state FROM sales_quotes WHERE id = %s", (quote.id,))
    assert quotes[0][0] == "sent"
