"""Integration tests for the fetch job handler (S7.1, R-5.1, R-5.7, D65, BR-F07)."""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import logging
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, LiteralString, cast
from urllib.parse import urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.channels.base import InboundMessage
from invoicebot.channels.buttons import button_id
from invoicebot.config.digest import config_digest
from invoicebot.config.loader import load_config
from invoicebot.config.models import (
    DEFAULT_RETRY_SCHEDULE,
    EMAIL_INBOX_FETCHER,
    Brand,
    Config,
    Flow,
    InboxAccount,
    MediaMaxBytes,
    Portal,
    Store,
    StoreDirectory,
)
from invoicebot.extract.fields import Field, Reading
from invoicebot.fetchers import perunio as perunio_module
from invoicebot.fetchers.base import FetchedFile, Fetcher, FetchInvoice, FetchReason, FetchResult
from invoicebot.fetchers.browser.probe_protocol import ProbeOutcome, ProbeReport
from invoicebot.fetchers.browser.protocol import CaptchaForm
from invoicebot.fetchers.link_template import FollowedLink, LinkFormat, LinkParam, LinkTemplate
from invoicebot.fetchers.perunio import PerunioFetcher
from invoicebot.fetchers.portal import NoLearnedPortals, PortalFetcher
from invoicebot.fetchers.provider_portals import BIZLINKS_URL
from invoicebot.gaps.kinds import fingerprint
from invoicebot.net.guard import GuardReason
from invoicebot.pipeline import fetch as fetch_module
from invoicebot.pipeline.captcha_timeout import make_captcha_timeout_handler
from invoicebot.pipeline.edits import apply_fields, parse_field
from invoicebot.pipeline.fetch import FETCH_STEP, PORTAL_FETCHER, FetchOptions, Schedule, make_fetch_handler
from invoicebot.pipeline.flow_docs import perunio_offerable, perunio_unconfirmed, with_chosen_perunio
from invoicebot.pipeline.handlers import MEGABYTE
from invoicebot.pipeline.intake import IntakeRoles, handle_inbound
from invoicebot.pipeline.intake_config import field_ask_setup
from invoicebot.pipeline.manual_message import portal_for
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.pipeline.person_only import person_only_reason
from invoicebot.pipeline.questions import (
    LATER_ACTION,
    RULE_DOCS_NEEDED,
    RULE_REPROCESS,
    SEND_PDF_ACTION,
    TEACH_PORTAL_ACTION,
)
from invoicebot.pipeline.resume import retry_documents
from invoicebot.pipeline.steps import CAPTCHA_TIMEOUT_STEP, DELIVER_STEP
from invoicebot.pipeline.summary_post import save_summary_inputs
from invoicebot.pipeline.teach import NOT_QUESTIONS
from invoicebot.queue import outbox
from invoicebot.queue.jobs import Job, enqueue
from invoicebot.queue.worker import Handler
from invoicebot.rules.messages_es import (
    BUTTON_DONT_KNOW,
    BUTTON_WRITE_PORTAL,
    CONFIRMED_LINE,
    FETCH_NO_PORTAL_LINE,
    FETCH_TAUGHT_PORTAL_LINE,
    FETCH_TECHNICAL_LINE,
    FETCH_WAITING,
    FOUND_LINE,
    GAP_LINE_PORTAL,
    LINK_OPEN_PORTAL,
    MESSAGES,
    PERSON_ONLY_REQUEST,
    PERUNIO_OFFER_LINE,
    PERUNIO_RETRY_LINE,
    STORE_FALLBACK_OF,
    SUMMARY_MOVING_QUIET,
    fetcher_desc,
    fields_desc,
    when_desc,
)
from invoicebot.states import StateMoved
from invoicebot.store import captchas, learned_links, learned_portals, portal_probes, taught_links
from invoicebot.store.fetch_attempts import list_attempts, record_attempt
from invoicebot.store.flow_b import (
    PERUNIO_CHOSEN,
    PERUNIO_INFLIGHT,
    SENT_PDF_DIGITAL,
    load_flow_data,
    merge_flow_data,
)
from invoicebot.store.gaps import get_gap
from invoicebot.store.invoices import (
    CpStatus,
    FileRecord,
    add_file,
    create_invoice,
    get_file_path,
    load_reading,
    lock_invoice,
    save_reading,
    set_flow,
    set_state,
    set_sunat_status,
    start_fetch_round,
)
from invoicebot.sunat.fake import FakeSunat
from invoicebot.sunat.port import DocKey, doc_key_text

pytestmark = pytest.mark.asyncio(loop_scope="session")

EXAMPLE = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
# From tests/synthetic_rucs.txt; no real RUC appears here.
STORE_RUC = "20000000001"
# A synthetic issuer the store directory does not know.
UNKNOWN_RUC = "20000000010"
#: The text of a BR-F13 queued by an earlier round (D215).
EARLIER_BR_F13 = "BR-F13 from an earlier round"
PORTAL_KEY = "synthetic_portal"
PORTAL_URL = "https://portal.ejemplo.pe/consulta"
TAUGHT_URL = "https://portal.ejemplo.pe/ensenado"
FLOW = "work_microsoft"
PROFILE = "yo"
SERIE = "F001"
NUMERO = "15160"
PDF_BYTES = b"%PDF-1.4 synthetic invoice\n"
XML_BYTES = (
    '<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"'
    ' xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2"'
    ' xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2">'
    f"<cbc:ID>{SERIE}-{NUMERO}</cbc:ID>"
    "<cbc:IssueDate>2026-11-13</cbc:IssueDate>"
    "<cbc:InvoiceTypeCode>01</cbc:InvoiceTypeCode>"
    "<cac:AccountingSupplierParty><cac:Party><cac:PartyIdentification>"
    f'<cbc:ID schemeID="6">{STORE_RUC}</cbc:ID>'
    "</cac:PartyIdentification></cac:Party></cac:AccountingSupplierParty>"
    '<cac:LegalMonetaryTotal><cbc:PayableAmount currencyID="PEN">49.90</cbc:PayableAmount>'
    "</cac:LegalMonetaryTotal></Invoice>"
).encode()
MINUTES_55 = 55
HOURS_5_5 = 5.5
HOURS_6_5 = 6.5
MINUTES_65 = 65
MINUTES_42 = 42
_FILE_BYTES: dict[Literal["pdf", "xml"], bytes] = {"pdf": PDF_BYTES, "xml": XML_BYTES}


def _config(
    fetchers: Sequence[str] = ("portal_registry",), *, required_docs: Sequence[str] = ("pdf", "xml")
) -> Config:
    """Return the example config with the work flow using ``fetchers`` and requiring ``required_docs``."""
    cfg = load_config(EXAMPLE)
    flow = cfg.flows[FLOW].model_copy(
        update={"fetchers": list(fetchers), "required_docs": list(required_docs)}
    )
    return cfg.model_copy(update={"flows": {**cfg.flows, FLOW: flow}})


def _directory() -> StoreDirectory:
    """Return a store directory with one store whose active portal retries in 1 h and 6 h."""
    portal = Portal(
        key=PORTAL_KEY,
        adapter="generic_form",
        status="active",
        retry_schedule=["1h", "6h"],
    )
    store = Store(
        ruc=STORE_RUC,
        razon_social="Comercio Sintético",
        tipo="01",
        brands=[Brand(comercio="Tienda Sintética")],
        portal=PORTAL_KEY,
    )
    return StoreDirectory(stores={STORE_RUC: store}, portals={PORTAL_KEY: portal})


def _inbox_schedule(flow: Flow, _invoice: FetchInvoice) -> tuple[timedelta, ...]:
    """Return the app's inbox entry: the flow's inbox schedule, or the default (D65, D98)."""
    inbox = flow.email_inbox
    return DEFAULT_RETRY_SCHEDULE if inbox is None else inbox.retry_schedule


def _portal_schedule(directory: StoreDirectory) -> Schedule:
    """Return the app's portal entry over ``directory``: the store's portal schedule or the default."""

    def schedule(_flow: Flow, invoice: FetchInvoice) -> tuple[timedelta, ...]:
        portal = portal_for(invoice.ruc_emisor, directory)
        return DEFAULT_RETRY_SCHEDULE if portal is None else portal.retry_schedule

    return schedule


def _field(value: str) -> Field:
    return Field(value=value, source="qr", confidence=1.0)


def _reading() -> Reading:
    """Build a complete synthetic reading the fetcher needs."""
    return Reading(
        fields={
            "ruc_emisor": _field(STORE_RUC),
            "tipo": _field("01"),
            "serie": _field(SERIE),
            "numero": _field(NUMERO),
            "total": _field("49.90"),
            "fecha_emision": _field("2026-11-13"),
        },
        document_url=None,
    )


def _reading_for(ruc_emisor: str) -> Reading:
    """Build the complete synthetic reading with ``ruc_emisor`` as its issuer."""
    fields = dict(_reading().fields)
    fields["ruc_emisor"] = _field(ruc_emisor)
    return Reading(fields=fields, document_url=None)


def _written(out_dir: Path, kind: Literal["pdf", "xml"], data: bytes) -> FetchedFile:
    """Write one small synthetic file into ``out_dir`` and return its reference."""
    path = out_dir / f"invoice.{kind}"
    path.write_bytes(data)
    return FetchedFile(
        kind=kind,
        path=path,
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
    )


class FakeFetcher:
    """A fetcher that writes ``kinds`` on ``ok``, a partial one otherwise, and returns its reason."""

    def __init__(
        self,
        reason: FetchReason,
        kinds: tuple[Literal["pdf", "xml"], ...] = ("pdf", "xml"),
        portal_key: str = PORTAL_KEY,
        sign_ins: tuple[InboxAccount, ...] = (),
    ) -> None:
        self.portal_key = portal_key
        self.sign_ins = sign_ins
        self.reason = reason
        self.kinds = kinds
        self.calls = 0
        self.invoices: list[FetchInvoice] = []

    async def fetch(self, invoice: FetchInvoice, out_dir: Path) -> FetchResult:
        self.calls += 1
        self.invoices.append(invoice)
        if self.reason is not FetchReason.OK:
            _written(out_dir, "pdf", PDF_BYTES)
            return FetchResult(self.reason, (), self.portal_key, sign_ins=self.sign_ins)
        files = tuple(_written(out_dir, kind, _FILE_BYTES[kind]) for kind in self.kinds)
        return FetchResult(FetchReason.OK, files, self.portal_key, sign_ins=self.sign_ins)


class LeavingFetcher(FakeFetcher):
    """An ok fetcher that moves the invoice out of FETCHING_DOCS before the handler commits."""

    def __init__(
        self,
        pool: AsyncConnectionPool[AsyncConnection[Any]],
        invoice_id: int,
    ) -> None:
        super().__init__(FetchReason.OK)
        self._pool = pool
        self._invoice_id = invoice_id

    async def fetch(self, invoice: FetchInvoice, out_dir: Path) -> FetchResult:
        result = await super().fetch(invoice, out_dir)
        async with self._pool.connection() as conn, conn.transaction():
            await set_state(conn, self._invoice_id, "DELIVERING")
        return result


class CancellingFetcher(FakeFetcher):
    """An ok fetcher that cancels the invoice before the handler commits (D95)."""

    def __init__(
        self,
        pool: AsyncConnectionPool[AsyncConnection[Any]],
        invoice_id: int,
    ) -> None:
        super().__init__(FetchReason.OK)
        self._pool = pool
        self._invoice_id = invoice_id

    async def fetch(self, invoice: FetchInvoice, out_dir: Path) -> FetchResult:
        result = await super().fetch(invoice, out_dir)
        async with self._pool.connection() as conn, conn.transaction():
            await set_state(conn, self._invoice_id, "CANCELLED", rule_id="BR-S07")
        return result


class RecordingFetcher:
    """A fetcher that records the folder each run gives it, then fails."""

    def __init__(self) -> None:
        self.out_dirs: list[Path] = []

    async def fetch(self, invoice: FetchInvoice, out_dir: Path) -> FetchResult:
        del invoice
        self.out_dirs.append(out_dir)
        raise RuntimeError("synthetic fetch failure")


def _all_exist(paths: Sequence[str]) -> bool:
    """Return True when every stored path still exists on disk."""
    return all(Path(path).exists() for path in paths)


class _CancellingPool:
    """A pool whose ``cancel_on``-th connection raises CancelledError after its inner context (R-5.1)."""

    def __init__(self, pool: AsyncConnectionPool[AsyncConnection[Any]], cancel_on: int) -> None:
        self._pool = pool
        self._cancel_on = cancel_on
        self.calls = 0

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[AsyncConnection[Any]]:
        """Yield a real pooled connection; the final one raises once the transaction has exited."""
        self.calls += 1
        cancels = self.calls == self._cancel_on
        async with self._pool.connection() as conn:
            yield conn
        if cancels:
            raise asyncio.CancelledError


async def _fetching_invoice(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    profile_id: str,
    *,
    reading: Reading | None = None,
    state: str = "FETCHING_DOCS",
) -> int:
    """Create a routed invoice with a stored reading and return its id."""
    async with pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, profile_id, "whatsapp")
        await save_reading(conn, invoice_id, reading or _reading())
        await set_flow(conn, invoice_id, FLOW)
        await set_state(conn, invoice_id, state)
    return invoice_id


def _job(invoice_id: int, job_id: int = 1) -> Job:
    """Build the job the handler receives for ``invoice_id``."""
    return Job(
        id=job_id,
        invoice_id=invoice_id,
        step=FETCH_STEP,
        attempts=0,
        crashes=0,
        lease_until=datetime.now(UTC),
    )


def _handler(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    fetcher: Fetcher,
    data_dir: Path,
    cfg: Config | None = None,
) -> Handler:
    """Build the fetch handler with the one-fetcher registry and the portal schedule."""
    directory = _directory()
    return make_fetch_handler(
        pool,
        cfg or _config(),
        directory,
        {FLOW: {"portal_registry": fetcher}},
        data_dir,
        FetchOptions(schedules={PORTAL_FETCHER: _portal_schedule(directory)}),
    )


async def _run(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    fetcher: Fetcher,
    invoice_id: int,
    data_dir: Path,
    job_id: int = 1,
    cfg: Config | None = None,
) -> None:
    """Run the fetch handler once with the given job id."""
    await _handler(pool, fetcher, data_dir, cfg)(_job(invoice_id, job_id))


async def _invoice(conn: AsyncConnection[Any], invoice_id: int) -> tuple[str, str | None, str | None]:
    cur = await conn.execute("SELECT state, rule_id, flow_id FROM invoices WHERE id = %s", (invoice_id,))
    row = await cur.fetchone()
    assert row is not None
    return str(row[0]), row[1], row[2]


async def _files(conn: AsyncConnection[Any], invoice_id: int) -> list[tuple[str, str, str, int]]:
    cur = await conn.execute(
        "SELECT kind, local_path, sha256, size FROM files WHERE invoice_id = %s ORDER BY id",
        (invoice_id,),
    )
    return [(str(kind), str(path), str(sha), int(size)) for kind, path, sha, size in await cur.fetchall()]


async def _attempts(conn: AsyncConnection[Any], invoice_id: int) -> list[tuple[str, str | None, bool, str]]:
    cur = await conn.execute(
        """
        SELECT fetcher, portal_key, ok, reason
        FROM fetch_attempts
        WHERE invoice_id = %s
        ORDER BY id
        """,
        (invoice_id,),
    )
    return [(str(fetcher), key, bool(ok), str(reason)) for fetcher, key, ok, reason in await cur.fetchall()]


async def _fetch_jobs(conn: AsyncConnection[Any], invoice_id: int) -> list[Any]:
    cur = await conn.execute(
        "SELECT run_after FROM jobs WHERE invoice_id = %s AND step = %s ORDER BY id",
        (invoice_id, FETCH_STEP),
    )
    return [row[0] for row in await cur.fetchall()]


async def _deliver_jobs(conn: AsyncConnection[Any], invoice_id: int) -> list[Any]:
    cur = await conn.execute(
        "SELECT run_after FROM jobs WHERE invoice_id = %s AND step = %s ORDER BY id",
        (invoice_id, DELIVER_STEP),
    )
    return [row[0] for row in await cur.fetchall()]


async def _latest_fetch_job_id(conn: AsyncConnection[Any], invoice_id: int) -> int:
    cur = await conn.execute(
        "SELECT id FROM jobs WHERE invoice_id = %s AND step = %s ORDER BY id DESC LIMIT 1",
        (invoice_id, FETCH_STEP),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def _latest_delay(conn: AsyncConnection[Any], invoice_id: int) -> timedelta:
    """Return the furthest fetch job's ``run_after`` relative to the database clock."""
    cur = await conn.execute(
        "SELECT max(run_after) - now() FROM jobs WHERE invoice_id = %s AND step = %s",
        (invoice_id, FETCH_STEP),
    )
    row = await cur.fetchone()
    assert row is not None
    assert row[0] is not None
    return row[0]


async def _outbox(conn: AsyncConnection[Any], profile_id: str) -> list[tuple[str, str | None]]:
    cur = await conn.execute(
        """
        SELECT payload_json->>'text', payload_json->>'rule_id'
        FROM outbox
        WHERE "to" = %s
        ORDER BY id
        """,
        (profile_id,),
    )
    return [(str(text), rule_id) for text, rule_id in await cur.fetchall()]


async def _outbox_buttons(conn: AsyncConnection[Any], profile_id: str) -> list[list[str]]:
    cur = await conn.execute(
        """
        SELECT payload_json->'buttons'
        FROM outbox
        WHERE "to" = %s
        ORDER BY id
        """,
        (profile_id,),
    )
    return [[str(button["id"]) for button in buttons] for (buttons,) in await cur.fetchall()]


async def _outbox_button_dicts(conn: AsyncConnection[Any], profile_id: str) -> list[list[dict[str, str]]]:
    """Return each outbox row's buttons as their wire dicts, oldest first."""
    cur = await conn.execute(
        """
        SELECT payload_json->'buttons'
        FROM outbox
        WHERE "to" = %s
        ORDER BY id
        """,
        (profile_id,),
    )
    return [cast(list[dict[str, str]], buttons) for (buttons,) in await cur.fetchall()]


async def _outbox_links(conn: AsyncConnection[Any], profile_id: str) -> list[list[dict[str, str]]]:
    """Return each outbox row's links as their wire dicts, oldest first."""
    cur = await conn.execute(
        """
        SELECT COALESCE(payload_json->'links', '[]'::jsonb)
        FROM outbox
        WHERE "to" = %s
        ORDER BY id
        """,
        (profile_id,),
    )
    return [cast(list[dict[str, str]], links) for (links,) in await cur.fetchall()]


async def _teach_link(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    ruc_emisor: str,
    profile_id: str,
    state: str,
    url: str = TAUGHT_URL,
) -> None:
    """Store a taught link for ``ruc_emisor`` in ``state``."""
    async with pool.connection() as conn, conn.transaction():
        await conn.execute(
            """
            INSERT INTO taught_links (ruc_emisor, url, profile_id, state)
            VALUES (%s, %s, %s, %s)
            """,
            (int(ruc_emisor), url, profile_id, state),
        )


async def _probe_ended(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    ruc_emisor: str,
    report: ProbeReport | None,
    link_version: int = 1,
) -> None:
    """Store the issuer's probe at ``link_version``: queued with no ``report``, else done with it (D193)."""
    async with pool.connection() as conn, conn.transaction():
        await portal_probes.start(conn, int(ruc_emisor), link_version, None)
        if report is not None:
            await portal_probes.finish(
                conn, int(ruc_emisor), link_version, report.outcome.value, report.model_dump(mode="json")
            )


_RECAPTCHA = ProbeReport(outcome=ProbeOutcome.CAPTCHA, captcha="recaptcha")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean_gap_state(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> AsyncIterator[None]:
    """Start each test from empty gaps and invoice links, so one test's raise cannot leak."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM invoice_gaps")
        await conn.execute("DELETE FROM gaps")
        await conn.execute("DELETE FROM portal_probes")
        await conn.execute("DELETE FROM taught_links")
        await conn.execute("DELETE FROM learned_portals")
    yield


async def _gaps(conn: AsyncConnection[Any]) -> list[tuple[str, str]]:
    """Return each gap's fingerprint and kind."""
    cur = await conn.execute("SELECT fingerprint, kind FROM gaps ORDER BY fingerprint")
    return [(str(fingerprint), str(kind)) for fingerprint, kind in await cur.fetchall()]


async def _gap_links(conn: AsyncConnection[Any], invoice_id: int) -> list[str]:
    """Return the fingerprints of the gaps linked to ``invoice_id``."""
    cur = await conn.execute(
        "SELECT fingerprint FROM invoice_gaps WHERE invoice_id = %s ORDER BY fingerprint",
        (invoice_id,),
    )
    return [str(row[0]) for row in await cur.fetchall()]


async def _seed_attempts(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    invoice_id: int,
    reason: str,
    count: int,
) -> None:
    async with pool.connection() as conn, conn.transaction():
        for _ in range(count):
            await record_attempt(conn, invoice_id, "portal_registry", PORTAL_KEY, reason, 1)


async def test_ok_stores_both_files_and_moves_to_delivering(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-5.1, R-5.7: an ok fetch stores both files, records one attempt and enqueues deliver."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    fetcher = FakeFetcher(FetchReason.OK)

    await _run(db_pool, fetcher, invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        invoice = await _invoice(conn, invoice_id)
        files = await _files(conn, invoice_id)
        attempts = await _attempts(conn, invoice_id)
        jobs = await _fetch_jobs(conn, invoice_id)
        deliver_jobs = await _deliver_jobs(conn, invoice_id)
    assert invoice == ("DELIVERING", None, FLOW)
    assert [(kind, sha, size) for kind, _path, sha, size in files] == [
        ("pdf", hashlib.sha256(PDF_BYTES).hexdigest(), len(PDF_BYTES)),
        ("xml", hashlib.sha256(XML_BYTES).hexdigest(), len(XML_BYTES)),
    ]
    out_dir = tmp_path / "tmp" / str(invoice_id)
    assert all(Path(path).is_relative_to(out_dir) for _kind, path, _sha, _size in files)
    assert attempts == [("portal_registry", PORTAL_KEY, True, "ok")]
    assert jobs == []
    assert len(deliver_jobs) == 1


async def test_timeout_result_leaves_no_fetch_folder(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-9.2: a fetch that ends in timeout leaves no folder under tmp/."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)

    await _run(db_pool, FakeFetcher(FetchReason.TIMEOUT), invoice_id, tmp_path)

    out_root = tmp_path / "tmp" / str(invoice_id)
    assert not out_root.exists() or not any(out_root.rglob("*"))


async def test_ok_result_keeps_its_files(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-9.2: an ok fetch keeps its files under tmp/ for deliver to move."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)

    await _run(db_pool, FakeFetcher(FetchReason.OK), invoice_id, tmp_path)

    (out_dir,) = (tmp_path / "tmp" / str(invoice_id)).iterdir()
    assert sorted(path.name for path in out_dir.iterdir()) == ["invoice.pdf", "invoice.xml"]


async def test_failed_commit_leaves_no_fetch_folder(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-9.2, D228: a run whose COMMIT fails leaves no files under tmp/ and raises."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    name = f"fail_commit_{uuid4().hex}"
    async with db_pool.connection() as conn:
        await conn.execute(
            f"CREATE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS "
            f"$$ BEGIN IF NEW.invoice_id = {invoice_id} THEN RAISE EXCEPTION 'commit refused'; END IF; "
            "RETURN NEW; END $$"
        )
        await conn.execute(
            f"CREATE CONSTRAINT TRIGGER {name} AFTER INSERT ON fetch_attempts "
            f"DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION {name}()"
        )
        await conn.commit()
    try:
        with pytest.raises(Exception, match="commit refused"):
            await _run(db_pool, FakeFetcher(FetchReason.OK), invoice_id, tmp_path)
    finally:
        async with db_pool.connection() as conn:
            await conn.execute(f"DROP TRIGGER {name} ON fetch_attempts")
            await conn.execute(f"DROP FUNCTION {name}()")
            await conn.commit()

    out_root = tmp_path / "tmp" / str(invoice_id)
    assert not out_root.exists() or not any(out_root.rglob("*"))


async def test_failed_commit_keeps_the_paid_download_for_the_next_run(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S5, E-D055: a paid download survives a refused commit, so the next run pays nothing."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    key = doc_key_text(DocKey(STORE_RUC, "01", SERIE, int(NUMERO), "recibido"))
    fake = FakeSunat({}, {key: {"pdf": b"%PDF-1.4 synthetic"}})
    cfg = _config(("perunio",), required_docs=("pdf",))
    fetcher = PerunioFetcher(fake, frozenset({"pdf"}), cfg.limits.media.max_bytes)
    handler = make_fetch_handler(db_pool, cfg, _directory(), {FLOW: {"perunio": fetcher}}, tmp_path)
    await _sunat_says(db_pool, invoice_id, 1)
    name = f"fail_commit_{uuid4().hex}"
    async with db_pool.connection() as conn:
        await conn.execute(
            f"CREATE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS "
            f"$$ BEGIN IF NEW.invoice_id = {invoice_id} THEN RAISE EXCEPTION 'commit refused'; END IF; "
            "RETURN NEW; END $$"
        )
        await conn.execute(
            f"CREATE CONSTRAINT TRIGGER {name} AFTER INSERT ON fetch_attempts "
            f"DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION {name}()"
        )
        await conn.commit()
    try:
        with pytest.raises(Exception, match="commit refused"):
            await handler(_job(invoice_id))
    finally:
        async with db_pool.connection() as conn:
            await conn.execute(f"DROP TRIGGER {name} ON fetch_attempts")
            await conn.execute(f"DROP FUNCTION {name}()")
            await conn.commit()

    await handler(_job(invoice_id, 2))

    async with db_pool.connection() as conn:
        attempts = await _attempts(conn, invoice_id)
    assert [attempt[3] for attempt in attempts] == ["ok"]
    assert fake.calls == [("fetch", key)]


async def test_ok_without_a_required_document_records_missing_docs_and_chains(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-5.1: an ok fetch lacking a required document records missing_docs and runs the next fetcher."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    first = FakeFetcher(FetchReason.OK, kinds=("pdf",))
    second = FakeFetcher(FetchReason.TECHNICAL)
    handler = make_fetch_handler(
        db_pool,
        _config(("portal_registry", "manual")),
        _directory(),
        {FLOW: {"portal_registry": first, "manual": second}},
        tmp_path,
    )

    await handler(_job(invoice_id))

    async with db_pool.connection() as conn:
        invoice = await _invoice(conn, invoice_id)
        files = await _files(conn, invoice_id)
        attempts = await _attempts(conn, invoice_id)
        jobs = await _fetch_jobs(conn, invoice_id)
        next_job_id = await _latest_fetch_job_id(conn, invoice_id)
    assert invoice == ("FETCHING_DOCS", None, FLOW)
    assert files == []
    assert attempts == [("portal_registry", PORTAL_KEY, False, "missing_docs")]
    assert len(jobs) == 1  # the next fetch job runs at once, so the chain moves on
    out_root = tmp_path / "tmp" / str(invoice_id)
    assert not out_root.exists() or not any(out_root.rglob("*"))

    await handler(_job(invoice_id, next_job_id))

    assert (first.calls, second.calls) == (1, 1)


async def test_unremovable_file_of_a_missing_required_document_still_chains(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-S5: a file that cannot be removed still records missing_docs and chains, with no raise."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    first = FakeFetcher(FetchReason.OK, kinds=("pdf",))
    second = FakeFetcher(FetchReason.TECHNICAL)
    handler = make_fetch_handler(
        db_pool,
        _config(("portal_registry", "manual")),
        _directory(),
        {FLOW: {"portal_registry": first, "manual": second}},
        tmp_path,
    )

    def refuse(self: Path, missing_ok: bool = False) -> None:
        raise PermissionError("read-only")

    monkeypatch.setattr(Path, "unlink", refuse)

    await handler(_job(invoice_id))

    async with db_pool.connection() as conn:
        attempts = await _attempts(conn, invoice_id)
        jobs = await _fetch_jobs(conn, invoice_id)
    assert attempts == [("portal_registry", PORTAL_KEY, False, "missing_docs")]
    assert len(jobs) == 1


async def test_not_found_yet_schedules_one_retry_and_one_status_message(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D65, R-5.7: a not-found-yet records the attempt, retries in about 1 h and says so once."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    fetcher = FakeFetcher(FetchReason.NOT_FOUND_YET)

    await _run(db_pool, fetcher, invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        invoice = await _invoice(conn, invoice_id)
        attempts = await _attempts(conn, invoice_id)
        cur = await conn.execute(
            "SELECT run_after - now() FROM jobs WHERE invoice_id = %s AND step = %s",
            (invoice_id, FETCH_STEP),
        )
        delays = [row[0] for row in await cur.fetchall()]
        outbox = await _outbox(conn, profile_id)
    assert invoice == ("FETCHING_DOCS", None, FLOW)
    assert attempts == [("portal_registry", PORTAL_KEY, False, "not_found_yet")]
    assert len(delays) == 1
    assert MINUTES_55 <= delays[0].total_seconds() / 60 <= MINUTES_65
    assert outbox == [(FETCH_WAITING.format(id=invoice_id), None)]


async def test_not_found_yet_with_an_empty_retry_schedule_schedules_at_once_and_says_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D65: an empty retry_schedule enqueues the next job at once and sends no FETCH_WAITING message."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    fetcher = FakeFetcher(FetchReason.NOT_FOUND_YET)
    directory = _directory()
    portal = directory.portals[PORTAL_KEY].model_copy(update={"retry_schedule": ()})
    directory = directory.model_copy(update={"portals": {PORTAL_KEY: portal}})
    handler = make_fetch_handler(
        db_pool,
        _config(),
        directory,
        {FLOW: {"portal_registry": fetcher}},
        tmp_path,
        FetchOptions(schedules={PORTAL_FETCHER: _portal_schedule(directory)}),
    )

    await handler(_job(invoice_id))

    async with db_pool.connection() as conn:
        attempts = await _attempts(conn, invoice_id)
        jobs = await _fetch_jobs(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert attempts == [("portal_registry", PORTAL_KEY, False, "not_found_yet")]
    assert len(jobs) == 1  # the next job is due at once, so the chain moves on
    assert abs((jobs[0] - datetime.now(UTC)).total_seconds()) < 10
    assert outbox == []


async def test_fetcher_without_a_schedule_entry_retries_on_the_default_schedule(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-5.2: a fetcher with no entry in ``schedules`` retries on DEFAULT_RETRY_SCHEDULE."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    fetcher = FakeFetcher(FetchReason.NOT_FOUND_YET)
    handler = make_fetch_handler(
        db_pool,
        _config(("made_up_fetcher",)),
        _directory(),
        {FLOW: {"made_up_fetcher": fetcher}},
        tmp_path,
        FetchOptions(schedules={}),
    )

    await handler(_job(invoice_id))
    async with db_pool.connection() as conn:
        retry_job_id = await _latest_fetch_job_id(conn, invoice_id)
        first_delay = await _latest_delay(conn, invoice_id)

    await handler(_job(invoice_id, retry_job_id))
    async with db_pool.connection() as conn:
        second_delay = await _latest_delay(conn, invoice_id)

    assert MINUTES_55 <= first_delay.total_seconds() / 60 <= MINUTES_65
    assert HOURS_5_5 <= second_delay.total_seconds() / 3600 <= HOURS_6_5


async def test_schedule_entry_for_a_made_up_fetcher_sets_its_retry_delay(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-5.2: an entry for a made-up fetcher name is used for that fetcher."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    fetcher = FakeFetcher(FetchReason.NOT_FOUND_YET)
    handler = make_fetch_handler(
        db_pool,
        _config(("made_up_fetcher",)),
        _directory(),
        {FLOW: {"made_up_fetcher": fetcher}},
        tmp_path,
        FetchOptions(schedules={"made_up_fetcher": lambda _flow, _invoice: (timedelta(minutes=MINUTES_42),)}),
    )

    await handler(_job(invoice_id))

    async with db_pool.connection() as conn:
        delay = await _latest_delay(conn, invoice_id)
    assert abs(delay.total_seconds() - MINUTES_42 * 60) < 60


async def test_second_not_found_yet_retries_in_6h_without_a_second_message(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D65, R-5.1: the retry job runs the portal again; a second not-found-yet waits 6 h, no new message."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    fetcher = FakeFetcher(FetchReason.NOT_FOUND_YET)
    await _run(db_pool, fetcher, invoice_id, tmp_path)
    async with db_pool.connection() as conn:
        retry_job_id = await _latest_fetch_job_id(conn, invoice_id)

    await _run(db_pool, fetcher, invoice_id, tmp_path, retry_job_id)

    async with db_pool.connection() as conn:
        attempts = await _attempts(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
        cur = await conn.execute(
            "SELECT max(run_after) - now() FROM jobs WHERE invoice_id = %s AND step = %s",
            (invoice_id, FETCH_STEP),
        )
        row = await cur.fetchone()
    assert fetcher.calls == 2
    assert len(attempts) == 2
    assert len(outbox) == 1
    assert row is not None
    assert HOURS_5_5 <= row[0].total_seconds() / 3600 <= HOURS_6_5


async def test_running_the_same_fetch_job_twice_fetches_once(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-5.1: a redelivered job is superseded, so it fetches nothing and records no attempt."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    async with db_pool.connection() as conn, conn.transaction():
        job_id = await enqueue(conn, invoice_id, FETCH_STEP)
    fetcher = FakeFetcher(FetchReason.NOT_FOUND_YET)
    handler = _handler(db_pool, fetcher, tmp_path)
    job = _job(invoice_id, job_id)

    await handler(job)
    await handler(job)

    async with db_pool.connection() as conn:
        attempts = await _attempts(conn, invoice_id)
        jobs = await _fetch_jobs(conn, invoice_id)
    assert fetcher.calls == 1
    assert attempts == [("portal_registry", PORTAL_KEY, False, "not_found_yet")]
    assert len(jobs) == 2  # the original job and the one retry the first run scheduled


async def test_second_run_of_the_same_ok_job_writes_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-5.1: a second run of an ok job records no attempt and no file, and leaves DELIVERING."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    fetcher = FakeFetcher(FetchReason.OK)
    handler = _handler(db_pool, fetcher, tmp_path)
    job = _job(invoice_id)

    await handler(job)
    await handler(job)

    async with db_pool.connection() as conn:
        invoice = await _invoice(conn, invoice_id)
        files = await _files(conn, invoice_id)
        attempts = await _attempts(conn, invoice_id)
    assert invoice == ("DELIVERING", None, FLOW)
    assert attempts == [("portal_registry", PORTAL_KEY, True, "ok")]
    assert [kind for kind, _path, _sha, _size in files] == ["pdf", "xml"]
    assert fetcher.calls == 1


async def test_run_that_leaves_fetching_after_its_fetch_removes_its_folder(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-9.2: a run whose state changed during the fetch writes nothing and leaves no files."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    fetcher = LeavingFetcher(db_pool, invoice_id)
    handler = _handler(db_pool, fetcher, tmp_path)

    await handler(_job(invoice_id))

    async with db_pool.connection() as conn:
        attempts = await _attempts(conn, invoice_id)
        files = await _files(conn, invoice_id)
    out_root = tmp_path / "tmp" / str(invoice_id)
    assert not out_root.exists() or not any(out_root.rglob("*"))
    assert attempts == []
    assert files == []


async def test_commit_that_raises_after_the_fetch_removes_its_folder(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-9.2: a fetch whose commit raises (here StateMoved) rolls back and leaves no files."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    handler = _handler(db_pool, FakeFetcher(FetchReason.OK), tmp_path)

    async def moved(conn: AsyncConnection[Any], invoice_id: int, state: str, **kwargs: Any) -> None:
        raise StateMoved(invoice_id, kwargs.get("expected"), "DELIVERING")

    monkeypatch.setattr("invoicebot.pipeline.fetch.set_state", moved)
    with pytest.raises(StateMoved):
        await handler(_job(invoice_id))

    async with db_pool.connection() as conn:
        attempts = await _attempts(conn, invoice_id)
        files = await _files(conn, invoice_id)
    out_root = tmp_path / "tmp" / str(invoice_id)
    assert not out_root.exists() or not any(out_root.rglob("*"))
    assert attempts == []
    assert files == []


async def test_cancel_after_the_commit_keeps_the_committed_files(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-5.1: a cancellation after the commit keeps the files the committed rows point to."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    pool = _CancellingPool(db_pool, cancel_on=2)
    handler = _handler(pool, FakeFetcher(FetchReason.OK), tmp_path)

    with pytest.raises(asyncio.CancelledError):
        await handler(_job(invoice_id))

    async with db_pool.connection() as conn:
        invoice = await _invoice(conn, invoice_id)
        files = await _files(conn, invoice_id)
    assert invoice == ("DELIVERING", None, FLOW)
    assert [kind for kind, _path, _sha, _size in files] == ["pdf", "xml"]
    assert _all_exist([path for _kind, path, _sha, _size in files])


async def test_invoice_cancelled_mid_fetch_stays_cancelled_and_writes_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D95: an invoice cancelled during its fetch keeps CANCELLED with no files or message."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    fetcher = CancellingFetcher(db_pool, invoice_id)

    await _run(db_pool, fetcher, invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        invoice = await _invoice(conn, invoice_id)
        files = await _files(conn, invoice_id)
        attempts = await _attempts(conn, invoice_id)
        deliver_jobs = await _deliver_jobs(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert invoice == ("CANCELLED", "BR-S07", FLOW)
    assert files == []
    assert attempts == []
    assert deliver_jobs == []
    assert outbox == []


async def test_two_runs_of_one_job_use_different_out_dirs(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-9.2: each run of a job gets its own folder, so one cannot remove the other's files."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    fetcher = RecordingFetcher()
    handler = _handler(db_pool, fetcher, tmp_path)
    job = _job(invoice_id)

    for _ in range(2):
        with pytest.raises(RuntimeError, match="synthetic fetch failure"):
            await handler(job)

    assert len(fetcher.out_dirs) == 2
    assert fetcher.out_dirs[0] != fetcher.out_dirs[1]


@pytest.mark.parametrize(("buyer_is_owner", "has_line"), [(True, False), (False, True)])
async def test_sunat_line_is_left_out_on_the_owners_own_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    *,
    buyer_is_owner: bool,
    has_line: bool,
) -> None:
    """BR-F01, D153: the SUNAT "no aplica" line is left out when the buyer is the owner's company."""
    cfg = load_config(EXAMPLE)
    fields = dict(_reading().fields)
    fields["tipo_doc_adq"] = _field("6")
    fields["num_doc_adq"] = _field(cfg.owner.ruc if buyer_is_owner else "20999999991")
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(
        db_pool, profile_id, reading=Reading(fields=fields, document_url=None)
    )
    await _seed_attempts(db_pool, invoice_id, "not_found_yet", 3)

    await _run(db_pool, FakeFetcher(FetchReason.NOT_FOUND_YET), invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        text = (await _outbox(conn, profile_id))[0][0]
    assert (MESSAGES["BR-F01"] in text) is has_line


async def test_the_resolved_flow_decides_which_kinds_the_manual_message_names(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-F07, Q48: the flow the resolver gives (Solo el PDF) names only the PDF, in both lines."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    await _seed_attempts(db_pool, invoice_id, "not_found_yet", 3)
    directory = _directory()

    async def pdf_only(_conn: Any, _name: str, flow: Any) -> Any:
        return flow.model_copy(update={"required_docs": ["pdf"]})

    handler = make_fetch_handler(
        db_pool,
        _config(),
        directory,
        {FLOW: {"portal_registry": FakeFetcher(FetchReason.NOT_FOUND_YET)}},
        tmp_path,
        FetchOptions(schedules={PORTAL_FETCHER: _portal_schedule(directory)}, flow_resolver=pdf_only),
    )
    await handler(_job(invoice_id, 1))

    async with db_pool.connection() as conn:
        text = (await _outbox(conn, profile_id))[0][0]
    assert text.startswith(f"❗ No pude obtener el PDF de {SERIE}-{NUMERO}.")
    assert "Puedes enviarme el PDF aquí" in text
    assert "XML" not in text


async def test_not_found_yet_past_the_last_retry_ends_manual_required(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-F07: a fetcher whose retries are used up sends the invoice to MANUAL_REQUIRED."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    await _seed_attempts(db_pool, invoice_id, "not_found_yet", 3)
    fetcher = FakeFetcher(FetchReason.NOT_FOUND_YET)

    await _run(db_pool, fetcher, invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        invoice = await _invoice(conn, invoice_id)
        attempts = await _attempts(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert invoice == ("MANUAL_REQUIRED", "BR-F07", FLOW)
    assert len(attempts) == 3
    assert fetcher.calls == 0
    assert len(outbox) == 1
    text, rule_id = outbox[0]
    assert rule_id == "BR-F07"
    assert text.startswith(f"❗ No pude obtener el PDF y el XML de {SERIE}-{NUMERO}.")
    assert "• Portal del comercio: no encontré el comprobante" in text
    assert "Puedes enviarme el PDF y el XML aquí" in text


@pytest.mark.parametrize(
    ("code", "own_buyer", "registered"),
    [(1, True, True), (1, False, False), (0, True, False), (None, True, False)],
)
async def test_chain_end_text_says_registered_only_for_a_confirmed_receipt(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    code: int | None,
    own_buyer: bool,
    registered: bool,
) -> None:
    """BR-F07, D260: SUNAT code 1 on a receipt of the company gives the photo text; else the plain BR-F07."""
    fields = dict(_reading().fields)
    fields["num_doc_adq"] = _field(load_config(EXAMPLE).owner.ruc if own_buyer else "20999999991")
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(
        db_pool, profile_id, reading=Reading(fields=fields, document_url=None)
    )
    await _seed_attempts(db_pool, invoice_id, "not_found_yet", 3)
    if code is not None:
        await _sunat_says(db_pool, invoice_id, code)

    await _run(db_pool, FakeFetcher(FetchReason.NOT_FOUND_YET), invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
        invoice = await _invoice(conn, invoice_id)
    assert invoice == ("MANUAL_REQUIRED", "BR-F07", FLOW)
    assert [rule_id for _text, rule_id in outbox] == ["BR-F07"]
    assert ("lo registré con su foto" in outbox[0][0]) is registered


async def test_chain_end_manual_required_carries_retry_and_cancel_buttons(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D190, BR-F07: the chain's last message carries [🔄 Reintentar] and [✖️ Anular] for its invoice."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    await _seed_attempts(db_pool, invoice_id, "not_found_yet", 3)

    await _run(db_pool, FakeFetcher(FetchReason.NOT_FOUND_YET), invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
        buttons = await _outbox_button_dicts(conn, profile_id)
    assert [rule_id for _text, rule_id in outbox] == ["BR-F07"]
    assert buttons == [
        [
            {"id": f"/reprocesar {invoice_id}", "title": "🔄 Reintentar"},
            {"id": f"/cancelar {invoice_id}", "title": "✖️ Anular"},
        ]
    ]


async def test_xml_mismatch_ends_manual_required_with_its_line(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-F07: a final xml_mismatch moves on to the next run, which ends in MANUAL_REQUIRED."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    fetcher = FakeFetcher(FetchReason.XML_MISMATCH)

    await _run(db_pool, fetcher, invoice_id, tmp_path)
    async with db_pool.connection() as conn:
        next_job_id = await _latest_fetch_job_id(conn, invoice_id)

    await _run(db_pool, fetcher, invoice_id, tmp_path, next_job_id)

    async with db_pool.connection() as conn:
        invoice = await _invoice(conn, invoice_id)
        attempts = await _attempts(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert invoice == ("MANUAL_REQUIRED", "BR-F07", FLOW)
    assert fetcher.calls == 1
    assert attempts == [("portal_registry", PORTAL_KEY, False, "xml_mismatch")]
    assert len(outbox) == 1
    assert "• Portal del comercio: el XML no coincide" in outbox[0][0]


async def test_no_portal_exhaustion_raises_one_linked_gap_and_the_gap_line(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-F02: an exhausted chain with no_portal makes one linked gap and ends BR-F07 with its line."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    await _seed_attempts(db_pool, invoice_id, "no_portal", 1)

    await _run(db_pool, FakeFetcher(FetchReason.NO_PORTAL), invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        invoice = await _invoice(conn, invoice_id)
        gaps = await _gaps(conn)
        links = await _gap_links(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert invoice == ("MANUAL_REQUIRED", "BR-F07", FLOW)
    assert gaps == [(f"portal_missing:{STORE_RUC}", "PORTAL_MISSING")]
    assert links == [f"portal_missing:{STORE_RUC}"]
    # BR-F02 asks this sender for the portal after BR-F07's message.
    assert len(outbox) == 2
    text, rule_id = outbox[0]
    assert rule_id == "BR-F07"
    assert text.endswith(GAP_LINE_PORTAL)


async def test_not_found_exhaustion_raises_no_gap_and_leaves_no_trailing_space(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-11.3: an exhausted chain with only not_found raises no gap and ends BR-F07 at "lo completo."."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    await _seed_attempts(db_pool, invoice_id, "not_found", 1)

    await _run(db_pool, FakeFetcher(FetchReason.NOT_FOUND), invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        invoice = await _invoice(conn, invoice_id)
        gaps = await _gaps(conn)
        links = await _gap_links(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert invoice == ("MANUAL_REQUIRED", "BR-F07", FLOW)
    assert gaps == []
    assert links == []
    assert len(outbox) == 1
    text, rule_id = outbox[0]
    assert rule_id == "BR-F07"
    assert text.endswith("lo completo.")


async def test_two_invoices_of_one_issuer_share_one_gap_with_two_links(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-11.2: two exhausted invoices of one issuer make one gap linked to both."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_ids = [await _fetching_invoice(db_pool, profile_id) for _ in range(2)]

    for invoice_id in invoice_ids:
        await _seed_attempts(db_pool, invoice_id, "no_portal", 1)
        await _run(db_pool, FakeFetcher(FetchReason.NO_PORTAL), invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        gaps = await _gaps(conn)
        links = [await _gap_links(conn, invoice_id) for invoice_id in invoice_ids]
        cur = await conn.execute(
            "SELECT count FROM gaps WHERE fingerprint = %s",
            (f"portal_missing:{STORE_RUC}",),
        )
        row = await cur.fetchone()
    assert gaps == [(f"portal_missing:{STORE_RUC}", "PORTAL_MISSING")]
    assert links == [[f"portal_missing:{STORE_RUC}"], [f"portal_missing:{STORE_RUC}"]]
    assert row == (2,)


async def test_invoice_outside_fetching_docs_is_left_alone(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-5.1: an invoice in ROUTING is not fetched and nothing about it changes."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id, state="ROUTING")
    fetcher = FakeFetcher(FetchReason.OK)

    await _run(db_pool, fetcher, invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        invoice = await _invoice(conn, invoice_id)
        files = await _files(conn, invoice_id)
        attempts = await _attempts(conn, invoice_id)
        jobs = await _fetch_jobs(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert invoice == ("ROUTING", None, FLOW)
    assert fetcher.calls == 0
    assert files == []
    assert attempts == []
    assert jobs == []
    assert outbox == []


async def test_flow_with_nothing_to_fetch_moves_to_delivering(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D144: a flow with no fetchers and no required documents moves to DELIVERING with one deliver job."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    fetcher = FakeFetcher(FetchReason.OK)

    await _run(db_pool, fetcher, invoice_id, tmp_path, cfg=_config((), required_docs=()))

    async with db_pool.connection() as conn:
        invoice = await _invoice(conn, invoice_id)
        attempts = await _attempts(conn, invoice_id)
        files = await _files(conn, invoice_id)
        fetch_jobs = await _fetch_jobs(conn, invoice_id)
        deliver_jobs = await _deliver_jobs(conn, invoice_id)
    assert invoice == ("DELIVERING", None, FLOW)
    assert fetcher.calls == 0
    assert attempts == []
    assert files == []
    assert fetch_jobs == []
    assert len(deliver_jobs) == 1


async def test_flow_with_nothing_to_fetch_but_a_required_document_ends_manual_required(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D144: a flow with no fetchers but a required document still ends in MANUAL_REQUIRED with BR-F07."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    fetcher = FakeFetcher(FetchReason.OK)

    await _run(db_pool, fetcher, invoice_id, tmp_path, cfg=_config((), required_docs=("pdf",)))

    async with db_pool.connection() as conn:
        invoice = await _invoice(conn, invoice_id)
        attempts = await _attempts(conn, invoice_id)
        deliver_jobs = await _deliver_jobs(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert invoice == ("MANUAL_REQUIRED", "BR-F07", FLOW)
    assert fetcher.calls == 0
    assert attempts == []
    assert deliver_jobs == []
    assert len(outbox) == 1
    text, rule_id = outbox[0]
    assert rule_id == "BR-F07"
    assert text.startswith(f"❗ No pude obtener el PDF de {SERIE}-{NUMERO}.")


async def _store_sent_pdf(
    pool: AsyncConnectionPool[AsyncConnection[Any]], invoice_id: int, *, digital: bool
) -> None:
    """Store the PDF the invoice arrived as, flagged digital when its text layer was read (D261)."""
    async with pool.connection() as conn, conn.transaction():
        await add_file(conn, invoice_id, FileRecord("pdf", "/sent.pdf", None, "0" * 64, 10))
        if digital:
            await merge_flow_data(conn, invoice_id, {SENT_PDF_DIGITAL: True})


async def test_digital_sent_pdf_is_the_document_of_a_pdf_only_flow(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-5.1, D261: a PDF read from its text layer is the flow's PDF, so no fetcher runs."""
    invoice_id = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}")
    await _store_sent_pdf(db_pool, invoice_id, digital=True)
    fetcher = FakeFetcher(FetchReason.OK)

    await _run(db_pool, fetcher, invoice_id, tmp_path, cfg=_config(required_docs=("pdf",)))

    async with db_pool.connection() as conn:
        invoice = await _invoice(conn, invoice_id)
        attempts = await _attempts(conn, invoice_id)
        deliver_jobs = await _deliver_jobs(conn, invoice_id)
    assert invoice == ("DELIVERING", None, FLOW)
    assert fetcher.calls == 0
    assert attempts == []
    assert len(deliver_jobs) == 1


async def test_scanned_sent_pdf_still_runs_the_chain(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-5.1, D261: a PDF read by OCR counts as a photo, so the chain still looks for the digital one."""
    invoice_id = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}")
    await _store_sent_pdf(db_pool, invoice_id, digital=False)
    fetcher = FakeFetcher(FetchReason.OK)

    await _run(db_pool, fetcher, invoice_id, tmp_path, cfg=_config(required_docs=("pdf",)))

    assert fetcher.calls == 1


async def test_digital_sent_pdf_leaves_a_flow_that_needs_the_xml_to_look_for_the_xml_only(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-5.1, D261: flow B still runs the chain, but an XML alone completes it: the PDF is in hand."""
    invoice_id = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}")
    await _store_sent_pdf(db_pool, invoice_id, digital=True)
    fetcher = FakeFetcher(FetchReason.OK, kinds=("xml",))

    await _run(db_pool, fetcher, invoice_id, tmp_path, cfg=_config(required_docs=("pdf", "xml")))

    async with db_pool.connection() as conn:
        invoice = await _invoice(conn, invoice_id)
    assert fetcher.calls == 1
    assert invoice[0] == "DELIVERING"


async def _choose_perunio_round(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    data_dir: Path,
    *,
    chosen: bool,
    code: int | None = 1,
) -> tuple[FakeFetcher, FakeFetcher, int]:
    """Run flow B (portal, perunio) for a digital sent PDF; return the portal, perunio and invoice id."""
    invoice_id = await _fetching_invoice(pool, f"fetch-{uuid4().hex}")
    await _store_sent_pdf(pool, invoice_id, digital=True)
    await _sunat_says(pool, invoice_id, code)
    if chosen:
        async with pool.connection() as conn, conn.transaction():
            await merge_flow_data(conn, invoice_id, {PERUNIO_CHOSEN: True})
    portal = FakeFetcher(FetchReason.NOT_FOUND)
    perunio = FakeFetcher(FetchReason.OK, kinds=("xml",))
    cfg = _config(("portal_registry",), required_docs=("pdf", "xml"))
    handler = make_fetch_handler(
        pool, cfg, _directory(), {FLOW: {"portal_registry": portal, "perunio": perunio}}, data_dir
    )
    await _drain(pool, handler, invoice_id)
    return portal, perunio, invoice_id


async def test_chosen_perunio_runs_alone_for_the_xml(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-5.1, D261, BR-F32: after the sender's choice only Perunio runs, and the sent PDF is kept."""
    portal, perunio, invoice_id = await _choose_perunio_round(db_pool, tmp_path, chosen=True)

    async with db_pool.connection() as conn:
        state = (await _invoice(conn, invoice_id))[0]
        attempts = await _attempts(conn, invoice_id)
        pdf = await get_file_path(conn, invoice_id, "pdf")
    assert (portal.calls, perunio.calls) == (0, 1)
    assert [attempt[0] for attempt in attempts] == ["perunio"]
    assert state == "DELIVERING"
    assert pdf == "/sent.pdf"


async def test_perunio_is_not_run_by_the_chain_of_a_flow_that_does_not_list_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-5.1, D261: without the sender's choice Perunio never runs in flow B."""
    portal, perunio, invoice_id = await _choose_perunio_round(db_pool, tmp_path, chosen=False)

    async with db_pool.connection() as conn:
        state = (await _invoice(conn, invoice_id))[0]
    assert perunio.calls == 0
    assert portal.calls >= 1
    assert state == "MANUAL_REQUIRED"


async def test_chosen_perunio_still_waits_for_sunat_code_1(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D250: a chosen Perunio is not asked while SUNAT has not accepted the receipt."""
    _, perunio, _ = await _choose_perunio_round(db_pool, tmp_path, chosen=True, code=0)

    assert perunio.calls == 0


@dataclasses.dataclass(frozen=True)
class _OfferCase:
    """What decides whether BR-F07 offers Perunio: the defaults are the case where it does (D261)."""

    digital: bool = True
    code: int | None = 1
    chosen: bool = False
    listed: bool = False
    registered: bool = True
    perunio_reason: FetchReason = FetchReason.NOT_FOUND


async def _br_f07_after_flow_b_miss(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    data_dir: Path,
    case: _OfferCase | None = None,
    ids: list[int] | None = None,
) -> tuple[list[str], str]:
    """Run flow B until BR-F07; return the buttons' ids and the text of that message."""
    case = case or _OfferCase()
    digital, code, chosen, listed, registered = (
        case.digital,
        case.code,
        case.chosen,
        case.listed,
        case.registered,
    )
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(pool, profile_id)
    if ids is not None:
        ids.append(invoice_id)
    await _store_sent_pdf(pool, invoice_id, digital=digital)
    await _sunat_says(pool, invoice_id, code)
    if chosen:
        async with pool.connection() as conn, conn.transaction():
            await merge_flow_data(conn, invoice_id, {PERUNIO_CHOSEN: True})
    registry: dict[str, Fetcher] = {"portal_registry": FakeFetcher(FetchReason.NOT_FOUND)}
    if registered:
        registry["perunio"] = FakeFetcher(case.perunio_reason, kinds=("xml",))
    fetchers = ("portal_registry", "perunio") if listed else ("portal_registry",)
    cfg = _config(fetchers, required_docs=("pdf", "xml"))
    await _drain(pool, make_fetch_handler(pool, cfg, _directory(), {FLOW: registry}, data_dir), invoice_id)
    async with pool.connection() as conn:
        rows = [row for row in await _outbox(conn, profile_id) if row[1] == "BR-F07"]
        buttons = await _outbox_buttons(conn, profile_id)
    assert len(rows) == 1
    return buttons[-1], rows[0][0]


async def test_br_f07_offers_perunio_for_the_xml_to_a_sender_with_a_digital_pdf(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-F32, D261: SUNAT code 1 and a digital PDF in hand add Perunio's line and its button."""
    buttons, text = await _br_f07_after_flow_b_miss(db_pool, tmp_path)

    assert [button.split(" ")[0] for button in buttons] == ["/reprocesar", "/perunio", "/cancelar"]
    assert text.endswith(PERUNIO_OFFER_LINE)


async def test_br_f07_offers_one_more_perunio_press_after_an_unconfirmed_try(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S5: a Perunio try that failed, maybe charged, adds the retry line and button, not a silent retry."""
    case = _OfferCase(listed=True, perunio_reason=FetchReason.MISSING_DOCS)
    ids: list[int] = []
    buttons, text = await _br_f07_after_flow_b_miss(db_pool, tmp_path, case, ids)

    assert [button.split(" ")[0] for button in buttons] == ["/reprocesar", "/perunio", "/cancelar"]
    assert text.endswith(PERUNIO_RETRY_LINE)


async def test_a_chosen_perunio_round_ending_unconfirmed_offers_one_more_press(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S5: flow B's chosen round that ends `missing_docs` spends the choice and offers the press again."""
    case = _OfferCase(chosen=True, perunio_reason=FetchReason.MISSING_DOCS)
    ids: list[int] = []
    buttons, text = await _br_f07_after_flow_b_miss(db_pool, tmp_path, case, ids)

    assert [button.split(" ")[0] for button in buttons] == ["/reprocesar", "/perunio", "/cancelar"]
    assert text.endswith(PERUNIO_RETRY_LINE)
    async with db_pool.connection() as conn:
        data = await load_flow_data(conn, ids[0])
    assert data[PERUNIO_CHOSEN] is False


async def test_a_round_where_perunio_never_ran_offers_no_press(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S5: with no Perunio attempt at all, BR-F07 carries no retry button."""
    case = _OfferCase(code=0)
    buttons, _ = await _br_f07_after_flow_b_miss(db_pool, tmp_path, case)

    assert [button.split(" ")[0] for button in buttons] == ["/reprocesar", "/cancelar"]


@pytest.mark.parametrize(
    "case",
    [
        _OfferCase(code=0),
        _OfferCase(code=None),
        _OfferCase(digital=False),
        _OfferCase(chosen=True),
        _OfferCase(listed=True),
        _OfferCase(registered=False),
    ],
    ids=["code-0", "never-asked", "scanned-pdf", "already-chosen", "flow-lists-perunio", "not-registered"],
)
async def test_br_f07_does_not_offer_perunio_when_the_choice_does_not_hold(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, case: _OfferCase
) -> None:
    """BR-F32, D261: no other case shows Perunio's line or button."""
    buttons, text = await _br_f07_after_flow_b_miss(db_pool, tmp_path, case)

    assert [button.split(" ")[0] for button in buttons] == ["/reprocesar", "/cancelar"]
    assert PERUNIO_OFFER_LINE not in text


async def test_mailbox_wait_never_hands_the_turn_to_an_unchosen_perunio(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D250, D261: D260's mailbox-then-Perunio turn applies only to a flow that lists Perunio."""
    invoice_id = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}")
    await _store_sent_pdf(db_pool, invoice_id, digital=True)
    await _sunat_says(db_pool, invoice_id, 0)
    mailbox = FakeFetcher(FetchReason.NOT_FOUND_YET)
    perunio = FakeFetcher(FetchReason.OK, kinds=("xml",))
    cfg = _config(("email_inbox",), required_docs=("pdf", "xml"))
    handler = make_fetch_handler(
        db_pool, cfg, _directory(), {FLOW: {"email_inbox": mailbox, "perunio": perunio}}, tmp_path
    )

    await _drain(db_pool, handler, invoice_id)

    assert mailbox.calls >= 1
    assert perunio.calls == 0


async def test_a_spent_choice_does_not_run_perunio_again_or_offer_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-F33: after the chosen round found nothing, a retry runs the chain as configured, without Perunio."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    await _store_sent_pdf(db_pool, invoice_id, digital=True)
    await _sunat_says(db_pool, invoice_id, 1)
    async with db_pool.connection() as conn, conn.transaction():
        await merge_flow_data(conn, invoice_id, {PERUNIO_CHOSEN: True})
    portal = FakeFetcher(FetchReason.NOT_FOUND)
    perunio = FakeFetcher(FetchReason.NOT_FOUND, kinds=("xml",))
    cfg = _config(("portal_registry",), required_docs=("pdf", "xml"))
    handler = make_fetch_handler(
        db_pool, cfg, _directory(), {FLOW: {"portal_registry": portal, "perunio": perunio}}, tmp_path
    )

    await _drain(db_pool, handler, invoice_id)
    async with db_pool.connection() as conn, conn.transaction():
        data = await load_flow_data(conn, invoice_id)
        await retry_documents(conn, invoice_id, "MANUAL_REQUIRED")
        job_id = await _latest_fetch_job_id(conn, invoice_id)
    await _drain(db_pool, handler, invoice_id, job_id)

    assert data[PERUNIO_CHOSEN] is False
    assert perunio.calls == 1
    assert portal.calls >= 1
    async with db_pool.connection() as conn:
        assert not await perunio_offerable(conn, invoice_id)


async def test_scanned_sent_pdf_does_not_complete_a_flow_that_needs_the_xml(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-5.1, D261: a PDF read by OCR is no flow B document, so an XML alone is still missing_docs."""
    invoice_id = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}")
    await _store_sent_pdf(db_pool, invoice_id, digital=False)
    fetcher = FakeFetcher(FetchReason.OK, kinds=("xml",))

    await _run(db_pool, fetcher, invoice_id, tmp_path, cfg=_config(required_docs=("pdf", "xml")))

    async with db_pool.connection() as conn:
        invoice = await _invoice(conn, invoice_id)
    assert invoice[0] != "DELIVERING"


async def test_superseded_nothing_to_fetch_job_changes_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D144: a superseded job on a nothing-to-fetch flow moves no invoice and enqueues nothing."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    async with db_pool.connection() as conn, conn.transaction():
        job_id = await enqueue(conn, invoice_id, FETCH_STEP)
        await enqueue(conn, invoice_id, FETCH_STEP)
    fetcher = FakeFetcher(FetchReason.OK)

    await _run(db_pool, fetcher, invoice_id, tmp_path, job_id=job_id, cfg=_config((), required_docs=()))

    async with db_pool.connection() as conn:
        invoice = await _invoice(conn, invoice_id)
        attempts = await _attempts(conn, invoice_id)
        fetch_jobs = await _fetch_jobs(conn, invoice_id)
        deliver_jobs = await _deliver_jobs(conn, invoice_id)
    assert invoice == ("FETCHING_DOCS", None, FLOW)
    assert fetcher.calls == 0
    assert attempts == []
    assert len(fetch_jobs) == 2  # the two queued jobs are untouched
    assert deliver_jobs == []


async def test_flow_registry_missing_a_listed_fetcher_skips_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """S7.1, S11.9, D100: a fetcher the flow lists but its registry lacks is skipped."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    fetcher = FakeFetcher(FetchReason.NOT_FOUND_YET)
    handler = make_fetch_handler(
        db_pool,
        _config(("email_inbox", "portal_registry")),
        _directory(),
        {FLOW: {"portal_registry": fetcher}},
        tmp_path,
    )

    await handler(_job(invoice_id))

    async with db_pool.connection() as conn:
        attempts = await _attempts(conn, invoice_id)
    assert fetcher.calls == 1
    assert attempts == [("portal_registry", PORTAL_KEY, False, "not_found_yet")]


async def test_inbox_second_not_found_yet_retries_in_1h(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """S7.1, S11.9, D100: the inbox's second wait uses its flow schedule's 1 h delay."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    fetcher = FakeFetcher(FetchReason.NOT_FOUND_YET)
    handler = make_fetch_handler(
        db_pool,
        _config(("email_inbox",)),
        _directory(),
        {FLOW: {"email_inbox": fetcher}},
        tmp_path,
        FetchOptions(schedules={EMAIL_INBOX_FETCHER: _inbox_schedule}),
    )
    await handler(_job(invoice_id))
    async with db_pool.connection() as conn:
        retry_job_id = await _latest_fetch_job_id(conn, invoice_id)

    await handler(_job(invoice_id, retry_job_id))

    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT max(run_after) - now() FROM jobs WHERE invoice_id = %s AND step = %s",
            (invoice_id, FETCH_STEP),
        )
        row = await cur.fetchone()
    assert fetcher.calls == 2
    assert row is not None
    assert MINUTES_55 <= row[0].total_seconds() / 60 <= MINUTES_65


async def test_first_wait_sends_each_fetchers_text_once(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """S7.1, S11.9, D100 (D189): each fetcher's first wait sends its own text, once."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    portal = FakeFetcher(FetchReason.NOT_FOUND_YET)
    inbox = FakeFetcher(FetchReason.NOT_FOUND_YET)
    directory = _directory()
    portal_cfg = directory.portals[PORTAL_KEY].model_copy(update={"retry_schedule": ["1h"]})
    directory = directory.model_copy(update={"portals": {PORTAL_KEY: portal_cfg}})
    handler = make_fetch_handler(
        db_pool,
        _config(("portal_registry", "email_inbox")),
        directory,
        {FLOW: {"portal_registry": portal, "email_inbox": inbox}},
        tmp_path,
        FetchOptions(
            schedules={EMAIL_INBOX_FETCHER: _inbox_schedule, PORTAL_FETCHER: _portal_schedule(directory)}
        ),
    )

    await handler(_job(invoice_id))
    async with db_pool.connection() as conn:
        second_job_id = await _latest_fetch_job_id(conn, invoice_id)
    # The portal's one retry is spent; its second wait has no delay and says nothing.
    await handler(_job(invoice_id, second_job_id))
    async with db_pool.connection() as conn:
        third_job_id = await _latest_fetch_job_id(conn, invoice_id)
    await handler(_job(invoice_id, third_job_id))

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
    texts = [text for text, _rule_id in outbox]
    rule_ids = [rule_id for _text, rule_id in outbox]
    assert texts.count(FETCH_WAITING.format(id=invoice_id)) == 1
    assert rule_ids.count(RULE_DOCS_NEEDED) == 1


async def _run_portal_then_inbox(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], invoice_id: int, tmp_path: Path
) -> tuple[Config, FakeFetcher, FakeFetcher]:
    """Run an unknown issuer's portal (no portal) and then its first inbox wait."""
    portal = FakeFetcher(FetchReason.NO_PORTAL)
    inbox = FakeFetcher(FetchReason.NOT_FOUND_YET)
    directory = _directory()
    cfg = _config(("portal_registry", "email_inbox"))
    handler = make_fetch_handler(
        db_pool,
        cfg,
        directory,
        {FLOW: {"portal_registry": portal, "email_inbox": inbox}},
        tmp_path,
        FetchOptions(
            schedules={EMAIL_INBOX_FETCHER: _inbox_schedule, PORTAL_FETCHER: _portal_schedule(directory)}
        ),
    )

    await handler(_job(invoice_id))
    async with db_pool.connection() as conn:
        second_job_id = await _latest_fetch_job_id(conn, invoice_id)
    await handler(_job(invoice_id, second_job_id))
    return cfg, portal, inbox


async def test_inbox_first_wait_offers_the_docs_needed_buttons(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D189, D190 (BR-F13): an unknown issuer's first inbox wait offers [🔗] [📎] and the no-portal bullet."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading=_reading_for(UNKNOWN_RUC))

    cfg, _portal, _inbox = await _run_portal_then_inbox(db_pool, invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
        buttons = await _outbox_buttons(conn, profile_id)
        cur = await conn.execute(
            "SELECT max(run_after), (now() AT TIME ZONE %s)::date FROM jobs"
            " WHERE invoice_id = %s AND step = %s",
            (cfg.owner.timezone, invoice_id, FETCH_STEP),
        )
        row = await cur.fetchone()
    assert row is not None
    next_at, today = row
    # The schedule's 5m first look, then the 1h, 6h and 24h waits after it.
    wait_start = next_at - timedelta(minutes=5)
    last_at = wait_start + timedelta(hours=31, minutes=5)
    last_desc = when_desc(last_at.astimezone(ZoneInfo(cfg.owner.timezone)), today)
    assert [rule_id for _text, rule_id in outbox] == [RULE_DOCS_NEEDED]
    text = outbox[0][0]
    assert FETCH_NO_PORTAL_LINE in text
    assert f"Mientras tanto, reviso tu Outlook hasta {last_desc} por si el comercio te lo envió" in text
    assert buttons == [
        [
            f"{invoice_id}:{TEACH_PORTAL_ACTION}",
            f"{invoice_id}:{SEND_PDF_ACTION}",
            f"{invoice_id}:{LATER_ACTION}",
        ]
    ]


async def test_a_receipt_with_a_provider_page_still_offers_the_teach_button(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-F13, D267: the [🔗] shows for an issuer with no portal entry, though the link is a provider page."""
    profile_id = f"fetch-{uuid4().hex}"
    reading = dataclasses.replace(_reading_for(UNKNOWN_RUC), document_url=BIZLINKS_URL)
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading=reading)

    await _run_portal_then_inbox(db_pool, invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        buttons = await _outbox_buttons(conn, profile_id)
    assert buttons == [
        [
            f"{invoice_id}:{TEACH_PORTAL_ACTION}",
            f"{invoice_id}:{SEND_PDF_ACTION}",
            f"{invoice_id}:{LATER_ACTION}",
        ]
    ]


async def test_a_qr_link_urlsplit_cannot_parse_does_not_fail_the_fetch(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D267: a QR link such as ``https://[abc`` is no provider page and the chain runs, never raises."""
    profile_id = f"fetch-{uuid4().hex}"
    reading = dataclasses.replace(_reading_for(UNKNOWN_RUC), document_url="https://[abc")
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading=reading)

    await _run_portal_then_inbox(db_pool, invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        buttons = await _outbox_buttons(conn, profile_id)
    assert buttons


async def test_a_second_fetch_round_sends_no_second_br_f13(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D215, BR-F13: an invoice already asked BR-F13 gets none at a later round's first inbox wait."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading=_reading_for(UNKNOWN_RUC))
    async with db_pool.connection() as conn, conn.transaction():
        await queue_message(
            conn,
            Addressee("whatsapp", profile_id),
            EARLIER_BR_F13,
            invoice_id=invoice_id,
            rule_id=RULE_DOCS_NEEDED,
        )

    await _run_portal_then_inbox(db_pool, invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
    assert [(text, rule_id) for text, rule_id in outbox if rule_id == RULE_DOCS_NEEDED] == [
        (EARLIER_BR_F13, RULE_DOCS_NEEDED)
    ]


async def test_a_round_after_reprocesar_sends_br_f13_again(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D232, BR-F13: a BR-F13 older than /reprocesar's reply is sent again at the next inbox wait."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading=_reading_for(UNKNOWN_RUC))
    to = Addressee("whatsapp", profile_id)
    async with db_pool.connection() as conn, conn.transaction():
        await queue_message(conn, to, EARLIER_BR_F13, invoice_id=invoice_id, rule_id=RULE_DOCS_NEEDED)
        await queue_message(conn, to, "Vuelvo a intentar", invoice_id=invoice_id, rule_id=RULE_REPROCESS)

    await _run_portal_then_inbox(db_pool, invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
    docs_needed = [text for text, rule_id in outbox if rule_id == RULE_DOCS_NEEDED]
    assert len(docs_needed) == 2
    assert docs_needed[0] == EARLIER_BR_F13
    assert docs_needed[1] != EARLIER_BR_F13


async def test_a_round_after_reprocesar_drops_the_portal_button_once_the_portal_was_asked(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D232, BR-F13: the resent BR-F13 has no [🔗] when BR-F02 was already asked, since its press is stale."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading=_reading_for(UNKNOWN_RUC))
    to = Addressee("whatsapp", profile_id)
    async with db_pool.connection() as conn, conn.transaction():
        await queue_message(conn, to, EARLIER_BR_F13, invoice_id=invoice_id, rule_id=RULE_DOCS_NEEDED)
        await queue_message(conn, to, "¿Portal?", invoice_id=invoice_id, rule_id="BR-F02")
        await queue_message(conn, to, "Vuelvo a intentar", invoice_id=invoice_id, rule_id=RULE_REPROCESS)

    await _run_portal_then_inbox(db_pool, invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
        buttons = await _outbox_buttons(conn, profile_id)
    resent = [
        row for row, (_text, rule_id) in zip(buttons, outbox, strict=True) if rule_id == RULE_DOCS_NEEDED
    ][-1]
    assert resent == [f"{invoice_id}:{SEND_PDF_ACTION}", f"{invoice_id}:{LATER_ACTION}"]


async def test_inbox_first_wait_names_the_last_look_after_the_whole_schedule(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D190, BR-F13: the first inbox wait names its last look, 31 h 5 m after the wait started."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading=_reading_for(UNKNOWN_RUC))

    cfg, _portal, _inbox = await _run_portal_then_inbox(db_pool, invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
        cur = await conn.execute(
            "SELECT max(run_after), (now() AT TIME ZONE %s)::date FROM jobs"
            " WHERE invoice_id = %s AND step = %s",
            (cfg.owner.timezone, invoice_id, FETCH_STEP),
        )
        row = await cur.fetchone()
    assert row is not None
    next_at, today = row
    # The schedule's 5m first look, then the 1h, 6h and 24h waits after it.
    wait_start = next_at - timedelta(minutes=5)
    last_at = wait_start + timedelta(hours=31, minutes=5)
    last_desc = when_desc(last_at.astimezone(ZoneInfo(cfg.owner.timezone)), today)
    assert (
        f"Mientras tanto, reviso tu Outlook hasta {last_desc} por si el comercio te lo envió" in outbox[0][0]
    )


async def test_inbox_first_wait_hides_the_portal_button_with_a_taught_link(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D189, D190 (BR-F13): an issuer with a taught link gets [📎] only."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading=_reading_for(UNKNOWN_RUC))
    await _teach_link(db_pool, UNKNOWN_RUC, profile_id, "proposed", url="https://portal.example.pe/consulta")

    await _run_portal_then_inbox(db_pool, invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        buttons = await _outbox_buttons(conn, profile_id)
    assert buttons == [[f"{invoice_id}:{SEND_PDF_ACTION}", f"{invoice_id}:{LATER_ACTION}"]]


async def test_inbox_second_wait_sends_no_new_message(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D189 (BR-F13): only the inbox's first wait queues the docs-needed message."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading=_reading_for(UNKNOWN_RUC))
    inbox = FakeFetcher(FetchReason.NOT_FOUND_YET)
    handler = make_fetch_handler(
        db_pool,
        _config(("email_inbox",)),
        _directory(),
        {FLOW: {"email_inbox": inbox}},
        tmp_path,
        FetchOptions(schedules={EMAIL_INBOX_FETCHER: _inbox_schedule}),
    )

    await handler(_job(invoice_id))
    async with db_pool.connection() as conn:
        retry_job_id = await _latest_fetch_job_id(conn, invoice_id)
    await handler(_job(invoice_id, retry_job_id))

    async with db_pool.connection() as conn:
        rule_ids = [rule_id for _text, rule_id in await _outbox(conn, profile_id)]
    assert inbox.calls == 2
    assert rule_ids == [RULE_DOCS_NEEDED]


async def test_portal_first_wait_says_waiting_without_buttons(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D100 (D189): a portal fetcher's first wait keeps FETCH_WAITING and carries no buttons."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)

    await _run(db_pool, FakeFetcher(FetchReason.NOT_FOUND_YET), invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
        buttons = await _outbox_buttons(conn, profile_id)
    assert outbox == [(FETCH_WAITING.format(id=invoice_id), None)]
    assert buttons == [[]]


async def test_inbox_auth_required_alerts_admins_once_and_retries(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """S7.1, S11.9, D100: an inbox auth_required alerts each admin once and schedules the next try."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    fetcher = FakeFetcher(
        FetchReason.AUTH_REQUIRED, sign_ins=(InboxAccount(provider="graph", account="bot"),)
    )
    cfg = _config(("email_inbox",))
    handler = make_fetch_handler(db_pool, cfg, _directory(), {FLOW: {"email_inbox": fetcher}}, tmp_path)

    await handler(_job(invoice_id))
    async with db_pool.connection() as conn:
        retry_job_id = await _latest_fetch_job_id(conn, invoice_id)
    await handler(_job(invoice_id, retry_job_id))

    async with db_pool.connection() as conn:
        alerts = {
            admin_id: [text for text, rule_id in await _outbox(conn, admin_id) if rule_id == "BR-D01_admin"]
            for admin_id, profile in cfg.profiles.items()
            if profile.admin
        }
        cur = await conn.execute(
            "SELECT max(run_after) - now() FROM jobs WHERE invoice_id = %s AND step = %s",
            (invoice_id, FETCH_STEP),
        )
        row = await cur.fetchone()
    assert {admin_id: len(texts) for admin_id, texts in alerts.items()} == {"yo": 1}
    assert "--account bot" in alerts["yo"][0]
    assert row is not None
    assert row[0].total_seconds() > 0


async def test_gmail_inbox_auth_required_alerts_with_google_slug(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-D01: a Gmail inbox auth_required names auth_google and the account in the admin text."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    fetcher = FakeFetcher(
        FetchReason.AUTH_REQUIRED, sign_ins=(InboxAccount(provider="gmail", account="invoices_a"),)
    )
    cfg = _config(("email_inbox",))
    handler = make_fetch_handler(db_pool, cfg, _directory(), {FLOW: {"email_inbox": fetcher}}, tmp_path)

    await handler(_job(invoice_id))
    async with db_pool.connection() as conn:
        retry_job_id = await _latest_fetch_job_id(conn, invoice_id)
    await handler(_job(invoice_id, retry_job_id))

    async with db_pool.connection() as conn:
        alerts = {
            admin_id: [
                text
                for text, rule_id in await _outbox(conn, admin_id)
                if rule_id == "BR-D01_admin" and "auth_google" in text
            ]
            for admin_id, profile in cfg.profiles.items()
            if profile.admin
        }
    assert {admin_id: len(texts) for admin_id, texts in alerts.items()} == {"yo": 1}
    assert "invoices_a" in alerts["yo"][0]


async def _sign_in_alerts(conn: AsyncConnection[Any], admin_id: str, account: str) -> int:
    """Count the admin's BR-D01 alerts that name ``account``."""
    outbox = await _outbox(conn, admin_id)
    return sum(rule_id == "BR-D01_admin" and f"--account {account}" in text for text, rule_id in outbox)


def _two_mailbox_config() -> Config:
    """Return the mailbox-only config whose flow names a second mailbox (D278)."""
    cfg = _config(("email_inbox",))
    flow = cfg.flows[FLOW]
    assert flow.email_inbox is not None
    second = InboxAccount(provider="gmail", account="invoices_a")
    inbox = flow.email_inbox.model_copy(update={"also": (second,)})
    return cfg.model_copy(
        update={"flows": {**cfg.flows, FLOW: flow.model_copy(update={"email_inbox": inbox})}}
    )


async def test_an_account_signed_out_later_still_alerts(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-D01, D278: an account that needs a sign-in only at the second attempt is still named."""
    invoice_id = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}")
    first, later = (InboxAccount(provider="graph", account=f"box_{uuid4().hex}") for _ in range(2))
    fetcher = FakeFetcher(FetchReason.AUTH_REQUIRED, sign_ins=(first,))
    registry: dict[str, dict[str, Fetcher]] = {FLOW: {"email_inbox": fetcher}}
    handler = make_fetch_handler(db_pool, _two_mailbox_config(), _directory(), registry, tmp_path)

    await handler(_job(invoice_id))
    fetcher.sign_ins = (first, later)
    async with db_pool.connection() as conn:
        retry_job_id = await _latest_fetch_job_id(conn, invoice_id)
    await handler(_job(invoice_id, retry_job_id))

    async with db_pool.connection() as conn:
        assert [await _sign_in_alerts(conn, "yo", box.account) for box in (first, later)] == [1, 1]


async def test_both_mailboxes_signed_out_alert_for_each_account(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-D01, D278: with no mailbox left, every account to sign in is named, once over two attempts."""
    invoice_id = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}")
    accounts = [f"box_{uuid4().hex}" for _ in range(2)]
    sign_ins = tuple(InboxAccount(provider="graph", account=account) for account in accounts)
    fetcher = FakeFetcher(FetchReason.AUTH_REQUIRED, sign_ins=sign_ins)
    registry: dict[str, dict[str, Fetcher]] = {FLOW: {"email_inbox": fetcher}}
    handler = make_fetch_handler(db_pool, _two_mailbox_config(), _directory(), registry, tmp_path)

    await handler(_job(invoice_id))
    async with db_pool.connection() as conn:
        retry_job_id = await _latest_fetch_job_id(conn, invoice_id)
    await handler(_job(invoice_id, retry_job_id))

    assert fetcher.calls == 2
    async with db_pool.connection() as conn:
        assert [await _sign_in_alerts(conn, "yo", account) for account in accounts] == [1, 1]


@pytest.mark.parametrize("reason", [FetchReason.NOT_FOUND_YET, FetchReason.OK, FetchReason.XML_MISMATCH])
async def test_one_mailbox_signed_out_alerts_once_a_day_whatever_the_other_answers(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, reason: FetchReason
) -> None:
    """BR-D01, D278: the account alerts once over two invoices while the flow's other mailbox answers."""
    account = f"box_{uuid4().hex}"
    fetcher = FakeFetcher(reason, sign_ins=(InboxAccount(provider="graph", account=account),))
    registry: dict[str, dict[str, Fetcher]] = {FLOW: {"email_inbox": fetcher}}
    handler = make_fetch_handler(db_pool, _two_mailbox_config(), _directory(), registry, tmp_path)

    for _ in range(2):
        await handler(_job(await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}")))

    async with db_pool.connection() as conn:
        assert await _sign_in_alerts(conn, "yo", account) == 1
    assert fetcher.calls == 2


async def test_missing_docs_still_alerts_about_the_signed_out_mailbox(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-5.1, D278: an ok fetch that lacks a required file keeps the account that needs a sign-in."""
    account = f"box_{uuid4().hex}"
    sign_ins = (InboxAccount(provider="graph", account=account),)
    fetcher = FakeFetcher(FetchReason.OK, kinds=("xml",), sign_ins=sign_ins)
    registry: dict[str, dict[str, Fetcher]] = {FLOW: {"email_inbox": fetcher}}
    handler = make_fetch_handler(db_pool, _two_mailbox_config(), _directory(), registry, tmp_path)

    await handler(_job(await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}")))

    async with db_pool.connection() as conn:
        assert await _sign_in_alerts(conn, "yo", account) == 1


async def test_reading_document_url_reaches_the_fetcher(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """S7.1, S11.9, D100: the reading's document_url reaches the fetcher's FetchInvoice."""
    profile_id = f"fetch-{uuid4().hex}"
    reading = Reading(fields=_reading().fields, document_url="https://example.test/comprobante")
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading=reading)
    fetcher = FakeFetcher(FetchReason.OK)

    await _run(db_pool, fetcher, invoice_id, tmp_path)

    assert fetcher.invoices[0].document_url == "https://example.test/comprobante"


async def test_pdf_only_flow_tells_the_fetcher_no_xml_is_required(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-5.1, D242: a flow requiring only the PDF gives the fetcher xml_required False."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    fetcher = FakeFetcher(FetchReason.OK, kinds=("pdf",))

    await _run(db_pool, fetcher, invoice_id, tmp_path, cfg=_config(required_docs=("pdf",)))

    assert fetcher.invoices[0].xml_required is False


async def test_pdf_only_flow_neither_stores_nor_reports_a_fetched_xml(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D242: a flow not requiring the XML keeps only the PDF of a fetch that brought both."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    fetcher = FakeFetcher(FetchReason.OK)

    await _run(db_pool, fetcher, invoice_id, tmp_path, cfg=_config(required_docs=("pdf",)))

    async with db_pool.connection() as conn:
        files = await _files(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert [row[0] for row in files] == ["pdf"]
    assert not await asyncio.to_thread(lambda: list(tmp_path.rglob("*.xml")))
    assert not any("XML" in text for _, text in outbox if text is not None)


async def test_flow_requiring_pdf_and_xml_tells_the_fetcher_xml_is_required(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-5.1: a flow requiring the XML and the PDF gives the fetcher xml_required True."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    fetcher = FakeFetcher(FetchReason.OK)

    await _run(db_pool, fetcher, invoice_id, tmp_path, cfg=_config(required_docs=("xml", "pdf")))

    assert fetcher.invoices[0].xml_required is True


async def test_resolved_flow_adding_xml_tells_the_fetcher_xml_is_required(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-5.1, D242: a flow resolver that adds the XML to a PDF-only config gives xml_required True."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    fetcher = FakeFetcher(FetchReason.OK)
    directory = _directory()

    async def add_xml(_conn: Any, _name: str, flow: Any) -> Any:
        return flow.model_copy(update={"required_docs": ["xml", "pdf"]})

    handler = make_fetch_handler(
        db_pool,
        _config(required_docs=("pdf",)),
        directory,
        {FLOW: {"portal_registry": fetcher}},
        tmp_path,
        FetchOptions(schedules={PORTAL_FETCHER: _portal_schedule(directory)}, flow_resolver=add_xml),
    )

    await handler(_job(invoice_id))

    assert fetcher.invoices[0].xml_required is True


async def test_teach_first_no_portal_exhaustion_queues_f07_then_f02(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D191, BR-F02: an unknown issuer's first exhausted invoice gets BR-F07, then BR-F02 and its buttons."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    await _seed_attempts(db_pool, invoice_id, "no_portal", 1)

    await _run(db_pool, FakeFetcher(FetchReason.NO_PORTAL), invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
        buttons = await _outbox_button_dicts(conn, profile_id)
    assert [rule_id for _text, rule_id in outbox] == ["BR-F07", "BR-F02"]
    ask_text, _rule_id = outbox[1]
    assert ask_text == MESSAGES["BR-F02"].format(razon_social="este emisor", ruc_emisor=STORE_RUC)
    assert buttons[1] == [
        {"id": f"u{invoice_id}:fix", "title": BUTTON_WRITE_PORTAL},
        {"id": f"u{invoice_id}:dk", "title": BUTTON_DONT_KNOW},
    ]


async def test_no_url_exhaustion_of_a_known_issuer_asks_nothing_about_the_portal(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D267: a remembered issuer's credit note ends NO_URL, so no BR-F02 and no PORTAL_MISSING gap."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    await _seed_attempts(db_pool, invoice_id, "no_url", 1)

    await _run(db_pool, FakeFetcher(FetchReason.NO_URL), invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
        gap = await get_gap(conn, fingerprint("PORTAL_MISSING", STORE_RUC))
    assert "BR-F02" not in [rule_id for _text, rule_id in outbox]
    assert gap is None


async def test_a_credit_note_on_a_provider_page_goes_to_the_mailbox_then_perunio_after_the_real_portal(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D267, D260: the real portal fetcher has no form label for a credit note, so the chain goes on.

    The portal ends ``no_url``, the mailbox gets its one look, then Perunio tries before the wait.
    """
    fields = {**_reading_for(UNKNOWN_RUC).fields, "tipo": _field("07")}
    reading = Reading(fields=fields, document_url=BIZLINKS_URL)
    invoice_id = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}", reading=reading)
    await _sunat_says(db_pool, invoice_id, 1)
    cfg = _config(("portal_registry", "email_inbox", "perunio"), required_docs=("pdf",))
    directory = StoreDirectory(stores={}, portals={})
    portal = PortalFetcher(
        directory,
        cfg.limits.media.max_bytes,
        5.0,
        learned=NoLearnedPortals(),
        helper_command=(sys.executable, "-c", "raise SystemExit(9)"),
    )
    mailbox = FakeFetcher(FetchReason.NOT_FOUND_YET)
    perunio = FakeFetcher(FetchReason.OK, kinds=("pdf",))
    registry: dict[str, Fetcher] = {"portal_registry": portal, "email_inbox": mailbox, "perunio": perunio}
    handler = make_fetch_handler(
        db_pool,
        cfg,
        directory,
        {FLOW: registry},
        tmp_path,
        FetchOptions(schedules={EMAIL_INBOX_FETCHER: _inbox_schedule}),
    )

    await _drain(db_pool, handler, invoice_id)

    async with db_pool.connection() as conn:
        attempts = await _attempts(conn, invoice_id)
    assert [(attempt[0], attempt[3]) for attempt in attempts] == [
        ("portal_registry", "no_url"),
        ("email_inbox", "not_found_yet"),
        ("perunio", "ok"),
    ]


async def test_teach_second_no_portal_exhaustion_of_the_issuer_queues_f07_only(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-F02: a second exhausted invoice of the same issuer gets BR-F07 only."""
    first_profile = f"fetch-{uuid4().hex}"
    second_profile = f"fetch-{uuid4().hex}"
    first_id = await _fetching_invoice(db_pool, first_profile)
    second_id = await _fetching_invoice(db_pool, second_profile)
    for invoice_id in (first_id, second_id):
        await _seed_attempts(db_pool, invoice_id, "no_portal", 1)

    await _run(db_pool, FakeFetcher(FetchReason.NO_PORTAL), first_id, tmp_path)
    await _run(db_pool, FakeFetcher(FetchReason.NO_PORTAL), second_id, tmp_path)

    async with db_pool.connection() as conn:
        first_outbox = await _outbox(conn, first_profile)
        second_outbox = await _outbox(conn, second_profile)
    assert [rule_id for _text, rule_id in first_outbox] == ["BR-F07", "BR-F02"]
    assert [rule_id for _text, rule_id in second_outbox] == ["BR-F07"]


async def test_teach_via_chat_off_queues_f07_only(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-F02: with gaps.teach_via_chat false the exhausted invoice gets BR-F07 only."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    await _seed_attempts(db_pool, invoice_id, "no_portal", 1)
    cfg = _config()
    off = cfg.model_copy(update={"gaps": cfg.gaps.model_copy(update={"teach_via_chat": False})})

    await _run(db_pool, FakeFetcher(FetchReason.NO_PORTAL), invoice_id, tmp_path, cfg=off)

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
    assert [rule_id for _text, rule_id in outbox] == ["BR-F07"]


async def test_teach_existing_taught_link_queues_f07_only(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-F02: an issuer whose taught link is already stored gets BR-F07 only."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    await _seed_attempts(db_pool, invoice_id, "no_portal", 1)
    await _teach_link(db_pool, STORE_RUC, profile_id, "proposed", url="https://portal.example.pe/consulta")

    await _run(db_pool, FakeFetcher(FetchReason.NO_PORTAL), invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
    assert [rule_id for _text, rule_id in outbox] == ["BR-F07"]


async def test_captcha_portal_exhaustion_carries_the_open_portal_link(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D208, BR-F07: a portal with an image captcha ends MANUAL_REQUIRED with the portal's link."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    directory = _directory()
    portal = directory.portals[PORTAL_KEY].model_copy(update={"captcha": "image", "url": PORTAL_URL})
    directory = directory.model_copy(update={"portals": {PORTAL_KEY: portal}})
    handler = make_fetch_handler(
        db_pool,
        _config(),
        directory,
        {FLOW: {"portal_registry": FakeFetcher(FetchReason.CAPTCHA_UNSOLVABLE)}},
        tmp_path,
        FetchOptions(schedules={PORTAL_FETCHER: _portal_schedule(directory)}),
    )

    await handler(_job(invoice_id))
    async with db_pool.connection() as conn:
        next_job_id = await _latest_fetch_job_id(conn, invoice_id)
    await handler(_job(invoice_id, next_job_id))

    async with db_pool.connection() as conn:
        invoice = await _invoice(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
        links = await _outbox_links(conn, profile_id)
    assert invoice == ("MANUAL_REQUIRED", "BR-F07", FLOW)
    assert [rule_id for _text, rule_id in outbox] == ["BR-F07"]
    assert links == [[{"title": LINK_OPEN_PORTAL, "url": PORTAL_URL}]]
    assert MESSAGES["BR-F04"].format(portal="de Tienda Sintética") in outbox[0][0]
    assert urlsplit(PORTAL_URL).hostname not in outbox[0][0]


async def test_inbox_wait_with_an_approved_taught_link_carries_the_link(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D208, BR-F13: an issuer with no portal and an approved taught link gets the link, not [🔗]."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading=_reading_for(UNKNOWN_RUC))
    await _teach_link(db_pool, UNKNOWN_RUC, profile_id, "approved")

    await _run_portal_then_inbox(db_pool, invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
        links = await _outbox_links(conn, profile_id)
        buttons = await _outbox_buttons(conn, profile_id)
    assert [rule_id for _text, rule_id in outbox] == [RULE_DOCS_NEEDED]
    assert FETCH_TAUGHT_PORTAL_LINE in outbox[0][0]
    assert links == [[{"title": LINK_OPEN_PORTAL, "url": TAUGHT_URL}]]
    assert buttons == [[f"{invoice_id}:{SEND_PDF_ACTION}", f"{invoice_id}:{LATER_ACTION}"]]


async def test_no_portal_exhaustion_without_a_taught_link_carries_no_link(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D208, BR-F07: an issuer with no portal and no taught link gets the no-portal bullet and no link."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading=_reading_for(UNKNOWN_RUC))
    await _seed_attempts(db_pool, invoice_id, "no_portal", 1)

    await _run(db_pool, FakeFetcher(FetchReason.NO_PORTAL), invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
        links = await _outbox_links(conn, profile_id)
    assert outbox[0][1] == "BR-F07"
    assert FETCH_NO_PORTAL_LINE in outbox[0][0]
    assert links[0] == []


async def test_no_portal_exhaustion_with_an_approved_taught_link_carries_the_link(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D208, BR-F07: an issuer with no portal and an approved taught link gets the taught bullet and link."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading=_reading_for(UNKNOWN_RUC))
    await _seed_attempts(db_pool, invoice_id, "no_portal", 1)
    await _teach_link(db_pool, UNKNOWN_RUC, profile_id, "approved")

    await _run(db_pool, FakeFetcher(FetchReason.NO_PORTAL), invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
        links = await _outbox_links(conn, profile_id)
    assert outbox[0][1] == "BR-F07"
    assert FETCH_TAUGHT_PORTAL_LINE in outbox[0][0]
    assert links[0] == [{"title": LINK_OPEN_PORTAL, "url": TAUGHT_URL}]


async def test_a_person_only_taught_link_says_so_and_raises_no_gap(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-F07, BR-F04, D270: an approved link whose probe ended in reCAPTCHA is person-only: no gap."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading=_reading_for(UNKNOWN_RUC))
    await _seed_attempts(db_pool, invoice_id, "no_portal", 1)
    await _teach_link(db_pool, UNKNOWN_RUC, profile_id, "approved")
    await _probe_ended(db_pool, UNKNOWN_RUC, _RECAPTCHA)

    await _run(db_pool, FakeFetcher(FetchReason.NO_PORTAL), invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
        links = await _outbox_links(conn, profile_id)
        gaps = await _gaps(conn)
    assert [rule_id for _text, rule_id in outbox] == ["BR-F07"]
    text = outbox[0][0]
    assert "• Portal del comercio: solo lo puede usar una persona" in text
    assert FETCH_TAUGHT_PORTAL_LINE not in text
    assert GAP_LINE_PORTAL not in text
    assert PERSON_ONLY_REQUEST not in text
    assert links[0] == [{"title": LINK_OPEN_PORTAL, "url": TAUGHT_URL}]
    assert gaps == []


@pytest.mark.parametrize(
    ("report", "link_version"),
    [
        (None, 1),  # the probe has not ended
        (ProbeReport(outcome=ProbeOutcome.LOGIN_ONLY), 1),
        (ProbeReport(outcome=ProbeOutcome.GUARD_BLOCKED, guard_reason=GuardReason.UNRESOLVABLE), 1),
        (_RECAPTCHA, 2),  # the probe is of another link version
    ],
)
async def test_a_taught_link_that_is_not_person_only_keeps_the_todavia_bullet_and_the_gap(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    report: ProbeReport | None,
    link_version: int,
) -> None:
    """BR-F07, D208, D270: "not yet" probes (queued, login, DNS, a stale version) change nothing."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading=_reading_for(UNKNOWN_RUC))
    await _seed_attempts(db_pool, invoice_id, "no_portal", 1)
    await _teach_link(db_pool, UNKNOWN_RUC, profile_id, "approved")
    await _probe_ended(db_pool, UNKNOWN_RUC, report, link_version)

    await _run(db_pool, FakeFetcher(FetchReason.NO_PORTAL), invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
        gaps = await _gaps(conn)
    assert FETCH_TAUGHT_PORTAL_LINE in outbox[0][0]
    assert GAP_LINE_PORTAL in outbox[0][0]
    assert gaps == [(f"portal_missing:{UNKNOWN_RUC}", "PORTAL_MISSING")]


async def test_a_person_only_taught_link_asks_for_the_pdf_in_br_f13(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-F13, D270: with the link button a person-only bullet also asks to open it and send the PDF."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading=_reading_for(UNKNOWN_RUC))
    await _teach_link(db_pool, UNKNOWN_RUC, profile_id, "approved")
    await _probe_ended(db_pool, UNKNOWN_RUC, _RECAPTCHA)

    await _run_portal_then_inbox(db_pool, invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
        links = await _outbox_links(conn, profile_id)
    assert [rule_id for _text, rule_id in outbox] == [RULE_DOCS_NEEDED]
    assert f"• Portal del comercio: solo lo puede usar una persona. {PERSON_ONLY_REQUEST}" in outbox[0][0]
    assert links == [[{"title": LINK_OPEN_PORTAL, "url": TAUGHT_URL}]]


async def test_a_person_only_store_closes_its_old_gap_and_raises_none_again(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-F07, D257, D270: a store person-only before deploy gets its open gap and issue closed, once."""
    profile_id = f"fetch-{uuid4().hex}"
    fingerprint_ = f"portal_missing:{UNKNOWN_RUC}"
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading=_reading_for(UNKNOWN_RUC))
    await _seed_attempts(db_pool, invoice_id, "no_portal", 1)
    await _teach_link(db_pool, UNKNOWN_RUC, profile_id, "approved")
    await _probe_ended(db_pool, UNKNOWN_RUC, _RECAPTCHA)
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO gaps (fingerprint, kind, subject, state, raised_at, issue_url) "
            "VALUES (%s, 'PORTAL_MISSING', %s, 'reported', now(), %s)",
            (fingerprint_, f"RUC {UNKNOWN_RUC}", GAP_ISSUE_URL),
        )

    await _run(db_pool, FakeFetcher(FetchReason.NO_PORTAL), invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        row = await (
            await conn.execute("SELECT state FROM gaps WHERE fingerprint = %s", (fingerprint_,))
        ).fetchone()
        closes = await _close_rows(conn)
    assert row == ("closed",)
    assert closes == [GAP_ISSUE_URL]


async def test_a_report_that_does_not_read_is_not_person_only_and_warns(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], caplog: pytest.LogCaptureFixture
) -> None:
    """D270: a stored report that fails validation is "not yet", and the log says so without the report."""
    await _teach_link(db_pool, UNKNOWN_RUC, "yo", "approved")
    async with db_pool.connection() as conn, conn.transaction():
        await portal_probes.start(conn, int(UNKNOWN_RUC), 1, None)
        await portal_probes.finish(conn, int(UNKNOWN_RUC), 1, "captcha", {"outcome": "bogus"})
        link = await taught_links.get(conn, int(UNKNOWN_RUC))
        with caplog.at_level("WARNING"):
            assert await person_only_reason(conn, link) is None
    assert "does not read" in caplog.text
    assert "bogus" not in caplog.text


async def test_no_portal_exhaustion_with_a_proposed_taught_link_carries_no_link(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D208, BR-F07: a taught link the owner has not approved gives no link and still says "no lo conozco"."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading=_reading_for(UNKNOWN_RUC))
    await _seed_attempts(db_pool, invoice_id, "no_portal", 1)
    await _teach_link(db_pool, UNKNOWN_RUC, profile_id, "proposed")

    await _run(db_pool, FakeFetcher(FetchReason.NO_PORTAL), invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
        links = await _outbox_links(conn, profile_id)
    assert outbox[0][1] == "BR-F07"
    assert "no lo conozco" in outbox[0][0]
    assert links[0] == []


@pytest_asyncio.fixture(loop_scope="session")
async def _clean_fetch_attempts(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> AsyncIterator[None]:
    """Start and end a BR-F03 test with no fetch attempts, so its portal streak is its own."""

    async def clear() -> None:
        async with db_pool.connection() as conn:
            await conn.execute("DELETE FROM fetch_attempts")

    await clear()
    yield
    await clear()


@pytest.mark.parametrize("reason", [FetchReason.TECHNICAL, FetchReason.TIMEOUT], ids=["technical", "timeout"])
@pytest.mark.usefixtures("_clean_fetch_attempts")
async def test_first_technical_failure_schedules_one_retry_without_a_message(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, reason: FetchReason
) -> None:
    """D167: a first technical or timeout failure records one attempt and retries in about 1 h, silently."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)

    await _run(db_pool, FakeFetcher(reason), invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        invoice = await _invoice(conn, invoice_id)
        attempts = await _attempts(conn, invoice_id)
        jobs = await _fetch_jobs(conn, invoice_id)
        delay = await _latest_delay(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert invoice == ("FETCHING_DOCS", None, FLOW)
    assert attempts == [("portal_registry", PORTAL_KEY, False, reason.value)]
    assert len(jobs) == 1
    assert MINUTES_55 <= delay.total_seconds() / 60 <= MINUTES_65
    assert outbox == []


@pytest.mark.usefixtures("_clean_fetch_attempts")
async def test_second_technical_moves_the_chain_on_at_once(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D167: a second technical failure spends the retry, and the next fetcher runs at once."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    first = FakeFetcher(FetchReason.TECHNICAL)
    second = FakeFetcher(FetchReason.OK)
    handler = make_fetch_handler(
        db_pool,
        _config(("portal_registry", "manual")),
        _directory(),
        {FLOW: {"portal_registry": first, "manual": second}},
        tmp_path,
    )

    await handler(_job(invoice_id))
    async with db_pool.connection() as conn:
        retry_job_id = await _latest_fetch_job_id(conn, invoice_id)
    await handler(_job(invoice_id, retry_job_id))
    async with db_pool.connection() as conn:
        next_job_id = await _latest_fetch_job_id(conn, invoice_id)
        jobs = await _fetch_jobs(conn, invoice_id)
    assert abs((jobs[-1] - datetime.now(UTC)).total_seconds()) < 10

    await handler(_job(invoice_id, next_job_id))

    assert (first.calls, second.calls) == (2, 1)


@pytest.mark.usefixtures("_clean_fetch_attempts")
async def test_second_technical_with_one_fetcher_ends_manual_required(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D167: a second technical failure with no next fetcher ends in MANUAL_REQUIRED with BR-F07."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    fetcher = FakeFetcher(FetchReason.TECHNICAL)

    await _run(db_pool, fetcher, invoice_id, tmp_path)
    async with db_pool.connection() as conn:
        retry_job_id = await _latest_fetch_job_id(conn, invoice_id)
    await _run(db_pool, fetcher, invoice_id, tmp_path, retry_job_id)
    async with db_pool.connection() as conn:
        next_job_id = await _latest_fetch_job_id(conn, invoice_id)
    await _run(db_pool, fetcher, invoice_id, tmp_path, next_job_id)

    async with db_pool.connection() as conn:
        invoice = await _invoice(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert invoice == ("MANUAL_REQUIRED", "BR-F07", FLOW)
    assert [rule_id for _text, rule_id in outbox] == ["BR-F07"]
    assert fetcher.calls == 2


async def _technical_failures(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    profile_id: str,
    count: int,
) -> list[int]:
    """Create ``count`` invoices of ``profile_id`` and run one technical fetch for each."""
    invoice_ids = []
    for _ in range(count):
        invoice_id = await _fetching_invoice(db_pool, profile_id)
        await _run(db_pool, FakeFetcher(FetchReason.TECHNICAL), invoice_id, tmp_path)
        invoice_ids.append(invoice_id)
    return invoice_ids


@pytest.mark.usefixtures("_clean_fetch_attempts")
async def test_broken_three_technical_failures_raise_one_portal_broken_gap(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
) -> None:
    """BR-F03: three technical failures in a row on one portal raise one PORTAL_BROKEN gap."""
    profile_id = f"fetch-{uuid4().hex}"

    invoice_ids = await _technical_failures(db_pool, tmp_path, profile_id, 3)

    async with db_pool.connection() as conn:
        gaps = await _gaps(conn)
        links = await _gap_links(conn, invoice_ids[-1])
    assert gaps == [(f"portal_broken:{PORTAL_KEY}", "PORTAL_BROKEN")]
    assert links == [f"portal_broken:{PORTAL_KEY}"]


@pytest.mark.usefixtures("_clean_fetch_attempts")
async def test_broken_sequence_with_a_not_found_raises_no_gap(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
) -> None:
    """BR-F03: technical, not_found, technical, technical with broken_after 3 raises no gap."""
    profile_id = f"fetch-{uuid4().hex}"
    reasons = (
        FetchReason.TECHNICAL,
        FetchReason.NOT_FOUND,
        FetchReason.TECHNICAL,
        FetchReason.TECHNICAL,
    )

    for reason in reasons:
        invoice_id = await _fetching_invoice(db_pool, profile_id)
        await _run(db_pool, FakeFetcher(reason), invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        gaps = await _gaps(conn)
    assert gaps == []


@pytest.mark.usefixtures("_clean_fetch_attempts")
async def test_broken_learned_portal_gets_the_br_f03_line(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
) -> None:
    """BR-F03, D219: a learned portal with an open broken gap is named broken, like a directory one.

    The gap records the learned entry's digest, so a changed entry can fix it (D157).
    """
    entry = Portal(key=f"learned-{UNKNOWN_RUC}", adapter="generic_form", status="active")
    async with db_pool.connection() as conn:
        await learned_portals.save(conn, int(UNKNOWN_RUC), 1, entry, learned_portals.WORKED)
    profile_id = f"fetch-{uuid4().hex}"
    reading = Reading(
        fields={**_reading().fields, "ruc_emisor": _field(UNKNOWN_RUC)},
        document_url=None,
    )
    fetcher = FakeFetcher(FetchReason.TECHNICAL, portal_key=f"learned-{UNKNOWN_RUC}")
    for _ in range(3):
        invoice_id = await _fetching_invoice(db_pool, profile_id, reading=reading)
        await _run(db_pool, fetcher, invoice_id, tmp_path)
    async with db_pool.connection() as conn:
        retry_job_id = await _latest_fetch_job_id(conn, invoice_id)
    await _run(db_pool, fetcher, invoice_id, tmp_path, retry_job_id)

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
        gap = await get_gap(conn, fingerprint("PORTAL_BROKEN", entry.key))
    assert [rule_id for _text, rule_id in outbox] == ["BR-F07"]
    assert MESSAGES["BR-F03"].format(portal=STORE_FALLBACK_OF) in outbox[0][0]
    assert gap is not None
    assert gap.raised_with == config_digest(entry)


@pytest.mark.usefixtures("_clean_fetch_attempts")
async def test_broken_third_invoices_br_f07_names_the_broken_portal(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
) -> None:
    """BR-F03: the third invoice's BR-F07 bullet is BR-F03's line, not the technical one."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = (await _technical_failures(db_pool, tmp_path, profile_id, 3))[-1]
    async with db_pool.connection() as conn:
        retry_job_id = await _latest_fetch_job_id(conn, invoice_id)

    # D167: the invoice's first technical failure waits, so its retry spends the one retry
    # and only the job after it ends the chain in BR-F07.
    await _run(db_pool, FakeFetcher(FetchReason.TECHNICAL), invoice_id, tmp_path, retry_job_id)
    async with db_pool.connection() as conn:
        next_job_id = await _latest_fetch_job_id(conn, invoice_id)
    await _run(db_pool, FakeFetcher(FetchReason.TECHNICAL), invoice_id, tmp_path, next_job_id)

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
    assert [rule_id for _text, rule_id in outbox] == ["BR-F07"]
    text = outbox[0][0]
    assert MESSAGES["BR-F03"].format(portal="de Tienda Sintética") in text
    assert FETCH_TECHNICAL_LINE.format(fetcher=fetcher_desc(PORTAL_FETCHER)) not in text


@pytest.mark.usefixtures("_clean_fetch_attempts")
async def test_open_broken_gap_ends_the_portals_retry(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D170: with an open PORTAL_BROKEN gap, a technical portal failure retries at once and moves on."""
    profile_id = f"fetch-{uuid4().hex}"
    await _technical_failures(db_pool, tmp_path, profile_id, 3)
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    first = FakeFetcher(FetchReason.TECHNICAL)
    second = FakeFetcher(FetchReason.OK)
    handler = make_fetch_handler(
        db_pool,
        _config(("portal_registry", "manual")),
        _directory(),
        {FLOW: {"portal_registry": first, "manual": second}},
        tmp_path,
    )

    await handler(_job(invoice_id))
    async with db_pool.connection() as conn:
        next_job_id = await _latest_fetch_job_id(conn, invoice_id)
        jobs = await _fetch_jobs(conn, invoice_id)
    assert len(jobs) == 1
    assert abs((jobs[-1] - datetime.now(UTC)).total_seconds()) < 10

    await handler(_job(invoice_id, next_job_id))

    assert (first.calls, second.calls) == (1, 1)


@pytest.mark.usefixtures("_clean_fetch_attempts")
async def test_the_failure_that_raises_the_gap_gets_no_retry(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D170: the technical failure that raises PORTAL_BROKEN enqueues its next job with no delay."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_ids = await _technical_failures(db_pool, tmp_path, profile_id, 3)
    invoice_id = invoice_ids[-1]

    async with db_pool.connection() as conn:
        gaps = await _gaps(conn)
        jobs = await _fetch_jobs(conn, invoice_id)
    assert gaps == [(f"portal_broken:{PORTAL_KEY}", "PORTAL_BROKEN")]
    assert len(jobs) == 1
    assert abs((jobs[-1] - datetime.now(UTC)).total_seconds()) < 10


@pytest.mark.usefixtures("_clean_fetch_attempts")
async def test_open_broken_gap_ends_the_retry_without_a_streak(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D170: an open gap alone ends the retry, even when this failure trips no BR-F03 streak."""
    profile_id = f"fetch-{uuid4().hex}"
    await _technical_failures(db_pool, tmp_path, profile_id, 3)
    # A later invoice that ended not_found_yet breaks the streak; the gap stays open.
    quiet_id = await _fetching_invoice(db_pool, profile_id)
    async with db_pool.connection() as conn:
        await record_attempt(
            conn, quiet_id, "portal_registry", PORTAL_KEY, FetchReason.NOT_FOUND_YET.value, 1
        )
    invoice_id = await _fetching_invoice(db_pool, profile_id)

    await _run(db_pool, FakeFetcher(FetchReason.TECHNICAL), invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        gaps = await _gaps(conn)
        jobs = await _fetch_jobs(conn, invoice_id)
    assert gaps == [(f"portal_broken:{PORTAL_KEY}", "PORTAL_BROKEN")]
    assert len(jobs) == 1
    assert abs((jobs[-1] - datetime.now(UTC)).total_seconds()) < 10


def _with_serie_at(confidence: float) -> Reading:
    """Return the synthetic reading with its serie read from a photo at ``confidence``."""
    fields = dict(_reading().fields)
    fields["serie"] = Field(value=SERIE, source="ocr", confidence=confidence)
    return Reading(fields=fields, document_url=None)


async def _ok_run_outbox(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    reading: Reading,
    kinds: tuple[Literal["pdf", "xml"], ...],
) -> tuple[Reading | None, list[tuple[str, str | None]]]:
    """Run an ok fetch of ``kinds`` over ``reading``; return the stored reading and the outbox."""
    profile = f"u-{uuid4().hex[:8]}"
    invoice_id = await _fetching_invoice(pool, profile, reading=reading)
    cfg = _config(required_docs=kinds)
    await _run(pool, FakeFetcher(FetchReason.OK, kinds), invoice_id, tmp_path, cfg=cfg)
    async with pool.connection() as conn:
        return await load_reading(conn, invoice_id), await _outbox(conn, profile)


async def test_xml_confirms_a_doubtful_serie_and_br_f16_names_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D202, BR-F16: a matching XML makes serie an xml field at 1.0, and BR-F16 says so."""
    stored, outbox = await _ok_run_outbox(db_pool, tmp_path, _with_serie_at(0.43), ("pdf", "xml"))

    assert stored is not None
    assert stored.fields["serie"] == Field(value=SERIE, source="xml", confidence=1.0)
    first, second = MESSAGES["BR-F16"].split("\n")
    expected = (
        f"{first.format(docs_desc='el PDF y el XML')}\n{second.format(fields_desc=fields_desc(['serie']))}"
    )
    assert outbox == [(expected, "BR-F16")]


async def test_pdf_only_leaves_the_reading_and_br_f16_has_one_line(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D202, BR-F16: with no XML the reading is unchanged and BR-F16 names the PDF only."""
    reading = _with_serie_at(0.43)
    stored, outbox = await _ok_run_outbox(db_pool, tmp_path, reading, ("pdf",))

    assert stored == reading
    first = MESSAGES["BR-F16"].split("\n")[0]
    assert outbox == [(first.format(docs_desc="el PDF"), "BR-F16")]


async def test_xml_over_confident_fields_adds_no_second_line(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-F16: an XML that confirms only already confident fields leaves the second line out."""
    _stored, outbox = await _ok_run_outbox(db_pool, tmp_path, _reading(), ("pdf", "xml"))

    first = MESSAGES["BR-F16"].split("\n")[0]
    assert outbox == [(first.format(docs_desc="el PDF y el XML"), "BR-F16")]


async def test_pdf_only_flow_confirms_with_a_portal_xml_it_does_not_keep(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D242, BR-F16: a PDF-only flow lets the portal's XML confirm the reading; only the PDF is filed."""
    profile = f"u-{uuid4().hex[:8]}"
    invoice_id = await _fetching_invoice(db_pool, profile, reading=_with_serie_at(0.43))
    fetcher = FakeFetcher(FetchReason.OK, ("pdf", "xml"))

    await _run(db_pool, fetcher, invoice_id, tmp_path, cfg=_config(required_docs=("pdf",)))

    async with db_pool.connection() as conn:
        stored, outbox = await load_reading(conn, invoice_id), await _outbox(conn, profile)
        files = await _files(conn, invoice_id)
    assert stored is not None
    assert stored.fields["serie"] == Field(value=SERIE, source="xml", confidence=1.0)
    first, second = MESSAGES["BR-F16"].split("\n")
    expected = f"{first.format(docs_desc='el PDF')}\n{second.format(fields_desc=fields_desc(['serie']))}"
    assert outbox == [(expected, "BR-F16")]
    assert [row[0] for row in files] == ["pdf"]
    assert not await asyncio.to_thread(lambda: list(tmp_path.rglob("*.xml")))


class _BadXmlFetcher(FakeFetcher):
    """An ok fetcher whose XML cannot be parsed."""

    async def fetch(self, invoice: FetchInvoice, out_dir: Path) -> FetchResult:
        pdf = _written(out_dir, "pdf", PDF_BYTES)
        xml = _written(out_dir, "xml", b"<not-xml")
        return FetchResult(FetchReason.OK, (pdf, xml), self.portal_key)


async def test_pdf_only_flow_unreadable_xml_does_not_fail_the_pdf(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D242, BR-F16: a dropped XML that cannot be read confirms nothing and the PDF is still filed."""
    profile = f"u-{uuid4().hex[:8]}"
    reading = _with_serie_at(0.43)
    invoice_id = await _fetching_invoice(db_pool, profile, reading=reading)

    await _run(
        db_pool, _BadXmlFetcher(FetchReason.OK), invoice_id, tmp_path, cfg=_config(required_docs=("pdf",))
    )

    async with db_pool.connection() as conn:
        stored, outbox = await load_reading(conn, invoice_id), await _outbox(conn, profile)
        files = await _files(conn, invoice_id)
    assert stored == reading
    assert [row[0] for row in files] == ["pdf"]
    assert outbox == [(MESSAGES["BR-F16"].split("\n")[0].format(docs_desc="el PDF"), "BR-F16")]


async def test_pdf_only_flow_mailbox_xml_confirms_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D202, D242: a mailbox XML is unsigned, so in a PDF-only flow it is dropped and confirms nothing."""
    profile = f"u-{uuid4().hex[:8]}"
    reading = _with_serie_at(0.43)
    invoice_id = await _fetching_invoice(db_pool, profile, reading=reading)
    cfg = _config((EMAIL_INBOX_FETCHER,), required_docs=("pdf",))
    handler = make_fetch_handler(
        db_pool,
        cfg,
        _directory(),
        {FLOW: {EMAIL_INBOX_FETCHER: FakeFetcher(FetchReason.OK, ("pdf", "xml"))}},
        tmp_path,
    )

    await handler(_job(invoice_id, 1))

    async with db_pool.connection() as conn:
        stored = await load_reading(conn, invoice_id)
    assert stored == reading


async def test_mailbox_xml_does_not_confirm_the_reading(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D202: a mailbox XML is unsigned until BR-F10, so it is filed but the reading stays as read."""
    profile = f"u-{uuid4().hex[:8]}"
    reading = _with_serie_at(0.43)
    invoice_id = await _fetching_invoice(db_pool, profile, reading=reading)
    cfg = _config((EMAIL_INBOX_FETCHER,), required_docs=("pdf", "xml"))
    handler = make_fetch_handler(
        db_pool,
        cfg,
        _directory(),
        {FLOW: {EMAIL_INBOX_FETCHER: FakeFetcher(FetchReason.OK, ("pdf", "xml"))}},
        tmp_path,
    )

    await handler(_job(invoice_id, 1))

    async with db_pool.connection() as conn:
        stored, outbox = await load_reading(conn, invoice_id), await _outbox(conn, profile)
    assert stored == reading
    first = MESSAGES["BR-F16"].split("\n")[0]
    assert outbox == [(first.format(docs_desc="el PDF y el XML"), "BR-F16")]


SUMMARY_RULE = "BR-R02"
FOUND_PDF_XML = FOUND_LINE.format(docs_desc="el PDF y el XML")


async def _with_saved_summary(
    pool: AsyncConnectionPool[AsyncConnection[Any]], profile_id: str, reading: Reading | None = None
) -> int:
    """Create a fetching invoice whose validate step saved the summary's inputs (D206)."""
    invoice_id = await _fetching_invoice(pool, profile_id, reading=reading)
    async with pool.connection() as conn, conn.transaction():
        await save_summary_inputs(conn, invoice_id, rule_id=SUMMARY_RULE, extra_lines=[])
    return invoice_id


def _with_ocr_serie_and_numero() -> Reading:
    """Return the synthetic reading with its serie and numero read from a photo at 0.43."""
    fields = dict(_reading().fields)
    fields["serie"] = Field(value=SERIE, source="ocr", confidence=0.43)
    fields["numero"] = Field(value=NUMERO, source="ocr", confidence=0.43)
    return Reading(fields=fields, document_url=None)


async def test_first_ok_posts_one_summary_that_holds_br_f16(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D206: a first ok posts one summary with BR-F16's lines, no review, no buttons, and no BR-F16 row."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _with_saved_summary(db_pool, profile_id, _with_ocr_serie_and_numero())

    await _run(db_pool, FakeFetcher(FetchReason.OK), invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
        buttons = await _outbox_button_dicts(conn, profile_id)
    assert [rule_id for _text, rule_id in outbox] == [SUMMARY_RULE]
    text = outbox[0][0]
    assert FOUND_PDF_XML in text
    assert CONFIRMED_LINE.format(fields_desc=fields_desc(["serie", "numero"])) in text
    assert "⚠️ Revisa" not in text
    assert buttons == [[]]


async def test_not_found_moving_on_then_ok_posts_the_summary_with_the_ok(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D206: a not_found that moves to the next fetcher posts nothing; the summary goes out with the ok."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _with_saved_summary(db_pool, profile_id)
    first = FakeFetcher(FetchReason.NOT_FOUND)
    second = FakeFetcher(FetchReason.OK)
    handler = make_fetch_handler(
        db_pool,
        _config(("portal_registry", EMAIL_INBOX_FETCHER)),
        _directory(),
        {FLOW: {"portal_registry": first, EMAIL_INBOX_FETCHER: second}},
        tmp_path,
    )

    await handler(_job(invoice_id))
    async with db_pool.connection() as conn:
        assert await _outbox(conn, profile_id) == []
        next_job_id = await _latest_fetch_job_id(conn, invoice_id)
    await handler(_job(invoice_id, next_job_id))

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
    assert [rule_id for _text, rule_id in outbox] == [SUMMARY_RULE]
    assert FOUND_PDF_XML in outbox[0][0]


async def test_first_wait_posts_the_summary_then_the_wait_notice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D206: a first wait posts the summary with the moving line, then the wait notice."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _with_saved_summary(db_pool, profile_id)

    await _run(db_pool, FakeFetcher(FetchReason.NOT_FOUND_YET), invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
    assert [rule_id for _text, rule_id in outbox] == [SUMMARY_RULE, None]
    assert outbox[0][0].endswith(SUMMARY_MOVING_QUIET)
    assert outbox[1][0] == FETCH_WAITING.format(id=invoice_id)


async def test_ok_after_a_wait_posts_br_f16_and_no_second_summary(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D206: an ok after the summary went out sends BR-F16 as its own message."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _with_saved_summary(db_pool, profile_id)
    fetcher = FakeFetcher(FetchReason.NOT_FOUND_YET)
    handler = _handler(db_pool, fetcher, tmp_path)

    await handler(_job(invoice_id))
    fetcher.reason = FetchReason.OK
    async with db_pool.connection() as conn:
        retry_job_id = await _latest_fetch_job_id(conn, invoice_id)
    await handler(_job(invoice_id, retry_job_id))

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
    assert [rule_id for _text, rule_id in outbox] == [SUMMARY_RULE, None, "BR-F16"]
    assert outbox[2][0] == FOUND_PDF_XML


async def test_exhausted_chain_posts_the_summary_then_br_f07(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D206: the final failure posts the summary first, then BR-F07."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _with_saved_summary(db_pool, profile_id)
    await _seed_attempts(db_pool, invoice_id, "not_found_yet", 3)

    await _run(db_pool, FakeFetcher(FetchReason.NOT_FOUND_YET), invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
    assert [rule_id for _text, rule_id in outbox] == [SUMMARY_RULE, "BR-F07"]
    assert outbox[0][0].endswith(SUMMARY_MOVING_QUIET)


async def test_flow_with_nothing_to_fetch_posts_the_summary_and_the_deliver_job(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D206, D144: a flow with nothing to fetch posts the summary in the transaction that queues deliver."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _with_saved_summary(db_pool, profile_id)

    await _run(db_pool, FakeFetcher(FetchReason.OK), invoice_id, tmp_path, cfg=_config((), required_docs=()))

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
        deliver_jobs = await _deliver_jobs(conn, invoice_id)
    assert [rule_id for _text, rule_id in outbox] == [SUMMARY_RULE]
    assert len(deliver_jobs) == 1


async def test_invoice_without_saved_inputs_gets_today_s_messages(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D206: an invoice validated before the deploy has no saved inputs, so no summary is posted."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)

    await _run(db_pool, FakeFetcher(FetchReason.OK), invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
    assert outbox == [(FOUND_PDF_XML, "BR-F16")]


@pytest.mark.usefixtures("_clean_fetch_attempts")
async def test_first_technical_retry_posts_the_summary_and_schedules_the_retry(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D206, D167: a first technical failure posts the summary with the moving line, then one retry."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _with_saved_summary(db_pool, profile_id)

    await _run(db_pool, FakeFetcher(FetchReason.TECHNICAL), invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
        jobs = await _fetch_jobs(conn, invoice_id)
    assert [rule_id for _text, rule_id in outbox] == [SUMMARY_RULE]
    assert outbox[0][0].endswith(SUMMARY_MOVING_QUIET)
    assert len(jobs) == 1


class KeyedFetcher(FakeFetcher):
    """An ok fetcher that reports the portal key it ran through."""

    def __init__(self, portal_key: str) -> None:
        super().__init__(FetchReason.OK)
        self.portal_key = portal_key

    async def fetch(self, invoice: FetchInvoice, out_dir: Path) -> FetchResult:
        result = await super().fetch(invoice, out_dir)
        return FetchResult(result.reason, result.files, self.portal_key)


async def _save_learned(conn: AsyncConnection[Any], state: str) -> None:
    """Save a learned entry for STORE_RUC at link version 1 in ``state``."""
    entry = Portal(key=f"learned-{STORE_RUC}", adapter="generic_form", status="active")
    await learned_portals.save(conn, int(STORE_RUC), 1, entry, state)


async def _learned_state(conn: AsyncConnection[Any]) -> str | None:
    """Return the learned entry's state for STORE_RUC, or None without a row."""
    row = await learned_portals.get(conn, int(STORE_RUC))
    return None if row is None else row.state


@pytest.mark.parametrize(
    ("start", "expected"),
    [
        (learned_portals.TRIAL, learned_portals.WORKED),
        (learned_portals.APPROVED, learned_portals.APPROVED),
    ],
)
async def test_found_through_a_learned_entry_proves_a_trial_one(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, start: str, expected: str
) -> None:
    """D219: a found fetch through the learned entry makes a trial row worked and keeps an approved one."""
    invoice_id = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}")
    async with db_pool.connection() as conn:
        await _save_learned(conn, start)

    await _run(db_pool, KeyedFetcher(f"learned-{STORE_RUC}"), invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        assert await _learned_state(conn) == expected
        assert (await _invoice(conn, invoice_id))[0] == "DELIVERING"


async def test_found_through_a_directory_entry_leaves_the_learned_row(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D219: a found fetch through a directory entry touches no learned row."""
    invoice_id = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}")
    async with db_pool.connection() as conn:
        await _save_learned(conn, learned_portals.TRIAL)

    await _run(db_pool, FakeFetcher(FetchReason.OK), invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        assert await _learned_state(conn) == learned_portals.TRIAL


async def test_found_through_a_provider_page_remembers_the_issuer(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D267: a found fetch through a provider's page saves the issuer's entry as worked, with no link."""
    reading = dataclasses.replace(_reading(), document_url=BIZLINKS_URL)
    invoice_id = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}", reading=reading)
    async with db_pool.connection() as conn:
        assert await _learned_state(conn) is None

    await _run(db_pool, KeyedFetcher(f"learned-{STORE_RUC}"), invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        row = await learned_portals.get(conn, int(STORE_RUC))
    assert row is not None
    assert (row.state, row.entry.url) == (learned_portals.WORKED, BIZLINKS_URL)


async def test_found_through_a_learned_key_without_a_provider_page_saves_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D267: a learned key with no row and no provider link leaves the table as it was."""
    invoice_id = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}")

    await _run(db_pool, KeyedFetcher(f"learned-{STORE_RUC}"), invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        assert await _learned_state(conn) is None


def _two_tries_config() -> Config:
    """Return the test config with the captcha allowed two asks (D209)."""
    cfg = _config()
    captcha = cfg.retrieval.captcha.model_copy(update={"ask_user_tries": 2})
    return cfg.model_copy(update={"retrieval": cfg.retrieval.model_copy(update={"captcha": captcha})})


async def test_captcha_second_wrong_answer_tells_the_sender_the_tries_ran_out(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D226, BR-F23: the wrong answer that uses up the tries queues BR-F23 and the next job."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    for reason in ("captcha_asked", "captcha_wrong", "captcha_asked"):
        await _seed_attempts(db_pool, invoice_id, reason, 1)

    await _run(db_pool, FakeFetcher(FetchReason.CAPTCHA_WRONG), invoice_id, tmp_path, cfg=_two_tries_config())

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
        fetch_jobs = await _fetch_jobs(conn, invoice_id)
        invoice_ids = await conn.execute(
            "SELECT invoice_id FROM outbox WHERE \"to\" = %s AND payload_json->>'rule_id' = 'BR-F23'",
            (profile_id,),
        )
        linked = [row[0] for row in await invoice_ids.fetchall()]
    async with db_pool.connection() as conn:
        attempts = await list_attempts(conn, invoice_id)
    assert attempts[-1][1] == FetchReason.CAPTCHA_UNSOLVABLE
    assert outbox == [(MESSAGES["BR-F23"], "BR-F23")]
    assert linked == [invoice_id]
    assert len(fetch_jobs) == 1


async def test_captcha_first_wrong_answer_asks_again_without_br_f23(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D226, BR-F20: a wrong answer with a try left queues no BR-F23; the fetcher asks again."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    await _seed_attempts(db_pool, invoice_id, "captcha_asked", 1)

    await _run(db_pool, FakeFetcher(FetchReason.CAPTCHA_WRONG), invoice_id, tmp_path, cfg=_two_tries_config())

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
        fetch_jobs = await _fetch_jobs(conn, invoice_id)
    assert "BR-F23" not in [rule_id for _text, rule_id in outbox]
    assert len(fetch_jobs) == 1


async def test_captcha_timeout_queues_br_f05_only(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-F05, D226: a captcha timeout tells the sender BR-F05 and never BR-F23, tries used up or not."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    for reason in ("captcha_asked", "captcha_wrong", "captcha_asked"):
        await _seed_attempts(db_pool, invoice_id, reason, 1)
    form = CaptchaForm(
        page_url=PORTAL_URL,
        action_url=f"{PORTAL_URL}/enviar",
        fields=(("serie", SERIE),),
        captcha_name="captcha",
        submit_name="ok",
        submit_value="Consultar",
    )
    async with db_pool.connection() as conn, conn.transaction():
        await set_state(conn, invoice_id, "WAITING_CAPTCHA", rule_id="BR-F18", expected="FETCHING_DOCS")
        await captchas.put(
            conn, invoice_id, PORTAL_KEY, form.model_dump(mode="json"), str(tmp_path / "ask.png"), 60
        )
        await conn.execute(
            "UPDATE portal_captchas SET expires_at = now() - interval '5 seconds' WHERE invoice_id = %s",
            (invoice_id,),
        )
    timeout = make_captcha_timeout_handler(db_pool, tmp_path)

    await timeout(
        Job(
            id=0,
            invoice_id=invoice_id,
            step=CAPTCHA_TIMEOUT_STEP,
            attempts=0,
            crashes=0,
            lease_until=datetime.now(UTC),
        )
    )

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
    assert [rule_id for _text, rule_id in outbox] == ["BR-F05"]


_OTHER_BUYER_XML = XML_BYTES.replace(
    b"</Invoice>",
    b"<AccountingCustomerParty><Party><PartyIdentification><ID>20000000009</ID>"
    b"</PartyIdentification></Party></AccountingCustomerParty></Invoice>",
)


class OtherBuyerFetcher(FakeFetcher):
    """An ``ok`` fetch whose XML names a buyer that is not the invoice's."""

    async def fetch(self, invoice: FetchInvoice, out_dir: Path) -> FetchResult:
        result = await super().fetch(invoice, out_dir)
        files = tuple(
            _written(out_dir, "xml", _OTHER_BUYER_XML) if file.kind == "xml" else file
            for file in result.files
        )
        return dataclasses.replace(result, files=files)


async def test_pdf_only_flow_keeps_an_xml_naming_another_buyer(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-F30, D246: the XML stays stored so delivery can ask about its buyer."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)

    await _run(
        db_pool,
        OtherBuyerFetcher(FetchReason.OK),
        invoice_id,
        tmp_path,
        cfg=_config(required_docs=("pdf",)),
    )

    async with db_pool.connection() as conn:
        files = await _files(conn, invoice_id)
    assert sorted(row[0] for row in files) == ["pdf", "xml"]


class OnlyOtherBuyerXml(OtherBuyerFetcher):
    """Returns the other buyer's XML and no PDF."""

    async def fetch(self, *args: Any, **kwargs: Any) -> Any:
        result = await super().fetch(*args, **kwargs)
        return dataclasses.replace(result, files=tuple(x for x in result.files if x.kind == "xml"))


async def test_pdf_only_flow_remembers_the_buyer_of_an_xml_with_no_pdf(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-F30, D246: the XML is dropped for want of a PDF, and its buyer is kept for delivery."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)

    await _run(
        db_pool,
        OnlyOtherBuyerXml(FetchReason.OK),
        invoice_id,
        tmp_path,
        cfg=_config(required_docs=("pdf",)),
    )

    async with db_pool.connection() as conn:
        files = await _files(conn, invoice_id)
        answers = (await load_flow_data(conn, invoice_id))["answers"]
    assert files == []
    assert answers["xml_seen"]


async def test_an_xml_naming_another_buyer_confirms_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-F30, BR-F16: the reading keeps its doubt; the summary still goes out."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _with_saved_summary(db_pool, profile_id, _with_ocr_serie_and_numero())

    await _run(db_pool, OtherBuyerFetcher(FetchReason.OK), invoice_id, tmp_path)

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
        reading = await load_reading(conn, invoice_id)
    assert [rule_id for _text, rule_id in outbox] == [SUMMARY_RULE]
    assert "⚠️ Revisa" in outbox[0][0]
    assert reading is not None
    assert reading.fields["serie"].source == "ocr"


async def _sunat_says(
    pool: AsyncConnectionPool[AsyncConnection[Any]], invoice_id: int, code: int | None
) -> None:
    """Store a SUNAT answer for ``invoice_id``; None is a stored status with a null code."""
    status = None if code is None else CpStatus(code, None, None)
    async with pool.connection() as conn, conn.transaction():
        await set_sunat_status(conn, invoice_id, status, 0)


class _NoUrlFetcher:
    """A ``qr_url`` fetcher that finds no URL; while it runs SUNAT can answer ``code_meanwhile``."""

    def __init__(self) -> None:
        self.pool: AsyncConnectionPool[AsyncConnection[Any]] | None = None
        self.invoice_id = 0
        self.code_meanwhile: int | None = None

    async def fetch(self, invoice: FetchInvoice, out_dir: Path) -> FetchResult:
        del invoice, out_dir
        if self.pool is not None:
            await _sunat_says(self.pool, self.invoice_id, self.code_meanwhile)
        return FetchResult(FetchReason.NO_URL, (), None)


def _gated_handler(
    pool: AsyncConnectionPool[AsyncConnection[Any]], data_dir: Path, qr_url: Fetcher, perunio: Fetcher
) -> Handler:
    """Build the fetch handler for the chain ``[qr_url, perunio, manual]``."""
    cfg = _config(("qr_url", "perunio", "manual"), required_docs=("pdf",))
    registry = {"qr_url": qr_url, "perunio": perunio}
    return make_fetch_handler(pool, cfg, _directory(), {FLOW: registry}, data_dir)


async def _drain(
    pool: AsyncConnectionPool[AsyncConnection[Any]], handler: Handler, invoice_id: int, job_id: int = 1
) -> None:
    """Run the handler on each queued fetch job until the invoice leaves ``FETCHING_DOCS``."""
    for _ in range(4):
        await handler(_job(invoice_id, job_id))
        async with pool.connection() as conn:
            if (await _invoice(conn, invoice_id))[0] != "FETCHING_DOCS":
                return
            job_id = await _latest_fetch_job_id(conn, invoice_id)


def _fake_perunio() -> tuple[FakeSunat, PerunioFetcher]:
    """Return a fake port holding the reading's PDF, and the fetcher on it."""
    key = doc_key_text(DocKey(STORE_RUC, "01", SERIE, int(NUMERO), "recibido"))
    fake = FakeSunat({}, {key: {"pdf": b"%PDF-1.4 synthetic"}})
    return fake, PerunioFetcher(fake, frozenset({"pdf"}), _config().limits.media.max_bytes)


async def test_perunio_runs_when_sunat_accepted_the_receipt(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S5, D250: SUNAT code 1 lets the paid fetch run."""
    invoice_id = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}")
    await _sunat_says(db_pool, invoice_id, 1)
    fake, perunio = _fake_perunio()

    await _drain(db_pool, _gated_handler(db_pool, tmp_path, _NoUrlFetcher(), perunio), invoice_id)

    async with db_pool.connection() as conn:
        attempts = await _attempts(conn, invoice_id)
    assert [(attempt[0], attempt[3]) for attempt in attempts] == [("qr_url", "no_url"), ("perunio", "ok")]
    assert len(fake.calls) == 1


@pytest.mark.parametrize(
    ("asked", "code"),
    [(True, 0), (True, 2), (True, 3), (True, 4), (True, None), (False, None)],
    ids=["code-0", "code-2", "code-3", "code-4", "null-code", "never-asked"],
)
async def test_perunio_is_not_tried_without_sunat_code_1(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    asked: bool,
    code: int | None,
) -> None:
    """R-S5, D250: any other SUNAT answer leaves perunio out, with no attempt and no paid call."""
    invoice_id = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}")
    if asked:
        await _sunat_says(db_pool, invoice_id, code)
    fake, perunio = _fake_perunio()
    kept = tmp_path / "tmp" / str(invoice_id) / "perunio-paid" / f"{STORE_RUC}-01-{SERIE}-{int(NUMERO)}"
    kept.mkdir(parents=True)
    (kept / "pdf").write_bytes(b"%PDF-1.4 kept")
    caplog.set_level(logging.INFO, logger="invoicebot.pipeline.fetch")

    await _drain(db_pool, _gated_handler(db_pool, tmp_path, _NoUrlFetcher(), perunio), invoice_id)

    async with db_pool.connection() as conn:
        attempts = await _attempts(conn, invoice_id)
        state = (await _invoice(conn, invoice_id))[0]
        assert await _files(conn, invoice_id) == []
    assert [record.__dict__["perunio_gated"] for record in caplog.records if record.msg == "step done"] == [
        code,
        code,
    ]
    assert [attempt[0] for attempt in attempts] == ["qr_url"]
    assert state == "MANUAL_REQUIRED"
    assert fake.calls == []


async def test_retry_runs_perunio_once_sunat_accepts_the_receipt(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S5, D250: a chain that ended gated runs perunio on [Reintentar] after code 1 is stored."""
    invoice_id = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}")
    await _sunat_says(db_pool, invoice_id, 0)
    fake, perunio = _fake_perunio()
    handler = _gated_handler(db_pool, tmp_path, _NoUrlFetcher(), perunio)
    await _drain(db_pool, handler, invoice_id)
    assert fake.calls == []

    await _sunat_says(db_pool, invoice_id, 1)
    async with db_pool.connection() as conn, conn.transaction():
        assert await retry_documents(conn, invoice_id, "MANUAL_REQUIRED")
        job_id = await _latest_fetch_job_id(conn, invoice_id)
    await _drain(db_pool, handler, invoice_id, job_id)

    assert len(fake.calls) == 1


async def test_perunio_reads_the_sunat_answer_again_on_each_job(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S5, D250: code 0 while qr_url runs, then 1 before the next job: perunio runs."""
    invoice_id = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}")
    await _sunat_says(db_pool, invoice_id, 0)
    fake, perunio = _fake_perunio()
    qr_url = _NoUrlFetcher()
    qr_url.pool, qr_url.invoice_id, qr_url.code_meanwhile = db_pool, invoice_id, 1
    handler = _gated_handler(db_pool, tmp_path, qr_url, perunio)

    await _drain(db_pool, handler, invoice_id)

    assert len(fake.calls) == 1


async def _link_alerts(conn: AsyncConnection[Any], invoice_id: int) -> list[str]:
    """Return the texts of the invoice's BR-F31 outbox rows, oldest first."""
    cur = await conn.execute(
        "SELECT payload_json->>'text' FROM outbox"
        " WHERE invoice_id = %s AND payload_json->>'rule_id' = 'BR-F31' ORDER BY id",
        (invoice_id,),
    )
    return [row[0] for row in await cur.fetchall()]


async def _run_qr_url(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    data_dir: Path,
    reason: FetchReason,
    link: str,
    *,
    portal_reason: str | None = None,
    directory: StoreDirectory | None = None,
) -> int:
    """Run one ``qr_url`` turn ending in ``reason`` for a reading that holds ``link``."""
    reading = dataclasses.replace(_reading(), document_url=link)
    invoice_id = await _fetching_invoice(pool, f"fetch-{uuid4().hex}", reading=reading)
    if portal_reason is not None:
        await _seed_attempts(pool, invoice_id, portal_reason, 1)
    cfg = _config(("qr_url", "manual"), required_docs=("pdf",))
    registry = {"qr_url": FakeFetcher(reason)}
    handler = make_fetch_handler(pool, cfg, directory or _directory(), {FLOW: registry}, data_dir)
    await handler(_job(invoice_id))
    return invoice_id


async def test_blocked_qr_link_reaches_each_admin_as_plain_text(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-F31: a link qr_url did not follow reaches each admin as read (D253), before the chain ends."""
    link = "https://portal.example.pe/doc?id=1"

    invoice_id = await _run_qr_url(db_pool, tmp_path, FetchReason.GUARD_BLOCKED, link)

    async with db_pool.connection() as conn:
        alerts = await _link_alerts(conn, invoice_id)
        state = (await _invoice(conn, invoice_id))[0]
    admins = [profile for profile in _config().profiles.values() if profile.admin]
    assert len(alerts) == len(admins)
    assert alerts[0].endswith(f"#{invoice_id}: https://portal.example.pe/doc?id=1")
    assert state == "FETCHING_DOCS"


async def test_qr_link_that_was_not_blocked_sends_no_notice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-F31: only a blocked qr_url attempt is reported."""
    link = "https://portal.example.pe/doc"

    invoice_id = await _run_qr_url(db_pool, tmp_path, FetchReason.NOT_FOUND, link)

    async with db_pool.connection() as conn:
        assert await _link_alerts(conn, invoice_id) == []


@pytest.mark.parametrize(
    ("portal_reason", "alerts"),
    [("not_found", 0), ("no_url", 1), (None, 1)],
)
async def test_blocked_qr_link_that_is_a_provider_page_alerts_only_when_the_provider_form_never_ran(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    portal_reason: str | None,
    alerts: int,
) -> None:
    """BR-F31, D267: no alert when the provider's form ran on the link; a credit note still alerts."""
    invoice_id = await _run_qr_url(
        db_pool,
        tmp_path,
        FetchReason.GUARD_BLOCKED,
        BIZLINKS_URL,
        portal_reason=portal_reason,
        directory=StoreDirectory(stores={}, portals={}),
    )

    async with db_pool.connection() as conn:
        sent = await _link_alerts(conn, invoice_id)
    admins = [profile for profile in _config().profiles.values() if profile.admin]
    assert len(sent) == alerts * len(admins)


@pytest.mark.parametrize(
    ("portal_reason", "alerts"),
    [
        (FetchReason.NOT_FOUND, 0),
        (FetchReason.OK, 0),
        (FetchReason.TECHNICAL, 0),
        (FetchReason.NO_URL, 1),
        (FetchReason.NO_WEBSITE, 1),
        (FetchReason.PORTAL_INACTIVE, 1),
        (FetchReason.CAPTCHA_UNSOLVABLE, 1),
    ],
)
async def test_provider_link_in_the_shipped_order_alerts_only_if_the_form_never_ran(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    portal_reason: FetchReason,
    alerts: int,
) -> None:
    """BR-F31, D267: qr_url comes first and is blocked; the form runs next and decides the alert.

    No alert while the provider's form is still to run in the round; one when it ends without having run.
    """
    reading = dataclasses.replace(_reading(), document_url=BIZLINKS_URL)
    invoice_id = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}", reading=reading)
    cfg = _config(("qr_url", "portal_registry", "manual"), required_docs=("pdf",))
    registry = {
        "qr_url": FakeFetcher(FetchReason.GUARD_BLOCKED),
        "portal_registry": FakeFetcher(portal_reason),
    }
    handler = make_fetch_handler(
        db_pool, cfg, StoreDirectory(stores={}, portals={}), {FLOW: registry}, tmp_path
    )

    await handler(_job(invoice_id))
    async with db_pool.connection() as conn:
        assert await _link_alerts(conn, invoice_id) == []
        job_id = await _latest_fetch_job_id(conn, invoice_id)
    await handler(_job(invoice_id, job_id))

    async with db_pool.connection() as conn:
        sent = await _link_alerts(conn, invoice_id)
    admins = [profile for profile in _config().profiles.values() if profile.admin]
    assert len(sent) == alerts * len(admins)


async def test_provider_link_with_the_stores_own_portal_elsewhere_still_alerts(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-F31, D267: the store's own portal ran, not the provider's form, so nothing followed the link."""
    invoice_id = await _run_qr_url(
        db_pool, tmp_path, FetchReason.GUARD_BLOCKED, BIZLINKS_URL, portal_reason="not_found"
    )

    async with db_pool.connection() as conn:
        sent = await _link_alerts(conn, invoice_id)
    admins = [profile for profile in _config().profiles.values() if profile.admin]
    assert len(sent) == len(admins)


@pytest.mark.parametrize(
    ("url", "state", "alerts"),
    [
        (BIZLINKS_URL, learned_portals.APPROVED, 0),
        ("https://other.example.pe/", learned_portals.APPROVED, 1),
        ("https://other.example.pe/", learned_portals.REJECTED, 1),
    ],
)
async def test_provider_link_with_a_learned_entry_alerts_at_once_only_if_it_is_not_the_providers(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    url: str,
    state: str,
    alerts: int,
) -> None:
    """BR-F31, D267: a learned entry that is not the provider's follows nothing on the link.

    A rejected entry is skipped: the portal run ends without a form, so it alerts too.
    The alert is judged on the qr_url run: the portal fetcher is not run in this test.
    """
    async with db_pool.connection() as conn:
        await learned_portals.save(
            conn,
            int(STORE_RUC),
            1,
            Portal(key="learned", adapter="generic_form", url=url, status="active"),
            state,
        )
    reading = dataclasses.replace(_reading(), document_url=BIZLINKS_URL)
    invoice_id = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}", reading=reading)
    cfg = _config(("qr_url", "portal_registry", "manual"), required_docs=("pdf",))
    registry = {
        "qr_url": FakeFetcher(FetchReason.GUARD_BLOCKED),
        "portal_registry": FakeFetcher(FetchReason.NOT_FOUND),
    }
    handler = make_fetch_handler(
        db_pool, cfg, StoreDirectory(stores={}, portals={}), {FLOW: registry}, tmp_path
    )

    await handler(_job(invoice_id))

    async with db_pool.connection() as conn:
        sent = await _link_alerts(conn, invoice_id)
    admins = [profile for profile in _config().profiles.values() if profile.admin]
    assert len(sent) == alerts * len(admins)


async def test_long_blocked_qr_link_is_cut(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-F31: a long link is cut and ends with an ellipsis."""
    link = "https://portal.example.pe/" + "a" * 1000

    invoice_id = await _run_qr_url(db_pool, tmp_path, FetchReason.GUARD_BLOCKED, link)

    async with db_pool.connection() as conn:
        alerts = await _link_alerts(conn, invoice_id)
    shown = alerts[0].partition(": ")[2]
    assert shown.endswith("a…")
    assert len(shown) == 301


@pytest.mark.parametrize(
    ("link", "shown"),
    [
        pytest.param(
            "https://portal.example.pe/a\nb\u202ec",
            "https://portal.example.pe/abc",
            id="control characters are dropped",
        ),
        pytest.param(
            "https://a.pe/ *x* @bot tg://resolve evil\u3002com",
            "https://a.pe/%20%2Ax%2A%20%40bot%20tg%3A//resolve%20evil%E3%80%82com",
            id="text, a mention and an inner scheme are encoded",
        ),
        pytest.param(
            "https://a.pe/,https://b.pe/",
            "https://a.pe/,https%3A//b.pe/",
            id="a second link is not live",
        ),
        pytest.param(
            "https://portal.example.pe@other.example.pe/x",
            "https://portal.example.pe%40other.example.pe/x",
            id="a name part cannot disguise the host",
        ),
        pytest.param(
            "http://portal.example.pe:8080/doc?a=1&b=2#f",
            "http://portal.example.pe:8080/doc?a=1&b=2#f",
            id="a plain link is left as read",
        ),
    ],
)
async def test_blocked_qr_link_is_shown_as_one_plain_word(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, link: str, shown: str
) -> None:
    """BR-F31: the link is one word with one ``://`` and nothing outside a URL's characters (D253)."""
    invoice_id = await _run_qr_url(db_pool, tmp_path, FetchReason.GUARD_BLOCKED, link)

    async with db_pool.connection() as conn:
        alerts = await _link_alerts(conn, invoice_id)
    assert alerts[0].endswith(": " + shown)


async def test_later_job_of_the_round_sends_no_second_link_notice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-F31: one notice per fetch round."""
    link = "https://portal.example.pe/doc"
    invoice_id = await _run_qr_url(db_pool, tmp_path, FetchReason.GUARD_BLOCKED, link)
    cfg = _config(("qr_url", "manual"), required_docs=("pdf",))
    registry = {"qr_url": FakeFetcher(FetchReason.GUARD_BLOCKED)}
    handler = make_fetch_handler(db_pool, cfg, _directory(), {FLOW: registry}, tmp_path)
    async with db_pool.connection() as conn:
        next_job_id = await _latest_fetch_job_id(conn, invoice_id)

    await handler(_job(invoice_id, next_job_id))

    async with db_pool.connection() as conn:
        assert len(await _link_alerts(conn, invoice_id)) == 1
        assert (await _invoice(conn, invoice_id))[0] == "MANUAL_REQUIRED"


async def test_blocked_qr_link_notice_does_not_hide_an_admins_question(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-F31: the notice asks nothing, so the admin's pending captcha is still the question."""
    link = "https://portal.example.pe/doc"
    admin = next(name for name, profile in _config().profiles.items() if profile.admin)
    asked_id = await _fetching_invoice(db_pool, admin)
    async with db_pool.connection() as conn, conn.transaction():
        await queue_message(
            conn, Addressee("whatsapp", admin), "captcha", invoice_id=asked_id, rule_id="BR-F20"
        )

    await _run_qr_url(db_pool, tmp_path, FetchReason.GUARD_BLOCKED, link)

    async with db_pool.connection() as conn:
        assert await outbox.last_question(conn, admin, NOT_QUESTIONS) == ("BR-F20", asked_id)


QR_LINK = "https://portal.example.pe/doc?id=1"


async def _link_invoice(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    *,
    link: str | None = QR_LINK,
    sunat_code: int | None = 1,
    numero: str = NUMERO,
) -> int:
    """Create a fetching invoice whose reading holds ``link`` and ``numero``.

    SUNAT answered ``sunat_code``, or never.
    """
    fields = {**_reading().fields, "numero": _field(numero)}
    reading = Reading(fields=fields, document_url=link)
    invoice_id = await _fetching_invoice(pool, f"fetch-{uuid4().hex}", reading=reading)
    if sunat_code is not None:
        await _sunat_says(pool, invoice_id, sunat_code)
    return invoice_id


def _link_config(*, github_enabled: bool = True) -> Config:
    """Return the config of the chain ``[qr_url, qr_link, manual]``, with GitHub on or off."""
    cfg = _config(("qr_url", "qr_link", "manual"), required_docs=("pdf",))
    github = cfg.gaps.github.model_copy(update={"enabled": github_enabled})
    return cfg.model_copy(update={"gaps": cfg.gaps.model_copy(update={"github": github})})


def _link_handler(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    data_dir: Path,
    qr_link: Fetcher,
    qr_url_reason: FetchReason = FetchReason.GUARD_BLOCKED,
    cfg: Config | None = None,
) -> Handler:
    """Build the fetch handler for the chain ``[qr_url, qr_link, manual]``, with a fake of each."""
    registry = {"qr_url": FakeFetcher(qr_url_reason), "qr_link": qr_link}
    return make_fetch_handler(pool, cfg or _link_config(), _directory(), {FLOW: registry}, data_dir)


class FollowingFetcher(FakeFetcher):
    """An ok ``qr_link`` that says it followed the receipt's own link, with a learnable template.

    The bot wrote that link; ``whole`` says whether every value of it, or one is kept as read (D256).
    """

    def __init__(self, *, whole: bool) -> None:
        super().__init__(FetchReason.OK, ("pdf",))
        self._whole = whole

    async def fetch(self, invoice: FetchInvoice, out_dir: Path) -> FetchResult:
        result = await super().fetch(invoice, out_dir)
        link = urlsplit(QR_LINK)
        params = (
            LinkParam(name="doc_serie", fmt=LinkFormat.SERIE),
            LinkParam(name="doc_number", fmt=LinkFormat.NUMERO_8),
            *(() if self._whole else (LinkParam(name="empresa", literal="7"),)),
        )
        template = LinkTemplate(base=f"{link.scheme}://{link.netloc}{link.path}", params=params)
        followed = FollowedLink(host=link.netloc, template=template, written=True)
        return dataclasses.replace(result, link=followed)


@pytest_asyncio.fixture(loop_scope="session")
async def _no_learned_links(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> AsyncIterator[None]:
    """Start a test from no learned link and nothing queued for GitHub, so its proofs are its own."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM learned_links")
        await conn.execute("DELETE FROM outbox WHERE channel = 'github'")
    yield


async def _github_rows(conn: AsyncConnection[Any]) -> list[tuple[str, str]]:
    """Return ``(repo, op)`` of each outbox row for GitHub, oldest first."""
    cur = await conn.execute(
        """SELECT "to", payload_json->>'op' FROM outbox WHERE channel = 'github' ORDER BY id"""
    )
    return [(str(repo), str(op)) for repo, op in await cur.fetchall()]


def _admin_count() -> int:
    return len([profile for profile in _config().profiles.values() if profile.admin])


async def test_qr_link_is_not_tried_without_sunat_code_1(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """D254, BR-F31: with no SUNAT answer qr_link is left out, and the blocked link goes to the admins."""
    invoice_id = await _link_invoice(db_pool, sunat_code=None)
    qr_link = FakeFetcher(FetchReason.OK, ("pdf",))
    caplog.set_level(logging.INFO, logger="invoicebot.pipeline.fetch")

    await _drain(db_pool, _link_handler(db_pool, tmp_path, qr_link), invoice_id)

    async with db_pool.connection() as conn:
        attempts = await _attempts(conn, invoice_id)
        alerts = await _link_alerts(conn, invoice_id)
    assert qr_link.calls == 0
    assert [attempt[0] for attempt in attempts] == ["qr_url"]
    assert [record.__dict__["qr_link_gated"] for record in caplog.records if record.msg == "step done"] == [
        None,
        None,
    ]
    assert len(alerts) == _admin_count()


async def test_blocked_qr_link_waits_for_qr_link(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D254, BR-F31: with SUNAT code 1 a blocked qr_url sends no notice: qr_link takes the link next."""
    invoice_id = await _link_invoice(db_pool)
    handler = _link_handler(db_pool, tmp_path, FakeFetcher(FetchReason.OK, ("pdf",)))

    await handler(_job(invoice_id))

    async with db_pool.connection() as conn:
        assert await _link_alerts(conn, invoice_id) == []
        assert (await _invoice(conn, invoice_id))[0] == "FETCHING_DOCS"


async def test_qr_link_that_finds_the_files_sends_no_link_notice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D254, BR-F31: a link qr_link followed to the files is not reported."""
    invoice_id = await _link_invoice(db_pool)
    qr_link = FakeFetcher(FetchReason.OK, ("pdf",))

    await _drain(db_pool, _link_handler(db_pool, tmp_path, qr_link), invoice_id)

    async with db_pool.connection() as conn:
        assert (await _invoice(conn, invoice_id))[0] == "DELIVERING"
        assert await _link_alerts(conn, invoice_id) == []
    assert qr_link.calls == 1


@pytest.mark.usefixtures("_no_learned_links")
@pytest.mark.parametrize("github_enabled", [True, False])
async def test_followed_link_approved_by_its_second_receipt_is_queued_for_the_ops_repo(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, github_enabled: bool
) -> None:
    """R-5.11, D255: the second receipt's fetch queues the approved link for the ops repo, if GitHub is on."""
    cfg = _link_config(github_enabled=github_enabled)
    handler = _link_handler(db_pool, tmp_path, FollowingFetcher(whole=False), cfg=cfg)
    first = await _link_invoice(db_pool)
    second = await _link_invoice(db_pool, numero="15161")

    await _drain(db_pool, handler, first)
    async with db_pool.connection() as conn:
        after_first = await _github_rows(conn)
    await _drain(db_pool, handler, second)

    async with db_pool.connection() as conn:
        assert (await _invoice(conn, second))[0] == "DELIVERING"
        queued = await _github_rows(conn)
    assert after_first == []
    assert queued == ([(cfg.gaps.github.repo, "learned_link")] if github_enabled else [])


async def _inserted_by(conn: AsyncConnection[Any], query: LiteralString, *args: object) -> set[str]:
    """Return the id of the transaction that inserted each row ``query`` selects, as ``xmin`` gives it."""
    cur = await conn.execute(query, args)
    return {str(row[0]) for row in await cur.fetchall()}


@pytest.mark.usefixtures("_no_learned_links")
async def test_followed_link_the_bot_wrote_whole_is_approved_and_queued_with_the_files(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D256, R-5.11: the fetch whose qr_link followed the receipt's own link, written whole, approves
    the link and queues its issue in the transaction that stores the files."""
    cfg = _link_config()
    invoice_id = await _link_invoice(db_pool)

    await _drain(db_pool, _link_handler(db_pool, tmp_path, FollowingFetcher(whole=True), cfg=cfg), invoice_id)

    async with db_pool.connection() as conn:
        assert (await _invoice(conn, invoice_id))[0] == "DELIVERING"
        row = await learned_links.get(conn, int(STORE_RUC))
        queued = await _github_rows(conn)
        files = await _inserted_by(conn, "SELECT xmin::text FROM files WHERE invoice_id = %s", invoice_id)
        link = await _inserted_by(conn, "SELECT xmin::text FROM learned_links")
        issue = await _inserted_by(conn, "SELECT xmin::text FROM outbox WHERE channel = 'github'")
    assert row is not None
    assert (row.state, row.proofs) == (learned_links.APPROVED, 1)
    assert queued == [(cfg.gaps.github.repo, "learned_link")]
    assert len(files) == 1
    assert files == link == issue


@pytest.mark.parametrize("reason", [FetchReason.NOT_FOUND, FetchReason.NO_URL])
async def test_qr_link_that_finds_nothing_sends_the_link_notice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, reason: FetchReason
) -> None:
    """D254, BR-F31: a link that qr_url did not follow and qr_link got nothing from reaches each admin."""
    invoice_id = await _link_invoice(db_pool)

    await _drain(db_pool, _link_handler(db_pool, tmp_path, FakeFetcher(reason)), invoice_id)

    async with db_pool.connection() as conn:
        alerts = await _link_alerts(conn, invoice_id)
    assert len(alerts) == _admin_count()
    assert alerts[0].endswith(f"#{invoice_id}: {QR_LINK}")


async def test_qr_link_technical_retry_reports_the_link_only_at_the_end(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D254, D167, BR-F31: a technical qr_link is retried without a notice; its second failure sends it."""
    invoice_id = await _link_invoice(db_pool)
    qr_link = FakeFetcher(FetchReason.TECHNICAL)
    handler = _link_handler(db_pool, tmp_path, qr_link)
    await handler(_job(invoice_id))

    async with db_pool.connection() as conn:
        first_job = await _latest_fetch_job_id(conn, invoice_id)
    await handler(_job(invoice_id, first_job))
    async with db_pool.connection() as conn:
        after_first = await _link_alerts(conn, invoice_id)
        retry_job = await _latest_fetch_job_id(conn, invoice_id)
    await handler(_job(invoice_id, retry_job))

    async with db_pool.connection() as conn:
        after_second = await _link_alerts(conn, invoice_id)
    assert qr_link.calls == 2
    assert after_first == []
    assert len(after_second) == _admin_count()


@pytest.mark.parametrize(
    ("link", "qr_url_reason"),
    [(None, FetchReason.NO_URL), (QR_LINK, FetchReason.NOT_FOUND)],
    ids=["no link", "qr_url followed the link"],
)
async def test_qr_link_failure_without_a_blocked_qr_url_sends_no_notice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    link: str | None,
    qr_url_reason: FetchReason,
) -> None:
    """D254, BR-F31: a qr_link that ends without files is not reported unless qr_url was blocked."""
    invoice_id = await _link_invoice(db_pool, link=link)
    qr_link = FakeFetcher(FetchReason.NO_URL)

    await _drain(db_pool, _link_handler(db_pool, tmp_path, qr_link, qr_url_reason), invoice_id)

    async with db_pool.connection() as conn:
        assert await _link_alerts(conn, invoice_id) == []
        assert (await _invoice(conn, invoice_id))[0] == "MANUAL_REQUIRED"
    assert qr_link.calls == 1


def _link_first_handler(
    pool: AsyncConnectionPool[AsyncConnection[Any]], data_dir: Path, qr_link: Fetcher, qr_url: Fetcher
) -> Handler:
    """Build the fetch handler for the chain ``[qr_link, qr_url, manual]``, with the given fakes."""
    cfg = _config(("qr_link", "qr_url", "manual"), required_docs=("pdf",))
    registry = {"qr_link": qr_link, "qr_url": qr_url}
    return make_fetch_handler(pool, cfg, _directory(), {FLOW: registry}, data_dir)


async def test_qr_url_blocked_after_a_qr_link_that_found_nothing_sends_the_link_notice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D254, BR-F31: in a flow that lists qr_link first, a qr_url blocked after it reports the link once."""
    invoice_id = await _link_invoice(db_pool)
    qr_link, qr_url = FakeFetcher(FetchReason.NOT_FOUND), FakeFetcher(FetchReason.GUARD_BLOCKED)

    await _drain(db_pool, _link_first_handler(db_pool, tmp_path, qr_link, qr_url), invoice_id)

    async with db_pool.connection() as conn:
        alerts = await _link_alerts(conn, invoice_id)
    assert (qr_link.calls, qr_url.calls) == (1, 1)
    assert len(alerts) == _admin_count()
    assert alerts[0].endswith(f"#{invoice_id}: {QR_LINK}")


async def test_qr_url_not_blocked_after_qr_link_sends_no_link_notice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D254, BR-F31: in a flow that lists qr_link first, a qr_url that was not blocked reports no link."""
    invoice_id = await _link_invoice(db_pool)
    qr_link, qr_url = FakeFetcher(FetchReason.NOT_FOUND), FakeFetcher(FetchReason.NOT_FOUND)

    await _drain(db_pool, _link_first_handler(db_pool, tmp_path, qr_link, qr_url), invoice_id)

    async with db_pool.connection() as conn:
        assert await _link_alerts(conn, invoice_id) == []
    assert (qr_link.calls, qr_url.calls) == (1, 1)


async def test_qr_link_first_that_finds_the_files_sends_no_link_notice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D254, BR-F31: in a flow that lists qr_link first, its files end the chain: qr_url never runs."""
    invoice_id = await _link_invoice(db_pool)
    qr_link, qr_url = FakeFetcher(FetchReason.OK, ("pdf",)), FakeFetcher(FetchReason.GUARD_BLOCKED)

    await _drain(db_pool, _link_first_handler(db_pool, tmp_path, qr_link, qr_url), invoice_id)

    async with db_pool.connection() as conn:
        assert (await _invoice(conn, invoice_id))[0] == "DELIVERING"
        assert await _link_alerts(conn, invoice_id) == []
    assert (qr_link.calls, qr_url.calls) == (1, 0)


async def test_qr_link_xml_does_not_confirm_the_reading(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D254, D202: an XML qr_link found on a host nobody approved is filed, and the reading stays as read."""
    profile = f"u-{uuid4().hex[:8]}"
    reading = dataclasses.replace(_with_serie_at(0.43), document_url=QR_LINK)
    invoice_id = await _fetching_invoice(db_pool, profile, reading=reading)
    await _sunat_says(db_pool, invoice_id, 1)
    cfg = _config(("qr_url", "qr_link", "manual"), required_docs=("pdf", "xml"))
    registry = {
        "qr_url": FakeFetcher(FetchReason.GUARD_BLOCKED),
        "qr_link": FakeFetcher(FetchReason.OK, ("pdf", "xml")),
    }
    handler = make_fetch_handler(db_pool, cfg, _directory(), {FLOW: registry}, tmp_path)

    await _drain(db_pool, handler, invoice_id)

    async with db_pool.connection() as conn:
        stored, outbox = await load_reading(conn, invoice_id), await _outbox(conn, profile)
    assert stored == reading
    first = MESSAGES["BR-F16"].split("\n")[0]
    assert outbox == [(first.format(docs_desc="el PDF y el XML"), "BR-F16")]


PORTAL_GAP_FP = f"portal_missing:{STORE_RUC}"
GAP_ISSUE_URL = "https://github.com/owner/mk-invoice-bot-ops/issues/7"


async def _reported_portal_gap(conn: AsyncConnection[Any], *, waiting: int | None = None) -> None:
    """Insert the issuer's reported PORTAL_MISSING gap with an issue, linked to ``waiting`` if given."""
    await conn.execute(
        """
        INSERT INTO gaps (fingerprint, kind, subject, state, raised_at, issue_url)
        VALUES (%s, 'PORTAL_MISSING', %s, 'reported', now(), %s)
        """,
        (PORTAL_GAP_FP, f"RUC {STORE_RUC}", GAP_ISSUE_URL),
    )
    if waiting is not None:
        await conn.execute(
            "INSERT INTO invoice_gaps (invoice_id, fingerprint) VALUES (%s, %s)", (waiting, PORTAL_GAP_FP)
        )


async def _gap_state(conn: AsyncConnection[Any]) -> str:
    """Return the state of the issuer's PORTAL_MISSING gap."""
    cur = await conn.execute("SELECT state FROM gaps WHERE fingerprint = %s", (PORTAL_GAP_FP,))
    row = await cur.fetchone()
    assert row is not None
    return str(row[0])


async def _close_rows(conn: AsyncConnection[Any]) -> list[str]:
    """Return the issue URL of each queued ``close_issue`` row."""
    cur = await conn.execute(
        "SELECT payload_json->>'issue_url' FROM outbox "
        "WHERE channel = 'github' AND payload_json->>'op' = 'close_issue'"
    )
    return [str(row[0]) for row in await cur.fetchall()]


async def _approve_link(conn: AsyncConnection[Any]) -> None:
    """Give the issuer an approved learned link."""
    await conn.execute(
        "INSERT INTO learned_links (ruc_emisor, template, state) VALUES (%s, '{}'::jsonb, 'approved')",
        (int(STORE_RUC),),
    )


@pytest.mark.usefixtures("_no_learned_links")
@pytest.mark.parametrize(("whole", "closed"), [(True, True), (False, False)])
async def test_a_receipt_that_approves_its_link_closes_the_portal_gap(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, whole: bool, closed: bool
) -> None:
    """D257: a link written whole is approved at its first proof and ends the gap; a worked one does not."""
    invoice_id = await _link_invoice(db_pool)
    async with db_pool.connection() as conn:
        await _reported_portal_gap(conn)

    await _drain(db_pool, _link_handler(db_pool, tmp_path, FollowingFetcher(whole=whole)), invoice_id)

    async with db_pool.connection() as conn:
        state = await _gap_state(conn)
        rows = await _close_rows(conn)
    assert (state, rows) == (("closed", [GAP_ISSUE_URL]) if closed else ("reported", []))


@pytest.mark.usefixtures("_no_learned_links")
async def test_a_receipt_with_no_link_of_its_own_served_by_an_approved_link_closes_the_gap(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D257: qr_link gives no link here, yet the issuer's approved link served it, so its gap closes.

    Another invoice of the issuer waits in MANUAL_REQUIRED under the gap and is not sent back.
    """
    invoice_id = await _link_invoice(db_pool, link=None)
    waiting = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}")
    async with db_pool.connection() as conn, conn.transaction():
        await set_state(conn, waiting, "MANUAL_REQUIRED", rule_id="BR-F07")
        await _approve_link(conn)
        await _reported_portal_gap(conn, waiting=waiting)

    handler = _link_handler(db_pool, tmp_path, FakeFetcher(FetchReason.OK, ("pdf",)), FetchReason.NO_URL)
    await _drain(db_pool, handler, invoice_id)

    async with db_pool.connection() as conn:
        state = await _gap_state(conn)
        rows = await _close_rows(conn)
        waiting_state, waiting_rule, _flow = await _invoice(conn, waiting)
        cur = await conn.execute("SELECT count(*) FROM outbox WHERE payload_json->>'rule_id' = 'BR-F12'")
        sent_back = await cur.fetchone()
        await conn.execute("DELETE FROM invoice_gaps WHERE invoice_id = %s", (waiting,))
    assert (state, rows) == ("closed", [GAP_ISSUE_URL])
    assert (waiting_state, waiting_rule) == ("MANUAL_REQUIRED", "BR-F07")
    assert sent_back == (0,)


@pytest.mark.usefixtures("_no_learned_links")
async def test_a_receipt_from_the_portal_fetcher_leaves_the_portal_gap_open(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D257: only a qr_link receipt closes the gap, even when the issuer's link is approved."""
    invoice_id = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}")
    async with db_pool.connection() as conn:
        await _approve_link(conn)
        await _reported_portal_gap(conn)

    await _drain(db_pool, _handler(db_pool, FakeFetcher(FetchReason.OK), tmp_path), invoice_id)

    async with db_pool.connection() as conn:
        assert (await _invoice(conn, invoice_id))[0] == "DELIVERING"
        assert await _gap_state(conn) == "reported"
        assert await _close_rows(conn) == []


def _unknown_store_handler(
    pool: AsyncConnectionPool[AsyncConnection[Any]], data_dir: Path, inbox: Fetcher, perunio: Fetcher
) -> Handler:
    """Build the fetch handler for ``[portal_registry, email_inbox, perunio, manual]``, no portal known."""
    cfg = _config(("portal_registry", "email_inbox", "perunio", "manual"), required_docs=("pdf",))
    registry = {
        "portal_registry": FakeFetcher(FetchReason.NO_PORTAL),
        "email_inbox": inbox,
        "perunio": perunio,
    }
    return make_fetch_handler(pool, cfg, _directory(), {FLOW: registry}, data_dir)


async def test_unknown_store_asks_perunio_before_the_mailbox_and_keeps_its_gap_open(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D259, BR-F02: no portal and code 1 asks Perunio first; the gap and the teach question stay."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading=_reading_for(UNKNOWN_RUC))
    await _sunat_says(db_pool, invoice_id, 1)
    inbox = FakeFetcher(FetchReason.NOT_FOUND_YET)
    perunio = FakeFetcher(FetchReason.OK, kinds=("pdf",))

    await _drain(db_pool, _unknown_store_handler(db_pool, tmp_path, inbox, perunio), invoice_id)

    async with db_pool.connection() as conn:
        attempts = await _attempts(conn, invoice_id)
        state = (await _invoice(conn, invoice_id))[0]
        gaps = await _gaps(conn)
        gap_rows = await (await conn.execute("SELECT state, count FROM gaps")).fetchall()
        outbox = await _outbox(conn, profile_id)
    assert [(attempt[0], attempt[3]) for attempt in attempts] == [
        ("portal_registry", "no_portal"),
        ("perunio", "ok"),
    ]
    assert inbox.calls == 0
    assert state == "DELIVERING"
    assert gaps == [(f"portal_missing:{UNKNOWN_RUC}", "PORTAL_MISSING")]
    assert gap_rows == [("open", 1)]
    assert "BR-F02" in [rule_id for _text, rule_id in outbox]


async def test_unknown_store_with_a_taught_link_keeps_the_mailbox_before_perunio(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D259, D260: a taught link is not the unknown-store case; the mailbox looks first, then Perunio."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading=_reading_for(UNKNOWN_RUC))
    await _teach_link(db_pool, UNKNOWN_RUC, profile_id, "proposed")
    await _sunat_says(db_pool, invoice_id, 1)
    inbox = FakeFetcher(FetchReason.NOT_FOUND_YET)
    perunio = FakeFetcher(FetchReason.OK, kinds=("pdf",))

    await _unknown_store_handler(db_pool, tmp_path, inbox, perunio)(_job(invoice_id))
    async with db_pool.connection() as conn:
        job_id = await _latest_fetch_job_id(conn, invoice_id)
    await _unknown_store_handler(db_pool, tmp_path, inbox, perunio)(_job(invoice_id, job_id))
    async with db_pool.connection() as conn:
        job_id = await _latest_fetch_job_id(conn, invoice_id)
    await _unknown_store_handler(db_pool, tmp_path, inbox, perunio)(_job(invoice_id, job_id))

    async with db_pool.connection() as conn:
        attempts = await _attempts(conn, invoice_id)
    assert [attempt[0] for attempt in attempts] == ["portal_registry", "email_inbox", "perunio"]
    assert perunio.calls == 1


async def test_known_store_is_not_asked_to_teach_after_perunio(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D259, BR-F02: a store whose lookup found a portal gets no teach question when Perunio files it."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id)
    await _sunat_says(db_pool, invoice_id, 1)
    cfg = _config(("portal_registry", "perunio", "manual"), required_docs=("pdf",))
    registry = {
        "portal_registry": FakeFetcher(FetchReason.NOT_FOUND_YET),
        "perunio": FakeFetcher(FetchReason.OK, kinds=("pdf",)),
    }
    handler = make_fetch_handler(db_pool, cfg, _directory(), {FLOW: registry}, tmp_path)
    await handler(_job(invoice_id))
    async with db_pool.connection() as conn:
        job_id = await _latest_fetch_job_id(conn, invoice_id)
    await handler(_job(invoice_id, job_id))

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
        gaps = await _gaps(conn)
    assert "BR-F02" not in [rule_id for _text, rule_id in outbox]
    assert gaps == []


async def test_unknown_store_whose_perunio_fails_asks_once_and_counts_the_gap_once(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D259, BR-F02: Perunio finds no file, the chain ends in BR-F07: one question, one sighting."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading=_reading_for(UNKNOWN_RUC))
    await _sunat_says(db_pool, invoice_id, 1)
    inbox = FakeFetcher(FetchReason.NOT_FOUND)
    perunio = FakeFetcher(FetchReason.NOT_FOUND)

    await _drain(db_pool, _unknown_store_handler(db_pool, tmp_path, inbox, perunio), invoice_id)

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
        gap_rows = await (await conn.execute("SELECT count FROM gaps")).fetchall()
        state = (await _invoice(conn, invoice_id))[0]
    assert state == "MANUAL_REQUIRED"
    assert [rule_id for _text, rule_id in outbox].count("BR-F02") == 1
    assert gap_rows == [(1,)]


async def test_mailbox_waits_after_one_look_and_perunio_tries_at_once_then_the_wait_goes_on(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D260: the mailbox's first wait queues Perunio at once; with no file, the wait resumes later."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading=_reading_for(UNKNOWN_RUC))
    await _teach_link(db_pool, UNKNOWN_RUC, profile_id, "proposed")
    await _sunat_says(db_pool, invoice_id, 1)
    inbox = FakeFetcher(FetchReason.NOT_FOUND_YET)
    perunio = FakeFetcher(FetchReason.NOT_FOUND)
    handler = _unknown_store_handler(db_pool, tmp_path, inbox, perunio)

    await handler(_job(invoice_id))
    async with db_pool.connection() as conn:
        job_id = await _latest_fetch_job_id(conn, invoice_id)
    await handler(_job(invoice_id, job_id))
    async with db_pool.connection() as conn:
        held_back = "BR-F13" not in [rule_id for _text, rule_id in await _outbox(conn, profile_id)]
        job_id = await _latest_fetch_job_id(conn, invoice_id)
        soon = await (
            await conn.execute("SELECT run_after <= now() FROM jobs WHERE id = %s", (job_id,))
        ).fetchone()
    await handler(_job(invoice_id, job_id))
    async with db_pool.connection() as conn:
        job_id = await _latest_fetch_job_id(conn, invoice_id)
        later = await (
            await conn.execute("SELECT run_after > now() FROM jobs WHERE id = %s", (job_id,))
        ).fetchone()
        attempts = await _attempts(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)

    assert held_back
    assert soon == (True,)
    assert later == (True,)
    assert "BR-F13" in [rule_id for _text, rule_id in outbox]
    assert [(attempt[0], attempt[3]) for attempt in attempts] == [
        ("portal_registry", "no_portal"),
        ("email_inbox", "not_found_yet"),
        ("perunio", "not_found"),
    ]


async def _flow_a_br_f13(
    pool: AsyncConnectionPool[AsyncConnection[Any]], data_dir: Path, perunio: FetchReason
) -> tuple[int, str, str, list[list[str]]]:
    """Run a flow A receipt (photo, PDF needed) whose Perunio try ends as given, then waits on the inbox."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(pool, profile_id, reading=_reading_for(UNKNOWN_RUC))
    await _sunat_says(pool, invoice_id, 1)
    registry: dict[str, Fetcher] = {
        "portal_registry": FakeFetcher(FetchReason.NO_PORTAL),
        "perunio": FakeFetcher(perunio, kinds=("pdf",)),
        "email_inbox": FakeFetcher(FetchReason.NOT_FOUND_YET),
    }
    directory = _directory()
    cfg = _config(("portal_registry", "perunio", "email_inbox"))
    handler = make_fetch_handler(
        pool,
        cfg,
        directory,
        {FLOW: registry},
        data_dir,
        FetchOptions(
            schedules={EMAIL_INBOX_FETCHER: _inbox_schedule, PORTAL_FETCHER: _portal_schedule(directory)}
        ),
    )
    await _drain(pool, handler, invoice_id)
    async with pool.connection() as conn:
        rows = [row for row in await _outbox(conn, profile_id) if row[1] == RULE_DOCS_NEEDED]
        buttons = await _outbox_buttons(conn, profile_id)
    assert len(rows) == 1
    return invoice_id, profile_id, rows[0][0], buttons


async def test_br_f13_offers_a_perunio_press_when_its_try_ended_unconfirmed(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S5: flow A's first notice carries the retry line and [Probar con Perunio] after a `missing_docs`."""
    invoice_id, _profile, text, buttons = await _flow_a_br_f13(db_pool, tmp_path, FetchReason.MISSING_DOCS)

    assert PERUNIO_RETRY_LINE in text
    assert buttons == [
        [
            f"{invoice_id}:{TEACH_PORTAL_ACTION}",
            f"{invoice_id}:{SEND_PDF_ACTION}",
            f"/perunio {invoice_id}",
            f"{invoice_id}:{LATER_ACTION}",
        ]
    ]


async def test_br_f13_has_no_perunio_press_after_another_perunio_answer(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S5: a Perunio `not_found` is not an unconfirmed try: BR-F13 stays as it was."""
    invoice_id, _profile, text, buttons = await _flow_a_br_f13(db_pool, tmp_path, FetchReason.NOT_FOUND)

    assert PERUNIO_RETRY_LINE not in text
    assert buttons == [
        [
            f"{invoice_id}:{TEACH_PORTAL_ACTION}",
            f"{invoice_id}:{SEND_PDF_ACTION}",
            f"{invoice_id}:{LATER_ACTION}",
        ]
    ]


async def test_a_retry_round_leaves_perunio_out_after_an_unconfirmed_try_and_keeps_the_press(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S5: [Reintentar] or /reprocesar never pays Perunio again unsaid; BR-F07 still offers the press."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading=_reading_for(UNKNOWN_RUC))
    await _sunat_says(db_pool, invoice_id, 1)
    async with db_pool.connection() as conn, conn.transaction():
        await record_attempt(conn, invoice_id, "perunio", None, "missing_docs", 1)
    async with db_pool.connection() as conn, conn.transaction():
        await start_fetch_round(conn, invoice_id)
    perunio = FakeFetcher(FetchReason.OK, kinds=("pdf",))
    registry: dict[str, Fetcher] = {"portal_registry": FakeFetcher(FetchReason.NO_PORTAL), "perunio": perunio}
    cfg = _config(("portal_registry", "perunio"))
    await _drain(
        db_pool, make_fetch_handler(db_pool, cfg, _directory(), {FLOW: registry}, tmp_path), invoice_id
    )

    assert perunio.calls == 0
    async with db_pool.connection() as conn:
        rows = [row for row in await _outbox(conn, profile_id) if row[1] == "BR-F07"]
        buttons = await _outbox_buttons(conn, profile_id)
    assert len(rows) == 1
    assert PERUNIO_RETRY_LINE in rows[0][0]
    assert ["/reprocesar", "/perunio", "/cancelar"] in [
        [button.split(" ")[0] for button in row] for row in buttons
    ]


# --- Review follow-ups of the Perunio retry press (R-S5) ---

#: Flow A's chain, in the order the example config lists it.
_FLOW_A_FETCHERS = ("qr_url", "portal_registry", "qr_link", "email_inbox", "perunio")


def _inbound(profile_id: str, text: str) -> InboundMessage:
    """Build a text message from the sender."""
    return InboundMessage(
        channel="whatsapp",
        external_id=f"ext-{uuid4().hex}",
        profile_id=profile_id,
        sender_role="owner",
        text=text,
        attachments=[],
        received_at=datetime.now(UTC),
    )


async def _press_perunio(
    pool: AsyncConnectionPool[AsyncConnection[Any]], profile_id: str, invoice_id: int
) -> None:
    """Send ``/perunio <id>`` through the real intake, as the sender's press does."""
    msg = _inbound(profile_id, f"/perunio {invoice_id}")
    media = MediaMaxBytes(image=MEGABYTE, pdf=MEGABYTE, xml=MEGABYTE, zip=MEGABYTE)
    async with pool.connection() as conn:
        await handle_inbound(
            conn,
            msg,
            max_queued_per_sender=10,
            media_max_bytes=media,
            timezone="America/Lima",
            roles=IntakeRoles(
                reprocess_min_interval_s=0, field_ask=field_ask_setup(_config(required_docs=("pdf",)))
            ),
        )


def _flow_a_registry(perunio: FakeFetcher) -> dict[str, FakeFetcher]:
    """Flow A's five fetchers, each a fake that finds nothing, except ``perunio``."""
    return {
        "qr_url": FakeFetcher(FetchReason.NO_URL),
        "portal_registry": FakeFetcher(FetchReason.NO_PORTAL),
        "qr_link": FakeFetcher(FetchReason.NO_URL),
        "email_inbox": FakeFetcher(FetchReason.NOT_FOUND_YET),
        "perunio": perunio,
    }


@pytest.mark.parametrize("second", [FetchReason.OK, FetchReason.MISSING_DOCS], ids=["ok", "missing-docs"])
async def test_a_perunio_press_in_flow_a_asks_perunio_once_and_the_old_mailbox_job_does_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, second: FetchReason
) -> None:
    """R-S5, BR-F13, BR-F32: press, new job, then the delayed mailbox job: only Perunio runs, once."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading=_reading_for(UNKNOWN_RUC))
    await _sunat_says(db_pool, invoice_id, 1)
    perunio = FakeFetcher(FetchReason.MISSING_DOCS, kinds=("pdf",))
    registry = _flow_a_registry(perunio)
    directory = _directory()
    options = FetchOptions(
        schedules={EMAIL_INBOX_FETCHER: _inbox_schedule, PORTAL_FETCHER: _portal_schedule(directory)}
    )
    handler = make_fetch_handler(
        db_pool,
        _config(_FLOW_A_FETCHERS, required_docs=("pdf",)),
        directory,
        {FLOW: dict(registry)},
        tmp_path,
        options,
    )
    job_id = 1
    for _ in range(5):  # the first round, until BR-F13 went out and the mailbox job waits
        await handler(_job(invoice_id, job_id))
        async with db_pool.connection() as conn:
            job_id = await _latest_fetch_job_id(conn, invoice_id)
            if RULE_DOCS_NEEDED in [rule for _text, rule in await _outbox(conn, profile_id)]:
                break
    delayed_mailbox_job = job_id
    first_round = {name: fetcher.calls for name, fetcher in registry.items()}
    assert perunio.calls == 1

    perunio.reason = second
    await _press_perunio(db_pool, profile_id, invoice_id)
    async with db_pool.connection() as conn:
        press_job = await _latest_fetch_job_id(conn, invoice_id)
    assert press_job > delayed_mailbox_job
    await handler(_job(invoice_id, press_job))
    await handler(_job(invoice_id, delayed_mailbox_job))
    async with db_pool.connection() as conn:
        follow_up = await _latest_fetch_job_id(conn, invoice_id)
    await _drain(db_pool, handler, invoice_id, follow_up)  # a `missing_docs` ends in BR-F07 on the next job

    ran = {name: fetcher.calls - first_round[name] for name, fetcher in registry.items()}
    assert ran == {name: int(name == "perunio") for name in registry}
    async with db_pool.connection() as conn:
        state, rule, _text = await _invoice(conn, invoice_id)
        data = await load_flow_data(conn, invoice_id)
        buttons = await _outbox_buttons(conn, profile_id)
        rows = await _outbox(conn, profile_id)
        deliver = await _deliver_jobs(conn, invoice_id)
    assert data[PERUNIO_CHOSEN] is False
    if second is FetchReason.OK:
        assert (state, len(deliver)) == ("DELIVERING", 1)
        return
    assert (state, rule) == ("MANUAL_REQUIRED", "BR-F07")
    assert PERUNIO_RETRY_LINE in next(text for text, rule_id in rows if rule_id == "BR-F07")
    assert ["/reprocesar", "/perunio", "/cancelar"] in [
        [button.split(" ")[0] for button in row] for row in buttons
    ]


class _PressStillCommitting(FakeFetcher):
    """A fetcher during whose call a press is committing: the invoice is locked with a newer job queued."""

    def __init__(self, pool: AsyncConnectionPool[AsyncConnection[Any]], invoice_id: int) -> None:
        super().__init__(FetchReason.OK, kinds=("pdf",))
        self.pool = pool
        self.invoice_id = invoice_id
        self.press: asyncio.Task[None] | None = None

    async def fetch(self, invoice: FetchInvoice, out_dir: Path) -> FetchResult:
        queued = asyncio.Event()
        self.press = asyncio.create_task(self._press(queued))
        await queued.wait()
        return await super().fetch(invoice, out_dir)

    async def _press(self, queued: asyncio.Event) -> None:
        async with self.pool.connection() as conn, conn.transaction():
            await lock_invoice(conn, self.invoice_id)
            await enqueue(conn, self.invoice_id, FETCH_STEP)
            queued.set()
            await asyncio.sleep(0.5)  # the press is still committing when the run reaches its own write


async def test_a_run_waits_for_a_press_that_is_still_committing_and_writes_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S5: a press that queued a newer job and is still committing supersedes the run; nothing is stored."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading=_reading_for(UNKNOWN_RUC))
    async with db_pool.connection() as conn, conn.transaction():
        old_job = await enqueue(conn, invoice_id, FETCH_STEP)
    fetcher = _PressStillCommitting(db_pool, invoice_id)
    handler = make_fetch_handler(
        db_pool,
        _config(("portal_registry",), required_docs=("pdf",)),
        _directory(),
        {FLOW: {"portal_registry": fetcher}},
        tmp_path,
    )

    await handler(_job(invoice_id, old_job))
    assert fetcher.press is not None
    await fetcher.press

    async with db_pool.connection() as conn:
        assert (await _invoice(conn, invoice_id))[0] == "FETCHING_DOCS"
        assert await _attempts(conn, invoice_id) == []
        assert await _deliver_jobs(conn, invoice_id) == []


class _PressCommittedDuringCall(FakeFetcher):
    """A fake that ends in ``reason`` after a press committed a newer chosen round meanwhile."""

    def __init__(
        self,
        pool: AsyncConnectionPool[AsyncConnection[Any]],
        invoice_id: int,
        reason: FetchReason = FetchReason.MISSING_DOCS,
    ) -> None:
        super().__init__(reason, kinds=("pdf",))
        self.pool = pool
        self.invoice_id = invoice_id

    async def fetch(self, invoice: FetchInvoice, out_dir: Path) -> FetchResult:
        async with self.pool.connection() as conn, conn.transaction():
            await merge_flow_data(conn, self.invoice_id, {PERUNIO_CHOSEN: True})
            await start_fetch_round(conn, self.invoice_id)
            await enqueue(conn, self.invoice_id, FETCH_STEP)
        return await super().fetch(invoice, out_dir)


async def test_a_perunio_call_whose_job_was_superseded_still_records_its_missing_docs(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S5: the call was paid, so its `missing_docs` is recorded and the chosen round pays no second call."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading=_reading_for(UNKNOWN_RUC))
    await _sunat_says(db_pool, invoice_id, 1)
    perunio = _PressCommittedDuringCall(db_pool, invoice_id)
    registry: dict[str, Fetcher] = {"portal_registry": FakeFetcher(FetchReason.NO_PORTAL), "perunio": perunio}
    handler = make_fetch_handler(
        db_pool,
        _config(("portal_registry", "perunio"), required_docs=("pdf",)),
        _directory(),
        {FLOW: registry},
        tmp_path,
    )
    await handler(_job(invoice_id))
    async with db_pool.connection() as conn:
        perunio_job = await _latest_fetch_job_id(conn, invoice_id)
    await handler(_job(invoice_id, perunio_job))
    async with db_pool.connection() as conn:
        press_job = await _latest_fetch_job_id(conn, invoice_id)
        recorded = [attempt[0::3] for attempt in await _attempts(conn, invoice_id)]
    assert press_job > perunio_job
    assert ("perunio", "missing_docs") in recorded

    await _drain(db_pool, handler, invoice_id, press_job)

    assert perunio.calls == 1


async def test_a_perunio_call_whose_commit_failed_keeps_its_try_so_the_retry_pays_no_second_call(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-S5, D261: a paid `missing_docs` whose commit fails is kept; the retry pays no second call."""
    invoice_id = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}", reading=_reading_for(UNKNOWN_RUC))
    await _sunat_says(db_pool, invoice_id, 1)
    async with db_pool.connection() as conn, conn.transaction():
        await merge_flow_data(conn, invoice_id, {PERUNIO_CHOSEN: True})
        await start_fetch_round(conn, invoice_id)
    perunio = FakeFetcher(FetchReason.MISSING_DOCS, kinds=("pdf",))
    portal = FakeFetcher(FetchReason.NO_PORTAL)
    registry: dict[str, Fetcher] = {"portal_registry": portal, "perunio": perunio}
    handler = make_fetch_handler(
        db_pool,
        _config(("portal_registry", "perunio"), required_docs=("pdf",)),
        _directory(),
        {FLOW: registry},
        tmp_path,
    )

    async def failing_record_run(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("the commit failed")

    real_record_run = fetch_module._record_run
    monkeypatch.setattr(fetch_module, "_record_run", failing_record_run)
    with pytest.raises(RuntimeError, match="the commit failed"):
        await handler(_job(invoice_id))
    monkeypatch.setattr(fetch_module, "_record_run", real_record_run)

    async with db_pool.connection() as conn:
        kept = [attempt[0::3] for attempt in await _attempts(conn, invoice_id)]
        data = await load_flow_data(conn, invoice_id)
    assert kept == [("perunio", "missing_docs")]
    assert data[PERUNIO_CHOSEN] is False

    await _drain(db_pool, handler, invoice_id)

    assert perunio.calls == 1


async def _chosen_perunio_ok_with_a_failed_commit(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    keep_works: bool,
) -> tuple[Any, FakeSunat, Any, int, str]:
    """Run a chosen round whose Perunio `ok` commit fails; return what the retry needs."""
    invoice_id = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}")
    await _sunat_says(db_pool, invoice_id, 1)
    async with db_pool.connection() as conn, conn.transaction():
        await merge_flow_data(conn, invoice_id, {PERUNIO_CHOSEN: True})
        await start_fetch_round(conn, invoice_id)
    key = doc_key_text(DocKey(STORE_RUC, "01", SERIE, int(NUMERO), "recibido"))
    fake = FakeSunat({}, {key: {"pdf": b"%PDF-1.4 synthetic"}})
    cfg = _config(("perunio",), required_docs=("pdf",))
    fetcher = PerunioFetcher(fake, frozenset({"pdf"}), cfg.limits.media.max_bytes)
    handler = make_fetch_handler(db_pool, cfg, _directory(), {FLOW: {"perunio": fetcher}}, tmp_path)
    if not keep_works:
        monkeypatch.setattr(perunio_module, "keep_paid", lambda *_args, **_kwargs: False)

    async def failing_record_run(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("the commit failed")

    real_record_run = fetch_module._record_run
    monkeypatch.setattr(fetch_module, "_record_run", failing_record_run)
    with pytest.raises(RuntimeError, match="the commit failed"):
        await handler(_job(invoice_id))
    monkeypatch.setattr(fetch_module, "_record_run", real_record_run)
    return handler, fake, db_pool, invoice_id, key


async def test_a_perunio_ok_whose_commit_failed_with_its_files_kept_pays_no_second_call(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-S5: an `ok` whose commit fails and whose files are kept records no try; the retry reads them free."""
    handler, fake, pool, invoice_id, key = await _chosen_perunio_ok_with_a_failed_commit(
        db_pool, tmp_path, monkeypatch, keep_works=True
    )
    async with pool.connection() as conn:
        assert await _attempts(conn, invoice_id) == []
        assert (await load_flow_data(conn, invoice_id))[PERUNIO_CHOSEN] is True

    await _drain(pool, handler, invoice_id)

    assert fake.calls == [("fetch", key)]
    async with pool.connection() as conn:
        assert [attempt[3] for attempt in await _attempts(conn, invoice_id)] == ["ok"]


async def test_a_chosen_perunio_ok_for_the_xml_only_with_a_failed_commit_is_kept_not_a_try(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-S5, D261: the on-choice fetcher asks the XML only, so a kept XML needs no kept PDF."""
    invoice_id = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}")
    await _store_sent_pdf(db_pool, invoice_id, digital=True)
    await _sunat_says(db_pool, invoice_id, 1)
    async with db_pool.connection() as conn, conn.transaction():
        await merge_flow_data(conn, invoice_id, {PERUNIO_CHOSEN: True})
        await start_fetch_round(conn, invoice_id)
    key = doc_key_text(DocKey(STORE_RUC, "01", SERIE, int(NUMERO), "recibido"))
    fake = FakeSunat({}, {key: {"xml": XML_BYTES}})
    cfg = _config(("portal_registry",), required_docs=("xml",))
    fetcher = PerunioFetcher(fake, frozenset({"xml"}), cfg.limits.media.max_bytes)
    registry: dict[str, Fetcher] = {"portal_registry": FakeFetcher(FetchReason.NO_PORTAL), "perunio": fetcher}
    handler = make_fetch_handler(db_pool, cfg, _directory(), {FLOW: registry}, tmp_path)

    async def failing_record_run(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("the commit failed")

    monkeypatch.setattr(fetch_module, "_record_run", failing_record_run)
    with pytest.raises(RuntimeError, match="the commit failed"):
        await handler(_job(invoice_id))

    async with db_pool.connection() as conn:
        assert await _attempts(conn, invoice_id) == []
        assert (await load_flow_data(conn, invoice_id))[PERUNIO_CHOSEN] is True


async def test_a_perunio_ok_whose_commit_failed_and_whose_keep_failed_is_kept_as_a_try(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-S5: with no kept file the retry would pay again, so the commit failure records `missing_docs`."""
    _handler, fake, pool, invoice_id, key = await _chosen_perunio_ok_with_a_failed_commit(
        db_pool, tmp_path, monkeypatch, keep_works=False
    )
    async with pool.connection() as conn:
        assert [attempt[0::3] for attempt in await _attempts(conn, invoice_id)] == [
            ("perunio", "missing_docs")
        ]
    await _drain(pool, _handler, invoice_id)
    assert fake.calls == [("fetch", key)]


async def test_a_failed_fallback_surfaces_the_original_commit_error(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-S5: when keeping the try fails too, the commit error still surfaces and nothing is written."""
    invoice_id = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}", reading=_reading_for(UNKNOWN_RUC))
    await _sunat_says(db_pool, invoice_id, 1)
    async with db_pool.connection() as conn, conn.transaction():
        await merge_flow_data(conn, invoice_id, {PERUNIO_CHOSEN: True})
        await start_fetch_round(conn, invoice_id)
    perunio = FakeFetcher(FetchReason.MISSING_DOCS, kinds=("pdf",))
    registry: dict[str, Fetcher] = {"portal_registry": FakeFetcher(FetchReason.NO_PORTAL), "perunio": perunio}
    handler = make_fetch_handler(
        db_pool,
        _config(("portal_registry", "perunio"), required_docs=("pdf",)),
        _directory(),
        {FLOW: registry},
        tmp_path,
    )

    async def failing(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("the commit failed")

    async def failing_too(*_args: object, **_kwargs: object) -> None:
        raise ConnectionError("the pool is gone")

    monkeypatch.setattr(fetch_module, "_record_run", failing)
    monkeypatch.setattr(fetch_module, "_record_lost_perunio_try", failing_too)
    with pytest.raises(RuntimeError, match="the commit failed"):
        await handler(_job(invoice_id))

    async with db_pool.connection() as conn:
        assert await _attempts(conn, invoice_id) == []


class _ParkedPerunio(FakeFetcher):
    """A Perunio fake whose call is parked while ``during`` runs: a press commits and its round runs."""

    def __init__(self, reason: FetchReason, during: Callable[[], Awaitable[None]]) -> None:
        super().__init__(reason, kinds=("pdf",))
        self.during = during

    async def fetch(self, invoice: FetchInvoice, out_dir: Path) -> FetchResult:
        await self.during()
        return await super().fetch(invoice, out_dir)


async def _inflight_marker(pool: AsyncConnectionPool[AsyncConnection[Any]], invoice_id: int) -> object:
    async with pool.connection() as conn:
        return (await load_flow_data(conn, invoice_id)).get(PERUNIO_INFLIGHT)


async def test_a_round_started_during_a_perunio_call_leaves_perunio_out(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S5, D268: the new round runs while the old Perunio call is parked: Perunio is called once, in all."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading=_reading_for(UNKNOWN_RUC))
    await _sunat_says(db_pool, invoice_id, 1)
    seen: dict[str, object] = {}

    async def press_and_run_new_round() -> None:
        if "marker" in seen:
            return
        seen["marker"] = await _inflight_marker(db_pool, invoice_id)
        async with db_pool.connection() as conn, conn.transaction():
            await start_fetch_round(conn, invoice_id)
            new_job = await enqueue(conn, invoice_id, FETCH_STEP)
        await _drain(db_pool, handler, invoice_id, new_job)

    perunio = _ParkedPerunio(FetchReason.MISSING_DOCS, press_and_run_new_round)
    registry: dict[str, Fetcher] = {"portal_registry": FakeFetcher(FetchReason.NO_PORTAL), "perunio": perunio}
    handler = make_fetch_handler(
        db_pool,
        _config(("portal_registry", "perunio"), required_docs=("pdf",)),
        _directory(),
        {FLOW: registry},
        tmp_path,
    )
    await handler(_job(invoice_id))
    async with db_pool.connection() as conn:
        perunio_job = await _latest_fetch_job_id(conn, invoice_id)
    await handler(_job(invoice_id, perunio_job))
    async with db_pool.connection() as conn:
        press_job = await _latest_fetch_job_id(conn, invoice_id)
    await _drain(db_pool, handler, invoice_id, press_job)

    assert isinstance(seen["marker"], dict)
    assert perunio.calls == 1
    async with db_pool.connection() as conn:
        recorded = [attempt[0::3] for attempt in await _attempts(conn, invoice_id)]
        state, rule, _text = await _invoice(conn, invoice_id)
        unconfirmed = await perunio_unconfirmed(conn, invoice_id)
    assert ("perunio", "missing_docs") in recorded
    assert (state, rule) == ("MANUAL_REQUIRED", "BR-F07")
    assert unconfirmed, "the next BR-F07 offers the press"
    assert await _inflight_marker(db_pool, invoice_id) is None


@pytest.mark.parametrize("reason", [FetchReason.OK, FetchReason.NOT_FOUND, FetchReason.MISSING_DOCS])
async def test_the_inflight_marker_clears_when_the_perunio_call_ends(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, reason: FetchReason
) -> None:
    """R-S5, D268: the marker is gone after `ok`, after a non-`missing_docs` end and after `missing_docs`."""
    invoice_id = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}", reading=_reading_for(UNKNOWN_RUC))
    await _sunat_says(db_pool, invoice_id, 1)
    perunio = FakeFetcher(reason, kinds=("pdf",))
    registry: dict[str, Fetcher] = {"portal_registry": FakeFetcher(FetchReason.NO_PORTAL), "perunio": perunio}
    handler = make_fetch_handler(
        db_pool,
        _config(("portal_registry", "perunio"), required_docs=("pdf",)),
        _directory(),
        {FLOW: registry},
        tmp_path,
    )
    await _drain(db_pool, handler, invoice_id)

    assert perunio.calls == 1
    assert await _inflight_marker(db_pool, invoice_id) is None


async def test_the_inflight_marker_clears_when_the_job_was_superseded(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S5, D268: a Perunio call whose job a press superseded still clears its own marker."""
    invoice_id = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}", reading=_reading_for(UNKNOWN_RUC))
    await _sunat_says(db_pool, invoice_id, 1)
    perunio = _PressCommittedDuringCall(db_pool, invoice_id)
    registry: dict[str, Fetcher] = {"portal_registry": FakeFetcher(FetchReason.NO_PORTAL), "perunio": perunio}
    handler = make_fetch_handler(
        db_pool,
        _config(("portal_registry", "perunio"), required_docs=("pdf",)),
        _directory(),
        {FLOW: registry},
        tmp_path,
    )
    await handler(_job(invoice_id))
    async with db_pool.connection() as conn:
        perunio_job = await _latest_fetch_job_id(conn, invoice_id)
    await handler(_job(invoice_id, perunio_job))

    assert await _inflight_marker(db_pool, invoice_id) is None


async def test_an_expired_marker_does_not_leave_perunio_out(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S5, D268: a marker past its `until` (a call that raised) blocks nobody."""
    marker = {"job": 999999999, "until": 1.0}
    invoice_id = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}", reading=_reading_for(UNKNOWN_RUC))
    await _sunat_says(db_pool, invoice_id, 1)
    async with db_pool.connection() as conn, conn.transaction():
        await merge_flow_data(conn, invoice_id, {PERUNIO_INFLIGHT: marker})
    perunio = FakeFetcher(FetchReason.OK, kinds=("pdf",))
    registry: dict[str, Fetcher] = {"portal_registry": FakeFetcher(FetchReason.NO_PORTAL), "perunio": perunio}
    handler = make_fetch_handler(
        db_pool,
        _config(("portal_registry", "perunio"), required_docs=("pdf",)),
        _directory(),
        {FLOW: registry},
        tmp_path,
    )
    await _drain(db_pool, handler, invoice_id)

    assert perunio.calls == 1


async def test_a_live_marker_of_another_job_leaves_perunio_out(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S5, D268: another job's unexpired marker drops Perunio from the chain."""
    invoice_id = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}", reading=_reading_for(UNKNOWN_RUC))
    await _sunat_says(db_pool, invoice_id, 1)
    async with db_pool.connection() as conn, conn.transaction():
        await merge_flow_data(
            conn, invoice_id, {PERUNIO_INFLIGHT: {"job": 999999999, "until": time.time() + 600}}
        )
    perunio = FakeFetcher(FetchReason.OK, kinds=("pdf",))
    registry: dict[str, Fetcher] = {"portal_registry": FakeFetcher(FetchReason.NO_PORTAL), "perunio": perunio}
    handler = make_fetch_handler(
        db_pool,
        _config(("portal_registry", "perunio"), required_docs=("pdf",)),
        _directory(),
        {FLOW: registry},
        tmp_path,
    )
    await _drain(db_pool, handler, invoice_id)

    assert perunio.calls == 0


async def test_a_chosen_round_that_found_the_file_spends_the_choice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S5, BR-F33: a chosen round that ends `ok` clears the choice, so no later round runs Perunio alone."""
    _portal, perunio, invoice_id = await _choose_perunio_round(db_pool, tmp_path, chosen=True)

    async with db_pool.connection() as conn:
        data = await load_flow_data(conn, invoice_id)
        flow = _config(("portal_registry",)).flows[FLOW]
        resolved = await with_chosen_perunio(conn, invoice_id, flow)
    assert perunio.calls == 1
    assert data[PERUNIO_CHOSEN] is False
    assert resolved is flow


@pytest.mark.parametrize("later", ["not_found", "timeout", "provider_blocked"])
async def test_a_later_perunio_attempt_does_not_hide_the_missing_docs_try_from_a_new_round(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, later: str
) -> None:
    """R-S5: a try ending otherwise does not make the next round forget the `missing_docs` one."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading=_reading_for(UNKNOWN_RUC))
    await _sunat_says(db_pool, invoice_id, 1)
    async with db_pool.connection() as conn, conn.transaction():
        await record_attempt(conn, invoice_id, "perunio", None, "missing_docs", 1)
    async with db_pool.connection() as conn, conn.transaction():
        await record_attempt(conn, invoice_id, "perunio", None, later, 1)
    async with db_pool.connection() as conn, conn.transaction():
        await start_fetch_round(conn, invoice_id)
    perunio = FakeFetcher(FetchReason.OK, kinds=("pdf",))
    registry: dict[str, Fetcher] = {"portal_registry": FakeFetcher(FetchReason.NO_PORTAL), "perunio": perunio}
    handler = make_fetch_handler(
        db_pool,
        _config(("portal_registry", "perunio"), required_docs=("pdf",)),
        _directory(),
        {FLOW: registry},
        tmp_path,
    )
    await _drain(db_pool, handler, invoice_id)

    assert perunio.calls == 0
    async with db_pool.connection() as conn:
        rows = [row for row in await _outbox(conn, profile_id) if row[1] == "BR-F07"]
        buttons = await _outbox_buttons(conn, profile_id)
    assert PERUNIO_RETRY_LINE in rows[0][0]
    assert any("/perunio" in button for row in buttons for button in row)


async def test_a_perunio_ok_after_the_missing_docs_try_leaves_the_next_round_its_perunio(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S5: a try that ended `ok` after the `missing_docs` one confirmed it: no retry line, Perunio stays."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading=_reading_for(UNKNOWN_RUC))
    await _sunat_says(db_pool, invoice_id, 1)
    async with db_pool.connection() as conn, conn.transaction():
        await record_attempt(conn, invoice_id, "perunio", None, "missing_docs", 1)
    async with db_pool.connection() as conn, conn.transaction():
        await record_attempt(conn, invoice_id, "perunio", None, "ok", 1)
    async with db_pool.connection() as conn, conn.transaction():
        await start_fetch_round(conn, invoice_id)
    perunio = FakeFetcher(FetchReason.NOT_FOUND)
    registry: dict[str, Fetcher] = {"portal_registry": FakeFetcher(FetchReason.NO_PORTAL), "perunio": perunio}
    handler = make_fetch_handler(
        db_pool,
        _config(("portal_registry", "perunio"), required_docs=("pdf",)),
        _directory(),
        {FLOW: registry},
        tmp_path,
    )
    await _drain(db_pool, handler, invoice_id)

    assert perunio.calls == 1
    async with db_pool.connection() as conn:
        rows = [row for row in await _outbox(conn, profile_id) if row[1] == "BR-F07"]
    assert PERUNIO_RETRY_LINE not in rows[0][0]


async def test_br_f07_offers_no_perunio_press_without_sunat_code_1(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S5, D250: an unconfirmed try is not offered again while SUNAT has not answered code 1."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading=_reading_for(UNKNOWN_RUC))
    async with db_pool.connection() as conn, conn.transaction():
        await record_attempt(conn, invoice_id, "perunio", None, "missing_docs", 1)
    async with db_pool.connection() as conn, conn.transaction():
        await start_fetch_round(conn, invoice_id)
    registry: dict[str, Fetcher] = {
        "portal_registry": FakeFetcher(FetchReason.NO_PORTAL),
        "perunio": FakeFetcher(FetchReason.OK, kinds=("pdf",)),
    }
    handler = make_fetch_handler(
        db_pool,
        _config(("portal_registry", "perunio"), required_docs=("pdf",)),
        _directory(),
        {FLOW: registry},
        tmp_path,
    )
    await _drain(db_pool, handler, invoice_id)

    async with db_pool.connection() as conn:
        rows = [row for row in await _outbox(conn, profile_id) if row[1] == "BR-F07"]
        buttons = await _outbox_buttons(conn, profile_id)
    assert PERUNIO_RETRY_LINE not in rows[0][0]
    assert not any("/perunio" in button for row in buttons for button in row)


class _CallOvertaken(FakeFetcher):
    """A fetcher whose call is overtaken: ``during`` commits in its own transaction before it returns."""

    def __init__(
        self,
        reason: FetchReason,
        pool: AsyncConnectionPool[AsyncConnection[Any]],
        during: Callable[[AsyncConnection[Any]], Awaitable[None]],
    ) -> None:
        super().__init__(reason, kinds=("pdf",))
        self.pool = pool
        self.during = during

    async def fetch(self, invoice: FetchInvoice, out_dir: Path) -> FetchResult:
        async with self.pool.connection() as conn, conn.transaction():
            await self.during(conn)
        return await super().fetch(invoice, out_dir)


async def _chosen_round_overtaken(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    data_dir: Path,
    reason: FetchReason,
    during: Callable[[AsyncConnection[Any], str, int], Awaitable[None]],
) -> tuple[FakeFetcher, FakeFetcher, int, Handler]:
    """Run a chosen Perunio round that ``during`` overtakes; return the fakes, the invoice and the handler."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(pool, profile_id, reading=_reading_for(UNKNOWN_RUC))
    await _sunat_says(pool, invoice_id, 1)
    async with pool.connection() as conn, conn.transaction():
        await merge_flow_data(conn, invoice_id, {PERUNIO_CHOSEN: True})
        job_id = await enqueue(conn, invoice_id, FETCH_STEP)

    async def overtake(conn: AsyncConnection[Any]) -> None:
        await during(conn, profile_id, invoice_id)

    portal = FakeFetcher(FetchReason.NO_PORTAL)
    perunio = _CallOvertaken(reason, pool, overtake)
    handler = make_fetch_handler(
        pool,
        _config(("portal_registry", "perunio"), required_docs=("pdf",)),
        _directory(),
        {FLOW: {"portal_registry": portal, "perunio": perunio}},
        data_dir,
    )
    await handler(_job(invoice_id, job_id))
    return portal, perunio, invoice_id, handler


async def test_a_chosen_call_overtaken_by_te_envio_el_pdf_spends_the_choice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S5: the call ended `missing_docs` as [📎 Te envío el PDF] moved the invoice; no round repeats it."""

    async def press_send_pdf(conn: AsyncConnection[Any], _profile_id: str, invoice_id: int) -> None:
        await set_state(
            conn, invoice_id, "MANUAL_REQUIRED", rule_id=RULE_DOCS_NEEDED, expected="FETCHING_DOCS"
        )

    _portal, perunio, invoice_id, handler = await _chosen_round_overtaken(
        db_pool, tmp_path, FetchReason.MISSING_DOCS, press_send_pdf
    )
    async with db_pool.connection() as conn, conn.transaction():
        assert await retry_documents(conn, invoice_id, "MANUAL_REQUIRED")
    async with db_pool.connection() as conn:
        job_id = await _latest_fetch_job_id(conn, invoice_id)
    await _drain(db_pool, handler, invoice_id, job_id)

    assert perunio.calls == 1
    async with db_pool.connection() as conn:
        assert (await load_flow_data(conn, invoice_id))[PERUNIO_CHOSEN] is False


async def test_a_chosen_call_overtaken_by_an_edit_that_changes_no_document_does_not_leave_the_choice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S5: an edit ends the chosen round, so the round it starts runs the whole flow, not Perunio alone."""

    async def edit_the_total(conn: AsyncConnection[Any], profile_id: str, invoice_id: int) -> None:
        await apply_fields(conn, _inbound(profile_id, ""), invoice_id, parse_field("total", "123.45"))

    portal, _perunio, invoice_id, handler = await _chosen_round_overtaken(
        db_pool, tmp_path, FetchReason.NOT_FOUND, edit_the_total
    )
    async with db_pool.connection() as conn, conn.transaction():
        await set_state(conn, invoice_id, "FETCHING_DOCS", expected="ROUTING")
        await start_fetch_round(conn, invoice_id)
        await enqueue(conn, invoice_id, FETCH_STEP)
    await _sunat_says(db_pool, invoice_id, 1)
    async with db_pool.connection() as conn:
        job_id = await _latest_fetch_job_id(conn, invoice_id)
    await _drain(db_pool, handler, invoice_id, job_id)

    assert portal.calls == 1
    async with db_pool.connection() as conn:
        assert (await load_flow_data(conn, invoice_id))[PERUNIO_CHOSEN] is False


async def test_a_perunio_call_for_an_invoice_forgotten_meanwhile_writes_nothing_and_does_not_raise(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S5: `forget` during the call removes the invoice; its `missing_docs` has no row to belong to."""

    async def forget(conn: AsyncConnection[Any], _profile_id: str, invoice_id: int) -> None:
        await conn.execute("DELETE FROM jobs WHERE invoice_id = %s", (invoice_id,))
        await conn.execute("DELETE FROM invoices WHERE id = %s", (invoice_id,))

    _portal, perunio, invoice_id, _handler = await _chosen_round_overtaken(
        db_pool, tmp_path, FetchReason.MISSING_DOCS, forget
    )

    assert perunio.calls == 1
    async with db_pool.connection() as conn:
        assert await _attempts(conn, invoice_id) == []


async def test_a_chosen_round_during_another_jobs_perunio_call_does_not_call(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S5, D268: a /perunio press made while another job's call runs gets no second paid call."""
    invoice_id = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}", reading=_reading_for(UNKNOWN_RUC))
    await _sunat_says(db_pool, invoice_id, 1)
    async with db_pool.connection() as conn, conn.transaction():
        await merge_flow_data(
            conn,
            invoice_id,
            {PERUNIO_CHOSEN: True, PERUNIO_INFLIGHT: {"job": 999999999, "until": time.time() + 600}},
        )
    perunio = FakeFetcher(FetchReason.OK, kinds=("pdf",))
    registry: dict[str, Fetcher] = {"portal_registry": FakeFetcher(FetchReason.NO_PORTAL), "perunio": perunio}
    handler = make_fetch_handler(
        db_pool,
        _config(("portal_registry", "perunio"), required_docs=("pdf",)),
        _directory(),
        {FLOW: registry},
        tmp_path,
    )
    await _drain(db_pool, handler, invoice_id)

    assert perunio.calls == 0


class _RaisingPerunio(FakeFetcher):
    """A Perunio fake whose call raises."""

    async def fetch(self, invoice: FetchInvoice, out_dir: Path) -> FetchResult:
        raise ConnectionError("boom")


class _MarkerStealer(FakeFetcher):
    """A Perunio fake that, mid-call, lets another job's marker replace its own."""

    def __init__(self, pool: AsyncConnectionPool[AsyncConnection[Any]], invoice_id: int) -> None:
        super().__init__(FetchReason.OK, kinds=("pdf",))
        self.pool = pool
        self.invoice_id = invoice_id

    async def fetch(self, invoice: FetchInvoice, out_dir: Path) -> FetchResult:
        async with self.pool.connection() as conn, conn.transaction():
            await merge_flow_data(
                conn, self.invoice_id, {PERUNIO_INFLIGHT: {"job": 999999999, "until": time.time() + 600}}
            )
        return await super().fetch(invoice, out_dir)


async def _perunio_handler(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, perunio: Fetcher
) -> Handler:
    registry: dict[str, Fetcher] = {"portal_registry": FakeFetcher(FetchReason.NO_PORTAL), "perunio": perunio}
    return make_fetch_handler(
        db_pool,
        _config(("portal_registry", "perunio"), required_docs=("pdf",)),
        _directory(),
        {FLOW: registry},
        tmp_path,
    )


async def test_the_inflight_marker_clears_when_the_perunio_call_raises(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S5, D268: a fetcher that raises leaves no marker, so the retry may call."""
    invoice_id = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}", reading=_reading_for(UNKNOWN_RUC))
    await _sunat_says(db_pool, invoice_id, 1)
    handler = await _perunio_handler(db_pool, tmp_path, _RaisingPerunio(FetchReason.OK))
    await handler(_job(invoice_id))  # the portal's NO_PORTAL step
    async with db_pool.connection() as conn:
        perunio_job = await _latest_fetch_job_id(conn, invoice_id)
    with pytest.raises(ConnectionError):
        await handler(_job(invoice_id, perunio_job))

    assert await _inflight_marker(db_pool, invoice_id) is None


async def test_the_inflight_marker_clears_when_the_commit_fails(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-S5, D268: a refused commit rolls its own clear back, so the failure path clears it again."""
    invoice_id = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}", reading=_reading_for(UNKNOWN_RUC))
    await _sunat_says(db_pool, invoice_id, 1)
    perunio = FakeFetcher(FetchReason.OK, kinds=("pdf",))
    handler = await _perunio_handler(db_pool, tmp_path, perunio)
    await handler(_job(invoice_id))
    async with db_pool.connection() as conn:
        perunio_job = await _latest_fetch_job_id(conn, invoice_id)

    async def refuse(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("commit refused")

    monkeypatch.setattr("invoicebot.pipeline.fetch.record_attempt", refuse)
    with pytest.raises(RuntimeError, match="commit refused"):
        await handler(_job(invoice_id, perunio_job))

    assert perunio.calls == 1
    assert await _inflight_marker(db_pool, invoice_id) is None


async def test_a_job_clears_only_its_own_inflight_marker(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S5, D268: another job's marker survives this job's commit."""
    invoice_id = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}", reading=_reading_for(UNKNOWN_RUC))
    await _sunat_says(db_pool, invoice_id, 1)
    handler = await _perunio_handler(db_pool, tmp_path, _MarkerStealer(db_pool, invoice_id))
    await _drain(db_pool, handler, invoice_id)

    marker = await _inflight_marker(db_pool, invoice_id)
    assert isinstance(marker, dict)
    assert marker["job"] == 999999999


async def test_a_jobs_own_inflight_marker_does_not_leave_perunio_out(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S5, D268: a retried job whose earlier call crashed is not blocked by its own marker."""
    invoice_id = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}", reading=_reading_for(UNKNOWN_RUC))
    await _sunat_says(db_pool, invoice_id, 1)
    perunio = FakeFetcher(FetchReason.OK, kinds=("pdf",))
    handler = await _perunio_handler(db_pool, tmp_path, perunio)
    await handler(_job(invoice_id))
    async with db_pool.connection() as conn:
        perunio_job = await _latest_fetch_job_id(conn, invoice_id)
    async with db_pool.connection() as conn, conn.transaction():
        await merge_flow_data(
            conn, invoice_id, {PERUNIO_INFLIGHT: {"job": perunio_job, "until": time.time() + 600}}
        )
    await handler(_job(invoice_id, perunio_job))

    assert perunio.calls == 1


# --- A Perunio choice left set by a call that ended in a timeout (R-S5, BR-F33) ---


async def _handle_message(pool: AsyncConnectionPool[AsyncConnection[Any]], msg: InboundMessage) -> None:
    """Run one inbound message through the real intake."""
    media = MediaMaxBytes(image=MEGABYTE, pdf=MEGABYTE, xml=MEGABYTE, zip=MEGABYTE)
    async with pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=10, media_max_bytes=media, timezone="America/Lima"
        )


def _send_pdf_press(profile_id: str, invoice_id: int) -> InboundMessage:
    """Build the sender's press of [📎 Te envío el PDF]."""
    return InboundMessage(
        channel="whatsapp",
        external_id=f"ext-{uuid4().hex}",
        profile_id=profile_id,
        sender_role="owner",
        button_id=button_id(invoice_id, SEND_PDF_ACTION),
        received_at=datetime.now(UTC),
    )


async def _flow_a_until_br_f13(
    pool: AsyncConnectionPool[AsyncConnection[Any]], data_dir: Path, perunio: FakeFetcher
) -> tuple[str, int, Handler, dict[str, FakeFetcher]]:
    """Run flow A's first round until BR-F13 went out, Perunio having ended ``missing_docs`` once.

    Return the profile, the invoice, the handler and the fetchers.
    """
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(pool, profile_id, reading=_reading_for(UNKNOWN_RUC))
    await _sunat_says(pool, invoice_id, 1)
    registry = _flow_a_registry(perunio)
    directory = _directory()
    options = FetchOptions(
        schedules={EMAIL_INBOX_FETCHER: _inbox_schedule, PORTAL_FETCHER: _portal_schedule(directory)}
    )
    handler = make_fetch_handler(
        pool,
        _config(_FLOW_A_FETCHERS, required_docs=("pdf",)),
        directory,
        {FLOW: dict(registry)},
        data_dir,
        options,
    )
    job_id = 1
    for _ in range(5):
        await handler(_job(invoice_id, job_id))
        async with pool.connection() as conn:
            job_id = await _latest_fetch_job_id(conn, invoice_id)
            if RULE_DOCS_NEEDED in [rule for _text, rule in await _outbox(conn, profile_id)]:
                break
    return profile_id, invoice_id, handler, registry


async def _perunio_press_left_set(
    pool: AsyncConnectionPool[AsyncConnection[Any]], data_dir: Path, *, press_job_runs: bool
) -> tuple[str, int, Handler, dict[str, FakeFetcher], int]:
    """Press Perunio after an unconfirmed try, end its call in a timeout, then tap [📎 Te envío el PDF].

    Return the profile, the invoice, the handler, the fetchers and how often Perunio was called by now.
    ``press_job_runs`` False taps [📎] before the press's job runs: that job then exits on the state.
    """
    perunio = FakeFetcher(FetchReason.MISSING_DOCS, kinds=("pdf",))
    profile_id, invoice_id, handler, registry = await _flow_a_until_br_f13(pool, data_dir, perunio)
    perunio.reason = FetchReason.TIMEOUT
    await _press_perunio(pool, profile_id, invoice_id)
    async with pool.connection() as conn:
        press_job = await _latest_fetch_job_id(conn, invoice_id)
    if press_job_runs:
        await handler(_job(invoice_id, press_job))  # the timeout: not billed, the retry waits an hour
    await _handle_message(pool, _send_pdf_press(profile_id, invoice_id))
    if not press_job_runs:
        await handler(_job(invoice_id, press_job))
    async with pool.connection() as conn:
        state, _rule, _text = await _invoice(conn, invoice_id)
    assert state == "MANUAL_REQUIRED"
    return profile_id, invoice_id, handler, registry, perunio.calls


async def test_the_perunio_button_works_after_a_timed_out_press_and_te_envio_el_pdf(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S5, BR-F33: [📎] ends the chosen round, so the next press is not refused and pays once."""
    profile_id, invoice_id, handler, registry, calls = await _perunio_press_left_set(
        db_pool, tmp_path, press_job_runs=True
    )

    await _press_perunio(db_pool, profile_id, invoice_id)
    async with db_pool.connection() as conn:
        job_id = await _latest_fetch_job_id(conn, invoice_id)
        rules = [rule for _text, rule in await _outbox(conn, profile_id)]
    await handler(_job(invoice_id, job_id))

    assert "BR-F33" not in rules
    assert registry["perunio"].calls == calls + 1


@pytest.mark.parametrize("press_job_runs", [True, False], ids=["after-the-timeout", "before-the-press-job"])
async def test_reprocesar_after_a_left_perunio_choice_pays_nothing_and_runs_the_free_fetchers(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, press_job_runs: bool
) -> None:
    """R-S5: only a press asks Perunio; /reprocesar runs the chain without it, from its first fetcher."""
    profile_id, invoice_id, handler, registry, calls = await _perunio_press_left_set(
        db_pool, tmp_path, press_job_runs=press_job_runs
    )
    first_free_calls = registry["qr_url"].calls

    await _handle_message(db_pool, _inbound(profile_id, f"/reprocesar {invoice_id}"))
    async with db_pool.connection() as conn:
        job_id = await _latest_fetch_job_id(conn, invoice_id)
    await handler(_job(invoice_id, job_id))

    assert registry["perunio"].calls == calls
    assert registry["qr_url"].calls == first_free_calls + 1
    async with db_pool.connection() as conn:
        assert (await load_flow_data(conn, invoice_id)).get(PERUNIO_CHOSEN) is False


@pytest.mark.parametrize("state", ["MANUAL_REQUIRED", "FAILED", "FETCHING_DOCS"])
async def test_a_new_round_never_keeps_the_perunio_choice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], state: str
) -> None:
    """R-S5: any retry (a taught portal's, a failed receipt's) starts a round that is not Perunio alone."""
    invoice_id = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}", reading=_reading_for(UNKNOWN_RUC))
    async with db_pool.connection() as conn, conn.transaction():
        await merge_flow_data(conn, invoice_id, {PERUNIO_CHOSEN: True})
        if state != "FETCHING_DOCS":
            await set_state(conn, invoice_id, state, rule_id=RULE_DOCS_NEEDED, expected="FETCHING_DOCS")
        assert await retry_documents(conn, invoice_id, state)
        assert (await load_flow_data(conn, invoice_id)).get(PERUNIO_CHOSEN) is False


async def test_a_pdf_found_while_a_perunio_press_lands_is_kept_and_perunio_is_never_called(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S5: the file the free fetcher found stays, the press's job exits on the state, no paid call."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading=_reading_for(UNKNOWN_RUC))
    await _sunat_says(db_pool, invoice_id, 1)
    mailbox = _PressCommittedDuringCall(db_pool, invoice_id, FetchReason.OK)
    perunio = FakeFetcher(FetchReason.MISSING_DOCS, kinds=("pdf",))
    registry: dict[str, Fetcher] = {"portal_registry": mailbox, "perunio": perunio}
    handler = make_fetch_handler(
        db_pool,
        _config(("portal_registry", "perunio"), required_docs=("pdf",)),
        _directory(),
        {FLOW: registry},
        tmp_path,
    )
    await handler(_job(invoice_id))
    async with db_pool.connection() as conn:
        press_job = await _latest_fetch_job_id(conn, invoice_id)
    await handler(_job(invoice_id, press_job))

    assert perunio.calls == 0
    async with db_pool.connection() as conn:
        state, _rule, _text = await _invoice(conn, invoice_id)
        deliver = await _deliver_jobs(conn, invoice_id)
        data = await load_flow_data(conn, invoice_id)
        cur = await conn.execute("SELECT count(*) FROM files WHERE invoice_id = %s", (invoice_id,))
        files = await cur.fetchone()
    assert (state, len(deliver)) == ("DELIVERING", 1)
    assert files is not None
    assert files[0] == 1
    assert data[PERUNIO_CHOSEN] is False


class _FirstCommitFails:
    """A pool whose next transaction fails at its commit once armed: it rolls back and raises."""

    def __init__(self, pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
        self.pool = pool
        self.armed = False

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[Any]:
        async with self.pool.connection() as conn:
            yield _FailingCommitConnection(conn, self)


class _FailingCommitConnection:
    """Passes everything to the real connection, but its transaction can fail when it should commit."""

    def __init__(self, conn: AsyncConnection[Any], owner: _FirstCommitFails) -> None:
        self.conn = conn
        self.owner = owner

    def __getattr__(self, name: str) -> Any:
        return getattr(self.conn, name)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        async with self.conn.transaction():
            yield
            if self.owner.armed:
                self.owner.armed = False
                raise RuntimeError("the commit failed")


class _ArmsTheFailure(FakeFetcher):
    """A fetcher that, once its call is made, makes the next commit of the handler fail."""

    def __init__(self, reason: FetchReason, flaky: _FirstCommitFails) -> None:
        super().__init__(reason, kinds=("pdf",))
        self.flaky = flaky

    async def fetch(self, invoice: FetchInvoice, out_dir: Path) -> FetchResult:
        result = await super().fetch(invoice, out_dir)
        self.flaky.armed = True
        return result


async def test_a_paid_perunio_call_whose_commit_fails_is_kept_so_the_retry_pays_no_second_call(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S5: a `missing_docs` call whose commit rolled back is recorded apart; no second call."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading=_reading_for(UNKNOWN_RUC))
    await _sunat_says(db_pool, invoice_id, 1)
    flaky = _FirstCommitFails(db_pool)
    perunio = _ArmsTheFailure(FetchReason.MISSING_DOCS, flaky)
    registry: dict[str, Fetcher] = {"portal_registry": FakeFetcher(FetchReason.NO_PORTAL), "perunio": perunio}
    handler = make_fetch_handler(
        cast("AsyncConnectionPool[AsyncConnection[Any]]", flaky),
        _config(("portal_registry", "perunio"), required_docs=("pdf",)),
        _directory(),
        {FLOW: registry},
        tmp_path,
    )
    async with db_pool.connection() as conn, conn.transaction():
        await merge_flow_data(conn, invoice_id, {PERUNIO_CHOSEN: True})
        job_id = await enqueue(conn, invoice_id, FETCH_STEP)

    with pytest.raises(RuntimeError, match="the commit failed"):
        await handler(_job(invoice_id, job_id))
    await _drain(
        db_pool, handler, invoice_id, job_id
    )  # the queue delivers the job again, then the chain goes on

    assert perunio.calls == 1
    async with db_pool.connection() as conn:
        state, _rule, _text = await _invoice(conn, invoice_id)
        assert ("perunio", "missing_docs") in [attempt[0::3] for attempt in await _attempts(conn, invoice_id)]
        assert (await load_flow_data(conn, invoice_id))[PERUNIO_CHOSEN] is False
    assert state == "MANUAL_REQUIRED"


class _DuringCall(FakeFetcher):
    """A fetcher that runs ``during`` (awaited, outside any transaction) in the middle of each call."""

    def __init__(self, reason: FetchReason) -> None:
        super().__init__(reason, kinds=("pdf",))
        self.during: Callable[[], Awaitable[None]] | None = None

    async def fetch(self, invoice: FetchInvoice, out_dir: Path) -> FetchResult:
        if self.during is not None:
            during, self.during = self.during, None
            await during()
        return await super().fetch(invoice, out_dir)


async def test_a_second_press_pays_its_own_call_when_the_first_chosen_call_ends_after_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S5: press, /reprocesar, press again while the first call runs: two presses, two paid calls."""
    perunio = _DuringCall(FetchReason.MISSING_DOCS)
    profile_id, invoice_id, handler, _registry = await _flow_a_until_br_f13(db_pool, tmp_path, perunio)
    assert perunio.calls == 1  # the try the press is for
    await _press_perunio(db_pool, profile_id, invoice_id)
    async with db_pool.connection() as conn:
        first_press_job = await _latest_fetch_job_id(conn, invoice_id)

    async def reprocess_then_press_again() -> None:
        await _handle_message(db_pool, _inbound(profile_id, f"/reprocesar {invoice_id}"))
        await _press_perunio(db_pool, profile_id, invoice_id)

    perunio.during = reprocess_then_press_again
    await handler(_job(invoice_id, first_press_job))  # its call ends after the second press was accepted
    async with db_pool.connection() as conn:
        second_press_job = await _latest_fetch_job_id(conn, invoice_id)
        assert (await load_flow_data(conn, invoice_id))[PERUNIO_CHOSEN] is True
    await _drain(db_pool, handler, invoice_id, second_press_job)

    assert perunio.calls == 3  # the first try and one call for each press
    async with db_pool.connection() as conn:
        assert (await load_flow_data(conn, invoice_id))[PERUNIO_CHOSEN] is False


async def test_a_chosen_call_that_ends_ok_while_te_envio_el_pdf_moves_the_invoice_is_still_recorded(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S5: the paid file is dropped, but the try stays as unconfirmed, so only a press pays again."""

    async def press_send_pdf(conn: AsyncConnection[Any], _profile_id: str, invoice_id: int) -> None:
        await set_state(
            conn, invoice_id, "MANUAL_REQUIRED", rule_id=RULE_DOCS_NEEDED, expected="FETCHING_DOCS"
        )

    _portal, perunio, invoice_id, _handler = await _chosen_round_overtaken(
        db_pool, tmp_path, FetchReason.OK, press_send_pdf
    )

    assert perunio.calls == 1
    async with db_pool.connection() as conn:
        assert [attempt[0::3] for attempt in await _attempts(conn, invoice_id)] == [
            ("perunio", "missing_docs")
        ]
        assert await perunio_unconfirmed(conn, invoice_id)
        assert (await load_flow_data(conn, invoice_id))[PERUNIO_CHOSEN] is False


async def test_a_pdf_found_while_a_press_lands_is_dropped_when_the_reading_changed_meanwhile(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S5: an edit during the call means the file may belong to other values, so it is not filed."""
    profile_id = f"fetch-{uuid4().hex}"
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading=_reading_for(UNKNOWN_RUC))
    await _sunat_says(db_pool, invoice_id, 1)
    edited = _reading_for(UNKNOWN_RUC)
    edited.fields["total"] = _field("999.99")

    class _EditAndPress(_PressCommittedDuringCall):
        async def fetch(self, invoice: FetchInvoice, out_dir: Path) -> FetchResult:
            async with self.pool.connection() as conn, conn.transaction():
                await save_reading(conn, invoice_id, edited)
            return await super().fetch(invoice, out_dir)

    mailbox = _EditAndPress(db_pool, invoice_id, FetchReason.OK)
    registry: dict[str, Fetcher] = {
        "portal_registry": mailbox,
        "perunio": FakeFetcher(FetchReason.MISSING_DOCS),
    }
    handler = make_fetch_handler(
        db_pool,
        _config(("portal_registry", "perunio"), required_docs=("pdf",)),
        _directory(),
        {FLOW: registry},
        tmp_path,
    )
    await handler(_job(invoice_id))

    async with db_pool.connection() as conn:
        assert (await _invoice(conn, invoice_id))[0] == "FETCHING_DOCS"
        assert await _deliver_jobs(conn, invoice_id) == []


async def test_a_chosen_round_that_needs_no_call_ends_the_choice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-S5: the digital PDF is all the flow needs, so nothing is fetched and the choice does not stay."""
    invoice_id = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}")
    await _store_sent_pdf(db_pool, invoice_id, digital=True)
    async with db_pool.connection() as conn, conn.transaction():
        await merge_flow_data(conn, invoice_id, {PERUNIO_CHOSEN: True})
    fetcher = FakeFetcher(FetchReason.OK)

    await _run(db_pool, fetcher, invoice_id, tmp_path, cfg=_config(required_docs=("pdf",)))

    async with db_pool.connection() as conn:
        assert (await _invoice(conn, invoice_id))[0] == "DELIVERING"
        assert (await load_flow_data(conn, invoice_id))[PERUNIO_CHOSEN] is False


async def test_asking_sunat_again_ends_the_perunio_choice_too(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S5, BR-V07: a retry that goes back to SUNAT leaves no press behind for the fetch that follows."""
    invoice_id = await _fetching_invoice(db_pool, f"fetch-{uuid4().hex}", reading=_reading_for(UNKNOWN_RUC))
    async with db_pool.connection() as conn, conn.transaction():
        await set_state(conn, invoice_id, "MANUAL_REQUIRED", rule_id="BR-V07", expected="FETCHING_DOCS")
        await merge_flow_data(conn, invoice_id, {PERUNIO_CHOSEN: True, "summary": {"rule_id": "BR-R01"}})
        assert await retry_documents(conn, invoice_id, "MANUAL_REQUIRED")
        assert (await _invoice(conn, invoice_id))[0] == "VALIDATING"
        assert (await load_flow_data(conn, invoice_id))[PERUNIO_CHOSEN] is False
