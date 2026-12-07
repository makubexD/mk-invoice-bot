"""R-G33: a statement sent in the chat is unlocked, named, kept in Drive and recorded."""

from __future__ import annotations

import asyncio
import io
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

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
from integration.expenses_fakes import FakeFolders, FakeMedia
from invoicebot.kernel import store as kernel_store
from invoicebot.kernel.registry import PARKED_STEP
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.bank import api, ids
from invoicebot.modules.bank import store as bank_store
from invoicebot.pdfunlock.unlock import HelperUnlocker
from invoicebot.queue.worker import HEAVY

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

NOW = datetime(2026, 12, 1, 15, tzinfo=UTC)
PASSWORD = "clave-a"  # noqa: S105  # synthetic, opens only the PDFs built here
PDF = "application/pdf"
NAME_PEN = "2026-11_BA-PEN_PEN_1234.pdf"
NAME_USD = "2026-11_BB-USD_USD_5678.pdf"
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


class _Bank:
    """The owner in the bank's waiting step, with the Drive tree the intake writes to."""

    def __init__(self, pool: Pool, tmp_path: Path) -> None:
        self.pool = pool
        self.folders = FakeFolders("root")
        deps = ModuleDeps(
            sunat=catalog_fake_sunat(),
            company_ruc=COMPANY_RUC,
            folders=self.folders,
            media=FakeMedia(),
            pdf_unlocker=HelperUnlocker(passwords=(PASSWORD,), slot=HEAVY),
        )
        self.chat = CatalogChat(
            pool, tmp_path, "telegram", factories={"bank": api.build}, deps=deps, sender=OWNER
        )
        self.chat.erp_modules = {"bank": {"statements_folder_id": "root", "accounts": [BA_PEN, BB_USD]}}

    async def open(self) -> None:
        self.chat.at(NOW)
        await self.chat.press(ids.OPEN)

    async def send(self, data: bytes, mime: str = PDF, name: str = "estado.pdf") -> Replies:
        self.chat.at(NOW)
        return await self.chat.send_file(name, mime, data)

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
    chat = _Bank(db_pool, tmp_path)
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
        f"{HEADING}Banco A · soles · noviembre 2026. Lo guardé como {NAME_PEN}.\nFaltan 1."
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
    assert stored != data
    assert "EXTRACTO MENSUAL" in _text_of(stored)
    assert data.hex() not in await bank.stored_text()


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
    assert titles == (["Es una factura"] if rule_id == "BA-006" else [])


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
    assert [b.title for b in replies[0].buttons] == ["Es una factura"]


async def test_same_month_twice_changes_nothing(bank: _Bank) -> None:
    """R-G33: BA-008 with the name already kept."""
    await bank.send(_pen())

    replies = await bank.send(_pen())

    assert [r.text for r in replies] == [f"{HEADING}Ya tenía {NAME_PEN}. No cambié nada."]
    assert len(bank.uploads()) == 1
    assert list(await bank.rows()) == ["BA-PEN"]


@pytest.mark.parametrize("name", ["EC noviembre 2026.pdf", NAME_PEN], ids=["legacy", "standard"])
async def test_file_without_a_row_is_recorded_not_uploaded(bank: _Bank, name: str) -> None:
    """R-G33, D11: Drive already has the month, so only the row is added."""
    folder_id = await bank.year_folder("Banco A", "Soles")
    file_id = await bank.folders.put_file(folder_id, name, b"synthetic", PDF)

    replies = await bank.send(_pen())

    assert [r.text for r in replies] == [f"{HEADING}Ya tenía {name}. No cambié nada."]
    assert len(bank.uploads()) == 1  # the one above
    row = (await bank.rows())["BA-PEN"]
    assert (row.file_id, row.file_name, row.total_in) == (file_id, name, Decimal("1200.00"))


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
    assert [r.rule_id for r in await bank.send(_pen())] == ["BR-S09"]  # capture's, not BA-008


async def test_later_with_a_file_waiting_stops_taking_statements(bank: _Bank) -> None:
    """R-G32, R-G26 "Recordarme mañana" ends the wait; an "Adjuntar" never offered here does nothing."""
    await bank.send(b"not a pdf", mime="image/jpeg", name="foto.jpg")
    bank.chat.at(NOW)
    await bank.chat.press(ids.LATER)

    assert [r.rule_id for r in await bank.send(_pen())] == ["BR-S09"]
    bank.chat.at(NOW)
    assert list(await bank.chat.press("k_fq_att")) == []
    assert await bank.rows() == {}
    assert await bank.focus() == PARKED_STEP
    before = await bank.copies_for_capture()
    bank.chat.at(NOW)
    await bank.chat.press("k_fq_cap")
    assert await bank.copies_for_capture() == before + 1
