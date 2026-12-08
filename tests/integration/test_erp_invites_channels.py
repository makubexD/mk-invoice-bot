"""Admin invites end to end on Telegram and WhatsApp, against real Postgres (R-K18, R-K19, E-D010 to E-D012).

The admin talks through real Bot API updates and Meta payloads (the payload helpers of
``test_conversation_channels``) into ``persist`` with the ERP front door; replies go through the
outbox sender into a :class:`FakeChannel`. An invite link is redeemed through the real Telegram
webhook route, with the Bot API behind ``httpx.MockTransport``.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import httpx
import pytest
import pytest_asyncio
from code_key import CODE_KEY
from fastapi import FastAPI
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool
from test_conversation_channels import _Identity, _telegram_update, _whatsapp_payload
from test_telegram_webhook import (
    HASH_KEY,
    STRONG_WEBHOOK_KEY,
    _body,
    _Bot,
    _bot,
    _post,
    _text_update,
    _unknown_user_id,
)

from invoicebot.api.intake_route import IntakeDeps, persist
from invoicebot.channels.base import InboundMessage, OutboundMessage
from invoicebot.channels.fake import FakeChannel
from invoicebot.channels.profiles import ProfileIndex
from invoicebot.channels.telegram.client import TELEGRAM_SECRETS
from invoicebot.channels.telegram.parse import parse_update
from invoicebot.channels.whatsapp.parse import parse_webhook
from invoicebot.config.loader import load_config
from invoicebot.config.models import Config, MediaMaxBytes, TelegramChannel
from invoicebot.kernel import store
from invoicebot.kernel.people import INVITE_ALPHABET, INVITE_CODE_LENGTH, INVITE_PATTERN
from invoicebot.kernel.texts_es import KERNEL
from invoicebot.kernel.wiring import ErpWiring, erp_wiring
from invoicebot.modules import AVAILABLE
from invoicebot.modules.admin.handler import INVITE_NUMBER_STEP
from invoicebot.pipeline.handlers import MEGABYTE
from invoicebot.pipeline.intake import NO_ROLES, IntakeSettings
from invoicebot.queue.outbox import OutboxSender
from invoicebot.secrets import SecretStore
from invoicebot.wiring.channels import CHANNEL_SECRETS
from invoicebot.wiring.telegram import TelegramBuilder

pytestmark = pytest.mark.asyncio(loop_scope="session")

type Channel = Literal["telegram", "whatsapp"]
type Pool = AsyncConnectionPool[AsyncConnection[Any]]

CHANNELS: tuple[Channel, ...] = ("telegram", "whatsapp")
EXAMPLE_CONFIG = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
OWNER = "yo"
#: The admin's synthetic channel ids; the WhatsApp number is the owner's, which an invite may not reuse.
ADMIN = _Identity(profile_id=OWNER, whatsapp="51999999999", telegram=100000001)
BOT_USERNAME = "EjemploBot"
INVITED_NAME = "Luis Ejemplo"
#: The number typed with spaces and a plus sign, and its normalised digits (E-D010).
TYPED_NUMBER = "+51 987 654 321"
NORMAL_NUMBER = "51987654321"
FIRST_PERSON = "p-1"
MAX_QUEUED = 10
MEDIA_MAX_BYTES = MediaMaxBytes(image=10 * MEGABYTE, pdf=10 * MEGABYTE, xml=MEGABYTE, zip=10 * MEGABYTE)
TIMEZONE = "America/Lima"
LINK_PATTERN = re.compile(
    rf"https://t\.me/{BOT_USERNAME}\?start=inv-([{INVITE_ALPHABET}]{{{INVITE_CODE_LENGTH}}})$"
)
#: What a database person with the areas of these tests is told about a message that is no command (R-K21).
#: Only ``admin`` is enabled, so a person's business areas have no commands yet (R-K21).
DB_PERSON_ANSWER = "K-009"


def _config() -> Config:
    """Return the example config with the owner as its only profile and Telegram switched on."""
    cfg = load_config(EXAMPLE_CONFIG)
    owner = cfg.profiles[OWNER].model_copy(
        update={"whatsapp": ADMIN.whatsapp, "telegram_user_id": ADMIN.telegram}
    )
    channels = [
        channel.model_copy(update={"enabled": True}) if isinstance(channel, TelegramChannel) else channel
        for channel in cfg.channels
    ]
    return cfg.model_copy(update={"profiles": {OWNER: owner}, "channels": channels})


@dataclass
class _World:
    """One channel's admin, the real webhook route for invite links and the rows both leave behind."""

    channel: Channel
    cfg: Config
    pool: Pool
    erp: ErpWiring
    deps: IntakeDeps
    webhook: httpx.AsyncClient
    bot: _Bot
    fake: FakeChannel = field(default_factory=FakeChannel)

    def _index(self) -> ProfileIndex:
        """Return the sender index with the database people the front door knows."""
        return ProfileIndex.from_config(self.cfg, fallback=self.erp.services.db_senders.resolve)

    def inbound(
        self, channel: Channel, identity: _Identity, text: str, button_id: str | None
    ) -> InboundMessage:
        """Return the canonical message ``channel`` parses from one text or press by ``identity``."""
        received_at = datetime.now(UTC)
        if channel == "whatsapp":
            parsed = parse_webhook(
                _whatsapp_payload(identity, received_at, text=text, photo=False, button_id=button_id),
                self._index(),
                owner_profile=OWNER,
                admin_profiles=frozenset(),
                sender_hash_key=HASH_KEY,
            )
        else:
            parsed = parse_update(
                _telegram_update(identity, received_at, text=text, photo=False, button_id=button_id),
                self._index(),
                owner_profile=OWNER,
                admin_profiles=frozenset(),
                sender_hash_key=HASH_KEY,
                now=received_at,
            )
        assert len(parsed.messages) == 1
        return parsed.messages[0]

    async def send(self, *, text: str = "", button_id: str | None = None) -> OutboundMessage:
        """Deliver one admin message and return the single reply it produced."""
        before = len(self.fake.sent)
        await persist(self.deps, [self.inbound(self.channel, ADMIN, text, button_id)])
        sender = OutboxSender(
            self.pool, {"telegram": self.fake.transport(), "whatsapp": self.fake.transport()}
        )
        assert await sender.send_pending() == 1
        assert len(self.fake.sent) == before + 1
        return self.fake.sent[-1]

    async def press(self, reply: OutboundMessage, title: str) -> OutboundMessage:
        """Press the button of ``reply`` titled ``title``."""
        [button] = [b for b in reply.buttons if b.title == title]
        return await self.send(button_id=button.id)

    async def to_channel_question(self) -> OutboundMessage:
        """Run /admin, Personas, Invitar, the name, Ventas and Compras, then Listo; return AD-011."""
        menu = await self.send(text="/admin")
        people = await self.press(menu, "Personas")
        asked_name = await self.press(people, "Invitar")
        assert asked_name.rule_id == "AD-008"
        areas = await self.send(text=INVITED_NAME)
        assert areas.rule_id == "AD-009"
        areas = await self.press(areas, "Ventas")
        areas = await self.press(areas, "Compras")
        question = await self.press(areas, "Listo")
        assert question.rule_id == "AD-011"
        return question

    async def invite_link_code(self) -> str:
        """Run the whole Telegram invite and return the code of the AD-012 link."""
        link = await self.press(await self.to_channel_question(), "Telegram")
        assert link.rule_id == "AD-012"
        found = LINK_PATTERN.search(link.text)
        assert found is not None
        return found.group(1)

    async def start_as(self, user_id: int, code: str) -> httpx.Response:
        """POST an unknown Telegram user's ``/start inv-<code>`` to the real webhook route."""
        update = _text_update(user_id, message_id=user_id % 1_000_000)
        update["message"]["text"] = f"/start inv-{code}"
        update["message"]["date"] = int(datetime.now(UTC).timestamp())
        return await _post(self.webhook, _body(update), secret=STRONG_WEBHOOK_KEY)

    async def message_as_person(self, identity: _Identity, channel: Channel) -> None:
        """Deliver one plain message from a database person's address, as that channel's parser sees it."""
        await persist(self.deps, [self.inbound(channel, identity, "hola", None)])

    async def outbox(self, rule_id: str) -> list[str]:
        """Return the recipients of every outbox row with ``rule_id``, in queue order."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                """SELECT "to" FROM outbox WHERE payload_json->>'rule_id' = %s ORDER BY id""", (rule_id,)
            )
            return [row[0] for row in await cur.fetchall()]

    async def rule_ids_to(self, profile_id: str) -> list[str]:
        """Return the rule ids of every outbox row queued to ``profile_id``, in queue order."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                """SELECT payload_json->>'rule_id' FROM outbox WHERE "to" = %s ORDER BY id""", (profile_id,)
            )
            return [row[0] for row in await cur.fetchall()]

    def refusals(self) -> list[dict[str, Any]]:
        """Return the K-003 messages the bot sent straight to a refused user."""
        return [
            payload
            for method, payload in self.bot.calls
            if method == "sendMessage" and payload["text"] == KERNEL.text("K-003")
        ]


@pytest.fixture(params=CHANNELS)
def channel(request: pytest.FixtureRequest) -> Channel:
    """Run each test once per admin channel."""
    value: Channel = request.param
    return value


@pytest.fixture
def bot_username(request: pytest.FixtureRequest) -> str | None:
    """The bot's Telegram username in ``erp.yaml``; a test overrides it with an indirect parametrize."""
    value: str | None = getattr(request, "param", BOT_USERNAME)
    return value


async def _clean(pool: Pool) -> None:
    """Remove the kernel rows, outbox and windows these tests leave, and restart the person numbers."""
    async with pool.connection() as conn:
        for table in ("outbox", "k_grants", "k_audit", "k_focus", "k_invites", "k_people"):
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed table names
        await conn.execute("DELETE FROM messages WHERE profile_id ~ '^p-[0-9]+$'")
        await conn.execute("DELETE FROM channel_windows WHERE recipient = ANY(%s)", ([OWNER, FIRST_PERSON],))
        await conn.execute("ALTER SEQUENCE k_person_seq RESTART")


@pytest_asyncio.fixture(loop_scope="session")
async def world(
    channel: Channel, bot_username: str | None, db_pool: Pool, tmp_path: Path
) -> AsyncIterator[_World]:
    """Build the front door with ``enabled: [admin]`` and the Telegram webhook route over clean tables."""
    await _clean(db_pool)
    cfg = _config()
    username_line = "" if bot_username is None else f"telegram_bot_username: {bot_username}\n"
    (tmp_path / "erp.yaml").write_text(f"enabled: [admin]\n{username_line}", encoding="utf-8")
    erp = await erp_wiring(db_pool, tmp_path, cfg, AVAILABLE, code_key=CODE_KEY)
    assert erp is not None
    settings = IntakeSettings(
        max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE, roles=NO_ROLES
    )
    deps = IntakeDeps(pool=db_pool, intake=settings, front_door=erp.front_door)
    senders = erp.services.db_senders
    builder = TelegramBuilder(
        tmp_path,
        sender_fallback=senders.resolve,
        extra_addresses=senders.telegram_ids,
        invite_pattern=INVITE_PATTERN,
        erp=erp,
    )
    store = SecretStore(
        {
            **dict.fromkeys(TELEGRAM_SECRETS | CHANNEL_SECRETS, HASH_KEY),
            "telegram_webhook_secret": STRONG_WEBHOOK_KEY,
        }
    )
    bot = _bot()
    async with AsyncExitStack() as stack:
        bot_http = await stack.enter_async_context(
            httpx.AsyncClient(transport=httpx.MockTransport(bot.handler))
        )
        wiring = builder(cfg, store, bot_http, deps)
        assert wiring is not None
        assert wiring.router is not None
        app = FastAPI()
        app.include_router(wiring.router)
        webhook = await stack.enter_async_context(
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        )
        yield _World(channel, cfg, db_pool, erp, deps, webhook, bot)
    await _clean(db_pool)


async def test_invite_by_telegram_gives_one_link_with_a_code(world: _World) -> None:
    """R-K18, E-D012: Listo then Telegram stores one AD-012 row with the t.me link and an 8-character code."""
    code = await world.invite_link_code()

    assert len(code) == INVITE_CODE_LENGTH == 8
    assert await world.rule_ids_to(OWNER) == [
        "AD-001",
        "AD-002",
        "AD-008",
        "AD-009",
        "AD-009",
        "AD-009",
        "AD-011",
        "AD-012",
    ]
    assert len(await world.outbox("AD-012")) == 1


async def test_invite_link_redeemed_by_an_unknown_user_makes_p1(world: _World) -> None:
    """R-K19, E-D011: the link gives K-008 to p-1 and AD-017 to the admin; p-1 then reaches the front door."""
    code = await world.invite_link_code()
    user_id = _unknown_user_id()

    response = await world.start_as(user_id, code)

    assert response.status_code == 200
    assert await world.outbox("K-008") == [FIRST_PERSON]
    assert await world.outbox("AD-017") == [OWNER]

    person = _Identity(profile_id=FIRST_PERSON, whatsapp="", telegram=user_id)
    await world.message_as_person(person, "telegram")

    answers = await world.rule_ids_to(FIRST_PERSON)
    assert answers[0] == "K-008"
    assert len(answers) == 2
    assert answers[1] == DB_PERSON_ANSWER


async def test_same_link_from_another_unknown_user_is_refused_once(world: _World) -> None:
    """R-K19, E-D011: once the link is used, another user gets one K-003 via the client, a retry nothing."""
    code = await world.invite_link_code()
    assert (await world.start_as(_unknown_user_id(), code)).status_code == 200
    other = _unknown_user_id()

    first = await world.start_as(other, code)
    second = await world.start_as(other, code)

    assert first.status_code == second.status_code == 200
    assert [call["chat_id"] for call in world.refusals()] == [other]
    assert await world.outbox("K-008") == [FIRST_PERSON]


async def test_done_without_an_area_asks_again(world: _World) -> None:
    """R-K18: Listo with no area chosen replies AD-010."""
    menu = await world.send(text="/admin")
    people = await world.press(menu, "Personas")
    await world.press(people, "Invitar")
    areas = await world.send(text=INVITED_NAME)

    reply = await world.press(areas, "Listo")

    assert reply.rule_id == "AD-010"


async def test_invite_by_whatsapp_number_adds_the_person_at_once(world: _World) -> None:
    """E-D010: AD-013, then abc AD-014, the owner's number AD-015, a free number AD-016, and p-1 writes."""
    asked = await world.press(await world.to_channel_question(), "WhatsApp")
    assert asked.rule_id == "AD-013"

    assert (await world.send(text="abc")).rule_id == "AD-014"
    assert (await world.send(text=ADMIN.whatsapp)).rule_id == "AD-015"
    added = await world.send(text=TYPED_NUMBER)
    assert added.rule_id == "AD-016"

    person = _Identity(profile_id=FIRST_PERSON, whatsapp=NORMAL_NUMBER, telegram=0)
    await world.message_as_person(person, "whatsapp")
    answers = await world.rule_ids_to(FIRST_PERSON)
    assert len(answers) == 1
    assert answers[0] == DB_PERSON_ANSWER


async def test_invite_by_whatsapp_refuses_an_inactive_persons_number(world: _World) -> None:
    """R-K22: a number an inactive database person holds answers AD-015 and adds nobody."""
    async with world.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_people (profile_id, display_name, source, active, created_at, whatsapp)"
            " VALUES ('p-90', 'Antes Ejemplo', 'db', false, now(), %s)",
            (NORMAL_NUMBER,),
        )
    await world.press(await world.to_channel_question(), "WhatsApp")

    assert (await world.send(text=TYPED_NUMBER)).rule_id == "AD-015"


async def test_a_number_taken_after_the_check_answers_ad015(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-K22: another admin's insert wins the race: AD-015, nothing added, and the focus is kept."""

    async def _not_taken_yet(conn: AsyncConnection[Any], number: str) -> bool:
        return False

    async with world.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_people (profile_id, display_name, source, active, created_at, whatsapp)"
            " VALUES ('p-90', 'Otra Ejemplo', 'db', true, now(), %s)",
            (NORMAL_NUMBER,),
        )
    monkeypatch.setattr(store, "whatsapp_taken", _not_taken_yet)
    await world.press(await world.to_channel_question(), "WhatsApp")

    assert (await world.send(text=TYPED_NUMBER)).rule_id == "AD-015"

    async with world.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT (SELECT count(*) FROM k_people WHERE source = 'db'), (SELECT count(*) FROM k_grants),"
            " (SELECT count(*) FROM k_audit WHERE action = 'person_added')"
        )
        assert await cur.fetchone() == (1, 0, 0)
        focus = await store.get_focus(conn, OWNER)
    assert focus is not None
    assert focus.step == INVITE_NUMBER_STEP


async def test_a_person_id_clash_is_not_reported_as_a_taken_number(
    world: _World, caplog: pytest.LogCaptureFixture
) -> None:
    """R-K14, R-K19: a clash on the next p-<n> id leaves the handler: K-001, no AD-015, nobody added."""
    async with world.pool.connection() as conn:
        # _clean restarts the sequence, so FIRST_PERSON is the id the invite gets next.
        await conn.execute(
            "INSERT INTO k_people (profile_id, display_name, source, active, created_at)"
            " VALUES (%s, 'Manual Ejemplo', 'db', true, now())",
            (FIRST_PERSON,),
        )
    await world.press(await world.to_channel_question(), "WhatsApp")

    reply = await world.send(text=TYPED_NUMBER)

    assert reply.rule_id == "K-001"
    assert [getattr(r, "error_type", None) for r in caplog.records if r.levelname == "ERROR"] == [
        "UniqueViolation"
    ]
    assert await world.outbox("AD-015") == []
    assert world.erp.services.db_senders.resolve("whatsapp", NORMAL_NUMBER) is None


@pytest.mark.parametrize("bot_username", [None], indirect=True)
async def test_without_a_bot_username_only_whatsapp_is_offered(world: _World) -> None:
    """E-D012: with no telegram_bot_username, AD-011 offers only the WhatsApp button."""
    question = await world.to_channel_question()

    assert [button.title for button in question.buttons] == ["WhatsApp"]


async def test_the_invite_area_choice_lists_gastos_after_embarques(world: _World) -> None:
    """R-G1, R-K22: the invite's area buttons end Ventas, Compras, Embarques, Gastos."""
    menu = await world.send(text="/admin")
    people = await world.press(menu, "Personas")
    await world.press(people, "Invitar")

    areas = await world.send(text=INVITED_NAME)

    titles = [b.title for b in areas.buttons]
    assert titles[titles.index("Embarques") + 1] == "Gastos"


async def test_an_invite_for_gastos_gives_the_new_person_gastos(world: _World) -> None:
    """R-G1, R-K22: an invite that chose only Gastos, added by number, leaves p-1 holding {"gastos"}."""
    menu = await world.send(text="/admin")
    people = await world.press(menu, "Personas")
    await world.press(people, "Invitar")
    areas = await world.press(await world.send(text=INVITED_NAME), "Gastos")
    asked = await world.press(await world.press(areas, "Listo"), "WhatsApp")
    assert asked.rule_id == "AD-013"
    assert (await world.send(text=TYPED_NUMBER)).rule_id == "AD-016"

    async with world.pool.connection() as conn:
        assert await store.own_areas(conn, FIRST_PERSON) == frozenset({"gastos"})
