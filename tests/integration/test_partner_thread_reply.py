"""Integration tests for the owner's draft-in-thread notice after approval (R-PD10)."""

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
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.partner import ids, store, texts_es
from invoicebot.modules.partner import module as partner_module
from invoicebot.modules.sales import api as sales_api
from invoicebot.sunat.fake import FakeSunat
from invoicebot.sunat.port import SunatUnavailable

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2027, 1, 14, 12, 0, tzinfo=UTC)
TODAY = date(2027, 1, 14)
SERIES = numbers.Series("COT", "America/Lima", ())
COMPANY = "Empresa Respuesta Hilo Inventada S.A.C."
CUSTOMER_NAME = "Cliente Hilo SL"
CUSTOMER_EMAIL = "compras@example.com"
OPERATIONS_FOLDER = "example-operations-folder-id"
MANTEL = sales_api.Line("Mantel ejemplo", Decimal("3"), cost_pen=Decimal("3100"))
Pool = AsyncConnectionPool[AsyncConnection[Any]]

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


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Pool) -> AsyncIterator[None]:
    """Start each test with no quotation, partner, number, mail or catalog row."""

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


@dataclass(frozen=True)
class _Fakes:
    """The fake mail, Drive, Sheets and SUNAT the chats share."""

    mail: FakeMail
    folders: FakeFolders
    sheet: FakeSheet
    sunat: FakeSunat


@dataclass(frozen=True)
class _Seed:
    """One partner quotation waiting for approval, with its operation and catalog customer."""

    quote_id: int
    version_id: int
    operation_id: int
    operation_number: str
    customer_id: int


def _fakes(mail: FakeMail | None = None, sunat: FakeSunat | None = None) -> _Fakes:
    folders = FakeFolders(OPERATIONS)
    folders.add_top_folder(OPERATIONS_FOLDER)
    return _Fakes(mail or FakeMail(), folders, FakeSheet(), sunat or FakeSunat({}, {}))


def _deps(fakes: _Fakes) -> ModuleDeps:
    return replace(sales_deps(fakes.folders, fakes.sheet, fakes.mail), sunat=fakes.sunat)


def _open_chat(pool: Pool, path: Path, sender: str, fakes: _Fakes) -> CatalogChat:
    """A chat with admin, catalog, sales and partner enabled."""
    path.mkdir(parents=True, exist_ok=True)
    chat = sales_chat(pool, path, "telegram", sender=sender, deps=_deps(fakes))
    chat.add_module("partner", partner_module.build)
    return chat


def _empty_slot_chat(pool: Pool, path: Path, sender: str, deps: ModuleDeps) -> CatalogChat:
    """A chat with admin, catalog and partner, so sales never fills the draft slot."""
    path.mkdir(parents=True, exist_ok=True)
    factories = {name: AVAILABLE[name] for name in ("admin", "catalog")}
    factories["partner"] = partner_module.build
    return CatalogChat(pool, path, "telegram", factories=factories, deps=deps, sender=sender)


async def _pending(pool: Pool, *, thread: str | None = None) -> _Seed:
    """Seed a pending partner quotation for an operation, optionally with a thread."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO catalog_parties (kind, short_name, currency, country, emails)"
            " VALUES ('customer', %s, 'USD', 'España', %s) RETURNING id",
            (CUSTOMER_NAME, [CUSTOMER_EMAIL]),
        )
        row = await cur.fetchone()
        assert row is not None
        customer_id = int(row[0])
        company_id = await store.create_company(conn, COMPANY)
        operation_id, operation_number = await store.create_operation(conn, company_id, customer_id)
        if thread is not None:
            await store.set_thread(conn, operation_id, thread)
        quote = await sales_api.start_quote(
            conn, OWNER, NOW, SERIES, customer_id=customer_id, operation_id=operation_id, lines=[MANTEL]
        )
        version = await sales_api.current_version(conn, quote.id)
        assert version is not None
        await sales_api.set_markup(conn, version.id, "on_total", Decimal("15"), [])
        assert await sales_api.move(conn, version.id, "draft", "pending_approval")
        await conn.commit()
    return _Seed(quote.id, version.id, operation_id, operation_number, customer_id)


async def _add_request_thread(pool: Pool, seed: _Seed, thread_id: str) -> None:
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO sales_mail_requests"
            " (message_id, thread_id, customer_id, contact, lines, asked_to, quote_id)"
            " VALUES (%s, %s, %s, 'Contacto', '[]', 'o', %s)",
            (f"m-req-{seed.quote_id}", thread_id, seed.customer_id, seed.quote_id),
        )
        await conn.commit()


async def _approve(chat: CatalogChat, version_id: int) -> Replies:
    chat.at(NOW)
    return await chat.press(f"{ids.OWNER_PREFIX}approve_{version_id}")


def _rule(replies: Replies | list[Any], rule_id: str) -> OutboundMessage:
    found = [reply for reply in replies if getattr(reply, "rule_id", None) == rule_id]
    assert len(found) == 1, [getattr(reply, "rule_id", None) for reply in replies]
    return found[0]


async def _outbox(pool: Pool, profile_id: str, rule_id: str) -> list[OutboundMessage]:
    async with pool.connection() as conn:
        cur = await conn.execute('SELECT payload_json FROM outbox WHERE "to" = %s ORDER BY id', (profile_id,))
        rows = await cur.fetchall()
    messages = [OutboundMessage.model_validate(row[0]) for row in rows]
    return [message for message in messages if message.rule_id == rule_id]


def _drafts(mail: FakeMail) -> list[Any]:
    return [entry[0] for entry in mail.drafts.values()]


async def _operation_thread(pool: Pool, operation_id: int) -> str | None:
    async with pool.connection() as conn:
        operation = await store.get_operation(conn, operation_id)
    assert operation is not None
    return operation.thread_id


async def _quote_thread(pool: Pool, quote_id: int) -> str | None:
    async with pool.connection() as conn:
        row = await (
            await conn.execute("SELECT thread_id FROM sales_quotes WHERE id = %s", (quote_id,))
        ).fetchone()
    assert row is not None
    return None if row[0] is None else str(row[0])


async def test_operation_thread_gets_the_draft_and_pd050(db_pool: Pool, tmp_path: Path) -> None:
    """R-PD10: with an operation thread, Aprobar writes the draft there and sends PD-050."""
    fakes = _fakes()
    seed = await _pending(db_pool, thread="t-operacion")
    fakes.mail.add("t-operacion", "INBOX", subject="Solicitud cotización mantelería")
    owner = _open_chat(db_pool, tmp_path / "owner", OWNER, fakes)

    replies = await _approve(owner, seed.version_id)

    notice = _rule(replies, texts_es.THREAD_FOUND)
    drafts = _drafts(fakes.mail)
    assert len(drafts) == 1
    draft = drafts[0]
    assert draft.thread_id == "t-operacion"
    (pdf,) = draft.files
    assert pdf.mime == "application/pdf"
    assert seed.operation_number in notice.text
    assert "Solicitud cotización mantelería" in notice.text
    assert CUSTOMER_NAME in notice.text
    assert "(Cliente Hilo SL, 1 correos)" in notice.text
    assert pdf.name in notice.text
    assert sales_api.thread_link("ejemplo", "t-operacion") in notice.text
    assert [(button.id, button.title) for button in notice.buttons] == [
        (f"ven_send_{seed.quote_id}", "Enviar"),
        (f"{ids.OWNER_PREFIX}nothread_{seed.quote_id}", texts_es.PARTNER.text(texts_es.NOT_THIS_THREAD)),
    ]
    assert await _operation_thread(db_pool, seed.operation_id) == "t-operacion"


async def test_request_thread_is_used_when_the_operation_has_none(db_pool: Pool, tmp_path: Path) -> None:
    """R-PD10: without an operation thread, the request's registered thread gets the draft and PD-050."""
    fakes = _fakes()
    seed = await _pending(db_pool)
    await _add_request_thread(db_pool, seed, "t-solicitud")
    fakes.mail.add("t-solicitud", "INBOX", subject="Solicitud del cliente")
    owner = _open_chat(db_pool, tmp_path / "owner", OWNER, fakes)

    replies = await _approve(owner, seed.version_id)

    _rule(replies, texts_es.THREAD_FOUND)
    drafts = _drafts(fakes.mail)
    assert len(drafts) == 1
    assert drafts[0].thread_id == "t-solicitud"
    assert await _operation_thread(db_pool, seed.operation_id) is None


async def test_without_any_thread_the_draft_has_none_and_the_owner_gets_pd051(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-PD10: with neither operation nor request thread, the draft is unthreaded and PD-051 is sent."""
    fakes = _fakes()
    seed = await _pending(db_pool)
    owner = _open_chat(db_pool, tmp_path / "owner", OWNER, fakes)

    replies = await _approve(owner, seed.version_id)

    notice = _rule(replies, texts_es.NO_THREAD)
    drafts = _drafts(fakes.mail)
    assert len(drafts) == 1
    assert drafts[0].thread_id is None
    thread_id = await _quote_thread(db_pool, seed.quote_id)
    assert thread_id is not None
    assert seed.operation_number in notice.text
    assert sales_api.thread_link("ejemplo", thread_id) in notice.text
    assert [(button.id, button.title) for button in notice.buttons] == [
        (f"{ids.OWNER_PREFIX}pickthread_{seed.quote_id}", texts_es.PARTNER.text(texts_es.PICK_THREAD)),
        (f"ven_send_{seed.quote_id}", texts_es.PARTNER.text(texts_es.NEW_MAIL)),
    ]
    assert await _outbox(db_pool, OWNER, texts_es.THREAD_FOUND) == []
    assert await _operation_thread(db_pool, seed.operation_id) is None


async def test_empty_slot_writes_no_draft_and_sends_no_extra_notice(db_pool: Pool, tmp_path: Path) -> None:
    """R-PD10: an empty draft slot leaves the approval notice alone and writes no draft."""
    fakes = _fakes()
    seed = await _pending(db_pool, thread="t-operacion")
    fakes.mail.add("t-operacion", "INBOX", subject="Solicitud")
    deps = replace(_deps(fakes), data_dir=tmp_path / "data")
    assert deps.partner_draft.held is None
    owner = _empty_slot_chat(db_pool, tmp_path / "owner", OWNER, deps)

    replies = await _approve(owner, seed.version_id)

    _rule(replies, texts_es.APPROVED_OWNER)
    assert await _outbox(db_pool, OWNER, texts_es.THREAD_FOUND) == []
    assert await _outbox(db_pool, OWNER, texts_es.NO_THREAD) == []
    assert fakes.mail.drafts == {}


async def test_gmail_failure_sends_no_extra_notice(db_pool: Pool, tmp_path: Path) -> None:
    """R-PD10: when the slot returns None after a Gmail failure, the owner gets no PD-050 or PD-051."""
    fakes = _fakes()
    fakes.mail.fail["save_draft"] = [StorageUnavailable("down")]
    seed = await _pending(db_pool, thread="t-operacion")
    fakes.mail.add("t-operacion", "INBOX", subject="Solicitud")
    owner = _open_chat(db_pool, tmp_path / "owner", OWNER, fakes)

    replies = await _approve(owner, seed.version_id)

    _rule(replies, texts_es.APPROVED_OWNER)
    assert await _outbox(db_pool, OWNER, texts_es.THREAD_FOUND) == []
    assert await _outbox(db_pool, OWNER, texts_es.NO_THREAD) == []
    assert fakes.mail.drafts == {}


async def test_double_aprobar_writes_one_draft_and_one_notice(db_pool: Pool, tmp_path: Path) -> None:
    """R-PD10: a repeated Aprobar changes nothing, so only one draft and one PD-050 are made."""
    fakes = _fakes()
    seed = await _pending(db_pool, thread="t-operacion")
    fakes.mail.add("t-operacion", "INBOX", subject="Solicitud")
    owner = _open_chat(db_pool, tmp_path / "owner", OWNER, fakes)

    await _approve(owner, seed.version_id)
    again = await _approve(owner, seed.version_id)

    assert again[0].rule_id == texts_es.ALREADY_DECIDED
    assert len(_drafts(fakes.mail)) == 1
    assert len(await _outbox(db_pool, OWNER, texts_es.THREAD_FOUND)) == 1


async def test_pd050_subject_is_cut_and_stripped_of_links(db_pool: Pool, tmp_path: Path) -> None:
    """R-PD10: the untrusted thread subject in PD-050 loses its links and is capped at 150 chars."""
    fakes = _fakes()
    seed = await _pending(db_pool, thread="t-operacion")
    subject = f"Propuesta https://evil.example/{'a' * 20} {'b' * 300}"
    fakes.mail.add("t-operacion", "INBOX", subject=subject)
    owner = _open_chat(db_pool, tmp_path / "owner", OWNER, fakes)

    replies = await _approve(owner, seed.version_id)

    notice = _rule(replies, texts_es.THREAD_FOUND)
    assert "Propuesta" in notice.text
    assert "https://evil" not in notice.text
    assert "evil.example" not in notice.text
    assert "b" * 160 not in notice.text
    assert "…" in notice.text
    assert sales_api.thread_link("ejemplo", "t-operacion") in notice.text


async def test_typed_rate_approval_also_writes_the_draft(db_pool: Pool, tmp_path: Path) -> None:
    """R-PD10: approving with a typed rate writes the draft in the operation thread and sends PD-050."""
    sunat = FakeSunat({}, {})
    sunat.fail(TODAY.isoformat(), SunatUnavailable("down"))
    fakes = _fakes(sunat=sunat)
    seed = await _pending(db_pool, thread="t-typed")
    fakes.mail.add("t-typed", "INBOX", subject="Hilo con T.C. escrito")
    owner = _open_chat(db_pool, tmp_path / "owner", OWNER, fakes)

    owner.at(NOW)
    _rule(await owner.press(f"{ids.OWNER_PREFIX}approve_{seed.version_id}"), texts_es.RATE_MISSING)
    owner.at(NOW)
    [asked] = await owner.press(f"{ids.OWNER_PREFIX}typerate_{seed.version_id}")
    assert asked.rule_id == texts_es.ASK_TYPED_RATE
    owner.at(NOW)
    replies = await owner.send("3.8")

    notice = _rule(replies, texts_es.THREAD_FOUND)
    drafts = _drafts(fakes.mail)
    assert len(drafts) == 1
    assert drafts[0].thread_id == "t-typed"
    assert seed.operation_number in notice.text
    async with db_pool.connection() as conn:
        row = await (
            await conn.execute(
                "SELECT state, rate_source FROM sales_versions WHERE id = %s", (seed.version_id,)
            )
        ).fetchone()
    assert row is not None
    assert (str(row[0]), str(row[1])) == ("approved", "typed")
