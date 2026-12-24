"""Integration tests for filing a receipt's row before its PDF (R-5.9, D251, BR-D30, BR-D31)."""

import asyncio
import hashlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.auth.msal_cache import AuthRequired
from invoicebot.channels.base import InboundMessage
from invoicebot.config.loader import load_config
from invoicebot.config.models import Config, Flow, GoogleSheetsSink, StoreDirectory
from invoicebot.extract.fields import Field, Reading
from invoicebot.pipeline import file_pending
from invoicebot.pipeline.actions import cancel_invoice
from invoicebot.pipeline.deliver_google import GoogleDeliverContext, make_google_deliver_handler
from invoicebot.pipeline.edits import Edits, apply_fields
from invoicebot.pipeline.extract import ROUTE_STEP
from invoicebot.pipeline.file_pending import make_file_pending_handler
from invoicebot.pipeline.flow_docs import FlowResolver, as_configured
from invoicebot.pipeline.questions import XML_BUYER_KEY, XML_SEEN_KEY
from invoicebot.pipeline.resume import retry_documents
from invoicebot.pipeline.route import make_route_handler
from invoicebot.pipeline.steps import DELIVER_STEP, FETCH_STEP, FILE_PENDING_STEP
from invoicebot.pipeline.validate import VALIDATE_STEP, make_validate_handler
from invoicebot.queue.jobs import Job
from invoicebot.routing.router import compile_rules
from invoicebot.rules.messages_es import PENDING_PDF_CELL
from invoicebot.sinks.base import DriveFile
from invoicebot.sinks.google_api import GoogleTransient
from invoicebot.states import CANCELLED, DELIVERING, DONE, FAILED, FETCHING_DOCS, MANUAL_REQUIRED
from invoicebot.store.flow_b import merge_flow_data
from invoicebot.store.invoices import (
    CpStatus,
    FileKind,
    FileRecord,
    add_file,
    claim_natural_key,
    create_invoice,
    get_state,
    pending_row,
    save_reading,
    set_flow,
    set_state,
    set_sunat_status,
)

pytestmark = pytest.mark.asyncio(loop_scope="session")

EXAMPLE = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
FLOW = "personal_google"
SAME_SHEET_FLOW = "second_google"
OTHER_SHEET_FLOW = "personal_dni"
STORE_RUC = "20000000001"


class _Drive:
    """A FolderDrive that reuses a file by name, as Google's does."""

    def __init__(self) -> None:
        self.files: dict[tuple[str, str], DriveFile] = {}

    async def ensure_folder(self, parent_id: str, name: str) -> str:
        return f"{parent_id}/{name}"

    async def put_file(self, folder_id: str, name: str, data: bytes, mime: str) -> DriveFile:
        link = f"https://drive.example.test/{name}"
        return self.files.setdefault((folder_id, name), DriveFile(id=name, link=link))

    def folder_link(self, folder_id: str) -> str:
        return f"https://drive.example.test/{folder_id}"


@dataclass
class _Sheet:
    """A RowSheet in memory; ``on_keys`` runs inside the first call of each write."""

    on_keys: Callable[[], Awaitable[None]] | None = None
    rows: list[list[str]] = field(default_factory=list)
    appends: int = 0
    updates: int = 0

    async def keys(self, spreadsheet_id: str, tab: str) -> dict[str, int]:
        if self.on_keys is not None:
            await self.on_keys()
        return {row[0]: number for number, row in enumerate(self.rows, start=2)}

    async def append(self, spreadsheet_id: str, tab: str, row: list[str]) -> int:
        self.appends += 1
        self.rows.append(row)
        return len(self.rows) + 1

    async def update(self, spreadsheet_id: str, tab: str, row_number: int, row: list[str]) -> None:
        self.updates += 1
        self.rows[row_number - 2] = row

    async def row_link(self, spreadsheet_id: str, tab: str, row_number: int) -> str:
        return f"https://sheets.example.test/{row_number}"


@dataclass
class _World:
    """One test's config, fake Google and local files."""

    pool: AsyncConnectionPool[AsyncConnection[Any]]
    tmp_path: Path
    profile_id: str
    cfg: Config
    drive: _Drive = field(default_factory=_Drive)
    sheet: _Sheet = field(default_factory=_Sheet)

    @property
    def context(self) -> GoogleDeliverContext:
        return GoogleDeliverContext(
            self.pool,
            self.cfg,
            {"owner": self.drive},
            {"owner": self.sheet},
            self.cfg.profiles,
            self.tmp_path / "data",
        )

    def key(self, numero: str = "15160") -> str:
        return f"{self.profile_id}|{STORE_RUC}|01|F001|{numero}"

    def cell(self, header: str, row: int = 0) -> str:
        sheets = next(s for s in self.cfg.flows[FLOW].sinks if isinstance(s, GoogleSheetsSink))
        return self.sheet.rows[row][1 + list(sheets.columns).index(header)]

    async def run(
        self,
        invoice_id: int,
        *,
        crashes: int = 0,
        flow_resolver: FlowResolver = as_configured,
    ) -> None:
        handler = make_file_pending_handler(self.context, flow_resolver)
        await handler(_job(invoice_id, FILE_PENDING_STEP, crashes))


def _job(invoice_id: int, step: str, crashes: int = 0) -> Job:
    return Job(
        id=1, invoice_id=invoice_id, step=step, attempts=0, crashes=crashes, lease_until=datetime.now(UTC)
    )


def _world(pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, *, early: bool = True) -> _World:
    profile_id = f"early-{uuid4().hex}"
    cfg = load_config(EXAMPLE)
    flow = cfg.flows[FLOW].model_copy(update={"chat_documents": [], "deliver_without_docs": early})
    flows = {**cfg.flows, FLOW: flow, SAME_SHEET_FLOW: flow.model_copy(update={"label": "Otra"})}
    admin = cfg.profiles["yo"].model_copy(update={"admin": True})
    cfg = cfg.model_copy(update={"flows": flows, "profiles": {profile_id: admin}})
    return _World(pool, tmp_path, profile_id, cfg)


def _reading(numero: str = "15160") -> Reading:
    values = {
        "ruc_emisor": STORE_RUC,
        "tipo": "01",
        "serie": "F001",
        "numero": numero,
        "num_doc_adq": "20XXXXXXXXX",  # config/example.yaml's owner, so an edit routes to FLOW
        "razon_social": "Restaurante La Lena S.A.C.",
        "total": "51.61",
        "fecha_emision": date(2026, 11, 5).isoformat(),
    }
    fields = {name: Field(value=value, source="qr", confidence=1.0) for name, value in values.items()}
    return Reading(fields=fields, document_url=None)


async def _add(world: _World, conn: AsyncConnection[Any], invoice_id: int, kind: FileKind) -> Path:
    path = world.tmp_path / f"{uuid4().hex}.{kind}"
    data = b"%PDF-1.4 synthetic\n" if kind == "pdf" else b"\xff\xd8\xff synthetic photo\n"
    path.write_bytes(data)
    record = FileRecord(
        kind=kind,
        local_path=str(path),
        remote_ref=None,
        sha256=hashlib.sha256(data).hexdigest(),
        size=len(data),
    )
    await add_file(conn, invoice_id, record)
    return path


async def _invoice(
    world: _World, *, state: str = MANUAL_REQUIRED, estado_cp: int | None = 1, pdf: bool = False
) -> tuple[int, Path]:
    """Create a confirmed invoice with a photo; ``estado_cp`` None means SUNAT was never asked."""
    async with world.pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, world.profile_id, "whatsapp")
        await save_reading(conn, invoice_id, _reading())
        await set_flow(conn, invoice_id, FLOW)
        await set_state(conn, invoice_id, state, rule_id="BR-F07")
        if estado_cp is not None:
            await set_sunat_status(conn, invoice_id, CpStatus(estado_cp, "00", "00"), 0)
        photo = await _add(world, conn, invoice_id, "photo")
        if pdf:
            await _add(world, conn, invoice_id, "pdf")
    return invoice_id, photo


async def _stored_row(world: _World, invoice_id: int) -> tuple[str, str] | None:
    async with world.pool.connection() as conn:
        return await pending_row(conn, invoice_id)


async def _state(world: _World, invoice_id: int) -> str:
    async with world.pool.connection() as conn:
        found = await get_state(conn, invoice_id)
    assert found is not None
    return found[0]


async def _notices(world: _World) -> list[str]:
    async with world.pool.connection() as conn:
        cur = await conn.execute(
            """SELECT payload_json->>'text' FROM outbox WHERE "to" = %s ORDER BY id""", (world.profile_id,)
        )
        return [str(text) for (text,) in await cur.fetchall()]


async def _rule_notices(world: _World, rule_id: str = "BR-D30") -> list[str]:
    """One rule's texts only, for tests whose sender also gets replies in the same outbox."""
    async with world.pool.connection() as conn:
        cur = await conn.execute(
            """SELECT payload_json->>'text' FROM outbox
            WHERE "to" = %s AND payload_json->>'rule_id' = %s ORDER BY id""",
            (world.profile_id, rule_id),
        )
        return [str(text) for (text,) in await cur.fetchall()]


async def test_accepted_receipt_is_filed_before_its_pdf(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-5.9: a code 1 receipt gets its row marked PDF pendiente and nothing else changes."""
    world = _world(db_pool, tmp_path)
    invoice_id, photo = await _invoice(world)

    await world.run(invoice_id)

    assert world.sheet.appends == 1
    assert world.cell("PDF") == PENDING_PDF_CELL
    assert world.cell("Foto").startswith("https://")
    assert await _state(world, invoice_id) == MANUAL_REQUIRED
    assert photo.exists()
    assert await _stored_row(world, invoice_id) == (world.key(), FLOW)
    assert await _notices(world) == []


async def _no_docs(_conn: AsyncConnection[Any], _name: str, flow: Flow) -> Flow:
    return flow.model_copy(update={"required_docs": []})


@pytest.mark.parametrize(
    ("early", "invoice", "crashes", "resolver"),
    [
        (False, {}, 0, as_configured),
        (True, {}, 0, _no_docs),
        (True, {"estado_cp": 3}, 0, as_configured),
        (True, {"estado_cp": None}, 0, as_configured),
        (True, {"pdf": True}, 0, as_configured),
        (True, {"state": DELIVERING}, 0, as_configured),
        (True, {}, 1, as_configured),
    ],
    ids=["flag-off", "pdf-not-required", "code-3", "never-asked", "has-pdf", "delivering", "crashed"],
)
async def test_receipt_that_may_not_file_early_makes_no_google_call(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    early: bool,
    invoice: dict[str, Any],
    crashes: int,
    resolver: FlowResolver,
) -> None:
    """R-5.9, D251: each missing condition leaves the row for the delivery."""
    world = _world(db_pool, tmp_path, early=early)
    invoice_id, _ = await _invoice(world, **invoice)

    await world.run(invoice_id, crashes=crashes, flow_resolver=resolver)

    assert (world.drive.files, world.sheet.rows) == ({}, [])
    assert await _stored_row(world, invoice_id) is None


async def _transient() -> None:
    raise GoogleTransient("synthetic outage")


async def _signed_out() -> None:
    raise AuthRequired("owner")


async def _hang() -> None:
    await asyncio.sleep(5)


@pytest.mark.parametrize("failure", [_transient, _signed_out, _hang], ids=["sheets", "auth", "hang"])
async def test_failed_early_write_completes_the_job(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: Callable[[], Awaitable[None]],
) -> None:
    """R-5.9, D251: a failed or hung early write never parks or fails the invoice."""
    monkeypatch.setattr(file_pending, "FILE_PENDING_TIMEOUT_S", 0.5)
    world = _world(db_pool, tmp_path)
    world.sheet.on_keys = failure
    invoice_id, _ = await _invoice(world)

    await world.run(invoice_id)

    assert await _state(world, invoice_id) == MANUAL_REQUIRED
    assert await _notices(world) == []


async def test_failed_input_load_completes_the_job(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-5.9, D251: an unreadable input is logged, not retried."""

    async def broken(*_args: object) -> None:
        raise OSError("synthetic")

    monkeypatch.setattr(file_pending, "load_inputs", broken)
    world = _world(db_pool, tmp_path)
    invoice_id, _ = await _invoice(world)

    await world.run(invoice_id)

    assert await _state(world, invoice_id) == MANUAL_REQUIRED


async def test_row_is_recorded_before_the_sinks_run(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D251: a cancel during the Google calls still sees the pending row."""
    world = _world(db_pool, tmp_path)
    invoice_id, _ = await _invoice(world)
    seen: list[tuple[str, str] | None] = []

    async def look() -> None:
        seen.append(await _stored_row(world, invoice_id))

    world.sheet.on_keys = look

    await world.run(invoice_id)

    assert seen == [(world.key(), FLOW)]


async def test_later_delivery_updates_the_same_row(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-5.9, R-6.3: the PDF that arrives later lands on the early row, with Foto intact."""
    world = _world(db_pool, tmp_path)
    invoice_id, _ = await _invoice(world)
    await world.run(invoice_id)
    photo_link = world.cell("Foto")
    async with db_pool.connection() as conn, conn.transaction():
        await _add(world, conn, invoice_id, "pdf")
        await set_state(conn, invoice_id, DELIVERING)

    await make_google_deliver_handler(world.context)(_job(invoice_id, DELIVER_STEP))

    assert (world.sheet.appends, world.sheet.updates) == (1, 1)
    assert world.cell("PDF").startswith("https://")
    assert world.cell("Foto") == photo_link
    assert await _state(world, invoice_id) == DONE


async def _edit(
    world: _World, invoice_id: int, *, numero: str | None = None, flow: str | None = None
) -> None:
    async with world.pool.connection() as conn, conn.transaction():
        if numero is not None:
            await save_reading(conn, invoice_id, _reading(numero))
        if flow is not None:
            await set_flow(conn, invoice_id, flow)


@pytest.mark.parametrize(
    "change",
    [{"numero": "99"}, {"flow": OTHER_SHEET_FLOW}],
    ids=["key-changed", "sheet-changed"],
)
async def test_row_left_behind_is_reported_to_the_admins(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, change: dict[str, str]
) -> None:
    """BR-D30: after the key or the sheet changes, the notice names the old Clave and flow."""
    world = _world(db_pool, tmp_path)
    invoice_id, _ = await _invoice(world)
    await world.run(invoice_id)
    await _edit(world, invoice_id, **change)

    await world.run(invoice_id)

    [notice] = await _notices(world)
    assert world.key() in notice
    assert world.cfg.flows[FLOW].label in notice


async def test_flow_change_within_the_sheet_sends_no_notice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-D30: the row still belongs to the invoice when the new flow writes to the same sheet."""
    world = _world(db_pool, tmp_path)
    invoice_id, _ = await _invoice(world)
    await world.run(invoice_id)
    await _edit(world, invoice_id, flow=SAME_SHEET_FLOW)

    await world.run(invoice_id)

    assert await _notices(world) == []
    assert await _stored_row(world, invoice_id) == (world.key(), SAME_SHEET_FLOW)


async def test_changed_key_sunat_rejects_is_reported_and_not_filed(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-D30: a new key SUNAT does not know releases the old row and files none."""
    world = _world(db_pool, tmp_path)
    invoice_id, _ = await _invoice(world)
    await world.run(invoice_id)
    await _edit(world, invoice_id, numero="99")
    async with db_pool.connection() as conn, conn.transaction():
        await set_sunat_status(conn, invoice_id, CpStatus(0, None, None), 0)

    await world.run(invoice_id)

    assert len(await _notices(world)) == 1
    assert world.sheet.appends == 1
    assert await _stored_row(world, invoice_id) is None


async def test_cancelled_invoice_is_reported_once(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-D30: a cancel after filing is reported once, with no Google call."""
    world = _world(db_pool, tmp_path)
    invoice_id, _ = await _invoice(world)
    await world.run(invoice_id)
    async with db_pool.connection() as conn, conn.transaction():
        await set_state(conn, invoice_id, CANCELLED, rule_id="BR-E04")

    await world.run(invoice_id)
    await world.run(invoice_id)

    assert len(await _notices(world)) == 1
    assert (world.sheet.appends, world.sheet.updates) == (1, 0)


async def _cancel_by_sender(world: _World, invoice_id: int) -> None:
    msg = InboundMessage(
        channel="whatsapp",
        external_id=f"ext-{uuid4().hex}",
        profile_id=world.profile_id,
        sender_role="owner",
        text="/cancelar",
        received_at=datetime.now(UTC),
    )
    async with world.pool.connection() as conn, conn.transaction():
        await cancel_invoice(conn, invoice_id, msg, expected=MANUAL_REQUIRED)


async def _queued(world: _World, invoice_id: int) -> list[str]:
    async with world.pool.connection() as conn:
        cur = await conn.execute("SELECT step FROM jobs WHERE invoice_id = %s ORDER BY id", (invoice_id,))
        return [str(step) for (step,) in await cur.fetchall()]


async def _resend(world: _World) -> int:
    """File a second invoice under the key a cancelled one left free."""
    invoice_id, _ = await _invoice(world)
    async with world.pool.connection() as conn, conn.transaction():
        assert await claim_natural_key(conn, invoice_id, world.key()) is None
    return invoice_id


async def test_cancel_of_a_filed_invoice_queues_the_check_and_reports_the_row(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-D30: the sender's cancel queues the step, and running it tells the admins."""
    world = _world(db_pool, tmp_path)
    invoice_id, _ = await _invoice(world)
    await world.run(invoice_id)

    await _cancel_by_sender(world, invoice_id)
    assert await _queued(world, invoice_id) == [FILE_PENDING_STEP]
    await world.run(invoice_id)

    [notice] = await _rule_notices(world)
    assert world.key() in notice


async def test_cancel_of_an_unfiled_invoice_queues_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-D30: with no early row there is nothing to check."""
    world = _world(db_pool, tmp_path)
    invoice_id, _ = await _invoice(world)

    await _cancel_by_sender(world, invoice_id)

    assert await _queued(world, invoice_id) == []


@pytest.mark.parametrize(("numero", "notices"), [("99", 1), (None, 0)], ids=["key-changed", "same-key"])
async def test_delivery_settles_the_early_row(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, numero: str | None, notices: int
) -> None:
    """BR-D30: a delivery under another key reports the old row; either way the record is cleared."""
    world = _world(db_pool, tmp_path)
    invoice_id, _ = await _invoice(world)
    await world.run(invoice_id)
    await _edit(world, invoice_id, numero=numero)
    async with db_pool.connection() as conn, conn.transaction():
        await _add(world, conn, invoice_id, "pdf")
        await set_state(conn, invoice_id, DELIVERING)

    await make_google_deliver_handler(world.context)(_job(invoice_id, DELIVER_STEP))

    sent = await _rule_notices(world)
    assert len(sent) == notices
    assert all(world.key() in notice for notice in sent)
    assert await _stored_row(world, invoice_id) is None


async def test_resend_takes_the_row_over_then_reports_it_once_when_cancelled(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-D30: no notice while a resend holds the key; its own cancel sends one."""
    world = _world(db_pool, tmp_path)
    first, _ = await _invoice(world)
    async with db_pool.connection() as conn, conn.transaction():
        assert await claim_natural_key(conn, first, world.key()) is None
    await world.run(first)
    await _cancel_by_sender(world, first)
    second = await _resend(world)

    await world.run(first)

    assert await _rule_notices(world) == []
    assert await _stored_row(world, second) == (world.key(), FLOW)
    assert await _queued(world, second) == [FILE_PENDING_STEP]
    await _cancel_by_sender(world, second)
    await world.run(second)
    assert len(await _rule_notices(world)) == 1


async def test_edited_key_the_sender_accepts_releases_the_old_row_and_files_none(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-D30, BR-V02: an accepted annulled key is never filed early; the old row is reported."""
    world = _world(db_pool, tmp_path)
    invoice_id, _ = await _invoice(world)
    await world.run(invoice_id)
    await _edit(world, invoice_id, numero="99")
    async with db_pool.connection() as conn, conn.transaction():
        await set_sunat_status(conn, invoice_id, CpStatus(2, None, None), 0)
        await set_state(conn, invoice_id, FETCHING_DOCS, rule_id="BR-V02")

    await world.run(invoice_id)

    [notice] = await _notices(world)
    assert world.key() in notice
    assert world.sheet.appends == 1
    assert await _stored_row(world, invoice_id) is None


async def test_delivery_of_a_resend_after_a_cancel_sends_no_notice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-D30: the resend takes the row over and its delivery completes it."""
    world = _world(db_pool, tmp_path)
    first, _ = await _invoice(world)
    async with db_pool.connection() as conn, conn.transaction():
        assert await claim_natural_key(conn, first, world.key()) is None
    await world.run(first)
    await _cancel_by_sender(world, first)
    second = await _resend(world)
    await world.run(first)
    async with db_pool.connection() as conn, conn.transaction():
        await _add(world, conn, second, "pdf")
        await set_state(conn, second, DELIVERING)

    await make_google_deliver_handler(world.context)(_job(second, DELIVER_STEP))

    assert await _rule_notices(world) == []
    assert await _stored_row(world, second) is None
    assert (world.sheet.appends, world.sheet.updates) == (1, 1)


async def test_release_waits_for_a_cancel_of_the_new_holder(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-D30: a row is never handed to an invoice whose cancel is still committing."""
    world = _world(db_pool, tmp_path)
    first, _ = await _invoice(world)
    async with db_pool.connection() as conn, conn.transaction():
        assert await claim_natural_key(conn, first, world.key()) is None
    await world.run(first)
    await _cancel_by_sender(world, first)
    second = await _resend(world)

    async with db_pool.connection() as conn, conn.transaction():
        await set_state(conn, second, CANCELLED, rule_id="BR-D06")
        release = asyncio.create_task(world.run(first))
        await asyncio.sleep(0.5)
        assert not release.done()
    await release

    assert len(await _rule_notices(world)) == 1
    assert await _stored_row(world, second) is None


async def test_no_early_row_while_the_xml_names_another_buyer(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-F30, D246: nothing is filed before the sender answers about the XML's buyer."""
    world = _world(db_pool, tmp_path)
    invoice_id, _ = await _invoice(world)
    async with db_pool.connection() as conn, conn.transaction():
        await merge_flow_data(conn, invoice_id, {"answers": {XML_SEEN_KEY: "20999999999"}})

    await world.run(invoice_id)

    assert world.sheet.appends == 0
    assert await _stored_row(world, invoice_id) is None


async def test_failed_release_is_left_for_the_queue_to_retry(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BR-D30: a release that fails is raised, and the row stays recorded."""
    world = _world(db_pool, tmp_path)
    invoice_id, _ = await _invoice(world)
    await world.run(invoice_id)

    async def _fail(*_args: object) -> None:
        raise RuntimeError("release failed")

    monkeypatch.setattr(file_pending, "release_if_stale", _fail)

    with pytest.raises(RuntimeError, match="release failed"):
        await world.run(invoice_id)

    assert await _stored_row(world, invoice_id) == (world.key(), FLOW)


@pytest.mark.parametrize(("accepted", "appends"), [(False, 0), (True, 1)], ids=["unasked", "accepted"])
async def test_stored_xml_naming_another_buyer_files_only_once_accepted(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, accepted: bool, appends: int
) -> None:
    """BR-F30, D246: the stored XML's other buyer blocks the early row until the sender accepts it."""
    world = _world(db_pool, tmp_path)
    invoice_id, _ = await _invoice(world)
    path = tmp_path / "other-buyer.xml"
    path.write_bytes(
        b'<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2">'
        b"<AccountingCustomerParty><Party><PartyIdentification>"
        b"<ID>20999999999</ID></PartyIdentification></Party></AccountingCustomerParty></Invoice>"
    )
    async with db_pool.connection() as conn, conn.transaction():
        await add_file(conn, invoice_id, FileRecord("xml", str(path), None, "0" * 64, path.stat().st_size))
        if accepted:
            await merge_flow_data(conn, invoice_id, {"answers": {XML_BUYER_KEY: "20999999999"}})

    await world.run(invoice_id)

    assert world.sheet.appends == appends


async def _edit_total(world: _World, invoice_id: int) -> None:
    """Edit the total as the sender does, then run the route and validate jobs it leads to."""
    msg = InboundMessage(
        channel="whatsapp",
        external_id=f"ext-{uuid4().hex}",
        profile_id=world.profile_id,
        sender_role="owner",
        text="total 60.00",
        received_at=datetime.now(UTC),
    )
    async with world.pool.connection() as conn, conn.transaction():
        await apply_fields(conn, msg, invoice_id, Edits({"total": "60.00"}, ()))
    rules = compile_rules(world.cfg.routing)
    route = make_route_handler(world.pool, world.cfg, StoreDirectory(stores={}, portals={}), rules)
    await route(await _queued_job(world, invoice_id, ROUTE_STEP))
    async with httpx.AsyncClient() as http:
        validate = make_validate_handler(world.pool, http, None, world.cfg)
        await validate(await _queued_job(world, invoice_id, VALIDATE_STEP))


async def _queued_job(world: _World, invoice_id: int, step: str) -> Job:
    """The queued job of this step: the route handler reads its id to tell a superseded run."""
    async with world.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT id FROM jobs WHERE invoice_id = %s AND step = %s", (invoice_id, step)
        )
        [(job_id,)] = await cur.fetchall()
    return replace(_job(invoice_id, step), id=job_id)


async def test_edited_total_is_reported_as_unconfirmed(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-D31: the real edit path queues the step, which warns and leaves the row as it was."""
    world = _world(db_pool, tmp_path)
    invoice_id, _ = await _invoice(world)
    await world.run(invoice_id)

    await _edit_total(world, invoice_id)
    assert FILE_PENDING_STEP in await _queued(world, invoice_id)
    await world.run(invoice_id)

    [notice] = await _rule_notices(world, "BR-D31")
    assert world.key() in notice
    assert world.cfg.flows[FLOW].label in notice
    assert f"#{invoice_id}" in notice
    assert await _rule_notices(world) == []
    assert (world.sheet.appends, world.sheet.updates) == (1, 0)
    assert await _stored_row(world, invoice_id) == (world.key(), FLOW)


@pytest.mark.parametrize(
    ("status", "runs", "notices"),
    [
        (None, 1, 1),
        (None, 2, 2),
        (CpStatus(0, None, None), 1, 1),
        (CpStatus(1, "00", "00"), 1, 0),
    ],
    ids=["no-answer", "run-twice", "code-0", "code-1"],
)
async def test_filed_row_is_reported_by_each_run_without_code_1(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    status: CpStatus | None,
    runs: int,
    notices: int,
) -> None:
    """BR-D31: one notice per run while SUNAT's answer is not code 1."""
    world = _world(db_pool, tmp_path)
    invoice_id, _ = await _invoice(world)
    await world.run(invoice_id)
    async with db_pool.connection() as conn, conn.transaction():
        await set_sunat_status(conn, invoice_id, status, 0)

    for _ in range(runs):
        await world.run(invoice_id)

    assert len(await _rule_notices(world, "BR-D31")) == notices
    assert await _stored_row(world, invoice_id) == (world.key(), FLOW)


async def test_changed_key_sends_only_the_orphan_notice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-D30, BR-D31: a released row gets no second notice."""
    world = _world(db_pool, tmp_path)
    invoice_id, _ = await _invoice(world)
    await world.run(invoice_id)
    await _edit(world, invoice_id, numero="99")
    async with db_pool.connection() as conn, conn.transaction():
        await set_sunat_status(conn, invoice_id, None, 0)

    await world.run(invoice_id)

    assert len(await _rule_notices(world)) == 1
    assert await _rule_notices(world, "BR-D31") == []


async def test_unfiled_receipt_is_not_reported(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-D31: with no early row there is nothing to check."""
    world = _world(db_pool, tmp_path)
    invoice_id, _ = await _invoice(world, estado_cp=0)

    await world.run(invoice_id)

    assert await _notices(world) == []


async def test_delivered_row_is_not_reported(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-D31: once the delivery completed the row, a later run sends nothing."""
    world = _world(db_pool, tmp_path)
    invoice_id, _ = await _invoice(world)
    await world.run(invoice_id)
    async with db_pool.connection() as conn, conn.transaction():
        await _add(world, conn, invoice_id, "pdf")
        await set_state(conn, invoice_id, DELIVERING)
    await make_google_deliver_handler(world.context)(_job(invoice_id, DELIVER_STEP))
    async with db_pool.connection() as conn, conn.transaction():
        await set_sunat_status(conn, invoice_id, None, 0)

    await world.run(invoice_id)

    assert await _rule_notices(world, "BR-D31") == []


async def test_failed_invoice_with_a_pending_row_is_not_reported(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-D31: only a receipt that still waits for its PDF is reported."""
    world = _world(db_pool, tmp_path)
    invoice_id, _ = await _invoice(world)
    await world.run(invoice_id)
    async with db_pool.connection() as conn, conn.transaction():
        await set_sunat_status(conn, invoice_id, None, 0)
        await set_state(conn, invoice_id, FAILED, rule_id="BR-S03")

    await world.run(invoice_id)

    assert await _rule_notices(world, "BR-D31") == []


async def test_reprocessing_a_failed_invoice_queues_the_row_check(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """BR-D30, BR-D31: a retry that skips validate still settles the early row."""
    world = _world(db_pool, tmp_path)
    invoice_id, _ = await _invoice(world)
    await world.run(invoice_id)
    async with db_pool.connection() as conn, conn.transaction():
        await set_state(conn, invoice_id, FAILED, rule_id="BR-S03")

        assert await retry_documents(conn, invoice_id, FAILED)

    assert await _queued(world, invoice_id) == [FILE_PENDING_STEP, FETCH_STEP]
