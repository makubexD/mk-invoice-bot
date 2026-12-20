"""Admin invites end to end on Telegram and WhatsApp, against real Postgres (R-K18, R-K19, E-D010 to E-D012).

The admin talks through real Bot API updates and Meta payloads (the payload helpers of
``test_conversation_channels``) into ``persist`` with the ERP front door; replies go through the
outbox sender into a :class:`FakeChannel`. An invite link is redeemed through the real Telegram
webhook route, with the Bot API behind ``httpx.MockTransport``.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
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
from invoicebot.kernel.access import Roles
from invoicebot.kernel.invites import may_link_telegram
from invoicebot.kernel.people import (
    INVITE_ALPHABET,
    INVITE_CODE_LENGTH,
    INVITE_PATTERN,
    hash_code,
    telegram_link_text,
)
from invoicebot.kernel.registry import AREAS, Catalog, MenuEntry, Module, ModuleContext
from invoicebot.kernel.texts_es import KERNEL
from invoicebot.kernel.wiring import ErpWiring, ModuleFactory, erp_wiring
from invoicebot.modules import AVAILABLE
from invoicebot.modules.admin import person_channels
from invoicebot.modules.admin.handler import PICK_PREFIX, TELEGRAM_LINK_PREFIX
from invoicebot.modules.admin.invite_number import NUMBER_STEP as INVITE_NUMBER_STEP
from invoicebot.modules.admin.limits import tag_of
from invoicebot.modules.admin.texts_es import ADMIN_CATALOG
from invoicebot.pipeline.handlers import MEGABYTE
from invoicebot.pipeline.intake import NO_ROLES, IntakeSettings
from invoicebot.queue.outbox import OutboxSender
from invoicebot.secrets import SecretStore
from invoicebot.store.whatsapp_ids import Binding, bind
from invoicebot.wiring import telegram as telegram_wiring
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


class _Recorder:
    """The fake ``ventas`` module's handler: it records each command it is given."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def __call__(self, ctx: ModuleContext, msg: InboundMessage) -> None:
        self.calls.append(msg.text)


def _ventas_factory(recorder: _Recorder) -> ModuleFactory:
    """Return the factory of a fake ``ventas`` module whose handler is ``recorder``."""

    def build(erp: Any, roles: Any, deps: Any) -> Module:
        entry = MenuEntry("ventas", "Ventas")
        return Module("ventas", "ventas", "Ventas", (entry,), "ve_", recorder, Catalog("VE-", {}))

    return build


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
    recorder: _Recorder = field(default_factory=_Recorder)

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

    async def send(
        self, *, text: str = "", button_id: str | None = None, identity: _Identity = ADMIN
    ) -> OutboundMessage:
        """Deliver one admin message and return the single reply it produced."""
        before = len(self.fake.sent)
        await persist(self.deps, [self.inbound(self.channel, identity, text, button_id)])
        sender = OutboxSender(
            self.pool, {"telegram": self.fake.transport(), "whatsapp": self.fake.transport()}
        )
        assert await sender.send_pending() == 1
        assert len(self.fake.sent) == before + 1
        return self.fake.sent[-1]

    async def press(
        self, reply: OutboundMessage, title: str, *, identity: _Identity = ADMIN
    ) -> OutboundMessage:
        """Press the button of ``reply`` titled ``title``."""
        [button] = [b for b in reply.buttons if b.title == title]
        return await self.send(button_id=button.id, identity=identity)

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
        for table in (
            "outbox",
            "k_grants",
            "k_audit",
            "k_focus",
            "k_invites",
            "k_people",
            "whatsapp_user_ids",
        ):
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed table names
        await conn.execute("DELETE FROM messages WHERE profile_id ~ '^p-[0-9]+$'")
        await conn.execute(
            "DELETE FROM channel_windows WHERE recipient = ANY(%s) OR recipient ~ '^p-[0-9]+$'",
            ([OWNER, FIRST_PERSON],),
        )
        await conn.execute("ALTER SEQUENCE k_person_seq RESTART")


@asynccontextmanager
async def _open_world(
    channel: Channel, bot_username: str | None, db_pool: Pool, tmp_path: Path, *, with_ventas: bool
) -> AsyncIterator[_World]:
    """Build the front door and the Telegram webhook route over clean tables."""
    await _clean(db_pool)
    cfg = _config()
    username_line = "" if bot_username is None else f"telegram_bot_username: {bot_username}\n"
    recorder = _Recorder()
    if with_ventas:
        enabled = "enabled: [admin, ventas]\n"
        available = {**AVAILABLE, "ventas": _ventas_factory(recorder)}
    else:
        enabled = "enabled: [admin]\n"
        available = AVAILABLE
    (tmp_path / "erp.yaml").write_text(f"{enabled}{username_line}", encoding="utf-8")
    erp = await erp_wiring(db_pool, tmp_path, cfg, available, code_key=CODE_KEY)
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
        yield _World(channel, cfg, db_pool, erp, deps, webhook, bot, recorder=recorder)
    await _clean(db_pool)


@pytest_asyncio.fixture(loop_scope="session")
async def world(
    channel: Channel, bot_username: str | None, db_pool: Pool, tmp_path: Path
) -> AsyncIterator[_World]:
    """Build the front door with ``enabled: [admin]`` and the Telegram webhook route over clean tables."""
    async with _open_world(channel, bot_username, db_pool, tmp_path, with_ventas=False) as built:
        yield built


@pytest_asyncio.fixture(loop_scope="session")
async def ventas_world(
    channel: Channel, bot_username: str | None, db_pool: Pool, tmp_path: Path
) -> AsyncIterator[_World]:
    """Build the front door with ``enabled: [admin, ventas]`` and the Telegram webhook route."""
    async with _open_world(channel, bot_username, db_pool, tmp_path, with_ventas=True) as built:
        yield built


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


# Contact cards and a second channel (R-K36 to R-K40, E-D700).

LOCAL = "987654321"
ASSUMED = "51987654321"
ABROAD = "34612345678"
NEW_USER = 424242001


async def _to_number_question(world: _World) -> OutboundMessage:
    question = await world.press(await world.to_channel_question(), "WhatsApp")
    assert question.rule_id == "AD-013"
    return question


def _card_message(world: _World, *cards: list[str]) -> InboundMessage:
    """Return the message the admin's channel parses from shared cards with these phones."""
    received_at = datetime.now(UTC)
    if world.channel == "whatsapp":
        payload = _whatsapp_payload(ADMIN, received_at, text="x", photo=False, button_id=None)
        message = payload["entry"][0]["changes"][0]["value"]["messages"][0]
        del message["text"]
        message["type"] = "contacts"
        message["contacts"] = [{"phones": [{"phone": phone} for phone in card]} for card in cards]
        parsed = parse_webhook(
            payload, world._index(), owner_profile=OWNER, admin_profiles=frozenset(), sender_hash_key=HASH_KEY
        )
    else:
        update = _telegram_update(ADMIN, received_at, text="x", photo=False, button_id=None)
        del update["message"]["text"]
        update["message"]["contact"] = {"phone_number": cards[0][0], "first_name": "Otro"}
        parsed = parse_update(
            update,
            world._index(),
            owner_profile=OWNER,
            admin_profiles=frozenset(),
            sender_hash_key=HASH_KEY,
            now=received_at,
        )
    (inbound,) = parsed.messages
    return inbound


async def _share(world: _World, *cards: list[str]) -> OutboundMessage:
    await persist(world.deps, [_card_message(world, *cards)])
    sender = OutboxSender(
        world.pool, {"telegram": world.fake.transport(), "whatsapp": world.fake.transport()}
    )
    assert await sender.send_pending() == 1
    return world.fake.sent[-1]


async def _numbers(world: _World) -> list[str | None]:
    async with world.pool.connection() as conn:
        cur = await conn.execute("SELECT whatsapp FROM k_people WHERE source = 'db' ORDER BY profile_id")
        return [row[0] for row in await cur.fetchall()]


async def test_a_card_with_its_country_code_adds_the_person_and_offers_telegram(world: _World) -> None:
    """R-K38, R-K40: a ``+`` number on a card is used at once; AD-016 carries the Telegram link."""
    await _to_number_question(world)

    added = await _share(world, [f"+{ABROAD}"])

    assert added.rule_id == "AD-016"
    assert [b.title for b in added.buttons] == ["Vincular Telegram"]
    assert await _numbers(world) == [ABROAD]


@pytest.mark.parametrize("given", ["typed", "card"])
async def test_a_mobile_without_a_code_is_added_only_after_confirming(world: _World, given: str) -> None:
    """E-D700: the full ``+51`` number is shown and nobody gets access before the press."""
    await _to_number_question(world)

    asked = await (world.send(text=LOCAL) if given == "typed" else _share(world, [LOCAL]))

    assert asked.rule_id == "AD-764"
    assert f"+{ASSUMED}" in asked.text
    assert await _numbers(world) == []
    added = await world.press(asked, "Sí, es ese")
    assert added.rule_id == "AD-016"
    assert await _numbers(world) == [ASSUMED]


async def test_another_country_drops_the_assumed_number(world: _World) -> None:
    """E-D700: after "Otro país" the old "Sí" adds nobody, and the typed code is used as is."""
    await _to_number_question(world)
    asked = await world.send(text=LOCAL)

    other = await world.press(asked, "Otro país")

    assert other.rule_id == "AD-767"
    assert (await world.press(asked, "Sí, es ese")).rule_id == "AD-001"
    assert await _numbers(world) == []


async def test_a_card_with_two_numbers_asks_which(world: _World) -> None:
    """R-K38: the choice is shown in full, and the chosen one is added."""
    if world.channel == "telegram":
        pytest.skip("a Telegram contact holds one number")
    await _to_number_question(world)

    asked = await _share(world, [f"+{ABROAD}", f"+{ASSUMED}"])

    assert asked.rule_id == "AD-758"
    assert [b.title for b in asked.buttons] == [f"+{ABROAD}", f"+{ASSUMED}"]
    assert (await world.press(asked, f"+{ASSUMED}")).rule_id == "AD-016"
    assert await _numbers(world) == [ASSUMED]


async def test_a_card_that_cannot_be_used_adds_nobody(world: _World) -> None:
    """R-K38, E-D700: a number with no code and not a Peruvian mobile is typed instead."""
    await _to_number_question(world)

    assert (await _share(world, ["612345678"])).rule_id == "AD-757"
    if world.channel == "whatsapp":
        assert (await _share(world, [f"+{ABROAD}"], [f"+{ASSUMED}"])).rule_id == "AD-763"
    assert await _numbers(world) == []


async def _person_card(
    world: _World, *, profile_id: str = FIRST_PERSON, identity: _Identity = ADMIN
) -> OutboundMessage:
    await world.send(text="/admin", identity=identity)
    return await world.send(button_id=f"{PICK_PREFIX}{tag_of(profile_id)}", identity=identity)


async def _telegram_link_code(world: _World) -> str:
    """Add a person by number, then press AD-016's button and return the code of the link."""
    await _to_number_question(world)
    added = await world.send(text=NORMAL_NUMBER)
    link = await world.press(added, "Vincular Telegram")
    assert link.rule_id == "AD-752"
    found = LINK_PATTERN.search(link.text)
    assert found is not None
    return found.group(1)


async def test_a_telegram_link_adds_the_second_channel_and_unlink_removes_it(world: _World) -> None:
    """R-K36, R-K37, R-K39: the card says the channels, and unlinking forgets the address at once."""
    code = await _telegram_link_code(world)
    before = await _person_card(world)
    assert "Canales: solo WhatsApp." in before.text

    await world.start_as(NEW_USER, code)
    queued = OutboxSender(
        world.pool, {"telegram": world.fake.transport(), "whatsapp": world.fake.transport()}
    )
    await queued.send_pending()

    after = await _person_card(world)
    assert "Canales: Telegram y WhatsApp." in after.text
    assert world.erp.services.db_senders.resolve("telegram", str(NEW_USER)) == FIRST_PERSON
    assert await world.outbox("AD-753") == [OWNER]
    gone = await world.press(after, "Desvincular Telegram")
    assert gone.rule_id == "AD-754"
    assert world.erp.services.db_senders.resolve("telegram", str(NEW_USER)) is None
    assert world.erp.services.db_senders.resolve("whatsapp", NORMAL_NUMBER) == FIRST_PERSON


async def test_a_held_telegram_is_told_and_the_code_stays_good(world: _World) -> None:
    """R-K36, E-D687: the admin's own Telegram gets AD-755; the code still works for the person."""
    code = await _telegram_link_code(world)

    await world.start_as(ADMIN.telegram, code)
    await world.start_as(NEW_USER, code)

    assert [p["text"] for m, p in world.bot.calls if m == "sendMessage"] == [ADMIN_CATALOG.entries["AD-755"]]
    assert world.erp.services.db_senders.resolve("telegram", str(NEW_USER)) == FIRST_PERSON


async def test_a_telegram_code_does_not_link_a_whatsapp(world: _World) -> None:
    """R-K36, E-D683: a code redeems only on the channel it was made for."""
    code = await _telegram_link_code(world)
    now = datetime.now(UTC)

    async with world.pool.connection() as conn, conn.transaction():
        digest = hash_code(CODE_KEY, telegram_link_text(code))
        assert await store.take_link_code(conn, hash_code(CODE_KEY, code), now, "telegram") is None
        assert await store.take_link_code(conn, digest, now) is None
        assert await store.take_link_code(conn, digest, now, "telegram") is not None


async def _drain(world: _World) -> None:
    sender = OutboxSender(
        world.pool, {"telegram": world.fake.transport(), "whatsapp": world.fake.transport()}
    )
    await sender.send_pending()


async def test_a_card_with_every_row_pages_its_areas_within_the_list(world: _World) -> None:
    """R-K16, R-K39: with both link rows and a cover, each page fits and every area is reached."""
    await _telegram_link_code(world)
    async with world.pool.connection() as conn, conn.transaction():
        now = await store.db_now(conn)
        cover = store.Cover(FIRST_PERSON, OWNER, frozenset({"gastos"}), now + timedelta(days=1))
        await store.add_cover(conn, cover, OWNER, now)

    page = await _person_card(world)
    seen: set[str] = set()
    for _ in range(3):
        assert len(page.buttons) <= 10
        seen |= {b.title for b in page.buttons if b.title.startswith(("Dar ", "Quitar "))}
        page = await world.press(page, "Más")

    assert len({title.split(" ", 1)[1] for title in seen if title != "Dar de baja"}) == len(AREAS)


async def test_a_person_who_wrote_on_whatsapp_keeps_it_after_a_telegram_link(world: _World) -> None:
    """E-D443: a Telegram linked later does not open the WhatsApp to be changed."""
    code = await _telegram_link_code(world)
    person = _Identity(profile_id=FIRST_PERSON, whatsapp=NORMAL_NUMBER, telegram=0)
    await world.message_as_person(person, "whatsapp")
    await world.start_as(NEW_USER, code)
    await _drain(world)

    card = await _person_card(world)

    assert not {"Vincular WhatsApp", "Desvincular WhatsApp"} & {b.title for b in card.buttons}


async def test_a_failed_unlink_keeps_the_telegram_heard(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-K37: a press that fails puts the address back in the sender check."""
    code = await _telegram_link_code(world)
    await world.start_as(NEW_USER, code)
    await _drain(world)
    card = await _person_card(world)

    async def _fail(*_args: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(person_channels.history, "record", _fail)
    [unlink] = [b for b in card.buttons if b.title == "Desvincular Telegram"]
    await persist(world.deps, [world.inbound(world.channel, ADMIN, "", unlink.id)])

    assert world.erp.services.db_senders.resolve("telegram", str(NEW_USER)) == FIRST_PERSON


async def test_a_failed_link_commit_keeps_the_persons_whatsapp(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-K36: a commit that fails restores who the senders held, not removes them."""
    code = await _telegram_link_code(world)
    real = telegram_wiring.redeem

    async def _then_fail_at_commit(conn: AsyncConnection[Any], *args: Any, **kwargs: Any) -> object:
        outcome = await real(conn, *args, **kwargs)
        await conn.execute(
            "CREATE TEMP TABLE once (n int UNIQUE DEFERRABLE INITIALLY DEFERRED) ON COMMIT DROP"
        )
        await conn.execute("INSERT INTO once VALUES (1), (1)")
        return outcome

    monkeypatch.setattr(telegram_wiring, "redeem", _then_fail_at_commit)

    response = await world.start_as(NEW_USER, code)

    assert response.status_code == 503
    assert world.erp.services.db_senders.resolve("whatsapp", NORMAL_NUMBER) == FIRST_PERSON
    assert world.erp.services.db_senders.resolve("telegram", str(NEW_USER)) is None


async def test_a_card_with_one_number_written_twice_takes_it_once(world: _World) -> None:
    """R-K38, E-D700: with and without its code it is one number, and the sure one."""
    if world.channel == "telegram":
        pytest.skip("a Telegram contact holds one number")
    await _to_number_question(world)

    added = await _share(world, [LOCAL, f"+{ASSUMED}", "612345678", "912"])

    assert added.rule_id == "AD-016"
    assert await _numbers(world) == [ASSUMED]


async def test_no_number_still_works_from_the_confirm(world: _World) -> None:
    """R-K27: the number question's own button also answers while a number waits to be confirmed."""
    question = await _to_number_question(world)
    await world.send(text=LOCAL)
    [unknown] = [b for b in question.buttons if b.title == "No tengo el número"]

    reply = await world.send(button_id=unknown.id)

    assert reply.rule_id == "AD-095"
    assert await _numbers(world) == []


async def test_a_command_word_at_the_invite_name_is_kept(ventas_world: _World) -> None:
    """R-A23: "Ventas" typed as the invite name is kept and the areas are asked (AD-009)."""
    menu = await ventas_world.send(text="/admin")
    people = await ventas_world.press(menu, "Personas")
    await ventas_world.press(people, "Invitar")

    areas = await ventas_world.send(text="Ventas")

    assert areas.rule_id == "AD-009"
    assert "Ventas" in areas.text
    assert ventas_world.recorder.calls == []


async def test_a_slash_command_at_the_invite_name_is_still_the_command(ventas_world: _World) -> None:
    """R-A23: "/ventas" at the invite name step goes to the ventas command."""
    menu = await ventas_world.send(text="/admin")
    people = await ventas_world.press(menu, "Personas")
    await ventas_world.press(people, "Invitar")
    before = await ventas_world.rule_ids_to(OWNER)

    await persist(ventas_world.deps, [ventas_world.inbound(ventas_world.channel, ADMIN, "/ventas", None)])

    assert ventas_world.recorder.calls == ["/ventas"]
    assert await ventas_world.rule_ids_to(OWNER) == before


# Who may link a Telegram (R-K36, E-D747).

DB_ADMIN_WHATSAPP = "51977777777"
DB_ADMIN_TELEGRAM = 100000002
CONFIG_ADMIN = "cfg-admin"
TARGET_NAME = "Luis Ejemplo"
LINK_TELEGRAM = "Vincular Telegram"
UNLINK_TELEGRAM = "Desvincular Telegram"
LINK_WHATSAPP = "Vincular WhatsApp"
LINK_ROLES = Roles(OWNER, frozenset({CONFIG_ADMIN}))


async def _add_db_person(
    world: _World,
    name: str,
    areas: frozenset[str],
    *,
    whatsapp: str | None = None,
    telegram: int | None = None,
) -> store.DbPerson:
    """Add a database person with ``areas``, bypassing the admin screens."""
    async with world.pool.connection() as conn, conn.transaction():
        now = await store.db_now(conn)
        person = await store.add_db_person(conn, name, telegram_user_id=telegram, whatsapp=whatsapp, now=now)
        for area in sorted(areas):
            await store.grant(conn, person.profile_id, area, OWNER, now)
    return person


async def _db_admin(world: _World, areas: frozenset[str]) -> _Identity:
    """Add a database admin (own ``admin`` plus ``areas``) and return their channel identity."""
    person = await _add_db_person(
        world,
        "Admin Ejemplo",
        areas | {"admin"},
        whatsapp=DB_ADMIN_WHATSAPP,
        telegram=DB_ADMIN_TELEGRAM,
    )
    world.erp.services.db_senders.add(person)
    return _Identity(profile_id=person.profile_id, whatsapp=DB_ADMIN_WHATSAPP, telegram=DB_ADMIN_TELEGRAM)


async def _grant(world: _World, profile_id: str, area: str) -> None:
    async with world.pool.connection() as conn, conn.transaction():
        await store.grant(conn, profile_id, area, OWNER, await store.db_now(conn))


async def _cover(world: _World, *, holder: str, covered: str, areas: frozenset[str]) -> None:
    async with world.pool.connection() as conn, conn.transaction():
        now = await store.db_now(conn)
        await store.add_cover(conn, store.Cover(holder, covered, areas, now + timedelta(days=1)), OWNER, now)


async def _may_link(world: _World, actor: str, target: str) -> bool:
    async with world.pool.connection() as conn:
        return await may_link_telegram(conn, LINK_ROLES, actor, target)


async def test_a_database_admin_holding_all_the_targets_areas_may_link_telegram(
    world: _World,
) -> None:
    """R-K36, E-D747: a database admin who holds every area the target holds may link their Telegram."""
    target = await _add_db_person(world, TARGET_NAME, frozenset({"ventas"}))
    admin = await _db_admin(world, frozenset({"ventas"}))

    assert await _may_link(world, admin.profile_id, target.profile_id) is True


async def test_an_admin_missing_an_area_cannot_link_and_a_stale_press_sends_no_ad752(
    world: _World,
) -> None:
    """R-K36, E-D747: an admin lacking one of the target's areas cannot link their Telegram."""
    target = await _add_db_person(world, TARGET_NAME, frozenset({"ventas", "gastos"}))
    admin = await _db_admin(world, frozenset({"ventas"}))

    assert await _may_link(world, admin.profile_id, target.profile_id) is False
    card = await _person_card(world, profile_id=target.profile_id, identity=admin)
    assert LINK_TELEGRAM not in [b.title for b in card.buttons]
    reply = await world.send(button_id=f"{TELEGRAM_LINK_PREFIX}{tag_of(target.profile_id)}", identity=admin)
    assert reply.rule_id == "AD-004"
    assert await world.outbox("AD-752") == []


async def test_an_admin_holding_the_missing_area_only_through_a_cover_cannot_link(
    world: _World,
) -> None:
    """R-K36, E-D747: a cover of the admin does not count toward the areas needed to link."""
    target = await _add_db_person(world, TARGET_NAME, frozenset({"ventas", "gastos"}))
    admin = await _db_admin(world, frozenset({"ventas"}))
    await _cover(world, holder=admin.profile_id, covered=OWNER, areas=frozenset({"gastos"}))

    assert await _may_link(world, admin.profile_id, target.profile_id) is False


async def test_a_target_holding_an_extra_area_only_through_a_cover_cannot_be_linked(
    world: _World,
) -> None:
    """R-K36, E-D747: an area the target holds through a cover still counts against the admin."""
    target = await _add_db_person(world, TARGET_NAME, frozenset({"ventas"}))
    admin = await _db_admin(world, frozenset({"ventas"}))
    await _cover(world, holder=target.profile_id, covered=OWNER, areas=frozenset({"gastos"}))

    assert await _may_link(world, admin.profile_id, target.profile_id) is False


@pytest.mark.parametrize("actor", [OWNER, CONFIG_ADMIN])
async def test_the_owner_and_a_config_admin_may_link_the_same_target(world: _World, actor: str) -> None:
    """R-K36, E-D747: the owner and a config admin hold every area and may link the same target."""
    target = await _add_db_person(world, TARGET_NAME, frozenset({"ventas"}))
    await _cover(world, holder=target.profile_id, covered=OWNER, areas=frozenset({"gastos"}))

    assert await _may_link(world, actor, target.profile_id) is True


async def test_a_code_made_while_allowed_links_nothing_after_the_target_gains_an_area(
    world: _World,
) -> None:
    """R-K36, E-D747: opening a code after the target gained an area the maker lacks links nothing."""
    await _to_number_question(world)
    assert (await world.send(text=NORMAL_NUMBER)).rule_id == "AD-016"
    admin = await _db_admin(world, frozenset({"ventas", "compras"}))
    card = await _person_card(world, identity=admin)
    link = await world.press(card, LINK_TELEGRAM, identity=admin)
    assert link.rule_id == "AD-752"
    found = LINK_PATTERN.search(link.text)
    assert found is not None
    await _grant(world, FIRST_PERSON, "gastos")

    response = await world.start_as(NEW_USER, found.group(1))

    assert response.status_code == 200
    assert world.erp.services.db_senders.resolve("telegram", str(NEW_USER)) is None
    assert await world.outbox("AD-753") == []
    assert await world.outbox("AD-756") == []
    async with world.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT telegram_user_id FROM k_people WHERE profile_id = %s", (FIRST_PERSON,)
        )
        assert await cur.fetchone() == (None,)


async def test_a_refused_admin_still_sees_unlink_telegram_on_a_linked_person(
    world: _World,
) -> None:
    """R-K36, E-D747: unlinking keeps E-D215, so an admin who may not link still unlinks."""
    code = await _telegram_link_code(world)
    await world.start_as(NEW_USER, code)
    await _drain(world)
    await _grant(world, FIRST_PERSON, "gastos")
    admin = await _db_admin(world, frozenset({"ventas", "compras"}))

    assert await _may_link(world, admin.profile_id, FIRST_PERSON) is False
    card = await _person_card(world, identity=admin)

    titles = [b.title for b in card.buttons]
    assert UNLINK_TELEGRAM in titles
    assert LINK_TELEGRAM not in titles


async def test_a_successful_link_queues_ad756_once_on_whatsapp_and_ad753_to_the_maker(
    world: _World,
) -> None:
    """R-K36, E-D747: linking a Telegram tells the person once on WhatsApp; the maker gets AD-753."""
    code = await _telegram_link_code(world)

    response = await world.start_as(NEW_USER, code)

    assert response.status_code == 200
    assert await world.outbox("AD-756") == [FIRST_PERSON]
    assert await world.outbox("AD-753") == [OWNER]
    async with world.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT channel, payload_json->>'text' FROM outbox WHERE payload_json->>'rule_id' = 'AD-756'"
        )
        assert await cur.fetchall() == [("whatsapp", ADMIN_CATALOG.entries["AD-756"])]


async def test_a_person_without_whatsapp_gets_no_ad756(world: _World) -> None:
    """R-K36, E-D747: linking a Telegram of a person with no WhatsApp queues no AD-756."""
    target = await _add_db_person(world, TARGET_NAME, frozenset({"ventas"}))
    card = await _person_card(world, profile_id=target.profile_id)
    link = await world.press(card, LINK_TELEGRAM)
    assert link.rule_id == "AD-752"
    found = LINK_PATTERN.search(link.text)
    assert found is not None

    response = await world.start_as(NEW_USER, found.group(1))

    assert response.status_code == 200
    assert world.erp.services.db_senders.resolve("telegram", str(NEW_USER)) == target.profile_id
    assert await world.outbox("AD-756") == []
    assert await world.outbox("AD-753") == [OWNER]


async def test_a_person_with_a_code_linked_whatsapp_and_no_number_gets_ad756_once(
    world: _World,
) -> None:
    """R-K36, E-D747: a WhatsApp linked by code makes a Telegram link tell the person once (AD-756)."""
    target = await _add_db_person(world, TARGET_NAME, frozenset({"ventas"}))
    async with world.pool.connection() as conn, conn.transaction():
        await bind(conn, Binding("PE.linked-person", target.profile_id))
    card = await _person_card(world, profile_id=target.profile_id)
    link = await world.press(card, LINK_TELEGRAM)
    assert link.rule_id == "AD-752"
    found = LINK_PATTERN.search(link.text)
    assert found is not None

    response = await world.start_as(NEW_USER, found.group(1))

    assert response.status_code == 200
    assert await world.outbox("AD-756") == [target.profile_id]
    async with world.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT channel, payload_json->>'text' FROM outbox WHERE payload_json->>'rule_id' = 'AD-756'"
        )
        assert await cur.fetchall() == [("whatsapp", ADMIN_CATALOG.entries["AD-756"])]


async def test_an_admin_missing_an_area_of_the_new_person_gets_ad016_without_telegram_link(
    world: _World,
) -> None:
    """R-K36, E-D747: an admin lacking one of the new person's areas gets AD-016 with no Telegram link."""
    admin = await _db_admin(world, frozenset({"ventas"}))
    menu = await world.send(text="/admin", identity=admin)
    people = await world.press(menu, "Personas", identity=admin)
    await world.press(people, "Invitar", identity=admin)
    areas = await world.press(await world.send(text=TARGET_NAME, identity=admin), "Ventas", identity=admin)
    areas = await world.press(areas, "Gastos", identity=admin)
    channels = await world.press(areas, "Listo", identity=admin)
    asked = await world.press(channels, "WhatsApp", identity=admin)
    assert asked.rule_id == "AD-013"

    added = await world.send(text=NORMAL_NUMBER, identity=admin)

    assert added.rule_id == "AD-016"
    assert LINK_TELEGRAM not in [b.title for b in added.buttons]


async def test_a_refused_admin_still_sees_link_whatsapp_on_a_person_with_whatsapp(
    world: _World,
) -> None:
    """R-K36, E-D747: WhatsApp link rights stay E-D215 for an admin refused a Telegram link."""
    await _to_number_question(world)
    assert (await world.send(text=NORMAL_NUMBER)).rule_id == "AD-016"
    admin = await _db_admin(world, frozenset({"ventas"}))

    card = await _person_card(world, identity=admin)

    titles = [b.title for b in card.buttons]
    assert LINK_WHATSAPP in titles
    assert LINK_TELEGRAM not in titles
