"""Integration tests for the deliver job handler (R-7.1 to R-7.8, R-8.1, R-9.4, BR-D03, BR-D07,
BR-D10, D88, D89).

The folder is an in-memory fake :class:`Drive`; the assisted mode is the real :class:`DryRun`
writing under ``tmp_path`` and the automatic mode is a fake that records its sends. Postgres is
real.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.auth.msal_cache import AuthRequired
from invoicebot.channels.base import InboundMessage
from invoicebot.channels.buttons import button_id, command_button_id
from invoicebot.config.loader import load_config
from invoicebot.config.models import (
    Brand,
    Config,
    ExcelTemplateSink,
    MailerSink,
    OneDriveFolderSink,
    Store,
    StoreDirectory,
)
from invoicebot.extract.confirm import confirmed_by_sunat
from invoicebot.extract.fields import Field, Reading
from invoicebot.pipeline.deliver import (
    DELIVER_STEP,
    DeliverContext,
    make_deliver_handler,
    make_resend_handler,
)
from invoicebot.pipeline.intake import handle_inbound
from invoicebot.pipeline.resume import resume_waiting
from invoicebot.pipeline.steps import RESEND_EML_STEP, RESEND_LAPTOP_STEP
from invoicebot.queue.jobs import Job
from invoicebot.queue.outbox import last_rule
from invoicebot.queue.worker import Handler
from invoicebot.rules.messages_es import BUTTON_RETRY, BUTTON_VIA_LAPTOP, MESSAGES
from invoicebot.sinks.base import OutgoingMail
from invoicebot.sinks.laptop_job import LaptopJob, job_hmac
from invoicebot.sinks.mailer import DryRun, LaptopOutlook
from invoicebot.sinks.onedrive import FolderMissing, GraphError, GraphTransient
from invoicebot.store.flow_b import (
    get_batch_state,
    load_flow_data,
    load_sent_batch,
    merge_flow_data,
    open_batch,
    set_batch_state,
)
from invoicebot.store.invoices import (
    FileRecord,
    add_file,
    create_invoice,
    get_file_path,
    save_reading,
    set_flow,
    set_state,
)
from invoicebot.store.mail_jobs import add_mail_job
from xlsx_factory import build_template

pytestmark = pytest.mark.asyncio(loop_scope="session")

EXAMPLE = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
FLOW = "work_microsoft"
FLOW_WITHOUT_FOLDER = "personal_google"
PROFILE = "yo"
# From tests/synthetic_rucs.txt; no real RUC appears here.
STORE_RUC = "20000000001"
COMERCIO = "LaLena"
SECOND_COMERCIO = "Local Dos"
SERIE = "F001"
NUMERO = "15160"
FECHA = date(2026, 11, 5)
FOLDER_PREFIX = "2026-11-Support_"
PDF_BYTES = b"%PDF-1.4 synthetic invoice\n"
#: The browser link the fake drive gives every folder (D194).
FAKE_FOLDER_URL = "https://onedrive.live.com/?id=FAKE"
XML_BYTES = b"""<?xml version="1.0" encoding="UTF-8"?>
<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2">
  <ID>F001-15160</ID>
  <IssueDate>2026-11-05</IssueDate>
  <InvoiceTypeCode>01</InvoiceTypeCode>
  <AccountingSupplierParty>
    <Party>
      <PartyIdentification><ID>20000000001</ID></PartyIdentification>
      <PartyLegalEntity><RegistrationName>Restaurante La Lena S.A.C.</RegistrationName></PartyLegalEntity>
    </Party>
  </AccountingSupplierParty>
  <TaxTotal><TaxAmount>7.61</TaxAmount></TaxTotal>
  <LegalMonetaryTotal>
    <LineExtensionAmount>40.00</LineExtensionAmount>
    <ChargeTotalAmount>4.00</ChargeTotalAmount>
    <PayableAmount>51.61</PayableAmount>
  </LegalMonetaryTotal>
</Invoice>
"""

#: The fixed time the laptop mode stamps on every job it writes here.
LAPTOP_NOW = datetime(2026, 11, 16, 12, 0, tzinfo=UTC)


def _laptop_clock() -> datetime:
    """Return the fixed time the laptop mode signs jobs with."""
    return LAPTOP_NOW


class FakeDrive:
    """An in-memory Drive: folders hold their entry names and uploads keep their bytes."""

    def __init__(
        self,
        folders: dict[str, list[str]] | None = None,
        web_url_error: Exception | None = None,
    ) -> None:
        self.folders = {path: list(names) for path, names in (folders or {}).items()}
        self.listings: list[str] = []
        self.created: list[tuple[str, str]] = []
        self.uploads: dict[str, bytes] = {}
        self.moves: list[tuple[str, str, str]] = []
        self.web_urls: list[str] = []
        self._web_url_error = web_url_error

    async def web_url(self, path: str) -> str:
        """Record the path and return the fake folder link, or raise the installed error (D194)."""
        self.web_urls.append(path)
        if self._web_url_error is not None:
            raise self._web_url_error
        return FAKE_FOLDER_URL

    async def list_names(self, path: str) -> list[str]:
        """Return the entries of a folder; a path that does not exist has none."""
        self.listings.append(path)
        return list(self.folders.get(path, []))

    async def create_folder(self, parent: str, name: str) -> None:
        """Record the creation and list the new folder under its parent."""
        self.created.append((parent, name))
        self.folders.setdefault(parent, []).append(name)

    async def upload(self, path: str, data: bytes) -> None:
        """Keep the file's bytes at its absolute path."""
        self.uploads[path] = data

    async def move(self, path: str, new_parent: str, new_name: str) -> None:
        """Record the move; the fake does not change its folders."""
        self.moves.append((path, new_parent, new_name))


class CrashingMode:
    """An assisted mode that fails after the folder is filed, standing in for a crash."""

    completion = "tap"
    done_rule = "BR-D08"

    async def deliver(self, invoice_id: int, mail: OutgoingMail, _folder_path: str) -> str | None:
        """Raise before writing any draft."""
        raise RuntimeError("synthetic crash before the mail step")


class FakeGraphMode:
    """An automatic mode that records each send instead of reaching Graph (D89)."""

    completion = "accepted"
    done_rule = "BR-D10"

    def __init__(self) -> None:
        self.calls: list[tuple[int, OutgoingMail]] = []

    async def deliver(self, invoice_id: int, mail: OutgoingMail, _folder_path: str) -> str | None:
        """Record the send; an automatic mode sends once per call (D89)."""
        self.calls.append((invoice_id, mail))
        return None


class SmtpLikeMode(FakeGraphMode):
    """An accepted mode that, like smtp, returns the sent mail's Message-ID (D207)."""

    def __init__(self, message_id: str | None) -> None:
        super().__init__()
        self._message_id = message_id

    async def deliver(self, invoice_id: int, mail: OutgoingMail, _folder_path: str) -> str | None:
        """Record the send and return the installed Message-ID."""
        await super().deliver(invoice_id, mail, _folder_path)
        return self._message_id


class FakeInboxRuleMode(FakeGraphMode):
    """An automatic mode whose done rule is BR-D13: Graph accepted the inbox_rule send (R-7.8)."""

    done_rule = "BR-D13"


class RaisingMode:
    """An automatic mode whose send raises the error the test installed (BR-D01, R-7.3, BR-D03)."""

    done_rule = "BR-D10"

    def __init__(self, error: Exception, completion: str = "accepted") -> None:
        self._error = error
        self.completion = completion

    async def deliver(self, invoice_id: int, mail: OutgoingMail, _folder_path: str) -> None:
        """Raise the installed error instead of sending."""
        raise self._error


class ObservingGraphMode:
    """An automatic mode that records the batch state it sees just before sending (D89)."""

    completion = "accepted"
    done_rule = "BR-D10"

    def __init__(self, pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
        self._pool = pool
        self.seen_state: str | None = None

    async def deliver(self, invoice_id: int, mail: OutgoingMail, _folder_path: str) -> None:
        """Read the batch's state; it must be ``sending`` before the send (D89)."""
        async with self._pool.connection() as conn:
            self.seen_state = await get_batch_state(conn, invoice_id)


class FailingJobUploadDrive(FakeDrive):
    """A drive whose laptop job upload fails with a final Graph error (BR-D03)."""

    async def upload(self, path: str, data: bytes) -> None:
        """Raise a 403 for the job file; every other upload succeeds."""
        if "/_outbox/" in path:
            raise GraphError(403)
        await super().upload(path, data)


class AuthRequiredDrive(FakeDrive):
    """A drive that reports the account must sign in before it lists a folder (BR-D01)."""

    async def list_names(self, path: str) -> list[str]:
        """Raise ``AuthRequired`` instead of listing the drive."""
        raise AuthRequired("personal")


class CancellingGraphMode:
    """An automatic mode that moves the invoice out of DELIVERING while it sends (R-7.5)."""

    completion = "accepted"
    done_rule = "BR-D10"

    def __init__(self, pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
        self._pool = pool

    async def deliver(self, invoice_id: int, mail: OutgoingMail, _folder_path: str) -> None:
        """Cancel the invoice during the send."""
        async with self._pool.connection() as conn, conn.transaction():
            await set_state(conn, invoice_id, "CANCELLED", rule_id="BR-E05")


def _xml_for_buyer(buyer: str) -> bytes:
    """Return the synthetic XML naming ``buyer`` as its customer."""
    party = (
        "<AccountingCustomerParty><Party><PartyIdentification>"
        f"<ID>{buyer}</ID></PartyIdentification></Party></AccountingCustomerParty>"
    )
    return XML_BYTES.replace(b"<TaxTotal>", party.encode() + b"<TaxTotal>")


async def _replace_xml(pool: AsyncConnectionPool[AsyncConnection[Any]], invoice_id: int, data: bytes) -> None:
    """Overwrite the invoice's stored XML file with ``data``."""
    async with pool.connection() as conn:
        path = await get_file_path(conn, invoice_id, "xml")
    assert path is not None
    await asyncio.to_thread(Path(path).write_bytes, data)


def _field(value: str) -> Field:
    return Field(value=value, source="qr", confidence=1.0)


def _reading() -> Reading:
    """Build a complete synthetic reading for a flow B invoice."""
    return Reading(
        fields={
            "ruc_emisor": _field(STORE_RUC),
            "tipo": _field("01"),
            "serie": _field(SERIE),
            "numero": _field(NUMERO),
            "total": _field("51.61"),
            "fecha_emision": _field(FECHA.isoformat()),
        },
        document_url=None,
    )


def _directory() -> StoreDirectory:
    """Return a store directory with one store whose only brand is COMERCIO."""
    store = Store(
        ruc=STORE_RUC,
        razon_social="Comercio Sintetico",
        tipo="01",
        brands=[Brand(comercio=COMERCIO)],
        portal=None,
    )
    return StoreDirectory(stores={STORE_RUC: store}, portals={})


def _two_brand_directory() -> StoreDirectory:
    """Return a store with two brands whose prefixes match neither the tested serie."""
    store = Store(
        ruc=STORE_RUC,
        razon_social="Comercio Sintetico",
        tipo="01",
        brands=[
            Brand(comercio=COMERCIO, serie_prefix=["A"]),
            Brand(comercio=SECOND_COMERCIO, serie_prefix=["B"]),
        ],
        portal=None,
    )
    return StoreDirectory(stores={STORE_RUC: store}, portals={})


def _config(tmp_path: Path, profile_id: str, mail_mode: str = "dry_run", send: str | None = None) -> Config:
    """Return example.yaml with a synthetic template, one mail mode, one profile and ``send`` if given."""
    cfg = load_config(EXAMPLE)
    template = build_template()
    template_path = tmp_path / "template.xlsx"
    template_path.write_bytes(template)
    sinks: list[Any] = []
    for sink in cfg.flows[FLOW].sinks:
        if isinstance(sink, ExcelTemplateSink):
            sink = sink.model_copy(
                update={
                    "template": template_path,
                    "template_sha256": hashlib.sha256(template).hexdigest(),
                }
            )
        elif isinstance(sink, MailerSink):
            update: dict[str, Any] = {"modes": [mail_mode]}
            if send is not None:
                update["send"] = send
            sink = sink.model_copy(update=update)
        sinks.append(sink)
    flow = cfg.flows[FLOW].model_copy(
        update={"sinks": sinks, "chat_documents": []}
    )  # D206: off unless a test opts in
    return cfg.model_copy(
        update={
            "flows": {**cfg.flows, FLOW: flow},
            "profiles": {profile_id: cfg.profiles[PROFILE]},
        }
    )


def _with_chat_documents(cfg: Config, kinds: list[Any]) -> Config:
    """Return ``cfg`` with the work flow keeping ``kinds`` for [📎 Ver documentos] (D206)."""
    flow = cfg.flows[FLOW].model_copy(update={"chat_documents": kinds})
    return cfg.model_copy(update={"flows": {**cfg.flows, FLOW: flow}})


def _config_with_admins(cfg: Config, profile_id: str, admin_ids: list[str]) -> Config:
    """Return cfg whose sender is not an admin and which has one admin profile per id (BR-D01)."""
    sender = cfg.profiles[profile_id].model_copy(update={"admin": False})
    profiles = {profile_id: sender}
    for admin_id in admin_ids:
        profiles[admin_id] = sender.model_copy(update={"admin": True})
    return cfg.model_copy(update={"profiles": profiles})


def _config_with_bad_template(cfg: Config) -> Config:
    """Return cfg whose Excel sink pins a SHA-256 the template cannot match (BR-D02)."""
    sinks: list[Any] = []
    for sink in cfg.flows[FLOW].sinks:
        if isinstance(sink, ExcelTemplateSink):
            sink = sink.model_copy(update={"template_sha256": "0" * 64})
        sinks.append(sink)
    flow = cfg.flows[FLOW].model_copy(
        update={"sinks": sinks, "chat_documents": []}
    )  # D206: off unless a test opts in
    return cfg.model_copy(update={"flows": {**cfg.flows, FLOW: flow}})


def _job(invoice_id: int, step: str = DELIVER_STEP) -> Job:
    """Build the job the handler receives."""
    return Job(
        id=1,
        invoice_id=invoice_id,
        step=step,
        attempts=0,
        crashes=0,
        lease_until=datetime.now(UTC),
    )


def _handler(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    cfg: Config,
    drive: FakeDrive,
    data_dir: Path,
    mode: Any = None,
    mode_name: str = "dry_run",
) -> Handler:
    """Build the deliver handler with the given mode, assisted by default."""
    return make_deliver_handler(
        DeliverContext(
            pool,
            cfg,
            _directory(),
            drive,
            drive,
            {mode_name: mode or DryRun(data_dir)},
            data_dir,
            laptop_flows=frozenset(),
        )
    )


def _resend_handlers(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    cfg: Config,
    drive: FakeDrive,
    data_dir: Path,
    modes: dict[str, Any],
    laptop_flows: frozenset[str] = frozenset(),
) -> dict[str, Handler]:
    """Build the resend handlers with the given mail modes."""
    context = DeliverContext(
        pool, cfg, _directory(), drive, drive, modes, data_dir, laptop_flows=laptop_flows
    )
    return dict(make_resend_handler(context))


def _two_brand_handler(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    cfg: Config,
    drive: FakeDrive,
    data_dir: Path,
) -> Handler:
    """Build the assisted deliver handler against the two-brand store."""
    return make_deliver_handler(
        DeliverContext(
            pool,
            cfg,
            _two_brand_directory(),
            drive,
            drive,
            {"dry_run": DryRun(data_dir)},
            data_dir,
            laptop_flows=frozenset(),
        )
    )


async def _delivering_invoice(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    profile_id: str,
    *,
    state: str = "DELIVERING",
    flow: str = FLOW,
    flow_data: dict[str, Any] | None = None,
) -> int:
    """Create an invoice with a reading, a PDF and an XML, and return its id.

    Its total is above the flow's cap, so the sender's [Continuar] is stored unless ``flow_data``
    carries its own answers (R-7.13).
    """
    flow_data = {"answers": {"cap_ok": True, "cap_total": "51.61"}, **(flow_data or {})}
    pdf = tmp_path / f"{uuid4().hex}.pdf"
    pdf.write_bytes(PDF_BYTES)
    xml = tmp_path / f"{uuid4().hex}.xml"
    xml.write_bytes(XML_BYTES)
    async with pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, profile_id, "whatsapp")
        await save_reading(conn, invoice_id, _reading())
        await set_flow(conn, invoice_id, flow)
        await set_state(conn, invoice_id, state)
        for kind, path, data in (("pdf", pdf, PDF_BYTES), ("xml", xml, XML_BYTES)):
            await add_file(
                conn,
                invoice_id,
                FileRecord(
                    kind=kind,
                    local_path=str(path),
                    remote_ref=None,
                    sha256=hashlib.sha256(data).hexdigest(),
                    size=len(data),
                ),
            )
        await merge_flow_data(conn, invoice_id, flow_data)
    return invoice_id


async def _delivered_invoice(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    profile_id: str,
    *,
    state: str = "DONE",
    batch_state: str = "sent",
    flow_data: dict[str, Any] | None = None,
) -> int:
    """Create an invoice the deliver step already filed, with a saved folder and a batch."""
    folder = f"{FOLDER_PREFIX}1_{COMERCIO}"
    saved = {
        "folder": folder,
        "seq": 1,
        "folder_path": f"/Reembolsos/{folder}",
        "year": FECHA.year,
        "month": FECHA.month,
        **(flow_data or {}),
    }
    invoice_id = await _delivering_invoice(pool, tmp_path, profile_id, state=state, flow_data=saved)
    async with pool.connection() as conn, conn.transaction():
        batch_id = await open_batch(conn, invoice_id, FLOW, "prepared")
        await set_batch_state(conn, batch_id, batch_state)
    return invoice_id


async def _add_photo(
    pool: AsyncConnectionPool[AsyncConnection[Any]], invoice_id: int, tmp_path: Path
) -> Path:
    """Store a synthetic photo file for the invoice and return its local path."""
    photo = tmp_path / f"{uuid4().hex}.jpg"
    photo.write_bytes(b"\xff\xd8\xff synthetic photo\n")
    async with pool.connection() as conn, conn.transaction():
        await add_file(
            conn,
            invoice_id,
            FileRecord(
                kind="photo",
                local_path=str(photo),
                remote_ref=None,
                sha256=hashlib.sha256(photo.read_bytes()).hexdigest(),
                size=photo.stat().st_size,
            ),
        )
    return photo


async def _invoice_state(conn: AsyncConnection[Any], invoice_id: int) -> tuple[str, str | None]:
    cur = await conn.execute("SELECT state, rule_id FROM invoices WHERE id = %s", (invoice_id,))
    row = await cur.fetchone()
    assert row is not None
    return str(row[0]), row[1]


async def _jobs(conn: AsyncConnection[Any], invoice_id: int) -> list[str]:
    """Return the steps of the invoice's queued jobs, in insertion order."""
    cur = await conn.execute("SELECT step FROM jobs WHERE invoice_id = %s ORDER BY id", (invoice_id,))
    return [str(step) for (step,) in await cur.fetchall()]


async def _mail_jobs(conn: AsyncConnection[Any], invoice_id: int) -> list[str]:
    """Return the job ids of the invoice's laptop mail jobs (R-7.14)."""
    cur = await conn.execute(
        "SELECT job_id FROM mail_jobs WHERE invoice_id = %s ORDER BY job_id",
        (invoice_id,),
    )
    return [str(job_id) for (job_id,) in await cur.fetchall()]


async def _eml_files(conn: AsyncConnection[Any], invoice_id: int) -> list[str]:
    cur = await conn.execute(
        "SELECT local_path FROM files WHERE invoice_id = %s AND kind = 'eml' ORDER BY id",
        (invoice_id,),
    )
    return [str(row[0]) for row in await cur.fetchall()]


async def _outbox(conn: AsyncConnection[Any], profile_id: str) -> list[tuple[str, str | None, Any]]:
    cur = await conn.execute(
        """
        SELECT payload_json->>'text', payload_json->>'rule_id', payload_json->'buttons'
        FROM outbox
        WHERE "to" = %s
        ORDER BY id
        """,
        (profile_id,),
    )
    rows = await cur.fetchall()
    return [(str(text), rule_id, buttons) for text, rule_id, buttons in rows]


async def _outbox_links(conn: AsyncConnection[Any], profile_id: str) -> list[Any]:
    """Return the links of each queued message for the profile, in insertion order (D194)."""
    cur = await conn.execute(
        "SELECT payload_json->'links' FROM outbox WHERE \"to\" = %s ORDER BY id",
        (profile_id,),
    )
    return [links for (links,) in await cur.fetchall()]


async def _outbox_documents(conn: AsyncConnection[Any], profile_id: str) -> list[Any]:
    """Return the document of each queued message for the profile, in insertion order (D194)."""
    cur = await conn.execute(
        "SELECT payload_json->'document' FROM outbox WHERE \"to\" = %s ORDER BY id",
        (profile_id,),
    )
    return [document for (document,) in await cur.fetchall()]


def _draft_document(invoice_id: int, tmp_path: Path) -> dict[str, Any]:
    """Return the document payload D194 queues for the written .eml draft."""
    eml = tmp_path / "mail" / f"{invoice_id}.eml"
    return {
        "path": str(eml.resolve()),
        "filename": f"{SERIE}-{NUMERO}.eml",
        "mime": "message/rfc822",
        "size": eml.stat().st_size,
    }


def _retry_buttons(invoice_id: int) -> list[dict[str, str]]:
    """Return BR-D03's [Reintentar] button payload, which runs ``/reprocesar <id>`` (D190)."""
    return [{"id": command_button_id("reprocesar", str(invoice_id)), "title": BUTTON_RETRY}]


async def _clear_gaps(conn: AsyncConnection[Any]) -> None:
    """Delete every gap and invoice link so one test's raise cannot leak into another."""
    await conn.execute("DELETE FROM invoice_gaps")
    await conn.execute("DELETE FROM gaps")


async def _gaps(conn: AsyncConnection[Any]) -> list[tuple[str, str, int]]:
    """Return each gap's fingerprint, kind and count."""
    cur = await conn.execute("SELECT fingerprint, kind, count FROM gaps ORDER BY fingerprint")
    return [(str(fp), str(kind), int(count)) for fp, kind, count in await cur.fetchall()]


async def _gap_links(conn: AsyncConnection[Any], invoice_id: int) -> list[str]:
    """Return the fingerprints of the gaps linked to ``invoice_id``."""
    cur = await conn.execute(
        "SELECT fingerprint FROM invoice_gaps WHERE invoice_id = %s ORDER BY fingerprint",
        (invoice_id,),
    )
    return [str(row[0]) for row in await cur.fetchall()]


@pytest.mark.parametrize("answers", [{}, {"cap_ok": True, "cap_total": "50.50"}, {"cap_ok": True}])
async def test_a_higher_filed_total_asks_br_d06_before_filing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, answers: dict[str, Any]
) -> None:
    """R-7.13, BR-D06: an XML total above the cap that nobody accepted asks, and files nothing."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id)
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id, flow_data={"answers": answers})
    async with db_pool.connection() as conn, conn.transaction():
        lower = _reading()
        await save_reading(
            conn, invoice_id, replace(lower, fields={**lower.fields, "total": _field("40.00")})
        )
    drive = FakeDrive()

    await _handler(db_pool, cfg, drive, tmp_path)(_job(invoice_id))

    async with db_pool.connection() as conn:
        invoice = await _invoice_state(conn, invoice_id)
        stored = (await load_flow_data(conn, invoice_id))["answers"]
        outbox = await _outbox(conn, profile_id)
    assert invoice == ("CONFIRMING", "BR-D06")
    assert stored == {**answers, "cap_asked": "51.61"}
    assert [(rule_id, text) for text, rule_id, _ in outbox] == [
        ("BR-D06", MESSAGES["BR-D06"].format(total="51.61", cap="50.00"))
    ]
    assert drive.created == []
    assert drive.uploads == {}


@pytest.mark.parametrize("progress", ["accepted", "claimed", "saved"])
async def test_an_accepted_or_already_filed_invoice_is_not_asked_again(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, progress: str
) -> None:
    """R-7.13: an accept with no stored total counts for the read total; a claimed filing goes on."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id)
    claimed = {"answers": {}, "seq": 1, "year": FECHA.year, "month": FECHA.month}
    folder = f"{FOLDER_PREFIX}1_{COMERCIO}"
    flow_data: dict[str, Any] = {
        "accepted": {"answers": {"cap_ok": True}},
        "claimed": claimed,  # the number is committed, the uploads failed
        "saved": {**claimed, "folder": folder, "folder_path": f"/Reembolsos/{folder}"},
    }[progress]
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id, flow_data=flow_data)

    await _handler(db_pool, cfg, FakeDrive(), tmp_path)(_job(invoice_id))

    async with db_pool.connection() as conn:
        assert await _invoice_state(conn, invoice_id) == ("BATCHED", "BR-D07")


@pytest.mark.parametrize(
    ("answer", "state", "queued"),
    [("cancel", "CANCELLED", []), ("total=60.00", "ROUTING", ["route"])],
)
async def test_cancel_or_edit_leaves_the_delivery_cap_question(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    answer: str,
    state: str,
    queued: list[str],
) -> None:
    """R-7.13, BR-D06: [Cancelar] ends it and an edit routes again, both dropping nothing filed."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id)
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id, flow_data={"answers": {}})
    drive = FakeDrive()
    await _handler(db_pool, cfg, drive, tmp_path)(_job(invoice_id))
    pressed = answer == "cancel"
    msg = InboundMessage(
        channel="whatsapp",
        external_id=f"ext-{uuid4().hex}",
        profile_id=profile_id,
        sender_role="owner",
        button_id=button_id(invoice_id, answer) if pressed else None,
        text="" if pressed else answer,
        received_at=datetime.now(UTC),
    )

    async with db_pool.connection() as conn:
        await handle_inbound(conn, msg, max_queued_per_sender=5, media_max_bytes={}, timezone="America/Lima")
        invoice = await _invoice_state(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        stored = (await load_flow_data(conn, invoice_id))["answers"]

    assert invoice[0] == state
    assert jobs == queued
    assert "cap_total" not in stored
    assert pressed or "cap_asked" not in stored
    assert drive.created == []


async def test_continue_after_the_fetch_goes_back_to_delivery(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-7.13, BR-D06: [Continuar] queues deliver, not route, and the invoice is then filed."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id)
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id, flow_data={"answers": {}})
    drive = FakeDrive()
    handler = _handler(db_pool, cfg, drive, tmp_path)
    await handler(_job(invoice_id))
    press = InboundMessage(
        channel="whatsapp",
        external_id=f"ext-{uuid4().hex}",
        profile_id=profile_id,
        sender_role="owner",
        button_id=button_id(invoice_id, "continue"),
        received_at=datetime.now(UTC),
    )

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, press, max_queued_per_sender=5, media_max_bytes={}, timezone="America/Lima"
        )
        invoice = await _invoice_state(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        stored = (await load_flow_data(conn, invoice_id))["answers"]
    assert invoice[0] == "DELIVERING"
    assert jobs == ["deliver"]
    assert stored == {"cap_ok": True, "cap_total": "51.61"}

    await handler(_job(invoice_id))

    async with db_pool.connection() as conn:
        assert await _invoice_state(conn, invoice_id) == ("BATCHED", "BR-D07")


async def test_dry_run_batches_the_invoice_with_br_d07(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-7.1, R-7.5, R-7.7, R-8.1, BR-D07, D88: the assisted mode files, drafts and batches."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id)
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)
    drive = FakeDrive()

    await _handler(db_pool, cfg, drive, tmp_path)(_job(invoice_id))

    async with db_pool.connection() as conn:
        invoice = await _invoice_state(conn, invoice_id)
        batch_state = await get_batch_state(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        emls = await _eml_files(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
        documents = await _outbox_documents(conn, profile_id)
    folder = f"{FOLDER_PREFIX}{flow_data['seq']}_{COMERCIO}"
    path = f"/Reembolsos/{folder}"
    legal_name = cfg.profiles[profile_id].legal_name
    assert invoice == ("BATCHED", "BR-D07")
    assert batch_state == "prepared"
    assert flow_data["folder"] == folder
    assert isinstance(flow_data["seq"], int)
    assert drive.created == [("/Reembolsos", folder)]
    assert set(drive.uploads) == {
        f"{path}/{legal_name}.pdf",
        f"{path}/{legal_name}.xml",
        f"{path}/.invoicebot.json",
        f"{path}/Formato de reembolsos.xlsx",
    }
    eml = tmp_path / "mail" / f"{invoice_id}.eml"
    assert emls == [str(eml)]
    assert eml.is_file()
    assert len(outbox) == 2
    assert documents[0] == _draft_document(invoice_id, tmp_path)
    assert documents[1] is None
    assert outbox[0] == (f"{SERIE}-{NUMERO}.eml", "BR-D07", [])
    text, rule_id, buttons = outbox[1]
    assert text == MESSAGES["BR-D07"].format(folder=folder, modes_desc="borrador .eml")
    assert rule_id == "BR-D07"
    assert buttons == [
        {"id": button_id(invoice_id, "sent"), "title": "Ya lo envié"},
        {"id": button_id(invoice_id, "later"), "title": "Después"},
    ]


async def test_a_chosen_brand_files_the_invoice_under_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-R09: the brand the sender picked files the invoice when no serie prefix matches."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id)
    invoice_id = await _delivering_invoice(
        db_pool,
        tmp_path,
        profile_id,
        flow_data={"answers": {"cap_ok": True, "cap_total": "51.61", "comercio": SECOND_COMERCIO}},
    )
    drive = FakeDrive()

    await _two_brand_handler(db_pool, cfg, drive, tmp_path)(_job(invoice_id))

    async with db_pool.connection() as conn:
        invoice = await _invoice_state(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
    folder = f"{FOLDER_PREFIX}{flow_data['seq']}_{SECOND_COMERCIO}"
    assert invoice == ("BATCHED", "BR-D07")
    assert flow_data["comercio"] == SECOND_COMERCIO
    assert drive.created == [("/Reembolsos", folder)]


async def test_no_answer_for_a_multi_brand_store_errors_for_no_comercio(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-R09: with no answer and no serie match the invoice fails for no comercio as before."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id)
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)
    drive = FakeDrive()

    with pytest.raises(RuntimeError, match="has no comercio"):
        await _two_brand_handler(db_pool, cfg, drive, tmp_path)(_job(invoice_id))

    async with db_pool.connection() as conn:
        invoice = await _invoice_state(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert invoice == ("DELIVERING", None)
    assert "comercio" not in flow_data
    assert outbox == []
    assert drive.created == []


async def test_an_assisted_draft_prepares_an_existing_failed_batch(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-8.1, BR-D08: an assisted draft turns an existing failed batch back into prepared."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id)
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)
    async with db_pool.connection() as conn, conn.transaction():
        batch_id = await open_batch(conn, invoice_id, FLOW, "sending")
        await set_batch_state(conn, batch_id, "failed")

    await _handler(db_pool, cfg, FakeDrive(), tmp_path)(_job(invoice_id))

    async with db_pool.connection() as conn:
        invoice = await _invoice_state(conn, invoice_id)
        batch_state = await get_batch_state(conn, invoice_id)
    assert invoice == ("BATCHED", "BR-D07")
    assert batch_state == "prepared"


async def test_invoice_outside_delivering_is_left_untouched(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-9.4: an invoice already DONE is not filed, mailed or batched again."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id)
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id, state="DONE")
    drive = FakeDrive()

    await _handler(db_pool, cfg, drive, tmp_path)(_job(invoice_id))

    async with db_pool.connection() as conn:
        invoice = await _invoice_state(conn, invoice_id)
        batch_state = await get_batch_state(conn, invoice_id)
        emls = await _eml_files(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert invoice == ("DONE", None)
    assert batch_state is None
    assert emls == []
    assert outbox == []
    assert drive.listings == []
    assert drive.created == []
    assert drive.uploads == {}


async def test_retry_after_a_crash_reuses_the_saved_folder(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D88, R-7.1: a retry after a crash before the mail step reuses folder and seq without claiming."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id)
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)
    drive = FakeDrive()

    with pytest.raises(RuntimeError, match="synthetic crash"):
        await _handler(db_pool, cfg, drive, tmp_path, CrashingMode())(_job(invoice_id))

    async with db_pool.connection() as conn:
        first_state = await _invoice_state(conn, invoice_id)
        first_data = await load_flow_data(conn, invoice_id)
    assert first_state == ("DELIVERING", None)
    assert first_data["folder"].startswith(FOLDER_PREFIX)
    assert isinstance(first_data["seq"], int)
    drive.listings.clear()
    drive.created.clear()

    await _handler(db_pool, cfg, drive, tmp_path)(_job(invoice_id))

    async with db_pool.connection() as conn:
        invoice = await _invoice_state(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        batch_state = await get_batch_state(conn, invoice_id)
    assert (flow_data["folder"], flow_data["seq"]) == (first_data["folder"], first_data["seq"])
    assert drive.listings == []
    assert drive.created == [("/Reembolsos", first_data["folder"])]
    assert invoice == ("BATCHED", "BR-D07")
    assert batch_state == "prepared"


async def test_the_graph_done_message_carries_the_folder_link(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D194: BR-D10's message links the filed folder and the delivery saves its URL."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id, mail_mode="graph")
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)
    mode = FakeGraphMode()
    drive = FakeDrive()

    await _handler(db_pool, cfg, drive, tmp_path, mode, mode_name="graph")(_job(invoice_id))

    async with db_pool.connection() as conn:
        flow_data = await load_flow_data(conn, invoice_id)
        links = await _outbox_links(conn, profile_id)
    assert flow_data["folder_url"] == FAKE_FOLDER_URL
    assert links == [[{"title": "📂 Abrir carpeta", "url": FAKE_FOLDER_URL}]]


async def test_a_done_delivery_keeps_the_flow_documents_and_offers_the_button(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D206: BR-D10 keeps the listed pdf, xml and excel and the message adds [📎 Ver documentos]."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _with_chat_documents(_config(tmp_path, profile_id, mail_mode="graph"), ["pdf", "xml", "excel"])
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)
    data_dir = tmp_path / "data"

    await _handler(db_pool, cfg, FakeDrive(), data_dir, FakeGraphMode(), mode_name="graph")(_job(invoice_id))

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
        links = await _outbox_links(conn, profile_id)
    kept = sorted(path.suffix for path in (data_dir / "docs" / str(invoice_id)).iterdir())
    assert kept == [".pdf", ".xlsx", ".xml"]
    assert outbox[0][2] == [{"id": button_id(invoice_id, "docs"), "title": "📎 Ver documentos"}]
    assert links == [[{"title": "📂 Abrir carpeta", "url": FAKE_FOLDER_URL}]]


class _DocsCheckingMode(FakeGraphMode):
    """An automatic mode that records whether the chat documents were kept before the send (D206)."""

    def __init__(self, folder: Path) -> None:
        super().__init__()
        self.folder = folder
        self.kept_before_send: bool | None = None

    async def deliver(self, invoice_id: int, mail: OutgoingMail, folder_path: str) -> None:
        """Note whether the folder exists, then record the send."""
        self.kept_before_send = self.folder.is_dir()
        await super().deliver(invoice_id, mail, folder_path)


async def test_the_documents_are_kept_before_the_mail_is_sent(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D206, D89: the files are kept before the send, so only the commit follows the mail going out."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _with_chat_documents(_config(tmp_path, profile_id, mail_mode="graph"), ["pdf"])
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)
    data_dir = tmp_path / "data"
    mode = _DocsCheckingMode(data_dir / "docs" / str(invoice_id))

    await _handler(db_pool, cfg, FakeDrive(), data_dir, mode, mode_name="graph")(_job(invoice_id))

    assert mode.kept_before_send is True


async def test_a_flow_without_chat_documents_keeps_nothing_and_adds_no_button(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D206: with ``chat_documents: []`` BR-D10 is today's message: no folder and no button."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _with_chat_documents(_config(tmp_path, profile_id, mail_mode="graph"), [])
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)
    data_dir = tmp_path / "data"

    await _handler(db_pool, cfg, FakeDrive(), data_dir, FakeGraphMode(), mode_name="graph")(_job(invoice_id))

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
    assert not (data_dir / "docs").exists()
    assert not outbox[0][2]


async def test_a_retried_delivery_reuses_the_saved_folder_link(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D194: a retry after a crash reads the saved folder link instead of asking Graph again."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id)
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)
    drive = FakeDrive()

    with pytest.raises(RuntimeError, match="synthetic crash"):
        await _handler(db_pool, cfg, drive, tmp_path, CrashingMode())(_job(invoice_id))

    await _handler(db_pool, cfg, drive, tmp_path)(_job(invoice_id))

    assert len(drive.web_urls) == 1


async def test_the_assisted_br_d07_message_carries_the_folder_link(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D194: the dry_run BR-D07 message links the filed folder."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id)
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)

    await _handler(db_pool, cfg, FakeDrive(), tmp_path)(_job(invoice_id))

    async with db_pool.connection() as conn:
        links = await _outbox_links(conn, profile_id)
    assert len(links) == 2
    assert links[1] == [{"title": "📂 Abrir carpeta", "url": FAKE_FOLDER_URL}]


async def test_the_inbox_rule_done_message_carries_the_link_and_no_llego(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D194: the inbox_rule BR-D13 message links the folder and keeps its [No llegó] button."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id, mail_mode="inbox_rule")
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)
    mode = FakeInboxRuleMode()

    await _handler(db_pool, cfg, FakeDrive(), tmp_path, mode, mode_name="inbox_rule")(_job(invoice_id))

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
        links = await _outbox_links(conn, profile_id)
    assert links == [[{"title": "📂 Abrir carpeta", "url": FAKE_FOLDER_URL}]]
    assert outbox[0][2] == [{"id": button_id(invoice_id, "not_arrived"), "title": "No llegó"}]


async def test_a_transient_folder_link_error_keeps_the_invoice_delivering(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D194: a transient failure reading the folder link reaches the queue and keeps DELIVERING."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id)
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)
    drive = FakeDrive(web_url_error=GraphTransient(503))

    with pytest.raises(GraphTransient, match="status 503"):
        await _handler(db_pool, cfg, drive, tmp_path)(_job(invoice_id))

    async with db_pool.connection() as conn:
        invoice = await _invoice_state(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert invoice == ("DELIVERING", None)
    assert outbox == []


@pytest.mark.parametrize(
    "error", [GraphError(200), FolderMissing(404)], ids=["no_https_weburl", "folder_missing"]
)
async def test_a_permanent_folder_link_error_still_completes_the_delivery_without_the_link(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, error: Exception
) -> None:
    """D194: a link that cannot be read costs only the link; the filed delivery ends DONE with BR-D10."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id, mail_mode="graph")
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)
    mode = FakeGraphMode()

    await _handler(db_pool, cfg, FakeDrive(web_url_error=error), tmp_path, mode, mode_name="graph")(
        _job(invoice_id)
    )

    async with db_pool.connection() as conn:
        invoice = await _invoice_state(conn, invoice_id)
        links = await _outbox_links(conn, profile_id)
        flow_data = await load_flow_data(conn, invoice_id)
    assert invoice == ("DONE", "BR-D10")
    assert len(mode.calls) == 1
    assert links == [[]]
    assert flow_data["folder_url"] == ""


def _sink_to(cfg: Config) -> str:
    """Return the mailer sink's To addresses as BR-D10 prints them (D195)."""
    sink = next(s for s in cfg.flows[FLOW].sinks if isinstance(s, MailerSink))
    return ", ".join(sink.to)


async def test_graph_done_names_the_invoice_and_the_to_addresses(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-D10, D195: a Graph send ends DONE naming the serie-numero and the sink's To addresses."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id, mail_mode="graph")
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)

    await _handler(db_pool, cfg, FakeDrive(), tmp_path, FakeGraphMode(), mode_name="graph")(_job(invoice_id))

    async with db_pool.connection() as conn:
        invoice = await _invoice_state(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    to = _sink_to(cfg)
    assert invoice == ("DONE", "BR-D10")
    assert outbox[0][0] == (
        f"✅ {SERIE}-{NUMERO} archivada en {FOLDER_PREFIX}{flow_data['seq']}_{COMERCIO}. "
        f"Outlook aceptó el correo para {to}."
    )


async def test_delivery_saves_the_mail_to_addresses(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-D10, D195: after a delivery flow_data["mail_to"] equals the sink's to."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id, mail_mode="graph")
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)

    await _handler(db_pool, cfg, FakeDrive(), tmp_path, FakeGraphMode(), mode_name="graph")(_job(invoice_id))

    async with db_pool.connection() as conn:
        flow_data = await load_flow_data(conn, invoice_id)
    sink = next(s for s in cfg.flows[FLOW].sinks if isinstance(s, MailerSink))
    assert flow_data["mail_to"] == list(sink.to)


async def test_done_text_names_the_xml_serie_numero_when_the_photo_lacks_them(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-D10, R-7.4, D195: a photo without serie or numero reports the XML's, as the mail does."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id, mail_mode="graph")
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)
    photo = _reading()
    gaps = Reading(
        fields={k: v for k, v in photo.fields.items() if k not in ("serie", "numero")}, document_url=None
    )
    async with db_pool.connection() as conn, conn.transaction():
        await save_reading(conn, invoice_id, gaps)

    await _handler(db_pool, cfg, FakeDrive(), tmp_path, FakeGraphMode(), mode_name="graph")(_job(invoice_id))

    async with db_pool.connection() as conn:
        flow_data = await load_flow_data(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert flow_data["mail_invoice"] == ["F001", "15160"]
    assert flow_data["claimed_total"]  # R-7.12: /pagado matches the total the claim carried
    assert outbox[0][0].startswith("✅ F001-15160 archivada en ")


@pytest.mark.parametrize("mail_mode", ["graph", "inbox_rule", "dry_run"])
async def test_done_message_names_the_amounts_the_xml_changed(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, mail_mode: str
) -> None:
    """R-2.7, BR-D07, BR-D10, BR-D13: the completion message names the amount the XML changed."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id, mail_mode=mail_mode)
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)
    reading = _reading()
    async with db_pool.connection() as conn, conn.transaction():
        await save_reading(
            conn, invoice_id, replace(reading, fields={**reading.fields, "igv": _field("1.80")})
        )
    modes = {"graph": FakeGraphMode(), "inbox_rule": FakeInboxRuleMode(), "dry_run": None}

    await _handler(db_pool, cfg, FakeDrive(), tmp_path, modes[mail_mode], mode_name=mail_mode)(
        _job(invoice_id)
    )

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
    assert outbox[-1][0].endswith("\n⚠️ Usé los montos del XML: IGV 7.61 (leí 1.80).")


async def test_graph_sends_once_and_closes_as_done(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-7.5, R-7.7, R-9.7, BR-D10, D89: the automatic mode sends once, closes and deletes the photo."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id, mail_mode="graph")
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)
    photo = await _add_photo(db_pool, invoice_id, tmp_path)
    mode = FakeGraphMode()

    await _handler(db_pool, cfg, FakeDrive(), tmp_path, mode, mode_name="graph")(_job(invoice_id))

    async with db_pool.connection() as conn:
        invoice = await _invoice_state(conn, invoice_id)
        batch_state = await get_batch_state(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
        photo_path = await get_file_path(conn, invoice_id, "photo")
    folder = f"{FOLDER_PREFIX}{flow_data['seq']}_{COMERCIO}"
    assert invoice == ("DONE", "BR-D10")
    assert batch_state == "sent"
    assert [call[0] for call in mode.calls] == [invoice_id]
    assert outbox == [
        (MESSAGES["BR-D10"].format(serie=SERIE, numero=NUMERO, folder=folder, to=_sink_to(cfg)), "BR-D10", [])
    ]
    assert not photo.exists()
    assert photo_path is None


async def test_laptop_outlook_writes_one_signed_job_and_batches(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-7.14: a laptop delivery writes one signed job, prepares the batch and sends no message."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id, mail_mode="laptop_outlook")
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)
    root = next(sink.root for sink in cfg.flows[FLOW].sinks if isinstance(sink, OneDriveFolderSink))
    drive = FakeDrive()
    key = b"test-key"

    await _handler(
        db_pool,
        cfg,
        drive,
        tmp_path,
        LaptopOutlook(drive, root, key, _laptop_clock),
        mode_name="laptop_outlook",
    )(_job(invoice_id))

    async with db_pool.connection() as conn:
        invoice = await _invoice_state(conn, invoice_id)
        batch_state = await get_batch_state(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        jobs = await _mail_jobs(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    job_paths = [path for path in drive.uploads if path.startswith(f"{root}/_outbox/")]
    assert len(job_paths) == 1
    document = json.loads(drive.uploads[job_paths[0]])
    job = LaptopJob(
        job_id=document["job_id"],
        created_at=datetime.fromisoformat(document["created_at"]),
        invoice_id=document["invoice_id"],
        folder=document["folder"],
        to=tuple(document["to"]),
        subject=document["subject"],
        body=document["body"],
        attachments=tuple(document["attachments"]),
    )
    assert job_paths == [f"{root}/_outbox/{job.job_id}.json"]
    assert job_hmac(job, key) == document["hmac"]
    assert job.folder == flow_data["folder_path"].lstrip("/")
    assert invoice == ("BATCHED", "BR-D07")
    assert batch_state == "prepared"
    assert jobs == [job.job_id]
    assert outbox == []


async def test_inbox_rule_send_closes_as_done_and_offers_no_llego(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-7.8: an accepted BR-D13 send makes the batch sent, the invoice DONE, one job and [No llegó]."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id, mail_mode="inbox_rule")
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)
    mode = FakeInboxRuleMode()

    await _handler(db_pool, cfg, FakeDrive(), tmp_path, mode, mode_name="inbox_rule")(_job(invoice_id))

    async with db_pool.connection() as conn:
        invoice = await _invoice_state(conn, invoice_id)
        batch_state = await get_batch_state(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    folder = f"{FOLDER_PREFIX}{flow_data['seq']}_{COMERCIO}"
    text, rule_id, buttons = outbox[0]
    assert [call[0] for call in mode.calls] == [invoice_id]
    assert invoice == ("DONE", "BR-D13")
    assert batch_state == "sent"
    assert jobs == ["folder_status"]
    assert text == MESSAGES["BR-D13"].format(folder=folder)
    assert rule_id == "BR-D13"
    assert buttons == [{"id": button_id(invoice_id, "not_arrived"), "title": "No llegó"}]


async def test_a_sent_graph_delivery_leaves_one_folder_status_job(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-7.11: a mail Graph accepts leaves exactly one folder_status job."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id, mail_mode="graph")
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)
    mode = FakeGraphMode()

    await _handler(db_pool, cfg, FakeDrive(), tmp_path, mode, mode_name="graph")(_job(invoice_id))

    async with db_pool.connection() as conn:
        jobs = await _jobs(conn, invoice_id)
    assert [call[0] for call in mode.calls] == [invoice_id]
    assert jobs == ["folder_status"]


async def test_an_smtp_like_send_stores_its_ref_and_queues_a_bounce_check(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D207: a Message-ID from the send is stored on the sent batch and one bounce_check job follows."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id, mail_mode="graph")
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)

    await _handler(db_pool, cfg, FakeDrive(), tmp_path, SmtpLikeMode("<m1@example.com>"), mode_name="graph")(
        _job(invoice_id)
    )

    async with db_pool.connection() as conn:
        batch = await load_sent_batch(conn, invoice_id)
        cur = await conn.execute(
            "SELECT extract(epoch FROM run_after - now()) FROM jobs WHERE invoice_id = %s AND step = %s",
            (invoice_id, "bounce_check"),
        )
        delays = [float(delay) for (delay,) in await cur.fetchall()]
    assert batch is not None
    assert (batch.state, batch.email_ref) == ("sent", "<m1@example.com>")
    assert len(delays) == 1
    assert 100 <= delays[0] <= 140


async def test_a_send_without_a_message_id_queues_no_bounce_check(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D207: an accepted mode that returns no Message-ID leaves no bounce_check job."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id, mail_mode="graph")
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)

    await _handler(db_pool, cfg, FakeDrive(), tmp_path, SmtpLikeMode(None), mode_name="graph")(
        _job(invoice_id)
    )

    async with db_pool.connection() as conn:
        jobs = await _jobs(conn, invoice_id)
        batch = await load_sent_batch(conn, invoice_id)
    assert "bounce_check" not in jobs
    assert batch is not None
    assert batch.email_ref is None


async def test_a_failed_send_leaves_no_folder_status_job(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-7.11: a final send failure leaves no folder_status job."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config_with_admins(_config(tmp_path, profile_id, mail_mode="graph"), profile_id, [])
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)

    await _handler(db_pool, cfg, FakeDrive(), tmp_path, RaisingMode(GraphError(400)), mode_name="graph")(
        _job(invoice_id)
    )

    async with db_pool.connection() as conn:
        jobs = await _jobs(conn, invoice_id)
    assert jobs == []


async def test_a_delivered_invoice_records_its_folder_path(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-7.11: delivery stores the folder's absolute path next to its name and seq."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id)
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)

    await _handler(db_pool, cfg, FakeDrive(), tmp_path)(_job(invoice_id))

    async with db_pool.connection() as conn:
        flow_data = await load_flow_data(conn, invoice_id)
    root = next(sink.root for sink in cfg.flows[FLOW].sinks if isinstance(sink, OneDriveFolderSink))
    assert flow_data["folder_path"] == f"{root}/{flow_data['folder']}"


async def test_a_cancelled_invoice_still_marks_the_batch_sent(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-7.5, D89: a mail Graph accepted marks the batch sent even if the invoice left DELIVERING."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id, mail_mode="graph")
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)

    await _handler(db_pool, cfg, FakeDrive(), tmp_path, CancellingGraphMode(db_pool), mode_name="graph")(
        _job(invoice_id)
    )

    async with db_pool.connection() as conn:
        invoice = await _invoice_state(conn, invoice_id)
        batch_state = await get_batch_state(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert invoice == ("CANCELLED", "BR-E05")
    assert batch_state == "sent"
    assert outbox == []


async def test_rerunning_after_done_sends_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-9.4, D89: rerunning the deliver job on a DONE invoice sends nothing more."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id, mail_mode="graph")
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)
    drive = FakeDrive()
    mode = FakeGraphMode()
    handler = _handler(db_pool, cfg, drive, tmp_path, mode, mode_name="graph")

    await handler(_job(invoice_id))
    async with db_pool.connection() as conn:
        first_outbox = await _outbox(conn, profile_id)
    created = list(drive.created)

    await handler(_job(invoice_id))

    async with db_pool.connection() as conn:
        invoice = await _invoice_state(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert invoice == ("DONE", "BR-D10")
    assert len(mode.calls) == 1
    assert outbox == first_outbox
    assert drive.created == created


async def test_a_sending_batch_is_not_resent_and_fails_with_br_d03(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-D03, D89: a batch left sending is never resent; it fails and asks for a reprocess."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config_with_admins(_config(tmp_path, profile_id, mail_mode="graph"), profile_id, [])
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)
    async with db_pool.connection() as conn, conn.transaction():
        await open_batch(conn, invoice_id, FLOW, "sending")
    mode = FakeGraphMode()

    await _handler(db_pool, cfg, FakeDrive(), tmp_path, mode, mode_name="graph")(_job(invoice_id))

    async with db_pool.connection() as conn:
        invoice = await _invoice_state(conn, invoice_id)
        batch_state = await get_batch_state(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert mode.calls == []
    assert invoice == ("BATCHED", "BR-D03")
    assert batch_state == "failed"
    assert outbox == [
        (
            MESSAGES["BR-D03"].format(serie=SERIE, numero=NUMERO, id=invoice_id),
            "BR-D03",
            _retry_buttons(invoice_id),
        )
    ]


async def test_send_failure_alerts_every_admin(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-D03: a final send failure alerts the sender and each admin with a channel."""
    profile_id = f"deliver-{uuid4().hex}"
    admin_ids = [f"admin-a-{uuid4().hex}", f"admin-b-{uuid4().hex}"]
    cfg = _config_with_admins(_config(tmp_path, profile_id, mail_mode="graph"), profile_id, admin_ids)
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)

    await _handler(db_pool, cfg, FakeDrive(), tmp_path, RaisingMode(GraphError(400)), mode_name="graph")(
        _job(invoice_id)
    )

    admin_text = MESSAGES["BR-D03_admin"].format(id=invoice_id, serie=SERIE, numero=NUMERO)
    async with db_pool.connection() as conn:
        invoice = await _invoice_state(conn, invoice_id)
        batch_state = await get_batch_state(conn, invoice_id)
        sender = await _outbox(conn, profile_id)
        admins = [await _outbox(conn, admin_id) for admin_id in admin_ids]
    assert invoice == ("BATCHED", "BR-D03")
    assert batch_state == "failed"
    assert sender == [
        (
            MESSAGES["BR-D03"].format(serie=SERIE, numero=NUMERO, id=invoice_id),
            "BR-D03",
            _retry_buttons(invoice_id),
        )
    ]
    assert admins == [[(admin_text, "BR-D03_admin", [])] for _ in admin_ids]


async def test_crashed_send_alerts_every_admin(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-D03, D89: a batch left sending alerts the sender and each admin with a channel."""
    profile_id = f"deliver-{uuid4().hex}"
    admin_ids = [f"admin-a-{uuid4().hex}", f"admin-b-{uuid4().hex}"]
    cfg = _config_with_admins(_config(tmp_path, profile_id, mail_mode="graph"), profile_id, admin_ids)
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)
    async with db_pool.connection() as conn, conn.transaction():
        await open_batch(conn, invoice_id, FLOW, "sending")
    mode = FakeGraphMode()

    await _handler(db_pool, cfg, FakeDrive(), tmp_path, mode, mode_name="graph")(_job(invoice_id))

    admin_text = MESSAGES["BR-D03_admin"].format(id=invoice_id, serie=SERIE, numero=NUMERO)
    async with db_pool.connection() as conn:
        invoice = await _invoice_state(conn, invoice_id)
        batch_state = await get_batch_state(conn, invoice_id)
        sender = await _outbox(conn, profile_id)
        admins = [await _outbox(conn, admin_id) for admin_id in admin_ids]
    assert mode.calls == []
    assert invoice == ("BATCHED", "BR-D03")
    assert batch_state == "failed"
    assert sender == [
        (
            MESSAGES["BR-D03"].format(serie=SERIE, numero=NUMERO, id=invoice_id),
            "BR-D03",
            _retry_buttons(invoice_id),
        )
    ]
    assert admins == [[(admin_text, "BR-D03_admin", [])] for _ in admin_ids]


async def test_admin_without_channel_is_skipped_on_send_failure(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-D03: an admin without preferred_channel gets no row; the sender and other admins do."""
    profile_id = f"deliver-{uuid4().hex}"
    reachable = f"admin-a-{uuid4().hex}"
    unreachable = f"admin-b-{uuid4().hex}"
    cfg = _config_with_admins(
        _config(tmp_path, profile_id, mail_mode="graph"), profile_id, [reachable, unreachable]
    )
    profiles = dict(cfg.profiles)
    profiles[unreachable] = profiles[unreachable].model_copy(update={"preferred_channel": None})
    cfg = cfg.model_copy(update={"profiles": profiles})
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)

    await _handler(db_pool, cfg, FakeDrive(), tmp_path, RaisingMode(GraphError(400)), mode_name="graph")(
        _job(invoice_id)
    )

    admin_text = MESSAGES["BR-D03_admin"].format(id=invoice_id, serie=SERIE, numero=NUMERO)
    async with db_pool.connection() as conn:
        sender = await _outbox(conn, profile_id)
        skipped = await _outbox(conn, unreachable)
        other_admin = await _outbox(conn, reachable)
    assert sender == [
        (
            MESSAGES["BR-D03"].format(serie=SERIE, numero=NUMERO, id=invoice_id),
            "BR-D03",
            _retry_buttons(invoice_id),
        )
    ]
    assert skipped == []
    assert other_admin == [(admin_text, "BR-D03_admin", [])]


async def test_auth_required_parks_the_invoice_and_alerts_every_admin(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-D01, R-7.9: a missing token leaves PENDING_AUTH and alerts the sender and each admin."""
    profile_id = f"deliver-{uuid4().hex}"
    admin_ids = [f"admin-a-{uuid4().hex}", f"admin-b-{uuid4().hex}"]
    cfg = _config_with_admins(_config(tmp_path, profile_id), profile_id, admin_ids)
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)

    await _handler(db_pool, cfg, AuthRequiredDrive(), tmp_path)(_job(invoice_id))

    async with db_pool.connection() as conn:
        invoice = await _invoice_state(conn, invoice_id)
        user = await _outbox(conn, profile_id)
        admins = [await _outbox(conn, admin_id) for admin_id in admin_ids]
    assert invoice == ("PENDING_AUTH", "BR-D01")
    assert user == [(MESSAGES["BR-D01"].format(provider="Microsoft"), "BR-D01", [])]
    assert admins == [
        [(MESSAGES["BR-D01_admin"].format(provider="microsoft", account="personal"), "BR-D01_admin", [])]
        for _ in admin_ids
    ]


async def test_a_bad_template_hash_requires_a_manual_fix(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-D02, R-7.10: a template that does not match its pinned hash leaves MANUAL_REQUIRED."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config_with_bad_template(_config(tmp_path, profile_id))
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)

    await _handler(db_pool, cfg, FakeDrive(), tmp_path)(_job(invoice_id))

    async with db_pool.connection() as conn:
        invoice = await _invoice_state(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert invoice == ("MANUAL_REQUIRED", "BR-D02")
    assert outbox == [(MESSAGES["BR-D02"], "BR-D02", [])]


async def test_an_invalid_template_raises_one_gap_linked_to_the_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-D02, R-11.2: an invalid template raises one TEMPLATE_INVALID gap linked to the invoice."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config_with_bad_template(_config(tmp_path, profile_id))
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)
    expected = f"template_invalid:{FLOW}:excel_template"

    async with db_pool.connection() as conn, conn.transaction():
        await _clear_gaps(conn)

    await _handler(db_pool, cfg, FakeDrive(), tmp_path)(_job(invoice_id))

    async with db_pool.connection() as conn:
        gaps = await _gaps(conn)
        links = await _gap_links(conn, invoice_id)
    assert gaps == [(expected, "TEMPLATE_INVALID", 1)]
    assert links == [expected]


async def test_two_invoices_failing_the_same_template_raise_one_gap(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-D02, R-11.2: two invoices failing one template make one gap with both links."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config_with_bad_template(_config(tmp_path, profile_id))
    first_id = await _delivering_invoice(db_pool, tmp_path, profile_id)
    second_id = await _delivering_invoice(db_pool, tmp_path, profile_id)
    expected = f"template_invalid:{FLOW}:excel_template"

    async with db_pool.connection() as conn, conn.transaction():
        await _clear_gaps(conn)

    handler = _handler(db_pool, cfg, FakeDrive(), tmp_path)
    await handler(_job(first_id))
    await handler(_job(second_id))

    async with db_pool.connection() as conn:
        gaps = await _gaps(conn)
        first_links = await _gap_links(conn, first_id)
        second_links = await _gap_links(conn, second_id)
    assert gaps == [(expected, "TEMPLATE_INVALID", 2)]
    assert first_links == [expected]
    assert second_links == [expected]


async def test_the_invalid_template_text_to_the_user_is_unchanged(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-D02: an invalid template still moves the invoice and sends BR-D02's text unchanged."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config_with_bad_template(_config(tmp_path, profile_id))
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)

    async with db_pool.connection() as conn, conn.transaction():
        await _clear_gaps(conn)

    await _handler(db_pool, cfg, FakeDrive(), tmp_path)(_job(invoice_id))

    async with db_pool.connection() as conn:
        invoice = await _invoice_state(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert invoice == ("MANUAL_REQUIRED", "BR-D02")
    assert outbox == [(MESSAGES["BR-D02"], "BR-D02", [])]


async def test_graph_error_fails_the_batch_and_keeps_the_invoice_batched(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-D03, D89: a final send failure fails the batch and leaves the invoice BATCHED."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config_with_admins(_config(tmp_path, profile_id, mail_mode="graph"), profile_id, [])
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)

    await _handler(db_pool, cfg, FakeDrive(), tmp_path, RaisingMode(GraphError(400)), mode_name="graph")(
        _job(invoice_id)
    )

    async with db_pool.connection() as conn:
        invoice = await _invoice_state(conn, invoice_id)
        batch_state = await get_batch_state(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert invoice == ("BATCHED", "BR-D03")
    assert batch_state == "failed"
    assert outbox == [
        (
            MESSAGES["BR-D03"].format(serie=SERIE, numero=NUMERO, id=invoice_id),
            "BR-D03",
            _retry_buttons(invoice_id),
        )
    ]


async def test_graph_transient_propagates_and_leaves_the_batch_sending(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-7.3, D89: a transient send failure reaches the queue and the batch stays sending."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id, mail_mode="graph")
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)

    with pytest.raises(GraphTransient, match="status 503"):
        await _handler(
            db_pool, cfg, FakeDrive(), tmp_path, RaisingMode(GraphTransient(503)), mode_name="graph"
        )(_job(invoice_id))

    async with db_pool.connection() as conn:
        invoice = await _invoice_state(conn, invoice_id)
        batch_state = await get_batch_state(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert invoice == ("DELIVERING", None)
    assert batch_state == "sending"
    assert outbox == []


@pytest.mark.parametrize("mode_name", ["graph", "smtp"])
async def test_auth_required_on_send_parks_the_invoice_and_frees_the_batch(
    mode_name: str, db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-D01, D89, D205: an expired token at send time parks the invoice, naming Microsoft; batch failed."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id, mail_mode=mode_name)
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)

    await _handler(
        db_pool, cfg, FakeDrive(), tmp_path, RaisingMode(AuthRequired("personal")), mode_name=mode_name
    )(_job(invoice_id))

    async with db_pool.connection() as conn:
        invoice = await _invoice_state(conn, invoice_id)
        batch_state = await get_batch_state(conn, invoice_id)
        user = await _outbox(conn, profile_id)
    assert invoice == ("PENDING_AUTH", "BR-D01")
    assert batch_state == "failed"
    assert (MESSAGES["BR-D01"].format(provider="Microsoft"), "BR-D01", []) in user


async def test_a_failed_batch_is_marked_sending_before_the_send(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D89: an existing failed batch is set sending before the mode sends it."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id, mail_mode="graph")
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)
    async with db_pool.connection() as conn, conn.transaction():
        batch_id = await open_batch(conn, invoice_id, FLOW, "sending")
        await set_batch_state(conn, batch_id, "failed")
    mode = ObservingGraphMode(db_pool)

    await _handler(db_pool, cfg, FakeDrive(), tmp_path, mode, mode_name="graph")(_job(invoice_id))

    async with db_pool.connection() as conn:
        invoice = await _invoice_state(conn, invoice_id)
        batch_state = await get_batch_state(conn, invoice_id)
    assert mode.seen_state == "sending"
    assert invoice == ("DONE", "BR-D10")
    assert batch_state == "sent"


async def test_flow_without_a_folder_sink_is_a_no_op(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-9.4: a flow whose sinks have no onedrive_folder is left untouched."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id)
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id, flow=FLOW_WITHOUT_FOLDER)
    drive = FakeDrive()

    await _handler(db_pool, cfg, drive, tmp_path)(_job(invoice_id))

    async with db_pool.connection() as conn:
        invoice = await _invoice_state(conn, invoice_id)
        batch_state = await get_batch_state(conn, invoice_id)
        emls = await _eml_files(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert invoice == ("DELIVERING", None)
    assert batch_state is None
    assert emls == []
    assert outbox == []
    assert drive.listings == []
    assert drive.created == []
    assert drive.uploads == {}


async def test_resend_laptop_writes_one_job_and_leaves_the_batch(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-7.14: [Por la laptop] on a DONE invoice writes one job and one mail_jobs row."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id, mail_mode="laptop_outlook")
    invoice_id = await _delivered_invoice(db_pool, tmp_path, profile_id)
    root = next(sink.root for sink in cfg.flows[FLOW].sinks if isinstance(sink, OneDriveFolderSink))
    drive = FakeDrive()
    key = b"test-key"
    handlers = _resend_handlers(
        db_pool, cfg, drive, tmp_path, {"laptop_outlook": LaptopOutlook(drive, root, key, _laptop_clock)}
    )

    await handlers[RESEND_LAPTOP_STEP](_job(invoice_id, RESEND_LAPTOP_STEP))

    async with db_pool.connection() as conn:
        invoice = await _invoice_state(conn, invoice_id)
        batch_state = await get_batch_state(conn, invoice_id)
        jobs = await _mail_jobs(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    job_paths = [path for path in drive.uploads if path.startswith(f"{root}/_outbox/")]
    assert len(job_paths) == 1
    document = json.loads(drive.uploads[job_paths[0]])
    job = LaptopJob(
        job_id=document["job_id"],
        created_at=datetime.fromisoformat(document["created_at"]),
        invoice_id=document["invoice_id"],
        folder=document["folder"],
        to=tuple(document["to"]),
        subject=document["subject"],
        body=document["body"],
        attachments=tuple(document["attachments"]),
    )
    assert job_paths == [f"{root}/_outbox/{job.job_id}.json"]
    assert job_hmac(job, key) == document["hmac"]
    assert job.folder == flow_data["folder_path"].lstrip("/")
    assert jobs == [job.job_id]
    assert flow_data["resending"] is False
    assert invoice == ("DONE", None)
    assert batch_state == "sent"
    assert outbox == []


async def test_resend_laptop_with_a_dry_run_mode_writes_nothing_and_asks_again(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-7.10: with sending off, [Por la laptop] writes no job and asks BR-D11 again."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id, mail_mode="laptop_outlook")
    assert cfg.mail.send_enabled is False
    invoice_id = await _delivered_invoice(db_pool, tmp_path, profile_id)
    handlers = _resend_handlers(
        db_pool,
        cfg,
        FakeDrive(),
        tmp_path,
        {"laptop_outlook": DryRun(tmp_path)},
        laptop_flows=frozenset({FLOW}),
    )

    await handlers[RESEND_LAPTOP_STEP](_job(invoice_id, RESEND_LAPTOP_STEP))

    eml = tmp_path / "mail" / f"{invoice_id}.eml"
    async with db_pool.connection() as conn:
        jobs = await _mail_jobs(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert jobs == []
    assert not eml.is_file()
    assert "resending" not in flow_data
    assert outbox == [
        (
            MESSAGES["BR-D11"].format(serie=SERIE, numero=NUMERO),
            "BR-D11",
            [
                {"id": button_id(invoice_id, "self_send"), "title": "Lo envío yo"},
                {"id": button_id(invoice_id, "arrived"), "title": "Ya llegó"},
            ],
        )
    ]


async def test_resend_laptop_after_a_folder_rename_keeps_one_folder(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D109: a resend after folder_status renamed the folder keeps one folder and its folder_path."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id, mail_mode="laptop_outlook")
    root = next(sink.root for sink in cfg.flows[FLOW].sinks if isinstance(sink, OneDriveFolderSink))
    base = f"{FOLDER_PREFIX}1_{COMERCIO}"
    renamed = f"{root}/{base}_Sent"
    invoice_id = await _delivered_invoice(db_pool, tmp_path, profile_id, flow_data={"folder_path": renamed})
    drive = FakeDrive()
    handlers = _resend_handlers(
        db_pool,
        cfg,
        drive,
        tmp_path,
        {"laptop_outlook": LaptopOutlook(drive, root, b"test-key", _laptop_clock)},
    )

    await handlers[RESEND_LAPTOP_STEP](_job(invoice_id, RESEND_LAPTOP_STEP))

    async with db_pool.connection() as conn:
        flow_data = await load_flow_data(conn, invoice_id)
    assert flow_data["folder_path"] == renamed
    assert drive.created == [(root, f"{base}_Sent")]
    assert f"{renamed}/PERSONA DE EJEMPLO.pdf" in drive.uploads
    assert f"{renamed}/PERSONA DE EJEMPLO.xml" in drive.uploads
    assert f"{renamed}/.invoicebot.json" in drive.uploads
    assert f"{root}/{base}/PERSONA DE EJEMPLO.pdf" not in drive.uploads


async def test_resend_laptop_with_a_resending_marker_asks_again(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-7.8, R-7.14: a resending marker means BR-D11 asks again, offering [Por la laptop].

    The inbox-first flow lists ``laptop_outlook``, so the retry offers the button even
    though this crashed write left no mail job (D109).
    """
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id, mail_mode="laptop_outlook")
    invoice_id = await _delivered_invoice(db_pool, tmp_path, profile_id, flow_data={"resending": True})
    root = next(sink.root for sink in cfg.flows[FLOW].sinks if isinstance(sink, OneDriveFolderSink))
    drive = FakeDrive()
    handlers = _resend_handlers(
        db_pool,
        cfg,
        drive,
        tmp_path,
        {"laptop_outlook": LaptopOutlook(drive, root, b"test-key", _laptop_clock)},
        laptop_flows=frozenset({FLOW}),
    )

    await handlers[RESEND_LAPTOP_STEP](_job(invoice_id, RESEND_LAPTOP_STEP))

    async with db_pool.connection() as conn:
        flow_data = await load_flow_data(conn, invoice_id)
        jobs = await _mail_jobs(conn, invoice_id)
        batch_state = await get_batch_state(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert [path for path in drive.uploads if path.startswith(f"{root}/_outbox/")] == []
    assert jobs == []
    assert flow_data["resending"] is False
    assert batch_state == "sent"
    assert outbox == [
        (
            MESSAGES["BR-D11"].format(serie=SERIE, numero=NUMERO),
            "BR-D11",
            [
                {"id": button_id(invoice_id, "via_laptop"), "title": BUTTON_VIA_LAPTOP},
                {"id": button_id(invoice_id, "self_send"), "title": "Lo envío yo"},
                {"id": button_id(invoice_id, "arrived"), "title": "Ya llegó"},
            ],
        )
    ]


async def test_resend_laptop_after_a_sign_in_failure_clears_the_marker(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-7.14: a sign-in failure writes no job, so the marker is cleared for the next press."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id, mail_mode="laptop_outlook")
    invoice_id = await _delivered_invoice(db_pool, tmp_path, profile_id)
    handlers = _resend_handlers(
        db_pool,
        cfg,
        FakeDrive(),
        tmp_path,
        {"laptop_outlook": RaisingMode(AuthRequired("personal"), completion="receipt")},
    )

    await handlers[RESEND_LAPTOP_STEP](_job(invoice_id, RESEND_LAPTOP_STEP))

    async with db_pool.connection() as conn:
        flow_data = await load_flow_data(conn, invoice_id)
        jobs = await _mail_jobs(conn, invoice_id)
    assert flow_data["resending"] is False
    assert jobs == []


@pytest.mark.parametrize("state", ["DONE", "BATCHED"])
async def test_a_resend_needing_sign_in_alerts_and_runs_again_after_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, state: str
) -> None:
    """BR-D01: an expired token during a resend tells sender and admins, keeps the state and
    re-queues the resend once, when that account signs in."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id, mail_mode="laptop_outlook")
    invoice_id = await _delivered_invoice(db_pool, tmp_path, profile_id, state=state)
    account = f"acct-{uuid4().hex}"
    mode = RaisingMode(AuthRequired(account), completion="receipt")
    handlers = _resend_handlers(db_pool, cfg, FakeDrive(), tmp_path, {"laptop_outlook": mode})

    await handlers[RESEND_LAPTOP_STEP](_job(invoice_id, RESEND_LAPTOP_STEP))

    async with db_pool.connection() as conn, conn.transaction():
        invoice = await _invoice_state(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
        other = await resume_waiting(conn, "microsoft", f"other-{profile_id}")
        first = await resume_waiting(conn, "microsoft", account)
        second = await resume_waiting(conn, "microsoft", account)
        cur = await conn.execute("SELECT step FROM jobs WHERE invoice_id = %s", (invoice_id,))
        steps = [row[0] for row in await cur.fetchall()]
    assert invoice[0] == state
    assert [rule_id for _, rule_id, _ in outbox] == ["BR-D01", "BR-D01_admin"]
    assert (other, second) == (0, 0)
    assert first == 1
    assert steps == [RESEND_LAPTOP_STEP]


async def test_a_resend_with_an_invalid_template_raises_the_gap_and_keeps_the_state(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-D29, R-11.2: a resend that cannot fill the template tells the sender and raises the gap."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config_with_bad_template(_config(tmp_path, profile_id))
    invoice_id = await _delivered_invoice(db_pool, tmp_path, profile_id)
    async with db_pool.connection() as conn, conn.transaction():
        await _clear_gaps(conn)

    await _resend_handlers(db_pool, cfg, FakeDrive(), tmp_path, {})[RESEND_EML_STEP](
        _job(invoice_id, RESEND_EML_STEP)
    )

    async with db_pool.connection() as conn:
        invoice = await _invoice_state(conn, invoice_id)
        links = await _gap_links(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert invoice[0] == "DONE"
    assert links == [f"template_invalid:{FLOW}:excel_template"]
    assert "BR-D29" in str(outbox)
    assert "la plantilla de Excel está mal configurada" in str(outbox)
    async with db_pool.connection() as conn:
        # BR-D29 is not the invoice's newest message, so BR-D11's buttons still work after the fix.
        assert await last_rule(conn, invoice_id, ignore="BR-S02") != "BR-D29"


async def test_resend_eml_on_a_sent_batch_writes_the_draft_without_the_button(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-7.8: [Lo envío yo] on a sent batch rewrites the .eml and answers BR-D07 with no button."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id)
    invoice_id = await _delivered_invoice(db_pool, tmp_path, profile_id, batch_state="sent")
    handlers = _resend_handlers(db_pool, cfg, FakeDrive(), tmp_path, {"dry_run": DryRun(tmp_path)})

    await handlers[RESEND_EML_STEP](_job(invoice_id, RESEND_EML_STEP))

    eml = tmp_path / "mail" / f"{invoice_id}.eml"
    async with db_pool.connection() as conn:
        invoice = await _invoice_state(conn, invoice_id)
        batch_state = await get_batch_state(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        emls = await _eml_files(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
        documents = await _outbox_documents(conn, profile_id)
    assert eml.is_file()
    assert emls == []
    assert invoice == ("DONE", None)
    assert batch_state == "sent"
    assert documents == [_draft_document(invoice_id, tmp_path), None]
    assert outbox == [
        (f"{SERIE}-{NUMERO}.eml", "BR-D07", []),
        (MESSAGES["BR-D07"].format(folder=flow_data["folder"], modes_desc="borrador .eml"), "BR-D07", []),
    ]


async def test_resend_laptop_with_a_waiting_job_queues_br_d12(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-7.7: a resend while a job has no receipt writes no file and queues BR-D12."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id, mail_mode="laptop_outlook")
    invoice_id = await _delivered_invoice(db_pool, tmp_path, profile_id)
    async with db_pool.connection() as conn, conn.transaction():
        await add_mail_job(conn, "waiting-job", invoice_id)
        await conn.execute(
            "UPDATE mail_jobs SET created_at = now() - interval '5 hours' WHERE job_id = %s",
            ("waiting-job",),
        )
    root = next(sink.root for sink in cfg.flows[FLOW].sinks if isinstance(sink, OneDriveFolderSink))
    drive = FakeDrive()
    handlers = _resend_handlers(
        db_pool,
        cfg,
        drive,
        tmp_path,
        {"laptop_outlook": LaptopOutlook(drive, root, b"test-key", _laptop_clock)},
    )

    await handlers[RESEND_LAPTOP_STEP](_job(invoice_id, RESEND_LAPTOP_STEP))

    async with db_pool.connection() as conn:
        invoice = await _invoice_state(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        jobs = await _mail_jobs(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert [path for path in drive.uploads if "/_outbox/" in path] == []
    assert jobs == ["waiting-job"]
    assert "resending" not in flow_data
    assert invoice == ("DONE", None)
    assert outbox == [(MESSAGES["BR-D12"].format(serie=SERIE, numero=NUMERO, hours=5), "BR-D12", [])]


async def test_resend_laptop_after_an_error_receipt_writes_a_new_job(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-7.7: a job whose receipt reported an error does not block a new laptop job."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id, mail_mode="laptop_outlook")
    invoice_id = await _delivered_invoice(db_pool, tmp_path, profile_id)
    async with db_pool.connection() as conn, conn.transaction():
        await add_mail_job(conn, "failed-job", invoice_id)
        await conn.execute(
            "UPDATE mail_jobs SET receipt_error = 'synthetic failure' WHERE job_id = %s",
            ("failed-job",),
        )
    root = next(sink.root for sink in cfg.flows[FLOW].sinks if isinstance(sink, OneDriveFolderSink))
    drive = FakeDrive()
    handlers = _resend_handlers(
        db_pool,
        cfg,
        drive,
        tmp_path,
        {"laptop_outlook": LaptopOutlook(drive, root, b"test-key", _laptop_clock)},
    )

    await handlers[RESEND_LAPTOP_STEP](_job(invoice_id, RESEND_LAPTOP_STEP))

    async with db_pool.connection() as conn:
        flow_data = await load_flow_data(conn, invoice_id)
        jobs = await _mail_jobs(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert len([path for path in drive.uploads if "/_outbox/" in path]) == 1
    assert len(jobs) == 2
    assert "failed-job" in jobs
    assert flow_data["resending"] is False
    assert outbox == []


async def test_a_graph_error_on_the_job_upload_fails_the_batch_with_br_d03(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-7.14, BR-D03: a 4xx on the job upload fails the send and never crashes the worker."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config_with_admins(_config(tmp_path, profile_id, mail_mode="laptop_outlook"), profile_id, [])
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)
    root = next(sink.root for sink in cfg.flows[FLOW].sinks if isinstance(sink, OneDriveFolderSink))
    drive = FailingJobUploadDrive()

    await _handler(
        db_pool,
        cfg,
        drive,
        tmp_path,
        LaptopOutlook(drive, root, b"test-key", _laptop_clock),
        mode_name="laptop_outlook",
    )(_job(invoice_id))

    async with db_pool.connection() as conn:
        invoice = await _invoice_state(conn, invoice_id)
        batch_state = await get_batch_state(conn, invoice_id)
        jobs = await _mail_jobs(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert [path for path in drive.uploads if "/_outbox/" in path] == []
    assert invoice == ("BATCHED", "BR-D03")
    assert batch_state == "failed"
    assert jobs == []
    assert outbox == [
        (
            MESSAGES["BR-D03"].format(serie=SERIE, numero=NUMERO, id=invoice_id),
            "BR-D03",
            _retry_buttons(invoice_id),
        )
    ]


async def test_resend_eml_on_a_prepared_batch_offers_ya_lo_envie(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-7.8: [Lo envío yo] on a prepared batch answers BR-D07 with [Ya lo envié]."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id)
    invoice_id = await _delivered_invoice(
        db_pool, tmp_path, profile_id, state="BATCHED", batch_state="prepared"
    )
    handlers = _resend_handlers(db_pool, cfg, FakeDrive(), tmp_path, {"dry_run": DryRun(tmp_path)})

    await handlers[RESEND_EML_STEP](_job(invoice_id, RESEND_EML_STEP))

    async with db_pool.connection() as conn:
        invoice = await _invoice_state(conn, invoice_id)
        batch_state = await get_batch_state(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
        documents = await _outbox_documents(conn, profile_id)
    assert invoice == ("BATCHED", None)
    assert batch_state == "prepared"
    assert documents == [_draft_document(invoice_id, tmp_path), None]
    assert outbox == [
        (f"{SERIE}-{NUMERO}.eml", "BR-D07", []),
        (
            MESSAGES["BR-D07"].format(folder=flow_data["folder"], modes_desc="borrador .eml"),
            "BR-D07",
            [
                {"id": button_id(invoice_id, "sent"), "title": "Ya lo envié"},
                {"id": button_id(invoice_id, "later"), "title": "Después"},
            ],
        ),
    ]


def _reading_with_serie(confidence: float) -> Reading:
    """Return the complete reading with ``serie`` at the given confidence."""
    reading = _reading()
    fields = {**reading.fields, "serie": Field(value=SERIE, confidence=confidence, source="ocr")}
    return Reading(fields=fields, document_url=None)


async def _doubtful_invoice(
    pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, profile_id: str
) -> int:
    """Create a delivering invoice whose ``serie`` was read at 0.43, below the review threshold."""
    invoice_id = await _delivering_invoice(pool, tmp_path, profile_id)
    async with pool.connection() as conn, conn.transaction():
        await save_reading(conn, invoice_id, _reading_with_serie(0.43))
    return invoice_id


async def test_if_doubtful_sends_a_confident_mail_at_once(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D203: send if_doubtful with every field confident sends through the first mode, no BR-D19."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id, mail_mode="graph", send="if_doubtful")
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)
    mode = FakeGraphMode()

    await _handler(db_pool, cfg, FakeDrive(), tmp_path, mode, mode_name="graph")(_job(invoice_id))

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
    assert len(mode.calls) == 1
    assert [rule_id for _text, rule_id, _buttons in outbox] == ["BR-D10"]


async def test_if_doubtful_holds_a_doubtful_mail_with_the_revisa_line(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D203: send if_doubtful with serie at 0.43 posts BR-D19 with the Revisa line and sends nothing."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id, mail_mode="graph", send="if_doubtful")
    invoice_id = await _doubtful_invoice(db_pool, tmp_path, profile_id)
    mode = FakeGraphMode()

    await _handler(db_pool, cfg, FakeDrive(), tmp_path, mode, mode_name="graph")(_job(invoice_id))

    async with db_pool.connection() as conn:
        invoice = await _invoice_state(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    text = outbox[-1][0]
    assert mode.calls == []
    assert invoice == ("BATCHED", "BR-D19")
    assert text.split("\n")[:2] == [
        f"📧 Revisa el correo de {SERIE}-{NUMERO} antes de enviarlo.",
        "⚠️ Revisa: serie F001",
    ]


@pytest.mark.parametrize("igv_confidence", [1.0, 0.43])
async def test_if_doubtful_judges_a_reading_sunat_confirmed(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, igv_confidence: float
) -> None:
    """D244, D203: a confirmed reading is sent unless something SUNAT did not confirm is doubtful."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id, mail_mode="graph", send="if_doubtful")
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)
    doubtful = _reading_with_serie(0.43)
    igv = Field(value="7.61", source="ocr", confidence=igv_confidence)
    reading = confirmed_by_sunat(Reading(fields={**doubtful.fields, "igv": igv}, document_url=None))
    async with db_pool.connection() as conn, conn.transaction():
        await save_reading(conn, invoice_id, reading)
    mode = FakeGraphMode()

    await _handler(db_pool, cfg, FakeDrive(), tmp_path, mode, mode_name="graph")(_job(invoice_id))

    assert len(mode.calls) == (1 if igv_confidence == 1.0 else 0)


async def test_if_doubtful_sends_a_held_mail_after_enviar(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D203: after [Enviar] on the held mail, the next delivery sends it (D194 digest path)."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id, mail_mode="graph", send="if_doubtful")
    invoice_id = await _doubtful_invoice(db_pool, tmp_path, profile_id)
    mode = FakeGraphMode()
    handler = _handler(db_pool, cfg, FakeDrive(), tmp_path, mode, mode_name="graph")
    await handler(_job(invoice_id))
    async with db_pool.connection() as conn, conn.transaction():
        await merge_flow_data(conn, invoice_id, {"reviewed": True})
        await set_state(conn, invoice_id, "DELIVERING")

    await handler(_job(invoice_id))

    async with db_pool.connection() as conn:
        invoice = await _invoice_state(conn, invoice_id)
        flow_data = await load_flow_data(conn, invoice_id)
    assert len(mode.calls) == 1
    assert invoice == ("DONE", "BR-D10")
    assert flow_data["reviewed"] is False


async def test_if_doubtful_holds_a_mail_missing_a_required_field(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D203: send if_doubtful holds a mail whose reading lacks a required field, even with no doubtful one."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id, mail_mode="graph", send="if_doubtful")
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)
    reading = _reading()
    fields = {name: field for name, field in reading.fields.items() if name != "tipo"}
    async with db_pool.connection() as conn, conn.transaction():
        await save_reading(conn, invoice_id, Reading(fields=fields, document_url=None))
    mode = FakeGraphMode()

    await _handler(db_pool, cfg, FakeDrive(), tmp_path, mode, mode_name="graph")(_job(invoice_id))

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
    assert mode.calls == []
    assert outbox[-1][1] == "BR-D19"
    assert outbox[-1][0].split("\n")[1].startswith("⚠️ Revisa: ")


async def test_review_still_holds_a_confident_mail_without_a_revisa_line(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D203: send review holds even a confident mail, and BR-D19 carries no Revisa line."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id, mail_mode="graph", send="review")
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)
    mode = FakeGraphMode()

    await _handler(db_pool, cfg, FakeDrive(), tmp_path, mode, mode_name="graph")(_job(invoice_id))

    async with db_pool.connection() as conn:
        outbox = await _outbox(conn, profile_id)
    text = outbox[-1][0]
    assert mode.calls == []
    assert outbox[-1][1] == "BR-D19"
    assert "⚠️" not in text
    assert text.split("\n")[1].startswith("Para: ")


@pytest.mark.parametrize(
    ("buyer", "answers", "asked"),
    [
        ("20000000009", {}, True),
        ("40000009", {}, True),
        ("20000000009", {"xml_buyer": "20000000009"}, False),
        ("20000000009", {"xml_buyer": "20000000008"}, True),
        ("", {}, False),
        ("00000000", {}, False),
        ("-", {}, False),
    ],
    ids=["other_ruc", "other_dni", "accepted", "accepted_another", "ours", "zeros", "dash"],
)
async def test_an_xml_naming_another_buyer_asks_br_f30_before_filing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    buyer: str,
    answers: dict[str, str],
    asked: bool,
) -> None:
    """BR-F30, D246: the stored XML, however it arrived, is checked before anything is filed."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id)
    invoice_id = await _delivering_invoice(
        db_pool,
        tmp_path,
        profile_id,
        flow_data={"answers": {"cap_ok": True, "cap_total": "51.61", **answers}},
    )
    buyer = buyer or cfg.work.ruc
    await _replace_xml(db_pool, invoice_id, _xml_for_buyer(buyer))
    drive = FakeDrive()

    await _handler(db_pool, cfg, drive, tmp_path)(_job(invoice_id))

    async with db_pool.connection() as conn:
        state = await _invoice_state(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert (state == ("CONFIRMING", "BR-F30")) is asked
    assert (drive.uploads == {}) is asked
    if asked:
        [(text, rule_id, buttons)] = outbox
        assert rule_id == "BR-F30"
        assert buyer in text
        assert [button["title"] for button in buttons] == ["Sí", "Cancelar"]


@pytest.mark.parametrize(
    "flow_data",
    [{"seq": 1}, {"answers": {"xml_seen": "20000000009"}}],
    ids=["claimed_number", "dropped_xml"],
)
async def test_br_f30_is_asked_past_a_claim_and_for_a_dropped_xml(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, flow_data: dict[str, Any]
) -> None:
    """BR-F30, D246: a claimed number or an XML the fetch dropped still stops the filing."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id)
    answers = {"cap_ok": True, "cap_total": "51.61", **flow_data.get("answers", {})}
    invoice_id = await _delivering_invoice(
        db_pool, tmp_path, profile_id, flow_data={**flow_data, "answers": answers}
    )
    buyer = "20000000009"
    if "seq" in flow_data:
        await _replace_xml(db_pool, invoice_id, _xml_for_buyer(buyer))
    else:
        async with db_pool.connection() as conn, conn.transaction():
            await conn.execute("DELETE FROM files WHERE invoice_id = %s AND kind = 'xml'", (invoice_id,))
    drive = FakeDrive()

    await _handler(db_pool, cfg, drive, tmp_path)(_job(invoice_id))

    async with db_pool.connection() as conn:
        assert await _invoice_state(conn, invoice_id) == ("CONFIRMING", "BR-F30")
    assert drive.uploads == {}


async def test_an_xml_naming_the_invoices_buyer_is_filed(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-F30: the XML's buyer is compared with the invoice's own, whoever it is."""
    profile_id = f"deliver-{uuid4().hex}"
    cfg = _config(tmp_path, profile_id)
    invoice_id = await _delivering_invoice(db_pool, tmp_path, profile_id)
    await _replace_xml(db_pool, invoice_id, _xml_for_buyer("20000000009"))
    async with db_pool.connection() as conn, conn.transaction():
        reading = _reading()
        fields = {**reading.fields, "num_doc_adq": _field("20000000009")}
        await save_reading(conn, invoice_id, replace(reading, fields=fields))
    drive = FakeDrive()

    await _handler(db_pool, cfg, drive, tmp_path)(_job(invoice_id))

    async with db_pool.connection() as conn:
        state = await _invoice_state(conn, invoice_id)
    assert state[0] != "CONFIRMING"
    assert drive.uploads != {}
