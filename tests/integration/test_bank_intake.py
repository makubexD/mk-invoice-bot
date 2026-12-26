"""R-G33: a statement sent in the chat is unlocked, named, kept in Drive and recorded."""

from __future__ import annotations

import asyncio
import io
import logging
import zipfile
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pypdfium2
import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from bank_pdfs import month_lines_of, range_lines, statement_pdf
from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    OWNER,
    CatalogChat,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeSheet
from invoicebot.api.intake_route import persist
from invoicebot.channels.base import Attachment, InboundMessage, OutboundMessage
from invoicebot.config.models import MediaLimits, MediaMaxBytes
from invoicebot.kernel import setting_store
from invoicebot.kernel import store as kernel_store
from invoicebot.kernel.pdf_unlock import UnlockedPdf
from invoicebot.kernel.registry import PARKED_STEP, PRESS_CAPTURE
from invoicebot.kernel.setting_store import StoredSetting
from invoicebot.kernel.storage import StorageRefused
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.bank import api, ids, intake
from invoicebot.modules.bank import store as bank_store
from invoicebot.pdfunlock.unlock import HelperUnlocker
from invoicebot.pipeline.intake import LOCK_PREFIX
from invoicebot.queue.worker import HEAVY
from invoicebot.store.ops_state import claim, delete

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

NOW = datetime(2026, 12, 1, 15, tzinfo=UTC)
PASSWORD = "clave-a"  # noqa: S105  # synthetic, opens only the PDFs built here
PDF = "application/pdf"
NAME_PEN = "2026-11_BA_SOL_1234.pdf"
NAME_USD = "2026-11_BB_DOL_5678.pdf"
OLD_PEN = "2026-11_BA-PEN_PEN_1234.pdf"
NAME_COPY = "2026-11_BA_SOL_1234 (2).pdf"
MOVES = (
    "03-11 ALTURA UNO 100.00 500.00",
    "05-11 ALTURA DOS 250.50 750.50",
    "07-11 BAJADA TRES 40.99- 709.51",
    "09-11 BAJADA CUATRO 60.00- 649.51",
)
SUMMARY = "0.00 200.00 100.50 40.99 60.00 50.00 0.00 649.51 0.00"
BAD_SUMMARY = "0.00 200.01 100.50 40.99 60.00 50.00 0.00 649.51 0.00"
HEADING = "Admin · Estados de cuenta\n"
BA_PEN = {
    "code": "BA-PEN",
    "name": "Banco A",
    "currency": "PEN",
    "last4": "1234",
    "bank_folder": "Banco A",
    "currency_folder": "Soles",
    "format": "range",
    "first_month": "2026-11",
    "sheet_code": "BA",
    "legacy_pattern": r"EC (?P<month>[a-z]+) (?P<year>\d{4})\.pdf",
}
BB_USD = {
    "code": "BB-USD",
    "password_secret": "bank_bb_usd",
    "name": "Banco B",
    "currency": "USD",
    "last4": "5678",
    "bank_folder": "Banco B",
    "currency_folder": "Dolares",
    "format": "month",
    "first_month": "2026-11",
    "sheet_code": "BB",
}


def _pen(currency: str = "SOLES", end: date = date(2026, 11, 30), **totals: float | None) -> bytes:
    return statement_pdf(range_lines("1234", currency, date(2026, 11, 1), end, **totals))


def _usd(password: str | None = PASSWORD) -> bytes:
    lines = month_lines_of("5678", "USD", "NOVIEMBRE", 2026)
    return statement_pdf(lines, password=password)


def _with_lines(
    first: str = "ALTURA UNO", *, summary: str | None = SUMMARY, password: str | None = None
) -> bytes:
    """A Banco A statement whose movement lines match ``summary`` (R-G42)."""
    lines = range_lines(
        "1234", "SOLES", date(2026, 11, 1), date(2026, 11, 30), total_in=None, total_out=None, closing=None
    )
    lines += [f"03-11 {first} 100.00 500.00", *MOVES[1:]]
    if summary is not None:
        lines.append(summary)
    return statement_pdf(lines, password=password)


ZIP = "application/zip"


def _zip(*members: tuple[str, bytes], compression: int = zipfile.ZIP_STORED) -> bytes:
    """Build a zip in memory with the given members in order."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=compression) as archive:
        for name, data in members:
            archive.writestr(name, data)
    return buffer.getvalue()


def _encrypted_zip(*members: tuple[str, bytes]) -> bytes:
    """Build a zip whose first member is flagged encrypted in the central directory."""
    raw = bytearray(_zip(*members))
    central = raw.find(b"PK\x01\x02")
    raw[central + 8] |= 0x1
    return bytes(raw)


def _media_limits() -> MediaLimits:
    """The example config's media limits: 20 MiB a zip, 10 MiB a PDF, 20 entries, ratio 50."""
    return MediaLimits(
        max_megapixels=40,
        max_bytes=MediaMaxBytes(image=10_485_760, pdf=10_485_760, xml=2_097_152, zip=20_971_520),
        zip_max_entries=20,
        zip_max_ratio=50,
    )


class _Unlocker:
    """The real unlocker, which a test can hold at the door or make fail."""

    def __init__(self) -> None:
        self._real = HelperUnlocker(read_password=lambda _name: PASSWORD, slot=HEAVY)
        self.release = asyncio.Event()
        self.release.set()
        self.began = asyncio.Event()
        self.calls = 0
        self.error: Exception | None = None
        self.names: tuple[str, ...] = ()

    async def unlock(self, data: bytes, password_names: Sequence[str]) -> UnlockedPdf:
        self.calls += 1
        self.began.set()
        await self.release.wait()
        if self.error is not None:
            raise self.error
        self.names = tuple(password_names)
        return await self._real.unlock(data, password_names)


class _Bank:
    """The owner in the bank's waiting step, with the Drive tree the intake writes to."""

    def __init__(self, pool: Pool, tmp_path: Path, *, expenses: bool = False) -> None:
        self.pool = pool
        self.folders = FakeFolders("root")
        self.sheet = FakeSheet()
        self.media = FakeMedia()
        self.unlocker = _Unlocker()
        accounts = [{**BA_PEN, "password_secret": "bank_ba_pen"}, BB_USD] if expenses else [BA_PEN, BB_USD]
        deps = ModuleDeps(
            sunat=catalog_fake_sunat(),
            company_ruc=COMPANY_RUC,
            folders=self.folders,
            sheets=self.sheet,
            media=self.media,
            data_dir=tmp_path,
            media_limits=_media_limits(),
            pdf_unlocker=self.unlocker,
        )
        factories = (
            {"bank": api.build, "expenses": AVAILABLE["expenses"]} if expenses else {"bank": api.build}
        )
        self.chat = CatalogChat(pool, tmp_path, "telegram", factories=factories, deps=deps, sender=OWNER)
        modules: dict[str, Any] = {"bank": {"statements_folder_id": "root", "accounts": accounts}}
        if expenses:
            modules["expenses"] = SETTINGS
        self.chat.erp_modules = modules

    async def open(self) -> None:
        self.chat.at(NOW)
        await self.chat.press(ids.OPEN)

    async def send(self, data: bytes, mime: str = PDF, name: str = "estado.pdf") -> Replies:
        self.chat.at(NOW)
        return await self.chat.send_file(name, mime, data)

    def message(self, data: bytes) -> InboundMessage:
        """The owner's PDF as a channel delivers it, for a test that cannot wait for its answer."""
        ref = f"m{uuid4().hex}"
        self.media.put(ref, data, PDF, "estado.pdf")
        return InboundMessage(
            channel="telegram",
            external_id=ref,
            profile_id=OWNER,
            sender_role="owner",
            attachments=(Attachment(kind="pdf", media_ref=ref, mime=PDF, size=len(data)),),
            received_at=NOW,
        )

    async def deliver(self, messages: Sequence[InboundMessage]) -> None:
        """Run ``messages`` through the intake and return without waiting for their jobs."""
        assert self.chat._intake is not None
        async with asyncio.timeout(10):
            await persist(self.chat._intake, list(messages))

    async def settle(self) -> None:
        assert self.chat._intake is not None
        assert self.chat._intake.front_door is not None
        await self.chat._intake.front_door.settle()

    async def last_outbox_id(self) -> int:
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT coalesce(max(id), 0) FROM outbox")
            row = await cur.fetchone()
        assert row is not None
        return int(row[0])

    async def queued_after(self, last_id: int) -> list[OutboundMessage]:
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT payload_json FROM outbox WHERE id > %s ORDER BY id", (last_id,))
            return [OutboundMessage.model_validate(row[0]) for row in await cur.fetchall()]

    async def person_lock_is_free(self) -> bool:
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute("SELECT pg_try_advisory_xact_lock(hashtext(%s))", (LOCK_PREFIX + OWNER,))
            row = await cur.fetchone()
        assert row is not None
        return bool(row[0])

    def uploads(self) -> list[tuple[Any, ...]]:
        """The ``(folder_id, name, data, mime)`` of every file put in Drive."""
        return [args for method, args in self.folders.calls if method == "put_file"]

    async def year_folder(self, bank: str, currency: str) -> str:
        parent = "root"
        for part in (bank, currency, "2026"):
            parent = await self.folders.ensure_folder(parent, part)
        return parent

    async def rows(self) -> dict[str, bank_store.StatementRow]:
        async with self.pool.connection() as conn:
            return await bank_store.statements_of_month(conn, 2026, 11)

    async def line_count(self) -> int:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT count(*) FROM bank_lines WHERE account_code = 'BA-PEN' AND year = 2026 AND month = 11"
            )
            row = await cur.fetchone()
        assert row is not None
        return int(row[0])

    async def lines_read(self) -> bool:
        async with self.pool.connection() as conn:
            return await bank_store.lines_read(conn, "BA-PEN", 2026, 11)

    async def audit_details(self, action: str) -> list[dict[str, Any]]:
        async with self.pool.connection() as conn:
            return await kernel_store.audit_details(conn, "bank", action, "statement:BA-PEN:2026-11")

    async def focus(self) -> str | None:
        async with self.pool.connection() as conn:
            focus = await kernel_store.get_focus(conn, OWNER)
            return None if focus is None else focus.step

    async def copies_for_capture(self) -> int:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT count(*) FROM messages WHERE profile_id = %s AND external_id LIKE '%%#k'", (OWNER,)
            )
            row = await cur.fetchone()
        assert row is not None
        return int(row[0])

    async def stored_text(self) -> str:
        """Everything the database keeps of a message: statements, audit and outbox."""
        found: list[str] = []
        async with self.pool.connection() as conn:
            for table in ("bank_statements", "k_audit", "outbox"):
                cur = await conn.execute(f"SELECT t::text FROM {table} t")  # noqa: S608  fixed names
                found += [row[0] for row in await cur.fetchall()]
        return "\n".join(found)


@pytest_asyncio.fixture(loop_scope="session")
async def bank(db_pool: Pool, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> AsyncIterator[_Bank]:
    """An open waiting step; afterwards no password may be anywhere it was not given."""
    caplog.set_level("DEBUG")
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        # K-033 goes out once a day per module (E-D505), so which test failed first would decide who
        # sees it. Taking the window here keeps it out of every bank test; the kernel tests cover it.
        await claim(conn, "K-033:bank", timedelta(days=1))
    chat = _Bank(db_pool, tmp_path)
    await chat.open()
    yield chat
    assert PASSWORD not in await chat.stored_text()
    assert PASSWORD not in caplog.text
    assert all(PASSWORD.encode() not in data for _, _, data, _ in chat.uploads())
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


@pytest_asyncio.fixture(loop_scope="session")
async def copy_bank(db_pool: Pool, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> AsyncIterator[_Bank]:
    """An open waiting step with expenses on for the statement copy tests (R-G56)."""
    caplog.set_level("DEBUG")
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await claim(conn, "K-033:bank", timedelta(days=1))
    chat = _Bank(db_pool, tmp_path, expenses=True)
    await chat.open()
    yield chat
    assert PASSWORD not in await chat.stored_text()
    assert PASSWORD not in caplog.text
    assert all(PASSWORD.encode() not in data for _, _, data, _ in chat.uploads())
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


def _text_of(data: bytes) -> str:
    """The text of a PDF opened with no password."""
    document = pypdfium2.PdfDocument(io.BytesIO(data))
    try:
        return str(document[0].get_textpage().get_text_range())
    finally:
        document.close()


async def test_plain_statement_is_kept_and_recorded(bank: _Bank) -> None:
    """R-G33: the standard name in the year folder, the row's totals and BA-002."""
    data = _pen()

    replies = await bank.send(data)

    assert [r.text for r in replies] == [
        f"{HEADING}Banco A · soles · noviembre 2026. Lo guardé como {NAME_PEN}.\nPor enviar: 1."
    ]
    [(folder_id, name, stored, mime)] = bank.uploads()
    assert (folder_id, name, stored, mime) == (
        await bank.year_folder("Banco A", "Soles"),
        NAME_PEN,
        data,
        PDF,
    )
    row = (await bank.rows())["BA-PEN"]
    assert (row.total_in, row.total_out, row.closing_balance) == (
        Decimal("1200.00"),
        Decimal("800.00"),
        Decimal("5000.00"),
    )
    assert await bank.focus() == ids.WAITING


async def test_locked_statement_is_kept_without_its_password(bank: _Bank) -> None:
    """R-G33, E-D037: only the copy that opens with no password reaches Drive."""
    data = _usd()

    replies = await bank.send(data)

    assert [r.rule_id for r in replies] == ["BA-002"]
    assert "Quité la clave y lo guardé como" in replies[0].text
    [(_, name, stored, _)] = bank.uploads()
    assert name == NAME_USD
    assert b"/Encrypt" in data
    assert b"/Encrypt" not in stored
    assert "EXTRACTO MENSUAL" in _text_of(stored)
    assert data.hex() not in await bank.stored_text()


ACTIVATED = StoredSetting(
    "bank.accounts.BB-USD", {"name": "Banco B", "sheet_code": "BB", "active": True}, OWNER, NOW
)


async def _off_bank(pool: Pool, tmp_path: Path) -> _Bank:
    """A bank whose dollar account is off in the file."""
    async with pool.connection() as conn:
        await clear_expenses(conn)
    chat = _Bank(pool, tmp_path)
    chat.chat.erp_modules["bank"]["accounts"] = [BA_PEN, {**BB_USD, "active": False}]
    return chat


async def test_account_switched_on_in_admin_gets_its_password(db_pool: Pool, tmp_path: Path) -> None:
    """R-A27, E-D302: "Activar" reaches the next statement's passwords, and "Desactivar" takes it out."""
    bank = await _off_bank(db_pool, tmp_path)
    await bank.open()
    await bank.send(_usd())
    assert (bank.unlocker.calls, bank.unlocker.names) == (1, ())
    live = (await bank.chat.module("bank")).settings
    assert live is not None

    live.put(ACTIVATED.key, ACTIVATED)
    replies = await bank.send(_usd())

    assert bank.unlocker.names == ("bank_bb_usd",)
    assert [r.rule_id for r in replies] == ["BA-002"]


@pytest.mark.usefixtures("empty_settings")
async def test_account_switched_on_keeps_its_password_after_a_restart(db_pool: Pool, tmp_path: Path) -> None:
    """R-A27, E-D302: the stored "Activar" counts at start, though the file says the account is off."""
    bank = await _off_bank(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        await setting_store.save_setting(conn, ACTIVATED)
    await bank.open()

    replies = await bank.send(_usd())

    assert bank.unlocker.names == ("bank_bb_usd",)
    assert [r.rule_id for r in replies] == ["BA-002"]


@pytest.mark.parametrize(
    ("data", "rule_id"),
    [
        (_usd("otra-clave"), "BA-005"),
        (statement_pdf(["FACTURA ELECTRONICA", "Total 100.00"]), "BA-006"),
        (b"not a pdf at all", "BA-006"),
        (_pen("DOLARES"), "BA-009"),
        (_pen(end=date(2026, 11, 15)), "BA-007"),
    ],
    ids=["other-password", "invoice", "corrupt", "wrong-currency", "half-month"],
)
async def test_unfit_file_is_answered_and_nothing_is_kept(bank: _Bank, data: bytes, rule_id: str) -> None:
    """R-G33, D13: each refusal has its text, and neither Drive nor the table changes."""
    replies = await bank.send(data)

    assert [r.rule_id for r in replies] == [rule_id]
    assert bank.uploads() == []
    assert await bank.rows() == {}
    titles = [b.title for b in replies[0].buttons]
    assert titles == (["Es una factura", "Más tarde"] if rule_id == "BA-006" else [])


async def test_wrong_currency_and_half_month_say_what_they_read(bank: _Bank) -> None:
    """R-G33: BA-009 names the currency as a word, BA-007 the period read."""
    currency = await bank.send(_pen("DOLARES"))
    period = await bank.send(_pen(end=date(2026, 11, 15)))

    assert currency[0].text == f"{HEADING}La moneda del PDF (dólares) no es la de Banco A · soles."
    assert period[0].text == (
        f"{HEADING}Es de Banco A · soles, pero su periodo (01/11/2026 al 15/11/2026) "
        "no es un mes completo. Envíame el del mes."
    )


async def test_photo_is_not_a_statement(bank: _Bank) -> None:
    """R-G26, D13: a photo gets BA-006 and the way to capture."""
    replies = await bank.send(b"\xff\xd8synthetic", "image/jpeg", "foto.jpg")

    assert [r.rule_id for r in replies] == ["BA-006"]
    assert [b.title for b in replies[0].buttons] == ["Es una factura", "Más tarde"]


async def test_ba_006_with_the_bank_focus_open_ends_with_mas_tarde(bank: _Bank) -> None:
    """R-G26, R-K46: BA-006 in the open bank step has "Más tarde" after "Es una factura"."""
    replies = await bank.send(b"\xff\xd8synthetic", "image/jpeg", "foto.jpg")

    assert [r.rule_id for r in replies] == ["BA-006"]
    assert [(b.id, b.title) for b in replies[0].buttons] == [
        (PRESS_CAPTURE, "Es una factura"),
        (ids.LATER, "Más tarde"),
    ]


async def test_same_month_twice_changes_nothing(bank: _Bank) -> None:
    """R-G33: BA-008 with the name already kept."""
    await bank.send(_pen())

    replies = await bank.send(_pen())

    assert [r.text for r in replies] == [f"{HEADING}Ya tenía {NAME_PEN}. No cambié nada."]
    assert len(bank.uploads()) == 1
    assert list(await bank.rows()) == ["BA-PEN"]


@pytest.mark.parametrize("name", ["EC noviembre 2026.pdf", NAME_PEN], ids=["legacy", "standard"])
async def test_file_without_a_row_is_recorded_not_uploaded(bank: _Bank, name: str) -> None:
    """R-G33, D11, E-D670: Drive already has the month, so only the row is added, and it is confirmed."""
    folder_id = await bank.year_folder("Banco A", "Soles")
    file_id = await bank.folders.put_file(folder_id, name, b"synthetic", PDF)

    replies = await bank.send(_pen())

    assert [r.rule_id for r in replies] == ["BA-002"]
    assert f"Ya estaba en Drive como {name}.\nPor enviar: 1." in replies[0].text
    assert len(bank.uploads()) == 1  # the one above
    row = (await bank.rows())["BA-PEN"]
    assert (row.file_id, row.file_name, row.total_in) == (file_id, name, Decimal("1200.00"))


async def test_old_code_pen_drive_file_is_kept_not_uploaded_again(bank: _Bank) -> None:
    """R-G33: a Drive file with the old <code>_PEN_ name still counts and is kept, not uploaded again."""
    folder_id = await bank.year_folder("Banco A", "Soles")
    file_id = await bank.folders.put_file(folder_id, OLD_PEN, b"synthetic", PDF)

    replies = await bank.send(_pen())

    assert [r.rule_id for r in replies] == ["BA-002"]
    assert f"Ya estaba en Drive como {OLD_PEN}.\nPor enviar: 1." in replies[0].text
    assert [args[1] for args in bank.uploads()] == [OLD_PEN]
    row = (await bank.rows())["BA-PEN"]
    assert (row.file_id, row.file_name) == (file_id, OLD_PEN)


async def test_custom_file_name_pattern_names_the_statement_and_its_row(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G33: with a custom bank.file_name pattern a filed statement gets that name in Drive and its row."""
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    bank = _Bank(db_pool, tmp_path)
    bank.chat.erp_modules = {
        "bank": {
            "statements_folder_id": "root",
            "file_name": "{cuenta} {moneda} {mes}-{año}",
            "accounts": [BA_PEN, BB_USD],
        }
    }
    await bank.open()

    replies = await bank.send(_pen())

    assert [r.rule_id for r in replies] == ["BA-002"]
    assert [args[1] for args in bank.uploads()] == ["1234 SOL 11-2026.pdf"]
    assert (await bank.rows())["BA-PEN"].file_name == "1234 SOL 11-2026.pdf"


async def test_a_month_only_in_drive_still_takes_its_pdf_and_makes_no_second_copy(bank: _Bank) -> None:
    """R-G31, R-G33, E-D670: both files are in Drive with no rows; the PDF still records totals."""
    for bank_folder, currency_folder, name in (
        ("Banco A", "Soles", OLD_PEN),
        ("Banco B", "Dolares", NAME_USD),
    ):
        await bank.folders.put_file(await bank.year_folder(bank_folder, currency_folder), name, b"x", PDF)
    uploads = len(bank.uploads())

    bank.chat.at(NOW)
    opened = await bank.chat.press(ids.OPEN)
    first = await bank.send(_pen())
    second = await bank.send(_usd())

    assert [r.rule_id for r in opened] == ["BA-018"]
    assert [r.rule_id for r in first] == ["BA-002"]  # the other account still has no totals: the step stays
    assert [r.rule_id for r in second] == ["BA-011"]
    assert len(bank.uploads()) == uploads
    assert (await bank.rows())["BA-PEN"].total_in == Decimal("1200.00")
    assert set(await bank.rows()) == {"BA-PEN", "BB-USD"}


async def test_a_file_already_in_drive_keeps_its_row_when_the_answer_fails(
    bank: _Bank, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-G33, E-D200: also when this filing uploaded nothing."""
    folder_id = await bank.year_folder("Banco A", "Soles")
    file_id = await bank.folders.put_file(folder_id, NAME_PEN, b"synthetic", PDF)

    async def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("no audit")

    monkeypatch.setattr(kernel_store, "audit", broken)

    replies = await bank.send(_pen())

    assert [reply.rule_id for reply in replies] == ["K-001"]
    assert (await bank.rows())["BA-PEN"].file_id == file_id


async def test_statement_without_totals_is_filed(bank: _Bank) -> None:
    """R-G33: unreadable totals stay null."""
    await bank.send(_pen(total_in=None, total_out=None, closing=None))

    row = (await bank.rows())["BA-PEN"]
    assert (row.total_in, row.total_out, row.closing_balance) == (None, None, None)


async def test_last_missing_statement_closes_the_step(bank: _Bank) -> None:
    """D9: BA-011 and no more waiting."""
    await bank.send(_pen())

    replies = await bank.send(_usd())

    assert [r.text for r in replies] == [
        f"{HEADING}Banco B · dólares · noviembre 2026. Quité la clave y lo guardé como {NAME_USD}.\n"
        "Ya están todos los estados de cuenta hasta noviembre."
    ]
    assert await bank.focus() is None


async def test_drive_failure_records_nothing_and_a_resend_files_it(bank: _Bank) -> None:
    """D10, R-K14: K-001, then the same PDF is kept."""
    bank.folders.fail("put_file")

    failed = await bank.send(_pen())

    assert [r.rule_id for r in failed] == ["K-001"]
    assert await bank.rows() == {}
    again = await bank.send(_pen())
    assert [r.rule_id for r in again] == ["BA-002"]
    assert list(await bank.rows()) == ["BA-PEN"]


async def test_month_not_over_is_not_filed(bank: _Bank) -> None:
    """R-G33 a statement of the month still running gets BA-007 and nothing is kept."""
    replies = await bank.send(statement_pdf(month_lines_of("5678", "USD", "DICIEMBRE", 2026)))

    assert [r.rule_id for r in replies] == ["BA-007"]
    assert bank.uploads() == []


async def test_pdf_waits_while_another_sender_files_that_month(bank: _Bank) -> None:
    """R-G33 the month is locked before it is looked up, so two senders cannot both upload it."""
    async with bank.pool.connection() as conn:
        await bank_store.lock_month(conn, "BA-PEN", 2026, 11)
        sending = asyncio.create_task(bank.send(_pen()))
        done, _ = await asyncio.wait({sending}, timeout=3)
        assert not done
        assert bank.uploads() == []
    await sending

    assert len(bank.uploads()) == 1


async def test_last_statement_keeps_a_file_still_waiting_for_an_answer(bank: _Bank) -> None:
    """R-G26, R-G32 after BA-011 only "Es una factura" stays; the bank takes no more files."""
    await bank.send(b"not a pdf", mime="image/jpeg", name="foto.jpg")
    await bank.send(_pen())
    replies = await bank.send(_usd())

    assert [r.rule_id for r in replies] == ["BA-011"]
    assert await bank.focus() == PARKED_STEP
    uploaded = len(bank.uploads())
    assert [r.rule_id for r in await bank.send(_pen())] == ["BA-060"]  # asked first (R-G54), not BA-008
    assert len(bank.uploads()) == uploaded
    assert await bank.focus() == PARKED_STEP


async def test_later_with_a_file_waiting_stops_taking_statements(bank: _Bank) -> None:
    """R-G32, R-G26 "Más tarde" ends the wait; an "Adjuntar" never offered here does nothing."""
    await bank.send(b"not a pdf", mime="image/jpeg", name="foto.jpg")
    bank.chat.at(NOW)
    await bank.chat.press(ids.LATER)

    assert [r.rule_id for r in await bank.send(_pen())] == ["BA-060"]  # asked first (R-G54)
    assert bank.uploads() == []
    bank.chat.at(NOW)
    assert list(await bank.chat.press("k_fq_att")) == []
    assert await bank.rows() == {}
    assert await bank.focus() == PARKED_STEP
    before = await bank.copies_for_capture()
    bank.chat.at(NOW)
    await bank.chat.press("k_fq_cap")
    assert await bank.copies_for_capture() == before + 1


async def test_statements_waiting_to_be_read_hold_no_connection(bank: _Bank, db_pool: Pool) -> None:
    """R-G33: more PDFs than the pool has connections wait their turn and leave the pool free."""
    data = _pen()
    messages = [bank.message(data) for _ in range(db_pool.max_size + 1)]
    last_id = await bank.last_outbox_id()
    bank.unlocker.release.clear()
    try:
        await bank.deliver(messages)
        async with asyncio.timeout(2):
            await bank.unlocker.began.wait()
            # Every connection of the pool at once: not even the PDF being read holds one.
            held = [await db_pool.getconn() for _ in range(db_pool.max_size)]
        for conn in held:
            await db_pool.putconn(conn)
        assert (bank.unlocker.calls, bank.uploads()) == (1, [])
    finally:
        bank.unlocker.release.set()
        await bank.settle()

    rule_ids = sorted(str(m.rule_id) for m in await bank.queued_after(last_id))
    assert rule_ids == ["BA-002"] + ["BA-008"] * db_pool.max_size
    assert len(bank.uploads()) == 1
    assert list(await bank.rows()) == ["BA-PEN"]


async def test_a_slow_upload_leaves_the_persons_lock_free(
    bank: _Bank, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-G33: while Drive takes the file, the same person's next message is not held up."""
    uploading, release = asyncio.Event(), asyncio.Event()
    put_file = bank.folders.put_file

    async def held(folder_id: str, name: str, data: bytes, mime: str) -> str:
        uploading.set()
        await release.wait()
        return await put_file(folder_id, name, data, mime)

    monkeypatch.setattr(bank.folders, "put_file", held)
    last_id = await bank.last_outbox_id()
    sending = asyncio.create_task(bank.deliver([bank.message(_pen())]))
    try:
        async with asyncio.timeout(10):
            await uploading.wait()
        assert await bank.person_lock_is_free()
    finally:
        release.set()
        await sending
        await bank.settle()

    assert [m.rule_id for m in await bank.queued_after(last_id)] == ["BA-002"]
    assert (len(bank.uploads()), list(await bank.rows())) == (1, ["BA-PEN"])


async def test_an_unlock_that_times_out_answers_k001_and_records_nothing(bank: _Bank) -> None:
    """R-K14: a failure after the message committed is still answered."""
    bank.unlocker.error = TimeoutError()

    replies = await bank.send(_pen())

    assert [reply.rule_id for reply in replies] == ["K-001"]
    assert (bank.uploads(), await bank.rows()) == ([], {})


@pytest.mark.parametrize("moved_to", [None, "catalog"])
async def test_a_focus_that_left_while_reading_is_not_taken_back(bank: _Bank, moved_to: str | None) -> None:
    """R-G33: the answer to a person who left the bank offers no button and leaves their focus."""
    last_id = await bank.last_outbox_id()
    bank.unlocker.release.clear()
    try:
        await bank.deliver([bank.message(statement_pdf(["una carta cualquiera"]))])
        async with asyncio.timeout(10):
            await bank.unlocker.began.wait()
        async with bank.pool.connection() as conn:
            if moved_to is None:
                await kernel_store.close_focus(conn, OWNER)
            else:
                await kernel_store.set_focus(conn, OWNER, moved_to, "pick", {}, NOW)
    finally:
        bank.unlocker.release.set()
        await bank.settle()

    (reply,) = await bank.queued_after(last_id)
    assert (reply.rule_id, tuple(reply.buttons)) == ("BA-006", ())
    assert await bank.focus() == (None if moved_to is None else "pick")


async def test_a_failure_answering_keeps_the_uploaded_statements_row(
    bank: _Bank, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-K14, E-D200: an upload whose answer cannot be built still gets its row; only K-001 goes."""

    async def broken(*args: object) -> None:
        raise RuntimeError("no answer")

    monkeypatch.setattr(intake, "_confirm", broken)

    replies = await bank.send(_pen())

    assert [reply.rule_id for reply in replies] == ["K-001"]
    assert len(bank.uploads()) == 1
    assert (await bank.rows())["BA-PEN"].total_in == Decimal("1200.00")
    assert [reply.rule_id for reply in await bank.send(_pen())] == ["BA-008"]


async def test_a_row_that_fails_to_save_once_is_saved_again(
    bank: _Bank, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-G33, E-D200: a passing database failure after the upload does not lose the row."""
    save = bank_store.record_statement
    calls: list[None] = []

    async def fails_once(*args: Any, **kwargs: Any) -> None:
        calls.append(None)
        if len(calls) == 1:
            raise RuntimeError("database away")
        await save(*args, **kwargs)

    monkeypatch.setattr(bank_store, "record_statement", fails_once)

    replies = await bank.send(_pen())

    assert [reply.rule_id for reply in replies] == ["K-001"]
    assert list(await bank.rows()) == ["BA-PEN"]


async def test_a_row_that_never_saves_is_named_in_the_log(
    bank: _Bank, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """E-D200: when the row cannot be saved either, the log names the month to send again."""

    async def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("database away")

    monkeypatch.setattr(bank_store, "record_statement", broken)

    replies = await bank.send(_pen())

    assert [reply.rule_id for reply in replies] == ["K-001"]
    assert await bank.rows() == {}
    [record] = [r for r in caplog.records if r.name == intake.__name__]
    assert record.message == "statement may be in Drive with no row; send it again"
    assert (record.__dict__["account"], record.__dict__["period"]) == ("BA-PEN", "2026-11")


async def test_a_row_saved_by_another_filing_meanwhile_is_kept_not_overwritten(
    bank: _Bank, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """R-G33, E-D200: the row alone finds the month already has one; it changes nothing and fails not."""
    save = bank_store.record_statement
    calls: list[None] = []

    async def other_filing_wins(*args: Any, **kwargs: Any) -> None:
        calls.append(None)
        if len(calls) == 1:
            async with bank.pool.connection() as other:
                await save(other, **{**kwargs, "file_name": "otra.pdf", "total_in": Decimal("7")})
            raise RuntimeError("database away")
        await save(*args, **kwargs)

    monkeypatch.setattr(bank_store, "record_statement", other_filing_wins)
    caplog.set_level(logging.INFO, logger=intake.__name__)

    replies = await bank.send(_pen())

    assert [reply.rule_id for reply in replies] == ["K-001"]
    row = (await bank.rows())["BA-PEN"]
    assert (row.file_name, row.total_in) == ("otra.pdf", Decimal("7"))
    assert len(calls) == 2
    assert not [r for r in caplog.records if r.name == intake.__name__ and r.levelno >= logging.ERROR]


async def test_a_row_kept_during_a_shutdown_is_not_reported_missing(
    bank: _Bank, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """E-D123, E-D200: a filing that fails in its extra time but keeps the row claims no loss."""

    async def broken(*args: object) -> None:
        raise RuntimeError("no answer")

    monkeypatch.setattr(intake, "_confirm", broken)
    caplog.set_level(logging.INFO, logger=intake.__name__)
    upload = _HeldUpload(bank, monkeypatch)
    await bank.deliver([bank.message(_pen())])
    async with asyncio.timeout(10):
        await upload.stored.wait()

    stopping = asyncio.create_task(_shut_down(bank))
    await asyncio.sleep(0.2)  # the cancel has reached the job
    upload.release.set()
    await stopping

    assert list(await bank.rows()) == ["BA-PEN"]
    assert "statement saved in the shutdown's extra time" in caplog.messages
    assert "statement may be in Drive with no row; send it again" not in caplog.messages


class _HeldUpload:
    """``put_file`` that stores the file and then does not return until released."""

    def __init__(self, bank: _Bank, monkeypatch: pytest.MonkeyPatch) -> None:
        self.stored = asyncio.Event()
        self.release = asyncio.Event()
        self.cancelled = False
        self._put = bank.folders.put_file
        monkeypatch.setattr(bank.folders, "put_file", self.put_file)

    async def put_file(self, folder_id: str, name: str, data: bytes, mime: str) -> str:
        file_id = await self._put(folder_id, name, data, mime)
        self.stored.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        return file_id


async def _shut_down(bank: _Bank) -> None:
    """What a shutdown does to the jobs still running after its wait (E-D121)."""
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.05):
            await bank.settle()


async def test_a_shutdown_during_the_upload_still_records_the_statement(
    bank: _Bank, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """R-G33, E-D123: a month whose file reached Drive never counts as filed without its totals row."""
    caplog.set_level(logging.INFO, logger=intake.__name__)
    upload = _HeldUpload(bank, monkeypatch)
    last_id = await bank.last_outbox_id()
    await bank.deliver([bank.message(_pen())])
    async with asyncio.timeout(10):
        await upload.stored.wait()

    stopping = asyncio.create_task(_shut_down(bank))
    await asyncio.sleep(0.2)  # the cancel has reached the job
    upload.release.set()
    await stopping

    assert (await bank.rows())["BA-PEN"].total_in == Decimal("1200.00")
    assert [m.rule_id for m in await bank.queued_after(last_id)] == ["BA-002"]
    assert "statement saved in the shutdown's extra time" in caplog.messages


async def test_a_shutdown_before_the_upload_starts_none(bank: _Bank, monkeypatch: pytest.MonkeyPatch) -> None:
    """E-D123: only an upload already started gets the extra time; before it, nothing reaches Drive."""
    listing = asyncio.Event()

    async def held(folder_id: str) -> list[object]:
        listing.set()
        await asyncio.Event().wait()
        return []

    monkeypatch.setattr(bank.folders, "children", held)
    await bank.deliver([bank.message(_pen())])
    async with asyncio.timeout(5):  # shorter than the extra time: none is given here
        await listing.wait()
        await _shut_down(bank)

    assert (bank.uploads(), await bank.rows()) == ([], {})


async def test_a_shutdown_gives_up_on_an_upload_that_never_returns(
    bank: _Bank, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """E-D121, E-D123: after its extra wait the filing is cancelled, records nothing and names the month."""
    monkeypatch.setattr(intake, "_FINISH_S", 0.1)
    upload = _HeldUpload(bank, monkeypatch)
    await bank.deliver([bank.message(_pen())])
    async with asyncio.timeout(10):
        await upload.stored.wait()
        await _shut_down(bank)

    assert upload.cancelled
    assert await bank.rows() == {}
    [cut] = [r for r in caplog.records if r.name == intake.__name__]
    assert (cut.__dict__["account"], cut.__dict__["period"]) == ("BA-PEN", "2026-11")


async def test_a_shutdown_gives_up_on_a_copy_upload_that_never_returns(
    copy_bank: _Bank, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """R-G56, E-D121, E-D123: a copy upload that never returns is named as unused, not as missing a row."""
    monkeypatch.setattr(intake, "_FINISH_S", 0.1)
    await _seed_month(copy_bank, _with_lines())
    upload = _HeldUpload(copy_bank, monkeypatch)
    await copy_bank.deliver([copy_bank.message(_with_lines("ALTURA OTRA"))])
    async with asyncio.timeout(10):
        await upload.stored.wait()
        await _shut_down(copy_bank)

    assert upload.cancelled
    assert "statement copy may be in Drive unused; send it again" in caplog.messages
    assert "statement may be in Drive with no row; send it again" not in caplog.messages


async def test_a_copy_upload_finishing_in_the_extra_time_is_saved(
    copy_bank: _Bank, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """R-G56, E-D123: a copy upload that finishes during the shutdown's extra time logs the copy as saved."""
    caplog.set_level(logging.INFO, logger=intake.__name__)
    await _seed_month(copy_bank, _with_lines())
    upload = _HeldUpload(copy_bank, monkeypatch)
    await copy_bank.deliver([copy_bank.message(_with_lines("ALTURA OTRA"))])
    async with asyncio.timeout(10):
        await upload.stored.wait()

    stopping = asyncio.create_task(_shut_down(copy_bank))
    await asyncio.sleep(0.2)  # the cancel has reached the job
    upload.release.set()
    await stopping

    assert "statement copy saved in the shutdown's extra time" in caplog.messages


async def test_nothing_is_read_from_drive_after_the_upload(bank: _Bank) -> None:
    """R-G33: what is still missing is read first, so a Drive failure cannot undo a stored file's row."""
    await bank.send(_pen())

    assert bank.folders.calls[-1][0] == "put_file"


async def _seed_month(bank: _Bank, data: bytes, name: str = NAME_PEN) -> tuple[str, str]:
    """Seed the month's file in Drive and a row whose lines were never read (R-G56)."""
    folder_id = await bank.year_folder("Banco A", "Soles")
    file_id = await bank.folders.put_file(folder_id, name, data, PDF)
    async with bank.pool.connection() as conn:
        await bank_store.record_statement(
            conn,
            account_code="BA-PEN",
            year=2026,
            month=11,
            file_id=file_id,
            file_name=name,
            total_in=None,
            total_out=None,
            closing_balance=None,
            filed_by=OWNER,
        )
    return folder_id, file_id


async def test_different_pdf_for_an_unread_row_is_saved_as_a_copy(copy_bank: _Bank) -> None:
    """R-G56: a different PDF for a filed month with unread lines is saved as (2) and read; BA-044."""
    folder_id, first_id = await _seed_month(copy_bank, _with_lines())
    before = len(copy_bank.uploads())

    replies = await copy_bank.send(_with_lines("ALTURA OTRA"))

    assert [r.rule_id for r in replies] == ["BA-044"]
    assert replies[0].text == (
        f"{HEADING}Ya tenía {NAME_PEN} y este es distinto. Guardé este como {NAME_COPY} "
        "y leí sus movimientos: 4."
    )
    assert [args[1] for args in copy_bank.uploads()[before:]] == [NAME_COPY]
    assert NAME_COPY in copy_bank.folders.files_in(folder_id)
    row = (await copy_bank.rows())["BA-PEN"]
    assert (row.file_id, row.file_name) == (first_id, NAME_PEN)
    assert (row.total_in, row.total_out, row.closing_balance) == (
        Decimal("350.50"),
        Decimal("100.99"),
        Decimal("649.51"),
    )
    assert await copy_bank.line_count() == 4
    assert await copy_bank.lines_read() is True
    assert await copy_bank.audit_details("statement_copy_saved") == [{"copy": NAME_COPY, "count": 4}]


async def test_same_plain_pdf_again_for_an_unread_row_is_not_uploaded(copy_bank: _Bank) -> None:
    """R-G56: the same plain PDF for a filed month with unread lines is not saved again; BA-023."""
    folder_id, first_id = await _seed_month(copy_bank, _with_lines())
    before = len(copy_bank.uploads())

    replies = await copy_bank.send(_with_lines())

    assert [r.rule_id for r in replies] == ["BA-023"]
    assert replies[0].text == f"{HEADING}Ya tenía {NAME_PEN}. Ahora leí sus movimientos: 4."
    assert copy_bank.uploads()[before:] == []
    assert list(copy_bank.folders.files_in(folder_id)) == [NAME_PEN]
    row = (await copy_bank.rows())["BA-PEN"]
    assert (row.file_id, row.file_name) == (first_id, NAME_PEN)
    assert await copy_bank.line_count() == 4
    assert await copy_bank.audit_details("statement_lines_read") == [{"count": 4}]


async def test_same_locked_pdf_again_for_an_unread_row_is_not_uploaded(copy_bank: _Bank) -> None:
    """R-G56, E-D749: same extracted text as the saved copy, so a locked PDF is not saved again; BA-023."""
    folder_id, first_id = await _seed_month(copy_bank, _with_lines())
    before = len(copy_bank.uploads())

    replies = await copy_bank.send(_with_lines(password=PASSWORD))

    assert [r.rule_id for r in replies] == ["BA-023"]
    assert replies[0].text == f"{HEADING}Ya tenía {NAME_PEN}. Ahora leí sus movimientos: 4."
    assert copy_bank.uploads()[before:] == []
    assert list(copy_bank.folders.files_in(folder_id)) == [NAME_PEN]
    row = (await copy_bank.rows())["BA-PEN"]
    assert (row.file_id, row.file_name) == (first_id, NAME_PEN)
    assert await copy_bank.line_count() == 4


async def test_different_pdf_after_lines_were_read_is_not_uploaded(copy_bank: _Bank) -> None:
    """R-G56: once the month's lines were read, a different PDF changes nothing; BA-008."""
    first = await copy_bank.send(_with_lines())
    assert [r.rule_id for r in first] == ["BA-002"]
    before = len(copy_bank.uploads())

    replies = await copy_bank.send(_with_lines("ALTURA OTRA"))

    assert [r.rule_id for r in replies] == ["BA-008"]
    assert copy_bank.uploads()[before:] == []
    row = (await copy_bank.rows())["BA-PEN"]
    assert row.file_name == NAME_PEN
    assert await copy_bank.line_count() == 4


async def test_different_pdf_whose_lines_do_not_add_up_is_not_uploaded(copy_bank: _Bank) -> None:
    """R-G56, R-G42: a different PDF whose lines do not add up is not saved; admins get BA-027."""
    folder_id, _ = await _seed_month(copy_bank, _with_lines())
    before = len(copy_bank.uploads())
    last_id = await copy_bank.last_outbox_id()

    await copy_bank.send(_with_lines("ALTURA OTRA", summary=BAD_SUMMARY))

    queued = await copy_bank.queued_after(last_id)
    assert "BA-027" in [message.rule_id for message in queued]
    assert copy_bank.uploads()[before:] == []
    assert list(copy_bank.folders.files_in(folder_id)) == [NAME_PEN]
    assert await copy_bank.line_count() == 0
    assert await copy_bank.lines_read() is False


async def test_taken_copy_name_gets_the_next_number(copy_bank: _Bank) -> None:
    """R-G56: when (2) is taken by another content, the copy is saved as (3)."""
    folder_id, first_id = await _seed_month(copy_bank, _with_lines())
    await copy_bank.folders.put_file(folder_id, NAME_COPY, _with_lines("ALTURA DOS"), PDF)
    before = len(copy_bank.uploads())

    replies = await copy_bank.send(_with_lines("ALTURA TRES"))

    assert [r.rule_id for r in replies] == ["BA-044"]
    assert "Guardé este como 2026-11_BA_SOL_1234 (3).pdf" in replies[0].text
    assert [args[1] for args in copy_bank.uploads()[before:]] == ["2026-11_BA_SOL_1234 (3).pdf"]
    files = copy_bank.folders.files_in(folder_id)
    assert set(files) == {NAME_PEN, NAME_COPY, "2026-11_BA_SOL_1234 (3).pdf"}
    assert _text_of(files[NAME_COPY]) == _text_of(_with_lines("ALTURA DOS"))
    row = (await copy_bank.rows())["BA-PEN"]
    assert (row.file_id, row.file_name) == (first_id, NAME_PEN)


async def test_different_pdf_for_a_drive_file_without_a_row_is_recorded_as_copy(copy_bank: _Bank) -> None:
    """R-G56: a different PDF for a month only in Drive is saved as (2) and a new row records the copy."""
    folder_id = await copy_bank.year_folder("Banco A", "Soles")
    first_id = await copy_bank.folders.put_file(folder_id, NAME_PEN, _with_lines(), PDF)
    before = len(copy_bank.uploads())

    replies = await copy_bank.send(_with_lines("ALTURA OTRA"))

    assert [r.rule_id for r in replies] == ["BA-002"]
    assert f"Lo guardé como {NAME_COPY}." in replies[0].text
    assert [args[1] for args in copy_bank.uploads()[before:]] == [NAME_COPY]
    items = await copy_bank.folders.children(folder_id)
    copy_id = next(item.id for item in items if item.name == NAME_COPY)
    row = (await copy_bank.rows())["BA-PEN"]
    assert (row.file_id, row.file_name) == (copy_id, NAME_COPY)
    assert row.file_id != first_id
    assert (row.total_in, row.total_out, row.closing_balance) == (
        Decimal("350.50"),
        Decimal("100.99"),
        Decimal("649.51"),
    )
    assert await copy_bank.line_count() == 4


@pytest.mark.parametrize(
    "candidate",
    [_with_lines(password=PASSWORD), b"synthetic, not a PDF"],
    ids=["locked", "unreadable"],
)
async def test_an_unopenable_candidate_counts_as_different_and_gets_a_copy(
    copy_bank: _Bank, candidate: bytes
) -> None:
    """R-G56: a locked or unreadable month file counts as different, so the new PDF is saved as (2)."""
    folder_id, first_id = await _seed_month(copy_bank, candidate)
    before = len(copy_bank.uploads())

    replies = await copy_bank.send(_with_lines("ALTURA OTRA"))

    assert [r.rule_id for r in replies] == ["BA-044"]
    assert [args[1] for args in copy_bank.uploads()[before:]] == [NAME_COPY]
    assert NAME_COPY in copy_bank.folders.files_in(folder_id)
    row = (await copy_bank.rows())["BA-PEN"]
    assert (row.file_id, row.file_name) == (first_id, NAME_PEN)
    assert await copy_bank.line_count() == 4
    assert await copy_bank.lines_read() is True


async def test_a_failed_unlock_of_the_drive_copy_still_saves_the_statement(
    copy_bank: _Bank, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-G56: a RuntimeError opening the Drive copy leaves it as different; the new PDF is saved as (2)."""
    folder_id, first_id = await _seed_month(copy_bank, _with_lines())
    unlock = copy_bank.unlocker.unlock

    async def only_the_copy(data: bytes, names: Sequence[str]) -> UnlockedPdf:
        if not names:
            raise RuntimeError("helper crashed")
        return await unlock(data, names)

    monkeypatch.setattr(copy_bank.unlocker, "unlock", only_the_copy)
    before = len(copy_bank.uploads())

    replies = await copy_bank.send(_with_lines("ALTURA OTRA"))

    assert [r.rule_id for r in replies] == ["BA-044"]
    assert [args[1] for args in copy_bank.uploads()[before:]] == [NAME_COPY]
    assert NAME_COPY in copy_bank.folders.files_in(folder_id)
    row = (await copy_bank.rows())["BA-PEN"]
    assert (row.file_id, row.file_name) == (first_id, NAME_PEN)
    assert await copy_bank.line_count() == 4


async def test_custom_pattern_ending_in_cuenta_gets_a_copy(db_pool: Pool, tmp_path: Path) -> None:
    """R-G56: with a pattern ending in "({cuenta})" a different PDF is saved as the next copy name."""
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    original = "2026-11_SOL (1234).pdf"
    copy = "2026-11_SOL (1234) (2).pdf"
    bank = _Bank(db_pool, tmp_path, expenses=True)
    bank.chat.erp_modules["bank"]["file_name"] = "{año}-{mes}_{moneda} ({cuenta})"
    await bank.open()
    folder_id, first_id = await _seed_month(bank, _with_lines(), name=original)
    before = len(bank.uploads())

    replies = await bank.send(_with_lines("ALTURA OTRA"))

    assert [r.rule_id for r in replies] == ["BA-044"]
    assert f"Guardé este como {copy}" in replies[0].text
    assert [args[1] for args in bank.uploads()[before:]] == [copy]
    assert copy in bank.folders.files_in(folder_id)
    row = (await bank.rows())["BA-PEN"]
    assert (row.file_id, row.file_name) == (first_id, original)
    assert await bank.lines_read() is True


async def test_a_missing_month_file_and_unreadable_row_file_still_get_the_copy(copy_bank: _Bank) -> None:
    """R-G56: a row whose file is gone and unreadable still saves a different PDF as (2); BA-044."""
    copy_bank.folders.fail("read_file", times=1, error=StorageRefused)
    async with copy_bank.pool.connection() as conn:
        await bank_store.record_statement(
            conn,
            account_code="BA-PEN",
            year=2026,
            month=11,
            file_id="gone-file-id",
            file_name=NAME_PEN,
            total_in=None,
            total_out=None,
            closing_balance=None,
            filed_by=OWNER,
        )
    before = len(copy_bank.uploads())

    replies = await copy_bank.send(_with_lines("ALTURA OTRA"))

    assert [r.rule_id for r in replies] == ["BA-044"]
    assert f"Guardé este como {NAME_COPY}" in replies[0].text
    assert [args[1] for args in copy_bank.uploads()[before:]] == [NAME_COPY]
    folder_id = await copy_bank.year_folder("Banco A", "Soles")
    assert NAME_COPY in copy_bank.folders.files_in(folder_id)
    row = (await copy_bank.rows())["BA-PEN"]
    assert (row.file_id, row.file_name) == ("gone-file-id", NAME_PEN)
    assert await copy_bank.line_count() == 4
    assert await copy_bank.lines_read() is True


async def test_a_copy_with_the_same_text_is_reused_without_upload(copy_bank: _Bank) -> None:
    """R-G56: a new PDF with the same text as an earlier copy is not uploaded; BA-044 names (2)."""
    folder_id, first_id = await _seed_month(copy_bank, _with_lines())
    await copy_bank.folders.put_file(folder_id, NAME_COPY, _with_lines("ALTURA DOS"), PDF)
    before = len(copy_bank.uploads())

    replies = await copy_bank.send(_with_lines("ALTURA DOS"))

    assert [r.rule_id for r in replies] == ["BA-044"]
    assert f"Guardé este como {NAME_COPY}" in replies[0].text
    assert copy_bank.uploads()[before:] == []
    assert set(copy_bank.folders.files_in(folder_id)) == {NAME_PEN, NAME_COPY}
    row = (await copy_bank.rows())["BA-PEN"]
    assert (row.file_id, row.file_name) == (first_id, NAME_PEN)
    assert await copy_bank.line_count() == 4
    assert await copy_bank.audit_details("statement_copy_saved") == [{"copy": NAME_COPY, "count": 4}]


async def test_same_text_as_the_original_for_a_drive_only_month_is_not_uploaded(copy_bank: _Bank) -> None:
    """R-G56: with no row, a PDF with the same text as the original in Drive is not uploaded."""
    folder_id = await copy_bank.year_folder("Banco A", "Soles")
    original_id = await copy_bank.folders.put_file(folder_id, NAME_PEN, _with_lines(), PDF)
    before = len(copy_bank.uploads())

    replies = await copy_bank.send(_with_lines())

    assert [r.rule_id for r in replies] == ["BA-002"]
    assert f"Ya estaba en Drive como {NAME_PEN}." in replies[0].text
    assert copy_bank.uploads()[before:] == []
    row = (await copy_bank.rows())["BA-PEN"]
    assert (row.file_id, row.file_name) == (original_id, NAME_PEN)
    assert await copy_bank.line_count() == 4


async def test_zip_with_two_statements_files_both(bank: _Bank) -> None:
    """R-G55: a zip with two statements files both rows and answers BA-002 then BA-011."""
    data = _zip(("soles.pdf", _pen()), ("dolares.pdf", _usd()))

    replies = await bank.send(data, ZIP, "estados.zip")

    assert [r.rule_id for r in replies] == ["BA-002", "BA-011"]
    assert set(await bank.rows()) == {"BA-PEN", "BB-USD"}
    assert sorted(args[1] for args in bank.uploads()) == sorted([NAME_PEN, NAME_USD])
    assert await bank.focus() is None


async def test_zip_names_non_statements_in_one_ba050_without_buttons(bank: _Bank) -> None:
    """R-G55: a .txt and a non-statement PDF are named in one BA-050, with no button, and nothing is filed."""
    invoice = statement_pdf(["FACTURA ELECTRONICA", "Total 100.00"])
    data = _zip(("notas.txt", b"hola"), ("factura.pdf", invoice))

    replies = await bank.send(data, ZIP, "estados.zip")

    assert [r.rule_id for r in replies] == ["BA-050"]
    assert replies[0].text == f"{HEADING}Sin cambios, no parecen estados de cuenta: notas.txt, factura.pdf."
    assert replies[0].buttons == ()
    assert (bank.uploads(), await bank.rows()) == ([], {})


async def test_zip_names_locked_pdf_in_ba051_and_files_the_good_one(bank: _Bank) -> None:
    """R-G55: a PDF no saved password opens is named in BA-051 while a good one beside it is filed."""
    data = _zip(("bueno.pdf", _pen()), ("bloqueado.pdf", _usd("otra-clave")))

    replies = await bank.send(data, ZIP, "estados.zip")

    assert [r.rule_id for r in replies] == ["BA-002", "BA-051"]
    assert replies[1].text == (
        f"{HEADING}No pude abrir con las claves guardadas: bloqueado.pdf. Envía sin clave lo que falte."
    )
    assert [args[1] for args in bank.uploads()] == [NAME_PEN]
    assert list(await bank.rows()) == ["BA-PEN"]


async def test_zip_with_wrong_currency_statement_answers_ba009_and_files_the_other(bank: _Bank) -> None:
    """R-G55: a wrong-currency statement in a zip answers BA-009, the good one is filed and no BA-050."""
    data = _zip(("soles-en-dolares.pdf", _pen("DOLARES")), ("dolares.pdf", _usd()))

    replies = await bank.send(data, ZIP, "estados.zip")

    rule_ids = [r.rule_id for r in replies]
    assert len(rule_ids) == 2
    assert rule_ids[0] == "BA-009"
    assert rule_ids[1] in {"BA-002", "BA-011"}
    assert "BA-050" not in rule_ids
    assert [args[1] for args in bank.uploads()] == [NAME_USD]
    assert set(await bank.rows()) == {"BB-USD"}


async def test_zip_whose_download_is_refused_answers_ba052(bank: _Bank) -> None:
    """R-G55: a zip the channel refuses to hand over (over its cap) answers BA-052 and files nothing."""
    bank.media.fail(refused=True)

    replies = await bank.send(_zip(("soles.pdf", _pen())), ZIP, "estados.zip")

    assert [r.rule_id for r in replies] == ["BA-052"]
    assert (bank.uploads(), await bank.rows()) == ([], {})


async def test_broken_zip_answers_ba052(bank: _Bank) -> None:
    """R-G55: a .zip that cannot be opened answers BA-052 and files nothing."""
    replies = await bank.send(b"not a zip", ZIP, "estados.zip")

    assert [r.rule_id for r in replies] == ["BA-052"]
    assert (bank.uploads(), await bank.rows()) == ([], {})


async def test_zip_over_the_entry_cap_answers_ba054(bank: _Bank) -> None:
    """R-G55: a zip with more entries than the cap answers BA-054 and files nothing."""
    data = _zip(*[(f"nota{index}.txt", b"x") for index in range(21)])

    replies = await bank.send(data, ZIP, "estados.zip")

    assert [r.rule_id for r in replies] == ["BA-054"]
    assert (bank.uploads(), await bank.rows()) == ([], {})


async def test_empty_zip_answers_ba053(bank: _Bank) -> None:
    """R-G55: an empty .zip answers BA-053 and files nothing."""
    replies = await bank.send(_zip(), ZIP, "estados.zip")

    assert [r.rule_id for r in replies] == ["BA-053"]
    assert (bank.uploads(), await bank.rows()) == ([], {})


async def test_zip_without_a_waiting_bank_step_is_refused_and_files_nothing(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G55: with no bank step open a .zip is refused as before and files nothing."""
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    unopened = _Bank(db_pool, tmp_path)
    data = _zip(("soles.pdf", _pen()))

    replies = await unopened.send(data, ZIP, "estados.zip")

    assert [r.rule_id for r in replies] == ["BR-E07"]
    assert (unopened.uploads(), await unopened.rows()) == ([], {})


async def test_zip_files_the_good_statement_and_names_the_failed_one_in_ba055(
    bank: _Bank, caplog: pytest.LogCaptureFixture
) -> None:
    """R-G55: a statement whose upload fails is named in BA-055, the other is filed, no K-001,
    and the after-commit job fails to the admins.
    """
    async with bank.pool.connection() as conn, conn.transaction():
        await delete(conn, "K-033:bank")
    bank.folders.fail("put_file")
    data = _zip(("soles.pdf", _pen()), ("dolares.pdf", _usd()))

    replies = await bank.send(data, ZIP, "estados.zip")

    assert [r.rule_id for r in replies] == ["BA-002", "BA-055", "K-033"]
    assert replies[1].text == f"{HEADING}No pude archivar: soles.pdf. Envíalos de nuevo en un momento."
    folder_id = await bank.year_folder("Banco B", "Dolares")
    assert list(bank.folders.files_in(folder_id)) == [NAME_USD]
    assert list(await bank.rows()) == ["BB-USD"]
    assert "ERP module bank after-commit job failed" in caplog.messages


async def test_zip_names_a_pdf_over_the_cap_in_ba056_and_files_the_good_one(bank: _Bank) -> None:
    """R-G55: a PDF over the size cap is named in BA-056, the good one is filed and no BA-050 is sent."""
    cap = _media_limits().max_bytes.pdf
    big = b"%PDF-1.7 " + b"x" * cap
    data = _zip(("soles.pdf", _pen()), ("grande.pdf", big))

    replies = await bank.send(data, ZIP, "estados.zip")

    assert [r.rule_id for r in replies] == ["BA-002", "BA-056"]
    assert replies[1].text == f"{HEADING}Sin cambios, pesan demasiado: grande.pdf."
    assert [args[1] for args in bank.uploads()] == [NAME_PEN]
    assert list(await bank.rows()) == ["BA-PEN"]


async def test_zip_over_the_compression_ratio_answers_ba054(bank: _Bank) -> None:
    """R-G55: a zip over the compression ratio answers BA-054 and files nothing."""
    data = _zip(
        ("soles.pdf", _pen()),
        ("relleno.txt", b"a" * 100_000),
        compression=zipfile.ZIP_DEFLATED,
    )

    replies = await bank.send(data, ZIP, "estados.zip")

    assert [r.rule_id for r in replies] == ["BA-054"]
    assert (bank.uploads(), await bank.rows()) == ([], {})


async def test_zip_with_an_encrypted_member_answers_ba052(bank: _Bank) -> None:
    """R-G55: a zip with an encrypted member answers BA-052 and files nothing."""
    replies = await bank.send(_encrypted_zip(("soles.pdf", _pen())), ZIP, "estados.zip")

    assert [r.rule_id for r in replies] == ["BA-052"]
    assert (bank.uploads(), await bank.rows()) == ([], {})


async def _one_month_bank(pool: Pool, tmp_path: Path) -> _Bank:
    """A bank whose only pending statement is BA-PEN November: BB-USD starts in December."""
    async with pool.connection() as conn:
        await clear_expenses(conn)
    chat = _Bank(pool, tmp_path)
    chat.chat.erp_modules["bank"]["accounts"] = [BA_PEN, {**BB_USD, "first_month": "2026-12"}]
    return chat


async def test_zip_sends_ba050_after_its_first_pdf_closes_the_step(db_pool: Pool, tmp_path: Path) -> None:
    """R-G55: after the first PDF closes the step (BA-011), a non-statement PDF is still named in BA-050."""
    bank = await _one_month_bank(db_pool, tmp_path)
    await bank.open()
    invoice = statement_pdf(["FACTURA ELECTRONICA", "Total 100.00"])
    data = _zip(("soles.pdf", _pen()), ("factura.pdf", invoice))

    replies = await bank.send(data, ZIP, "estados.zip")

    assert [r.rule_id for r in replies] == ["BA-011", "BA-050"]
    assert replies[1].text == f"{HEADING}Sin cambios, no parecen estados de cuenta: factura.pdf."
    assert [args[1] for args in bank.uploads()] == [NAME_PEN]
    assert list(await bank.rows()) == ["BA-PEN"]
    assert await bank.focus() is None


async def test_zip_files_a_second_statement_after_the_first_closes_the_step(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G55: after the first PDF closes the step (BA-011), a second statement is still filed."""
    bank = await _one_month_bank(db_pool, tmp_path)
    await bank.open()
    data = _zip(("soles.pdf", _pen()), ("dolares.pdf", _usd()))

    replies = await bank.send(data, ZIP, "estados.zip")

    assert [r.rule_id for r in replies] == ["BA-011", "BA-011"]
    assert [args[1] for args in bank.uploads()] == [NAME_PEN, NAME_USD]
    assert set(await bank.rows()) == {"BA-PEN", "BB-USD"}
    assert await bank.focus() is None
