"""R-9.16: the read-only reconcile inventory command and its helpers."""

from __future__ import annotations

import csv
import io
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path

import httpx
import pytest

from invoicebot.cli import main
from invoicebot.erp_google.drive_walk import WalkedFile, walk
from invoicebot.ops.reconcile_inventory import (
    CSV_COLUMNS,
    CSV_NAME,
    CsvExists,
    CsvFolderRefused,
    InventoryRow,
    collect_inventory,
    count_lines,
    inventory_counts,
    inventory_csv,
    run_inventory,
)
from invoicebot.settings import Settings

ROOT = Path(__file__).resolve().parents[2]

TREE = {
    ("root", "Empresa"): "empresa",
    ("empresa", "Facturas"): "facturas",
    ("facturas", "2023"): "facturas-2023",
    ("facturas", "2024"): "facturas-2024",
    ("facturas", "2025"): "facturas-2025",
    ("empresa", "EECC"): "eecc",
    ("empresa", "Exportaciones"): "exportaciones",
}

FILES: dict[str, tuple[WalkedFile, ...]] = {
    "facturas-2023": (WalkedFile("synthetic-6", "FACTURA_F001-00001.pdf", "", None, None),),
    "facturas-2024": (
        WalkedFile(
            "synthetic-1",
            "Factura_F005-3500.pdf",
            "",
            "2024-01-02T03:04:05.000Z",
            1234,
        ),
        WalkedFile(
            "synthetic-2",
            "20000000001_01_F001-00000001.PDF",
            "Lotes",
            "2024-02-03T04:05:06.000Z",
            2345,
        ),
    ),
    "facturas-2025": (WalkedFile("synthetic-3", "FACTURA_E001-828.pdf", "", None, None),),
    "eecc": (
        WalkedFile(
            "synthetic-4",
            "10000000006-31-EG01-001.pdf",
            "",
            "2024-03-04T05:06:07.000Z",
            3456,
        ),
    ),
    "exportaciones": (WalkedFile("synthetic-5", "scan 001.pdf", "", "2024-04-05T06:07:08.000Z", 4567),),
}

EXPECTED_COUNTS = {
    ("Facturas", "2024"): 2,
    ("Facturas", "2025"): 1,
    ("EECC", None): 1,
    ("Exportaciones", None): 1,
}

EXPECTED_PARSED = {
    "synthetic-1": (None, "F005-3500"),
    "synthetic-2": ("20000000001", "F001-00000001"),
    "synthetic-3": (None, "E001-828"),
    "synthetic-4": ("10000000006", "EG01-001"),
    "synthetic-5": (None, None),
}


@dataclass(frozen=True)
class _Entry:
    id: str


class _Folders:
    """A fake Drive folder tree: only ``child`` and ``put_file`` exist, so any other call fails."""

    def __init__(self, tree: dict[tuple[str, str], str]) -> None:
        self._tree = tree
        self.calls: list[tuple[str, ...]] = []
        self.uploaded_data = b""

    async def child(self, parent_id: str, name: str) -> _Entry | None:
        """Return the entry called ``name`` in ``parent_id``, or None."""
        self.calls.append(("child", parent_id, name))
        found = self._tree.get((parent_id, name))
        return None if found is None else _Entry(found)

    async def put_file(self, folder_id: str, name: str, data: bytes, mime: str) -> str:
        """Record the CSV write and return a synthetic id."""
        self.calls.append(("put_file", folder_id, name, mime))
        self.uploaded_data = data
        return "synthetic-csv-id"


class _Transaction:
    async def __aenter__(self) -> _Transaction:
        return self

    async def __aexit__(self, *args: object) -> bool:
        return False


class _Conn:
    """A fake connection that counts the upserts run in its transactions."""

    def __init__(self) -> None:
        self.executed = 0

    def transaction(self) -> _Transaction:
        return _Transaction()

    async def execute(self, *args: object) -> None:
        self.executed += 1


def _walker(files: dict[str, tuple[WalkedFile, ...]]) -> Callable[[str], AsyncIterator[WalkedFile]]:
    """Return a fake walker yielding the files seeded for a root id."""

    async def walking(root_id: str) -> AsyncIterator[WalkedFile]:
        for found in files.get(root_id, ()):
            yield found

    return walking


class _Tokens:
    async def token(self) -> str:
        return "synthetic-token"


async def test_inventory_collects_parses_and_counts_the_three_trees() -> None:
    """R-9.16: the inventory walks the three trees, parses each name and counts by folder and year."""
    folders = _Folders(TREE)

    rows = await collect_inventory(folders, _walker(FILES))

    assert {row.drive_id: (row.supplier_ruc, row.serie_numero) for row in rows} == EXPECTED_PARSED
    assert {row.drive_id: row.folder_path for row in rows} == {
        "synthetic-1": "Empresa/Facturas/2024",
        "synthetic-2": "Empresa/Facturas/2024/Lotes",
        "synthetic-3": "Empresa/Facturas/2025",
        "synthetic-4": "Empresa/EECC",
        "synthetic-5": "Empresa/Exportaciones",
    }
    assert inventory_counts(rows) == EXPECTED_COUNTS
    assert count_lines(EXPECTED_COUNTS) == [
        "EECC: 1",
        "Exportaciones: 1",
        "Facturas/2024: 2",
        "Facturas/2025: 1",
    ]
    assert folders.calls == [
        ("child", "root", "Empresa"),
        ("child", "empresa", "Facturas"),
        ("child", "facturas", "2024"),
        ("child", "facturas", "2025"),
        ("child", "facturas", "2026"),
        ("child", "empresa", "EECC"),
        ("child", "empresa", "Exportaciones"),
    ]


async def test_inventory_csv_has_a_header_and_one_line_per_file() -> None:
    """R-9.16: the CSV holds one line per walked file, with empty fields when a value is missing."""
    rows = await collect_inventory(_Folders(TREE), _walker(FILES))

    data = inventory_csv(rows)
    parsed = list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))

    assert parsed[0] == list(CSV_COLUMNS)
    assert len(data.splitlines()) == len(rows) + 1
    by_id = {line[0]: line for line in parsed[1:]}
    assert by_id["synthetic-2"] == [
        "synthetic-2",
        "Empresa/Facturas/2024/Lotes",
        "20000000001_01_F001-00000001.PDF",
        "2024-02-03T04:05:06.000Z",
        "2345",
        "20000000001",
        "F001-00000001",
    ]
    assert by_id["synthetic-3"] == [
        "synthetic-3",
        "Empresa/Facturas/2025",
        "FACTURA_E001-828.pdf",
        "",
        "",
        "",
        "E001-828",
    ]
    assert by_id["synthetic-5"][5:] == ["", ""]


async def test_inventory_walks_with_get_requests_only() -> None:
    """R-G10: walking the three trees sends only GET requests and creates no folder."""
    methods: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        parent = request.url.params["q"].split("'")[1]
        if parent == "facturas-2025":
            return httpx.Response(200, json={"files": []})
        if parent == "facturas-2024":
            return httpx.Response(
                200,
                json={
                    "files": [
                        {
                            "id": "synthetic-1",
                            "name": "Factura_F005-3500.pdf",
                            "mimeType": "application/pdf",
                            "modifiedTime": "2024-01-02T03:04:05.000Z",
                            "size": "1234",
                        }
                    ]
                },
            )
        if parent == "eecc":
            return httpx.Response(
                200,
                json={
                    "files": [
                        {
                            "id": "synthetic-4",
                            "name": "10000000006-31-EG01-001.pdf",
                            "mimeType": "application/pdf",
                            "size": "3456",
                        }
                    ]
                },
            )
        assert parent == "exportaciones"
        return httpx.Response(
            200,
            json={
                "files": [
                    {
                        "id": "synthetic-5",
                        "name": "scan 001.pdf",
                        "mimeType": "application/pdf",
                    }
                ]
            },
        )

    folders = _Folders(TREE)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        walker = partial(walk, http, _Tokens(), "synthetic-google")
        rows = await collect_inventory(folders, walker)

    assert len(rows) == 3
    assert set(methods) == {"GET"}
    assert len(methods) == 4
    assert all(call[0] == "child" for call in folders.calls)


def test_reconcile_inventory_without_an_expenses_section_exits_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-9.16: with no ``modules.expenses`` nothing is read."""
    config = tmp_path / "config.yaml"
    config.write_text((ROOT / "config" / "example.yaml").read_text())
    (tmp_path / "erp.yaml").write_text("enabled: [admin]\n")

    with pytest.raises(SystemExit) as exited:
        main(["reconcile-inventory"], settings=Settings(config_path=config))

    assert exited.value.code == 2
    assert "erp.yaml cannot be read for the inventory (ValueError)" in capsys.readouterr().err


def test_inventory_csv_escapes_formula_names() -> None:
    """R-9.16: a name starting with '=' or '@' gets a leading apostrophe in the CSV."""
    rows = [
        InventoryRow("synthetic-eq", "Empresa/Facturas/2024", "=SUM(A1)", None, None, None, None),
        InventoryRow("synthetic-at", "Empresa/Facturas/2024", "@cmd", None, None, None, None),
    ]

    parsed = list(csv.reader(io.StringIO(inventory_csv(rows).decode("utf-8-sig"))))

    assert [line[2] for line in parsed[1:]] == ["'=SUM(A1)", "'@cmd"]


@pytest.mark.parametrize("csv_folder", ["empresa", "facturas", "facturas-2024", "eecc", "exportaciones"])
async def test_inventory_csv_refuses_a_folder_inside_the_old_tree(csv_folder: str) -> None:
    """R-9.16: a csv_folder that is Empresa, a top folder or a Facturas year is refused unwritten."""
    folders = _Folders(TREE)
    conn = _Conn()

    with pytest.raises(CsvFolderRefused, match="outside Empresa"):
        await run_inventory(conn, folders, _walker(FILES), csv_folder=csv_folder)

    assert conn.executed == 0
    assert not any(call[0] == "put_file" for call in folders.calls)


async def test_inventory_csv_refuses_a_folder_the_walk_entered() -> None:
    """R-9.16: a csv_folder that is only a walked deep subfolder is refused unwritten."""
    folders = _Folders(TREE)
    conn = _Conn()

    with pytest.raises(CsvFolderRefused, match="outside Empresa"):
        await run_inventory(
            conn,
            folders,
            _walker(FILES),
            csv_folder="facturas-2024-lotes",
            walked_folder_ids=frozenset({"facturas-2024-lotes"}),
        )

    assert conn.executed == 0
    assert not any(call[0] == "put_file" for call in folders.calls)


async def test_inventory_dedupes_a_file_listed_twice() -> None:
    """R-9.16: a file listed twice by the walker yields one DB row, one CSV line and one count."""
    repeated = WalkedFile("synthetic-1", "Factura_F005-3500.pdf", "", None, None)
    files = {
        **FILES,
        "facturas-2024": (repeated, repeated),
        "facturas-2025": (),
        "eecc": (),
        "exportaciones": (),
    }
    folders = _Folders(TREE)
    conn = _Conn()

    counts = await run_inventory(conn, folders, _walker(files), csv_folder="csv-folder")

    assert counts == {("Facturas", "2024"): 1}
    assert conn.executed == 1
    parsed = list(csv.reader(io.StringIO(folders.uploaded_data.decode("utf-8-sig"))))
    assert [line[0] for line in parsed[1:]] == ["synthetic-1"]


def test_inventory_csv_escapes_formula_drive_ids() -> None:
    """R-9.16: a drive_id starting with '-' gets a leading apostrophe in the CSV."""
    row = InventoryRow("-synthetic-id", "Empresa/Facturas/2024", "scan.pdf", None, None, None, None)

    parsed = list(csv.reader(io.StringIO(inventory_csv([row]).decode("utf-8-sig"))))

    assert parsed[1][0] == "'-synthetic-id"


async def test_inventory_refuses_an_existing_csv_before_writing() -> None:
    """R-9.16: when reconcile_inventory.csv is already in csv_folder, nothing is written."""
    folders = _Folders({**TREE, ("csv-folder", CSV_NAME): "existing-csv"})
    conn = _Conn()

    with pytest.raises(CsvExists, match="remove it first"):
        await run_inventory(conn, folders, _walker(FILES), csv_folder="csv-folder")

    assert conn.executed == 0
    assert not any(call[0] == "put_file" for call in folders.calls)
