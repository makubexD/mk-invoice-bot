"""Admin covers end to end on Telegram and WhatsApp, against real Postgres (R-K20, R-K23, R-K25, E-D013).

The admin and the people talk through real Bot API updates and Meta payloads (the payload helpers of
``test_conversation_channels``) into ``persist`` with the ERP front door; replies go through the
outbox sender into a :class:`FakeChannel`. Payload times are UTC and set the clock (E-D007). A fake
``ventas`` module records the commands it is given, so a cover's effect is seen as a command it
claims or a K-002 refusal. The WhatsApp-only holder who never wrote is delivered through the real
WhatsApp transport, with Meta behind ``httpx.MockTransport``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import httpx
import pytest
import pytest_asyncio
from code_key import CODE_KEY
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool
from test_conversation_channels import _Identity, _telegram_update, _whatsapp_payload
from test_telegram_webhook import HASH_KEY
from test_whatsapp_transport import BEARER, CHANNEL, GRAPH_VERSION, NO_DATA_DIR, PHONE_NUMBER_ID

from invoicebot.api.intake_route import IntakeDeps, persist
from invoicebot.channels.base import InboundMessage, OutboundMessage
from invoicebot.channels.fake import FakeChannel
from invoicebot.channels.profiles import ProfileIndex
from invoicebot.channels.telegram.parse import parse_update
from invoicebot.channels.whatsapp.client import WhatsAppClient
from invoicebot.channels.whatsapp.parse import parse_webhook
from invoicebot.channels.whatsapp.transport import PaidTemplates, address_book, make_transport
from invoicebot.config.loader import load_config
from invoicebot.config.models import Config, MediaMaxBytes, TelegramChannel
from invoicebot.kernel import store
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import MenuEntry, Module, ModuleContext
from invoicebot.kernel.texts import Catalog
from invoicebot.kernel.wiring import ErpWiring, ModuleFactory, erp_wiring
from invoicebot.modules import AVAILABLE
from invoicebot.modules.admin.handler import DATE_STEP
from invoicebot.pipeline.handlers import MEGABYTE
from invoicebot.pipeline.intake import NO_ROLES, IntakeSettings
from invoicebot.queue.outbox import OutboxRow, OutboxSender, Transport

pytestmark = pytest.mark.asyncio(loop_scope="session")

type Channel = Literal["telegram", "whatsapp"]
type Pool = AsyncConnectionPool[AsyncConnection[Any]]

CHANNELS: tuple[Channel, ...] = ("telegram", "whatsapp")
EXAMPLE_CONFIG = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
OWNER = "yo"
#: The admin's synthetic channel ids; ``yo`` is the owner of the example config.
ADMIN = _Identity(profile_id=OWNER, whatsapp="51999999999", telegram=100000001)
ANA_NAME = "Ana Ejemplo"
LUIS_NAME = "Luis Ejemplo"
MARTA_NAME = "Marta Ejemplo"
ANA = _Identity(profile_id="p-1", whatsapp="51911111111", telegram=100000011)
LUIS = _Identity(profile_id="p-2", whatsapp="51922222222", telegram=100000012)
#: Holds no Telegram id and never writes to the bot: only a WhatsApp number (E-D010).
MARTA = _Identity(profile_id="p-3", whatsapp="51933333333", telegram=0)
MAX_QUEUED = 10
MEDIA_MAX_BYTES = MediaMaxBytes(image=10 * MEGABYTE, pdf=10 * MEGABYTE, xml=MEGABYTE, zip=10 * MEGABYTE)
TIMEZONE = "America/Lima"
#: E-D007: the flow runs at this moment; Lima is five hours behind UTC all year.
FLOW_AT = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
AFTER_FLOW = datetime(2026, 12, 1, 15, 1, tzinfo=UTC)
#: A cover to 15/12 lasts until 00:00 on 16/12 in Lima, which is 05:00 UTC (E-D013).
LAST_MINUTE = datetime(2026, 12, 16, 4, 59, tzinfo=UTC)
COVER_ENDED = datetime(2026, 12, 16, 5, 0, tzinfo=UTC)
COVER_DATE_TEXT = "15/12"
#: 23:50 and 23:55 on 15/12 in Lima, then 00:05 on 16/12.
TYPED_LATE = datetime(2026, 12, 16, 4, 50, tzinfo=UTC)
CONFIRMED_SAME_DAY = datetime(2026, 12, 16, 4, 55, tzinfo=UTC)
CONFIRMED_NEXT_DAY = datetime(2026, 12, 16, 5, 5, tzinfo=UTC)
ALL_OWNER_AREAS = "Ventas, Compras, Embarques, Catálogo y Gastos"
OWNER_NAME = "Yo"
VENTAS_COMMAND = "/ventas"


class _Recorder:
    """The fake ``ventas`` module's handler: it records each command it is given."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def __call__(self, ctx: ModuleContext, msg: InboundMessage) -> None:
        self.calls.append(msg.text)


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


def _ventas_factory(recorder: _Recorder) -> ModuleFactory:
    """Return the factory of a fake ``ventas`` module whose handler is ``recorder``."""

    def build(erp: ErpConfig, roles: Any, deps: Any) -> Module:
        entry = MenuEntry("ventas", "Ventas")
        return Module("ventas", "ventas", "Ventas", (entry,), "ve_", recorder, Catalog("VE-", {}))

    return build


@dataclass
class _World:
    """One channel's admin, the people and the fake ``ventas`` module, with the rows they leave behind."""

    channel: Channel
    cfg: Config
    pool: Pool
    erp: ErpWiring
    deps: IntakeDeps
    recorder: _Recorder
    fake: FakeChannel = field(default_factory=FakeChannel)
    #: When the admin's ``send`` and ``press`` messages arrive.
    admin_at: datetime = FLOW_AT

    def inbound(self, identity: _Identity, text: str, button_id: str | None, at: datetime) -> InboundMessage:
        """Return the canonical message this channel parses from one text or press at ``at``."""
        index = ProfileIndex.from_config(self.cfg, fallback=self.erp.services.db_senders.resolve)
        if self.channel == "whatsapp":
            parsed = parse_webhook(
                _whatsapp_payload(identity, at, text=text, photo=False, button_id=button_id),
                index,
                owner_profile=OWNER,
                admin_profiles=frozenset(),
                sender_hash_key=HASH_KEY,
            )
        else:
            parsed = parse_update(
                _telegram_update(identity, at, text=text, photo=False, button_id=button_id),
                index,
                owner_profile=OWNER,
                admin_profiles=frozenset(),
                sender_hash_key=HASH_KEY,
                now=at,
            )
        assert len(parsed.messages) == 1
        return parsed.messages[0]

    async def deliver(
        self,
        identity: _Identity,
        *,
        text: str = "",
        button_id: str | None = None,
        at: datetime = FLOW_AT,
        whatsapp: Transport | None = None,
    ) -> list[OutboundMessage]:
        """Deliver one message and the outbox it queues; return what the fake channel was sent."""
        before = len(self.fake.sent)
        await persist(self.deps, [self.inbound(identity, text, button_id, at)])
        transports: Mapping[Channel, Transport] = {
            "telegram": self.fake.transport(),
            "whatsapp": whatsapp or self.fake.transport(),
        }
        await OutboxSender(self.pool, transports).send_pending()
        return self.fake.sent[before:]

    async def send(self, *, text: str = "", button_id: str | None = None) -> OutboundMessage:
        """Deliver one admin message at ``admin_at`` and return the single reply it produced."""
        [reply] = await self.deliver(ADMIN, text=text, button_id=button_id, at=self.admin_at)
        return reply

    async def press(self, reply: OutboundMessage, title: str) -> OutboundMessage:
        """Press the admin's button of ``reply`` titled ``title``."""
        [button] = [b for b in reply.buttons if b.title == title]
        return await self.send(button_id=button.id)

    async def to_date_question(self, covered: str, holder: str) -> OutboundMessage:
        """Run /admin, Permisos, Dejar a cargo, ``covered`` and ``holder``; return AD-021."""
        menu = await self.send(text="/admin")
        permissions = await self.press(menu, "Permisos")
        covered_list = await self.press(permissions, "Dejar a cargo")
        assert covered_list.rule_id == "AD-019"
        holders = await self.press(covered_list, covered)
        assert holders.rule_id == "AD-020"
        asked = await self.press(holders, holder)
        assert asked.rule_id == "AD-021"
        return asked

    async def to_confirmation(self, covered: str, holder: str, date_text: str) -> OutboundMessage:
        """Run the cover flow up to the typed date; return AD-023."""
        await self.to_date_question(covered, holder)
        question = await self.send(text=date_text)
        assert question.rule_id == "AD-023"
        return question

    async def start_cover(
        self, covered: str = ANA_NAME, holder: str = LUIS_NAME, whatsapp: Transport | None = None
    ) -> list[OutboundMessage]:
        """Run the whole cover flow to 15/12 and return the replies the confirmation produced."""
        question = await self.to_confirmation(covered, holder, COVER_DATE_TEXT)
        [button] = [b for b in question.buttons if b.title == "Confirmar"]
        return await self.deliver(ADMIN, button_id=button.id, whatsapp=whatsapp)

    async def open_person(self, name: str) -> OutboundMessage:
        """As the admin, open Permisos, Ver permisos and the screen of ``name``; return AD-004."""
        menu = await self.send(text="/admin")
        permissions = await self.press(menu, "Permisos")
        people = await self.press(permissions, "Ver permisos")
        assert people.rule_id == "AD-003"
        person = await self.press(people, name)
        assert person.rule_id == "AD-004"
        return person

    async def outbox(self, rule_id: str) -> list[str]:
        """Return the recipients of every outbox row with ``rule_id``, in queue order."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                """SELECT "to" FROM outbox WHERE payload_json->>'rule_id' = %s ORDER BY id""", (rule_id,)
            )
            return [row[0] for row in await cur.fetchall()]

    async def outbox_state(self, rule_id: str) -> list[str]:
        """Return the state of every outbox row with ``rule_id``, in queue order."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT state FROM outbox WHERE payload_json->>'rule_id' = %s ORDER BY id", (rule_id,)
            )
            return [row[0] for row in await cur.fetchall()]

    async def rule_ids_to(self, profile_id: str) -> list[str]:
        """Return the rule ids of every outbox row queued to ``profile_id``, in queue order."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                """SELECT payload_json->>'rule_id' FROM outbox WHERE "to" = %s ORDER BY id""", (profile_id,)
            )
            return [row[0] for row in await cur.fetchall()]

    async def audit_count(self, action: str) -> int:
        """Return the number of ``k_audit`` rows with ``action``."""
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT count(*) FROM k_audit WHERE action = %s", (action,))
            row = await cur.fetchone()
            assert row is not None
            return int(row[0])

    async def audit_detail(self, action: str) -> dict[str, str]:
        """Return the detail of the one ``k_audit`` row with ``action``."""
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT detail FROM k_audit WHERE action = %s", (action,))
            [row] = await cur.fetchall()
        return dict(row[0])

    async def covers_of(self, holder: str, at: datetime) -> list[store.Cover]:
        """Return the covers ``holder`` has active at ``at``."""
        async with self.pool.connection() as conn:
            return await store.covers_of(conn, holder, at)


@pytest.fixture(params=CHANNELS)
def channel(request: pytest.FixtureRequest) -> Channel:
    """Run each test once per admin channel."""
    value: Channel = request.param
    return value


async def _clean(pool: Pool) -> None:
    """Remove the kernel rows, outbox and windows these tests leave, and restart the person numbers."""
    async with pool.connection() as conn:
        for table in ("outbox", "k_grants", "k_audit", "k_focus", "k_invites", "k_people"):
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed table names
        await conn.execute(
            "DELETE FROM messages WHERE profile_id ~ '^p-[0-9]+$' OR profile_id = %s", (OWNER,)
        )
        await conn.execute(
            "DELETE FROM channel_windows WHERE recipient = %s OR recipient ~ '^p-[0-9]+$'", (OWNER,)
        )
        await conn.execute("ALTER SEQUENCE k_person_seq RESTART")


async def _add_people(pool: Pool, channel: Channel) -> None:
    """Add Ana (ventas), Luis (compras) on ``channel`` and Marta, WhatsApp only, who has no areas."""
    ids = {
        "telegram": lambda who: {"telegram_user_id": who.telegram},
        "whatsapp": lambda who: {"whatsapp": who.whatsapp},
    }
    async with pool.connection() as conn:
        for name, who, area in ((ANA_NAME, ANA, "ventas"), (LUIS_NAME, LUIS, "compras")):
            person = await store.add_db_person(conn, name, now=FLOW_AT, **ids[channel](who))
            assert person.profile_id == who.profile_id
            await store.grant(conn, person.profile_id, area, OWNER, FLOW_AT)
        marta = await store.add_db_person(conn, MARTA_NAME, whatsapp=MARTA.whatsapp, now=FLOW_AT)
        assert marta.profile_id == MARTA.profile_id


@pytest_asyncio.fixture(loop_scope="session")
async def world(channel: Channel, db_pool: Pool, tmp_path: Path) -> AsyncIterator[_World]:
    """Build the front door with ``enabled: [admin, ventas]`` over clean tables and the three people."""
    await _clean(db_pool)
    await _add_people(db_pool, channel)
    cfg = _config()
    recorder = _Recorder()
    (tmp_path / "erp.yaml").write_text("enabled: [admin, ventas]\n", encoding="utf-8")
    erp = await erp_wiring(
        db_pool, tmp_path, cfg, {**AVAILABLE, "ventas": _ventas_factory(recorder)}, code_key=CODE_KEY
    )
    assert erp is not None
    settings = IntakeSettings(
        max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE, roles=NO_ROLES
    )
    deps = IntakeDeps(pool=db_pool, intake=settings, front_door=erp.front_door)
    yield _World(channel, cfg, db_pool, erp, deps, recorder)
    await _clean(db_pool)


async def test_cover_flow_names_the_areas_then_tells_all_three(world: _World) -> None:
    """R-K20, R-K25, E-D013: AD-023 names Ventas; Confirmar queues AD-025 to AD-027 and one audit row."""
    question = await world.to_confirmation(ANA_NAME, LUIS_NAME, COVER_DATE_TEXT)

    assert "Ventas" in question.text
    assert ANA_NAME in question.text
    assert LUIS_NAME in question.text
    assert "15/12" in question.text

    [confirm] = [b for b in question.buttons if b.title == "Confirmar"]
    replies = await world.deliver(ADMIN, button_id=confirm.id)

    assert {r.rule_id for r in replies} == {"AD-025", "AD-026", "AD-027"}
    assert await world.outbox("AD-025") == [OWNER]
    assert await world.outbox("AD-026") == [LUIS.profile_id]
    assert await world.outbox("AD-027") == [ANA.profile_id]
    assert await world.audit_count("cover_started") == 1


async def test_cover_lasts_until_local_midnight_of_the_chosen_day(world: _World) -> None:
    """R-K20, E-D013, E-D007: /ventas from Luis is claimed at 04:59Z on 16/12 and K-002 at 05:00Z."""
    await world.start_cover()

    await world.deliver(LUIS, text=VENTAS_COMMAND, at=LAST_MINUTE)
    assert world.recorder.calls == [VENTAS_COMMAND]

    replies = await world.deliver(LUIS, text=VENTAS_COMMAND, at=COVER_ENDED)

    assert [r.rule_id for r in replies] == ["K-002"]
    assert world.recorder.calls == [VENTAS_COMMAND]


@pytest.mark.parametrize("date_text", ["30/11", "40/12"])
async def test_a_past_or_impossible_date_is_asked_again(world: _World, date_text: str) -> None:
    """R-K20, E-D013: a date before today or one that does not exist gets AD-022."""
    await world.to_date_question(ANA_NAME, LUIS_NAME)

    reply = await world.send(text=date_text)

    assert reply.rule_id == "AD-022"
    assert await world.audit_count("cover_started") == 0


async def test_receipts_are_never_left_to_someone_else(world: _World) -> None:
    """R-U1: a person whose only area is ``recibos`` has nothing a cover can pass on."""
    async with world.pool.connection() as conn:
        assert await store.revoke(conn, ANA.profile_id, "ventas")
        await store.grant(conn, ANA.profile_id, "recibos", ANA.profile_id, datetime(2026, 12, 1, tzinfo=UTC))
    menu = await world.send(text="/admin")
    permissions = await world.press(menu, "Permisos")
    covered_list = await world.press(permissions, "Dejar a cargo")

    reply = await world.press(covered_list, ANA_NAME)

    assert reply.rule_id == "AD-024"


async def test_a_person_with_no_areas_has_nothing_to_leave(world: _World) -> None:
    """R-K20: Ana with no areas left replies AD-024 and asks nobody."""
    async with world.pool.connection() as conn:
        assert await store.revoke(conn, ANA.profile_id, "ventas")
    menu = await world.send(text="/admin")
    permissions = await world.press(menu, "Permisos")
    covered_list = await world.press(permissions, "Dejar a cargo")

    reply = await world.press(covered_list, ANA_NAME)

    assert reply.rule_id == "AD-024"
    assert ANA_NAME in reply.text


async def test_the_owners_own_work_is_all_the_business_areas(world: _World) -> None:
    """R-K20, R-K23: the owner's own work left with Luis names every business area, never Admin."""
    question = await world.to_confirmation(OWNER_NAME, LUIS_NAME, COVER_DATE_TEXT)

    assert question.rule_id == "AD-023"
    assert ALL_OWNER_AREAS in question.text
    assert "llevará Admin" not in question.text
    assert "Admin," not in question.text


async def test_ver_permisos_shows_the_cover_and_terminar_encargo_ends_it(world: _World) -> None:
    """R-K23, E-D013: AD-004 shows the cover and its row; ending it sends AD-028, AD-029 and K-002 follows."""
    await world.start_cover()

    person = await world.open_person(LUIS_NAME)

    assert "A cargo de Ana Ejemplo hasta el 15/12." in person.text
    assert "Terminar encargo" in [b.title for b in person.buttons]

    [end_row] = [b for b in person.buttons if b.title == "Terminar encargo"]
    ended = await world.deliver(ADMIN, button_id=end_row.id)

    assert {r.rule_id for r in ended} == {"AD-028", "AD-029"}
    assert await world.outbox("AD-029") == [LUIS.profile_id]
    assert (await world.audit_detail("cover_ended"))["before"] == ANA_NAME
    assert await world.covers_of(LUIS.profile_id, AFTER_FLOW) == []
    replies = await world.deliver(LUIS, text=VENTAS_COMMAND, at=AFTER_FLOW)
    assert [r.rule_id for r in replies] == ["K-002"]
    assert world.recorder.calls == []


async def test_taking_an_own_area_leaves_the_cover_alone(world: _World) -> None:
    """R-K23: Quitar Compras on Luis during the cover keeps his ventas cover, so /ventas is still claimed."""
    await world.start_cover()
    person = await world.open_person(LUIS_NAME)

    taken = await world.press(person, "Quitar Compras")

    assert taken.rule_id == "AD-006"
    await world.deliver(LUIS, text=VENTAS_COMMAND, at=AFTER_FLOW)
    assert world.recorder.calls == [VENTAS_COMMAND]
    assert [c.areas for c in await world.covers_of(LUIS.profile_id, AFTER_FLOW)] == [frozenset({"ventas"})]


async def test_a_whatsapp_holder_who_never_wrote_keeps_the_notice_waiting(
    world: _World,
) -> None:
    """R-K25, E-D220: AD-026 to a holder who never wrote on WhatsApp waits unsent; the cover stands."""
    requests: list[httpx.Request] = []

    def meta(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"messages": [{"id": "wamid.X"}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(meta)) as http:
        client = WhatsAppClient(
            http, phone_number_id=PHONE_NUMBER_ID, graph_api_version=GRAPH_VERSION, token=BEARER
        )

        async def token_rejected() -> None:
            """The tests never reject the token."""

        real = make_transport(
            client,
            world.pool,
            address_of=address_book(world.pool, {MARTA.profile_id: MARTA.whatsapp}, lambda _: False),
            data_dir=NO_DATA_DIR,
            paid=PaidTemplates(CHANNEL, lambda: False),
            on_token_rejected=token_rejected,
        )
        fake = world.fake.transport()

        async def routed(row: OutboxRow) -> str | None:
            """Send Marta's rows through the real WhatsApp transport and every other row to the fake."""
            return await (real if row.to == MARTA.profile_id else fake)(row)

        replies = await world.start_cover(covered=ANA_NAME, holder=MARTA_NAME, whatsapp=routed)

    assert {r.rule_id for r in replies if r.channel == "whatsapp"} <= {"AD-025", "AD-027"}
    assert await world.outbox("AD-026") == [MARTA.profile_id]
    assert await world.outbox_state("AD-026") == ["sent"]  # closed as held (E-D220)
    async with world.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT 1 FROM k_held_messages "
            "WHERE profile_id = %s AND rule_id = 'AD-026' AND released_at IS NULL",
            (MARTA.profile_id,),
        )
        assert await cur.fetchone() is not None
    assert requests == []
    assert [c.covered for c in await world.covers_of(MARTA.profile_id, AFTER_FLOW)] == [ANA.profile_id]


async def test_a_new_cover_of_the_same_pair_replaces_the_old_one(world: _World) -> None:
    """R-K20, E-D013: re-covering Ana with Luis to 10/12 ends the old cover's areas, so none keeps 15/12."""
    async with world.pool.connection() as conn:
        await store.grant(conn, ANA.profile_id, "compras", OWNER, FLOW_AT)
    await world.start_cover()
    async with world.pool.connection() as conn:
        assert await store.revoke(conn, ANA.profile_id, "compras")

    question = await world.to_confirmation(ANA_NAME, LUIS_NAME, "10/12")
    [confirm] = [b for b in question.buttons if b.title == "Confirmar"]
    await world.deliver(ADMIN, button_id=confirm.id)

    [cover] = await world.covers_of(LUIS.profile_id, AFTER_FLOW)
    assert cover.areas == frozenset({"ventas"})
    assert cover.ends_at == datetime(2026, 12, 11, 5, 0, tzinfo=UTC)


async def _confirm_late_cover(world: _World, at: datetime) -> list[OutboundMessage]:
    """With a cover to 20/12 in place, type 15/12 at 23:50 that day and press Confirmar at ``at``."""
    first = await world.to_confirmation(ANA_NAME, LUIS_NAME, "20/12")
    [confirm] = [b for b in first.buttons if b.title == "Confirmar"]
    await world.deliver(ADMIN, button_id=confirm.id)
    world.admin_at = TYPED_LATE
    question = await world.to_confirmation(ANA_NAME, LUIS_NAME, COVER_DATE_TEXT)
    [confirm] = [b for b in question.buttons if b.title == "Confirmar"]
    return await world.deliver(ADMIN, button_id=confirm.id, at=at)


async def test_a_cover_confirmed_after_its_end_date_is_refused(world: _World) -> None:
    """R-K20, E-D013: Confirmar at 00:05 for the day before gets AD-022 and changes no cover."""
    replies = await _confirm_late_cover(world, CONFIRMED_NEXT_DAY)

    assert [r.rule_id for r in replies] == ["AD-022"]
    [cover] = await world.covers_of(LUIS.profile_id, CONFIRMED_NEXT_DAY)
    assert cover.ends_at == datetime(2026, 12, 21, 5, 0, tzinfo=UTC)
    assert await world.audit_count("cover_started") == 1
    async with world.pool.connection() as conn:
        focus = await store.get_focus(conn, OWNER)
    assert focus is not None
    assert focus.step == DATE_STEP
    # The kept state still carries the flow: a new date reaches the confirmation again.
    world.admin_at = CONFIRMED_NEXT_DAY
    assert (await world.send(text="22/12")).rule_id == "AD-023"


async def test_a_cover_confirmed_before_its_end_date_is_created(world: _World) -> None:
    """R-K20, E-D013: Confirmar at 23:55 for that same day still creates the cover."""
    replies = await _confirm_late_cover(world, CONFIRMED_SAME_DAY)

    assert {r.rule_id for r in replies} == {"AD-025", "AD-026", "AD-027"}
    [cover] = await world.covers_of(LUIS.profile_id, CONFIRMED_SAME_DAY)
    assert cover.ends_at == COVER_ENDED


async def test_a_cover_that_names_gastos_gives_the_holder_gastos_until_it_ends(world: _World) -> None:
    """R-G1, R-K20: Ana's own gastos grant is passed on to Luis with the cover and gone when it ends."""
    async with world.pool.connection() as conn:
        await store.grant(conn, ANA.profile_id, "gastos", OWNER, FLOW_AT)

    await world.start_cover()

    during = {a for cover in await world.covers_of(LUIS.profile_id, AFTER_FLOW) for a in cover.areas}
    assert "gastos" in during
    after = await world.covers_of(LUIS.profile_id, COVER_ENDED)
    assert all("gastos" not in cover.areas for cover in after)


async def test_an_old_confirmar_starts_nothing_and_the_newer_one_still_works(world: _World) -> None:
    """R-K20: "Confirmar" acts only on the card it was shown with; an unmarked one is old too."""
    first = await world.to_confirmation(ANA_NAME, LUIS_NAME, COVER_DATE_TEXT)
    [old] = [b for b in first.buttons if b.title == "Confirmar"]
    second = await world.to_confirmation(LUIS_NAME, ANA_NAME, COVER_DATE_TEXT)

    for stale in (old.id, "ad_cok"):
        menu = await world.send(button_id=stale)
        assert menu.rule_id == "AD-001"
    assert await world.audit_count("cover_started") == 0
    assert await world.outbox("AD-026") == []

    [new] = [b for b in second.buttons if b.title == "Confirmar"]
    await world.deliver(ADMIN, button_id=new.id)

    assert await world.outbox("AD-026") == [ANA.profile_id]
    assert await world.outbox("AD-027") == [LUIS.profile_id]
