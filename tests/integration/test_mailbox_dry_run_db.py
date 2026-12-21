"""R-9.16: the read-only mailbox dry run against Postgres: rows, CSV, no writes, since, cap and reruns."""

from __future__ import annotations

import csv
import io
import uuid
from collections.abc import Sequence
from dataclasses import astuple, dataclass
from datetime import UTC, date, datetime
from typing import Any

import pytest
from psycopg import AsyncConnection, sql
from psycopg_pool import AsyncConnectionPool

from invoicebot.kernel.files import FileText, MediaFile
from invoicebot.modules.expenses.mailbox_dry_run import (
    CSV_COLUMNS,
    CSV_MIME,
    CSV_NAME,
    SEARCH_TOP,
    ReportTarget,
    Row,
    Run,
    scan,
)

type Conn = AsyncConnection[Any]
type Pool = AsyncConnectionPool[Conn]

pytestmark = pytest.mark.asyncio(loop_scope="session")

_RUC = "20000000001"
_SENDER = '"Proveedor Uno" <facturas@proveedor.example>'
_DOMAIN = "proveedor.example"
_RECEIVED = datetime(2025, 12, 30, 12, 0, tzinfo=UTC)
_SINCE = date(2025, 12, 1)
_STATEMENT_NAME = "2026-01_BANCO-A_SOL_1234.pdf"
_INVENTORY_PREFIX = "mailbox-dry-run-test-%"
#: The tables filing an invoice, a statement or a book row would write to, if present.
_FILING_TABLES = (
    "expenses_expenses",
    "expenses_documents",
    "bank_statements",
    "bank_lines",
    "expenses_book_rows",
)

_FOUR_EXPECTED: list[tuple[Any, ...]] = [
    (
        "m1",
        date(2025, 12, 30),
        _DOMAIN,
        "invoice",
        "Empresa/Facturas/2025",
        "Factura_F001-123.pdf",
        "ok",
        "",
    ),
    (
        "m2",
        date(2025, 12, 30),
        _DOMAIN,
        "invoice",
        "Empresa/Facturas/2025",
        "Factura_F001-200.pdf",
        "duplicate",
        "inventory",
    ),
    (
        "m3",
        date(2025, 12, 30),
        _DOMAIN,
        "statement",
        "Empresa/EECC/2026",
        _STATEMENT_NAME,
        "ok",
        "",
    ),
    (
        "m4",
        date(2025, 12, 30),
        _DOMAIN,
        "invoice",
        None,
        "suelta.pdf",
        "needs-human",
        "no xml",
    ),
]

_FOUR_CSV_ROWS: list[list[str]] = [
    [
        "m1",
        "2025-12-30",
        _DOMAIN,
        "invoice",
        "Empresa/Facturas/2025",
        "Factura_F001-123.pdf",
        "ok",
        "",
    ],
    [
        "m2",
        "2025-12-30",
        _DOMAIN,
        "invoice",
        "Empresa/Facturas/2025",
        "Factura_F001-200.pdf",
        "duplicate",
        "inventory",
    ],
    [
        "m3",
        "2025-12-30",
        _DOMAIN,
        "statement",
        "Empresa/EECC/2026",
        _STATEMENT_NAME,
        "ok",
        "",
    ],
    [
        "m4",
        "2025-12-30",
        _DOMAIN,
        "invoice",
        "",
        "suelta.pdf",
        "needs-human",
        "no xml",
    ],
]


@dataclass(frozen=True)
class _Message:
    id: str
    received_at: datetime
    sender: str


@dataclass(frozen=True)
class _Attachment:
    id: str
    name: str
    size: int


@dataclass(frozen=True)
class _SentFile:
    id: str
    name: str
    data: bytes


@dataclass(frozen=True)
class _PutFile:
    folder_id: str
    name: str
    data: bytes
    mime: str


class _FakeMailbox:
    """A DryRunMailbox over synthetic messages that records every call it receives."""

    def __init__(
        self,
        messages: Sequence[_Message],
        attachments: dict[str, list[_Attachment]],
        blobs: dict[tuple[str, str], bytes],
    ) -> None:
        self.calls: list[tuple[str, ...]] = []
        self._messages = list(messages)
        self._attachments = attachments
        self._blobs = blobs

    async def search(self, term: str, top: int) -> list[_Message]:
        self.calls.append(("search", term, str(top)))
        return self._messages[:top]

    async def attachments(self, message_id: str) -> list[_Attachment]:
        self.calls.append(("attachments", message_id))
        return self._attachments.get(message_id, [])

    async def download(self, message_id: str, attachment_id: str, max_bytes: int) -> bytes:
        self.calls.append(("download", message_id, attachment_id))
        return self._blobs[(message_id, attachment_id)]


class _FakeReader:
    """A FileReader returning the FileText mapped to each XML name."""

    def __init__(self, texts: dict[str, FileText]) -> None:
        self.calls: list[str] = []
        self._texts = texts

    async def read(self, file: MediaFile) -> FileText:
        self.calls.append(file.name)
        return self._texts[file.name]


class _FakeSink:
    """A ReportSink recording every put_file call."""

    def __init__(self) -> None:
        self.calls: list[_PutFile] = []

    async def put_file(self, folder_id: str, name: str, data: bytes, mime: str) -> str:
        self.calls.append(_PutFile(folder_id, name, data, mime))
        return f"file-{len(self.calls)}"


def _pdf(label: str) -> bytes:
    return b"%PDF-1.4\n" + label.encode()


def _xml() -> bytes:
    return b"<Invoice/>"


def _mailbox(messages: Sequence[tuple[_Message, Sequence[_SentFile]]]) -> _FakeMailbox:
    heads = [message for message, _ in messages]
    attachments = {
        message.id: [_Attachment(sent.id, sent.name, len(sent.data)) for sent in files]
        for message, files in messages
    }
    blobs = {(message.id, sent.id): sent.data for message, files in messages for sent in files}
    return _FakeMailbox(heads, attachments, blobs)


def _statement_rule(name: str) -> tuple[int, str] | None:
    return (2026, name) if name == _STATEMENT_NAME else None


def _four_messages() -> list[tuple[_Message, tuple[_SentFile, ...]]]:
    return [
        (
            _Message("m1", _RECEIVED, _SENDER),
            (
                _SentFile("a1", "factura.pdf", _pdf("uno")),
                _SentFile("a2", "factura.xml", _xml()),
            ),
        ),
        (
            _Message("m2", _RECEIVED, _SENDER),
            (
                _SentFile("b1", "factura2.pdf", _pdf("dos")),
                _SentFile("b2", "factura2.xml", _xml()),
            ),
        ),
        (
            _Message("m3", _RECEIVED, _SENDER),
            (_SentFile("c1", _STATEMENT_NAME, _pdf("estado")),),
        ),
        (
            _Message("m4", _RECEIVED, _SENDER),
            (_SentFile("d1", "suelta.pdf", _pdf("suelta")),),
        ),
    ]


def _four_reader() -> _FakeReader:
    return _FakeReader(
        {
            "factura.xml": FileText("", doc="F001-123", issuer=_RUC, kind="factura"),
            "factura2.xml": FileText("", doc="F001-200", issuer=_RUC, kind="factura"),
        }
    )


async def _seed_inventory(conn: Conn) -> None:
    await conn.execute("DELETE FROM reconcile_inventory WHERE drive_id LIKE %s", (_INVENTORY_PREFIX + "%",))
    await conn.execute(
        """
        INSERT INTO reconcile_inventory
            (drive_id, folder_path, name, size_bytes, supplier_ruc, serie_numero)
        VALUES ('mailbox-dry-run-test-1', 'Empresa/Facturas/2025',
                'Factura_F001-200.pdf', 99, %s, 'F001-200')
        """,
        (_RUC,),
    )


async def _clear_inventory(conn: Conn) -> None:
    await conn.execute("DELETE FROM reconcile_inventory WHERE drive_id LIKE %s", (_INVENTORY_PREFIX + "%",))


async def _run_scan(
    conn: Conn,
    mailbox: _FakeMailbox,
    reader: _FakeReader,
    sink: _FakeSink,
    run: Run,
) -> list[Row]:
    target = ReportTarget(sink=sink, csv_folder="csv-folder", escape=lambda cell: cell)
    return await scan(
        mailbox,
        reader,
        conn,
        target,
        run=run,
        statement_rule=_statement_rule,
    )


async def _stored_rows(conn: Conn, run_id: uuid.UUID) -> list[tuple[Any, ...]]:
    cur = await conn.execute(
        """
        SELECT message_id, received, sender_domain, attachment_kind,
               proposed_folder, proposed_name, status, reason
        FROM mailbox_dry_run
        WHERE run_id = %s
        ORDER BY message_id, proposed_name, reason
        """,
        (run_id,),
    )
    return await cur.fetchall()


async def _csv_lines(sink: _FakeSink) -> list[list[str]]:
    assert len(sink.calls) == 1
    put = sink.calls[0]
    assert (put.folder_id, put.name, put.mime) == ("csv-folder", CSV_NAME, CSV_MIME)
    return list(csv.reader(io.StringIO(put.data.decode("utf-8-sig"))))


async def _table_counts(conn: Conn, tables: Sequence[str]) -> dict[str, int]:
    cur = await conn.execute(
        """
        SELECT table_name FROM information_schema.tables
        WHERE table_schema = current_schema() AND table_name = ANY(%s)
        """,
        (list(tables),),
    )
    existing = sorted(row[0] for row in await cur.fetchall())
    assert existing == sorted(tables)
    counts: dict[str, int] = {}
    for table in existing:
        counted = await conn.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table)))
        row = await counted.fetchone()
        assert row is not None
        counts[table] = row[0]
    return counts


async def test_scan_four_messages_writes_table_rows_and_one_csv(db_pool: Pool) -> None:
    """R-9.16: four messages give the step 2 statuses in mailbox_dry_run and the same rows in one CSV."""
    run_id = uuid.uuid4()
    mailbox = _mailbox(_four_messages())
    reader = _four_reader()
    sink = _FakeSink()
    async with db_pool.connection() as conn, conn.transaction():
        await _seed_inventory(conn)
        await conn.execute("DELETE FROM mailbox_dry_run WHERE run_id = %s", (run_id,))
        rows = await _run_scan(conn, mailbox, reader, sink, Run(since=_SINCE, run_id=run_id))
        stored = await _stored_rows(conn, run_id)
        await conn.execute("DELETE FROM mailbox_dry_run WHERE run_id = %s", (run_id,))
        await _clear_inventory(conn)

    assert [astuple(row) for row in rows] == _FOUR_EXPECTED
    assert stored == _FOUR_EXPECTED
    assert await _csv_lines(sink) == [list(CSV_COLUMNS), *_FOUR_CSV_ROWS]


async def test_scan_reads_only_and_never_writes_filing_tables(db_pool: Pool) -> None:
    """R-9.16: only search, attachments, download and one put_file happen; filing tables keep their rows."""
    run_id = uuid.uuid4()
    mailbox = _mailbox(_four_messages())
    reader = _four_reader()
    sink = _FakeSink()
    async with db_pool.connection() as conn, conn.transaction():
        await _seed_inventory(conn)
        await conn.execute("DELETE FROM mailbox_dry_run WHERE run_id = %s", (run_id,))
        before = await _table_counts(conn, _FILING_TABLES)
        await _run_scan(conn, mailbox, reader, sink, Run(since=_SINCE, run_id=run_id))
        after = await _table_counts(conn, _FILING_TABLES)
        await conn.execute("DELETE FROM mailbox_dry_run WHERE run_id = %s", (run_id,))
        await _clear_inventory(conn)

    assert {call[0] for call in mailbox.calls} == {"search", "attachments", "download"}
    assert len(sink.calls) == 1
    assert after == before


async def test_scan_skips_a_message_before_since(db_pool: Pool) -> None:
    """R-9.16: a message dated before since is skipped and never listed or downloaded."""
    run_id = uuid.uuid4()
    old = _Message("m-old", datetime(2025, 11, 30, 23, 59, tzinfo=UTC), _SENDER)
    new = _Message("m-new", _RECEIVED, _SENDER)
    mailbox = _mailbox(
        [
            (old, (_SentFile("o1", "vieja.pdf", _pdf("vieja")),)),
            (new, (_SentFile("n1", "factura.pdf", _pdf("uno")),)),
        ]
    )
    reader = _FakeReader({})
    sink = _FakeSink()
    async with db_pool.connection() as conn, conn.transaction():
        await conn.execute("DELETE FROM mailbox_dry_run WHERE run_id = %s", (run_id,))
        rows = await _run_scan(conn, mailbox, reader, sink, Run(since=_SINCE, run_id=run_id))
        stored = await _stored_rows(conn, run_id)
        await conn.execute("DELETE FROM mailbox_dry_run WHERE run_id = %s", (run_id,))

    assert [row.message_id for row in rows] == ["m-new"]
    assert [row[0] for row in stored] == ["m-new"]
    assert ("attachments", "m-old") not in mailbox.calls
    assert ("download", "m-old", "o1") not in mailbox.calls


async def test_scan_of_search_top_messages_ends_with_capped_reason(db_pool: Pool) -> None:
    """R-9.16: when the mailbox returns SEARCH_TOP messages the last row has reason capped."""
    run_id = uuid.uuid4()
    messages: list[tuple[_Message, tuple[_SentFile, ...]]] = [
        (_Message(f"m{index}", _RECEIVED, _SENDER), ()) for index in range(SEARCH_TOP)
    ]
    messages[0] = (
        messages[0][0],
        (_SentFile("a1", "suelta.pdf", _pdf("suelta")),),
    )
    mailbox = _mailbox(messages)
    reader = _FakeReader({})
    sink = _FakeSink()
    async with db_pool.connection() as conn, conn.transaction():
        await conn.execute("DELETE FROM mailbox_dry_run WHERE run_id = %s", (run_id,))
        rows = await _run_scan(conn, mailbox, reader, sink, Run(since=_SINCE, run_id=run_id))
        stored = await _stored_rows(conn, run_id)
        await conn.execute("DELETE FROM mailbox_dry_run WHERE run_id = %s", (run_id,))

    assert len(rows) == 2
    assert rows[-1].reason == "capped"
    assert rows[-1].status == "needs-human"
    assert rows[-1].message_id == ""
    assert any(row[7] == "capped" for row in stored)


async def test_second_run_with_new_run_id_keeps_first_run_rows(db_pool: Pool) -> None:
    """R-9.16: a second run with another run_id keeps the first run's rows under its own id."""
    first_id = uuid.uuid4()
    second_id = uuid.uuid4()
    mailbox = _mailbox(_four_messages())
    reader = _four_reader()
    sink = _FakeSink()
    async with db_pool.connection() as conn, conn.transaction():
        await _seed_inventory(conn)
        await conn.execute("DELETE FROM mailbox_dry_run WHERE run_id = ANY(%s)", ([first_id, second_id],))
        await _run_scan(conn, mailbox, reader, sink, Run(since=_SINCE, run_id=first_id))
        await _run_scan(conn, mailbox, reader, sink, Run(since=_SINCE, run_id=second_id))
        cur = await conn.execute(
            """
            SELECT run_id, count(*) FROM mailbox_dry_run
            WHERE run_id = ANY(%s)
            GROUP BY run_id
            """,
            ([first_id, second_id],),
        )
        counts = {row[0]: row[1] for row in await cur.fetchall()}
        first_rows = await _stored_rows(conn, first_id)
        second_rows = await _stored_rows(conn, second_id)
        await conn.execute("DELETE FROM mailbox_dry_run WHERE run_id = ANY(%s)", ([first_id, second_id],))
        await _clear_inventory(conn)

    assert counts == {first_id: 4, second_id: 4}
    assert first_rows == second_rows == _FOUR_EXPECTED
