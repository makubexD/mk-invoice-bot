"""The capture hooks and app wiring of fetch by key (R-S10..R-S14): a key invoice meets the old steps."""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import hashlib
import logging
import os
from collections.abc import AsyncIterator, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import pypdfium2 as pdfium
import pypdfium2.raw as raw
import pyrage
import pytest
import pytest_asyncio
import yaml
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

import invoicebot.app
from invoicebot.app import create_app, lifespan
from invoicebot.channels.base import (
    Attachment,
    AttachmentKind,
    DownloadedMedia,
    InboundMessage,
)
from invoicebot.config.loader import load_config
from invoicebot.config.models import Config, MediaLimits, StoreDirectory
from invoicebot.fetchers.base import FetchReason
from invoicebot.fetchers.chain import Attempt
from invoicebot.kernel.module_setup import SUNAT_LOOKUPS
from invoicebot.kernel.setting_store import StoredSetting, save_setting
from invoicebot.pipeline.extract import ROUTE_STEP, ExtractInputs, flows_by_profile, make_extract_handler
from invoicebot.pipeline.fetch_key import KeyFetchSetup, KeyRetry, make_fetch_key_handler
from invoicebot.pipeline.gaps import GapContext
from invoicebot.pipeline.handlers import make_download_handler
from invoicebot.pipeline.intake import handle_inbound
from invoicebot.pipeline.key_data import key_of
from invoicebot.pipeline.manual_message import StoreFacts, fetcher_lines
from invoicebot.pipeline.route import make_route_handler
from invoicebot.pipeline.steps import (
    DOWNLOAD_STEP,
    EXTRACT_STEP,
    FETCH_KEY_STEP,
    FETCH_STEP,
)
from invoicebot.pipeline.summary_post import post_summary
from invoicebot.pipeline.validate import VALIDATE_STEP, make_validate_handler
from invoicebot.queue.jobs import Job
from invoicebot.routing.router import compile_rules
from invoicebot.secrets import SECRET_ENV_SUFFIXES
from invoicebot.states import CANCELLED, FAILED, MANUAL_REQUIRED, RECEIVED, ROUTING
from invoicebot.store.flow_b import merge_flow_data
from invoicebot.store.invoices import FileRecord, add_file, set_state
from invoicebot.sunat.credits import RecordingPort, credits_left
from invoicebot.sunat.fake import FakeSunat
from invoicebot.sunat.off import OffPort
from invoicebot.sunat.port import DocKey, SunatNotDownloadable, SunatNotFound

pytestmark = pytest.mark.asyncio(loop_scope="session")

REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = REPO_ROOT / "config" / "example.yaml"
PARSING_RULES = REPO_ROOT / "config" / "parsing_rules.yaml"
PROFILE = "key-hooks-owner"
RUC = "20000000001"
KEY_MESSAGE = f"{RUC} E001 40"
KEY_TEXT = f"{RUC}-01-E001-40"
OFFICIAL = "PDF oficial"
#: The flow the sender picks, since the test PDF names no buyer.
ANSWERS = {"flow": "work_microsoft", "buyer_ok": True, "cap_ok": True}
#: The synthetic secrets the example config needs to start (R-9.10).
SECRET_NAMES = (
    "whatsapp_token",
    "whatsapp_app_secret",
    "whatsapp_verify_token",
    "sender_hash_key",
    "github_app_private_key",
    "google_client_secret",
)


def _config() -> Config:
    """Return the example config with this file's profile, asked to confirm every summary."""
    cfg = load_config(EXAMPLE)
    routing = cfg.routing.model_copy(update={"confirm_mode": "always"})
    return cfg.model_copy(update={"profiles": {PROFILE: cfg.profiles["yo"]}, "routing": routing})


def _invoice_pdf(path: Path) -> bytes:
    """Write the PDF of E001-40 with a text layer and return its bytes."""
    lines = (
        f"RUC: {RUC}",
        "FACTURA ELECTRONICA E001-40",
        # Lima's today: the UTC date is tomorrow there from 00:00 to 05:00 UTC.
        f"Fecha de emision: {datetime.now(ZoneInfo(load_config(EXAMPLE).owner.timezone)):%d/%m/%Y}",
        "IMPORTE TOTAL S/ 118.00",
    )
    document = pdfium.PdfDocument.new()
    page = document.new_page(width=600, height=800)
    for index, line in enumerate(lines):
        font = raw.FPDFText_LoadStandardFont(document.raw, b"Helvetica")
        text = raw.FPDFPageObj_CreateTextObj(document.raw, font, 14)
        encoded = (line + "\x00").encode("utf-16-le")
        raw.FPDFText_SetText(text, ctypes.cast(encoded, raw.FPDF_WIDESTRING))
        raw.FPDFPageObj_Transform(text, 1, 0, 0, 1, 40, 700 - index * 50)
        raw.FPDFPage_InsertObject(page.raw, text)
    page.gen_content()
    document.save(str(path))
    document.close()
    return path.read_bytes()


@dataclass
class _Source:
    """A media source that hands over one PDF whatever it is asked for."""

    content: bytes

    async def download(
        self, media_ref: str, kind: AttachmentKind, out_dir: Path, limits: MediaLimits
    ) -> DownloadedMedia:
        await asyncio.to_thread(out_dir.mkdir, parents=True, exist_ok=True)
        path = out_dir / f"{uuid4().hex}.pdf"
        await asyncio.to_thread(path.write_bytes, self.content)
        digest = hashlib.sha256(self.content).hexdigest()
        return DownloadedMedia(path, digest, len(self.content), "application/pdf")


@dataclass
class Bot:
    """Intake and the real handlers over the test database and a fake SUNAT."""

    pool: AsyncConnectionPool[AsyncConnection[Any]]
    cfg: Config
    fake: FakeSunat
    port: RecordingPort
    pdf: bytes
    data_dir: Path

    async def say(self, text: str = "", *, upload: AttachmentKind | None = None) -> None:
        """Send one message from the owner: a text, or an upload of ``upload``'s kind."""
        attachments = (
            []
            if upload is None
            else [Attachment(kind=upload, media_ref=uuid4().hex, mime="application/pdf", size=1)]
        )
        msg = InboundMessage(
            channel="whatsapp",
            external_id=f"ext-{uuid4().hex}",
            profile_id=PROFILE,
            sender_role="owner",
            text=text,
            attachments=attachments,
            received_at=datetime.now(UTC),
        )
        async with self.pool.connection() as conn:
            await handle_inbound(
                conn,
                msg,
                max_queued_per_sender=10,
                media_max_bytes=self.cfg.limits.media.max_bytes,
                timezone=self.cfg.owner.timezone,
            )

    async def run(self, step: str) -> None:
        """Run the oldest queued ``step`` job with its real handler and take it off the queue."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "DELETE FROM jobs WHERE id = (SELECT min(id) FROM jobs WHERE step = %s) "
                "RETURNING id, invoice_id",
                (step,),
            )
            row = await cur.fetchone()
        assert row is not None, f"no {step} job"
        job = Job(
            id=row[0], invoice_id=row[1], step=step, attempts=0, crashes=0, lease_until=datetime.now(UTC)
        )
        async with contextlib.AsyncExitStack() as stack:
            await self._handler(step, stack)(job)
        await self.port.settle()

    def _handler(self, step: str, stack: contextlib.AsyncExitStack) -> Any:
        cfg = self.cfg
        if step == FETCH_KEY_STEP:
            setup = KeyFetchSetup(
                self.port, self.data_dir, cfg.limits.media.max_bytes, KeyRetry(), cfg.owner.timezone
            )
            return make_fetch_key_handler(self.pool, setup)
        if step == DOWNLOAD_STEP:
            sources = {"whatsapp": _Source(self.pdf)}
            return make_download_handler(self.pool, sources, self.data_dir, cfg.limits.media)
        if step == EXTRACT_STEP:
            inputs = ExtractInputs(
                cfg.extraction,
                cfg.limits.media,
                PARSING_RULES,
                frozenset({cfg.owner.ruc, cfg.work.ruc}),
                cfg.routing,
                cfg.owner.ruc,
                flows_by_profile(cfg.profiles),
                data_dir=None,
            )
            gaps = GapContext(profiles=cfg.profiles, gaps_cfg=cfg.gaps)
            return make_extract_handler(self.pool, inputs, gaps, helper_prefix=())
        if step == ROUTE_STEP:
            directory = StoreDirectory(stores={}, portals={})
            return make_route_handler(self.pool, cfg, directory, compile_rules(cfg.routing))
        raise AssertionError(step)

    async def rows(self, query: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
        async with self.pool.connection() as conn:
            return await (await conn.execute(query, params)).fetchall()

    async def invoice(self) -> int:
        """Return the id of the oldest invoice."""
        return int((await self.rows("SELECT min(id) FROM invoices"))[0][0])

    async def state(self, invoice_id: int) -> str:
        return str((await self.rows("SELECT state FROM invoices WHERE id = %s", (invoice_id,)))[0][0])

    async def jobs(self) -> list[str]:
        return [str(step) for (step,) in await self.rows("SELECT step FROM jobs ORDER BY id")]

    async def texts(self, rule_id: str | None = None) -> list[str]:
        rows = await self.rows(
            "SELECT payload_json->>'text', payload_json->>'rule_id' FROM outbox ORDER BY id"
        )
        return [str(text) for text, rule in rows if rule_id is None or rule == rule_id]

    async def move(self, invoice_id: int, state: str) -> None:
        """Put the invoice in ``state``, as a dead job or a later step would."""
        async with self.pool.connection() as conn, conn.transaction():
            await set_state(conn, invoice_id, state, rule_id="BR-S03")
            await conn.execute("DELETE FROM jobs")

    async def answer(self, invoice_id: int, answers: Mapping[str, Any]) -> None:
        """Store the routing answers the sender would give with the buttons."""
        async with self.pool.connection() as conn:
            await merge_flow_data(conn, invoice_id, {"answers": dict(answers)})

    async def summary_after_confirming(self, invoice_id: int) -> str:
        """Answer the confirmation, validate and post the summary the fetch step would post."""
        await self.answer(invoice_id, {**ANSWERS, "confirmed": True})
        async with self.pool.connection() as conn:
            await conn.execute("DELETE FROM outbox")
            await set_state(conn, invoice_id, ROUTING)
            await conn.execute(
                "INSERT INTO jobs (invoice_id, step) VALUES (%s, %s)", (invoice_id, ROUTE_STEP)
            )
        await self.run(ROUTE_STEP)
        [(job_id,)] = await self.rows("SELECT id FROM jobs WHERE step = %s", (VALIDATE_STEP,))
        job = Job(
            id=job_id,
            invoice_id=invoice_id,
            step=VALIDATE_STEP,
            attempts=0,
            crashes=0,
            lease_until=datetime.now(UTC),
        )
        await make_validate_handler(self.pool, None, None, self.cfg)(job)  # type: ignore[arg-type]
        async with self.pool.connection() as conn, conn.transaction():
            assert await post_summary(conn, self.cfg, invoice_id)
        [summary] = await self.texts()
        return summary


async def _clear(pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    async with pool.connection() as conn:
        await conn.execute("TRUNCATE jobs, outbox, messages, invoices CASCADE")
        await conn.execute("DELETE FROM kv WHERE key LIKE 'perunio.%'")


@pytest_asyncio.fixture(loop_scope="session")
async def bot(db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path) -> AsyncIterator[Bot]:
    await _clear(db_pool)
    cfg = _config()
    pdf = _invoice_pdf(tmp_path / "official.pdf")
    fake = FakeSunat.from_yaml(_fake_yaml(tmp_path, pdf))
    yield Bot(db_pool, cfg, fake, RecordingPort(fake, db_pool), pdf, tmp_path / "data")
    await _clear(db_pool)


def _fake_yaml(directory: Path, pdf: bytes) -> Path:
    """Write a fake SUNAT holding E001-40; its PDF text is only a stand-in for non-reading tests."""
    path = directory / "sunat.yaml"
    document: Mapping[str, Any] = {
        "credits": 100,
        "documents": [{"key": KEY_TEXT, "pdf": pdf.decode("latin-1")}],
    }
    path.write_text(yaml.safe_dump(dict(document), allow_unicode=True), encoding="utf-8")
    return path


async def _not_found_invoice(bot: Bot) -> int:
    """Send the key and let SUNAT answer that it has no such document (BR-K03)."""
    bot.fake.fail(KEY_TEXT, SunatNotFound())
    await bot.say(KEY_MESSAGE)
    await bot.run(FETCH_KEY_STEP)
    bot.fake.clear(KEY_TEXT)
    return await bot.invoice()


async def test_a_pdf_sent_for_a_not_found_key_is_read_and_is_not_called_official(bot: Bot) -> None:
    """R-S12, R-S14: BR-K03 then a PDF: downloaded, read and summarised as an ordinary PDF."""
    invoice_id = await _not_found_invoice(bot)

    await bot.say(upload="pdf")
    await bot.run(DOWNLOAD_STEP)
    await bot.run(EXTRACT_STEP)
    await bot.answer(invoice_id, ANSWERS)
    await bot.run(ROUTE_STEP)

    [question] = await bot.texts("BR-S10")
    assert "E001-40" in question
    assert OFFICIAL not in question
    assert OFFICIAL not in await bot.summary_after_confirming(invoice_id)


async def test_a_fetched_key_invoice_names_the_official_pdf(bot: Bot) -> None:
    """R-S14: the route question and the posted summary both name the PDF Perunio returned."""
    await bot.say(KEY_MESSAGE)
    invoice_id = await bot.invoice()
    await bot.run(FETCH_KEY_STEP)
    # The fake's YAML holds text, so the fetched bytes are replaced by the readable PDF.
    [(path,)] = await bot.rows("SELECT local_path FROM files")
    await asyncio.to_thread(Path(path).write_bytes, bot.pdf)
    await bot.run(EXTRACT_STEP)
    await bot.answer(invoice_id, ANSWERS)
    await bot.run(ROUTE_STEP)

    [question] = await bot.texts("BR-S10")
    assert OFFICIAL in question
    assert OFFICIAL in await bot.summary_after_confirming(invoice_id)


async def test_a_pdf_of_the_same_document_replaces_the_waiting_key_invoice(bot: Bot) -> None:
    """R-S12: the key invoice in RECEIVED is cancelled without a message and the PDF goes on."""
    await bot.say(KEY_MESSAGE)
    keyed = await bot.invoice()
    await bot.say(upload="pdf")
    await bot.run(DOWNLOAD_STEP)
    await bot.run(EXTRACT_STEP)

    await bot.run(ROUTE_STEP)

    [(uploaded,)] = await bot.rows("SELECT max(id) FROM invoices")
    assert await bot.state(keyed) == CANCELLED
    assert await bot.state(uploaded) != CANCELLED
    assert await bot.rows("SELECT rule_id FROM invoices WHERE id = %s", (keyed,)) == [("BR-E04",)]
    assert await bot.texts("BR-E04") == []


async def test_reprocess_on_a_failed_key_fetches_the_key_again(bot: Bot) -> None:
    """R-S12: /reprocesar on a BR-K05 invoice queues fetch_key and never the fetch chain."""
    bot.fake.fail(KEY_TEXT, SunatNotDownloadable())
    await bot.say(KEY_MESSAGE)
    await bot.run(FETCH_KEY_STEP)
    invoice_id = await bot.invoice()

    await bot.say(f"/reprocesar {invoice_id}")

    assert await bot.jobs() == [FETCH_KEY_STEP]
    assert FETCH_STEP not in await bot.jobs()
    assert await bot.state(invoice_id) == RECEIVED


async def test_reprocess_after_a_dead_key_job_fetches_the_key_again(bot: Bot) -> None:
    """R-S12: a FAILED key invoice with no file has nothing to download."""
    await bot.say(KEY_MESSAGE)
    invoice_id = await bot.invoice()
    await bot.move(invoice_id, FAILED)

    await bot.say(f"/reprocesar {invoice_id}")

    assert await bot.jobs() == [FETCH_KEY_STEP]


async def test_reprocess_after_a_dead_download_reads_the_sent_pdf(bot: Bot) -> None:
    """R-S12: the sender's PDF is downloaded again, and Perunio is not asked."""
    invoice_id = await _not_found_invoice(bot)
    await bot.say(upload="pdf")
    await bot.move(invoice_id, FAILED)

    await bot.say(f"/reprocesar {invoice_id}")

    assert await bot.jobs() == [DOWNLOAD_STEP]


async def test_an_edit_on_a_not_found_key_replaces_it_and_fetches(bot: Bot) -> None:
    """R-S12: serie=E002 changes the key and the reading, and queues fetch_key."""
    invoice_id = await _not_found_invoice(bot)

    await bot.say("serie=E002")

    async with bot.pool.connection() as conn:
        key = await key_of(conn, invoice_id)
    assert key is not None
    assert (key.ruc, key.tipo, key.serie, key.numero) == (RUC, "01", "E002", "40")
    assert await bot.jobs() == [FETCH_KEY_STEP]
    assert await bot.state(invoice_id) == RECEIVED


async def test_a_note_keeps_its_tipo_when_its_serie_is_corrected(bot: Bot) -> None:
    """R-S12: the tipo a serie implies never turns a credit note into a factura."""
    bot.fake.fail(f"{RUC}-07-FC01-5", SunatNotFound())
    await bot.say(f"{RUC} 07 FC01 5")
    await bot.run(FETCH_KEY_STEP)

    await bot.say("serie=FC02")

    async with bot.pool.connection() as conn:
        key = await key_of(conn, await bot.invoice())
    assert key is not None
    assert (key.tipo, key.serie) == ("07", "FC02")


@pytest.mark.parametrize(
    ("edit", "expected"),
    [
        ("serie=FC02 tipo=01", ("01", "FC02")),
        ("tipo=01\nserie=FC02", ("01", "FC02")),
        ("tipo=01", ("01", "FC01")),
    ],
)
async def test_a_typed_tipo_wins_over_a_notes_own(bot: Bot, edit: str, expected: tuple[str, str]) -> None:
    """R-S9: an explicit tipo wins, on a credit note too."""
    bot.fake.fail(f"{RUC}-07-FC01-5", SunatNotFound())
    await bot.say(f"{RUC} 07 FC01 5")
    await bot.run(FETCH_KEY_STEP)

    await bot.say(edit)

    async with bot.pool.connection() as conn:
        key = await key_of(conn, await bot.invoice())
    assert key is not None
    assert (key.tipo, key.serie) == expected


async def test_an_invoices_corrected_b_serie_makes_it_a_boleta(bot: Bot) -> None:
    """R-S9: with no tipo typed, a B serie implies 03."""
    invoice_id = await _not_found_invoice(bot)

    await bot.say("serie=B002")

    async with bot.pool.connection() as conn:
        key = await key_of(conn, invoice_id)
    assert key is not None
    assert (key.tipo, key.serie) == ("03", "B002")


async def test_another_field_on_a_key_invoice_is_refused(bot: Bot) -> None:
    """R-S12: there is nothing to route yet, so a total is answered with EDIT_LATE and changes nothing."""
    invoice_id = await _not_found_invoice(bot)

    await bot.say("total=10.00")

    assert await bot.jobs() == []
    assert await bot.state(invoice_id) == MANUAL_REQUIRED
    assert f"#{invoice_id}" in (await bot.texts())[-1]


async def test_a_key_invoice_with_its_file_reads_a_later_pdf_as_any_invoice(bot: Bot) -> None:
    """R-S12, R-1.5: once the PDF is stored, a later bare PDF is read first (D262), not a replacement download."""
    invoice_id = await _not_found_invoice(bot)
    async with bot.pool.connection() as conn:
        await add_file(conn, invoice_id, FileRecord("pdf", "/nowhere.pdf", None, "0" * 64, 1))

    await bot.say(upload="pdf")

    assert await bot.jobs() == [DOWNLOAD_STEP]
    assert await bot.state(invoice_id) == MANUAL_REQUIRED


async def test_a_perunio_block_says_it_is_stopped() -> None:
    """R-S13, BR-F07: a blocked provider is not reported as a document that was not found."""
    facts = StoreFacts(StoreDirectory(stores={}, portals={}), taught_portal=False)
    attempts = [Attempt("perunio", FetchReason.PROVIDER_BLOCKED)]

    assert fetcher_lines(attempts, None, facts) == "• Perunio: parado; ya avisé al administrador"


async def _no_ping() -> bool:
    return False


@contextlib.asynccontextmanager
async def _idle(app: Any, factories: Mapping[str, Any]) -> AsyncIterator[None]:
    """Stand in for ``_background``: no worker, sender or daily task runs."""
    yield


@pytest.fixture
def runtime_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, test_database_url: str) -> Iterator[Path]:
    """Point Settings at ``tmp_path`` with synthetic secrets and no secret-looking variable (R-9.9)."""
    for name in list(os.environ):
        if name.upper().endswith(SECRET_ENV_SUFFIXES):
            monkeypatch.delenv(name)
    identity = pyrage.x25519.Identity.generate()
    (tmp_path / "identity.key").write_text(f"{identity}\n", encoding="utf-8")
    values = yaml.safe_dump(dict.fromkeys(SECRET_NAMES, "synthetic-value")).encode()
    (tmp_path / "secrets.age").write_bytes(pyrage.encrypt(values, [identity.to_public()]))
    monkeypatch.setenv("DATABASE_URL", test_database_url)
    monkeypatch.setenv("CONFIG_PATH", str(tmp_path / "config.yaml"))
    monkeypatch.setenv("SECRETS_PATH", str(tmp_path / "secrets.age"))
    monkeypatch.setenv("AGE_IDENTITY_PATH", str(tmp_path / "identity.key"))
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PARSING_RULES_PATH", str(PARSING_RULES))
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield tmp_path
    # The runtime installs the JSON log handler; give the root logger back.
    root.handlers[:] = handlers
    root.setLevel(level)


async def test_the_app_registers_fetch_key_and_settles_the_records_at_shutdown(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    runtime_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-S11, R-S7: with port fake the worker knows fetch_key, and a record in flight is not lost."""
    await _clear(db_pool)
    document = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    document["sunat"]["fake_data"] = str(_fake_yaml(runtime_dir, b"%PDF-1.4"))
    (runtime_dir / "config.yaml").write_text(yaml.safe_dump(document), encoding="utf-8")
    registered: dict[str, Any] = {}
    ports: list[RecordingPort] = []
    build_port, worker = invoicebot.app.build_port, invoicebot.app.Worker

    def keep_port(*args: Any, **kwargs: Any) -> RecordingPort:
        ports.append(build_port(*args, **kwargs))
        return ports[-1]

    def keep_handlers(pool: Any, handlers: Mapping[str, Any], **kwargs: Any) -> Any:
        registered.update(handlers)
        return worker(pool, handlers, **kwargs)

    monkeypatch.setattr(invoicebot.app, "build_port", keep_port)
    monkeypatch.setattr(invoicebot.app, "Worker", keep_handlers)
    monkeypatch.setattr(invoicebot.app, "_background", _idle)
    app = create_app(_no_ping, lifespan=lifespan)

    async with app.router.lifespan_context(app):
        [port] = ports
        await port._write_lock.acquire()  # holds the record back until shutdown has begun
        await port.fetch_document(DocKey(RUC, "01", "E001", 40, "recibido"), frozenset({"pdf"}))
        asyncio.get_running_loop().call_later(0.5, port._write_lock.release)

    async with db_pool.connection() as conn:
        stored = await credits_left(conn)
    await _clear(db_pool)
    assert FETCH_KEY_STEP in registered
    assert stored is not None
    assert stored[0] == 99


async def test_the_app_starts_the_real_port_without_a_perunio_key(
    runtime_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-S4, E-D660: no key, no flow listing perunio: the app starts and intake refuses typed keys."""
    document = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    document["sunat"]["port"] = "mk_sunat"
    for flow in document["flows"].values():
        flow["fetchers"] = [name for name in flow.get("fetchers", []) if name != "perunio"]
    (runtime_dir / "config.yaml").write_text(yaml.safe_dump(document), encoding="utf-8")
    built: list[Any] = []
    intake_deps = invoicebot.app._intake_deps

    def keep_intake(*args: Any, **kwargs: Any) -> Any:
        built.append(intake_deps(*args, **kwargs))
        return built[-1]

    monkeypatch.setattr(invoicebot.app, "_intake_deps", keep_intake)
    monkeypatch.setattr(invoicebot.app, "_background", _idle)
    app = create_app(_no_ping, lifespan=lifespan)

    async with app.router.lifespan_context(app):
        [deps] = built

    assert deps.intake.roles.key_downloads is False


async def test_the_app_builds_the_port_the_owner_switched(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    runtime_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-A37: a stored "off" wins over ``config.yaml`` at start, and no key is fetched by hand."""
    (runtime_dir / "config.yaml").write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    async with db_pool.connection() as conn:
        await save_setting(conn, StoredSetting(SUNAT_LOOKUPS, False, "owner", datetime.now(UTC)))
    ports: list[RecordingPort] = []
    built: list[Any] = []
    build_port, intake_deps = invoicebot.app.build_port, invoicebot.app._intake_deps

    def keep_port(*args: Any, **kwargs: Any) -> RecordingPort:
        ports.append(build_port(*args, **kwargs))
        return ports[-1]

    def keep_intake(*args: Any, **kwargs: Any) -> Any:
        built.append(intake_deps(*args, **kwargs))
        return built[-1]

    monkeypatch.setattr(invoicebot.app, "build_port", keep_port)
    monkeypatch.setattr(invoicebot.app, "_intake_deps", keep_intake)
    monkeypatch.setattr(invoicebot.app, "_background", _idle)
    app = create_app(_no_ping, lifespan=lifespan)

    try:
        async with app.router.lifespan_context(app):
            [port] = ports
            [deps] = built
    finally:
        async with db_pool.connection() as conn:
            await conn.execute("DELETE FROM k_settings")

    assert isinstance(port._inner, OffPort)
    assert deps.intake.roles.key_downloads is False
