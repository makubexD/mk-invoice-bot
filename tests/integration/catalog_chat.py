"""The chat harness of the catalog flow tests: one person on one channel, through the ERP front door.

Real Bot API updates go through ``parse_update``, real Meta payloads through ``parse_webhook`` and
intake through ``persist``; replies are the outbox rows each message queued. A test module imports
the autouse ``clean_catalog_chat`` fixture together with :class:`CatalogChat`.
"""

from __future__ import annotations

import itertools
import json
import re
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

import pytest_asyncio
from code_key import CODE_KEY
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import COMPANY_ANEXOS, COMPANY_RUC, clear_catalog
from integration.expenses_fakes import FakeMedia
from invoicebot.api.intake_route import IntakeDeps, persist
from invoicebot.channels.base import Button, Document, InboundMessage, OutboundMessage
from invoicebot.channels.profiles import ProfileIndex
from invoicebot.channels.telegram.parse import parse_update
from invoicebot.channels.whatsapp.parse import parse_webhook
from invoicebot.config.loader import load_config
from invoicebot.config.models import Config, MediaMaxBytes
from invoicebot.kernel.files import SlowSlots
from invoicebot.kernel.front_door import FrontDoor
from invoicebot.kernel.live_settings import LiveSettings
from invoicebot.kernel.registry import Module
from invoicebot.kernel.store import add_db_person, db_now, grant
from invoicebot.kernel.wiring import ModuleDeps, ModuleFactory, erp_wiring
from invoicebot.pipeline.handlers import MEGABYTE
from invoicebot.pipeline.intake import NO_ROLES, IntakeSettings

type Channel = Literal["telegram", "whatsapp"]

CHANNELS: tuple[Channel, ...] = ("telegram", "whatsapp")
OWNER = "o"
OWNER_NAME = "Dueño"
SENDER = "daniel"
SENDER_NAME = "Daniel"
#: A database person who chats: added with the next ``p-<n>`` id and both channel addresses (R-K19).
DB_CHATTER = "ana"
#: A database person with no channel address, for the screens that list people.
DB_PERSON = "marta"
DB_PERSON_NAME = "Marta"

_EXAMPLE_CONFIG = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
_MAX_QUEUED = 10
_MEDIA_MAX_BYTES = MediaMaxBytes(image=10 * MEGABYTE, pdf=10 * MEGABYTE, xml=MEGABYTE, zip=10 * MEGABYTE)
_TIMEZONE = "America/Lima"
_HASH_KEY = "synthetic-hash-key"
#: A range of its own: messages are unique by update id, and other test modules count from 1.
_NEXT_UPDATE_ID = itertools.count(700_000_000)
#: Synthetic channel ids per profile: (WhatsApp number, Telegram user id).
_CHANNEL_IDS = {OWNER: ("51900000000", 7), SENDER: ("51900000001", 8), "ana": ("51900000002", 9)}


@dataclass(frozen=True)
class _File:
    """One file a person sends: its media id, name, MIME type, size and caption."""

    media_id: str
    name: str
    mime: str
    size: int
    caption: str


_PHOTO_MIMES = frozenset({"image/jpeg", "image/png"})
_NEED_SETTINGS = frozenset({"bank", "expenses", "receipts", "sales"})


@dataclass(frozen=True)
class Sent:
    """One outbox row a message queued."""

    text: str
    buttons: tuple[Button, ...]
    rule_id: str | None
    document: Document | None = None


class Replies(list[Sent]):
    """The rows one message queued, oldest first."""

    def texts_with(self, rule_id: str) -> list[str]:
        """Return the texts of the rows with ``rule_id``."""
        return [sent.text for sent in self if sent.rule_id == rule_id]


def _config() -> Config:
    """Return the example config with the test company and ``o`` and ``daniel`` as its only profiles."""
    cfg = load_config(_EXAMPLE_CONFIG)
    owner = cfg.profiles["yo"].model_copy(
        update={
            "name": OWNER_NAME,
            "whatsapp": _CHANNEL_IDS[OWNER][0],
            "telegram_user_id": _CHANNEL_IDS[OWNER][1],
        }
    )
    sender = cfg.profiles["asistente"].model_copy(
        update={
            "name": SENDER_NAME,
            "whatsapp": _CHANNEL_IDS[SENDER][0],
            "telegram_user_id": _CHANNEL_IDS[SENDER][1],
        }
    )
    return cfg.model_copy(
        update={
            "owner": cfg.owner.model_copy(update={"ruc": COMPANY_RUC, "profile": OWNER}),
            "profiles": {OWNER: owner, SENDER: sender},
        }
    )


def _payload_whatsapp(
    sender: str, received_at: datetime, text: str, button_id: str | None, file: _File | None = None
) -> dict[str, Any]:
    """Return a Meta webhook body carrying one text, button press or file."""
    message: dict[str, Any] = {
        "from": _CHANNEL_IDS[sender][0],
        "id": f"wamid.{uuid4().hex}",
        "timestamp": str(int(received_at.timestamp())),
    }
    if button_id is not None:
        message.update(
            type="interactive",
            interactive={"type": "button_reply", "button_reply": {"id": button_id, "title": "x"}},
        )
    elif file is not None and file.mime in _PHOTO_MIMES:
        message.update(
            type="image", image={"id": file.media_id, "mime_type": file.mime, "caption": file.caption}
        )
    elif file is not None:
        message.update(
            type="document", document={"id": file.media_id, "mime_type": file.mime, "filename": file.name}
        )
    else:
        message.update(type="text", text={"body": text})
    value = {"messaging_product": "whatsapp", "messages": [message]}
    return {
        "object": "whatsapp_business_account",
        "entry": [{"id": "WABA_ID", "changes": [{"field": "messages", "value": value}]}],
    }


def _payload_telegram(
    sender: str, received_at: datetime, text: str, button_id: str | None, file: _File | None = None
) -> dict[str, Any]:
    """Return a Bot API update carrying one text, button press or file."""
    update_id = next(_NEXT_UPDATE_ID)
    user_id = _CHANNEL_IDS[sender][1]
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
    }
    if file is None:
        message["text"] = text
    else:
        message["caption"] = file.caption
        if file.mime in _PHOTO_MIMES:
            message["photo"] = [{"file_id": file.media_id, "file_size": file.size}]
        else:
            message["document"] = {
                "file_id": file.media_id,
                "mime_type": file.mime,
                "file_name": file.name,
                "file_size": file.size,
            }
    return {"update_id": update_id, "message": message}


class CatalogChat:
    """One person (``sender``: ``o`` or ``daniel``) chatting with the ERP modules on one channel.

    The front door is built over ``factories``, all enabled in their order, on the first message.
    """

    def __init__(
        self,
        pool: AsyncConnectionPool[AsyncConnection[Any]],
        tmp_path: Path,
        channel: Channel,
        *,
        factories: Mapping[str, ModuleFactory],
        deps: ModuleDeps | None,
        sender: str,
    ) -> None:
        self._pool = pool
        self._tmp_path = tmp_path
        self._channel: Channel = channel
        self._factories = factories
        self._deps = deps
        self._sender = sender
        #: The catalog's ``company_anexos`` as (code, address); set before the first message.
        self.company_anexos: Sequence[tuple[str, str]] = COMPANY_ANEXOS
        #: Other modules' settings for the test ``erp.yaml``'s ``modules:``; set before the first message.
        self.erp_modules: dict[str, Any] = {}
        #: More top-level keys for that file, such as ``mail``; set before the first message.
        self.erp_keys: dict[str, Any] = {}
        self._cfg = _config()
        self._profile_id = sender
        self._intake: IntakeDeps | None = None
        #: The wiring's periodic loops, once built.
        self.periodic: Sequence[Any] = ()
        self._next_at: datetime | None = None
        self._last = Replies()
        self._message: InboundMessage | None = None

    def add_module(self, name: str, factory: ModuleFactory) -> None:
        """Enable one more module; only before the first message."""
        assert self._intake is None, "the front door is already built"
        self._factories = {**self._factories, name: factory}

    async def ready(self) -> str:
        """Build the front door now and return the sender's profile id (``p-<n>`` for ``DB_CHATTER``)."""
        if self._intake is None:
            self._intake = await self._open()
        return self._profile_id

    def at(self, when: datetime) -> None:
        """Set the time of the next payload only; WhatsApp and Telegram text keep whole seconds."""
        self._next_at = when

    @property
    def deps(self) -> ModuleDeps:
        """The seams the modules were built with, for a test that calls a module's function itself."""
        assert self._deps is not None
        return self._deps

    @property
    def slots(self) -> SlowSlots:
        """The slow-work slots the modules share, for a test that fills them."""
        assert self._deps is not None
        return self._deps.slots

    async def module(self, name: str) -> Module:
        """Return the built module ``name``, for a test that runs its timed tasks."""
        await self.ready()
        assert self._intake is not None
        assert self._intake.front_door is not None
        return self._intake.front_door.registry.by_name(name)

    async def front_door(self) -> FrontDoor:
        """Return the built front door, for a test that runs a kernel loop over its services and texts."""
        await self.ready()
        assert self._intake is not None
        assert self._intake.front_door is not None
        return self._intake.front_door

    async def live_settings(self) -> LiveSettings:
        """The settings in use, for a test that changes one."""
        await self.ready()
        assert self._intake is not None
        assert self._intake.front_door is not None
        return self._intake.front_door.registry.settings

    async def send(self, text: str) -> Replies:
        """Deliver one typed text and return the rows it queued."""
        return await self._deliver(text, None)

    async def press(self, button_id: str) -> Replies:
        """Deliver one button press and return the rows it queued."""
        return await self._deliver("", button_id)

    async def send_file(self, name: str, mime: str, data: bytes, *, caption: str = "") -> Replies:
        """Deliver one file on the channel's real payload and return the rows it queued.

        ``deps.media`` must be a ``FakeMedia``: the file's fresh media id is put there with its bytes.
        """
        media = self._deps.media if self._deps is not None else None
        assert isinstance(media, FakeMedia), "send_file needs ModuleDeps.media to be a FakeMedia"
        file = _File(f"m{uuid4().hex}", name, mime, len(data), caption)
        media.put(file.media_id, data, mime, name)
        return await self._deliver(caption, None, file)

    def button_for(self, base: str) -> str:
        """Return the one button id of the last replies that is ``base_<digits>``; fail if none or two."""
        pattern = re.compile(re.escape(base) + r"_[0-9]+")
        found = [b.id for sent in self._last for b in sent.buttons if pattern.fullmatch(b.id)]
        assert len(found) == 1, f"{len(found)} buttons match {base}_<digits>: {found}"
        return found[0]

    async def choose(self, base: str) -> Replies:
        """Press the one button of the last replies that is ``base_<digits>``."""
        return await self.press(self.button_for(base))

    async def redeliver(self) -> Replies:
        """Deliver the last message again, under the same external id, as a channel retry does."""
        assert self._message is not None, "nothing was delivered yet"
        return await self._persist(self._message)

    async def _deliver(self, text: str, button_id: str | None, file: _File | None = None) -> Replies:
        if self._intake is None:
            self._intake = await self._open()
        self._message = self._inbound(text, button_id, file)
        return await self._persist(self._message)

    async def _persist(self, message: InboundMessage) -> Replies:
        assert self._intake is not None
        async with self._pool.connection() as conn:
            cur = await conn.execute("SELECT coalesce(max(id), 0) FROM outbox")
            row = await cur.fetchone()
            assert row is not None
            last_id = row[0]
        await persist(self._intake, [message])
        assert self._intake.front_door is not None
        await self._intake.front_door.settle()
        async with self._pool.connection() as conn:
            cur = await conn.execute("SELECT payload_json FROM outbox WHERE id > %s ORDER BY id", (last_id,))
            queued = [OutboundMessage.model_validate(r[0]) for r in await cur.fetchall()]
        self._last = Replies(Sent(m.text, tuple(m.buttons), m.rule_id, m.document) for m in queued)
        return self._last

    async def _open(self) -> IntakeDeps:
        """Build the front door, then add ``daniel``'s compras grant and ``marta``."""
        if self._sender == DB_CHATTER:
            await self._add_chatter()
        # These cannot be built without their settings and seams, which only their own tests give.
        factories = {
            name: factory
            for name, factory in self._factories.items()
            if name not in _NEED_SETTINGS or name in self.erp_modules
        }
        enabled = ", ".join(factories)
        catalog = {"company_anexos": [{"code": c, "address": a} for c, a in self.company_anexos]}
        modules = {**self.erp_modules}
        if "catalog" in self._factories:
            modules["catalog"] = catalog
        # JSON is YAML, so the settings need no quoting care.
        keys = "".join(f"{key}: {json.dumps(value)}\n" for key, value in self.erp_keys.items())
        text = f"enabled: [{enabled}]\nmodules: {json.dumps(modules)}\n{keys}"
        (self._tmp_path / "erp.yaml").write_text(text, encoding="utf-8")
        erp = await erp_wiring(
            self._pool, self._tmp_path, self._cfg, factories, deps=self._deps, code_key=CODE_KEY
        )
        assert erp is not None
        self.periodic = erp.periodic
        async with self._pool.connection() as conn:
            now = await db_now(conn)
            await grant(conn, SENDER, "compras", OWNER, now)
            # A fixed id, which add_db_person cannot give; a second chat finds her already there.
            await conn.execute(
                "INSERT INTO k_people (profile_id, display_name, source, created_at) "
                "VALUES (%s, %s, 'db', %s) ON CONFLICT (profile_id) DO NOTHING",
                (DB_PERSON, DB_PERSON_NAME, now),
            )
        settings = IntakeSettings(
            max_queued_per_sender=_MAX_QUEUED,
            media_max_bytes=_MEDIA_MAX_BYTES,
            timezone=_TIMEZONE,
            roles=NO_ROLES,
        )
        return IntakeDeps(pool=self._pool, intake=settings, front_door=erp.front_door)

    async def _add_chatter(self) -> None:
        """Add ``DB_CHATTER`` with a ``gastos`` grant, before the wiring loads the database people."""
        whatsapp, telegram_user_id = _CHANNEL_IDS[DB_CHATTER]
        async with self._pool.connection() as conn:
            now = await db_now(conn)
            person = await add_db_person(
                conn, "Ana", telegram_user_id=telegram_user_id, whatsapp=whatsapp, now=now
            )
            await grant(conn, person.profile_id, "gastos", OWNER, now)
        self._profile_id = person.profile_id

    def _inbound(self, text: str, button_id: str | None, file: _File | None = None) -> InboundMessage:
        """Return the canonical message the channel parses from one text or press."""
        received_at = self._next_at or datetime.now(UTC)
        self._next_at = None
        assert self._intake is not None
        assert self._intake.front_door is not None
        # The database people, as the app resolves them (R-K19).
        people = self._intake.front_door.services.db_senders
        index = ProfileIndex.from_config(self._cfg, fallback=people.resolve)
        if self._channel == "whatsapp":
            parsed = parse_webhook(
                _payload_whatsapp(self._sender, received_at, text, button_id, file),
                index,
                owner_profile=OWNER,
                admin_profiles=frozenset(),
                sender_hash_key=_HASH_KEY,
            )
        else:
            parsed = parse_update(
                _payload_telegram(self._sender, received_at, text, button_id, file),
                index,
                owner_profile=OWNER,
                admin_profiles=frozenset(),
                sender_hash_key=_HASH_KEY,
                now=received_at,
            )
        assert len(parsed.messages) == 1
        return parsed.messages[0]


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean_catalog_chat(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> AsyncIterator[None]:
    """Give each test an empty catalog, no focus and clean kernel tables and outbox."""
    async with db_pool.connection() as conn:
        await clear_catalog(conn)
        for table in ("outbox", "k_grants", "k_audit", "k_focus", "k_screen", "k_people"):
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608  fixed table names above
        # Nothing runs capture's jobs here: left behind, they fill a sender's queue (BR-S01).
        await conn.execute(
            "DELETE FROM jobs WHERE invoice_id IN (SELECT id FROM invoices WHERE profile_id = ANY(%s))",
            ([OWNER, SENDER],),
        )
    yield
    async with db_pool.connection() as conn:
        # Leave no unsent reply or reply window behind for the tests of other modules.
        await conn.execute("DELETE FROM outbox")
        await conn.execute("DELETE FROM channel_windows WHERE recipient = ANY(%s)", ([OWNER, SENDER],))
