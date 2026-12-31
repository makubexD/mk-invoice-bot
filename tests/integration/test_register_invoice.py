"""Integration tests for handing a PDF the bot holds to capture (R-W19, E-D465)."""

import asyncio
import hashlib
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.api.register_invoice import CaptureRegistrar
from invoicebot.config.loader import load_config
from invoicebot.config.models import Config
from invoicebot.kernel.wiring import InvoiceRefused
from invoicebot.pipeline.handlers import TMP_DIRECTORY
from invoicebot.store.invoices import file_holder

pytestmark = pytest.mark.asyncio(loop_scope="session")

EXAMPLE = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
OWNER = "yo"

type Pool = AsyncConnectionPool[AsyncConnection[Any]]


def _config(profile_id: str) -> Config:
    """The example config with one fresh profile, so each test reads only its own rows."""
    cfg = load_config(EXAMPLE)
    profiles = {**cfg.profiles, profile_id: cfg.profiles[OWNER]}
    return cfg.model_copy(update={"profiles": profiles})


def _pdf() -> bytes:
    return b"%PDF-1.4\n" + uuid4().hex.encode()


async def _rows(conn: AsyncConnection[Any], query: str, profile_id: str) -> list[tuple[Any, ...]]:
    return await (await conn.execute(query, (profile_id,))).fetchall()


INVOICES = "SELECT id, origin_channel FROM invoices WHERE profile_id = %s ORDER BY id"
FILES = (
    "SELECT f.kind, f.local_path, f.sha256, f.size FROM files f "
    "JOIN invoices i ON i.id = f.invoice_id WHERE i.profile_id = %s"
)
JOBS = "SELECT j.step FROM jobs j JOIN invoices i ON i.id = j.invoice_id WHERE i.profile_id = %s"
MESSAGES = "SELECT invoice_id, kind FROM messages WHERE profile_id = %s"
REPLIES = "SELECT payload_json->>'rule_id' FROM outbox WHERE \"to\" = %s"


async def test_one_pdf_is_one_invoice_one_file_and_one_extract_job(db_pool: Pool, tmp_path: Path) -> None:
    """R-W19: the stored PDF enters capture at extract, with the usual acknowledgement."""
    profile_id, pdf = f"reg-{uuid4().hex}", _pdf()
    registrar = CaptureRegistrar(_config(profile_id), tmp_path)

    async with db_pool.connection() as conn, conn.transaction():
        invoice_id = await registrar.register(conn, profile_id, "telegram", pdf)

    async with db_pool.connection() as conn:
        assert await _rows(conn, INVOICES, profile_id) == [(invoice_id, "telegram")]
        [(kind, local_path, sha256, size)] = await _rows(conn, FILES, profile_id)
        assert await _rows(conn, JOBS, profile_id) == [("extract",)]
        assert await _rows(conn, MESSAGES, profile_id) == [(invoice_id, "pdf")]
        assert await _rows(conn, REPLIES, profile_id) == [("BR-S09",)]
    assert (kind, sha256, size) == ("pdf", hashlib.sha256(pdf).hexdigest(), len(pdf))
    assert await asyncio.to_thread(Path(local_path).read_bytes) == pdf


async def test_the_same_file_twice_is_captures_duplicate(db_pool: Pool, tmp_path: Path) -> None:
    """BR-E04: the second invoice's file is held by the first, which the route step answers."""
    profile_id, pdf = f"reg-{uuid4().hex}", _pdf()
    registrar = CaptureRegistrar(_config(profile_id), tmp_path)

    async with db_pool.connection() as conn, conn.transaction():
        first = await registrar.register(conn, profile_id, "telegram", pdf)
    async with db_pool.connection() as conn, conn.transaction():
        second = await registrar.register(conn, profile_id, "telegram", pdf)
        held = await file_holder(conn, second, profile_id)

    assert held is not None
    assert held.invoice_id == first


@pytest.mark.parametrize(
    ("pdf", "reason"),
    [(b"not a pdf", "not a PDF"), (b"%PDF-" + b"0" * 64, "too large")],
)
async def test_a_refused_file_writes_nothing(db_pool: Pool, tmp_path: Path, pdf: bytes, reason: str) -> None:
    """R-1.11: a file over the PDF cap, or not a PDF, leaves no row and no file."""
    profile_id = f"reg-{uuid4().hex}"
    cfg = _config(profile_id)
    max_bytes = cfg.limits.media.max_bytes.model_copy(update={"pdf": 32})
    media = cfg.limits.media.model_copy(update={"max_bytes": max_bytes})
    limits = cfg.limits.model_copy(update={"media": media})
    registrar = CaptureRegistrar(cfg.model_copy(update={"limits": limits}), tmp_path)

    async with db_pool.connection() as conn, conn.transaction():
        with pytest.raises(InvoiceRefused) as refused:
            await registrar.register(conn, profile_id, "telegram", pdf)

    assert str(refused.value) == reason
    async with db_pool.connection() as conn:
        for query in (INVOICES, MESSAGES, REPLIES):
            assert await _rows(conn, query, profile_id) == []
    assert not await asyncio.to_thread((tmp_path / TMP_DIRECTORY).exists)


async def test_a_person_without_a_capture_flow_cannot_register(db_pool: Pool, tmp_path: Path) -> None:
    """R-W19: a person outside the config gets no button and no invoice."""
    registrar = CaptureRegistrar(load_config(EXAMPLE), tmp_path)
    stranger = f"reg-{uuid4().hex}"

    assert registrar.can_register(OWNER)
    assert not registrar.can_register(stranger)
    async with db_pool.connection() as conn, conn.transaction():
        with pytest.raises(ValueError, match="capture flow"):
            await registrar.register(conn, stranger, "telegram", _pdf())


async def test_without_the_acknowledgement_the_invoice_enters_capture_and_no_reply_is_queued(
    db_pool: Pool, tmp_path: Path
) -> None:
    """Inbox R-I18: ack=False leaves capture's BR-S09 out; the invoice, file and extract job are the same."""
    profile_id, pdf = f"reg-{uuid4().hex}", _pdf()
    registrar = CaptureRegistrar(_config(profile_id), tmp_path)

    async with db_pool.connection() as conn, conn.transaction():
        invoice_id = await registrar.register(conn, profile_id, "telegram", pdf, ack=False)

    async with db_pool.connection() as conn:
        assert await _rows(conn, INVOICES, profile_id) == [(invoice_id, "telegram")]
        assert await _rows(conn, JOBS, profile_id) == [("extract",)]
        assert await _rows(conn, REPLIES, profile_id) == []


async def test_a_refused_file_writes_nothing_with_or_without_the_acknowledgement(
    db_pool: Pool, tmp_path: Path
) -> None:
    """Inbox R-I18: a file that is no PDF raises either way and leaves no row."""
    profile_id = f"reg-{uuid4().hex}"
    registrar = CaptureRegistrar(_config(profile_id), tmp_path)
    for ack in (True, False):
        async with db_pool.connection() as conn:
            with pytest.raises(InvoiceRefused):
                await registrar.register(conn, profile_id, "telegram", b"nope", ack=ack)
    async with db_pool.connection() as conn:
        assert await _rows(conn, INVOICES, profile_id) == []
