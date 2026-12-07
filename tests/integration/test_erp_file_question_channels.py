"""The file question and file steps on both channels' real payloads (R-K16, R-G26, R-G28)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    DB_CHATTER,
    OWNER,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.expenses_fakes import FakeMedia
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import FileSteps, Focus, Module, ModuleContext
from invoicebot.kernel.store import db_now, set_focus
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.admin import api as admin
from invoicebot.sunat.fake import FakeSunat

pytestmark = pytest.mark.asyncio(loop_scope="session")

FILE_STEP = "archivo"
RECORD_STEP = "ficha"
NO_RECORD_STEP = "inicio"
RECORD = "el gasto G-2026-11-14"
PDF = b"%PDF-1.4 synthetic"
PDF_MIME = "application/pdf"
JPEG_MIME = "image/jpeg"
TITLE_MAX = 20
QUESTION = "Gastos\nEstás en Gastos. ¿Qué hago con el archivo?"


def _record(focus: Focus) -> str | None:
    return RECORD if focus.step == RECORD_STEP else None


class _Toy:
    """The admin module with a file step; its handler reads each file's bytes through ``deps.media``."""

    def __init__(self) -> None:
        self.received: list[tuple[str | None, bytes]] = []

    def build(self, erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
        assert deps is not None
        assert deps.media is not None

        async def handle(ctx: ModuleContext, msg: Any) -> None:
            for attachment in msg.attachments:
                file = await deps.media.read(msg.channel, attachment)  # type: ignore[union-attr]  # reason: asserted above
                self.received.append((ctx.focus.step if ctx.focus else None, file.data))

        files = FileSteps(frozenset({FILE_STEP}), _record, FILE_STEP)
        return replace(admin.build(erp, roles, deps), area="gastos", handle=handle, files=files)


async def _chat(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Any,
    channel: Channel,
    sender: str,
    toy: _Toy,
    step: str,
) -> CatalogChat:
    deps = ModuleDeps(FakeSunat({}, {}), "20999999990", media=FakeMedia())
    chat = CatalogChat(pool, tmp_path, channel, factories={admin.NAME: toy.build}, deps=deps, sender=sender)
    person = await chat.ready()
    async with pool.connection() as conn:
        await set_focus(conn, person, admin.NAME, step, {}, await db_now(conn))
    return chat


def _titles(replies: Replies) -> list[str]:
    return [button.title for sent in replies for button in sent.buttons]


async def _invoices(pool: AsyncConnectionPool[AsyncConnection[Any]]) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM invoices WHERE profile_id = %s", (OWNER,))
        row = await cur.fetchone()
        assert row is not None
        return int(row[0])


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_file_at_the_file_step_reaches_the_handler_with_its_bytes(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any, channel: Channel
) -> None:
    """R-G28 a PDF at a file step is read through FakeMedia by the module, with no question."""
    toy = _Toy()
    chat = await _chat(db_pool, tmp_path, channel, OWNER, toy, FILE_STEP)

    replies = await chat.send_file("gasto.pdf", PDF_MIME, PDF)

    assert toy.received == [(FILE_STEP, PDF)]
    assert list(replies) == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_capture_person_is_asked_then_attaches_the_file(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any, channel: Channel
) -> None:
    """R-G26 K-010 offers "Adjuntar aquí" and "Es una factura"; attaching hands the PDF over."""
    toy = _Toy()
    chat = await _chat(db_pool, tmp_path, channel, OWNER, toy, RECORD_STEP)

    asked = await chat.send_file("gasto.pdf", PDF_MIME, PDF)
    after_press = await chat.press("k_fq_att")

    assert asked[0].text == QUESTION
    assert _titles(asked) == ["Adjuntar aquí", "Es una factura"]
    assert all(len(title) <= TITLE_MAX for title in _titles(asked))
    assert toy.received == [(FILE_STEP, PDF)]
    assert list(after_press) == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_es_una_factura_gives_capture_one_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any, channel: Channel
) -> None:
    """R-G26, D4 a photo asked about and filed as an invoice makes one invoice for the sender."""
    toy = _Toy()
    chat = await _chat(db_pool, tmp_path, channel, OWNER, toy, RECORD_STEP)
    before = await _invoices(db_pool)

    await chat.send_file("foto.jpg", JPEG_MIME, b"\xff\xd8synthetic")
    await chat.press("k_fq_cap")

    assert await _invoices(db_pool) == before + 1
    assert toy.received == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_database_person_is_asked_with_the_record_or_only_to_discard(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any, channel: Channel
) -> None:
    """R-G26, D2 K-011 at a record offers "Adjuntar"; K-010 without one offers only "Descartar"."""
    toy = _Toy()
    chat = await _chat(db_pool, tmp_path, channel, DB_CHATTER, toy, RECORD_STEP)
    with_record = await chat.send_file("gasto.pdf", PDF_MIME, PDF)
    async with db_pool.connection() as conn:
        person = await chat.ready()
        await set_focus(conn, person, admin.NAME, NO_RECORD_STEP, {}, await db_now(conn))
    without_record = await chat.send_file("gasto.pdf", PDF_MIME, PDF)
    discarded = await chat.press("k_fq_drop")

    assert with_record[0].text == f"Gastos\n¿Adjunto el archivo a {RECORD}?"
    assert _titles(with_record) == ["Adjuntar", "Descartar"]
    assert without_record[0].text == QUESTION
    assert _titles(without_record) == ["Descartar"]
    assert list(discarded) == []
    assert toy.received == []
