"""R-Q8, E-D220: module messages held outside WhatsApp's window, against real Postgres and a mock Meta."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from itertools import count
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
from code_key import CODE_KEY

from invoicebot.channels.base import Button, ChannelName, InboundMessage, OutboundMessage, SenderRole
from invoicebot.channels.whatsapp.client import WhatsAppClient
from invoicebot.channels.whatsapp.transport import PaidTemplates, address_book, make_transport
from invoicebot.config.models import ChannelTemplates, WhatsAppChannel
from invoicebot.kernel import store
from invoicebot.kernel.config import NoticeTemplate
from invoicebot.kernel.context import DEFAULT_CHANNEL, KernelServices
from invoicebot.kernel.front_door import FrontDoor
from invoicebot.kernel.held import NOTICES_PRESS, HeldNotice
from invoicebot.kernel.menu import MenuSlot
from invoicebot.kernel.people import DbSenders
from invoicebot.kernel.registry import Module, ModuleContext, Registry
from invoicebot.kernel.texts import Catalog, LiveTexts
from invoicebot.kernel.texts_es import SUMMARY_TEXT
from invoicebot.queue.outbox import OutboxSender, Transport, add
from invoicebot.store.db import Pool
from invoicebot.store.invoices import touch_window

pytestmark = pytest.mark.asyncio(loop_scope="session")

PERSON = "p-held"
NUMBER = "51999999999"
BEARER = "synthetic-bearer-value"
TEXT_ID = "AD-901"
EXPENSE_ID = "GA-901"
TEMPLATE = NoticeTemplate(name="example_notices", language="es")
CHANNEL = WhatsAppChannel(
    kind="whatsapp_cloud",
    phone_number_id="123456789",
    graph_api_version="v23.0",
    templates=ChannelTemplates(
        completion="invoice_done",
        manual_required="manual_required",
        resume_notice="resume_notice",
        pending_user_reminder="pending_user_reminder",
        batch_preview="batch_preview",
        admin_alert="admin_alert",
    ),
)
_ids = count(1)


class Meta:
    """A Graph API that records every payload; ``answers`` are used up before it accepts."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.answers: list[httpx.Response] = []

    def respond(self, request: httpx.Request) -> httpx.Response:
        if self.answers:
            return self.answers.pop(0)
        self.sent.append(_json(request))
        return httpx.Response(200, json={"messages": [{"id": "wamid.X"}]})

    def templates(self) -> list[str]:
        return [payload["template"]["name"] for payload in self.sent if payload["type"] == "template"]


def _json(request: httpx.Request) -> dict[str, Any]:
    body: dict[str, Any] = httpx.Response(200, content=request.content).json()
    return body


def _transport(
    pool: Pool, meta: Meta, notice: HeldNotice | None, *, to: str = NUMBER, paying: bool = True
) -> Transport:
    http = httpx.AsyncClient(transport=httpx.MockTransport(meta.respond))
    client = WhatsAppClient(http, phone_number_id="123456789", graph_api_version="v23.0", token=BEARER)

    async def no_alert() -> None:
        return None

    return make_transport(
        client,
        pool,
        address_of=address_book(pool, {PERSON: to}, lambda _id: False),
        data_dir=Path("/nonexistent"),
        paid=PaidTemplates(CHANNEL, lambda: paying, notice),
        on_token_rejected=no_alert,
    )


def _notice(pool: Pool) -> HeldNotice:
    return HeldNotice(pool, {TEXT_ID, EXPENSE_ID}, TEMPLATE)


async def _queue(pool: Pool, text: str, *, rule_id: str = TEXT_ID, buttons: tuple[Button, ...] = ()) -> None:
    message = OutboundMessage(
        channel="whatsapp",
        recipient=PERSON,
        profile_id=PERSON,
        text=text,
        rule_id=rule_id,
        buttons=list(buttons),
    )
    async with pool.connection() as conn:
        await add(conn, "whatsapp", PERSON, message.model_dump(mode="json"))


async def _deliver(pool: Pool, transport: Transport) -> int:
    return await OutboxSender(pool, {"whatsapp": transport}).send_pending()


async def _wrote(pool: Pool, *, hours_ago: int) -> None:
    async with pool.connection() as conn:
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (PERSON,))
        await touch_window(conn, "whatsapp", PERSON, datetime.now(UTC) - timedelta(hours=hours_ago))


async def _held(pool: Pool) -> list[str]:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT body FROM k_held_messages WHERE profile_id = %s ORDER BY id", (PERSON,)
        )
        return [row[0] for row in await cur.fetchall()]


async def _queued(pool: Pool) -> list[dict[str, Any]]:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT payload_json FROM outbox WHERE \"to\" = %s AND state = 'pending' ORDER BY id", (PERSON,)
        )
        return [row[0] for row in await cur.fetchall()]


def _door() -> FrontDoor:
    services = KernelServices(
        DbSenders(), lambda _id: DEFAULT_CHANNEL, lambda _c, _s: False, "UTC", MenuSlot(), code_key=CODE_KEY
    )
    texts = LiveTexts([Catalog("AD-", {TEXT_ID: "Hola."})])
    expenses = Module("expenses", "gastos", "Gastos", (), "ga_", _unused, Catalog("GA-", {}))
    return FrontDoor(Registry.build((expenses,), frozenset()), timedelta(minutes=120), texts, services)


async def _unused(_ctx: ModuleContext, _message: InboundMessage) -> None:
    raise AssertionError("no message of these tests is the module's")


async def _writes(
    pool: Pool,
    *,
    channel: ChannelName = "whatsapp",
    text: str = "hola",
    button_id: str | None = None,
    role: SenderRole = "owner",
    minutes_ago: int = 0,
) -> bool:
    message = InboundMessage(
        channel=channel,
        external_id=f"held-{next(_ids)}",
        profile_id=PERSON,
        sender_role=role,
        text=text,
        button_id=button_id,
        received_at=datetime.now(UTC) - timedelta(minutes=minutes_ago),
    )
    async with pool.connection() as conn:
        return await _door()(conn, message)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Pool) -> AsyncIterator[None]:
    """Start each test with nothing held, queued or received for the test person."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM k_grants WHERE profile_id = %s", (PERSON,))
        await conn.execute("DELETE FROM k_held_messages")
        await conn.execute("DELETE FROM k_held_template")
        await conn.execute("DELETE FROM outbox")
        await conn.execute("DELETE FROM messages WHERE profile_id = %s", (PERSON,))
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (PERSON,))
    yield


async def test_closed_window_holds_the_message_and_sends_one_template(db_pool: Pool) -> None:
    """R-Q8: a second message is held too, with no second template."""
    meta = Meta()
    await _wrote(db_pool, hours_ago=25)
    await _queue(db_pool, "uno")
    await _queue(db_pool, "dos")

    await _deliver(db_pool, _transport(db_pool, meta, _notice(db_pool)))

    assert await _held(db_pool) == ["uno", "dos"]
    assert await _queued(db_pool) == []
    [notice] = meta.sent
    assert notice["template"] == {
        "name": "example_notices",
        "language": {"code": "es"},
        "components": [
            {
                "type": "button",
                "sub_type": "quick_reply",
                "index": "0",
                "parameters": [{"type": "payload", "payload": NOTICES_PRESS}],
            }
        ],
    }


async def test_while_paying_is_off_nothing_is_announced(db_pool: Pool) -> None:
    """E-D220: the message is held and no template goes out."""
    meta = Meta()
    await _queue(db_pool, "uno")

    await _deliver(db_pool, _transport(db_pool, meta, _notice(db_pool), paying=False))

    assert await _held(db_pool) == ["uno"]
    assert meta.sent == []


async def test_a_person_with_only_a_user_id_gets_the_notice_template(db_pool: Pool) -> None:
    """R-Q8, E-D214: the template goes to the user id as ``recipient``, and the message is kept."""
    meta = Meta()
    user_id = "PE.A000000000000000001"
    await _queue(db_pool, "uno")

    await _deliver(db_pool, _transport(db_pool, meta, _notice(db_pool), to=user_id))

    [notice] = meta.sent
    assert (notice["recipient"], "to" in notice) == (user_id, False)
    assert await _held(db_pool) == ["uno"]


async def test_a_refused_notice_still_holds_the_message(db_pool: Pool) -> None:
    """E-D220: a template Meta refuses falls back to the free path; the message is not lost."""
    meta = Meta()
    meta.answers = [httpx.Response(400, json={"error": {"code": 131062}})]
    await _queue(db_pool, "uno")

    await _deliver(db_pool, _transport(db_pool, meta, _notice(db_pool)))

    assert await _held(db_pool) == ["uno"]


async def test_a_server_error_on_the_notice_is_retried(db_pool: Pool) -> None:
    """R-Q8: the template is recorded only after Meta accepted it."""
    meta = Meta()
    meta.answers = [httpx.Response(500, json={})]
    await _queue(db_pool, "uno")
    transport = _transport(db_pool, meta, _notice(db_pool))

    await _deliver(db_pool, transport)
    assert await _held(db_pool) == []
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE outbox SET run_after = now()")
    await _deliver(db_pool, transport)

    assert meta.templates() == ["example_notices"]
    assert await _held(db_pool) == ["uno"]


@pytest.mark.parametrize(
    "inbound",
    [{"text": "hola"}, {"text": "", "button_id": NOTICES_PRESS}],
    ids=["the owner's plain message", "Ver avisos"],
)
async def test_the_next_message_releases_what_was_held_in_order(
    db_pool: Pool, inbound: dict[str, Any]
) -> None:
    """R-Q8: both come out oldest first, buttons kept; the press itself goes nowhere else."""
    meta = Meta()
    await _queue(db_pool, "uno", buttons=(Button(id="ad_si", title="Sí"),))
    await _queue(db_pool, "dos")
    await _deliver(db_pool, _transport(db_pool, meta, _notice(db_pool)))

    handled = await _writes(db_pool, **inbound)

    queued = await _queued(db_pool)
    assert [message["text"] for message in queued] == ["uno", "dos"]
    assert queued[0]["buttons"][0]["id"] == "ad_si"
    # A plain message is still capture's; the press is the kernel's own.
    assert handled is ("button_id" in inbound)


async def test_released_messages_need_a_new_template_after_the_window_closes(db_pool: Pool) -> None:
    """R-Q8: once the person wrote, the next closed window is announced again."""
    meta = Meta()
    transport = _transport(db_pool, meta, _notice(db_pool))
    await _queue(db_pool, "uno")
    await _deliver(db_pool, transport)
    await _writes(db_pool)
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM outbox WHERE state = 'pending'")
        # The person's message, a day and an hour ago, and the first notice before it.
        await conn.execute("UPDATE k_held_template SET sent_at = now() - interval '26 hours'")
    await _wrote(db_pool, hours_ago=25)
    await _queue(db_pool, "tres")

    await _deliver(db_pool, transport)

    assert meta.templates() == ["example_notices", "example_notices"]


async def test_telegram_message_releases_nothing(db_pool: Pool) -> None:
    """R-Q8: only a WhatsApp message opens the WhatsApp window."""
    await _queue(db_pool, "uno")
    await _deliver(db_pool, _transport(db_pool, Meta(), _notice(db_pool)))

    await _writes(db_pool, channel="telegram")

    assert await _queued(db_pool) == []


async def test_window_meta_calls_closed_holds_the_message(db_pool: Pool) -> None:
    """R-Q8: the window can close between queueing and sending."""
    meta = Meta()
    meta.answers = [httpx.Response(400, json={"error": {"code": 131047}})]
    await _wrote(db_pool, hours_ago=1)
    await _queue(db_pool, "uno")

    await _deliver(db_pool, _transport(db_pool, meta, _notice(db_pool)))

    assert await _held(db_pool) == ["uno"]
    assert meta.templates() == ["example_notices"]


async def test_message_is_sent_when_the_person_writes_while_it_is_being_held(db_pool: Pool) -> None:
    """R-Q8: their release has already run, so the sender's own release must pick it up."""

    class WritesMeanwhile(HeldNotice):
        async def due(self, recipient: str) -> bool:
            await _wrote(db_pool, hours_ago=0)
            return await super().due(recipient)

    meta = Meta()
    transport = _transport(db_pool, meta, WritesMeanwhile(db_pool, {TEXT_ID}, TEMPLATE))
    await _queue(db_pool, "uno")

    await _deliver(db_pool, transport)
    await _deliver(db_pool, transport)

    assert [payload["type"] for payload in meta.sent] == ["template", "text"]


async def test_open_window_sends_the_message_as_before(db_pool: Pool) -> None:
    """R-Q8: nothing is held inside the window."""
    meta = Meta()
    await _wrote(db_pool, hours_ago=1)
    await _queue(db_pool, "uno")

    assert await _deliver(db_pool, _transport(db_pool, meta, _notice(db_pool))) == 1

    assert await _held(db_pool) == []


async def test_capture_message_keeps_its_own_template(db_pool: Pool) -> None:
    """BR-S04: a ``BR-`` message is not a module's and takes its own paid template."""
    meta = Meta()
    await _queue(db_pool, "falta", rule_id="BR-F07")

    await _deliver(db_pool, _transport(db_pool, meta, _notice(db_pool)))

    assert meta.templates() == ["manual_required"]
    assert await _held(db_pool) == []


async def test_without_a_notice_template_a_module_message_is_held(db_pool: Pool) -> None:
    """E-D220: no notice template configured, nothing announced and nothing lost."""
    meta = Meta()
    await _queue(db_pool, "uno")

    await _deliver(db_pool, _transport(db_pool, meta, None))

    assert await _held(db_pool) == ["uno"]
    assert meta.sent == []


async def _hold_both(pool: Pool) -> None:
    await _queue(pool, "gasto", rule_id=EXPENSE_ID)
    await _queue(pool, "cobertura", rule_id=TEXT_ID)
    await _deliver(pool, _transport(pool, Meta(), _notice(pool)))


async def test_a_lost_area_drops_its_held_messages_and_keeps_the_rest(db_pool: Pool) -> None:
    """R-Q8: a revoked grant's message is dead, an ``admin`` text still goes out."""
    await _hold_both(db_pool)

    await _writes(db_pool, role="sender")

    assert [message["text"] for message in await _queued(db_pool)] == ["cobertura"]
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT o.state, o.last_error, h.released_at IS NOT NULL FROM k_held_messages h "
            "JOIN outbox o ON o.id = h.outbox_id WHERE h.rule_id = %s",
            (EXPENSE_ID,),
        )
        assert await cur.fetchall() == [("dead", "area no longer held", True)]


@pytest.mark.parametrize("covering", [False, True], ids=["own grant", "cover grant"])
async def test_a_held_area_releases_its_messages(db_pool: Pool, covering: bool) -> None:
    """R-Q8, R-K11: an own grant and a cover both count, oldest first."""
    async with db_pool.connection() as conn:
        now = datetime.now(UTC) - timedelta(minutes=1)
        if covering:
            cover = store.Cover(PERSON, "p-away", frozenset({"gastos"}), now + timedelta(days=1))
            await store.add_cover(conn, cover, "p-owner", now)
        else:
            await store.grant(conn, PERSON, "gastos", "p-owner", now)
    await _hold_both(db_pool)

    await _writes(db_pool, role="sender")

    assert [message["text"] for message in await _queued(db_pool)] == ["gasto", "cobertura"]


async def test_the_owner_gets_every_held_message_without_grants(db_pool: Pool) -> None:
    """R-Q8: the owner holds every area."""
    await _hold_both(db_pool)

    await _writes(db_pool)

    assert [message["text"] for message in await _queued(db_pool)] == ["gasto", "cobertura"]


@pytest.mark.parametrize(
    ("button_id", "role", "granted", "released"),
    [
        ("k_pend:ventas", "sender", (), False),
        ("k_pend:ventas,compras", "sender", ("compras",), False),
        ("k_pend:ventas", "sender", ("ventas",), True),
        ("k_pend:ventas", "sender", ("ventas", "compras"), True),
        ("k_pend:ventas,admin", "admin", (), True),
        ("k_pend:admin", "sender", ("ventas",), False),
        ("k_pend:ventas,admin", "sender", ("ventas",), False),
        ("k_pend", "owner", (), False),
    ],
    ids=[
        "area lost",
        "one of two lost",
        "kept",
        "one gained",
        "still admin",
        "no longer admin",
        "demoted, area kept",
        "bare",
    ],
)
async def test_a_held_summary_needs_what_it_speaks_of(
    db_pool: Pool, button_id: str, role: SenderRole, granted: tuple[str, ...], released: bool
) -> None:
    """R-Q8, E-D276: a held daily summary does not reach someone who lost what it speaks of."""
    press = Button(id=button_id, title="Ver pendientes")
    await _queue(db_pool, "Resumen", rule_id=SUMMARY_TEXT, buttons=(press,))
    await _queue(db_pool, "Gasto", rule_id=EXPENSE_ID)
    await _deliver(db_pool, _transport(db_pool, Meta(), _notice(db_pool)))
    async with db_pool.connection() as conn:
        for area in granted:
            await store.grant(conn, PERSON, area, "p-owner", datetime.now(UTC) - timedelta(minutes=1))

    await _writes(db_pool, role=role)

    texts = [message["text"] for message in await _queued(db_pool)]
    assert ("Resumen" in texts) is released
    assert ("Gasto" in texts) is (role != "sender")


async def test_a_cover_that_ended_before_a_late_message_arrived_counts_for_nothing(db_pool: Pool) -> None:
    """R-Q8, E-D277: areas are read when the release runs, not at the message's own time."""
    now = datetime.now(UTC)
    async with db_pool.connection() as conn:
        cover = store.Cover(PERSON, "p-away", frozenset({"gastos"}), now - timedelta(minutes=5))
        await store.add_cover(conn, cover, "p-owner", now - timedelta(days=1))
    await _hold_both(db_pool)

    await _writes(db_pool, role="sender", minutes_ago=10)

    assert [message["text"] for message in await _queued(db_pool)] == ["cobertura"]
