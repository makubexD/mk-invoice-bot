"""R-9.16: the reconcile comparison command against Postgres: findings, reruns and the CSV."""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.kernel.storage import Cell
from invoicebot.modules.expenses.reconcile_compare import (
    ReportTarget,
    SheetSpec,
    Sources,
    db_lines,
    doc_rows,
    inventory_files,
    run_compare,
)
from invoicebot.text import escape_formula

type Conn = AsyncConnection[Any]
type Pool = AsyncConnectionPool[Conn]

pytestmark = pytest.mark.asyncio(loop_scope="session")

CSV_FOLDER = "csv-folder-id"
TARGET = ReportTarget(CSV_FOLDER, escape_formula)
BOOK = "book-in-use"
OTHER_BOOK = "old-trial-book"


def _sources(specs: list[SheetSpec]) -> Sources:
    return Sources(specs, BOOK)


class _ReadOnlySheets:
    """A ``SheetValues`` fake: only ``read`` exists; touching any other member raises."""

    def __init__(self, rows: dict[tuple[str, str], list[list[Cell]]]) -> None:
        self._rows = rows
        self.calls: list[tuple[str, str, int, int | None, str, str]] = []

    async def read(
        self,
        spreadsheet_id: str,
        tab: str,
        first_row: int,
        last_row: int | None,
        first_col: str,
        last_col: str,
    ) -> list[list[Cell]]:
        """Record the read call and return the seeded rows of that tab."""
        self.calls.append((spreadsheet_id, tab, first_row, last_row, first_col, last_col))
        return [list(row) for row in self._rows.get((spreadsheet_id, tab), [])]

    def __getattr__(self, name: str) -> Any:
        """Refuse any method other than ``read``."""
        raise AssertionError(f"SheetValues.{name} must not be called")


@dataclass(frozen=True)
class _Entry:
    id: str


class _Folders:
    """A Drive folder fake with only ``child`` and ``put_file``."""

    def __init__(self, existing: dict[tuple[str, str], str] | None = None) -> None:
        self._existing = dict(existing or {})
        self.calls: list[tuple[str, ...]] = []
        self.files: dict[tuple[str, str], bytes] = {}

    async def child(self, parent_id: str, name: str) -> _Entry | None:
        """Return the seeded or previously put entry called ``name``, or None."""
        self.calls.append(("child", parent_id, name))
        if (parent_id, name) in self._existing:
            return _Entry(self._existing[(parent_id, name)])
        if (parent_id, name) in self.files:
            return _Entry(f"{parent_id}/{name}")
        return None

    async def put_file(self, folder_id: str, name: str, data: bytes, mime: str) -> str:
        """Record the uploaded file and return a synthetic id."""
        self.calls.append(("put_file", folder_id, name, mime))
        self.files[(folder_id, name)] = data
        return f"{folder_id}/{name}"


class _FailingFolders(_Folders):
    """A Drive folder fake whose CSV upload always fails."""

    async def put_file(self, folder_id: str, name: str, data: bytes, mime: str) -> str:
        """Raise instead of storing the CSV."""
        self.calls.append(("put_file", folder_id, name, mime))
        raise RuntimeError("upload failed")


@dataclass(frozen=True)
class _Row:
    """One ``expenses_book_rows`` row to seed."""

    day: date
    concept: str
    in_pen: Decimal | None = None
    out_pen: Decimal | None = None
    in_usd: Decimal | None = None
    out_usd: Decimal | None = None
    state: str = "present"
    parsed_doc: str | None = None
    spreadsheet_id: str | None = None
    origin: str = "owner"


async def _clear(conn: Conn, prefix: str, month: str) -> None:
    await conn.execute("DELETE FROM reconcile_compare WHERE month = %s", (month,))
    await conn.execute("DELETE FROM reconcile_inventory WHERE drive_id LIKE %s", (f"{prefix}%",))
    await conn.execute("DELETE FROM expenses_book_rows WHERE idem_key LIKE %s", (f"{prefix}%",))


async def _book_row(conn: Conn, key: str, row: _Row) -> int:
    cur = await conn.execute(
        "INSERT INTO expenses_book_rows "
        "(origin, idem_key, sheet_code, row_date, date_text, concept, in_pen, out_pen, in_usd, out_usd, "
        "state, parsed_doc, spreadsheet_id) "
        "VALUES (%s, %s, 'BCP', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (
            row.origin,
            key,
            row.day,
            row.day.strftime("%d/%m/%Y"),
            row.concept,
            row.in_pen,
            row.out_pen,
            row.in_usd,
            row.out_usd,
            row.state,
            row.parsed_doc,
            row.spreadsheet_id,
        ),
    )
    found = await cur.fetchone()
    assert found is not None
    return int(found[0])


async def _inventory_row(
    conn: Conn,
    drive_id: str,
    *,
    modified_at: str | None,
    serie_numero: str | None,
    path: str = "Empresa/Facturas/2025/07/Compras - Pagos/01_Foo",
) -> None:
    await conn.execute(
        "INSERT INTO reconcile_inventory (drive_id, folder_path, name, modified_at, serie_numero) "
        "VALUES (%s, %s, %s, %s::timestamptz, %s)",
        (drive_id, path, f"{drive_id}.pdf", modified_at, serie_numero),
    )


async def test_run_compare_stores_findings_and_puts_the_csv(db_pool: Pool) -> None:
    """R-9.16: every finding lands in reconcile_compare and the CSV reports them in kind order."""
    prefix = "rc-test-1-"
    month = "2025-07"
    async with db_pool.connection() as conn:
        async with conn.transaction():
            await _clear(conn, prefix, month)
            await _book_row(
                conn,
                f"{prefix}match",
                _Row(date(2025, 7, 10), "Compra papel", in_pen=Decimal("100.00")),
            )
            await _book_row(
                conn,
                f"{prefix}amount",
                _Row(date(2025, 7, 11), "Flete", out_pen=Decimal("40.00")),
            )
            await _book_row(
                conn,
                f"{prefix}only-db",
                _Row(date(2025, 7, 14), "Luz", out_pen=Decimal("80.00")),
            )
            await _book_row(
                conn,
                f"{prefix}gone",
                _Row(
                    date(2025, 7, 15),
                    "Compra papel",
                    in_pen=Decimal("100.00"),
                    state="gone",
                ),
            )
            await _book_row(
                conn,
                f"{prefix}august",
                _Row(date(2025, 8, 1), "Compra papel", in_pen=Decimal("100.00")),
            )
            orphan_row_id = await _book_row(
                conn,
                f"{prefix}orphan-row",
                _Row(
                    date(2025, 7, 16),
                    "(01_Foo) -- F001-998",
                    in_pen=Decimal("50.00"),
                    parsed_doc="F001-998",
                ),
            )
            await _book_row(
                conn,
                f"{prefix}matched-doc",
                _Row(
                    date(2025, 7, 17),
                    "(01_Foo) -- F001-777",
                    in_pen=Decimal("5.00"),
                    parsed_doc="F001-777",
                ),
            )
            for name, stamp, number, path in [
                ("file-orphan", "2025-07-05T12:00:00Z", "F001-200", None),
                ("file-match", "2025-07-06T12:00:00Z", "F001-777", None),
                ("file-august", "2025-08-06T12:00:00Z", "F001-300", "Empresa/Facturas/2025/08/Compras"),
                ("file-null", "2025-07-07T12:00:00Z", None, None),
            ]:
                extra = {} if path is None else {"path": path}
                await _inventory_row(conn, f"{prefix}{name}", modified_at=stamp, serie_numero=number, **extra)

        gastos: list[list[Cell]] = [
            ["BCP", "10/07/2025", "Compra papel", Decimal("100.00"), None, None, None],
            ["BCP", "11/07/2025", "Flete", None, Decimal("50.00"), None, None],
            ["BCP", "fecha mala", "Ignorada", Decimal("10.00"), None, None, None],
            ["BCP", "12/07/2025", "Servicio", None, None, Decimal("20.00"), None],
            ["BCP", "16/07/2025", "(01_Foo) -- F001-998", Decimal("50.00"), None, None, None],
            ["BCP", "17/07/2025", "(01_Foo) -- F001-777", Decimal("5.00"), None, None, None],
        ]
        movimientos: list[list[Cell]] = [
            ["BCP", "13/07/2025", "Cobro", Decimal("30.00"), None, None, None],
        ]
        sheets = _ReadOnlySheets({("sheet-1", "Gastos"): gastos, ("sheet-1", "Movimientos RK"): movimientos})
        folders = _Folders()
        specs = [SheetSpec("sheet-1", "Gastos", 7), SheetSpec("sheet-1", "Movimientos RK", 7)]

        counts = await run_compare(conn, sheets, _sources(specs), month, folders, TARGET)

        cur = await conn.execute(
            "SELECT kind, detail FROM reconcile_compare WHERE month = %s ORDER BY id", (month,)
        )
        stored = await cur.fetchall()

        assert counts == {
            "only_sheet": 2,
            "only_db": 1,
            "amount": 1,
            "orphan_file": 1,
            "orphan_row": 1,
        }
        assert sheets.calls == [
            ("sheet-1", "Gastos", 7, None, "A", "G"),
            ("sheet-1", "Movimientos RK", 7, None, "A", "G"),
        ]
        assert [kind for kind, _ in stored] == [
            "only_sheet",
            "only_sheet",
            "only_db",
            "amount",
            "orphan_file",
            "orphan_row",
        ]
        assert stored[0][1]["tab"] == "Gastos"
        assert stored[0][1]["sheet_row"] == 10
        assert stored[0][1]["amount"] == "20.00"
        assert stored[0][1]["currency"] == "USD"
        assert stored[1][1]["tab"] == "Movimientos RK"
        assert stored[1][1]["sheet_row"] == 7
        assert stored[2][1]["concept"] == "Luz"
        assert stored[2][1]["amount"] == "-80.00"
        assert stored[3][1]["sheet"]["sheet_row"] == 8
        assert stored[3][1]["sheet"]["amount"] == "-50.00"
        assert stored[3][1]["db"]["amount"] == "-40.00"
        assert stored[4][1] == {
            "drive_id": f"{prefix}file-orphan",
            "serie_numero": "F001-200",
            "year": 2025,
            "month": 7,
        }
        assert stored[5][1] == {"id": orphan_row_id, "parsed_doc": "F001-998"}

        (name,) = [name for folder, name in folders.files if folder == CSV_FOLDER]
        assert name.startswith(f"reconcile_compare_{month}_")
        data = folders.files[(CSV_FOLDER, name)]
        lines = list(csv.reader(io.StringIO(data.decode("utf-8"))))
        assert len(lines) == 7
        assert [line[0] for line in lines[1:]] == [
            "only_sheet",
            "only_sheet",
            "only_db",
            "amount",
            "orphan_file",
            "orphan_row",
        ]
        assert [call[0] for call in folders.calls] == ["put_file"]
        assert folders.calls[-1][3] == "text/csv"

        async with conn.transaction():
            await _clear(conn, prefix, month)


async def test_run_compare_twice_replaces_only_that_months_rows(db_pool: Pool) -> None:
    """R-9.16: a second run of the same month replaces its rows; another month's rows stay."""
    prefix = "rc-test-2-"
    month = "2025-10"
    other_month = "2020-01"
    async with db_pool.connection() as conn:
        async with conn.transaction():
            await _clear(conn, prefix, month)
            await conn.execute("DELETE FROM reconcile_compare WHERE month = %s", (other_month,))
            await conn.execute(
                "INSERT INTO reconcile_compare (month, kind, detail) VALUES (%s, 'only_sheet', '{}'::jsonb)",
                (other_month,),
            )
            await _book_row(conn, f"{prefix}row", _Row(date(2025, 10, 3), "Compra", in_pen=Decimal("7.00")))

        sheets = _ReadOnlySheets(
            {("sheet-1", "Gastos"): [["BCP", "04/10/2025", "Extra", Decimal("9.00"), None, None, None]]}
        )
        specs = [SheetSpec("sheet-1", "Gastos", 7)]
        first = await run_compare(conn, sheets, _sources(specs), month, _Folders(), TARGET)
        second = await run_compare(
            conn, sheets, _sources(specs), month, _Folders(), ReportTarget("csv-folder-2", escape_formula)
        )

        cur = await conn.execute(
            "SELECT month, kind FROM reconcile_compare WHERE month = ANY(%s) ORDER BY month, id",
            ([month, other_month],),
        )
        stored = await cur.fetchall()

        assert (
            first
            == second
            == {
                "only_sheet": 1,
                "only_db": 1,
                "amount": 0,
                "orphan_file": 0,
                "orphan_row": 0,
            }
        )
        assert stored == [(other_month, "only_sheet"), (month, "only_sheet"), (month, "only_db")]

        async with conn.transaction():
            await _clear(conn, prefix, month)
            await conn.execute("DELETE FROM reconcile_compare WHERE month = %s", (other_month,))


async def test_run_compare_twice_needs_no_hand_removal(db_pool: Pool) -> None:
    """R-9.16: a second run into the same folder succeeds and stores the second run's findings."""
    prefix = "rc-test-3-"
    month = "2025-12"
    async with db_pool.connection() as conn:
        async with conn.transaction():
            await _clear(conn, prefix, month)
            await _book_row(conn, f"{prefix}row", _Row(date(2025, 12, 1), "Compra", in_pen=Decimal("7.00")))
        folders = _Folders()
        specs = _sources([SheetSpec("sheet-1", "Gastos", 7)])
        first_sheet = _ReadOnlySheets({("sheet-1", "Gastos"): []})
        await run_compare(conn, first_sheet, specs, month, folders, TARGET)
        second_sheet = _ReadOnlySheets(
            {("sheet-1", "Gastos"): [["BCP", "02/12/2025", "Nueva", Decimal("1.00"), None, None, None]]}
        )
        counts = await run_compare(conn, second_sheet, specs, month, folders, TARGET)

        cur = await conn.execute("SELECT kind FROM reconcile_compare WHERE month = %s ORDER BY id", (month,))
        assert counts["only_sheet"] == 1
        assert await cur.fetchall() == [("only_sheet",), ("only_db",)]

        async with conn.transaction():
            await _clear(conn, prefix, month)


async def test_readers_filter_the_month_and_documentless_rows(db_pool: Pool) -> None:
    """R-9.16: db lines skip gone and other-month rows; files and doc rows filter too."""
    prefix = "rc-test-4-"
    month = "2025-09"
    async with db_pool.connection() as conn:
        async with conn.transaction():
            await _clear(conn, prefix, month)
            present = await _book_row(
                conn, f"{prefix}present", _Row(date(2025, 9, 2), "A", in_pen=Decimal("10.00"))
            )
            pending = await _book_row(
                conn,
                f"{prefix}pending",
                _Row(date(2025, 9, 3), "B", in_usd=Decimal("5.00"), state="pending"),
            )
            await _book_row(
                conn,
                f"{prefix}gone",
                _Row(date(2025, 9, 4), "C", in_pen=Decimal("1.00"), state="gone"),
            )
            await _book_row(
                conn,
                f"{prefix}october",
                _Row(date(2025, 10, 1), "D", in_pen=Decimal("2.00")),
            )
            doc = await _book_row(
                conn,
                f"{prefix}doc",
                _Row(date(2025, 9, 5), "(01_Foo) -- F009-1", in_pen=Decimal("3.00")),
            )
            await _book_row(
                conn,
                f"{prefix}doc-gone",
                _Row(
                    date(2025, 9, 6),
                    "G",
                    in_pen=Decimal("4.00"),
                    state="gone",
                    parsed_doc="F009-3",
                ),
            )
            pending_doc = await _book_row(
                conn,
                f"{prefix}pending-doc",
                _Row(
                    date(2025, 9, 7),
                    "(01_Foo) -- FACTURA PENDIENTE",
                    in_pen=Decimal("5.00"),
                    parsed_doc="FACTURAPENDIENTE",
                ),
            )
            no_invoice_doc = await _book_row(
                conn,
                f"{prefix}no-invoice-doc",
                _Row(
                    date(2025, 9, 8),
                    "(01_Foo) -- SIN FACTURA",
                    in_pen=Decimal("6.00"),
                    parsed_doc="SINFACTURA",
                ),
            )
            await _book_row(
                conn,
                f"{prefix}doc-october",
                _Row(date(2025, 10, 2), "(01_Foo) -- F009-2", in_pen=Decimal("4.00")),
            )
            await _inventory_row(
                conn,
                f"{prefix}file",
                modified_at="2025-10-15T10:00:00Z",
                serie_numero="F001-1",
                path="Empresa/Facturas/2025/09/Compras - Pagos/01_Foo",
            )
            await _inventory_row(
                conn,
                f"{prefix}file-oct",
                modified_at="2025-09-01T00:00:00Z",
                serie_numero="F001-2",
                path="Empresa/Facturas/2025/10/Compras - Pagos/01_Foo",
            )
            await _inventory_row(
                conn,
                f"{prefix}file-guide",
                modified_at="2025-09-02T00:00:00Z",
                serie_numero="09-EG07-44",
                path="Empresa/Facturas/2025/09/Compras - Pagos/01_Foo/Guias",
            )
            await _inventory_row(
                conn,
                f"{prefix}file-export",
                modified_at="2025-09-02T00:00:00Z",
                serie_numero="F001-3",
                path="Empresa/Exportaciones/2025/09_Cliente",
            )
            await _inventory_row(
                conn,
                f"{prefix}file-quote",
                modified_at="2025-09-02T00:00:00Z",
                serie_numero="F001-4",
                path="Empresa/Facturas/2025/09/Compras - Pagos/01_Foo/Cotizaciones",
            )
            await _book_row(
                conn,
                f"{prefix}other-book",
                _Row(
                    date(2025, 9, 9), "(01_Foo) -- F009-9", in_pen=Decimal("8.00"), spreadsheet_id=OTHER_BOOK
                ),
            )
            await _inventory_row(
                conn, f"{prefix}file-null", modified_at="2025-09-16T10:00:00Z", serie_numero=None
            )

        lines = await db_lines(conn, month, BOOK)
        docs = await doc_rows(conn, BOOK, month)
        files = await inventory_files(conn, month)

        assert [line.id for line in lines] == [present, pending, doc, pending_doc, no_invoice_doc]
        assert [(line.amount, line.currency) for line in lines] == [
            (Decimal("10.00"), "PEN"),
            (Decimal("5.00"), "USD"),
            (Decimal("3.00"), "PEN"),
            (Decimal("5.00"), "PEN"),
            (Decimal("6.00"), "PEN"),
        ]
        assert [(row.id, row.parsed_doc) for row in docs] == [(doc, "F009-1")]
        assert [(file.drive_id, file.serie_numero, file.year, file.month) for file in files] == [
            (f"{prefix}file", "F001-1", 2025, 9)
        ]

        async with conn.transaction():
            await _clear(conn, prefix, month)


async def test_run_compare_failed_put_file_rolls_back_the_findings(db_pool: Pool) -> None:
    """R-9.16: a failed put_file rolls back the findings after the connection context rolls back."""
    prefix = "rc-test-6-"
    month = "2025-06"
    async with db_pool.connection() as conn, conn.transaction():
        await _clear(conn, prefix, month)
        await _book_row(conn, f"{prefix}row", _Row(date(2025, 6, 3), "Compra", in_pen=Decimal("7.00")))
    sheets = _ReadOnlySheets(
        {("sheet-1", "Gastos"): [["BCP", "04/06/2025", "Extra", Decimal("9.00"), None, None, None]]}
    )
    folders = _FailingFolders()

    with pytest.raises(RuntimeError, match="upload failed"):
        async with db_pool.connection() as conn:
            await run_compare(
                conn, sheets, _sources([SheetSpec("sheet-1", "Gastos", 7)]), month, folders, TARGET
            )

    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM reconcile_compare WHERE month = %s", (month,))
        assert await cur.fetchone() == (0,)
        async with conn.transaction():
            await _clear(conn, prefix, month)


async def test_run_compare_ignores_sheet_lines_outside_the_month(db_pool: Pool) -> None:
    """R-9.16: sheet lines dated outside the month are not reported as only_sheet."""
    prefix = "rc-test-5-"
    month = "2025-11"
    async with db_pool.connection() as conn:
        async with conn.transaction():
            await _clear(conn, prefix, month)

        sheets = _ReadOnlySheets(
            {
                ("sheet-1", "Gastos"): [
                    ["BCP", "01/10/2025", "Mes anterior", Decimal("1.00"), None, None, None],
                    ["BCP", "15/11/2025", "Del mes", Decimal("2.00"), None, None, None],
                    ["BCP", "01/12/2025", "Mes siguiente", Decimal("3.00"), None, None, None],
                ]
            }
        )
        counts = await run_compare(
            conn,
            sheets,
            _sources([SheetSpec("sheet-1", "Gastos", 7)]),
            month,
            _Folders(),
            TARGET,
        )

        cur = await conn.execute(
            "SELECT kind, detail FROM reconcile_compare WHERE month = %s ORDER BY id", (month,)
        )
        stored = await cur.fetchall()

        assert counts == {
            "only_sheet": 1,
            "only_db": 0,
            "amount": 0,
            "orphan_file": 0,
            "orphan_row": 0,
        }
        assert [(kind, detail["concept"]) for kind, detail in stored] == [("only_sheet", "Del mes")]

        async with conn.transaction():
            await _clear(conn, prefix, month)


@pytest.mark.parametrize("month", ["2025-7", "2025-13", "2025-00", "julio", "2025-07-01"])
async def test_month_must_be_yyyy_mm(db_pool: Pool, month: str) -> None:
    """R-9.16: a month not in YYYY-MM shape raises ValueError before any read or write."""
    async with db_pool.connection() as conn:
        with pytest.raises(ValueError, match="YYYY-MM"):
            await db_lines(conn, month, BOOK)
        with pytest.raises(ValueError, match="YYYY-MM"):
            await doc_rows(conn, BOOK, month)
        with pytest.raises(ValueError, match="YYYY-MM"):
            await inventory_files(conn, month)
        with pytest.raises(ValueError, match="YYYY-MM"):
            await run_compare(conn, _ReadOnlySheets({}), _sources([]), month, _Folders(), TARGET)


async def test_documents_come_from_the_concept_and_match_across_months(db_pool: Pool) -> None:
    """R-9.16: rows with parsed_doc NULL match by concept, two documents both, and months do not matter."""
    prefix = "rc-test-7-"
    sept, octo = "2025-09", "2025-10"
    folder = "Compras - Pagos/01_Foo"
    async with db_pool.connection() as conn:
        async with conn.transaction():
            await _clear(conn, prefix, sept)
            await _clear(conn, prefix, octo)
            rows = [
                ("backfill", date(2025, 10, 3), "(01_Foo) -- F001-1"),
                ("owner", date(2025, 10, 4), "(01_Foo) -- F001-2, F001-3"),
                ("owner", date(2025, 10, 5), "(01_Foo) -- F001-4"),
                ("owner", date(2025, 10, 6), "(01_Foo) -- F001-5 [+3 DE PROPINA]"),
                ("owner", date(2025, 9, 7), "(01_Foo) -- F001-6"),
            ]
            for index, (origin, day, concept) in enumerate(rows):
                await _book_row(
                    conn,
                    f"{prefix}row-{index}",
                    _Row(day, concept, out_pen=Decimal("1.00"), origin=origin),
                )
            files = [
                ("a", "F001-1", "09"),
                ("b", "F001-2", "10"),
                ("c", "F001-3", "10"),
                ("d", "F001-4", "12"),
                ("e", "F001-5", "10"),
                ("f", "F001-6", "10"),
                ("orphan", "F001-99", "10"),
            ]
            for name, number, mm in files:
                await _inventory_row(
                    conn,
                    f"{prefix}file-{name}",
                    modified_at="2025-10-20T00:00:00Z",
                    serie_numero=number,
                    path=f"Empresa/Facturas/2025/{mm}/{folder}",
                )
        sheets = _ReadOnlySheets({})
        specs = _sources([])

        await run_compare(conn, sheets, specs, octo, _Folders(), TARGET)
        await run_compare(conn, sheets, specs, sept, _Folders(), TARGET)
        cur = await conn.execute(
            "SELECT month, kind, detail->>'serie_numero', detail->>'parsed_doc' FROM reconcile_compare "
            "WHERE month = ANY(%s) AND kind LIKE 'orphan%%' ORDER BY month, id",
            ([sept, octo],),
        )
        found = await cur.fetchall()

        # F001-1 sits under 09 and is cited in October: it is September's file and has its row (an
        # October row of another month's file is no orphan); only a true orphan shows.
        assert found == [(octo, "orphan_file", "F001-99", None)]

        async with conn.transaction():
            await _clear(conn, prefix, sept)
            await _clear(conn, prefix, octo)


async def test_a_receipt_number_is_no_document_of_the_drive_inventory(db_pool: Pool) -> None:
    """R-G78, R-9.16: no file name gives a receipt number from abroad, so its row is no "row without file"."""
    prefix = "rc-test-abroad-"
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        ids = [
            await _book_row(
                conn,
                f"{prefix}{doc}",
                _Row(date(2025, 8, 5), f"(01_Foo) -- {doc}", out_usd=Decimal("21.20")),
            )
            for doc in ("ABCDEFGH-0001", "ab12cd34ab12cd34ab12cd34ab12cd34", "F001-7")
        ]
        rows = await doc_rows(conn, BOOK, "2025-08")

    assert [(row.id, row.parsed_doc) for row in rows] == [(ids[2], "F001-7")]


async def test_a_receipts_file_counts_only_when_its_whole_number_is_read(db_pool: Pool) -> None:
    """R-G78, R-9.16: part of a receipt's number is no document, so its file is no "file without row"."""
    path = "Empresa/Facturas/2025/08/Compras - Pagos/01_Foo"
    files = (
        ("Recibo_INV-ABCD-0001", "ABCD-0001"),
        ("Recibo_ABCD-0002", "ABCD-0002"),
        ("Factura_F001-7", "F001-7"),
    )
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        await conn.execute("DELETE FROM reconcile_inventory")
        for drive_id, doc in files:
            await _inventory_row(conn, drive_id, modified_at=None, serie_numero=doc, path=path)
        found = await inventory_files(conn, "2025-08")

    assert [file.drive_id for file in found] == ["Factura_F001-7", "Recibo_ABCD-0002"]
