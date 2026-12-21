"""Integration tests for submitting a partner quotation to the owner (R-PD4)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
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
from integration.sales_chat import sales_chat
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
from invoicebot.modules.partner import module as partner_module
from invoicebot.modules.sales import api as sales_api
from invoicebot.modules.sales import records
from invoicebot.sunat.fake import FakeSunat

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2027, 1, 14, 12, 0, tzinfo=UTC)
SERIES = numbers.Series("COT", "America/Lima", ())
COMPANY = "Empresa Submit Inventada S.A.C."
MANTEL = sales_api.Line("Mantel ejemplo", Decimal("3"), cost_pen=Decimal("3100"))
_COLLAB_LINE = sales_api.Line("Mantel ejemplo", Decimal("1"), cost_pen=Decimal("3100"))
PREFIX = "pdo_"
COLLAB = "p-partner-submit-collab"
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


def _chat(pool: Pool, tmp_path: Path, sender: str) -> CatalogChat:
    """A chat with admin, catalog, sales and partner enabled; ``sender`` is ``o`` or ``ana``."""
    chat = sales_chat(pool, tmp_path, "telegram", sender=sender)
    chat.add_module("partner", partner_module.build)
    return chat


async def _quote(
    pool: Pool,
    chat: CatalogChat,
    *,
    lines: list[sales_api.Line],
    markup: bool = True,
    method: str = "on_total",
    line_pcts: tuple[Decimal | None, ...] = (),
) -> tuple[int, int, str]:
    """Grant ``ana`` colaborador for a company, start the quotation and optionally set its markup."""
    ana = await chat.ready()
    async with pool.connection() as conn:
        await conn.execute("DELETE FROM k_grants WHERE profile_id = %s", (ana,))
        await kernel_store.grant(conn, ana, ids.AREA, OWNER, NOW)
        company = await store.create_company(conn, COMPANY)
        await store.set_person_company(conn, ana, company)
        operation_id, _ = await store.create_operation(conn, company, 401)
        quote = await sales_api.start_quote(
            conn, ana, NOW, SERIES, customer_id=401, operation_id=operation_id, lines=lines
        )
        version = await sales_api.current_version(conn, quote.id)
        assert version is not None
        if markup and method == "per_line":
            await sales_api.set_markup(conn, version.id, "per_line", None, list(line_pcts))
        elif markup:
            await sales_api.set_markup(conn, version.id, "on_total", Decimal("15"), [])
        await conn.commit()
    return quote.id, version.id, quote.number


async def _state(pool: Pool, version_id: int) -> str:
    async with pool.connection() as conn:
        row = await (
            await conn.execute("SELECT state FROM sales_versions WHERE id = %s", (version_id,))
        ).fetchone()
    assert row is not None
    return str(row[0])


async def _owner_messages(pool: Pool, rule_id: str) -> list[OutboundMessage]:
    """The owner's queued outbox messages with ``rule_id``."""
    async with pool.connection() as conn:
        cur = await conn.execute('SELECT payload_json FROM outbox WHERE "to" = %s ORDER BY id', (OWNER,))
        found = [OutboundMessage.model_validate(row[0]) for row in await cur.fetchall()]
    return [message for message in found if message.rule_id == rule_id]


async def _owner_detail_button(pool: Pool) -> Button:
    [note] = await _owner_messages(pool, texts_es.ASK_APPROVAL)
    return next(
        button for button in note.buttons if button.title == texts_es.PARTNER.text(texts_es.DETAIL_BUTTON)
    )


async def test_preview_offers_submit_and_submitting_locks_the_version(db_pool: Pool, tmp_path: Path) -> None:
    """R-PD4: the preview has Enviar al dueño; submitting locks it so a later edit answers VE-545."""
    chat = _chat(db_pool, tmp_path, "ana")
    quote_id, version_id, _ = await _quote(db_pool, chat, lines=[MANTEL], markup=False)

    [asked] = await chat.press(f"{ids.PREFIX}method_{quote_id}")
    assert asked.rule_id == texts_es.ASK_METHOD
    ontotal = next(
        button for button in asked.buttons if button.title == texts_es.PARTNER.text(texts_es.ON_TOTAL_BUTTON)
    )
    [total] = await chat.press(ontotal.id)
    assert total.rule_id == texts_es.ASK_TOTAL_MARKUP

    [preview] = await chat.send("15")
    assert preview.rule_id == texts_es.PREVIEW
    assert any(
        button.id == f"{ids.PREFIX}submit_{quote_id}"
        and button.title == texts_es.PARTNER.text(texts_es.SUBMIT_BUTTON)
        for button in preview.buttons
    )

    replies = await chat.press(f"{ids.PREFIX}submit_{quote_id}")
    assert replies[0].rule_id == texts_es.SUBMITTED
    assert await _state(db_pool, version_id) == "pending_approval"

    owner = _chat(db_pool, tmp_path, OWNER)
    [locked] = await owner.press(f"ven_edit_{quote_id}")
    assert locked.rule_id == "VE-545"


async def test_submit_notifies_the_owner_once_with_the_four_owner_buttons(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-PD4: submit sends one PD-041 to the owner with four ad_pco_ buttons; a second tap answers PD-049."""
    chat = _chat(db_pool, tmp_path, "ana")
    quote_id, version_id, number = await _quote(db_pool, chat, lines=[MANTEL])

    first = await chat.press(f"{ids.PREFIX}submit_{quote_id}")
    assert first[0].rule_id == texts_es.SUBMITTED
    assert number in first[0].text

    [note] = await _owner_messages(db_pool, texts_es.ASK_APPROVAL)
    assert "Ana" in note.text
    assert COMPANY in note.text
    assert number in note.text
    assert "S/ 9,300.00" in note.text
    assert "15 % sobre el total" in note.text
    assert "USD 2,852.01" in note.text
    assert [button.title for button in note.buttons] == [
        texts_es.PARTNER.text(texts_es.DETAIL_BUTTON),
        texts_es.PARTNER.text(texts_es.APPROVE_BUTTON),
        texts_es.PARTNER.text(texts_es.RETURN_BUTTON),
        texts_es.PARTNER.text(texts_es.REJECT_BUTTON),
    ]
    assert all(button.id.startswith(ids.OWNER_PREFIX) for button in note.buttons)
    assert all(button.id.endswith(f"_{version_id}") for button in note.buttons)

    [again] = await chat.press(f"{ids.PREFIX}submit_{quote_id}")
    assert again.rule_id == texts_es.ALREADY_DECIDED
    assert len(await _owner_messages(db_pool, texts_es.ASK_APPROVAL)) == 1
    assert await _state(db_pool, version_id) == "pending_approval"


@pytest.mark.parametrize(("lines", "markup"), [([], True), ([MANTEL], False)])
async def test_submit_without_lines_or_markup_answers_pd028(
    db_pool: Pool, tmp_path: Path, lines: list[sales_api.Line], markup: bool
) -> None:
    """R-PD4: submitting with no lines or no markup method answers PD-028 and notifies nobody."""
    chat = _chat(db_pool, tmp_path, "ana")
    quote_id, version_id, _ = await _quote(db_pool, chat, lines=lines, markup=markup)

    [refused] = await chat.press(f"{ids.PREFIX}submit_{quote_id}")

    assert refused.rule_id == texts_es.NOTHING_TO_SUBMIT
    assert await _owner_messages(db_pool, texts_es.ASK_APPROVAL) == []
    assert await _state(db_pool, version_id) == "draft"


@pytest.mark.parametrize(
    ("lines", "line_pcts"),
    [
        (
            [MANTEL, sales_api.Line("Sin costo ejemplo", Decimal("1"))],
            (Decimal("15"), Decimal("20")),
        ),
        (
            [MANTEL, sales_api.Line("Sin margen ejemplo", Decimal("1"), cost_pen=Decimal("10"))],
            (Decimal("15"), None),
        ),
    ],
    ids=["no-cost", "no-markup"],
)
async def test_submit_per_line_with_a_gap_answers_pd028(
    db_pool: Pool,
    tmp_path: Path,
    lines: list[sales_api.Line],
    line_pcts: tuple[Decimal | None, ...],
) -> None:
    """R-PD4: Enviar al dueño with a per_line line missing markup or cost answers PD-028."""
    chat = _chat(db_pool, tmp_path, "ana")
    quote_id, version_id, _ = await _quote(db_pool, chat, lines=lines, method="per_line", line_pcts=line_pcts)

    [refused] = await chat.press(f"{ids.PREFIX}submit_{quote_id}")

    assert refused.rule_id == texts_es.NOTHING_TO_SUBMIT
    assert await _owner_messages(db_pool, texts_es.ASK_APPROVAL) == []
    assert await _state(db_pool, version_id) == "draft"


async def test_a_typed_line_after_submit_answers_pd049_and_leaves_the_version_unchanged(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-PD4: a line typed after the quotation was submitted answers PD-049 and adds nothing."""
    chat = _chat(db_pool, tmp_path, "ana")
    ana = await chat.ready()
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM k_grants WHERE profile_id = %s", (ana,))
        await kernel_store.grant(conn, ana, ids.AREA, OWNER, NOW)
        company = await store.create_company(conn, COMPANY)
        await store.set_person_company(conn, ana, company)
        operation_id, _ = await store.create_operation(conn, company, 401)
        await conn.commit()
    [asked] = await chat.press(f"{ids.PREFIX}blank_{operation_id}")
    assert asked.rule_id == texts_es.ASK_LINE
    [first] = await chat.send("Mantel ejemplo; 3; 3100")
    assert first.rule_id == texts_es.LINE_ADDED
    async with db_pool.connection() as conn:
        row = await (
            await conn.execute(
                """
                SELECT q.id, v.id
                FROM sales_quotes q
                JOIN sales_versions v ON v.quote_id = q.id AND v.version = q.current_version
                """
            )
        ).fetchone()
        assert row is not None
        quote_id, version_id = int(row[0]), int(row[1])
        assert await sales_api.move(conn, version_id, "draft", "pending_approval")
        await conn.commit()

    [refused] = await chat.send("Servilleta ejemplo; 1; 10")

    assert refused.rule_id == texts_es.ALREADY_DECIDED
    async with db_pool.connection() as conn:
        focus = await (
            await conn.execute("SELECT count(*) FROM k_focus WHERE profile_id = %s", (ana,))
        ).fetchone()
        assert focus is not None
        assert focus[0] == 0
        cur = await conn.execute(
            "SELECT text FROM sales_lines WHERE version_id = %s ORDER BY position", (version_id,)
        )
        assert [row[0] for row in await cur.fetchall()] == ["Mantel ejemplo"]
    assert await _state(db_pool, version_id) == "pending_approval"
    assert quote_id > 0


async def test_a_stale_version_id_on_aprobar_answers_pd049_and_approves_nothing(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-PD4: Aprobar with a version id that is no longer current answers PD-049 and approves nothing."""
    chat = _chat(db_pool, tmp_path, "ana")
    quote_id, version_id, _ = await _quote(db_pool, chat, lines=[MANTEL])
    assert (await chat.press(f"{ids.PREFIX}submit_{quote_id}"))[0].rule_id == texts_es.SUBMITTED
    async with db_pool.connection() as conn:
        quote = await sales_api.get_quote(conn, quote_id)
        assert quote is not None
        await records.new_version(conn, sales_api.By("ana", NOW), quote)
        await conn.commit()
    owner = _chat(db_pool, tmp_path, OWNER)

    owner.at(NOW)
    [refused] = await owner.press(f"{ids.OWNER_PREFIX}approve_{version_id}")

    assert refused.rule_id == texts_es.ALREADY_DECIDED
    assert await _state(db_pool, version_id) == "pending_approval"


async def test_detail_lists_the_lines_for_the_owner(db_pool: Pool, tmp_path: Path) -> None:
    """R-PD4: Ver detalle lists each line's text, quantity, PEN cost and markup %."""
    chat = _chat(db_pool, tmp_path, "ana")
    quote_id, _version_id, _number = await _quote(db_pool, chat, lines=[MANTEL])
    await chat.press(f"{ids.PREFIX}submit_{quote_id}")
    detail = await _owner_detail_button(db_pool)

    owner = _chat(db_pool, tmp_path, OWNER)
    [shown] = await owner.press(detail.id)

    assert shown.rule_id == texts_es.QUOTE_CARD
    assert "Mantel ejemplo · 3 · S/ 3,100.00 · 15 %" in shown.text


def _owner_module() -> Module:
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
        sunat=FakeSunat({}, {}),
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


async def test_a_collaborator_pressing_an_owner_button_gets_pd070_and_nothing_changes(
    db_pool: Pool,
) -> None:
    """R-PD4: a collaborator pressing an owner button gets PD-070 and the version does not change."""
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

    door = _owner_door(_owner_module())
    msg = InboundMessage(
        channel="telegram",
        external_id=f"partner-submit-{next(_external_ids)}",
        profile_id=COLLAB,
        sender_role="sender",
        button_id=f"{PREFIX}detail_{version.id}",
        received_at=NOW,
    )
    [refused] = await _owner_send(db_pool, door, msg)

    assert refused.rule_id == texts_es.OWNER_ONLY
    assert await _state(db_pool, version.id) == "pending_approval"
