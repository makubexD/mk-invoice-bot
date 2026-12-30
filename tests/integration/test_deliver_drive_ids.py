"""Integration tests for capture's stored Drive files: reuse after a move, redo after the bin (D265)."""

import asyncio
import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.config.loader import load_config
from invoicebot.config.models import Config, GoogleSheetsSink
from invoicebot.extract.fields import Field, Reading
from invoicebot.pipeline.deliver_google import GoogleDeliverContext, make_google_deliver_handler
from invoicebot.pipeline.file_pending import make_file_pending_handler
from invoicebot.pipeline.flow_docs import as_configured
from invoicebot.pipeline.steps import DELIVER_STEP, FILE_PENDING_STEP
from invoicebot.queue.jobs import Job
from invoicebot.sinks.base import DriveFile
from invoicebot.states import DELIVERING, MANUAL_REQUIRED
from invoicebot.store.invoices import (
    CpStatus,
    FileKind,
    FileRecord,
    add_file,
    create_invoice,
    get_file_path,
    photo_paths,
    save_reading,
    set_flow,
    set_state,
    set_sunat_status,
)

pytestmark = pytest.mark.asyncio(loop_scope="session")

EXAMPLE = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
FLOW = "personal_google"
STORE_RUC = "20000000001"
DRIVE_ACCOUNT = "invoices_a"
SHEETS_ACCOUNT = "owner"


@dataclass
class _Stored:
    """One file on the fake Drive: its parent can change (a move) and it can be binned."""

    file_id: str
    parent: str
    name: str
    data: bytes
    trashed: bool = False


@dataclass
class _Drive:
    """A stateful FolderDrive: a live file of the same folder, name and bytes is reused, as Google's is."""

    stored: list[_Stored] = field(default_factory=list)

    async def ensure_folder(self, parent_id: str, name: str) -> str:
        return f"{parent_id}/{name}"

    async def put_same_file(self, folder_id: str, name: str, data: bytes, mime: str) -> DriveFile:
        for item in self.stored:
            if (item.parent, item.name, item.data, item.trashed) == (folder_id, name, data, False):
                return DriveFile(id=item.file_id, link=f"https://drive.example.test/{item.file_id}")
        file_id = f"file_{len(self.stored) + 1:010d}"
        self.stored.append(_Stored(file_id, folder_id, name, data))
        return DriveFile(id=file_id, link=f"https://drive.example.test/{file_id}")

    async def get_file(self, file_id: str) -> DriveFile | None:
        found = next((item for item in self.stored if item.file_id == file_id and not item.trashed), None)
        return None if found is None else DriveFile(id=file_id, link=f"https://drive.example.test/{file_id}")

    def folder_link(self, folder_id: str) -> str:
        return f"https://drive.example.test/{folder_id}"


@dataclass
class _Sheet:
    """A RowSheet in memory."""

    rows: list[list[str]] = field(default_factory=list)

    async def keys(self, spreadsheet_id: str, tab: str) -> dict[str, int]:
        return {row[0]: number for number, row in enumerate(self.rows, start=2)}

    async def append(self, spreadsheet_id: str, tab: str, row: list[str]) -> int:
        self.rows.append(row)
        return len(self.rows) + 1

    async def update(self, spreadsheet_id: str, tab: str, row_number: int, row: list[str]) -> None:
        self.rows[row_number - 2] = row

    async def update_cells(
        self, spreadsheet_id: str, tab: str, row_number: int, cells: Mapping[int, str]
    ) -> None:
        row = self.rows[row_number - 2]
        for column, text in cells.items():
            row[column] = text

    async def row_link(self, spreadsheet_id: str, tab: str, row_number: int) -> str:
        return f"https://sheets.example.test/{row_number}"


@dataclass
class _World:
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
            {DRIVE_ACCOUNT: self.drive},
            {SHEETS_ACCOUNT: self.sheet},
            self.cfg.profiles,
            self.tmp_path / "data",
        )


def _job(invoice_id: int, step: str) -> Job:
    return Job(id=1, invoice_id=invoice_id, step=step, attempts=0, crashes=0, lease_until=datetime.now(UTC))


def _world(pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path) -> _World:
    profile_id = f"ids-{uuid4().hex}"
    cfg = load_config(EXAMPLE)
    flow = cfg.flows[FLOW].model_copy(update={"chat_documents": [], "deliver_without_docs": True})
    admin = cfg.profiles["yo"].model_copy(update={"admin": True})
    cfg = cfg.model_copy(update={"flows": {**cfg.flows, FLOW: flow}, "profiles": {profile_id: admin}})
    return _World(pool, tmp_path, profile_id, cfg)


def _reading() -> Reading:
    values = {
        "ruc_emisor": STORE_RUC,
        "tipo": "01",
        "serie": "F001",
        "numero": "15160",
        "num_doc_adq": "20XXXXXXXXX",
        "razon_social": "Restaurante La Lena S.A.C.",
        "total": "51.61",
        "fecha_emision": date(2026, 11, 5).isoformat(),
    }
    return Reading(
        fields={name: Field(value=value, source="qr", confidence=1.0) for name, value in values.items()},
        document_url=None,
    )


async def _add(world: _World, conn: AsyncConnection[Any], invoice_id: int, kind: FileKind) -> None:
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


async def _invoice(world: _World, *, pdf: bool, state: str) -> int:
    async with world.pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, world.profile_id, "whatsapp")
        await save_reading(conn, invoice_id, _reading())
        await set_flow(conn, invoice_id, FLOW)
        await set_state(conn, invoice_id, state, rule_id="BR-F07")
        await set_sunat_status(conn, invoice_id, CpStatus(1, "00", "00"), 0)
        await _add(world, conn, invoice_id, "photo")
        if pdf:
            await _add(world, conn, invoice_id, "pdf")
    return invoice_id


async def _deliver(world: _World, invoice_id: int) -> None:
    """Deliver once; a finished delivery cleans the local files, so they are written back first."""
    async with world.pool.connection() as conn, conn.transaction():
        for photo in await photo_paths(conn, invoice_id):
            await asyncio.to_thread(Path(photo).write_bytes, b"\xff\xd8\xff synthetic photo\n")
        pdf = await get_file_path(conn, invoice_id, "pdf")
        if pdf is not None:
            await asyncio.to_thread(Path(pdf).write_bytes, b"%PDF-1.4 synthetic\n")
        await set_state(conn, invoice_id, DELIVERING, rule_id="BR-F07")
    await make_google_deliver_handler(world.context)(_job(invoice_id, DELIVER_STEP))


async def _rows(world: _World, invoice_id: int) -> dict[tuple[str, int], tuple[str, str, str]]:
    async with world.pool.connection() as conn:
        cur = await conn.execute(
            """SELECT kind, position, account, file_id, folder_id
            FROM capture_drive_files WHERE invoice_id = %s""",
            (invoice_id,),
        )
        return {
            (kind, pos): (account, file_id, folder)
            for kind, pos, account, file_id, folder in await cur.fetchall()
        }


async def test_first_delivery_stores_one_row_per_file_with_the_account(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D265: each uploaded file leaves a row with the Drive account that holds it."""
    world = _world(db_pool, tmp_path)
    invoice_id = await _invoice(world, pdf=True, state=DELIVERING)

    await _deliver(world, invoice_id)

    rows = await _rows(world, invoice_id)
    assert set(rows) == {("photo", 0), ("pdf", 0)}
    assert {account for account, _, _ in rows.values()} == {DRIVE_ACCOUNT}
    assert {file_id for _, file_id, _ in rows.values()} == {item.file_id for item in world.drive.stored}


async def test_a_moved_file_is_not_uploaded_again(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D265: the ERP moved the files (alive, other parent, same sha): a redelivery writes no new file."""
    world = _world(db_pool, tmp_path)
    invoice_id = await _invoice(world, pdf=True, state=DELIVERING)
    await _deliver(world, invoice_id)
    before = {item.file_id for item in world.drive.stored}
    for item in world.drive.stored:
        item.parent = "elsewhere/Compras - Pagos/Registrado"

    await _deliver(world, invoice_id)

    assert {item.file_id for item in world.drive.stored} == before
    assert len(world.drive.stored) == 2
    assert {item.parent for item in world.drive.stored} == {"elsewhere/Compras - Pagos/Registrado"}


async def test_a_trashed_file_is_uploaded_again_and_replaces_its_row(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D265: a binned PDF goes up again; its row now names the new file, the photo stays."""
    world = _world(db_pool, tmp_path)
    invoice_id = await _invoice(world, pdf=True, state=DELIVERING)
    await _deliver(world, invoice_id)
    old = (await _rows(world, invoice_id))[("pdf", 0)][1]
    next(item for item in world.drive.stored if item.file_id == old).trashed = True

    await _deliver(world, invoice_id)

    rows = await _rows(world, invoice_id)
    assert len(world.drive.stored) == 3
    assert rows[("pdf", 0)][1] not in {old, rows[("photo", 0)][1]}
    assert rows[("pdf", 0)][1] == world.drive.stored[-1].file_id


async def test_early_filing_then_final_delivery_makes_one_photo_file(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D265, R-5.9: the photo filed early is the one the final delivery links; only the PDF is new."""
    world = _world(db_pool, tmp_path)
    invoice_id = await _invoice(world, pdf=False, state=MANUAL_REQUIRED)
    await make_file_pending_handler(world.context, as_configured)(_job(invoice_id, FILE_PENDING_STEP))
    assert [item.name.rsplit(".", 1)[-1] for item in world.drive.stored] == ["jpg"]
    async with world.pool.connection() as conn, conn.transaction():
        await _add(world, conn, invoice_id, "pdf")

    await _deliver(world, invoice_id)

    assert sorted(item.name.rsplit(".", 1)[-1] for item in world.drive.stored) == ["jpg", "pdf"]
    sheets = next(s for s in world.cfg.flows[FLOW].sinks if isinstance(s, GoogleSheetsSink))
    photo_link = world.sheet.rows[0][1 + list(sheets.columns).index("Foto")]
    assert photo_link == f"https://drive.example.test/{world.drive.stored[0].file_id}"
