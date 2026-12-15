"""What the exports chat tests share: the modules, their seams, and an accepted quotation."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple

import pytest_asyncio

from integration.catalog_chat import OWNER, CatalogChat, Channel
from integration.catalog_db import SEEDED_GROUPS
from integration.sales_chat import FACTORIES as SALES_FACTORIES
from integration.sales_chat import OPERATIONS, SALES_SECTION, sales_deps, with_data_dir
from integration.sales_pay_chat import add_quote
from integration.task_context import task_context
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel import store
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.catalog import parties
from invoicebot.modules.exports import documents, module
from invoicebot.store.db import Pool
from invoicebot.sunat.issue_port import Issuer


class Issuing(NamedTuple):
    """What an exports chat issues with: the SUNAT doorway and the host file's ``modules.exports``."""

    issuer: Issuer | None
    section: dict[str, Any]


FACTORIES = SALES_FACTORIES | {module.NAME: module.build}
_NOW = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)
_LOADS = "Carga de contenedor"


@pytest_asyncio.fixture(loop_scope="session", autouse=True)
async def clean_exports(db_pool: Pool) -> AsyncIterator[None]:
    """Empty the exports tables before and after; no test sees another's operations."""
    await _empty(db_pool)
    yield
    await _empty(db_pool)


async def _empty(pool: Pool) -> None:
    async with pool.connection() as conn:
        await conn.execute(
            "TRUNCATE exports_reminders, exports_asked, exports_representatives, "
            "exports_remembered, exports_files, exports_units, exports_operations CASCADE"
        )
        await conn.execute("DELETE FROM k_settings WHERE key LIKE 'exports.%'")


def exports_chat(
    pool: Pool,
    tmp_path: Path,
    channel: Channel,
    sender: str = OWNER,
    deps: ModuleDeps | None = None,
    issuing: Issuing | None = None,
) -> CatalogChat:
    """One person chatting with admin, the catalog, sales and exports; ``issuing`` is set at the start."""
    deps = deps or with_data_dir(sales_deps(), tmp_path)
    issuer, exports_section = (issuing.issuer, issuing.section) if issuing else (None, None)
    if issuer is not None:  # else the deps' own issuer stays, as the host wiring built it
        deps = replace(deps, issuer=issuer)
    chat = CatalogChat(pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=sender)
    chat.erp_modules = {"sales": SALES_SECTION} | ({"exports": exports_section} if exports_section else {})
    chat.erp_keys = {"operations_folder_id": OPERATIONS, "mail": {"account": "ejemplo", "send_enabled": True}}
    return chat


async def accepted_quote(pool: Pool, number: str, days_ago: int = 0) -> int:
    """An accepted quotation of one line, accepted ``days_ago`` days ago."""
    quote_id = await add_quote(pool, number, state="accepted")
    async with pool.connection() as conn:
        await conn.execute(
            "UPDATE sales_quotes SET accepted_at = now() - make_interval(days => %s) WHERE id = %s",
            (days_ago, quote_id),
        )
    return quote_id


async def add_person(
    pool: Pool, name: str, *, area: str | None = "contenedor", whatsapp: str | None = None
) -> str:
    """A person added in the bot, given ``area``; add them before the chat's first message."""
    async with pool.connection() as conn:
        now = await store.db_now(conn)
        person = await store.add_db_person(conn, name, telegram_user_id=None, whatsapp=whatsapp, now=now)
        if area is not None:
            await store.grant(conn, person.profile_id, area, OWNER, now)
    return person.profile_id


async def add_supplier(pool: Pool, *contacts: str) -> int:
    """The supplier "Alfa" with its ``contacts``."""
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT id FROM catalog_groups WHERE name = %s", (SEEDED_GROUPS[0],))
        row = await cur.fetchone()
        assert row is not None
        category = await parties.add_category(conn, row[0], "Bebidas", actor="ana", now=_NOW)
        new = parties.NewSupplier(
            "20000000001", "Alfa", None, None, None, None, "unverified", None, [category.id]
        )
        supplier = (await parties.add_supplier(conn, new, actor="ana", now=_NOW)).id
        for name in contacts:
            await parties.add_contact(conn, supplier, parties.NewContact(name=name), actor="ana", now=_NOW)
    return supplier


async def add_branch(pool: Pool, party_id: int, name: str, anexo: str | None = "0002") -> int:
    """A branch of ``party_id`` that loads containers."""
    new = parties.NewBranch(name=name, address="Av. Ejemplo 1", services=(_LOADS,), anexo_code=anexo)
    async with pool.connection() as conn:
        return (await parties.add_branch(conn, party_id, new, actor="ana", now=_NOW)).id


async def run_gate(chat: CatalogChat, pool: Pool, name: str = "gate", *, timezone: str | None = None) -> None:
    """Run one of the module's 5-minute tasks once; the chat must have had its first message.

    ``timezone`` replaces the owner's, for a test that depends on the hour of the day.
    """
    door = chat._intake.front_door  # type: ignore[union-attr]  # a message was delivered
    assert door is not None
    exports = door.registry.by_name(module.NAME)
    assert exports is not None
    [task] = [each for each in exports.periodic if each.key == name]
    context = task_context(pool, exports, datetime.now(UTC))
    if timezone is not None:
        context = replace(context, services=replace(context.services, timezone=timezone))
    await task.run(replace(context, owner=OWNER))  # the chat's owner, not the example config's


async def sent(pool: Pool, text_id: str) -> list[OutboundMessage]:
    """The queued messages of one catalog text, oldest first."""
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT payload_json FROM outbox ORDER BY id")
        queued = [OutboundMessage.model_validate(row[0]) for row in await cur.fetchall()]
    return [message for message in queued if message.rule_id == text_id]


async def approve_bl(pool: Pool, operation_id: int) -> None:
    """The BL approved, as other seals find it (R-E29)."""
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO exports_documents (operation_id, bl_approved_at) VALUES (%s, now())"
            " ON CONFLICT (operation_id) DO UPDATE SET bl_approved_at = now()",
            (operation_id,),
        )


async def bl_approved_at(pool: Pool, operation_id: int) -> datetime | None:
    """When the BL was approved; None once the approval no longer stands."""
    async with pool.connection() as conn:
        noted = await documents.get(conn, operation_id)
    return noted.bl_approved_at
