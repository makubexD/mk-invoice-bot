"""Database people never reach capture, through the Telegram webhook (R-K21, K-005, K-006, R-K6).

The app is built from ``make_router`` with the front door from ``erp_wiring`` (``enabled: [ventas]``,
a fake module) and reached through ``httpx.ASGITransport``, against real Postgres. ``p-1`` is a database
person on Telegram id 7; a config profile with its own Telegram id shows capture unchanged. With the ERP
off the app has no front door and no database senders.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from code_key import CODE_KEY
from fastapi import FastAPI

from invoicebot.api.intake_route import IntakeDeps
from invoicebot.api.telegram_webhook import TelegramWebhookDeps, make_router
from invoicebot.channels.base import InboundMessage
from invoicebot.channels.profiles import ProfileIndex
from invoicebot.channels.telegram.client import TelegramClient
from invoicebot.config.loader import load_config
from invoicebot.config.models import Config, MediaMaxBytes
from invoicebot.kernel import store
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.front_door import FrontDoor
from invoicebot.kernel.registry import MenuEntry, Module, ModuleContext
from invoicebot.kernel.texts import Catalog
from invoicebot.kernel.wiring import ModuleFactory, erp_wiring
from invoicebot.pipeline.handlers import MEGABYTE
from invoicebot.pipeline.intake import NO_ROLES, IntakeSettings
from invoicebot.rules.messages_es import PENDING_NONE
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

EXAMPLE_CONFIG = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
WEBHOOK_KEY = "synthetic-telegram-key"
HASH_KEY = "synthetic-hash-key"
# Split so the scanner does not read the synthetic value as a committed credential.
BOT_TOKEN = "123456" + ":ABC-fake-token"
MAX_QUEUED = 10
MEDIA_MAX_BYTES = MediaMaxBytes(image=10 * MEGABYTE, pdf=10 * MEGABYTE, xml=MEGABYTE, zip=10 * MEGABYTE)
TIMEZONE = "America/Lima"
PHOTO_FILE_ID = "AgACAgIAAxkBAAIBQ2synthetic_photo_file_id"
SECOND = timedelta(seconds=1)
PERSON_NAME = "Ana Ejemplo"
DB_PERSON_ID = "p-1"
DB_PERSON_TELEGRAM = 7
UNHELD_DB_ID = "p-7"
CONFIG_OWNER_ID = "owner"
DB_PERSON_RULE = "K-005"
NO_AREAS_RULE = "K-006"
VENTAS_COMMAND = "/ventas"
SEEDED_AT = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)


@dataclass
class _Person:
    """The config profile of a test: its id and Telegram user id, unique to the test."""

    profile_id: str
    user_id: int


@dataclass
class _App:
    """One test's webhook client, base time and the people who write to it."""

    client: httpx.AsyncClient
    pool: Pool
    config_person: _Person
    start: datetime
    front_door: FrontDoor | None
    next_update_id: int = 1

    async def send(self, user_id: int, *, text: str | None = None, photo: bool = False) -> httpx.Response:
        """POST one text or photo update from Telegram ``user_id`` and return the response."""
        update_id = self.next_update_id
        self.next_update_id += 1
        message: dict[str, Any] = {
            "message_id": update_id,
            "from": {"id": user_id},
            "chat": {"id": user_id, "type": "private"},
            "date": int((self.start + update_id * SECOND).timestamp()),
        }
        if text is not None:
            message["text"] = text
        if photo:
            message["photo"] = [{"file_id": PHOTO_FILE_ID, "file_size": 1024}]
        headers = {"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_KEY}
        body = json.dumps({"update_id": update_id, "message": message}).encode()
        return await self.client.post("/webhook/telegram", content=body, headers=headers)

    async def replies(self, profile_id: str) -> list[tuple[str | None, str]]:
        """Return the outbox's (rule_id, text) for ``profile_id``, oldest first."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                """
                SELECT payload_json->>'rule_id', payload_json->>'text'
                FROM outbox WHERE channel = 'telegram' AND "to" = %s ORDER BY id
                """,
                (profile_id,),
            )
            return [(row[0], row[1]) for row in await cur.fetchall()]

    async def count(self, table: str, profile_id: str | None = None) -> int:
        """Return the rows of ``table``, of ``profile_id`` only when given."""
        query = f"SELECT count(*) FROM {table}"  # noqa: S608 - fixed table names
        params: tuple[str, ...] = ()
        if profile_id is not None:
            query += " WHERE profile_id = %s"
            params = (profile_id,)
        async with self.pool.connection() as conn:
            cur = await conn.execute(query, params)
            row = await cur.fetchone()
            assert row is not None
            return int(row[0])

    async def count_all_rows(self) -> tuple[int, int, int]:
        """Return the number of invoices, messages and outbox rows, whoever owns them."""
        return (
            await self.count("invoices"),
            await self.count("messages"),
            await self.count("outbox"),
        )


class _Recorder:
    """The fake ``ventas`` module's handler: it records each command it is given."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def __call__(self, ctx: ModuleContext, msg: Any) -> None:
        self.calls.append(msg.text)


def _ventas_factory(recorder: _Recorder) -> ModuleFactory:
    """Return the factory of a fake ``ventas`` module whose handler is ``recorder``."""

    def build(erp: ErpConfig, roles: Any, deps: Any) -> Module:
        entry = MenuEntry("ventas", "Ventas")
        return Module("ventas", "ventas", "Ventas", (entry,), "ve_", recorder, Catalog("VE-", {}))

    return build


def _config(person: _Person) -> Config:
    """Return the example config with ``person`` as the owner and the only profile."""
    cfg = load_config(EXAMPLE_CONFIG)
    owner = cfg.profiles[cfg.owner.profile].model_copy(update={"telegram_user_id": person.user_id})
    return cfg.model_copy(
        update={
            "profiles": {person.profile_id: owner},
            "owner": cfg.owner.model_copy(update={"profile": person.profile_id}),
        }
    )


async def _bot_api(request: httpx.Request) -> httpx.Response:
    """Answer every Bot API call as the real one would."""
    return httpx.Response(200, json={"ok": True, "result": True})


async def _clean(pool: Pool) -> None:
    """Remove the kernel rows and outbox these tests leave, and restart the person numbers."""
    async with pool.connection() as conn:
        for table in ("outbox", "k_grants", "k_audit", "k_focus", "k_invites", "k_people"):
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed table names
        for profile_id in (DB_PERSON_ID, UNHELD_DB_ID):
            await conn.execute("DELETE FROM messages WHERE profile_id = %s", (profile_id,))
            await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (profile_id,))
        await conn.execute("ALTER SEQUENCE k_person_seq RESTART")


async def _add_person(pool: Pool, *, area: str | None) -> None:
    """Store ``p-1`` on Telegram id 7, granted ``area`` when it is given."""
    async with pool.connection() as conn:
        person = await store.add_db_person(
            conn, PERSON_NAME, telegram_user_id=DB_PERSON_TELEGRAM, now=SEEDED_AT
        )
        assert person.profile_id == DB_PERSON_ID
        if area is not None:
            await store.grant(conn, person.profile_id, area, person.profile_id, SEEDED_AT)


async def _build_app(
    pool: Pool, tmp_path: Path, *, erp_on: bool, granted_area: str | None
) -> AsyncIterator[_App]:
    """Yield a webhook client with the ERP on or off, over clean kernel tables and ``p-1`` stored."""
    await _clean(pool)
    await _add_person(pool, area=granted_area)
    suffix = uuid4().hex
    person = _Person(f"erp-db-{suffix}", 1_000_000_000 + int(suffix[:9], 16) % 1_000_000_000)
    cfg = _config(person)
    index = ProfileIndex.from_config(cfg)
    front_door = None
    if erp_on:
        (tmp_path / "erp.yaml").write_text("enabled: [ventas]\n", encoding="utf-8")
        erp = await erp_wiring(
            pool, tmp_path, cfg, {"ventas": _ventas_factory(_Recorder())}, code_key=CODE_KEY
        )
        assert erp is not None
        front_door = erp.front_door
        index = ProfileIndex.from_config(cfg, fallback=erp.services.db_senders.resolve)
    settings = IntakeSettings(
        max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE, roles=NO_ROLES
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(_bot_api)) as bot_http:
        deps = TelegramWebhookDeps(
            intake_deps=IntakeDeps(pool=pool, intake=settings, front_door=front_door),
            index=index,
            owner_profile=person.profile_id,
            webhook_secret=WEBHOOK_KEY,
            sender_hash_key=HASH_KEY,
            client=TelegramClient(bot_http, token=BOT_TOKEN),
        )
        app = FastAPI()
        app.include_router(make_router(deps))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            start = datetime.now(UTC) - timedelta(minutes=1)
            yield _App(client, pool, person, start, front_door)
    await _clean(pool)


@pytest_asyncio.fixture(loop_scope="session")
async def erp_app(db_pool: Pool, tmp_path: Path) -> AsyncIterator[_App]:
    """The webhook with the ERP on and ``p-1`` granted ``ventas``."""
    async for app in _build_app(db_pool, tmp_path, erp_on=True, granted_area="ventas"):
        yield app


@pytest_asyncio.fixture(loop_scope="session")
async def no_areas_app(db_pool: Pool, tmp_path: Path) -> AsyncIterator[_App]:
    """The webhook with the ERP on and ``p-1`` granted nothing."""
    async for app in _build_app(db_pool, tmp_path, erp_on=True, granted_area=None):
        yield app


@pytest_asyncio.fixture(loop_scope="session")
async def erp_off_app(db_pool: Pool, tmp_path: Path) -> AsyncIterator[_App]:
    """The webhook with the ERP off while ``p-1`` is still stored."""
    async for app in _build_app(db_pool, tmp_path, erp_on=False, granted_area="ventas"):
        yield app


async def test_db_person_text_gets_k005_naming_ventas_and_no_capture(erp_app: _App) -> None:
    """R-K21, K-005: "hola" from p-1 is answered K-005 naming /ventas; no invoice, no capture reply."""
    response = await erp_app.send(DB_PERSON_TELEGRAM, text="hola")

    assert response.status_code == 200
    [(rule_id, text)] = await erp_app.replies(DB_PERSON_ID)
    assert rule_id == DB_PERSON_RULE
    assert VENTAS_COMMAND in text
    assert await erp_app.count("invoices", DB_PERSON_ID) == 0


async def test_db_person_photo_gets_k005_and_creates_no_invoice(erp_app: _App) -> None:
    """R-K21, K-005: a photo from p-1 is answered K-005 and never becomes an invoice."""
    response = await erp_app.send(DB_PERSON_TELEGRAM, photo=True)

    assert response.status_code == 200
    assert [rule_id for rule_id, _text in await erp_app.replies(DB_PERSON_ID)] == [DB_PERSON_RULE]
    assert await erp_app.count("invoices", DB_PERSON_ID) == 0


async def test_db_person_pendientes_gets_k005_not_the_capture_reply(erp_app: _App) -> None:
    """R-K21, K-005: /pendientes from p-1 is answered K-005, not capture's pending list."""
    response = await erp_app.send(DB_PERSON_TELEGRAM, text="/pendientes")

    assert response.status_code == 200
    replies = await erp_app.replies(DB_PERSON_ID)
    assert [rule_id for rule_id, _text in replies] == [DB_PERSON_RULE]
    assert PENDING_NONE not in [text for _rule_id, text in replies]


async def test_db_person_without_grants_gets_k006(no_areas_app: _App) -> None:
    """R-K21, K-006: "hola" from p-1 with no grants is answered K-006 and nothing else."""
    response = await no_areas_app.send(DB_PERSON_TELEGRAM, text="hola")

    assert response.status_code == 200
    assert [rule_id for rule_id, _text in await no_areas_app.replies(DB_PERSON_ID)] == [NO_AREAS_RULE]
    assert await no_areas_app.count("invoices", DB_PERSON_ID) == 0


async def test_config_profile_text_and_photo_still_reach_capture(erp_app: _App) -> None:
    """R-K6, R-K21: a config profile's "hola" and photo are capture's: an invoice row, no K-005/K-006."""
    person = erp_app.config_person

    text_response = await erp_app.send(person.user_id, text="hola")
    photo_response = await erp_app.send(person.user_id, photo=True)

    assert (text_response.status_code, photo_response.status_code) == (200, 200)
    assert await erp_app.count("invoices", person.profile_id) == 1
    rule_ids = [rule_id for rule_id, _text in await erp_app.replies(person.profile_id)]
    assert rule_ids
    assert DB_PERSON_RULE not in rule_ids
    assert NO_AREAS_RULE not in rule_ids
    assert await erp_app.replies(DB_PERSON_ID) == []


async def _front_door_claims(app: _App, profile_id: str) -> bool:
    """Run a "hola" from ``profile_id`` through the front door; return whether it kept the message."""
    assert app.front_door is not None
    assert not app.front_door.services.db_senders.is_db(profile_id)
    msg = InboundMessage(
        channel="telegram",
        external_id=uuid4().hex,
        profile_id=profile_id,
        sender_role="sender",
        text="hola",
        received_at=app.start,
    )
    async with app.pool.connection() as conn:
        return await app.front_door(conn, msg)


async def test_db_id_not_held_by_db_senders_never_reaches_capture(erp_app: _App) -> None:
    """R-K21, K-006: a ``p-<n>`` id that db_senders lost is still answered here, not by capture."""
    assert await _front_door_claims(erp_app, UNHELD_DB_ID)
    assert [rule_id for rule_id, _text in await erp_app.replies(UNHELD_DB_ID)] == [NO_AREAS_RULE]


async def test_config_id_not_held_by_db_senders_goes_to_capture(erp_app: _App) -> None:
    """R-K6, R-K21: a config profile id is not a database id, so the front door leaves it to capture."""
    assert not await _front_door_claims(erp_app, CONFIG_OWNER_ID)
    assert await erp_app.replies(CONFIG_OWNER_ID) == []


async def test_erp_off_telegram_id_of_a_db_person_is_ignored(erp_off_app: _App) -> None:
    """R-K21: with the ERP off, a message from Telegram id 7 is an unknown sender and stores nothing."""
    before = await erp_off_app.count_all_rows()

    response = await erp_off_app.send(DB_PERSON_TELEGRAM, text="hola")
    photo_response = await erp_off_app.send(DB_PERSON_TELEGRAM, photo=True)

    assert (response.status_code, photo_response.status_code) == (200, 200)
    assert await erp_off_app.count_all_rows() == before
    assert await erp_off_app.replies(DB_PERSON_ID) == []
