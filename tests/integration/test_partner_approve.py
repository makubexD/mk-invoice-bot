"""Integration tests for the owner's Aprobar, Devolver and Rechazar (R-PD8, R-PD4)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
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

from integration.catalog_chat import OWNER, CatalogChat
from integration.sales_chat import sales_chat, sales_deps
from invoicebot.channels.base import Button, InboundMessage, OutboundMessage
from invoicebot.kernel import numbers
from invoicebot.kernel import store as kernel_store
from invoicebot.kernel.context import DEFAULT_CHANNEL, KernelServices
from invoicebot.kernel.front_door import FrontDoor
from invoicebot.kernel.menu import MenuSlot
from invoicebot.kernel.people import DbSenders
from invoicebot.kernel.registry import Module, Registry
from invoicebot.kernel.texts import LiveTexts
from invoicebot.modules.partner import api, ids, store, texts_es
from invoicebot.modules.partner import approve as approve_mod
from invoicebot.modules.partner import module as partner_module
from invoicebot.modules.sales import api as sales_api
from invoicebot.sunat.fake import FakeSunat
from invoicebot.sunat.port import SunatUnavailable

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2027, 1, 14, 12, 0, tzinfo=UTC)
SERIES = numbers.Series("COT", "America/Lima", ())
COMPANY = "Empresa Aprobación Inventada S.A.C."
MANTEL = sales_api.Line("Mantel ejemplo", Decimal("3"), cost_pen=Decimal("3100"))
_COLLAB_LINE = sales_api.Line("Mantel ejemplo", Decimal("1"), cost_pen=Decimal("3100"))
PREFIX = "pdo_"
COLLAB = "p-partner-approve-collab"
_external_ids = count(1)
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
    """Start each test with no partner data, quotation, number, focus or outbox row."""

    async def wipe() -> None:
        async with db_pool.connection() as conn:
            await conn.execute("TRUNCATE sales_quotes CASCADE")
            for table in _TABLES:
                await conn.execute(f"DELETE FROM {table}")  # noqa: S608  fixed table names above
            await conn.execute("DELETE FROM channel_windows")
            await conn.execute("DELETE FROM k_settings")
            await conn.execute("DELETE FROM k_texts")
            await conn.commit()

    await wipe()
    yield
    await wipe()


def _chat(pool: Pool, tmp_path: Path, sender: str, sunat: FakeSunat | None = None) -> CatalogChat:
    """A chat with admin, catalog, sales and partner enabled; ``sender`` is ``ana`` or the owner."""
    deps = sales_deps() if sunat is None else replace(sales_deps(), sunat=sunat)
    chat = sales_chat(pool, tmp_path, "telegram", sender=sender, deps=deps)
    chat.add_module("partner", partner_module.build)
    return chat


async def _pending(
    pool: Pool, chat: CatalogChat, *, lines: list[sales_api.Line] | None = None
) -> tuple[int, int, str, str]:
    """Grant ``ana`` colaborador, make a 15 % quotation and move it to ``pending_approval``."""
    ana = await chat.ready()
    async with pool.connection() as conn:
        await conn.execute("DELETE FROM k_grants WHERE profile_id = %s", (ana,))
        await kernel_store.grant(conn, ana, ids.AREA, OWNER, NOW)
        company = await store.create_company(conn, COMPANY)
        await store.set_person_company(conn, ana, company)
        operation_id, _ = await store.create_operation(conn, company, 401)
        quote = await sales_api.start_quote(
            conn, ana, NOW, SERIES, customer_id=401, operation_id=operation_id, lines=lines or [MANTEL]
        )
        version = await sales_api.current_version(conn, quote.id)
        assert version is not None
        await sales_api.set_markup(conn, version.id, "on_total", Decimal("15"), [])
        assert await sales_api.move(conn, version.id, "draft", "pending_approval")
        await conn.commit()
    return quote.id, version.id, quote.number, ana


async def _version(
    pool: Pool, version_id: int
) -> tuple[str, Decimal | None, date | None, str | None, str | None, object, str | None, Decimal]:
    """The approval columns of one version."""
    async with pool.connection() as conn:
        row = await (
            await conn.execute(
                "SELECT state, rate, rate_date, rate_source, approved_by, approved_at, "
                "returned_note, total FROM sales_versions WHERE id = %s",
                (version_id,),
            )
        ).fetchone()
    assert row is not None
    return (
        str(row[0]),
        None if row[1] is None else Decimal(row[1]),
        row[2],
        None if row[3] is None else str(row[3]),
        None if row[4] is None else str(row[4]),
        row[5],
        None if row[6] is None else str(row[6]),
        Decimal(row[7]),
    )


async def _state(pool: Pool, version_id: int) -> str:
    return (await _version(pool, version_id))[0]


async def _line_prices(pool: Pool, version_id: int) -> list[Decimal | None]:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT price FROM sales_lines WHERE version_id = %s ORDER BY position", (version_id,)
        )
        return [None if row[0] is None else Decimal(row[0]) for row in await cur.fetchall()]


async def _partner_messages(pool: Pool, profile_id: str, rule_id: str) -> list[OutboundMessage]:
    """The queued outbox messages for ``profile_id`` with ``rule_id``."""
    async with pool.connection() as conn:
        cur = await conn.execute('SELECT payload_json FROM outbox WHERE "to" = %s ORDER BY id', (profile_id,))
        found = [OutboundMessage.model_validate(row[0]) for row in await cur.fetchall()]
    return [message for message in found if message.rule_id == rule_id]


def _rule(replies: list[Any], rule_id: str) -> OutboundMessage:
    """The one reply of a chat with ``rule_id``, ignoring the notices it queued to others."""
    found = [reply for reply in replies if getattr(reply, "rule_id", None) == rule_id]
    assert len(found) == 1, [getattr(reply, "rule_id", None) for reply in replies]
    return found[0]


async def test_approve_freezes_rate_date_source_approver_and_prices(db_pool: Pool, tmp_path: Path) -> None:
    """R-PD8: Aprobar freezes the rate, its date and source, the approver and the USD prices."""
    chat = _chat(db_pool, tmp_path, "ana")
    _quote_id, version_id, number, ana = await _pending(db_pool, chat)
    owner = _chat(db_pool, tmp_path, OWNER)

    owner.at(NOW)
    approved = _rule(await owner.press(f"{ids.OWNER_PREFIX}approve_{version_id}"), texts_es.APPROVED_OWNER)

    assert "venta SUNAT" in approved.text
    assert "14/01/2027" in approved.text
    assert "3,7500" in approved.text
    assert "USD 2,852.01" in approved.text

    state, rate, rate_date, rate_source, approved_by, approved_at, returned_note, total = await _version(
        db_pool, version_id
    )
    assert state == "approved"
    assert rate == Decimal("3.750")
    assert rate_date == date(2027, 1, 14)
    assert rate_source == "sunat"
    assert approved_by == OWNER
    assert approved_at is not None
    assert returned_note is None
    assert total == Decimal("2852.01")
    assert await _line_prices(db_pool, version_id) == [Decimal("950.67")]

    [note] = await _partner_messages(db_pool, ana, texts_es.APPROVED_PARTNER)
    assert number in note.text


async def test_double_approve_approves_once_and_the_second_answers_pd049(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-PD8: a second Aprobar answers PD-049, approves once and notifies the collaborator once."""
    chat = _chat(db_pool, tmp_path, "ana")
    _quote_id, version_id, _number, ana = await _pending(db_pool, chat)
    owner = _chat(db_pool, tmp_path, OWNER)

    owner.at(NOW)
    approved = _rule(await owner.press(f"{ids.OWNER_PREFIX}approve_{version_id}"), texts_es.APPROVED_OWNER)
    assert approved.rule_id == texts_es.APPROVED_OWNER

    owner.at(NOW)
    [again] = await owner.press(f"{ids.OWNER_PREFIX}approve_{version_id}")
    assert again.rule_id == texts_es.ALREADY_DECIDED

    assert await _state(db_pool, version_id) == "approved"
    assert len(await _partner_messages(db_pool, ana, texts_es.APPROVED_PARTNER)) == 1


async def test_approve_after_return_changes_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-PD8: Aprobar after Devolver answers PD-049 and leaves the version a draft."""
    chat = _chat(db_pool, tmp_path, "ana")
    _quote_id, version_id, _number, _ana = await _pending(db_pool, chat)
    owner = _chat(db_pool, tmp_path, OWNER)

    owner.at(NOW)
    [asked] = await owner.press(f"{ids.OWNER_PREFIX}return_{version_id}")
    assert asked.rule_id == texts_es.ASK_NOTE
    owner.at(NOW)
    await owner.send("Falta el flete")
    assert await _state(db_pool, version_id) == "draft"

    owner.at(NOW)
    [again] = await owner.press(f"{ids.OWNER_PREFIX}approve_{version_id}")
    assert again.rule_id == texts_es.ALREADY_DECIDED
    assert await _state(db_pool, version_id) == "draft"


async def test_approve_after_reject_changes_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-PD8: Aprobar after Rechazar answers PD-049 and leaves the version rejected."""
    chat = _chat(db_pool, tmp_path, "ana")
    _quote_id, version_id, _number, _ana = await _pending(db_pool, chat)
    owner = _chat(db_pool, tmp_path, OWNER)

    owner.at(NOW)
    await owner.press(f"{ids.OWNER_PREFIX}reject_{version_id}")
    assert await _state(db_pool, version_id) == "rejected"

    owner.at(NOW)
    [again] = await owner.press(f"{ids.OWNER_PREFIX}approve_{version_id}")
    assert again.rule_id == texts_es.ALREADY_DECIDED
    assert await _state(db_pool, version_id) == "rejected"


async def test_return_with_note_gives_draft_with_note_and_notifies_once(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-PD8: Devolver con nota stores the note, returns to draft and notifies the collaborator once."""
    chat = _chat(db_pool, tmp_path, "ana")
    quote_id, version_id, number, ana = await _pending(db_pool, chat)
    owner = _chat(db_pool, tmp_path, OWNER)

    owner.at(NOW)
    [asked] = await owner.press(f"{ids.OWNER_PREFIX}return_{version_id}")
    assert asked.rule_id == texts_es.ASK_NOTE
    assert "Ana" in asked.text

    owner.at(NOW)
    await owner.send("Falta el flete")

    state, _rate, _date, _source, _by, _at, returned_note, _total = await _version(db_pool, version_id)
    assert state == "draft"
    assert returned_note == "Falta el flete"

    [note] = await _partner_messages(db_pool, ana, texts_es.RETURNED)
    assert number in note.text
    assert "Falta el flete" in note.text
    assert [button.title for button in note.buttons] == [f"Abrir {number}"]
    assert note.buttons[0].id == f"{ids.PREFIX}open_{quote_id}"


async def test_sunat_unavailable_approves_nothing_and_offers_both_buttons(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-PD8: SunatUnavailable answers PD-046 with Reintentar and Escribir T.C. and approves nothing."""
    sunat = FakeSunat({}, {})
    sunat.fail("2027-01-14", SunatUnavailable("down"))
    chat = _chat(db_pool, tmp_path, "ana", sunat=sunat)
    _quote_id, version_id, _number, _ana = await _pending(db_pool, chat)
    owner = _chat(db_pool, tmp_path, OWNER, sunat=sunat)

    owner.at(NOW)
    [missing] = await owner.press(f"{ids.OWNER_PREFIX}approve_{version_id}")

    assert missing.rule_id == texts_es.RATE_MISSING
    assert [button.title for button in missing.buttons] == [
        texts_es.PARTNER.text(texts_es.RETRY_BUTTON),
        texts_es.PARTNER.text(texts_es.TYPE_RATE_BUTTON),
    ]
    assert missing.buttons[0].id == f"{ids.OWNER_PREFIX}approve_{version_id}"
    assert missing.buttons[1].id == f"{ids.OWNER_PREFIX}typerate_{version_id}"
    assert await _state(db_pool, version_id) == "pending_approval"


async def test_approve_refuses_a_line_without_cost(db_pool: Pool, tmp_path: Path) -> None:
    """R-PD8: a line with no cost answers PD-028, approves nothing and notifies nobody."""
    chat = _chat(db_pool, tmp_path, "ana")
    _quote_id, version_id, _number, ana = await _pending(
        db_pool, chat, lines=[sales_api.Line("Sin costo", Decimal("1"), cost_pen=None)]
    )
    owner = _chat(db_pool, tmp_path, OWNER)

    owner.at(NOW)
    [refused] = await owner.press(f"{ids.OWNER_PREFIX}approve_{version_id}")

    assert refused.rule_id == texts_es.NOTHING_TO_SUBMIT
    assert await _state(db_pool, version_id) == "pending_approval"
    assert await _partner_messages(db_pool, ana, texts_es.APPROVED_PARTNER) == []


async def test_approve_refuses_a_per_line_version_with_no_line_markup(db_pool: Pool, tmp_path: Path) -> None:
    """R-PD8: under per_line, a line with no markup answers PD-028 and approves nothing."""
    chat = _chat(db_pool, tmp_path, "ana")
    ana = await chat.ready()
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM k_grants WHERE profile_id = %s", (ana,))
        await kernel_store.grant(conn, ana, ids.AREA, OWNER, NOW)
        company = await store.create_company(conn, COMPANY)
        await store.set_person_company(conn, ana, company)
        operation_id, _ = await store.create_operation(conn, company, 401)
        quote = await sales_api.start_quote(
            conn,
            ana,
            NOW,
            SERIES,
            customer_id=401,
            operation_id=operation_id,
            lines=[MANTEL, sales_api.Line("Sin margen", Decimal("1"), cost_pen=Decimal("20"))],
        )
        version = await sales_api.current_version(conn, quote.id)
        assert version is not None
        await sales_api.set_markup(conn, version.id, "per_line", None, [Decimal("15"), None])
        assert await sales_api.move(conn, version.id, "draft", "pending_approval")
        await conn.commit()
    owner = _chat(db_pool, tmp_path, OWNER)

    owner.at(NOW)
    [refused] = await owner.press(f"{ids.OWNER_PREFIX}approve_{version.id}")

    assert refused.rule_id == texts_es.NOTHING_TO_SUBMIT
    assert await _state(db_pool, version.id) == "pending_approval"
    assert await _partner_messages(db_pool, ana, texts_es.APPROVED_PARTNER) == []


async def test_typed_rate_is_accepted_and_out_of_bounds_refused(db_pool: Pool, tmp_path: Path) -> None:
    """R-PD8: a typed rate of 3.8 approves as ``typed``; 0, 1000, ``abc`` and 23 digits answer PD-036."""
    sunat = FakeSunat({}, {})
    sunat.fail("2027-01-14", SunatUnavailable("down"))
    chat = _chat(db_pool, tmp_path, "ana", sunat=sunat)
    _quote_id, version_id, _number, _ana = await _pending(db_pool, chat)
    owner = _chat(db_pool, tmp_path, OWNER, sunat=sunat)

    owner.at(NOW)
    [missing] = await owner.press(f"{ids.OWNER_PREFIX}approve_{version_id}")
    assert missing.rule_id == texts_es.RATE_MISSING
    type_rate = next(
        button for button in missing.buttons if button.id == f"{ids.OWNER_PREFIX}typerate_{version_id}"
    )

    owner.at(NOW)
    [asked] = await owner.press(type_rate.id)
    assert asked.rule_id == texts_es.ASK_TYPED_RATE

    for bad in ("0", "1000", "abc", "7" * 23):
        owner.at(NOW)
        [refused] = await owner.send(bad)
        assert refused.rule_id == texts_es.BAD_RATE
        assert await _state(db_pool, version_id) == "pending_approval"

    owner.at(NOW)
    approved = _rule(await owner.send("3.8"), texts_es.APPROVED_OWNER)

    assert "aplicado" in approved.text
    state, rate, rate_date, rate_source, _by, _at, _note, _total = await _version(db_pool, version_id)
    assert state == "approved"
    assert rate == Decimal("3.8")
    assert rate_date == date(2027, 1, 14)
    assert rate_source == "typed"


@pytest.mark.parametrize("text", ["0,4", "0,0000001", "3,1234567", "٣,٧", "7" * 23])
async def test_parse_rate_refuses_out_of_bounds_decimals_and_non_ascii(text: str) -> None:
    """R-PD8: parse_rate refuses below 0.5, more than 6 decimals, non-ASCII and 23 digits."""
    assert approve_mod.parse_rate(text) is None


@pytest.mark.parametrize(("text", "expected"), [("3,75", Decimal("3.75")), ("3.7512", Decimal("3.7512"))])
async def test_parse_rate_accepts_rates_in_bounds(text: str, expected: Decimal) -> None:
    """R-PD8: parse_rate accepts a typed rate from 0.5 to below 1000 with at most 6 decimals."""
    assert approve_mod.parse_rate(text) == expected


async def test_preview_shows_rate_with_four_decimals(db_pool: Pool, tmp_path: Path) -> None:
    """R-PD7: the preview shows the rate in four-decimal Spanish style, as 3,7500."""
    chat = _chat(db_pool, tmp_path, "ana")
    ana = await chat.ready()
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM k_grants WHERE profile_id = %s", (ana,))
        await kernel_store.grant(conn, ana, ids.AREA, OWNER, NOW)
        company = await store.create_company(conn, COMPANY)
        await store.set_person_company(conn, ana, company)
        operation_id, _ = await store.create_operation(conn, company, 401)
        quote = await sales_api.start_quote(
            conn, ana, NOW, SERIES, customer_id=401, operation_id=operation_id, lines=[MANTEL]
        )
        version = await sales_api.current_version(conn, quote.id)
        assert version is not None
        await sales_api.set_markup(conn, version.id, "on_total", Decimal("15"), [])
        await conn.commit()
    chat.at(NOW)
    preview = _rule(await chat.press(f"{ids.PREFIX}preview_{quote.id}"), texts_es.PREVIEW)
    assert "T.C. 3,7500" in preview.text


async def test_detail_refuses_a_non_partner_version_with_pd070(db_pool: Pool, tmp_path: Path) -> None:
    """R-PD2: Ver detalle on a quotation without an operation answers PD-070."""
    owner = _chat(db_pool, tmp_path, OWNER)
    profile_id = await owner.ready()
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO sales_quotes (number, customer_id, currency, created_by) "
            "VALUES ('COT-NOPARTNER-1', 401, 'USD', %s) RETURNING id",
            (profile_id,),
        )
        quote_row = await cur.fetchone()
        assert quote_row is not None
        cur = await conn.execute(
            "INSERT INTO sales_versions (quote_id, version, language, terms, validity_days) "
            "VALUES (%s, 1, 'es', 'Terminos ejemplo', 15) RETURNING id",
            (int(quote_row[0]),),
        )
        version_row = await cur.fetchone()
        assert version_row is not None
        version_id = int(version_row[0])
        await conn.commit()
    owner.at(NOW)
    [refused] = await owner.press(f"{ids.OWNER_PREFIX}detail_{version_id}")
    assert refused.rule_id == texts_es.OWNER_ONLY


def _owner_module(sunat: FakeSunat) -> Module:
    """A module that reaches the owner table under the colaborador area, to test the refusal."""
    table = api.owner_table(PREFIX)

    async def never_taken(_conn: AsyncConnection[Any], _address: str) -> bool:
        return False

    async def no_customers(_conn: AsyncConnection[Any], _query: str) -> list[tuple[int, str]]:
        return []

    seams = api.OwnerSeams(
        back=Button(id=f"{PREFIX}back", title=texts_es.PARTNER.text(texts_es.BACK)),
        taken_elsewhere=never_taken,
        find_customers=no_customers,
        sunat=sunat,
    )

    async def handle(ctx: Any, msg: InboundMessage) -> None:
        await table.dispatch(ctx, seams, msg, "admin")

    return Module(
        name="partner",
        area=ids.AREA,
        title=texts_es.PARTNER.title,
        commands=(),
        button_prefix=PREFIX,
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


async def test_collaborator_pressing_each_owner_button_gets_pd070(db_pool: Pool) -> None:
    """R-PD4: a collaborator pressing Aprobar, Devolver, Rechazar or Escribir T.C. gets PD-070."""
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_people (profile_id, display_name, source) VALUES (%s, %s, 'db')",
            (COLLAB, "Persona Colaboradora Ejemplo"),
        )
        company = await store.create_company(conn, COMPANY)
        operation_id, _ = await store.create_operation(conn, company, 401)
        quote = await sales_api.start_quote(
            conn, COLLAB, NOW, SERIES, customer_id=401, operation_id=operation_id, lines=[_COLLAB_LINE]
        )
        version = await sales_api.current_version(conn, quote.id)
        assert version is not None
        await sales_api.set_markup(conn, version.id, "on_total", Decimal("15"), [])
        assert await sales_api.move(conn, version.id, "draft", "pending_approval")
        await conn.commit()

    door = _owner_door(_owner_module(FakeSunat({}, {})))
    actions = {"approve": "Aprobar", "return": "Devolver con nota", "reject": "Rechazar"}
    for screen in ("approve", "return", "reject", "typerate"):
        msg = InboundMessage(
            channel="telegram",
            external_id=f"partner-approve-{next(_external_ids)}",
            profile_id=COLLAB,
            sender_role="sender",
            button_id=f"{PREFIX}{screen}_{version.id}",
            received_at=NOW,
        )
        [refused] = await _owner_send(db_pool, door, msg)
        assert refused.rule_id == texts_es.OWNER_ONLY
        if screen in actions:
            assert actions[screen] in refused.text
            assert "ver eso" not in refused.text

    assert await _state(db_pool, version.id) == "pending_approval"
