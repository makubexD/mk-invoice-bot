"""Integration tests for a hand edit of a guarded quotation after approval (R-PD10)."""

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

from integration.catalog_chat import OWNER, CatalogChat, Replies
from integration.catalog_db import clear_catalog
from integration.expenses_fakes import FakeFolders, FakeSheet
from integration.mail_rig import FakeMail, clear_mail_tables
from integration.sales_chat import OPERATIONS, sales_chat, sales_deps
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel import numbers
from invoicebot.kernel import store as kernel_store
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.partner import ids, store, texts_es
from invoicebot.modules.partner import module as partner_module
from invoicebot.modules.sales import api as sales_api
from invoicebot.modules.sales import approval, proforma
from invoicebot.modules.sales.approval import Rate
from invoicebot.sunat.fake import FakeSunat

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2027, 1, 14, 12, 0, tzinfo=UTC)
TODAY = date(2027, 1, 14)
SERIES = numbers.Series("COT", "America/Lima", ())
COMPANY = "Empresa Edición Inventada S.A.C."
CUSTOMER_NAME = "Cliente Edición SL"
CUSTOMER_EMAIL = "compras@example.com"
OPERATIONS_FOLDER = "example-operations-folder-id"
EXCHANGE_RATE = Decimal("3.75")
MANTEL = sales_api.Line("Mantel ejemplo", Decimal("3"), cost_pen=Decimal("3100"))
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
    """One approved partner quotation and the version that was approved."""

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


def _open_chat(pool: Pool, path: Path, sender: str, fakes: _Fakes) -> CatalogChat:
    """A chat with admin, catalog, sales and partner enabled."""
    path.mkdir(parents=True, exist_ok=True)
    chat = sales_chat(pool, path, "telegram", sender=sender, deps=_deps(fakes))
    chat.add_module("partner", partner_module.build)
    return chat


async def _press(chat: CatalogChat, button_id: str) -> Replies:
    chat.at(NOW)
    return await chat.press(button_id)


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


async def _seed(pool: Pool) -> tuple[int, int]:
    """Create the company and a customer with an address."""
    async with pool.connection() as conn:
        company_id = await store.create_company(conn, COMPANY)
        cur = await conn.execute(
            "INSERT INTO catalog_parties (kind, short_name, currency, country, emails)"
            " VALUES ('customer', %s, 'USD', 'España', %s) RETURNING id",
            (CUSTOMER_NAME, [CUSTOMER_EMAIL]),
        )
        row = await cur.fetchone()
        assert row is not None
        await conn.commit()
    return company_id, int(row[0])


async def _approved(pool: Pool, chat: CatalogChat, company_id: int, customer_id: int) -> _Quote:
    """Grant ``ana`` colaborador, make a 15 % USD quotation, submit and approve it."""
    ana = await chat.ready()
    async with pool.connection() as conn:
        await conn.execute("DELETE FROM k_grants WHERE profile_id = %s", (ana,))
        await kernel_store.grant(conn, ana, ids.AREA, OWNER, NOW)
        await store.set_person_company(conn, ana, company_id)
        operation_id, _ = await store.create_operation(conn, company_id, customer_id)
        quote = await sales_api.start_quote(
            conn, ana, NOW, SERIES, customer_id=customer_id, operation_id=operation_id, lines=[MANTEL]
        )
        version = await sales_api.current_version(conn, quote.id)
        assert version is not None
        await sales_api.set_markup(conn, version.id, "on_total", Decimal("15"), [])
        assert await sales_api.move(conn, version.id, "draft", "pending_approval")
        lines = await sales_api.quote_lines(conn, quote.id)
        assert len(lines) == 1
        assert await sales_api.approve(
            conn,
            version.id,
            by=OWNER,
            rate=Rate(EXCHANGE_RATE, TODAY, "sunat"),
            prices=[(lines[0].id, Decimal("950.67"))],
            total=Decimal("2852.01"),
        )
        await conn.commit()
    return _Quote(quote.id, quote.number, version.id)


async def _write_file(pool: Pool, owner: CatalogChat, quote_id: int) -> str:
    """Have sales write the approved version's file and return its id."""
    shown = await _press(owner, f"ven_card_{quote_id}")
    assert shown[-1].rule_id == "VE-032"
    rows = await _sql(
        pool,
        "SELECT file_id, file_digest FROM sales_versions WHERE quote_id = %s AND version = 1",
        (quote_id,),
    )
    assert len(rows) == 1
    file_id, digest = rows[0]
    assert file_id is not None
    assert digest is not None
    return str(file_id)


def _edit_file(sheet: FakeSheet, file_id: str) -> None:
    """Edit the sheet by hand: five manteles and other terms."""
    rows = sheet.named[(file_id, proforma.LINES)]
    rows[0][0] = Decimal("5")
    rows[0][4] = rows[0][3] * Decimal("5")
    sheet.named[(file_id, proforma.TERMS)] = [["Escrito a mano"]]


async def _setup(pool: Pool, path: Path) -> tuple[_Fakes, CatalogChat, _Quote]:
    company_id, customer_id = await _seed(pool)
    fakes = _Fakes(FakeMail(), FakeFolders(OPERATIONS), FakeSheet(), FakeSunat({}, {}))
    fakes.folders.add_top_folder(OPERATIONS_FOLDER)
    owner = _open_chat(pool, path / "owner", OWNER, fakes)
    ana_chat = _open_chat(pool, path / "ana", "ana", fakes)
    quote = await _approved(pool, ana_chat, company_id, customer_id)
    return fakes, owner, quote


async def test_hand_edit_after_approval_drops_the_approval(db_pool: Pool, tmp_path: Path) -> None:
    """R-PD10: a hand edit after approval makes a pending version, notifies the owner and sends nothing."""
    assert approval.OWNER_PREFIX == ids.OWNER_PREFIX
    fakes, owner, quote = await _setup(db_pool, tmp_path)
    file_id = await _write_file(db_pool, owner, quote.id)
    old_terms = (await _sql(db_pool, "SELECT terms FROM sales_versions WHERE id = %s", (quote.version_id,)))[
        0
    ][0]
    _edit_file(fakes.sheet, file_id)

    replies = await _press(owner, f"ven_send_{quote.id}")

    ve040 = next(reply for reply in replies if reply.rule_id == "VE-040")
    assert "Enviar así" not in [button.title for button in ve040.buttons]
    assert fakes.mail.sent == []
    versions = await _sql(
        db_pool,
        "SELECT id, version, state, rate, rate_date, rate_source, approved_by, approved_at, total,"
        " terms, send_started_at, file_id, file_digest"
        " FROM sales_versions WHERE quote_id = %s ORDER BY version",
        (quote.id,),
    )
    assert len(versions) == 2
    old, new = versions
    assert old[1] == 1
    assert old[2] == "approved"
    assert old[3] == EXCHANGE_RATE
    assert old[6] == OWNER
    assert old[8] == Decimal("2852.01")
    assert old[9] == old_terms
    assert old[10] is None
    assert old[11] == file_id
    assert new[1] == 2
    assert new[2] == "pending_approval"
    assert new[3] is None
    assert new[4] is None
    assert new[5] is None
    assert new[6] is None
    assert new[7] is None
    assert new[8] == Decimal("4753.35")
    assert new[9] == "Escrito a mano"
    assert new[10] is None
    assert new[11] is None
    assert new[12] is None
    old_lines = await _sql(
        db_pool,
        "SELECT quantity, text, cost_pen, price FROM sales_lines WHERE version_id = %s ORDER BY position",
        (old[0],),
    )
    assert old_lines == [(Decimal("3"), "Mantel ejemplo", Decimal("3100"), Decimal("950.67"))]
    new_lines = await _sql(
        db_pool,
        "SELECT quantity, text, cost_pen, price FROM sales_lines WHERE version_id = %s ORDER BY position",
        (new[0],),
    )
    assert new_lines == [(Decimal("5"), "Mantel ejemplo", Decimal("3100"), Decimal("950.67"))]
    assert await _sql(
        db_pool, "SELECT state, current_version FROM sales_quotes WHERE id = %s", (quote.id,)
    ) == [("draft", 2)]

    [note] = await _outbox(db_pool, OWNER, texts_es.ASK_APPROVAL)
    assert "Ana" in note.text
    assert COMPANY in note.text
    assert quote.number in note.text
    assert "S/ 15,500.00" in note.text
    assert "15 % sobre el total" in note.text
    assert "USD 4,753.35" in note.text
    assert [button.title for button in note.buttons] == [
        texts_es.PARTNER.text(texts_es.DETAIL_BUTTON),
        texts_es.PARTNER.text(texts_es.APPROVE_BUTTON),
        texts_es.PARTNER.text(texts_es.RETURN_BUTTON),
        texts_es.PARTNER.text(texts_es.REJECT_BUTTON),
    ]
    assert all(button.id.startswith(ids.OWNER_PREFIX) for button in note.buttons)
    assert all(button.id.endswith(f"_{new[0]}") for button in note.buttons)


async def test_unguarded_hand_edit_still_offers_enviar_asi(db_pool: Pool, tmp_path: Path) -> None:
    """R-PD10: an unguarded quotation keeps VE-040 with "Enviar así" and drops no approval."""
    fakes, owner, quote = await _setup(db_pool, tmp_path)
    file_id = await _write_file(db_pool, owner, quote.id)
    await _sql(db_pool, "UPDATE sales_quotes SET operation_id = NULL WHERE id = %s", (quote.id,))
    _edit_file(fakes.sheet, file_id)

    replies = await _press(owner, f"ven_send_{quote.id}")

    assert [reply.rule_id for reply in replies] == ["VE-040"]
    assert "Enviar así" in [button.title for button in replies[0].buttons]
    assert await _outbox(db_pool, OWNER, texts_es.ASK_APPROVAL) == []
    assert await _sql(db_pool, "SELECT count(*) FROM sales_versions WHERE quote_id = %s", (quote.id,)) == [
        (1,)
    ]


async def test_sales_mirrors_of_the_partner_notice_match_the_partner_ids() -> None:
    """R-PD10: sales cannot import partner, so its copy of the owner prefix and PD ids must not drift."""
    assert approval.OWNER_PREFIX == ids.OWNER_PREFIX
    assert approval.APPROVAL_TEXT == texts_es.ASK_APPROVAL
    assert approval._OWNER_BUTTONS == (
        ("detail", texts_es.DETAIL_BUTTON),
        ("approve", texts_es.APPROVE_BUTTON),
        ("return", texts_es.RETURN_BUTTON),
        ("reject", texts_es.REJECT_BUTTON),
    )
