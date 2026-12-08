"""A database person with ``recibos`` reaches capture, through the Telegram webhook (R-U2, R-U3, R-U7).

The real ``receipts`` module and ``wiring.receipts`` intake, a stub for the module's Drive and Sheets
checks, real Postgres. ``p-1`` is the database person on Telegram id 7.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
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
from invoicebot.kernel.wiring import ModuleDeps, erp_wiring
from invoicebot.modules import AVAILABLE
from invoicebot.pipeline.handlers import MEGABYTE
from invoicebot.pipeline.intake import NO_ROLES, IntakeSettings
from invoicebot.rules.messages_es import PENDING_NONE
from invoicebot.store.db import Pool
from invoicebot.wiring import receipts

pytestmark = pytest.mark.asyncio(loop_scope="session")

EXAMPLE_CONFIG = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
WEBHOOK_KEY = "synthetic-telegram-key"
BOT_TOKEN = "123456" + ":ABC-fake-token"
MEDIA_MAX_BYTES = MediaMaxBytes(image=10 * MEGABYTE, pdf=10 * MEGABYTE, xml=MEGABYTE, zip=10 * MEGABYTE)
PERSON_ID = "p-1"
PERSON_TELEGRAM = 7
SEEDED_AT = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
RECEIPTS_YAML = """
enabled: [receipts]
modules:
  receipts:
    account: owner
    folder_id: "1ExampleReceiptsFolderId000"
    sheet: { spreadsheet_id: "1ExampleReceiptsSheetId0000", tab: "Recibos" }
"""


class _Google:
    """The module's Drive and Sheets checks, which only "Ajustes" calls."""

    async def look(self, file_id: str) -> None:
        raise AssertionError(file_id)

    async def tabs(self, spreadsheet_id: str) -> list[str]:
        raise AssertionError(spreadsheet_id)


@dataclass
class _App:
    """One test's webhook client and database."""

    client: httpx.AsyncClient
    pool: Pool
    start: datetime
    update_id: int = 1

    async def send(self, *, text: str | None = None, photo: bool = False) -> None:
        """POST one text or photo update from ``p-1``."""
        update_id = self.update_id
        self.update_id += 1
        message: dict[str, Any] = {
            "message_id": update_id,
            "from": {"id": PERSON_TELEGRAM},
            "chat": {"id": PERSON_TELEGRAM, "type": "private"},
            "date": int((self.start + timedelta(seconds=update_id)).timestamp()),
        }
        if text is not None:
            message["text"] = text
        if photo:
            message["photo"] = [{"file_id": "synthetic_photo", "file_size": 1024}]
        body = json.dumps({"update_id": update_id, "message": message}).encode()
        headers = {"X-Telegram-Bot-Api-Secret-Token": WEBHOOK_KEY}
        response = await self.client.post("/webhook/telegram", content=body, headers=headers)
        assert response.status_code == 200

    async def replies(self) -> list[tuple[str | None, str]]:
        """Return the (rule_id, text) queued for ``p-1``, oldest first."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT payload_json->>'rule_id', payload_json->>'text' FROM outbox "
                'WHERE "to" = %s ORDER BY id',
                (PERSON_ID,),
            )
            return [(row[0], row[1]) for row in await cur.fetchall()]

    async def invoices(self) -> int:
        """Return how many invoices ``p-1`` has."""
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT count(*) FROM invoices WHERE profile_id = %s", (PERSON_ID,))
            row = await cur.fetchone()
            assert row is not None
            return int(row[0])


def _config(owner_telegram: int) -> Config:
    cfg = load_config(EXAMPLE_CONFIG)
    owner = cfg.profiles[cfg.owner.profile].model_copy(update={"telegram_user_id": owner_telegram})
    return cfg.model_copy(update={"profiles": {cfg.owner.profile: owner}})


async def _clean(pool: Pool) -> None:
    async with pool.connection() as conn:
        for table in ("outbox", "k_grants", "k_audit", "k_focus", "k_people"):
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed table names
        await conn.execute(
            "DELETE FROM jobs WHERE invoice_id IN (SELECT id FROM invoices WHERE profile_id = %s)",
            (PERSON_ID,),
        )
        for table in ("messages", "invoices"):
            await conn.execute(f"DELETE FROM {table} WHERE profile_id = %s", (PERSON_ID,))  # noqa: S608
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (PERSON_ID,))
        await conn.execute("ALTER SEQUENCE k_person_seq RESTART")


async def _bot_api(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"ok": True, "result": True})


async def _build(pool: Pool, tmp_path: Path, erp_yaml: str, area: str | None) -> AsyncIterator[_App]:
    await _clean(pool)
    async with pool.connection() as conn:
        person = await store.add_db_person(
            conn, "Ana Ejemplo", telegram_user_id=PERSON_TELEGRAM, now=SEEDED_AT
        )
        if area is not None:
            await store.grant(conn, person.profile_id, area, person.profile_id, SEEDED_AT)
    cfg = _config(1_000_000_000 + int(uuid4().hex[:7], 16))
    (tmp_path / "erp.yaml").write_text(erp_yaml, encoding="utf-8")
    deps = ModuleDeps(
        sunat=None,  # type: ignore[arg-type]  # no module here asks SUNAT
        company_ruc=cfg.owner.ruc,
        receipt_folders=_Google(),  # type: ignore[arg-type]  # the two checks the settings call
        receipt_sheets=_Google(),  # type: ignore[arg-type]
        receipt_intake=partial(receipts.intake, cfg),
    )
    erp = await erp_wiring(pool, tmp_path, cfg, AVAILABLE, code_key=CODE_KEY, deps=deps)
    assert erp is not None
    settings = IntakeSettings(
        max_queued_per_sender=10, media_max_bytes=MEDIA_MAX_BYTES, timezone="America/Lima", roles=NO_ROLES
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(_bot_api)) as bot_http:
        app = FastAPI()
        app.include_router(
            make_router(
                TelegramWebhookDeps(
                    intake_deps=IntakeDeps(pool=pool, intake=settings, front_door=erp.front_door),
                    index=ProfileIndex.from_config(cfg, fallback=erp.services.db_senders.resolve),
                    owner_profile=cfg.owner.profile,
                    webhook_secret=WEBHOOK_KEY,
                    sender_hash_key="synthetic-hash-key",
                    client=TelegramClient(bot_http, token=BOT_TOKEN),
                )
            )
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            yield _App(client, pool, datetime.now(UTC) - timedelta(minutes=1))
    await _clean(pool)


@pytest_asyncio.fixture(loop_scope="session")
async def app(db_pool: Pool, tmp_path: Path) -> AsyncIterator[_App]:
    """Receipts on, ``p-1`` granted ``recibos``."""
    async for built in _build(db_pool, tmp_path, RECEIPTS_YAML, "recibos"):
        yield built


async def test_photo_from_a_receipt_user_becomes_their_invoice(app: _App) -> None:
    """R-U3: a photo reaches capture as the person's own invoice."""
    await app.send(photo=True)

    assert await app.invoices() == 1


async def test_pendientes_from_a_receipt_user_is_answered_by_capture(app: _App) -> None:
    """R-U3, R-U6: their own list."""
    await app.send(text="/pendientes")

    [(_, text)] = await app.replies()
    assert text == PENDING_NONE


@pytest.mark.parametrize(
    "text",
    [
        "/portal https://example.com",
        "/pagado 1 10",
        "/gaps",
        "/reiniciar",
        "/revisar 1",
        "/ayuda",
        "20000000009 F001-1",
    ],
)
async def test_anything_else_never_reaches_capture(app: _App, text: str) -> None:
    """R-U3: owner commands and document keys get K-018 and start nothing."""
    await app.send(text=text)

    assert [rule for rule, _ in await app.replies()] == ["K-018"]
    assert await app.invoices() == 0


async def test_without_the_area_a_photo_does_not_reach_capture(db_pool: Pool, tmp_path: Path) -> None:
    """R-U7, R-K21: the grant is what opens capture."""
    async for app in _build(db_pool, tmp_path, RECEIPTS_YAML, None):
        await app.send(photo=True)

        assert [rule for rule, _ in await app.replies()] == ["K-006"]
        assert await app.invoices() == 0


async def test_with_the_module_off_a_receipt_user_is_told(db_pool: Pool, tmp_path: Path) -> None:
    """R-U2: K-019 and nothing stored as a receipt."""
    async for app in _build(db_pool, tmp_path, "enabled: [admin]\n", "recibos"):
        await app.send(photo=True)

        assert [rule for rule, _ in await app.replies()] == ["K-019"]
        assert await app.invoices() == 0
