"""Integration tests for the owner's thread picker screens (R-PD10)."""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from itertools import count
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from code_key import CODE_KEY
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import OWNER, CatalogChat, Replies
from integration.catalog_db import clear_catalog
from integration.expenses_fakes import FakeFolders, FakeSheet
from integration.mail_rig import FakeMail, clear_mail_tables
from integration.sales_chat import OPERATIONS, sales_chat, sales_deps
from invoicebot.channels.base import Button, InboundMessage, OutboundMessage
from invoicebot.kernel import numbers
from invoicebot.kernel import store as kernel_store
from invoicebot.kernel.context import DEFAULT_CHANNEL, KernelServices
from invoicebot.kernel.front_door import FrontDoor
from invoicebot.kernel.menu import MenuSlot
from invoicebot.kernel.people import DbSenders
from invoicebot.kernel.registry import Module, Registry
from invoicebot.kernel.texts import LiveTexts
from invoicebot.kernel.wiring import CallableSlot, ModuleDeps
from invoicebot.modules.partner import api as partner_api
from invoicebot.modules.partner import ids, store, texts_es
from invoicebot.modules.partner import module as partner_module
from invoicebot.modules.sales import api as sales_api
from invoicebot.modules.sales.approval import Rate
from invoicebot.sunat.fake import FakeSunat

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2027, 1, 14, 12, 0, tzinfo=UTC)
TODAY = date(2027, 1, 14)
SERIES = numbers.Series("COT", "America/Lima", ())
COMPANY = "Empresa Picker Inventada S.A.C."
CUSTOMER_NAME = "Cliente Picker SL"
CUSTOMER_EMAIL = "compras@example.com"
COLLAB = "p-partner-thread-pick-collab"
MANTEL = sales_api.Line("Mantel ejemplo", Decimal("3"), cost_pen=Decimal("3100"))
Pool = AsyncConnectionPool[AsyncConnection[Any]]
_ids = count(1)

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
    """One approved partner quotation with its operation and catalog customer."""

    quote_id: int
    version_id: int
    operation_id: int
    operation_number: str
    customer_id: int


@dataclass
class _Writer:
    """Records each draft rewrite and returns the shape the owner's notice reads (R-PD10)."""

    calls: list[tuple[int, str | None, sales_api.By]] = field(default_factory=list)

    async def __call__(
        self, _task: Any, quote_id: int, thread_id: str | None, by: sales_api.By
    ) -> sales_api.ApprovedDraft:
        self.calls.append((quote_id, thread_id, by))
        saved = thread_id or "t-new-draft"
        return sales_api.ApprovedDraft(
            saved, "Hilo formal ejemplo", 1, f"https://mail.example/{saved}", "proforma.pdf"
        )


def _fakes() -> _Fakes:
    folders = FakeFolders(OPERATIONS)
    return _Fakes(FakeMail(), folders, FakeSheet(), FakeSunat({}, {}))


def _deps(fakes: _Fakes) -> ModuleDeps:
    return replace(sales_deps(fakes.folders, fakes.sheet, fakes.mail), sunat=fakes.sunat)


async def _owner_chat(pool: Pool, path: Path, sender: str, writer: _Writer) -> CatalogChat:
    """A full chat whose draft slot, filled by sales, is replaced by ``writer`` after it builds."""
    slot: CallableSlot[Callable[..., Awaitable[Any]]] = CallableSlot()
    deps = replace(_deps(_fakes()), data_dir=path / "data", partner_draft=slot)
    chat = sales_chat(pool, path, "telegram", sender=sender, deps=deps)
    chat.add_module("partner", partner_module.build)
    await chat.ready()
    slot.held = writer
    return chat


async def _approved(pool: Pool, *, thread: str | None = None) -> _Seed:
    """Seed an approved partner quotation for an operation, optionally with a thread."""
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
        lines = await sales_api.quote_lines(conn, quote.id)
        assert len(lines) == 1
        assert await sales_api.approve(
            conn,
            version.id,
            by=OWNER,
            rate=Rate(Decimal("3.75"), TODAY, "sunat"),
            prices=[(lines[0].id, Decimal("950.67"))],
            total=Decimal("2852.01"),
        )
        await conn.commit()
    return _Seed(quote.id, version.id, operation_id, operation_number, customer_id)


async def _add_thread(
    pool: Pool, customer_id: int, thread_id: str, contact: str, created_at: datetime
) -> None:
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO sales_mail_requests"
            " (message_id, thread_id, customer_id, contact, lines, asked_to, created_at)"
            " VALUES (%s, %s, %s, %s, '[]', 'o', %s)",
            (f"m-pick-{next(_ids)}", thread_id, customer_id, contact, created_at),
        )
        await conn.commit()


async def _add_customer(pool: Pool, name: str, email: str) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO catalog_parties (kind, short_name, currency, country, emails)"
            " VALUES ('customer', %s, 'USD', 'España', %s) RETURNING id",
            (name, [email]),
        )
        row = await cur.fetchone()
        assert row is not None
        await conn.commit()
    return int(row[0])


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


def _thread_digest(thread_id: str) -> str:
    return hashlib.sha1(thread_id.encode("utf-8"), usedforsecurity=False).hexdigest()[:8]


def _setthread(quote_id: int, thread_id: str) -> str:
    return f"{ids.OWNER_PREFIX}setthread_{quote_id}-{_thread_digest(thread_id)}"


async def _operation_thread(pool: Pool, operation_id: int) -> str | None:
    async with pool.connection() as conn:
        operation = await store.get_operation(conn, operation_id)
    assert operation is not None
    return operation.thread_id


async def _send_thread(pool: Pool, quote_id: int) -> None:
    async with pool.connection() as conn:
        await conn.execute("UPDATE sales_quotes SET state = 'sent' WHERE id = %s", (quote_id,))
        await conn.commit()


async def test_nothread_offers_pick_thread_and_new_mail_without_changing_the_thread(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-PD10: No es este hilo offers Elegir hilo and Correo nuevo and clears nothing."""
    seed = await _approved(db_pool, thread="t-op")
    writer = _Writer()
    owner = await _owner_chat(db_pool, tmp_path, OWNER, writer)

    owner.at(NOW)
    reply = _rule(await owner.press(f"{ids.OWNER_PREFIX}nothread_{seed.quote_id}"), texts_es.NOT_THIS_THREAD)

    assert [(button.id, button.title) for button in reply.buttons] == [
        (f"{ids.OWNER_PREFIX}pickthread_{seed.quote_id}", texts_es.PARTNER.text(texts_es.PICK_THREAD)),
        (f"{ids.OWNER_PREFIX}newmail_{seed.quote_id}", texts_es.PARTNER.text(texts_es.NEW_MAIL)),
    ]
    assert await _operation_thread(db_pool, seed.operation_id) == "t-op"
    assert writer.calls == []
    assert await _outbox(db_pool, OWNER, texts_es.THREAD_FOUND) == []
    assert await _outbox(db_pool, OWNER, texts_es.NO_THREAD) == []


async def test_pickthread_lists_the_customers_threads_and_the_new_mail_button(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-PD10: Elegir hilo lists the customer's threads with n, contact, date and one button each."""
    seed = await _approved(db_pool)
    await _add_thread(
        db_pool, seed.customer_id, "t-old", "viejo@example.com", datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    )
    await _add_thread(
        db_pool, seed.customer_id, "t-new", "nuevo@example.com", datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    )
    writer = _Writer()
    owner = await _owner_chat(db_pool, tmp_path, OWNER, writer)

    owner.at(NOW)
    reply = _rule(
        await owner.press(f"{ids.OWNER_PREFIX}pickthread_{seed.quote_id}"), texts_es.PICK_MAIL_THREAD
    )

    assert seed.operation_number in reply.text
    assert "1. nuevo@example.com · 20/12/2026" in reply.text
    assert "2. viejo@example.com · 10/12/2026" in reply.text
    assert [(button.id, button.title) for button in reply.buttons] == [
        (_setthread(seed.quote_id, "t-new"), "1"),
        (_setthread(seed.quote_id, "t-old"), "2"),
        (f"{ids.OWNER_PREFIX}newmail_{seed.quote_id}", texts_es.PARTNER.text(texts_es.NEW_MAIL)),
    ]
    assert all("nuevo@example.com" not in button.title for button in reply.buttons)
    assert all("viejo@example.com" not in button.title for button in reply.buttons)
    assert writer.calls == []


async def test_pickthread_without_threads_says_so_with_only_new_mail(db_pool: Pool, tmp_path: Path) -> None:
    """R-PD10: with no customer threads, Elegir hilo answers PD-065 with only Correo nuevo."""
    seed = await _approved(db_pool)
    writer = _Writer()
    owner = await _owner_chat(db_pool, tmp_path, OWNER, writer)

    owner.at(NOW)
    reply = _rule(
        await owner.press(f"{ids.OWNER_PREFIX}pickthread_{seed.quote_id}"), texts_es.NO_CUSTOMER_THREADS
    )

    assert [(button.id, button.title) for button in reply.buttons] == [
        (f"{ids.OWNER_PREFIX}newmail_{seed.quote_id}", texts_es.PARTNER.text(texts_es.NEW_MAIL)),
    ]


async def test_setthread_stores_the_operation_thread_and_rewrites_the_draft_there(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-PD10: picking a thread stores it, rewrites the draft in it and sends PD-067 then PD-050."""
    seed = await _approved(db_pool)
    await _add_thread(
        db_pool,
        seed.customer_id,
        "t-picked",
        "contacto@example.com",
        datetime(2026, 12, 12, 12, 0, tzinfo=UTC),
    )
    writer = _Writer()
    owner = await _owner_chat(db_pool, tmp_path, OWNER, writer)

    owner.at(NOW)
    replies = await owner.press(_setthread(seed.quote_id, "t-picked"))

    done = _rule(replies, texts_es.THREAD_SET)
    notice = _rule(replies, texts_es.THREAD_FOUND)
    assert seed.operation_number in done.text
    assert seed.operation_number in notice.text
    assert "https://mail.example/t-picked" in notice.text
    assert await _operation_thread(db_pool, seed.operation_id) == "t-picked"
    assert len(writer.calls) == 1
    quote_id, thread_id, by = writer.calls[0]
    assert (quote_id, thread_id, by.actor) == (seed.quote_id, "t-picked", OWNER)
    assert [(button.id, button.title) for button in notice.buttons] == [
        (f"ven_send_{seed.quote_id}", "Enviar"),
        (f"{ids.OWNER_PREFIX}nothread_{seed.quote_id}", texts_es.PARTNER.text(texts_es.NOT_THIS_THREAD)),
    ]


async def test_newmail_rewrites_the_draft_unthreaded_and_sends_pd051(db_pool: Pool, tmp_path: Path) -> None:
    """R-PD10: Correo nuevo writes the draft with no thread, sends PD-051 and never sets the thread."""
    seed = await _approved(db_pool, thread="t-op")
    writer = _Writer()
    owner = await _owner_chat(db_pool, tmp_path, OWNER, writer)

    owner.at(NOW)
    replies = await owner.press(f"{ids.OWNER_PREFIX}newmail_{seed.quote_id}")

    notice = _rule(replies, texts_es.NO_THREAD)
    assert seed.operation_number in notice.text
    assert "https://mail.example/t-new-draft" in notice.text
    assert len(writer.calls) == 1
    quote_id, thread_id, by = writer.calls[0]
    assert (quote_id, thread_id, by.actor) == (seed.quote_id, None, OWNER)
    assert await _operation_thread(db_pool, seed.operation_id) == "t-op"


async def test_a_stale_tap_after_sending_answers_already_decided_and_changes_nothing(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-PD10: after Enviar each picker screen answers PD-049, writes no draft and sets no thread."""
    seed = await _approved(db_pool, thread="t-op")
    await _add_thread(
        db_pool,
        seed.customer_id,
        "t-customer",
        "contacto@example.com",
        datetime(2026, 12, 12, 12, 0, tzinfo=UTC),
    )
    await _send_thread(db_pool, seed.quote_id)
    writer = _Writer()
    owner = await _owner_chat(db_pool, tmp_path, OWNER, writer)
    buttons = (
        f"{ids.OWNER_PREFIX}nothread_{seed.quote_id}",
        f"{ids.OWNER_PREFIX}pickthread_{seed.quote_id}",
        _setthread(seed.quote_id, "t-customer"),
        f"{ids.OWNER_PREFIX}newmail_{seed.quote_id}",
    )

    for button in buttons:
        owner.at(NOW)
        [refused] = await owner.press(button)
        assert refused.rule_id == texts_es.ALREADY_DECIDED

    assert await _operation_thread(db_pool, seed.operation_id) == "t-op"
    assert writer.calls == []


async def test_setthread_refuses_a_foreign_unknown_or_malformed_hash_with_pd068(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-PD10: a foreign, unknown or malformed thread hash gets PD-068 and changes nothing."""
    seed = await _approved(db_pool)
    await _add_thread(
        db_pool, seed.customer_id, "t-mine", "mio@example.com", datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
    )
    foreign_id = await _add_customer(db_pool, "Cliente Ajeno SL", "ajeno@example.com")
    await _add_thread(
        db_pool, foreign_id, "t-foreign", "ajeno@example.com", datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
    )
    writer = _Writer()
    owner = await _owner_chat(db_pool, tmp_path, OWNER, writer)
    args = (
        f"{seed.quote_id}-{_thread_digest('t-foreign')}",
        f"{seed.quote_id}-00000000",
        f"{seed.quote_id}-none",
        f"{seed.quote_id}-",
        f"{seed.quote_id}",
    )

    for arg in args:
        owner.at(NOW)
        [refused] = await owner.press(f"{ids.OWNER_PREFIX}setthread_{arg}")
        assert refused.rule_id == texts_es.THREAD_REFUSED

    assert await _operation_thread(db_pool, seed.operation_id) is None
    assert writer.calls == []


async def test_a_thread_that_leaves_the_list_between_pick_and_tap_is_refused(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-PD10: a hash no longer in the customer's newest eight threads gets PD-068 and changes nothing."""
    seed = await _approved(db_pool)
    await _add_thread(
        db_pool, seed.customer_id, "t-old", "viejo@example.com", datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    )
    writer = _Writer()
    owner = await _owner_chat(db_pool, tmp_path, OWNER, writer)
    owner.at(NOW)
    listed = _rule(
        await owner.press(f"{ids.OWNER_PREFIX}pickthread_{seed.quote_id}"), texts_es.PICK_MAIL_THREAD
    )
    button = _setthread(seed.quote_id, "t-old")
    assert button in [one.id for one in listed.buttons]
    for day in range(10, 18):
        await _add_thread(
            db_pool,
            seed.customer_id,
            f"t-new-{day}",
            f"n{day}@example.com",
            datetime(2026, 12, day, 12, 0, tzinfo=UTC),
        )

    owner.at(NOW)
    [refused] = await owner.press(button)

    assert refused.rule_id == texts_es.THREAD_REFUSED
    assert await _operation_thread(db_pool, seed.operation_id) is None
    assert writer.calls == []


async def test_setthread_double_tap_writes_one_draft_and_one_pd050(db_pool: Pool, tmp_path: Path) -> None:
    """R-PD10: a repeated tap on the same thread rewrites the draft and notices once."""
    seed = await _approved(db_pool)
    await _add_thread(
        db_pool, seed.customer_id, "t-once", "uno@example.com", datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
    )
    writer = _Writer()
    owner = await _owner_chat(db_pool, tmp_path, OWNER, writer)
    button = _setthread(seed.quote_id, "t-once")

    owner.at(NOW)
    _rule(await owner.press(button), texts_es.THREAD_SET)
    owner.at(NOW)
    _rule(await owner.press(button), texts_es.THREAD_SET)

    assert await _operation_thread(db_pool, seed.operation_id) == "t-once"
    assert len(writer.calls) == 1
    assert len(await _outbox(db_pool, OWNER, texts_es.THREAD_FOUND)) == 1


def _owner_module() -> Module:
    """The owner partner table under the colaborador area, to test the non-owner refusal."""
    table = partner_api.owner_table("pck_")

    async def never_taken(_conn: AsyncConnection[Any], _address: str) -> bool:
        return False

    async def no_customers(_conn: AsyncConnection[Any], _query: str) -> list[tuple[int, str]]:
        return []

    seams = partner_api.OwnerSeams(
        back=Button(id="pck_back", title=texts_es.PARTNER.text(texts_es.BACK)),
        taken_elsewhere=never_taken,
        find_customers=no_customers,
        sunat=FakeSunat({}, {}),
        draft_writer=CallableSlot(_Writer()),
    )

    async def handle(ctx: Any, msg: InboundMessage) -> None:
        await table.dispatch(ctx, seams, msg, "admin")

    return Module(
        name="partner",
        area=ids.AREA,
        title=texts_es.PARTNER.title,
        commands=(),
        button_prefix="pck_",
        handle=handle,
        catalog=texts_es.PARTNER,
        text_steps=frozenset(table.steps),
    )


def _owner_door(module: Module) -> FrontDoor:
    registry = Registry.build([module], frozenset({"pendientes", "ayuda", "start"}))
    senders = DbSenders()
    senders.add(kernel_store.DbPerson(COLLAB, "Persona Colaboradora Ejemplo", 1, None))
    services = KernelServices(
        senders, lambda _id: DEFAULT_CHANNEL, lambda _c, _s: False, "UTC", MenuSlot(), code_key=CODE_KEY
    )
    return FrontDoor(registry, timedelta(minutes=120), LiveTexts(registry.catalogs()), services)


async def _owner_send(pool: Pool, door: FrontDoor, msg: InboundMessage) -> list[OutboundMessage]:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT coalesce(max(id), 0) FROM outbox")
        row = await cur.fetchone()
        assert row is not None
        last_id = row[0]
        await kernel_store.grant(conn, COLLAB, ids.AREA, OWNER, NOW)
        await conn.commit()
        assert await door(conn, msg)
        cur = await conn.execute(
            'SELECT payload_json FROM outbox WHERE id > %s AND "to" = %s ORDER BY id',
            (last_id, COLLAB),
        )
        return [OutboundMessage.model_validate(row[0]) for row in await cur.fetchall()]


async def test_collaborator_pressing_each_picker_screen_gets_pd070(db_pool: Pool) -> None:
    """R-PD10: a non-owner pressing No es este hilo, Elegir hilo, a thread or Correo nuevo gets PD-070."""
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_people (profile_id, display_name, source) VALUES (%s, %s, 'db')",
            (COLLAB, "Persona Colaboradora Ejemplo"),
        )
        await conn.commit()
    door = _owner_door(_owner_module())
    actions = {
        "nothread": texts_es.PARTNER.text(texts_es.NOT_THIS_THREAD),
        "pickthread": texts_es.PARTNER.text(texts_es.PICK_THREAD),
        "setthread": texts_es.PARTNER.text(texts_es.PICK_THREAD),
        "newmail": texts_es.PARTNER.text(texts_es.NEW_MAIL),
    }
    buttons = {
        "nothread": "pck_nothread_1",
        "pickthread": "pck_pickthread_1",
        "setthread": "pck_setthread_1-1",
        "newmail": "pck_newmail_1",
    }
    for screen, button_id in buttons.items():
        msg = InboundMessage(
            channel="telegram",
            external_id=f"partner-pick-refuse-{next(_ids)}",
            profile_id=COLLAB,
            sender_role="sender",
            button_id=button_id,
            received_at=NOW,
        )
        [refused] = await _owner_send(db_pool, door, msg)
        assert refused.rule_id == texts_es.OWNER_ONLY
        assert actions[screen] in refused.text
        assert "ver eso" not in refused.text
