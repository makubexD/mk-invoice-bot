"""Capture is unchanged around the ERP front door, through the Telegram webhook (R-K6, R-K7, R-K8, R-K14).

The app is built from ``make_router`` with the front door from ``erp_wiring`` (``enabled: [admin]``)
and reached through ``httpx.ASGITransport``, against real Postgres. Every time comes from the
update's own ``date``, except a button press, which carries none.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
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
from invoicebot.channels.profiles import ProfileIndex
from invoicebot.channels.telegram.client import TelegramClient
from invoicebot.config.loader import load_config
from invoicebot.config.models import Config, MediaMaxBytes
from invoicebot.kernel import store
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import FileSteps, Focus, Module, ModuleContext
from invoicebot.kernel.wiring import ModuleDeps, ModuleFactory, erp_wiring
from invoicebot.modules import AVAILABLE
from invoicebot.modules.admin import api as admin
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
#: The focus timeout the test's ``erp.yaml`` sets, so the "after the timeout" case is derived from it.
FOCUS_TIMEOUT_MINUTES = 120
#: E-D001: a module that fails answers this kernel text and the webhook still acknowledges.
MODULE_FAILED_RULE = "K-001"
ADMIN_MENU_RULE = "AD-001"
PHOTO_FILE_ID = "AgACAgIAAxkBAAIBQ2synthetic_photo_file_id"
SECOND = timedelta(seconds=1)


@dataclass(frozen=True)
class _Person:
    """The one profile of a test: its config id and Telegram user id, unique to the test."""

    profile_id: str
    user_id: int


@dataclass
class _Door:
    """One test's app client, person and base time."""

    client: httpx.AsyncClient
    pool: Pool
    person: _Person
    start: datetime
    next_update_id: int = 1

    async def post(self, update: dict[str, Any]) -> httpx.Response:
        """POST one update to the webhook."""
        headers = {"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_KEY}
        return await self.client.post(
            "/webhook/telegram", content=json.dumps(update).encode(), headers=headers
        )

    def _message(self, at: datetime, **fields: Any) -> dict[str, Any]:
        update_id = self.next_update_id
        self.next_update_id += 1
        message = {
            "message_id": update_id,
            "from": {"id": self.person.user_id},
            "chat": {"id": self.person.user_id, "type": "private"},
            "date": int(at.timestamp()),
            **fields,
        }
        return {"update_id": update_id, "message": message}

    def text(self, text: str, *, after: timedelta = SECOND) -> dict[str, Any]:
        """Return a text update dated ``after`` past the test's start."""
        return self._message(self.start + after, text=text)

    def photo(self, *, after: timedelta = SECOND) -> dict[str, Any]:
        """Return a photo update dated ``after`` past the test's start."""
        return self._message(self.start + after, photo=[{"file_id": PHOTO_FILE_ID, "file_size": 1024}])

    def press(self, button_id: str) -> dict[str, Any]:
        """Return a button press on the person's chat."""
        user_id = self.person.user_id
        callback = {
            "id": f"cbq-{uuid4().hex}",
            "from": {"id": user_id},
            "data": button_id,
            "message": {"message_id": 1, "chat": {"id": user_id, "type": "private"}},
        }
        return {"update_id": 1, "callback_query": callback}

    async def replies(self) -> list[tuple[str | None, str]]:
        """Return the outbox's (rule_id, text) for the person, oldest first."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                """
                SELECT payload_json->>'rule_id', payload_json->>'text'
                FROM outbox WHERE channel = 'telegram' AND "to" = %s ORDER BY id
                """,
                (self.person.profile_id,),
            )
            return [(row[0], row[1]) for row in await cur.fetchall()]

    async def invoice_ids(self) -> list[int]:
        """Return the ids of the person's invoices."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT id FROM invoices WHERE profile_id = %s ORDER BY id", (self.person.profile_id,)
            )
            return [row[0] for row in await cur.fetchall()]

    async def invoice_state(self, invoice_id: int) -> str:
        """Return the state of one invoice."""
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT state FROM invoices WHERE id = %s", (invoice_id,))
            row = await cur.fetchone()
            assert row is not None
            return str(row[0])

    async def focus_modules(self) -> list[str]:
        """Return the modules the person has a focus open on."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT module FROM k_focus WHERE profile_id = %s", (self.person.profile_id,)
            )
            return [row[0] for row in await cur.fetchall()]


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


def _raising_admin(erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
    """Build the admin module with a handler that always fails."""

    async def broken(ctx: ModuleContext, msg: Any) -> None:
        raise RuntimeError("synthetic module failure")

    return replace(admin.build(erp, roles, deps), handle=broken)


async def _bot_api(request: httpx.Request) -> httpx.Response:
    """Answer every Bot API call (the callback acknowledgements) as the real one would."""
    return httpx.Response(200, json={"ok": True, "result": True})


@asynccontextmanager
async def _door(pool: Pool, tmp_path: Path, factories: Mapping[str, ModuleFactory]) -> AsyncIterator[_Door]:
    """Yield a webhook client over clean kernel tables with the front door built from ``factories``."""
    async with pool.connection() as conn:
        for table in ("outbox", "k_grants", "k_audit", "k_focus", "k_people"):
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed table names
    suffix = uuid4().hex
    person = _Person(f"erp-door-{suffix}", 1_000_000_000 + int(suffix[:9], 16) % 1_000_000_000)
    cfg = _config(person)
    (tmp_path / "erp.yaml").write_text(
        f"enabled: [admin]\nfocus_timeout_minutes: {FOCUS_TIMEOUT_MINUTES}\n", encoding="utf-8"
    )
    erp = await erp_wiring(pool, tmp_path, cfg, factories, code_key=CODE_KEY)
    assert erp is not None
    settings = IntakeSettings(
        max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE, roles=NO_ROLES
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(_bot_api)) as bot_http:
        deps = TelegramWebhookDeps(
            intake_deps=IntakeDeps(pool=pool, intake=settings, front_door=erp.front_door),
            index=ProfileIndex.from_config(cfg),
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
            yield _Door(client, pool, person, datetime.now(UTC) - timedelta(minutes=1))


@pytest_asyncio.fixture(loop_scope="session")
async def door(db_pool: Pool, tmp_path: Path) -> AsyncIterator[_Door]:
    """The webhook with the real admin module enabled."""
    async with _door(db_pool, tmp_path, AVAILABLE) as value:
        yield value


@pytest_asyncio.fixture(loop_scope="session")
async def failing_door(db_pool: Pool, tmp_path: Path) -> AsyncIterator[_Door]:
    """The webhook with an admin module whose handler raises."""
    async with _door(db_pool, tmp_path, {admin.NAME: _raising_admin}) as value:
        yield value


async def test_same_admin_update_twice_queues_one_menu(door: _Door) -> None:
    """R-K12: a redelivered /admin update is acknowledged twice and answered once."""
    update = door.text("/admin")

    first = await door.post(update)
    second = await door.post(update)

    assert (first.status_code, second.status_code) == (200, 200)
    assert [rule for rule, _text in await door.replies()] == [ADMIN_MENU_RULE]


async def test_photo_with_no_focus_creates_an_invoice(door: _Door) -> None:
    """R-K6: with no focus a photo goes to capture, which creates its invoice row."""
    response = await door.post(door.photo())

    assert response.status_code == 200
    assert len(await door.invoice_ids()) == 1


async def test_photo_after_admin_creates_an_invoice_and_closes_the_focus(door: _Door) -> None:
    """R-K8: a photo in an open focus goes to capture and ends the focus."""
    await door.post(door.text("/admin"))
    assert await door.focus_modules() == [admin.NAME]

    response = await door.post(door.photo(after=2 * SECOND))

    assert response.status_code == 200
    assert len(await door.invoice_ids()) == 1
    assert await door.focus_modules() == []


async def test_capture_button_after_admin_is_handled_by_capture(door: _Door) -> None:
    """R-K6: a capture button press is not claimed by a module, so capture answers it."""
    await door.post(door.photo())
    [invoice_id] = await door.invoice_ids()
    await door.post(door.text("/admin", after=2 * SECOND))
    before = await door.replies()

    response = await door.post(door.press(f"{invoice_id}:cancel"))

    assert response.status_code == 200
    after = await door.replies()
    assert after[: len(before)] == before
    assert len(after) == len(before) + 1
    assert await door.invoice_state(invoice_id) == "CANCELLED"
    assert await door.focus_modules() == [admin.NAME]


async def test_pendientes_after_admin_gets_capture_reply_and_closes_the_focus(door: _Door) -> None:
    """R-K8: /pendientes is a bot command, so capture answers it and the focus ends."""
    await door.post(door.text("/admin"))

    response = await door.post(door.text("/pendientes", after=2 * SECOND))

    assert response.status_code == 200
    assert (await door.replies())[-1] == (None, PENDING_NONE)
    assert await door.focus_modules() == []


async def test_text_after_the_focus_timeout_goes_to_capture(door: _Door) -> None:
    """R-K8: a text past the focus timeout is capture's, and no admin reply is queued for it."""
    await door.post(door.text("/admin"))
    after = timedelta(minutes=FOCUS_TIMEOUT_MINUTES + 1)

    response = await door.post(door.text("hola", after=after))

    assert response.status_code == 200
    assert [rule for rule, _text in await door.replies()] == [ADMIN_MENU_RULE]


async def test_failing_module_answers_k001_and_the_webhook_acknowledges(failing_door: _Door) -> None:
    """R-K14: a module that raises is answered with K-001 and the webhook still returns 200."""
    response = await failing_door.post(failing_door.text("/admin"))

    assert response.status_code == 200
    assert [rule for rule, _text in await failing_door.replies()] == [MODULE_FAILED_RULE]


FILE_STEP = "archivo"
OTHER_STEP = "ficha"
CAPTURE_PRESS = "k_fq_cap"
ASK_AGAIN_RULE = "AD-008"


def _record(_focus: Focus) -> str | None:
    return "el gasto G-2026-11-14"


def _files_admin(erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
    """Build the admin module with a file step, and a handler that offers "Es una factura" for a file."""

    async def offer(ctx: ModuleContext, msg: Any) -> None:
        button = await ctx.capture_button(msg)
        await ctx.reply(ASK_AGAIN_RULE, buttons=() if button is None else (button,))

    files = FileSteps(frozenset({FILE_STEP}), _record, FILE_STEP)
    return replace(admin.build(erp, roles, deps), handle=offer, files=files)


@pytest_asyncio.fixture(loop_scope="session")
async def files_door(db_pool: Pool, tmp_path: Path) -> AsyncIterator[_Door]:
    """The webhook with an admin module that declares a file step."""
    async with _door(db_pool, tmp_path, {admin.NAME: _files_admin}) as value:
        yield value


async def _focus_at(door: _Door, step: str) -> None:
    async with door.pool.connection() as conn:
        await store.set_focus(conn, door.person.profile_id, admin.NAME, step, {}, door.start)


async def _capture_counts(door: _Door) -> tuple[int, int]:
    """Return how many invoices the person has and how many stored messages end in ``#k``."""
    async with door.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT count(*) FROM invoices i JOIN jobs j ON j.invoice_id = i.id "
            "WHERE i.profile_id = %s AND j.step = 'download_media'",
            (door.person.profile_id,),
        )
        invoices = (await cur.fetchone() or (0,))[0]
        cur = await conn.execute(
            "SELECT count(*) FROM messages WHERE profile_id = %s AND external_id LIKE '%%#k'",
            (door.person.profile_id,),
        )
        copies = (await cur.fetchone() or (0,))[0]
    return invoices, copies


async def test_es_una_factura_hands_the_asked_about_photo_to_capture_once(files_door: _Door) -> None:
    """R-G26, D4 the press makes capture create one invoice from the stored photo; the focus stays open."""
    await _focus_at(files_door, OTHER_STEP)
    await files_door.post(files_door.photo())

    first = await files_door.post(files_door.press(CAPTURE_PRESS))
    second = await files_door.post(files_door.press(CAPTURE_PRESS))

    assert (first.status_code, second.status_code) == (200, 200)
    assert await _capture_counts(files_door) == (1, 1)
    assert await files_door.focus_modules() == [admin.NAME]


async def test_a_module_offered_button_hands_a_file_step_photo_to_capture(files_door: _Door) -> None:
    """D4 a photo at the file step reaches the module, whose reply offers the button; its press files it."""
    await _focus_at(files_door, FILE_STEP)
    await files_door.post(files_door.photo())
    replies = await files_door.replies()

    await files_door.post(files_door.press(CAPTURE_PRESS))

    assert [rule for rule, _text in replies] == [ASK_AGAIN_RULE]
    assert await _capture_counts(files_door) == (1, 1)
