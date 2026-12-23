"""Integration-test fixtures: a migrated test database, an open pool and a read conversation."""

import asyncio
import hashlib
import itertools
import os
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

import cv2
import httpx
import numpy as np
import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from psycopg import AsyncConnection, conninfo, sql
from psycopg_pool import AsyncConnectionPool

from db_slots import DEFAULT_TEST_DATABASE_URL
from integration.reply_shapes import refusal
from invoicebot.channels.base import Attachment, InboundMessage
from invoicebot.channels.fake import FakeChannel
from invoicebot.config.loader import load_config
from invoicebot.config.models import Config as AppConfig
from invoicebot.config.models import MediaMaxBytes, RoutingRule, StoreDirectory
from invoicebot.pipeline.extract import ROUTE_STEP, ExtractInputs, flows_by_profile, make_extract_handler
from invoicebot.pipeline.gaps import GapContext
from invoicebot.pipeline.handlers import EXTRACT_STEP, MEGABYTE
from invoicebot.pipeline.intake import handle_inbound
from invoicebot.pipeline.route import make_route_handler
from invoicebot.pipeline.summary_post import post_summary
from invoicebot.pipeline.validate import VALIDATE_STEP, make_validate_handler
from invoicebot.queue import outbox
from invoicebot.queue.jobs import Job, enqueue
from invoicebot.queue.outbox import OutboxSender
from invoicebot.routing.router import compile_rules
from invoicebot.store.db import create_pool
from invoicebot.store.invoices import FileRecord, add_file

REPO_ROOT = Path(__file__).resolve().parents[2]
MAINTENANCE_DB = "postgres"


def _test_database_url() -> str:
    """Return the test URL, with its own database per pytest-xdist worker.

    Each worker resets and migrates its database once per session, so ``invoicebot_test``
    becomes ``invoicebot_gw0_test`` on worker ``gw0``; the name still ends with ``_test``.
    """
    url = os.environ.get("TEST_DATABASE_URL", DEFAULT_TEST_DATABASE_URL)
    worker = os.environ.get("PYTEST_XDIST_WORKER")
    if not worker:
        return url
    parts = urlsplit(url)  # stays a URL: Alembic reads it as a SQLAlchemy URL
    dbname = parts.path.removeprefix("/")
    if not dbname.endswith("_test"):
        return url  # _maintenance_dsn refuses it with the usual message
    return urlunsplit(parts._replace(path=f"/{dbname.removesuffix('_test')}_{worker}_test"))


@pytest.fixture
def test_database_url() -> str:
    """Return the URL of the test database this session resets and migrates."""
    return _test_database_url()


def _maintenance_dsn(url: str) -> tuple[str, str]:
    """Split a test URL into the maintenance-server DSN and the database name."""
    params = conninfo.conninfo_to_dict(url)
    dbname = params.get("dbname")
    if not isinstance(dbname, str) or not dbname:
        raise RuntimeError("TEST_DATABASE_URL must name a database")
    if not dbname.endswith("_test"):
        # The fixture drops this database, so refuse anything that is not a test one.
        raise RuntimeError(f"refusing to reset database {dbname!r}: its name must end with '_test'")
    return conninfo.make_conninfo(**{**params, "dbname": MAINTENANCE_DB}), dbname


async def _reset_database(url: str) -> None:
    """Drop and recreate the test database, failing if Postgres is unreachable."""
    maintenance_dsn, dbname = _maintenance_dsn(url)
    conn = await AsyncConnection.connect(maintenance_dsn, autocommit=True)
    async with conn:
        await conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(dbname)))
        await conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(dbname)))


def _upgrade(url: str) -> None:
    """Run `alembic upgrade head` against the test database."""
    previous = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = url
    try:
        command.upgrade(Config(str(REPO_ROOT / "alembic.ini")), "head")
    finally:
        if previous is None:
            del os.environ["DATABASE_URL"]
        else:
            os.environ["DATABASE_URL"] = previous


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def db_pool() -> AsyncIterator[AsyncConnectionPool[AsyncConnection[Any]]]:
    """Reset, migrate and yield an open pool for the test database."""
    url = _test_database_url()
    await _reset_database(url)
    await asyncio.to_thread(_upgrade, url)
    pool = create_pool(url)
    await pool.open(wait=True)
    try:
        yield pool
    finally:
        await pool.close()


@pytest_asyncio.fixture(loop_scope="session")
async def empty_texts(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> AsyncIterator[None]:
    """Remove the texts a test stored: the session database outlives it, and others expect the defaults."""
    yield
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM k_texts")


@pytest_asyncio.fixture(loop_scope="session")
async def empty_settings(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> AsyncIterator[None]:
    """Remove the settings a test stored: the session database outlives it, and others expect the defaults."""
    yield
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM k_settings")


@pytest_asyncio.fixture(loop_scope="session")
async def unused_person_ids(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """Remove the rows left under ``p-<n>`` ids: other tests restart ``k_person_seq`` and keep them."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM messages WHERE profile_id LIKE 'p-%'")
        await conn.execute("""DELETE FROM outbox WHERE "to" LIKE 'p-%'""")


# --- A read conversation on the fake channel (S3.11) -------------------------------------

#: From tests/synthetic_rucs.txt; no real RUC may appear here.
ISSUER_RUC = "20000000001"
WORK_RUC = "51900000000"
WORK_FLOW = "work_microsoft"
SERIE = "F001"
#: Numeros for generated QR payloads; one per payload, in a range no other test file
#: uses, since the session database keeps every claimed key (BR-E04).
_NEXT_NUMERO = itertools.count(30000)
TOTAL = "49.90"
EXAMPLE_CONFIG = REPO_ROOT / "config" / "example.yaml"
PARSING_RULES_PATH = REPO_ROOT / "config" / "parsing_rules.yaml"
_WHITE = 255
_CANVAS_PX = 800
_QR_SCALE = 6
_QR_OFFSET_PX = 100
_MAX_QUEUED = 10
_MEDIA_MAX_BYTES = MediaMaxBytes(image=10 * MEGABYTE, pdf=10 * MEGABYTE, xml=MEGABYTE, zip=10 * MEGABYTE)
#: The owner timezone, for the dates a command prints (S11.4).
_TIMEZONE = "America/Lima"
#: Font and layout that make Tesseract read the printed invoice text (D81, R-9.16).
_FONT = cv2.FONT_HERSHEY_SIMPLEX
_FONT_SCALE = 1.0
_FONT_THICKNESS = 2
_TEXT_LEFT_PX = 60
_TEXT_TOP_PX = 500
_TEXT_STEP_PX = 60


def _qr_payload(fecha: date, *, buyer_ruc: str = WORK_RUC) -> str:
    """Return a SUNAT QR payload for a factura from ISSUER_RUC to ``buyer_ruc``.

    Each payload gets its own numero, so routing never sees one conversation's invoice
    as a duplicate of another's (BR-E04), whatever order the tests run in.
    """
    numero = next(_NEXT_NUMERO)
    return f"{ISSUER_RUC}|01|{SERIE}|{numero}|7.61|{TOTAL}|{fecha.isoformat()}|6|{buyer_ruc}"


def _draw_text(canvas: np.ndarray, lines: Sequence[str]) -> None:
    """Draw ``lines`` in large black letters so Tesseract reads them off the photo (D81)."""
    for index, line in enumerate(lines):
        cv2.putText(
            canvas,
            line,
            (_TEXT_LEFT_PX, _TEXT_TOP_PX + index * _TEXT_STEP_PX),
            _FONT,
            _FONT_SCALE,
            0,
            _FONT_THICKNESS,
        )


@pytest.fixture
def draw_text() -> Callable[[np.ndarray, Sequence[str]], None]:
    """Return the helper that draws printed invoice text on a photo for OCR."""
    return _draw_text


def _printed_lines(payload: str) -> tuple[str, ...]:
    """Return a QR payload's required fields as the text a printed invoice shows (R-2.3)."""
    issuer, tipo, serie, numero, _igv, total, fecha = payload.split("|")[:7]
    title = "FACTURA ELECTRONICA" if tipo == "01" else "BOLETA ELECTRONICA"
    return (
        f"RUC {issuer}",
        title,
        f"{serie}-{numero}",
        f"Fecha de emision: {date.fromisoformat(fecha):%d/%m/%Y}",
        f"IMPORTE TOTAL S/ {total}",
    )


def _write_photo(path: Path, payload: str | None, printed_lines: Sequence[str] = ()) -> Path:
    """Write a white PNG photo, with ``payload`` as a QR code unless it is None."""
    canvas = np.full((_CANVAS_PX, _CANVAS_PX), _WHITE, dtype=np.uint8)
    if payload is not None:
        code = cv2.QRCodeEncoder.create().encode(payload)
        code = cv2.resize(code, None, fx=_QR_SCALE, fy=_QR_SCALE, interpolation=cv2.INTER_NEAREST)
        height, width = code.shape
        canvas[_QR_OFFSET_PX : _QR_OFFSET_PX + height, _QR_OFFSET_PX : _QR_OFFSET_PX + width] = code
    _draw_text(canvas, printed_lines)
    ok, encoded = cv2.imencode(".png", canvas)
    assert ok
    path.write_bytes(encoded.tobytes())
    return path


def _read_config(profile_id: str, *, buyer_ruc: str = WORK_RUC, flow: str = WORK_FLOW) -> AppConfig:
    """Return the example config with ``profile_id`` as the full profile and ``buyer_ruc`` routed."""
    cfg = load_config(EXAMPLE_CONFIG)
    routing = cfg.routing.model_copy(
        update={"rules": [RoutingRule(id="BR-R02", when={"num_doc_adq": [buyer_ruc]}, flow=flow)]}
    )
    return cfg.model_copy(update={"profiles": {profile_id: cfg.profiles["yo"]}, "routing": routing})


#: Runs one conversation, with or without a QR, and returns the fake channel and the QR text.
type ReadConversation = Callable[..., Awaitable[tuple[FakeChannel, str]]]


@pytest.fixture
def read_conversation(db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path) -> ReadConversation:
    """Return a runner for one photo conversation: intake, extract, route, outbox.

    The download handler needs the WhatsApp client, so the runner stands in for it:
    after intake it writes the photo, adds the ``files`` row and the ``extract`` job,
    then runs the extract and route handlers on their jobs and sends the outbox to a
    fake channel. The outbox is cleared first, so the fake sees only this conversation.
    With ``printed``, the photo also carries the QR payload's required fields as printed
    text, so OCR reads it (R-2.3, R-9.16).
    """

    async def run(
        with_qr: bool,
        *,
        printed: bool = False,
        buyer_ruc: str = WORK_RUC,
        flow: str = WORK_FLOW,
    ) -> tuple[FakeChannel, str]:
        profile_id = f"profile-{uuid4().hex}"
        cfg = _read_config(profile_id, buyer_ruc=buyer_ruc, flow=flow)
        # The issue date is the owner's today: a UTC date is tomorrow there in the evening (BR-E03).
        payload = _qr_payload(datetime.now(ZoneInfo(cfg.owner.timezone)).date(), buyer_ruc=buyer_ruc)
        printed_lines = _printed_lines(payload) if printed else ()
        msg = InboundMessage(
            channel="whatsapp",
            external_id=f"ext-{uuid4().hex}",
            profile_id=profile_id,
            sender_role="owner",
            attachments=[
                Attachment(kind="photo", media_ref=f"ref-{uuid4().hex}", mime="image/png", size=1024)
            ],
            received_at=datetime.now(UTC),
        )
        async with db_pool.connection() as conn:
            await conn.execute("DELETE FROM outbox")
            intake = await handle_inbound(
                conn,
                msg,
                max_queued_per_sender=_MAX_QUEUED,
                media_max_bytes=_MEDIA_MAX_BYTES,
                timezone=_TIMEZONE,
            )
        assert intake.invoice_id is not None
        invoice_id = intake.invoice_id
        photo = _write_photo(tmp_path / f"{invoice_id}.png", payload if with_qr else None, printed_lines)
        data = photo.read_bytes()
        record = FileRecord(
            kind="photo",
            local_path=str(photo),
            remote_ref=msg.attachments[0].media_ref,
            sha256=hashlib.sha256(data).hexdigest(),
            size=len(data),
        )
        async with db_pool.connection() as conn, conn.transaction():
            await add_file(conn, invoice_id, record)
            extract_job = await enqueue(conn, invoice_id, EXTRACT_STEP)

        await make_extract_handler(
            db_pool,
            ExtractInputs(
                cfg.extraction,
                cfg.limits.media,
                PARSING_RULES_PATH,
                frozenset({cfg.owner.ruc, cfg.work.ruc}),
                cfg.routing,
                cfg.owner.ruc,
                flows_by_profile(cfg.profiles),
                data_dir=None,
            ),
            GapContext(profiles=cfg.profiles, gaps_cfg=cfg.gaps),
            helper_prefix=(),
        )(_job(extract_job, invoice_id, EXTRACT_STEP))
        async with db_pool.connection() as conn:
            cur = await conn.execute(
                "SELECT id FROM jobs WHERE invoice_id = %s AND step = %s", (invoice_id, ROUTE_STEP)
            )
            route_jobs = [int(row[0]) for row in await cur.fetchall()]
        rules = compile_rules(cfg.routing)
        for job_id in route_jobs:
            await make_route_handler(db_pool, cfg, StoreDirectory(stores={}, portals={}), rules)(
                _job(job_id, invoice_id, ROUTE_STEP)
            )
        async with db_pool.connection() as conn:
            cur = await conn.execute(
                "SELECT id FROM jobs WHERE invoice_id = %s AND step = %s", (invoice_id, VALIDATE_STEP)
            )
            validate_jobs = [int(row[0]) for row in await cur.fetchall()]
        async with httpx.AsyncClient() as http:
            validate = make_validate_handler(db_pool, http, None, cfg)
            for job_id in validate_jobs:
                await validate(_job(job_id, invoice_id, VALIDATE_STEP))
        # D206: the fetch step's first attempt posts the summary; stand in for it here
        async with db_pool.connection() as conn, conn.transaction():
            await post_summary(conn, cfg, invoice_id)

        fake = FakeChannel()
        await OutboxSender(db_pool, {"whatsapp": fake.transport()}).send_pending()
        return fake, payload

    return run


def _job(job_id: int, invoice_id: int, step: str) -> Job:
    """Build the claimed job a handler receives."""
    return Job(
        id=job_id, invoice_id=invoice_id, step=step, attempts=0, crashes=0, lease_until=datetime.now(UTC)
    )


@pytest.fixture(autouse=True)
def reply_shapes(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Fail a test that queued a reply WhatsApp would refuse, naming the text id and its module (R-G3).

    Every message goes through ``outbox.add``; Telegram has looser limits, so the same reply must fit
    the stricter channel. The limits themselves are checked by ``integration.reply_shapes.refusal``.
    """
    real_add = outbox.add
    refused: list[str] = []

    async def add(
        conn: AsyncConnection[Any], channel: str, to: str, payload: dict[str, Any], **kwargs: Any
    ) -> int:
        if (found := refusal(to, payload)) is not None:
            refused.append(found)
        return await real_add(conn, channel, to, payload, **kwargs)

    monkeypatch.setattr(outbox, "add", add)
    yield
    assert not refused, "replies over a WhatsApp limit:\n" + "\n".join(sorted(set(refused)))
