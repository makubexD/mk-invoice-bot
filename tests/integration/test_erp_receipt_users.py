"""A database person with ``recibos`` reaches capture, through the Telegram webhook (R-U2, R-U3, R-U7).

The real ``receipts`` module and ``wiring.receipts`` intake and claim step, with an empty
stand-in for ``expenses``, on real Postgres. ``p-1`` is the database person on Telegram id 7.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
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
from invoicebot.channels.base import InboundMessage
from invoicebot.channels.profiles import ProfileIndex
from invoicebot.channels.telegram.client import TelegramClient
from invoicebot.config.loader import load_config
from invoicebot.config.models import Config, MediaMaxBytes, StoreDirectory
from invoicebot.erp_seams import release_receipt
from invoicebot.kernel import store
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.context import queue_welcome
from invoicebot.kernel.registry import Module, ModuleContext
from invoicebot.kernel.texts import Catalog
from invoicebot.kernel.wiring import ErpWiring, ModuleDeps, erp_wiring
from invoicebot.modules import AVAILABLE
from invoicebot.pipeline.extract import ROUTE_STEP
from invoicebot.pipeline.handlers import EXTRACT_STEP, MEGABYTE
from invoicebot.pipeline.intake import NO_ROLES, IntakeSettings
from invoicebot.pipeline.outgoing import Addressee, queue_message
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
#: The module asks only that ``expenses`` is listed; its own settings are not this test's.
RECEIPTS_YAML = "enabled: [expenses, receipts]\n"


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
        for table in ("receipts_claims", "outbox", "k_grants", "k_audit", "k_focus", "k_people"):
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


async def _unused(ctx: ModuleContext, msg: InboundMessage) -> None:
    raise AssertionError(msg.profile_id)


def _no_expenses(erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
    """What ``receipts`` needs of ``expenses`` here: that it is on."""
    return Module(
        name="expenses",
        area="gastos",
        title="Gastos",
        commands=(),
        button_prefix="gx_",
        handle=_unused,
        catalog=Catalog("GX", {}),
    )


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
        data_dir=tmp_path,
        receipt_release=release_receipt,
        receipt_intake=partial(receipts.intake, cfg),
    )
    available = {**AVAILABLE, "expenses": _no_expenses}
    erp = await erp_wiring(pool, tmp_path, cfg, available, code_key=CODE_KEY, deps=deps)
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


def _offline(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"nothing is filed, yet {request.url.host} was called")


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
    )
    base = dict.fromkeys((EXTRACT_STEP, ROUTE_STEP, VALIDATE_STEP, FETCH_STEP, DELIVER_STEP), owners)
    return _for_receipt_users(app.erp, app.cfg, steps, base)


async def _to_filing(app: _App, handlers: dict[str, Handler], invoice_id: int) -> None:
    for step in (EXTRACT_STEP, ROUTE_STEP, VALIDATE_STEP, FETCH_STEP):
        await _run(app, handlers, invoice_id, step)


async def _claims(app: _App) -> list[tuple[Any, ...]]:
    async with app.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT sender, ruc, tipo, serie, numero, total, currency, sha256, file_name, seen_in_capture"
            " FROM receipts_claims"
        )
        return await cur.fetchall()


async def test_receipt_of_a_database_person_becomes_a_claim(app: _App, tmp_path: Path) -> None:
    """R-U9: the document is kept as a claim, capture's invoice is done and nothing is filed."""
    ran: list[int] = []
    invoice_id = await _read_receipt(app, tmp_path, app.cfg.owner.ruc)
    digest = hashlib.sha256((tmp_path / "receipt.png").read_bytes()).hexdigest()

    async with httpx.AsyncClient(transport=httpx.MockTransport(_offline)) as http:
        handlers = _handlers(app, tmp_path, http, ran)
        await _to_filing(app, handlers, invoice_id)
        state, _ = await _run(app, handlers, invoice_id, DELIVER_STEP)
        again, _ = await _run(app, handlers, invoice_id, DELIVER_STEP)

    assert (state, again, ran) == ("DONE", "DONE", [])
    kept = f"{invoice_id}.png"
    assert await _claims(app) == [
        (PERSON_ID, ISSUER_RUC, "01", "F001", "91001", Decimal("49.90"), "PEN", digest, kept, False)
    ]
    assert (tmp_path / "receipts" / kept).is_file()
    assert not (tmp_path / "receipt.png").exists()


async def test_claim_of_a_document_another_person_holds_is_flagged(app: _App, tmp_path: Path) -> None:
    """R-U17: another profile's capture invoice of the same document."""
    invoice_id = await _read_receipt(app, tmp_path, app.cfg.owner.ruc)
    async with app.pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO invoices (profile_id, origin_channel, state, ruc_emisor, tipo, serie, numero)"
            " VALUES (%s, 'telegram', 'DONE', %s, '01', 'F001', '91001') RETURNING id",
            (app.cfg.owner.profile, int(ISSUER_RUC)),
        )
        other = await cur.fetchone()
    assert other is not None

    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(_offline)) as http:
            handlers = _handlers(app, tmp_path, http, [])
            await _to_filing(app, handlers, invoice_id)
            await _run(app, handlers, invoice_id, DELIVER_STEP)
    finally:
        async with app.pool.connection() as conn:
            await conn.execute("DELETE FROM invoices WHERE id = %s", (other[0],))

    assert [claim[-1] for claim in await _claims(app)] == [True]


async def test_filing_job_of_a_cancelled_invoice_claims_nothing(app: _App, tmp_path: Path) -> None:
    """R-U9: a stale job does nothing."""
    invoice_id = await _read_receipt(app, tmp_path, app.cfg.owner.ruc)

    async with httpx.AsyncClient(transport=httpx.MockTransport(_offline)) as http:
        handlers = _handlers(app, tmp_path, http, [])
        await _to_filing(app, handlers, invoice_id)
        async with app.pool.connection() as conn:
            await conn.execute("UPDATE invoices SET state = 'CANCELLED' WHERE id = %s", (invoice_id,))
        state, _ = await _run(app, handlers, invoice_id, DELIVER_STEP)

    assert state == "CANCELLED"
    assert await _claims(app) == []
    assert not (tmp_path / "receipts").exists()


async def test_receipt_to_another_buyer_is_refused(app: _App, tmp_path: Path) -> None:
    """R-U4: only the company's RUC is accepted; nothing is claimed."""
    ran: list[int] = []
    invoice_id = await _read_receipt(app, tmp_path, app.cfg.work.ruc)

    async with httpx.AsyncClient(transport=httpx.MockTransport(_offline)) as http:
        handlers = _handlers(app, tmp_path, http, ran)
        await _run(app, handlers, invoice_id, EXTRACT_STEP)
        state, _ = await _run(app, handlers, invoice_id, ROUTE_STEP)

    assert (state, ran) == ("CANCELLED", [])
    assert await _claims(app) == []


@pytest.mark.parametrize("step", [ROUTE_STEP, DELIVER_STEP])
async def test_job_of_a_config_profile_reaches_the_owners_handler(
    app: _App, tmp_path: Path, step: str
) -> None:
    """R-U4: everyone else's jobs run as before, filing included."""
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
        await handlers[step](Job(1, int(row[0]), step, 0, 0, datetime.now(UTC)))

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


async def test_claim_flags_what_the_sender_typed_and_sunat_did_not_confirm(app: _App, tmp_path: Path) -> None:
    """E-D501: a hand-typed total and a document SUNAT does not know are recorded on the claim."""
    invoice_id = await _read_receipt(app, tmp_path, app.cfg.owner.ruc)

    async with httpx.AsyncClient(transport=httpx.MockTransport(_offline)) as http:
        handlers = _handlers(app, tmp_path, http, [])
        await _to_filing(app, handlers, invoice_id)
        async with app.pool.connection() as conn:
            await conn.execute(
                "UPDATE invoices SET sunat_status_json = '{\"estado_cp\": 0}',"
                " fields_json = jsonb_set(fields_json, '{fields,total,source}', '\"user\"')"
                " WHERE id = %s",
                (invoice_id,),
            )
        await _run(app, handlers, invoice_id, DELIVER_STEP)

    async with app.pool.connection() as conn:
        cur = await conn.execute("SELECT typed_by_sender, sunat_unconfirmed FROM receipts_claims")
        assert await cur.fetchall() == [(True, True)]


async def test_release_of_a_rejected_claim_cancels_captures_invoice(app: _App, tmp_path: Path) -> None:
    """E-D495: the real release leaves the invoice cancelled, so the document can be sent again."""
    invoice_id = await _read_receipt(app, tmp_path, app.cfg.owner.ruc)
    async with httpx.AsyncClient(transport=httpx.MockTransport(_offline)) as http:
        handlers = _handlers(app, tmp_path, http, [])
        await _to_filing(app, handlers, invoice_id)
        await _run(app, handlers, invoice_id, DELIVER_STEP)

    async with app.pool.connection() as conn:
        await release_receipt(conn, invoice_id)
        cur = await conn.execute("SELECT state FROM invoices WHERE id = %s", (invoice_id,))
        assert await cur.fetchall() == [("CANCELLED",)]


async def test_claim_in_another_currency_is_not_taken_as_soles(app: _App, tmp_path: Path) -> None:
    """R-U9: an XML in a currency no claim can hold fails the filing and records nothing."""
    invoice_id = await _read_receipt(app, tmp_path, app.cfg.owner.ruc)
    xml = tmp_path / "receipt.xml"
    xml.write_bytes(
        b'<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"'
        b' xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2">'
        b"<cbc:DocumentCurrencyCode>EUR</cbc:DocumentCurrencyCode></Invoice>"
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_offline)) as http:
        handlers = _handlers(app, tmp_path, http, [])
        await _to_filing(app, handlers, invoice_id)
        async with app.pool.connection() as conn:
            await add_file(conn, invoice_id, FileRecord("xml", str(xml), "ref-xml", "digest-xml", 1))
        with pytest.raises(ValueError, match="currency"):
            await _run(app, handlers, invoice_id, DELIVER_STEP)

    assert await _claims(app) == []


async def test_plain_text_nothing_takes_is_answered_once_a_day(app: _App) -> None:
    """E-D504: the first such text of the day gets K-018, later ones nothing, the next day again."""
    await app.send(text="hola")
    await app.send(text="gracias")

    assert [rule for rule, _ in await app.replies()] == ["K-018"]

    async with app.pool.connection() as conn:
        await conn.execute(
            # The last minute of yesterday in Lima, which is already today in UTC.
            "UPDATE outbox SET created_at = date_trunc('day', now() AT TIME ZONE 'America/Lima') "
            "AT TIME ZONE 'America/Lima' - interval '1 minute' WHERE \"to\" = %s",
            (PERSON_ID,),
        )
    await app.send(text="hola")

    assert [rule for rule, _ in await app.replies()] == ["K-018", "K-018"]


async def test_help_already_sent_today_is_not_repeated_for_plain_text(app: _App) -> None:
    """E-D504: the answer to ``/ayuda`` is that day's help."""
    await app.send(text="/ayuda")
    await app.send(text="hola")

    assert [rule for rule, _ in await app.replies()] == ["K-018"]


async def test_a_welcome_with_commands_counts_as_the_days_help(app: _App) -> None:
    """E-D504: K-007, the welcome of a receipt user who has another module's commands, is that day's help."""
    async with app.pool.connection() as conn:
        await queue_message(
            conn,
            Addressee("telegram", PERSON_ID),
            "Hola, Ana. Ya puedes usar el bot: /estado.",
            rule_id="K-007",
        )

    await app.send(text="hola")

    assert [rule for rule, _ in await app.replies()] == ["K-007"]


@pytest.mark.parametrize("text", ["/estado", "motivo=viaje", "total=10"])
async def test_text_capture_takes_gets_no_help_line(app: _App, text: str) -> None:
    """E-D504: a command or a correction is not answered with K-018."""
    await app.send(text=text)

    assert "K-018" not in [rule for rule, _ in await app.replies()]
