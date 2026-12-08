"""A database person with ``recibos`` reaches capture, through the Telegram webhook (R-U2, R-U3, R-U7).

The real ``receipts`` module and ``wiring.receipts`` intake, a stub for the module's Drive and Sheets
checks, real Postgres. ``p-1`` is the database person on Telegram id 7.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import cv2
import httpx
import numpy as np
import pytest
import pytest_asyncio
from code_key import CODE_KEY
from fastapi import FastAPI

from invoicebot.api.intake_route import IntakeDeps
from invoicebot.api.telegram_webhook import TelegramWebhookDeps, make_router
from invoicebot.app import _for_receipt_users, _ViewSteps
from invoicebot.channels.profiles import ProfileIndex
from invoicebot.channels.telegram.client import TelegramClient
from invoicebot.config.loader import load_config
from invoicebot.config.models import Config, MediaMaxBytes, StoreDirectory
from invoicebot.kernel import store
from invoicebot.kernel.context import queue_welcome
from invoicebot.kernel.wiring import ErpWiring, ModuleDeps, erp_wiring
from invoicebot.modules import AVAILABLE
from invoicebot.pipeline.extract import ROUTE_STEP
from invoicebot.pipeline.handlers import EXTRACT_STEP, MEGABYTE
from invoicebot.pipeline.intake import NO_ROLES, IntakeSettings
from invoicebot.pipeline.outgoing import Addressee
from invoicebot.pipeline.steps import DELIVER_STEP, FETCH_STEP
from invoicebot.pipeline.validate import VALIDATE_STEP
from invoicebot.queue.jobs import Job, enqueue
from invoicebot.queue.worker import Handler
from invoicebot.rules.messages_es import PENDING_NONE
from invoicebot.sandbox import HelperPrefixes
from invoicebot.settings import Settings
from invoicebot.store.db import Pool
from invoicebot.store.invoices import FileRecord, add_file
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
    """The module's Drive and Sheets checks: "Ajustes", and the header look before a receipt's row."""

    async def is_empty(self, spreadsheet_id: str, tab: str) -> bool:
        return False  # the tab already has its header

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
    cfg: Config
    erp: ErpWiring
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
        for table in ("jobs", "files", "events", "fetch_attempts", "pending_actions"):
            await conn.execute(
                f"DELETE FROM {table} WHERE invoice_id IN (SELECT id FROM invoices WHERE profile_id = %s)",  # noqa: S608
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
            yield _App(client, pool, datetime.now(UTC) - timedelta(minutes=1), cfg, erp)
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


PARSING_RULES = Path(__file__).resolve().parents[2] / "config" / "parsing_rules.yaml"
#: From tests/synthetic_rucs.txt; no real RUC may appear here.
ISSUER_RUC = "20000000001"
SHEET = "/v4/spreadsheets/1ExampleReceiptsSheetId0000"
FOLDER = "Ana Ejemplo (p-1)"


class _Tokens:
    async def token(self) -> str:
        return "synthetic-bearer-value"


class _Backend:
    """Drive and Sheets over ``httpx.MockTransport``: the folders made and the rows appended."""

    def __init__(self) -> None:
        self.requests = 0
        self.folders: list[str] = []
        self.rows: list[list[str]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests += 1
        path = request.url.path
        if path == "/drive/v3/files" and request.method == "GET":
            return httpx.Response(200, json={"files": []})
        if path == "/drive/v3/files":
            self.folders.append(json.loads(request.content)["name"])
            return httpx.Response(200, json={"id": f"folder_{len(self.folders):012d}"})
        if path == "/upload/drive/v3/files":
            link = "https://drive.google.com/file/d/file_1/view"
            return httpx.Response(200, json={"id": "file_000000000001", "webViewLink": link})
        return self._sheets(request, path)

    def _sheets(self, request: httpx.Request, path: str) -> httpx.Response:
        if path == SHEET:
            return httpx.Response(200, json={"sheets": [{"properties": {"sheetId": 1, "title": "Recibos"}}]})
        if "/values/" not in path:
            return httpx.Response(404)
        if request.method == "GET":
            return httpx.Response(200, json={"values": [["Clave"], *self.rows]})
        self.rows.append(json.loads(request.content)["values"][0])
        row = len(self.rows) + 1
        return httpx.Response(200, json={"updates": {"updatedRange": f"Recibos!A{row}:L{row}"}})


async def _read_receipt(app: _App, tmp_path: Path, buyer: str) -> int:
    """Send a photo as ``p-1``, then store the download: a picture whose QR names ``buyer``."""
    await app.send(photo=True)
    today = datetime.now(ZoneInfo(app.cfg.owner.timezone)).date().isoformat()
    code = cv2.QRCodeEncoder.create().encode(f"{ISSUER_RUC}|01|F001|91001|7.61|49.90|{today}|6|{buyer}")
    code = cv2.resize(code, None, fx=6, fy=6, interpolation=cv2.INTER_NEAREST)
    canvas = np.full((800, 800), 255, dtype=np.uint8)
    canvas[100 : 100 + code.shape[0], 100 : 100 + code.shape[1]] = code
    data = cv2.imencode(".png", canvas)[1].tobytes()
    photo = tmp_path / "receipt.png"
    photo.write_bytes(data)
    async with app.pool.connection() as conn, conn.transaction():
        cur = await conn.execute("SELECT id FROM invoices WHERE profile_id = %s", (PERSON_ID,))
        row = await cur.fetchone()
        assert row is not None
        invoice_id = int(row[0])
        digest = hashlib.sha256(data).hexdigest()
        await add_file(conn, invoice_id, FileRecord("photo", str(photo), "ref", digest, len(data)))
        await enqueue(conn, invoice_id, EXTRACT_STEP)
    return invoice_id


async def _run(app: _App, handlers: dict[str, Handler], invoice_id: int, step: str) -> tuple[str, str | None]:
    """Run the invoice's newest ``step`` job and return its ``(state, rule_id)``."""
    async with app.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT max(id) FROM jobs WHERE invoice_id = %s AND step = %s", (invoice_id, step)
        )
        found = await cur.fetchone()
    assert found is not None
    assert found[0] is not None
    await handlers[step](Job(int(found[0]), invoice_id, step, 0, 0, datetime.now(UTC)))
    async with app.pool.connection() as conn:
        cur = await conn.execute("SELECT state, rule_id FROM invoices WHERE id = %s", (invoice_id,))
        row = await cur.fetchone()
    assert row is not None
    return str(row[0]), row[1]


def _handlers(app: _App, tmp_path: Path, http: httpx.AsyncClient, ran: list[int]) -> dict[str, Handler]:
    """The app's own wrapping, over owner handlers that only record the jobs they get."""

    async def owners(job: Job) -> None:
        ran.append(job.invoice_id)

    steps = _ViewSteps(
        app.pool,
        Settings(data_dir=tmp_path, parsing_rules_path=PARSING_RULES),
        HelperPrefixes(image=(), browser=()),
        StoreDirectory(stores={}, portals={}),
        http,
        None,
        {},
        {"owner": _Tokens()},
    )
    base = dict.fromkeys((EXTRACT_STEP, ROUTE_STEP, VALIDATE_STEP, FETCH_STEP, DELIVER_STEP), owners)
    return _for_receipt_users(app.erp, app.cfg, steps, base)


async def test_receipt_of_a_database_person_is_filed_in_their_folder_and_row(
    app: _App, tmp_path: Path
) -> None:
    """R-U4, R-U5: read, routed, filed under their folder and written with their name."""
    google, ran = _Backend(), []
    invoice_id = await _read_receipt(app, tmp_path, app.cfg.owner.ruc)

    async with httpx.AsyncClient(transport=httpx.MockTransport(google.handler)) as http:
        handlers = _handlers(app, tmp_path, http, ran)
        for step in (EXTRACT_STEP, ROUTE_STEP, VALIDATE_STEP, FETCH_STEP, DELIVER_STEP):
            state, _ = await _run(app, handlers, invoice_id, step)

    assert state == "DONE"
    assert google.folders[0] == FOLDER
    assert google.rows[0][1] == FOLDER  # after the key column comes "Persona"
    assert ran == []


async def test_receipt_to_another_buyer_is_refused(app: _App, tmp_path: Path) -> None:
    """R-U4: only the company's RUC is accepted; nothing is filed."""
    google, ran = _Backend(), []
    invoice_id = await _read_receipt(app, tmp_path, app.cfg.work.ruc)

    async with httpx.AsyncClient(transport=httpx.MockTransport(google.handler)) as http:
        handlers = _handlers(app, tmp_path, http, ran)
        await _run(app, handlers, invoice_id, EXTRACT_STEP)
        state, _ = await _run(app, handlers, invoice_id, ROUTE_STEP)

    assert state == "CANCELLED"
    assert google.requests == 0
    assert ran == []


async def test_job_of_a_config_profile_reaches_the_owners_handler(app: _App, tmp_path: Path) -> None:
    """R-U4: everyone else's jobs run as before."""
    ran: list[int] = []
    async with app.pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO invoices (profile_id, origin_channel, state) VALUES (%s, 'telegram', 'ROUTING')"
            " RETURNING id",
            (app.cfg.owner.profile,),
        )
        row = await cur.fetchone()
    assert row is not None

    async with httpx.AsyncClient() as http:
        handlers = _handlers(app, tmp_path, http, ran)
        await handlers[ROUTE_STEP](Job(1, int(row[0]), ROUTE_STEP, 0, 0, datetime.now(UTC)))

    assert ran == [int(row[0])]


async def test_welcome_of_a_receipt_user_asks_for_the_receipt(app: _App) -> None:
    """R-U8: K-018 greets someone whose only area is ``recibos``."""
    async with app.pool.connection() as conn:
        await queue_welcome(
            conn, Addressee("telegram", PERSON_ID), "Ana", frozenset({"recibos"}), app.erp.front_door.registry
        )
        cur = await conn.execute("SELECT payload_json->>'rule_id' FROM outbox")
        assert await cur.fetchall() == [("K-018",)]


async def test_job_of_a_person_no_longer_known_reaches_the_owners_handler(app: _App, tmp_path: Path) -> None:
    """R-U4: without the person there is no view; the owner's handler, which refuses them, gets the job."""
    ran: list[int] = []
    invoice_id = await _read_receipt(app, tmp_path, app.cfg.owner.ruc)
    app.erp.services.db_senders.remove(PERSON_ID)

    async with httpx.AsyncClient() as http:
        handlers = _handlers(app, tmp_path, http, ran)
        await handlers[ROUTE_STEP](Job(1, invoice_id, ROUTE_STEP, 0, 0, datetime.now(UTC)))

    assert ran == [invoice_id]
