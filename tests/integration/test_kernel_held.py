"""R-Q8: module messages held outside WhatsApp's window, against real Postgres and a mock Meta."""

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

from invoicebot.channels.base import Button, ChannelName, InboundMessage, OutboundMessage
from invoicebot.channels.whatsapp.client import WhatsAppClient, WhatsAppError
from invoicebot.channels.whatsapp.transport import Window, address_book, holding_transport, make_transport
from invoicebot.config.models import ChannelTemplates, WhatsAppChannel
from invoicebot.kernel.config import NoticeTemplate
from invoicebot.kernel.context import DEFAULT_CHANNEL, KernelServices
from invoicebot.kernel.front_door import FrontDoor
from invoicebot.kernel.held import NOTICES_PRESS, HeldMessages
from invoicebot.kernel.menu import MenuSlot
from invoicebot.kernel.people import DbSenders
from invoicebot.kernel.registry import Registry
from invoicebot.kernel.texts import Catalog, LiveTexts
from invoicebot.queue.outbox import OutboxRow, PermanentSendError, Transport
from invoicebot.store.db import Pool
from invoicebot.store.invoices import touch_window

pytestmark = pytest.mark.asyncio(loop_scope="session")

PERSON = "p-held"
NUMBER = "51999999999"
BEARER = "synthetic-bearer-value"
TEXT_ID = "AD-901"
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


def _transport(pool: Pool, meta: Meta, holder: HeldMessages | None, *, to: str = NUMBER) -> Transport:
    http = httpx.AsyncClient(transport=httpx.MockTransport(meta.respond))
    client = WhatsAppClient(http, phone_number_id="123456789", graph_api_version="v23.0", token=BEARER)

    async def no_alert() -> None:
        return None

    address_of = address_book(pool, {PERSON: to}, lambda _id: False)
    inner = make_transport(
        client,
        pool,
        address_of=address_of,
        data_dir=Path("/nonexistent"),
        channel=CHANNEL,
        on_token_rejected=no_alert,
    )
    if holder is None:
        return inner
    return holding_transport(inner, client, holder, address_of=address_of, on_token_rejected=no_alert)


def _holder(pool: Pool) -> HeldMessages:
    return HeldMessages(pool, {TEXT_ID}, TEMPLATE)


def _row(text: str, *, rule_id: str = TEXT_ID, buttons: tuple[Button, ...] = ()) -> OutboxRow:
    message = OutboundMessage(
        channel="whatsapp",
        recipient=PERSON,
        profile_id=PERSON,
        text=text,
        rule_id=rule_id,
        buttons=list(buttons),
    )
    return OutboxRow(
        id=next(_ids),
        channel="whatsapp",
        to=PERSON,
        payload=message.model_dump(mode="json"),
        template=None,
        attempts=0,
        state="pending",
    )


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
        cur = await conn.execute('SELECT payload_json FROM outbox WHERE "to" = %s ORDER BY id', (PERSON,))
        return [row[0] for row in await cur.fetchall()]


def _door() -> FrontDoor:
    services = KernelServices(
        DbSenders(), lambda _id: DEFAULT_CHANNEL, lambda _c, _s: False, "UTC", MenuSlot(), code_key=CODE_KEY
    )
    texts = LiveTexts([Catalog("AD-", {TEXT_ID: "Hola."})])
    return FrontDoor(Registry.build((), frozenset()), timedelta(minutes=120), texts, services)


async def _writes(
    pool: Pool, *, channel: ChannelName = "whatsapp", text: str = "hola", button_id: str | None = None
) -> bool:
    message = InboundMessage(
        channel=channel,
        external_id=f"held-{next(_ids)}",
        profile_id=PERSON,
        sender_role="owner",
        text=text,
        button_id=button_id,
        received_at=datetime.now(UTC),
    )
    async with pool.connection() as conn:
        return await _door()(conn, message)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Pool) -> AsyncIterator[None]:
    """Start each test with nothing held, queued or received for the test person."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM k_held_messages")
        await conn.execute("DELETE FROM k_held_template")
        await conn.execute('DELETE FROM outbox WHERE "to" = %s', (PERSON,))
        await conn.execute("DELETE FROM messages WHERE profile_id = %s", (PERSON,))
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (PERSON,))
    yield


async def test_closed_window_holds_the_message_and_sends_one_template(db_pool: Pool) -> None:
    """R-Q8: a second message is held too, with no second template."""
    meta = Meta()
    transport = _transport(db_pool, meta, _holder(db_pool))
    await _wrote(db_pool, hours_ago=25)

    assert await transport(_row("uno")) is None
    assert await transport(_row("dos")) is None

    assert await _held(db_pool) == ["uno", "dos"]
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


async def test_a_person_with_only_a_user_id_gets_the_notice_template(db_pool: Pool) -> None:
    """R-Q8, E-D214: the template goes to the user id as ``recipient``, and the message is kept."""
    meta = Meta()
    user_id = "PE.A000000000000000001"

    await _transport(db_pool, meta, _holder(db_pool), to=user_id)(_row("uno"))

    [notice] = meta.sent
    assert (notice["recipient"], "to" in notice) == (user_id, False)
    assert await _held(db_pool) == ["uno"]


async def test_failed_template_is_sent_by_the_retry_and_holds_once(db_pool: Pool) -> None:
    """R-Q8: the template is recorded only after Meta accepted it."""
    meta = Meta()
    meta.answers = [httpx.Response(500, json={})]
    transport = _transport(db_pool, meta, _holder(db_pool))
    row = _row("uno")

    with pytest.raises(WhatsAppError):
        await transport(row)
    await transport(row)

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
    transport = _transport(db_pool, meta, _holder(db_pool))
    first = _row("uno", buttons=(Button(id="ad_si", title="Sí"),))
    await transport(first)
    await transport(_row("dos"))

    handled = await _writes(db_pool, **inbound)

    queued = await _queued(db_pool)
    assert [message["text"] for message in queued] == ["uno", "dos"]
    assert queued[0]["buttons"][0]["id"] == "ad_si"
    # A plain message is still capture's; the press is the kernel's own.
    assert handled is ("button_id" in inbound)
    assert await transport(first) is None
    assert len(meta.sent) == 1


async def test_released_messages_need_a_new_template_after_the_window_closes(db_pool: Pool) -> None:
    """R-Q8: once the person wrote, the next closed window is announced again."""
    meta = Meta()
    transport = _transport(db_pool, meta, _holder(db_pool))
    await transport(_row("uno"))
    await _writes(db_pool)
    await _wrote(db_pool, hours_ago=25)

    await transport(_row("tres"))

    assert meta.templates() == ["example_notices", "example_notices"]


async def test_telegram_message_releases_nothing(db_pool: Pool) -> None:
    """R-Q8: only a WhatsApp message opens the WhatsApp window."""
    transport = _transport(db_pool, Meta(), _holder(db_pool))
    await transport(_row("uno"))

    await _writes(db_pool, channel="telegram")

    assert await _queued(db_pool) == []


async def test_window_meta_calls_closed_holds_the_message(db_pool: Pool) -> None:
    """R-Q8: the window can close between queueing and sending."""
    meta = Meta()
    meta.answers = [httpx.Response(400, json={"error": {"code": 131047}})]
    await _wrote(db_pool, hours_ago=1)

    await _transport(db_pool, meta, _holder(db_pool))(_row("uno"))

    assert await _held(db_pool) == ["uno"]
    assert meta.templates() == ["example_notices"]


async def test_message_is_sent_when_the_person_writes_while_it_is_being_held(db_pool: Pool) -> None:
    """R-Q8: their release has already run, so holding it would leave it stuck."""

    class WritesMeanwhile(HeldMessages):
        async def window(self, recipient: str) -> Window:
            seen = await super().window(recipient)
            await _wrote(db_pool, hours_ago=0)
            return seen

    meta = Meta()

    await _transport(db_pool, meta, WritesMeanwhile(db_pool, {TEXT_ID}, TEMPLATE))(_row("uno"))

    assert [payload["type"] for payload in meta.sent] == ["text"]
    assert await _held(db_pool) == []


async def test_open_window_sends_the_message_as_before(db_pool: Pool) -> None:
    """R-Q8: nothing is held inside the window."""
    meta = Meta()
    await _wrote(db_pool, hours_ago=1)

    assert await _transport(db_pool, meta, _holder(db_pool))(_row("uno")) == "wamid.X"

    assert await _held(db_pool) == []


async def test_capture_message_keeps_its_own_template(db_pool: Pool) -> None:
    """BR-S04: a ``BR-`` message is not a module's and takes the old path."""
    meta = Meta()

    await _transport(db_pool, meta, _holder(db_pool))(_row("falta", rule_id="BR-F07"))

    assert meta.templates() == ["manual_required"]
    assert await _held(db_pool) == []


async def test_without_a_notice_template_a_module_message_fails(db_pool: Pool) -> None:
    """R-Q8: no template configured, no holding."""
    with pytest.raises(PermanentSendError):
        await _transport(db_pool, Meta(), None)(_row("uno"))
