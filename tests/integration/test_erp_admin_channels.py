"""The admin module end to end on Telegram and WhatsApp, against real Postgres (R-K16, R-K18).

Real Bot API updates go through ``parse_update``, real Meta payloads through
``parse_webhook``, intake through ``persist`` with the ERP front door, and replies
through the outbox sender into a :class:`FakeChannel`.
"""

from __future__ import annotations

import itertools
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

import pytest
import pytest_asyncio
from code_key import CODE_KEY
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import FakeFolders, FakeMedia
from invoicebot.api.intake_route import IntakeDeps, persist
from invoicebot.channels.base import InboundMessage, OutboundMessage
from invoicebot.channels.fake import FakeChannel
from invoicebot.channels.profiles import ProfileIndex
from invoicebot.channels.telegram.parse import parse_update
from invoicebot.channels.whatsapp.parse import parse_webhook
from invoicebot.config.loader import load_config
from invoicebot.config.models import Config, MediaMaxBytes
from invoicebot.kernel.pdf_unlock import PdfLocked, UnlockedPdf
from invoicebot.kernel.store import sync_config_people
from invoicebot.kernel.wiring import ModuleDeps, erp_wiring
from invoicebot.modules import AVAILABLE
from invoicebot.pipeline.handlers import MEGABYTE
from invoicebot.pipeline.intake import NO_ROLES, IntakeSettings
from invoicebot.queue.outbox import OutboxSender

pytestmark = pytest.mark.asyncio(loop_scope="session")

type Channel = Literal["telegram", "whatsapp"]

CHANNELS: tuple[Channel, ...] = ("telegram", "whatsapp")
EXAMPLE_CONFIG = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
OWNER = "yo"
SENDER = "luis"
SENDER_NAME = "Luis"
MAX_QUEUED = 10
MEDIA_MAX_BYTES = MediaMaxBytes(image=10 * MEGABYTE, pdf=10 * MEGABYTE, xml=MEGABYTE, zip=10 * MEGABYTE)
TIMEZONE = "America/Lima"
HASH_KEY = "synthetic-hash-key"
#: R-K16: a button or list row title is at most 20 characters; a reply has 3 buttons, or a list of 10 rows.
TITLE_MAX_CHARS = 20
MAX_LIST_ROWS = 10
TEXT_WITH_BUTTONS_MAX_CHARS = 1024
#: Its own range: the owner's messages stay stored, and a repeated id is dropped as a redelivery (R-K7).
_NEXT_UPDATE_ID = itertools.count(7_000_000)
#: The bank's section with one account whose first month is long closed, so its statement is missing.
BANK_SETTINGS = """\
modules:
  bank:
    statements_folder_id: root
    accounts:
      - {code: BA-PEN, name: Banco A, currency: PEN, last4: "1234", bank_folder: Banco A,
         currency_folder: Soles, format: range, first_month: "2026-01", sheet_code: BA}
"""


class _Unlocker:
    """A PDF unlocker these tests never reach: no test here sends a file."""

    async def unlock(self, data: bytes, password_names: Sequence[str]) -> UnlockedPdf:
        raise PdfLocked


#: Synthetic channel ids per profile: (WhatsApp number, Telegram user id).
CHANNEL_IDS = {OWNER: ("51999999999", 100000001), SENDER: ("51977777777", 100000002)}


def _config() -> Config:
    """Return the example config with the owner and ``luis`` as its only profiles."""
    cfg = load_config(EXAMPLE_CONFIG)
    owner = cfg.profiles[OWNER].model_copy(
        update={"whatsapp": CHANNEL_IDS[OWNER][0], "telegram_user_id": CHANNEL_IDS[OWNER][1]}
    )
    sender = cfg.profiles["asistente"].model_copy(
        update={
            "name": SENDER_NAME,
            "whatsapp": CHANNEL_IDS[SENDER][0],
            "telegram_user_id": CHANNEL_IDS[SENDER][1],
        }
    )
    return cfg.model_copy(update={"profiles": {OWNER: owner, SENDER: sender}})


def _payload_whatsapp(sender: str, received_at: datetime, text: str, button_id: str | None) -> dict[str, Any]:
    """Return a Meta webhook body carrying one text or button press."""
    message: dict[str, Any] = {
        "from": CHANNEL_IDS[sender][0],
        "id": f"wamid.{uuid4().hex}",
        "timestamp": str(int(received_at.timestamp())),
    }
    if button_id is not None:
        message.update(
            type="interactive",
            interactive={"type": "button_reply", "button_reply": {"id": button_id, "title": "x"}},
        )
    else:
        message.update(type="text", text={"body": text})
    value = {"messaging_product": "whatsapp", "messages": [message]}
    return {
        "object": "whatsapp_business_account",
        "entry": [{"id": "WABA_ID", "changes": [{"field": "messages", "value": value}]}],
    }


def _payload_telegram(sender: str, received_at: datetime, text: str, button_id: str | None) -> dict[str, Any]:
    """Return a Bot API update carrying one text or button press."""
    update_id = next(_NEXT_UPDATE_ID)
    user_id = CHANNEL_IDS[sender][1]
    chat = {"id": user_id, "type": "private"}
    if button_id is not None:
        callback = {
            "id": f"cbq-{uuid4().hex}",
            "from": {"id": user_id},
            "data": button_id,
            "message": {"message_id": update_id, "chat": chat},
        }
        return {"update_id": update_id, "callback_query": callback}
    message = {
        "message_id": update_id,
        "from": {"id": user_id},
        "chat": chat,
        "date": int(received_at.timestamp()),
        "text": text,
    }
    return {"update_id": update_id, "message": message}


def _inbound(channel: Channel, cfg: Config, sender: str, text: str, button_id: str | None) -> InboundMessage:
    """Return the canonical message ``channel`` parses from one text or press."""
    received_at = datetime.now(UTC)
    index = ProfileIndex.from_config(cfg)
    if channel == "whatsapp":
        parsed = parse_webhook(
            _payload_whatsapp(sender, received_at, text, button_id),
            index,
            owner_profile=OWNER,
            admin_profiles=frozenset(),
            sender_hash_key=HASH_KEY,
        )
    else:
        parsed = parse_update(
            _payload_telegram(sender, received_at, text, button_id),
            index,
            owner_profile=OWNER,
            admin_profiles=frozenset(),
            sender_hash_key=HASH_KEY,
            now=received_at,
        )
    assert len(parsed.messages) == 1
    return parsed.messages[0]


@dataclass
class _Chats:
    """Drives one channel: sends as a profile, delivers the outbox and keeps every reply."""

    channel: Channel
    cfg: Config
    pool: AsyncConnectionPool[AsyncConnection[Any]]
    deps: IntakeDeps
    fake: FakeChannel = field(default_factory=FakeChannel)

    async def send(self, sender: str, *, text: str = "", button_id: str | None = None) -> OutboundMessage:
        """Deliver one message and return the single reply it produced."""
        before = len(self.fake.sent)
        await persist(self.deps, [_inbound(self.channel, self.cfg, sender, text, button_id)])
        sender_out = OutboxSender(self.pool, {self.channel: self.fake.transport()})
        assert await sender_out.send_pending() == 1
        assert len(self.fake.sent) == before + 1
        reply = self.fake.sent[-1]
        assert reply.channel == self.channel
        return reply

    async def press(self, sender: str, reply: OutboundMessage, title: str) -> OutboundMessage:
        """Press the button of ``reply`` titled ``title`` as ``sender``."""
        [button] = [b for b in reply.buttons if b.title == title]
        return await self.send(sender, button_id=button.id)

    async def open_person(self, who: str) -> OutboundMessage:
        """As the owner, open Permisos, then Ver permisos and the screen of ``who``; return AD-004."""
        menu = await self.send(OWNER, text="/admin")
        permissions = await self.press(OWNER, menu, "Permisos")
        assert permissions.rule_id == "AD-018"
        people = await self.press(OWNER, permissions, "Ver permisos")
        assert people.rule_id == "AD-003"
        person = await self.press(OWNER, people, who)
        assert person.rule_id == "AD-004"
        return person

    async def grants(self) -> list[tuple[str, str, str]]:
        """Return every (profile, area, covers) row of ``k_grants``."""
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT profile_id, area, covers_profile_id FROM k_grants")
            return [(r[0], r[1], r[2]) for r in await cur.fetchall()]

    async def audit_detail(self, action: str) -> object:
        """Return the detail of the one ``k_audit`` row with ``action``."""
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT detail FROM k_audit WHERE action = %s", (action,))
            [row] = await cur.fetchall()
        return row[0]

    async def audit_count(self) -> int:
        """Return the number of ``k_audit`` rows."""
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT count(*) FROM k_audit")
            row = await cur.fetchone()
            assert row is not None
            return int(row[0])


@pytest_asyncio.fixture(loop_scope="session")
async def chats(
    channel: Channel,
    catalog_enabled: bool,
    bank_enabled: bool,
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
) -> AsyncIterator[_Chats]:
    """Build the front door over clean kernel tables, with admin and, if asked, catalog and bank."""
    async with db_pool.connection() as conn:
        await clear_expenses(conn)  # the bank reads its filed statements
        for table in ("outbox", "k_grants", "k_audit", "k_focus", "k_people", "k_invites"):
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed table names
    cfg = _config()
    modules = {"admin": True, "catalog": catalog_enabled, "bank": bank_enabled}
    enabled = ", ".join(name for name, on in modules.items() if on)
    settings_text = BANK_SETTINGS if bank_enabled else ""
    (tmp_path / "erp.yaml").write_text(f"enabled: [{enabled}]\n{settings_text}", encoding="utf-8")
    deps = ModuleDeps(
        catalog_fake_sunat(),
        COMPANY_RUC,
        folders=FakeFolders("root"),
        media=FakeMedia(),
        pdf_unlocker=_Unlocker(),
    )
    erp = await erp_wiring(db_pool, tmp_path, cfg, AVAILABLE, deps=deps, code_key=CODE_KEY)
    assert erp is not None
    settings = IntakeSettings(
        max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE, roles=NO_ROLES
    )
    yield _Chats(channel, cfg, db_pool, IntakeDeps(pool=db_pool, intake=settings, front_door=erp.front_door))
    async with db_pool.connection() as conn:
        # The replies stamp real times on these windows; leave none for tests that read "yo"'s.
        await conn.execute("DELETE FROM channel_windows WHERE recipient = ANY(%s)", ([OWNER, SENDER],))


@pytest.fixture(params=CHANNELS)
def channel(request: pytest.FixtureRequest) -> Channel:
    """Run each test once per channel."""
    value: Channel = request.param
    return value


@pytest.fixture
def catalog_enabled() -> bool:
    """Leave the catalog off; a test turns it on by parametrizing this name."""
    return False


@pytest.fixture
def bank_enabled() -> bool:
    """Leave the bank off; a test turns it on by parametrizing this name."""
    return False


async def test_admin_command_shows_the_menu(chats: _Chats) -> None:
    """R-K18, R-A30: /admin from the owner replies AD-001 with its six rows and an Admin heading."""
    reply = await chats.send(OWNER, text="/admin")

    assert reply.rule_id == "AD-001"
    assert [b.title for b in reply.buttons] == [
        "Personas",
        "Permisos",
        "Mensajes",
        "Ajustes",
        "Módulos",
        "Salir",
    ]
    assert reply.text.startswith("Admin")


@pytest.mark.parametrize("catalog_enabled", [True])
async def test_menu_with_the_catalog_has_its_row(chats: _Chats) -> None:
    """R-C3, R-K16, R-A2: the catalog adds "Ajustes" for its setting and its own row."""
    reply = await chats.send(OWNER, text="/admin")

    assert reply.rule_id == "AD-001"
    titles = [b.title for b in reply.buttons]
    assert titles == ["Personas", "Permisos", "Mensajes", "Ajustes", "Módulos", "Catálogo", "Salir"]
    assert reply.buttons[5].id == "cat_open"


@pytest.mark.parametrize("catalog_enabled", [True])
async def test_catalogo_opens_the_catalog_home(chats: _Chats) -> None:
    """R-C3: pressing "Catálogo" in the admin menu replies CA-001."""
    menu = await chats.send(OWNER, text="/admin")

    reply = await chats.press(OWNER, menu, "Catálogo")

    assert reply.rule_id == "CA-001"


@pytest.mark.parametrize(
    ("catalog_enabled", "bank_enabled", "titles"),
    [
        (
            True,
            True,
            [
                "Personas",
                "Permisos",
                "Mensajes",
                "Ajustes",
                "Módulos",
                "Catálogo",
                "Estados de cuenta",
                "Salir",
            ],
        ),
        (
            False,
            True,
            ["Personas", "Permisos", "Mensajes", "Ajustes", "Módulos", "Estados de cuenta", "Salir"],
        ),
    ],
)
async def test_menu_with_the_bank_has_its_row_before_salir(chats: _Chats, titles: list[str]) -> None:
    """R-G29, R-K16: "Estados de cuenta" sits after "Catálogo" and before "Salir"."""
    reply = await chats.send(OWNER, text="/admin")

    assert [b.title for b in reply.buttons] == titles
    assert len(reply.buttons) <= MAX_LIST_ROWS
    assert all(len(b.title) <= TITLE_MAX_CHARS for b in reply.buttons)


@pytest.mark.parametrize("bank_enabled", [True])
async def test_estados_de_cuenta_opens_the_status(chats: _Chats) -> None:
    """R-G29: pressing "Estados de cuenta" in the admin menu says what is missing."""
    menu = await chats.send(OWNER, text="/admin")

    reply = await chats.press(OWNER, menu, "Estados de cuenta")

    assert reply.rule_id == "BA-003"


async def test_personas_lists_both_people(chats: _Chats) -> None:
    """R-K18: Personas replies AD-002 listing the owner and luis."""
    menu = await chats.send(OWNER, text="/admin")

    reply = await chats.press(OWNER, menu, "Personas")

    assert reply.rule_id == "AD-002"
    assert "Yo" in reply.text
    assert SENDER_NAME in reply.text


async def test_give_then_take_ventas(chats: _Chats) -> None:
    """R-K18, R-K13: Dar Ventas stores one grant and one audit row; Quitar Ventas removes the grant."""
    person = await chats.open_person(SENDER_NAME)

    given = await chats.press(OWNER, person, "Dar Ventas")

    assert given.rule_id == "AD-005"
    assert await chats.grants() == [(SENDER, "ventas", "")]
    assert await chats.audit_count() == 1

    taken = await chats.press(OWNER, given, "Quitar Ventas")

    assert taken.rule_id == "AD-006"
    assert await chats.grants() == []
    assert await chats.audit_detail("revoke") == {"before": "ventas", "via": chats.channel}


async def test_permisos_gives_and_takes_catalogo_and_audits_it(chats: _Chats) -> None:
    """R-C1, R-K13: "Dar Catálogo" stores one grant and one audit row; "Quitar Catálogo" removes it."""
    person = await chats.open_person(SENDER_NAME)
    assert len(person.buttons) <= MAX_LIST_ROWS

    given = await chats.press(OWNER, person, "Dar Catálogo")

    assert given.rule_id == "AD-005"
    assert await chats.grants() == [(SENDER, "catalogo", "")]
    assert await chats.audit_count() == 1
    assert len(given.buttons) <= MAX_LIST_ROWS

    taken = await chats.press(OWNER, given, "Quitar Catálogo")

    assert taken.rule_id == "AD-006"
    assert await chats.grants() == []


async def test_an_invite_neither_offers_catalogo_nor_takes_a_forged_choice(chats: _Chats) -> None:
    """R-C1, R-K22: an invite link works for whoever opens it, so it never carries ``catalogo``."""
    menu = await chats.send(OWNER, text="/admin")
    people = await chats.press(OWNER, menu, "Personas")
    asked = await chats.press(OWNER, people, "Invitar")
    assert asked.rule_id == "AD-008"
    choices = await chats.send(OWNER, text="Eva Ejemplo")
    assert choices.rule_id == "AD-009"
    assert [b.title for b in choices.buttons] == [
        "Ventas",
        "Compras",
        "Embarques",
        "Gastos",
        "Recibos",
        "Contenedor",
        "Listo",
        "Volver",
    ]

    forged = await chats.send(OWNER, button_id="ad_choose_catalogo")

    assert forged.rule_id == "AD-001"
    async with chats.pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_invites")
        assert await cur.fetchone() == (0,)
    assert await chats.grants() == []


async def test_owner_keeps_every_area(chats: _Chats) -> None:
    """R-K11, R-K18: Quitar Admin on the owner replies AD-007 and changes nothing."""
    person = await chats.open_person("Yo")

    refused = await chats.press(OWNER, person, "Quitar Admin")

    assert refused.rule_id == "AD-007"
    assert await chats.grants() == []
    assert await chats.audit_count() == 0


async def test_sender_without_admin_is_refused(chats: _Chats) -> None:
    """R-K18: /admin from luis, who holds no admin area, replies K-002."""
    reply = await chats.send(SENDER, text="/admin")

    assert reply.rule_id == "K-002"


async def test_every_reply_fits_the_channel_limits(chats: _Chats) -> None:
    """R-K16: across the flow, titles fit 20 characters and a reply has at most 3 buttons or 10 rows."""
    person = await chats.open_person(SENDER_NAME)
    given = await chats.press(OWNER, person, "Dar Ventas")
    await chats.press(OWNER, given, "Quitar Ventas")
    await chats.send(SENDER, text="/admin")

    assert len(chats.fake.sent) >= 6
    for reply in chats.fake.sent:
        assert all(len(button.title) <= TITLE_MAX_CHARS for button in reply.buttons)
        # More than 3 entries is a list, capped at MAX_LIST_ROWS rows.
        assert len(reply.buttons) <= MAX_LIST_ROWS


async def test_an_old_screen_acts_on_the_person_it_showed(chats: _Chats) -> None:
    """R-K18, R-K13: after another person is opened, a button on luis's older screen still changes luis."""
    old_screen = await chats.open_person(SENDER_NAME)
    await chats.open_person("Yo")

    given = await chats.press(OWNER, old_screen, "Dar Ventas")

    assert given.rule_id == "AD-005"
    assert SENDER_NAME in given.text
    assert await chats.grants() == [(SENDER, "ventas", "")]


async def test_a_revoke_that_changes_nothing_is_not_audited(chats: _Chats) -> None:
    """R-K13: a second Quitar on an area already taken writes no audit row."""
    person = await chats.open_person(SENDER_NAME)
    given = await chats.press(OWNER, person, "Dar Ventas")
    await chats.press(OWNER, given, "Quitar Ventas")

    again = await chats.press(OWNER, given, "Quitar Ventas")

    assert again.rule_id == "AD-006"
    assert await chats.audit_count() == 2


async def test_personas_with_many_people_fits_the_text_limit(chats: _Chats) -> None:
    """R-K16: Personas with many people stays within 1024 characters and says how many are left out."""
    many = {f"p{n:02d}": f"Persona con nombre largo {n:02d}" for n in range(60)}
    async with chats.pool.connection() as conn:
        await sync_config_people(conn, {OWNER: "Yo", SENDER: SENDER_NAME, **many}, datetime.now(UTC))
    menu = await chats.send(OWNER, text="/admin")

    reply = await chats.press(OWNER, menu, "Personas")

    assert reply.rule_id == "AD-002"
    assert len(reply.text) <= TEXT_WITH_BUTTONS_MAX_CHARS
    assert "más." in reply.text


async def test_every_area_and_its_rows_fit_one_whatsapp_list(chats: _Chats) -> None:
    """R-U1, R-K16, R-A15: the person screen offers Recibos behind "Más", at most 10 rows a list."""
    person = await chats.open_person("Yo")

    later = await chats.press(OWNER, person, "Más")

    assert "Quitar Recibos" in [button.title for button in later.buttons]
    assert max(len(person.buttons), len(later.buttons)) <= 10
