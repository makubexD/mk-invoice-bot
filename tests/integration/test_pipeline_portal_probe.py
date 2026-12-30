"""Integration tests for the ``portal_probe`` job that opens a taught link once (D193)."""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.config.loader import load_config
from invoicebot.config.models import Config
from invoicebot.extract.fields import FULL_CONFIDENCE, Field, Reading
from invoicebot.fetchers.base import FetchedFile, FetchInvoice
from invoicebot.fetchers.browser.probe_protocol import ProbedField, ProbeOutcome, ProbeReport
from invoicebot.fetchers.portal_probe import Probe
from invoicebot.gaps.kinds import GAP_KINDS, fingerprint
from invoicebot.net.guard import GuardReason
from invoicebot.pipeline import portal_probe
from invoicebot.pipeline.fetch import FETCH_STEP
from invoicebot.pipeline.person_only import person_only_reason
from invoicebot.pipeline.portal_probe import (
    PROBE_RETRY_DELAYS,
    ProbeDeps,
    make_portal_probe_handler,
)
from invoicebot.pipeline.steps import DELIVER_STEP, PORTAL_PROBE_STEP
from invoicebot.queue import outbox
from invoicebot.queue.jobs import Job
from invoicebot.queue.worker import Handler
from invoicebot.rules.messages_es import (
    MESSAGES,
    PERSON_ONLY_REQUEST,
    PROBE_DRAFT_KEPT,
    PROBE_LEARNED_APPROVED,
    PROBE_LEARNED_WORKED,
    PROBE_LOOKED,
)
from invoicebot.states import BATCHED, CANCELLED, DELIVERING, DONE, FETCHING_DOCS, MANUAL_REQUIRED
from invoicebot.store import learned_portals, portal_probes, taught_links
from invoicebot.store.gaps import get_gap, upsert_gap
from invoicebot.store.invoices import create_invoice, save_reading, set_flow, set_state

pytestmark = pytest.mark.asyncio(loop_scope="session")

EXAMPLE = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
#: From tests/synthetic_rucs.txt; no real RUC may appear here.
ISSUER_RUC = 20000000001
FLOW = "work_microsoft"
SENDER = "yo"
LINK_URL = "https://portal.example.pe/consulta"
PDF_BYTES = b"%PDF-1.4 synthetic invoice\n"
XML_BYTES = b"<Invoice><ID>F001-15160</ID></Invoice>"
GAP_FINGERPRINT = fingerprint("PORTAL_MISSING", str(ISSUER_RUC))
HELD = timedelta(hours=12)
SLACK_S = 120
_BYTES: dict[Literal["pdf", "xml"], bytes] = {"pdf": PDF_BYTES, "xml": XML_BYTES}
_FIELDS = (ProbedField(selector="#serie", kind="text", label="Serie", value_name="serie"),)
#: A report that ``draft_portal`` turns into an entry: every field named, a submit and a PDF control (D219).
_DRAFTABLE = {
    "fields": (
        ProbedField(
            selector="#tipo", kind="select", label="Tipo", value_name="tipo", labels={"01": "Factura"}
        ),
        ProbedField(selector="#serie", kind="text", label="Serie", value_name="serie"),
        ProbedField(
            selector="#fecha", kind="date", label="Fecha", value_name="fecha", date_format="%Y-%m-%d"
        ),
        ProbedField(selector="#total", kind="text", label="Total", value_name="total"),
    ),
    "submit": "#buscar",
    "pdf": "#pdf",
}


def _config(required_docs: Sequence[str] = ("pdf",)) -> Config:
    """Return the example config whose work flow requires ``required_docs``."""
    cfg = load_config(EXAMPLE)
    flow = cfg.flows[FLOW].model_copy(update={"required_docs": list(required_docs)})
    return cfg.model_copy(update={"flows": {**cfg.flows, FLOW: flow}})


def _reading() -> Reading:
    """Return a complete synthetic reading of the issuer's invoice."""
    values = {
        "ruc_emisor": str(ISSUER_RUC),
        "tipo": "01",
        "serie": "F001",
        "numero": "15160",
        "total": "49.90",
        "fecha_emision": "2026-11-13",
    }
    return Reading(
        fields={k: Field(value=v, source="qr", confidence=FULL_CONFIDENCE) for k, v in values.items()},
        document_url=None,
    )


def _pdf_reader(*, matching: bool) -> Callable[[Path], Awaitable[Reading | None]]:
    """Return a PDF reader that reads the invoice, or the same one with another total."""

    async def reader(_path: Path) -> Reading | None:
        reading = _reading()
        if matching:
            return reading
        other = {**reading.fields, "total": Field(value="10.00", source="ocr", confidence=FULL_CONFIDENCE)}
        return Reading(fields=other, document_url=None)

    return reader


def _written(out_dir: Path, kind: Literal["pdf", "xml"]) -> FetchedFile:
    """Write one small synthetic file into ``out_dir`` and return its reference."""
    path = out_dir / f"invoice.{kind}"
    data = _BYTES[kind]
    path.write_bytes(data)
    return FetchedFile(kind, path, len(data), hashlib.sha256(data).hexdigest())


class FakeProber:
    """A prober port that answers one outcome with the chosen files and runs a hook while it works."""

    def __init__(
        self,
        outcome: ProbeOutcome = ProbeOutcome.OK,
        kinds: tuple[Literal["pdf", "xml"], ...] = ("pdf",),
        *,
        with_fields: bool = True,
        during: Callable[[], Awaitable[None]] | None = None,
        error: Exception | None = None,
        stopped_at: str | None = None,
    ) -> None:
        self.guard_reason: GuardReason | None = None
        self.draftable = False
        self.captcha: dict[str, Any] = {}
        self.outcome = outcome
        self.stopped_at = stopped_at
        self.kinds = kinds
        self.with_fields = with_fields
        self.during = during
        self.error = error
        self.urls: list[str] = []

    async def probe(self, url: str, invoice: FetchInvoice, out_dir: Path) -> Probe:
        """Record the URL, run the hook, write the files and return the report."""
        del invoice
        self.urls.append(url)
        if self.during is not None:
            await self.during()
        if self.error is not None:
            _written(out_dir, "pdf")
            raise self.error
        files = tuple(_written(out_dir, kind) for kind in self.kinds)
        shape: dict[str, Any] = (
            _DRAFTABLE if self.draftable else {"fields": _FIELDS if self.with_fields else ()}
        )
        report = ProbeReport(
            outcome=self.outcome,
            stopped_at=self.stopped_at,
            guard_reason=self.guard_reason,
            **shape,
            **self.captcha,
        )
        return Probe(report, files)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean_probe_tables(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> AsyncIterator[None]:
    """Start each test from empty probes, links, gaps and outbox rows."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM learned_portals")
        await conn.execute("DELETE FROM portal_probes")
        await conn.execute("DELETE FROM taught_links")
        await conn.execute("DELETE FROM invoice_gaps")
        await conn.execute("DELETE FROM gaps")
        await conn.execute("DELETE FROM outbox")
    yield


async def _world(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    *,
    state: str = MANUAL_REQUIRED,
    rule_id: str | None = "BR-F07",
    gap: bool = True,
    approved: bool = True,
    proposer: str = SENDER,
) -> int:
    """Create a routed invoice, a link (approved unless ``approved`` is False) and a queued probe.

    ``proposer`` is the profile that taught the link.

    With ``gap`` it also creates the gap and the held issue.
    """
    async with pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, SENDER, "whatsapp")
        await save_reading(conn, invoice_id, _reading())
        await set_flow(conn, invoice_id, FLOW)
        await set_state(conn, invoice_id, state, rule_id=rule_id)
        version = await taught_links.propose(conn, ISSUER_RUC, LINK_URL, proposer)
        assert version is not None
        if approved:
            await taught_links.decide(conn, ISSUER_RUC, version, True)
        await portal_probes.start(conn, ISSUER_RUC, version, invoice_id)
        if not gap:
            return invoice_id
        await upsert_gap(conn, GAP_KINDS["PORTAL_MISSING"], GAP_FINGERPRINT, f"RUC {ISSUER_RUC}", invoice_id)
        issue_id = await outbox.add(
            conn, "github", "owner/ops", {"op": "create_issue", "fingerprint": GAP_FINGERPRINT, "fields": {}}
        )
        await outbox.hold(conn, issue_id, HELD)
    return invoice_id


def _job(invoice_id: int, job_id: int = 1) -> Job:
    """Build the job the handler receives."""
    return Job(
        id=job_id,
        invoice_id=invoice_id,
        step=PORTAL_PROBE_STEP,
        attempts=0,
        crashes=0,
        lease_until=datetime.now(UTC),
    )


def _handler(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    prober: FakeProber,
    data_dir: Path,
    *,
    cfg: Config | None = None,
    matching: bool = True,
) -> Handler:
    """Build the probe handler over a fake prober and PDF reader."""
    deps = ProbeDeps(pool, cfg or _config(), prober, _pdf_reader(matching=matching), data_dir)
    return make_portal_probe_handler(deps)


async def _rules(conn: AsyncConnection[Any]) -> list[str]:
    """Return the rule ids of the chat messages queued, oldest first."""
    cur = await conn.execute(
        "SELECT payload_json->>'rule_id' FROM outbox "
        "WHERE channel <> 'github' AND payload_json->>'rule_id' IS DISTINCT FROM 'BR-F22' ORDER BY id"
    )
    return [str(row[0]) for row in await cur.fetchall()]


async def _texts(conn: AsyncConnection[Any]) -> list[str]:
    """Return the texts of the chat messages queued, oldest first."""
    cur = await conn.execute(
        "SELECT payload_json->>'text' FROM outbox "
        "WHERE channel <> 'github' AND payload_json->>'rule_id' IS DISTINCT FROM 'BR-F22' ORDER BY id"
    )
    return [str(row[0]) for row in await cur.fetchall()]


async def _sender_rows(conn: AsyncConnection[Any]) -> list[dict[str, Any]]:
    """Return the BR-F22 messages queued for the sender, oldest first."""
    cur = await conn.execute(
        "SELECT payload_json FROM outbox WHERE payload_json->>'rule_id' = 'BR-F22' ORDER BY id"
    )
    return [dict(row[0]) for row in await cur.fetchall()]


async def _github_ops(conn: AsyncConnection[Any]) -> list[str]:
    """Return the ops of the GitHub rows queued, oldest first."""
    cur = await conn.execute("SELECT payload_json->>'op' FROM outbox WHERE channel = 'github' ORDER BY id")
    return [str(row[0]) for row in await cur.fetchall()]


async def _issue_held(conn: AsyncConnection[Any]) -> bool:
    """Return True when the create_issue row still waits for a later time."""
    cur = await conn.execute(
        "SELECT run_after > now() + interval '1 hour' FROM outbox WHERE payload_json->>'op' = 'create_issue'"
    )
    row = await cur.fetchone()
    assert row is not None
    return bool(row[0])


async def _state(conn: AsyncConnection[Any], invoice_id: int) -> str:
    cur = await conn.execute("SELECT state FROM invoices WHERE id = %s", (invoice_id,))
    row = await cur.fetchone()
    assert row is not None
    return str(row[0])


async def _jobs(conn: AsyncConnection[Any], invoice_id: int, step: str) -> list[float]:
    """Return the seconds until each ``step`` job of the invoice is due, oldest first."""
    cur = await conn.execute(
        "SELECT EXTRACT(EPOCH FROM run_after - now()) FROM jobs "
        "WHERE invoice_id = %s AND step = %s ORDER BY id",
        (invoice_id, step),
    )
    return [float(row[0]) for row in await cur.fetchall()]


async def _file_kinds(conn: AsyncConnection[Any], invoice_id: int) -> list[str]:
    cur = await conn.execute("SELECT kind FROM files WHERE invoice_id = %s ORDER BY id", (invoice_id,))
    return [str(row[0]) for row in await cur.fetchall()]


def _leftovers(data_dir: Path, invoice_id: int) -> list[Path]:
    """Return every entry still under the invoice's temporary folder."""
    folder = data_dir / "tmp" / str(invoice_id)
    return sorted(folder.rglob("*")) if folder.exists() else []


async def test_matching_pdf_that_covers_the_flow_is_filed(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D193: an ok probe whose PDF reads as the invoice and covers [pdf] files it for delivery."""
    invoice_id = await _world(db_pool)
    await _handler(db_pool, FakeProber(), tmp_path)(_job(invoice_id))
    async with db_pool.connection() as conn:
        assert await _state(conn, invoice_id) == DELIVERING
        assert len(await _jobs(conn, invoice_id, DELIVER_STEP)) == 1
        assert await _file_kinds(conn, invoice_id) == ["pdf"]
        assert await _rules(conn) == ["BR-S06_probe_filed"]
        assert await _github_ops(conn) == ["create_issue", "probe_report"]
        assert not await _issue_held(conn)
        probe = await portal_probes.get(conn, ISSUER_RUC)
    assert probe is not None
    assert (probe.state, probe.outcome) == ("done", "ok")
    assert [path.name for path in _leftovers(tmp_path, invoice_id) if path.is_file()] == ["invoice.pdf"]


async def test_pdf_that_does_not_match_is_not_filed(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D193: a lone PDF of another invoice is not_found, leaves the state alone and answers probe_form."""
    invoice_id = await _world(db_pool)
    await _handler(db_pool, FakeProber(), tmp_path, matching=False)(_job(invoice_id))
    async with db_pool.connection() as conn:
        probe = await portal_probes.get(conn, ISSUER_RUC)
        assert probe is not None
        assert probe.outcome == "not_found"
        assert await _state(conn, invoice_id) == MANUAL_REQUIRED
        assert await _jobs(conn, invoice_id, DELIVER_STEP) == []
        assert await _file_kinds(conn, invoice_id) == []
        assert await _rules(conn) == ["BR-S06_probe_form"]
        assert await _github_ops(conn) == ["create_issue", "probe_report"]
        assert not await _issue_held(conn)
    assert _leftovers(tmp_path, invoice_id) == []


async def test_pdf_alone_does_not_cover_a_flow_that_needs_xml_too(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D193: a matching PDF with a flow that needs [xml, pdf] is not filed."""
    invoice_id = await _world(db_pool)
    await _handler(db_pool, FakeProber(), tmp_path, cfg=_config(("xml", "pdf")))(_job(invoice_id))
    async with db_pool.connection() as conn:
        assert await _state(conn, invoice_id) == MANUAL_REQUIRED
        assert await _jobs(conn, invoice_id, DELIVER_STEP) == []
        assert await _rules(conn) == ["BR-S06_probe_form"]
        assert not await _issue_held(conn)
    assert _leftovers(tmp_path, invoice_id) == []


@pytest.mark.parametrize(
    "outcome", [ProbeOutcome.CAPTCHA, ProbeOutcome.UNMATCHED_FIELD, ProbeOutcome.LOGIN_ONLY]
)
async def test_a_stopped_probe_queues_its_report(
    outcome: ProbeOutcome, db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D193: a captcha, an unmatched field or a login-only page ends the probe with a report on the issue."""
    invoice_id = await _world(db_pool)
    await _handler(db_pool, FakeProber(outcome, ()), tmp_path)(_job(invoice_id))
    async with db_pool.connection() as conn:
        assert await _state(conn, invoice_id) == MANUAL_REQUIRED
        assert await _rules(conn) == ["BR-S06_probe_form"]
        assert await _github_ops(conn) == ["create_issue", "probe_report"]
        assert not await _issue_held(conn)
        probe = await portal_probes.get(conn, ISSUER_RUC)
    assert probe is not None
    assert (probe.state, probe.outcome) == ("done", outcome.value)
    assert probe.report is not None
    assert probe.report["files"] == []
    assert _leftovers(tmp_path, invoice_id) == []


@pytest.mark.parametrize(
    ("outcome", "stopped_at", "desc"),
    [
        (ProbeOutcome.UNMATCHED_FIELD, "Tipo comprobante", "no sé llenar el campo «Tipo comprobante»"),
        (ProbeOutcome.UNMATCHED_FIELD, None, "no sé llenar uno de sus campos"),
        (ProbeOutcome.NO_SUBMIT, None, "no encontré su botón de búsqueda"),
    ],
)
async def test_the_answer_says_what_stopped_the_probe(
    outcome: ProbeOutcome,
    stopped_at: str | None,
    desc: str,
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
) -> None:
    """BR-S06, D193: the probe_form answer names the field or the missing button; the issue gets the draft."""
    invoice_id = await _world(db_pool)
    await _handler(db_pool, FakeProber(outcome, (), stopped_at=stopped_at), tmp_path)(_job(invoice_id))
    async with db_pool.connection() as conn:
        assert await _texts(conn) == [
            f"🔎 Abrí el portal de RUC {ISSUER_RUC}: {desc}. El borrador va en el issue."
        ]
        assert await _github_ops(conn) == ["create_issue", "probe_report"]


async def test_probe_on_a_proposed_link_posts_no_report_and_keeps_the_draft(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D219: a proposed link's URL stays out of GitHub; the report waits in portal_probes."""
    invoice_id = await _world(db_pool, approved=False)
    await _handler(db_pool, FakeProber(ProbeOutcome.CAPTCHA, ()), tmp_path)(_job(invoice_id))
    async with db_pool.connection() as conn:
        assert await _github_ops(conn) == ["create_issue"]
        assert not await _issue_held(conn)
        assert PROBE_DRAFT_KEPT in (await _texts(conn))[0]
        probe = await portal_probes.get(conn, ISSUER_RUC)
    assert probe is not None
    assert probe.report is not None


async def test_approval_in_flight_when_the_probe_ends_still_posts_the_report(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D219: the probe's end waits for an uncommitted [Aprobar] instead of dropping its report."""
    invoice_id = await _world(db_pool, approved=False)
    handler = _handler(db_pool, FakeProber(), tmp_path)
    async with db_pool.connection() as conn:
        async with conn.transaction():
            await taught_links.decide(conn, ISSUER_RUC, 1, True)
            ending = asyncio.create_task(handler(_job(invoice_id)))
            done, _ = await asyncio.wait({ending}, timeout=1)
            assert not done
        await ending
        assert await _github_ops(conn) == ["create_issue", "probe_report"]


async def _until_a_backend_waits_on_a_lock(pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """Return once another backend of this database is blocked on a lock."""
    async with asyncio.timeout(10), pool.connection() as conn:
        await conn.set_autocommit(True)
        try:
            while True:
                cur = await conn.execute(
                    "SELECT 1 FROM pg_stat_activity "
                    "WHERE datname = current_database() AND wait_event_type = 'Lock'"
                )
                if await cur.fetchone() is not None:
                    return
                await asyncio.sleep(0.05)
        finally:
            await conn.set_autocommit(False)


async def test_probe_end_locks_the_link_before_the_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D219: while a new link is being taught, the probe's end waits without holding the invoice."""
    invoice_id = await _world(db_pool, approved=False)
    handler = _handler(db_pool, FakeProber(), tmp_path)
    async with db_pool.connection() as conn:
        async with conn.transaction():
            await taught_links.propose(conn, ISSUER_RUC, f"{LINK_URL}/nuevo", SENDER)
            ending = asyncio.create_task(handler(_job(invoice_id)))
            await _until_a_backend_waits_on_a_lock(db_pool)
            await conn.execute("SELECT id FROM invoices WHERE id = %s FOR KEY SHARE NOWAIT", (invoice_id,))
        await ending


async def test_without_an_issue_the_answer_keeps_the_draft(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-S06, D193: with no gap yet, nothing goes to GitHub and the answer says the draft waits."""
    invoice_id = await _world(db_pool, gap=False)
    await _handler(db_pool, FakeProber(ProbeOutcome.CAPTCHA, ()), tmp_path)(_job(invoice_id))
    async with db_pool.connection() as conn:
        assert await _texts(conn) == [
            f"🔎 Abrí el portal de RUC {ISSUER_RUC}: pide un captcha que no puedo resolver. "
            "Guardo el borrador para el issue del portal."
        ]
        assert await _github_ops(conn) == []
        probe = await portal_probes.get(conn, ISSUER_RUC)
    assert probe is not None
    assert probe.state == "done"


async def test_busy_retries_after_15_minutes_1_hour_and_6_hours_then_fails_once(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D193: a busy portal is tried again after 15 min, 1 h and 6 h, then ends with one probe_failed."""
    invoice_id = await _world(db_pool)
    handler = _handler(db_pool, FakeProber(ProbeOutcome.BUSY, (), with_fields=False), tmp_path)
    for attempt, delay in enumerate(PROBE_RETRY_DELAYS, start=1):
        await handler(_job(invoice_id, attempt))
        async with db_pool.connection() as conn:
            due = await _jobs(conn, invoice_id, PORTAL_PROBE_STEP)
            assert len(due) == attempt
            assert delay.total_seconds() - SLACK_S < due[-1] <= delay.total_seconds()
            assert await _rules(conn) == []
            assert await _issue_held(conn)
            probe = await portal_probes.get(conn, ISSUER_RUC)
        assert probe is not None
        assert (probe.state, probe.tries) == ("queued", attempt)
    await handler(_job(invoice_id, len(PROBE_RETRY_DELAYS) + 1))
    async with db_pool.connection() as conn:
        assert len(await _jobs(conn, invoice_id, PORTAL_PROBE_STEP)) == len(PROBE_RETRY_DELAYS)
        assert await _rules(conn) == ["BR-S06_probe_failed"]
        assert await _github_ops(conn) == ["create_issue", "probe_report"]
        assert not await _issue_held(conn)
        probe = await portal_probes.get(conn, ISSUER_RUC)
    assert probe is not None
    assert (probe.state, probe.outcome) == ("done", "busy")
    assert _leftovers(tmp_path, invoice_id) == []


async def test_cancelled_while_probing_files_nothing_and_ends_the_probe(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D193: an invoice cancelled during the probe gets no file, and the probe ends and releases the issue."""
    invoice_id = await _world(db_pool)

    async def cancel() -> None:
        async with db_pool.connection() as conn, conn.transaction():
            await set_state(conn, invoice_id, CANCELLED, rule_id="BR-D06")

    await _handler(db_pool, FakeProber(during=cancel), tmp_path)(_job(invoice_id))
    async with db_pool.connection() as conn:
        assert await _state(conn, invoice_id) == CANCELLED
        assert await _jobs(conn, invoice_id, DELIVER_STEP) == []
        assert await _file_kinds(conn, invoice_id) == []
        assert not await _issue_held(conn)
        probe = await portal_probes.get(conn, ISSUER_RUC)
    assert probe is not None
    assert probe.state == "done"
    assert _leftovers(tmp_path, invoice_id) == []


async def test_invoice_already_delivering_from_another_fetcher_gets_no_file(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D193: an invoice another fetcher moved to DELIVERING during the probe is not filed again."""
    invoice_id = await _world(db_pool)

    async def deliver_elsewhere() -> None:
        async with db_pool.connection() as conn, conn.transaction():
            await set_state(conn, invoice_id, DELIVERING)

    await _handler(db_pool, FakeProber(during=deliver_elsewhere), tmp_path)(_job(invoice_id))
    async with db_pool.connection() as conn:
        assert await _state(conn, invoice_id) == DELIVERING
        assert await _jobs(conn, invoice_id, DELIVER_STEP) == []
        assert await _file_kinds(conn, invoice_id) == []
        assert "BR-S06_probe_filed" not in await _rules(conn)
        assert not await _issue_held(conn)
    assert _leftovers(tmp_path, invoice_id) == []


async def test_invoice_that_left_before_the_probe_ends_it_without_opening_the_link(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D193: an invoice already out of the waiting states ends its probe as technical and probes nothing."""
    invoice_id = await _world(db_pool, state=DELIVERING, rule_id=None)
    prober = FakeProber()
    await _handler(db_pool, prober, tmp_path)(_job(invoice_id))
    async with db_pool.connection() as conn:
        assert await _rules(conn) == []
        assert await _github_ops(conn) == ["create_issue"]
        assert not await _issue_held(conn)
        probe = await portal_probes.get(conn, ISSUER_RUC)
    assert probe is not None
    assert (probe.state, probe.outcome) == ("done", "technical")
    assert prober.urls == []
    assert _leftovers(tmp_path, invoice_id) == []


async def test_link_replaced_while_probing_writes_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D193: a probe whose link version moved on writes no file, message, report or release."""
    invoice_id = await _world(db_pool)

    async def replace_link() -> None:
        async with db_pool.connection() as conn, conn.transaction():
            await portal_probes.start(conn, ISSUER_RUC, 2, invoice_id)

    await _handler(db_pool, FakeProber(during=replace_link), tmp_path)(_job(invoice_id))
    async with db_pool.connection() as conn:
        assert await _state(conn, invoice_id) == MANUAL_REQUIRED
        assert await _rules(conn) == []
        assert await _github_ops(conn) == ["create_issue"]
        assert await _issue_held(conn)
        assert await _jobs(conn, invoice_id, DELIVER_STEP) == []
        probe = await portal_probes.get(conn, ISSUER_RUC)
    assert probe is not None
    assert (probe.state, probe.link_version, probe.tries) == ("queued", 2, 0)
    assert _leftovers(tmp_path, invoice_id) == []


async def test_job_run_twice_gives_one_message_and_one_deliver_job(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D193: two runs of the same job, one after the other or together, file the invoice once."""
    invoice_id = await _world(db_pool)
    handler = _handler(db_pool, FakeProber(), tmp_path)
    await asyncio.gather(handler(_job(invoice_id, 1)), handler(_job(invoice_id, 1)))
    await handler(_job(invoice_id, 1))
    async with db_pool.connection() as conn:
        assert await _rules(conn) == ["BR-S06_probe_filed"]
        assert len(await _jobs(conn, invoice_id, DELIVER_STEP)) == 1
        assert await _file_kinds(conn, invoice_id) == ["pdf"]
        assert await _github_ops(conn) == ["create_issue", "probe_report"]
    assert len([path for path in _leftovers(tmp_path, invoice_id) if path.is_file()]) == 1


async def test_job_without_a_queued_probe_ends_quietly(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D193: an invoice with no queued probe is left alone and nothing is probed."""
    invoice_id = await _world(db_pool)
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM portal_probes")
    prober = FakeProber()
    await _handler(db_pool, prober, tmp_path)(_job(invoice_id))
    async with db_pool.connection() as conn:
        assert await _rules(conn) == []
        assert await _issue_held(conn)
    assert prober.urls == []
    assert _leftovers(tmp_path, invoice_id) == []


async def test_prober_exception_ends_the_probe_and_leaves_the_invoice_waiting(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D193, BR-S03: a prober that raises ends the probe as technical; the invoice keeps waiting."""
    invoice_id = await _world(db_pool)
    prober = FakeProber(error=RuntimeError("synthetic probe failure"))
    await _handler(db_pool, prober, tmp_path)(_job(invoice_id))
    async with db_pool.connection() as conn:
        assert await _state(conn, invoice_id) == MANUAL_REQUIRED
        assert await _rules(conn) == ["BR-S06_probe_failed"]
        assert not await _issue_held(conn)
        probe = await portal_probes.get(conn, ISSUER_RUC)
    assert probe is not None
    assert (probe.state, probe.outcome) == ("done", "technical")
    assert _leftovers(tmp_path, invoice_id) == []


async def test_prober_exception_logs_no_error_text(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-9.12: the log line for a failed probe names the error class, not its text."""
    invoice_id = await _world(db_pool)
    prober = FakeProber(error=RuntimeError("fallo con +51999888777"))
    with caplog.at_level("ERROR"):
        await _handler(db_pool, prober, tmp_path)(_job(invoice_id))
    assert "RuntimeError" in caplog.text
    assert "+51999888777" not in caplog.text


async def test_a_probe_out_of_time_ends_as_technical(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D193, BR-O07: the probe ends itself short of the job's lease, so it never fails the invoice."""
    invoice_id = await _world(db_pool)
    monkeypatch.setattr(portal_probe, "JOB_LEASE_S", portal_probe.JOB_LEASE_MARGIN_S)

    await _handler(db_pool, FakeProber(), tmp_path)(_job(invoice_id))

    async with db_pool.connection() as conn:
        assert await _state(conn, invoice_id) == MANUAL_REQUIRED
        probe = await portal_probes.get(conn, ISSUER_RUC)
    assert probe is not None
    assert (probe.state, probe.outcome) == ("done", "technical")


async def test_link_no_longer_approved_ends_the_probe_without_opening_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D193, D219: a rejected link ends the probe as technical, files nothing, releases the issue."""
    invoice_id = await _world(db_pool)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE taught_links SET state = 'rejected'")
    prober = FakeProber()
    await _handler(db_pool, prober, tmp_path)(_job(invoice_id))
    async with db_pool.connection() as conn:
        assert await _state(conn, invoice_id) == MANUAL_REQUIRED
        assert await _rules(conn) == []
        assert not await _issue_held(conn)
        probe = await portal_probes.get(conn, ISSUER_RUC)
    assert probe is not None
    assert (probe.state, probe.outcome) == ("done", "technical")
    assert prober.urls == []


async def test_probe_runs_while_the_link_is_still_proposed(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D219: a probe started at once on a link still `proposed` runs."""
    invoice_id = await _world(db_pool)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE taught_links SET state = 'proposed', approved_at = NULL")
    prober = FakeProber()
    await _handler(db_pool, prober, tmp_path)(_job(invoice_id))
    async with db_pool.connection() as conn:
        probe = await portal_probes.get(conn, ISSUER_RUC)
    assert prober.urls == [LINK_URL]
    assert probe is not None
    assert (probe.state, probe.outcome) == ("done", "ok")


async def test_probe_uses_the_approved_link_without_a_session(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D193: the prober gets the approved URL with any session address removed."""
    invoice_id = await _world(db_pool)
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE taught_links SET url = %s WHERE ruc_emisor = %s",
            ("https://portal.example.pe/(S(abc123))/consulta", ISSUER_RUC),
        )
    prober = FakeProber(ProbeOutcome.CAPTCHA, ())
    await _handler(db_pool, prober, tmp_path)(_job(invoice_id))
    assert prober.urls == ["https://portal.example.pe/consulta"]


async def test_fetching_docs_invoice_is_filed_like_a_manual_one(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D193: a probe for an invoice still in FETCHING_DOCS files it like one in MANUAL_REQUIRED."""
    invoice_id = await _world(db_pool, state=FETCHING_DOCS, rule_id=None)
    await _handler(db_pool, FakeProber(), tmp_path)(_job(invoice_id))
    async with db_pool.connection() as conn:
        assert await _state(conn, invoice_id) == DELIVERING


def _draftable_prober() -> FakeProber:
    """Return a prober whose report is complete enough for ``draft_portal`` (D219)."""
    prober = FakeProber()
    prober.draftable = True
    return prober


async def _learned(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> learned_portals.LearnedPortal | None:
    """Return the learned entry of the issuer, or None."""
    async with pool.connection() as conn:
        return await learned_portals.get(conn, ISSUER_RUC)


async def test_filed_probe_on_a_proposed_link_saves_a_worked_entry(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D219: a filed probe whose report drafts an entry saves it as worked and tells the admins."""
    invoice_id = await _world(db_pool, approved=False)
    await _handler(db_pool, _draftable_prober(), tmp_path)(_job(invoice_id))
    learned = await _learned(db_pool)
    assert learned is not None
    assert learned.state == learned_portals.WORKED
    async with db_pool.connection() as conn:
        texts = await _texts(conn)
    assert len(texts) == 1
    assert texts[0].endswith("\n" + PROBE_LEARNED_WORKED)
    assert "[Aprobar]" in texts[0]


async def test_filed_probe_on_an_approved_link_saves_an_approved_entry(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D219: the entry of an already approved link is saved as approved and says so."""
    invoice_id = await _world(db_pool)
    await _handler(db_pool, _draftable_prober(), tmp_path)(_job(invoice_id))
    learned = await _learned(db_pool)
    assert learned is not None
    assert learned.state == learned_portals.APPROVED
    async with db_pool.connection() as conn:
        texts = await _texts(conn)
    assert texts[0].endswith("\n" + PROBE_LEARNED_APPROVED)


async def test_probe_whose_files_do_not_cover_the_flow_saves_no_entry(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D219: files that do not cover the flow are not filed, so nothing is learned."""
    invoice_id = await _world(db_pool)
    cfg = _config(("pdf", "xml"))
    await _handler(db_pool, _draftable_prober(), tmp_path, cfg=cfg)(_job(invoice_id))
    assert await _learned(db_pool) is None
    async with db_pool.connection() as conn:
        assert await _rules(conn) != ["BR-S06_probe_filed"]


async def test_filed_probe_without_a_draftable_report_saves_no_entry(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D219: a filed probe whose report has no submit saves no entry and the message is unchanged."""
    invoice_id = await _world(db_pool)
    await _handler(db_pool, FakeProber(), tmp_path)(_job(invoice_id))
    assert await _learned(db_pool) is None
    async with db_pool.connection() as conn:
        assert await _texts(conn) == [
            MESSAGES["BR-S06_probe_filed"].format(ruc_emisor=ISSUER_RUC, id=invoice_id)
        ]


def _captcha_prober(**captcha: Any) -> FakeProber:
    """Return a prober that stops at a captcha with a complete form and the given captcha keys (D219)."""
    prober = FakeProber(ProbeOutcome.CAPTCHA, ())
    prober.draftable = True
    prober.captcha = captcha
    return prober


_IMAGE_CAPTCHA = {"captcha": "image", "captcha_image": "img[src*='captcha' i]", "captcha_input": "#codigo"}


@pytest.mark.parametrize("state", [MANUAL_REQUIRED, FETCHING_DOCS])
async def test_image_captcha_probe_saves_a_trial_entry_and_refetches(
    state: str, db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D219: a captcha probe with both selectors saves a trial entry and sends the invoice to one fetch."""
    invoice_id = await _world(
        db_pool, state=state, rule_id="BR-F07" if state == MANUAL_REQUIRED else None, approved=False
    )
    await _handler(db_pool, _captcha_prober(**_IMAGE_CAPTCHA), tmp_path)(_job(invoice_id))
    learned = await _learned(db_pool)
    assert learned is not None
    assert learned.state == learned_portals.TRIAL
    async with db_pool.connection() as conn:
        assert await _state(conn, invoice_id) == FETCHING_DOCS
        assert len(await _jobs(conn, invoice_id, FETCH_STEP)) == 1
        assert await _rules(conn) == []
        assert await _github_ops(conn) == ["create_issue"]
        assert not await _issue_held(conn)
        probe = await portal_probes.get(conn, ISSUER_RUC)
    assert probe is not None
    assert (probe.state, probe.outcome) == ("done", "captcha")


async def test_image_captcha_probe_on_an_approved_link_saves_an_approved_entry(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D219: the captcha entry of an already approved link is saved as approved."""
    invoice_id = await _world(db_pool)
    await _handler(db_pool, _captcha_prober(**_IMAGE_CAPTCHA), tmp_path)(_job(invoice_id))
    learned = await _learned(db_pool)
    assert learned is not None
    assert learned.state == learned_portals.APPROVED


async def test_recaptcha_probe_saves_no_entry_and_answers_probe_form(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D219: a reCAPTCHA probe has no entry, so it saves nothing and answers BR-S06_probe_form as before."""
    invoice_id = await _world(db_pool)
    await _handler(db_pool, _captcha_prober(captcha="recaptcha"), tmp_path)(_job(invoice_id))
    assert await _learned(db_pool) is None
    async with db_pool.connection() as conn:
        assert await _state(conn, invoice_id) == MANUAL_REQUIRED
        assert await _jobs(conn, invoice_id, FETCH_STEP) == []
        assert await _rules(conn) == ["BR-S06_probe_form"]


async def test_not_found_probe_sends_the_sender_the_portal_and_the_values(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D219: a probe that ends not_found sends BR-F22 with the link and BR-F21's line."""
    invoice_id = await _world(db_pool)
    await _handler(db_pool, FakeProber(), tmp_path, matching=False)(_job(invoice_id))
    async with db_pool.connection() as conn:
        rows = await _sender_rows(conn)
    assert len(rows) == 1
    text = rows[0]["text"]
    assert text.startswith("No pude consultar el portal de este emisor automáticamente.")
    assert text.endswith("Copia estos datos: RUC 20000000001 · Factura F001-15160 · 13/11/2026 · S/ 49.90")
    assert [(link["title"], link["url"]) for link in rows[0]["links"]] == [("🔗 Abrir el portal", LINK_URL)]


@pytest.mark.parametrize("outcome", [ProbeOutcome.NO_SUBMIT, ProbeOutcome.GUARD_BLOCKED])
async def test_other_failed_probes_send_the_sender_the_portal(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, outcome: ProbeOutcome
) -> None:
    """BR-F22: any probe that files nothing and is not busy or technical sends BR-F22."""
    invoice_id = await _world(db_pool)
    await _handler(db_pool, FakeProber(outcome), tmp_path, matching=False)(_job(invoice_id))
    async with db_pool.connection() as conn:
        assert len(await _sender_rows(conn)) == 1


async def test_busy_probe_sends_the_sender_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D219: a busy probe that has used its tries ends without BR-F22."""
    invoice_id = await _world(db_pool)
    async with db_pool.connection() as conn:
        for _ in PROBE_RETRY_DELAYS:
            await portal_probes.count_try(conn, ISSUER_RUC, 1)
    await _handler(db_pool, FakeProber(ProbeOutcome.BUSY), tmp_path)(_job(invoice_id))
    async with db_pool.connection() as conn:
        assert await _sender_rows(conn) == []


_NO_PDF_UPLOAD = {"manual_uploads": []}


def _blocked(reason: GuardReason) -> FakeProber:
    """Return a prober whose probe was ended by the guard for ``reason`` (D270)."""
    prober = FakeProber(ProbeOutcome.GUARD_BLOCKED, ())
    prober.guard_reason = reason
    return prober


def _person_prober(motivo: str) -> FakeProber:
    """Return a prober whose probe ended on a page only a person can use, for ``motivo`` (D270)."""
    if motivo == "captcha":
        return _captcha_prober(captcha="recaptcha")
    return _blocked(GuardReason.HTTP_NOT_ALLOWED)


@pytest.mark.parametrize(
    ("motivo", "words"), [("captcha", "pide un captcha"), ("no_https", "su página no usa conexión segura")]
)
async def test_person_only_probe_tells_the_sender_the_reason_and_asks_for_the_pdf(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, motivo: str, words: str
) -> None:
    """BR-F22 (D270): a page only a person can use is named with its reason, and the PDF is asked for."""
    invoice_id = await _world(db_pool)
    await _handler(db_pool, _person_prober(motivo), tmp_path)(_job(invoice_id))
    async with db_pool.connection() as conn:
        rows = await _sender_rows(conn)
    assert len(rows) == 1
    head = f"👤 El portal de este emisor solo lo puede usar una persona ({words}). {PERSON_ONLY_REQUEST}"
    assert rows[0]["text"].startswith(head)
    assert rows[0]["text"].endswith("S/ 49.90")  # BR-F21's line follows
    assert [link["url"] for link in rows[0]["links"]] == [LINK_URL]


async def test_person_only_probe_asks_nothing_when_the_flow_takes_no_pdf_upload(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-F22 (D270): a flow whose manual_uploads lacks pdf gets the statement without the request."""
    cfg = _config()
    flow = cfg.flows[FLOW].model_copy(update=_NO_PDF_UPLOAD)
    cfg = cfg.model_copy(update={"flows": {**cfg.flows, FLOW: flow}})
    invoice_id = await _world(db_pool)
    await _handler(db_pool, _person_prober("captcha"), tmp_path, cfg=cfg)(_job(invoice_id))
    async with db_pool.connection() as conn:
        rows = await _sender_rows(conn)
    assert PERSON_ONLY_REQUEST not in rows[0]["text"]
    assert rows[0]["text"].startswith(
        "👤 El portal de este emisor solo lo puede usar una persona (pide un captcha)."
    )


@pytest.mark.parametrize("filed_state", [DONE, BATCHED])
async def test_probe_on_a_done_receipt_flags_the_store_person_only_and_changes_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, filed_state: str
) -> None:
    """D273, D270: a reCAPTCHA probe on a DONE receipt closes the gap and changes and sends nothing."""
    invoice_id = await _world(db_pool, state=filed_state, rule_id=None)
    await _handler(db_pool, _person_prober("captcha"), tmp_path)(_job(invoice_id))
    async with db_pool.connection() as conn:
        link = await taught_links.get(conn, ISSUER_RUC)
        assert link is not None
        reason = await person_only_reason(conn, link)
        gap = await get_gap(conn, GAP_FINGERPRINT)
        assert await _state(conn, invoice_id) == filed_state
        assert await _sender_rows(conn) == []
        assert await _jobs(conn, invoice_id, FETCH_STEP) == []
    assert reason is not None
    assert gap is not None
    assert gap.state == "closed"
    assert _leftovers(tmp_path, invoice_id) == []


async def test_probe_on_a_done_receipt_that_works_files_nothing_and_does_not_fetch_again(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D273: a probe that finds files on a DONE receipt files none and queues no fetch."""
    invoice_id = await _world(db_pool, state=DONE, rule_id=None)
    await _handler(db_pool, FakeProber(), tmp_path)(_job(invoice_id))
    async with db_pool.connection() as conn:
        probe = await portal_probes.get(conn, ISSUER_RUC)
        assert await _state(conn, invoice_id) == DONE
        assert await _file_kinds(conn, invoice_id) == []
        assert await _jobs(conn, invoice_id, FETCH_STEP) == []
        assert await _jobs(conn, invoice_id, DELIVER_STEP) == []
        assert await _sender_rows(conn) == []
    assert probe is not None
    assert probe.state == "done"


async def test_probe_on_a_cancelled_receipt_is_not_made(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D273: a CANCELLED receipt is not looked at: the probe ends as technical without opening the link."""
    invoice_id = await _world(db_pool, state=CANCELLED)
    prober = FakeProber()
    await _handler(db_pool, prober, tmp_path)(_job(invoice_id))
    async with db_pool.connection() as conn:
        probe = await portal_probes.get(conn, ISSUER_RUC)
    assert prober.urls == []
    assert probe is not None
    assert (probe.state, probe.outcome) == ("done", "technical")


async def test_probe_on_a_done_receipt_that_works_saves_the_entry(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D273, D219: a look at a filed receipt that finds files still teaches the fetch what worked."""
    invoice_id = await _world(db_pool, state=DONE, rule_id=None)
    await _handler(db_pool, _draftable_prober(), tmp_path)(_job(invoice_id))
    learned = await _learned(db_pool)
    assert learned is not None
    assert learned.state == learned_portals.APPROVED
    async with db_pool.connection() as conn:
        assert await _state(conn, invoice_id) == DONE
        assert await _file_kinds(conn, invoice_id) == []
        texts = await _texts(conn)
    assert texts == [
        PROBE_LOOKED.format(ruc_emisor=ISSUER_RUC, id=invoice_id) + "\n" + PROBE_LEARNED_APPROVED
    ]


async def test_look_on_an_unapproved_link_learns_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D273 (audit 2026-12-30): a look at a filed receipt saves no entry for a link nobody approved."""
    invoice_id = await _world(db_pool, state=DONE, rule_id=None, approved=False)
    await _handler(db_pool, _draftable_prober(), tmp_path)(_job(invoice_id))
    assert await _learned(db_pool) is None


async def test_busy_look_at_a_done_receipt_is_tried_again_later(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D273, D193: a busy portal on a look is retried like a waiting receipt, and the receipt stays DONE."""
    invoice_id = await _world(db_pool, state=DONE, rule_id=None)
    handler = _handler(db_pool, FakeProber(ProbeOutcome.BUSY, (), with_fields=False), tmp_path)
    await handler(_job(invoice_id))
    async with db_pool.connection() as conn:
        due = await _jobs(conn, invoice_id, PORTAL_PROBE_STEP)
        probe = await portal_probes.get(conn, ISSUER_RUC)
        assert await _state(conn, invoice_id) == DONE
    assert len(due) == 1
    assert probe is not None
    assert (probe.state, probe.tries) == ("queued", 1)


@pytest.mark.parametrize(
    "prober",
    [
        FakeProber(ProbeOutcome.LOGIN_ONLY),
        _blocked(GuardReason.UNRESOLVABLE),
        FakeProber(ProbeOutcome.NO_SUBMIT),
    ],
)
async def test_a_not_yet_probe_keeps_the_plain_sender_text(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, prober: FakeProber
) -> None:
    """BR-F22 (D270): login_only, a DNS failure and any other outcome stay "not yet", as before."""
    invoice_id = await _world(db_pool)
    await _handler(db_pool, prober, tmp_path, matching=False)(_job(invoice_id))
    async with db_pool.connection() as conn:
        rows = await _sender_rows(conn)
    assert rows[0]["text"].startswith(MESSAGES["BR-F22"].format(razon_social="este emisor"))


async def test_the_probe_does_not_write_to_another_profile_before_approval(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-F22 (D270): before approval only the profile that proposed the link hears the probe's result."""
    invoice_id = await _world(db_pool, approved=False, proposer="asistente")
    await _handler(db_pool, FakeProber(ProbeOutcome.NO_SUBMIT), tmp_path)(_job(invoice_id))
    async with db_pool.connection() as conn:
        assert await _sender_rows(conn) == []


async def test_the_probe_writes_to_the_proposer_before_approval(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-F22 (D270): the invoice's sender who proposed the link hears it even before approval."""
    invoice_id = await _world(db_pool, approved=False)
    await _handler(db_pool, FakeProber(ProbeOutcome.NO_SUBMIT), tmp_path, matching=False)(_job(invoice_id))
    async with db_pool.connection() as conn:
        assert len(await _sender_rows(conn)) == 1


async def test_the_probe_writes_to_anyone_once_the_link_is_approved(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-F22 (D270): an approved link is the store's, so the sender hears it whoever proposed it."""
    invoice_id = await _world(db_pool, approved=True, proposer="asistente")
    await _handler(db_pool, FakeProber(ProbeOutcome.NO_SUBMIT), tmp_path, matching=False)(_job(invoice_id))
    async with db_pool.connection() as conn:
        assert len(await _sender_rows(conn)) == 1


async def test_a_person_only_probe_of_an_approved_link_closes_the_gap(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-11.9, D257, D270: nobody can add a person-only portal, so its gap closes, not ignored."""
    invoice_id = await _world(db_pool)
    await _handler(db_pool, _person_prober("captcha"), tmp_path)(_job(invoice_id))
    async with db_pool.connection() as conn:
        gap = await get_gap(conn, GAP_FINGERPRINT)
    assert gap is not None
    assert gap.state == "closed"


async def test_a_not_yet_probe_leaves_the_gap_open(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-11.9, D257, D270: a login-only page is "not yet", so its gap stays as before."""
    invoice_id = await _world(db_pool)
    await _handler(db_pool, FakeProber(ProbeOutcome.LOGIN_ONLY), tmp_path)(_job(invoice_id))
    async with db_pool.connection() as conn:
        gap = await get_gap(conn, GAP_FINGERPRINT)
    assert gap is not None
    assert gap.state == "open"


async def test_a_person_only_probe_of_a_link_not_yet_approved_keeps_the_gap(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D270: the verdict counts only for an approved link, so the gap waits for the owner's press."""
    invoice_id = await _world(db_pool, approved=False)
    await _handler(db_pool, _person_prober("captcha"), tmp_path)(_job(invoice_id))
    async with db_pool.connection() as conn:
        gap = await get_gap(conn, GAP_FINGERPRINT)
    assert gap is not None
    assert gap.state == "open"
