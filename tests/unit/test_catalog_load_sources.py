"""The walk over the configured Drive sources of the catalog's first load (R-C23, E-D073)."""

from __future__ import annotations

import io
import zipfile

import httpx
import pytest

from invoicebot.catalog_load.drive import FOLDER_MIME, DriveReader
from invoicebot.catalog_load.sources import (
    FOLDER_NOT_FOUND,
    GOOGLE_SHEET_MIME,
    SKIPPED_FOLDER,
    UNREAD_FORMAT,
    _csv_table,
    drive_files,
)
from invoicebot.catalog_load.xlsx import MAX_COLUMNS, TooBig
from invoicebot.kernel.storage import PURCHASES_FOLDER
from invoicebot.modules.catalog.load import LoadFile
from invoicebot.modules.catalog.settings import LoadSource

ROOT = "root-folder-id"
NAMESPACES = (
    'xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2" '
    'xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2" '
    'xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2"'
)
INVOICE = (
    f'<?xml version="1.0" encoding="UTF-8"?>\n<Invoice {NAMESPACES}>'
    "<cbc:IssueDate>2026-01-05</cbc:IssueDate><cbc:DocumentCurrencyCode>PEN</cbc:DocumentCurrencyCode>"
    "<cac:AccountingSupplierParty><cac:Party>"
    '<cac:PartyIdentification><cbc:ID schemeID="6">20000000001</cbc:ID></cac:PartyIdentification>'
    "<cac:PartyLegalEntity>"
    "<cbc:RegistrationName>Proveedor Demo SAC</cbc:RegistrationName>"
    "</cac:PartyLegalEntity>"
    "</cac:Party></cac:AccountingSupplierParty>"
    '<cac:InvoiceLine><cbc:InvoicedQuantity unitCode="NIU">3</cbc:InvoicedQuantity>'
    "<cac:Item><cbc:Description>Aceite Demo</cbc:Description></cac:Item>"
    '<cac:Price><cbc:PriceAmount currencyID="PEN">10.50</cbc:PriceAmount></cac:Price></cac:InvoiceLine>'
    "</Invoice>"
).encode()
MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
XML_SOURCE = LoadSource(name="facturas", path="Facturas/XML", kind="invoice_xml")
SHEET_SOURCE = LoadSource(
    name="precios",
    path="Precios",
    kind="sheet",
    columns={"description": "Producto", "amount": "Precio"},
    currency="PEN",
)


class _Tokens:
    async def token(self) -> str:
        return "tok-demo"


def _folder(drive_id: str, name: str) -> dict[str, str]:
    return {"id": drive_id, "name": name, "mimeType": FOLDER_MIME}


def _file(drive_id: str, name: str, mime: str = "application/octet-stream") -> dict[str, str]:
    return {"id": drive_id, "name": name, "mimeType": mime, "size": "10"}


def _xlsx(*rows: tuple[str, str]) -> bytes:
    cells = "".join(
        f'<row r="{n}"><c r="A{n}" t="inlineStr"><is><t>{a}</t></is></c>'
        f'<c r="B{n}" t="inlineStr"><is><t>{b}</t></is></c></row>'
        for n, (a, b) in enumerate(rows, start=1)
    )
    parts = {
        "xl/workbook.xml": (
            f'<workbook xmlns="{MAIN}" xmlns:r="{REL}"><sheets>'
            '<sheet name="Hoja" sheetId="1" r:id="rId1"/></sheets></workbook>'
        ),
        "xl/_rels/workbook.xml.rels": (
            f'<Relationships xmlns="{PKG_REL}">'
            '<Relationship Id="rId1" Type="x" Target="worksheets/sheet1.xml"/></Relationships>'
        ),
        "xl/worksheets/sheet1.xml": f'<worksheet xmlns="{MAIN}"><sheetData>{cells}</sheetData></worksheet>',
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as package:
        for name, content in parts.items():
            package.writestr(name, content)
    return buffer.getvalue()


def _zip(**members: bytes) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return buffer.getvalue()


class _Drive:
    """A scripted Drive: children by folder id, content by file id; an id without content answers 404."""

    def __init__(
        self, tree: dict[str, list[dict[str, str]]], contents: dict[str, bytes] | None = None
    ) -> None:
        self.tree = tree
        self.contents = contents or {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        if "q" in request.url.params:
            parent = request.url.params["q"].split("'")[1]
            if parent not in self.tree:
                return httpx.Response(403)
            return httpx.Response(200, json={"files": self.tree[parent]})
        file_id = request.url.path.split("/")[4]
        if file_id not in self.contents:
            return httpx.Response(404)
        return httpx.Response(200, content=self.contents[file_id])

    async def files(self, *sources: LoadSource) -> list[LoadFile]:
        client = httpx.AsyncClient(transport=httpx.MockTransport(self.handler))
        reader = DriveReader(client, _Tokens(), 5.0, account="demo")
        async with client:
            return [loaded async for loaded in drive_files(reader, ROOT, sources)]


def _facturas(*entries: dict[str, str]) -> dict[str, list[dict[str, str]]]:
    return {
        ROOT: [_folder("folder-facturas", "Facturas")],
        "folder-facturas": [_folder("folder-xml-0001", "XML")],
        "folder-xml-0001": list(entries),
    }


async def test_an_xml_file_gives_rows_from_its_source() -> None:
    """R-C23: an XML under an invoice_xml source is read as an invoice, keyed by its Drive id."""
    drive = _Drive(_facturas(_file("file-id-0001", "a.xml")), {"file-id-0001": INVOICE})

    (loaded,) = await drive.files(XML_SOURCE)

    assert (loaded.source, loaded.file_ref, loaded.file_name) == ("facturas", "file-id-0001", "a.xml")
    assert [row.description for row in loaded.rows] == ["Aceite Demo"]


async def test_a_zip_gives_the_rows_of_its_xml_members() -> None:
    """R-C23: the .xml members of a .zip are read as invoices."""
    zipped = _zip(**{"a.xml": INVOICE, "leeme.txt": b"x"})
    drive = _Drive(_facturas(_file("file-id-0001", "lote.zip")), {"file-id-0001": zipped})

    (loaded,) = await drive.files(XML_SOURCE)

    assert loaded.problem is None
    assert len(loaded.rows) == 1


async def test_a_google_sheet_and_a_csv_give_rows() -> None:
    """R-C23: a Google Sheet (exported) and a ;-separated csv are read by the source's column map."""
    book = _xlsx(("Producto", "Precio"), ("Aceite Demo", "10.50"))
    csv_bytes = "Producto;Precio\nArroz Demo;22,90\n".encode("utf-8-sig")
    tree = {
        ROOT: [_folder("folder-precios", "Precios")],
        "folder-precios": [
            _file("file-id-csv1", "b.csv", "text/csv"),
            _file("file-id-gsheet", "a hoja", GOOGLE_SHEET_MIME),
        ],
    }
    drive = _Drive(tree, {"file-id-gsheet": book, "file-id-csv1": csv_bytes})

    sheet, csv_file = await drive.files(SHEET_SOURCE)

    assert [row.description for row in sheet.rows] == ["Aceite Demo"]
    assert [row.description for row in csv_file.rows] == ["Arroz Demo"]


async def test_a_notes_sheet_is_ignored() -> None:
    """E-D073: a sheet without the mapped headers is ignored, not a problem."""
    book = _xlsx(("Notas", "Texto"), ("hola", "mundo"))
    tree = {ROOT: [_folder("folder-precios", "Precios")], "folder-precios": [_file("file-id-0001", "n.xlsx")]}
    drive = _Drive(tree, {"file-id-0001": book})

    (loaded,) = await drive.files(SHEET_SOURCE)

    assert loaded.problem is None
    assert loaded.ignored is not None


async def test_an_unread_type_in_a_sheet_source_is_skipped_and_named() -> None:
    """E-D073: any other file is a problem that names the file."""
    tree = {ROOT: [_folder("folder-precios", "Precios")], "folder-precios": [_file("file-id-0001", "x.doc")]}

    (loaded,) = await _Drive(tree).files(SHEET_SOURCE)

    assert (loaded.file_name, loaded.problem, loaded.rows) == ("x.doc", UNREAD_FORMAT, ())


@pytest.mark.parametrize("mime", ["application/pdf", "image/jpeg"])
async def test_a_pdf_or_an_image_is_a_scan_not_a_problem(mime: str) -> None:
    """E-D077: PDFs and images are counted apart from unreadable files."""
    entry = _file("file-id-0001", "scan", mime)
    tree = {ROOT: [_folder("folder-precios", "Precios")], "folder-precios": [entry]}

    (loaded,) = await _Drive(tree).files(SHEET_SOURCE)

    assert (loaded.is_scan, loaded.problem, loaded.rows) == (True, None, ())


async def test_a_missing_folder_is_one_problem() -> None:
    """E-D073: a source whose folder is not there reports it once and reads nothing."""
    drive = _Drive({ROOT: [_folder("folder-otra-01", "Otra")]})

    (loaded,) = await drive.files(XML_SOURCE)

    assert (loaded.source, loaded.problem, loaded.rows) == ("facturas", FOLDER_NOT_FOUND, ())


async def test_the_purchases_folder_is_not_read_and_is_named_once() -> None:
    """R-G20, E-D093: mailed files filed under Compras - Pagos are not read, a sibling folder is, one note."""
    tree = _facturas(
        _file("file-id-0001", "a.xml"),
        _folder("folder-pagos-01", PURCHASES_FOLDER),
        _folder("folder-pagos-02", PURCHASES_FOLDER),
        _folder("folder-otra-01", "Otra"),
    )
    tree["folder-pagos-01"] = [_file("file-id-0002", "forged.xml")]
    tree["folder-pagos-02"] = [_file("file-id-0004", "forged2.xml")]
    tree["folder-otra-01"] = [_file("file-id-0003", "b.xml")]
    contents = dict.fromkeys(("file-id-0001", "file-id-0002", "file-id-0003", "file-id-0004"), INVOICE)

    loaded = await _Drive(tree, contents).files(XML_SOURCE)

    assert sorted(file.file_ref for file in loaded if file.problem is None) == [
        "file-id-0001",
        "file-id-0003",
    ]
    assert [file.problem for file in loaded if file.problem] == [SKIPPED_FOLDER]
    assert SKIPPED_FOLDER == "se omitió Compras - Pagos"


async def test_a_purchases_folder_deep_in_the_tree_or_in_another_case_is_skipped_once_across_sources() -> (
    None
):
    """R-G20: at Facturas/<year>/<month>/Compras - Pagos, in any case, over two sources: one note."""
    tree = _facturas(_folder("folder-year-01", "2026"))
    tree["folder-year-01"] = [_folder("folder-month-01", "03")]
    tree["folder-month-01"] = [_folder("folder-pagos-01", "COMPRAS - pagos ")]
    tree["folder-pagos-01"] = [_file("file-id-0002", "forged.xml")]
    other = LoadSource(name="otra", path="Facturas/XML", kind="invoice_xml")

    loaded = await _Drive(tree, {"file-id-0002": INVOICE}).files(XML_SOURCE, other)

    assert [file.file_ref for file in loaded if file.problem is None] == []
    assert [file.problem for file in loaded if file.problem] == [SKIPPED_FOLDER]


async def test_a_source_path_through_the_purchases_folder_is_not_read() -> None:
    """R-G20: a source path through Compras - Pagos is refused before any listing, with the note."""
    source = LoadSource(name="pagos", path=f"Facturas/2026/03/{PURCHASES_FOLDER}", kind="invoice_xml")

    loaded = await _Drive({}).files(source)

    assert [file.problem for file in loaded] == [SKIPPED_FOLDER]


async def test_no_purchases_folder_means_no_note() -> None:
    """R-G20: a tree without Compras - Pagos adds no skip note."""
    loaded = await _Drive(_facturas(_file("file-id-0001", "a.xml")), {"file-id-0001": INVOICE}).files(
        XML_SOURCE
    )

    assert [file.problem for file in loaded] == [None]


async def test_a_file_that_raises_gives_its_problem_and_the_next_is_read() -> None:
    """E-D073: a failing download is that file's problem; the walk goes on."""
    drive = _Drive(
        _facturas(_file("file-id-0001", "a.xml"), _file("file-id-0002", "b.xml")),
        {"file-id-0002": INVOICE},
    )

    first, second = await drive.files(XML_SOURCE)

    assert (first.file_name, first.problem) == ("a.xml", "GoogleError")
    assert (second.file_name, second.problem, len(second.rows)) == ("b.xml", None, 1)


async def test_a_403_on_the_root_is_one_problem_per_source() -> None:
    """R-C23, R-9.16: a refused root listing is each source's problem, by class name only."""
    loaded = await _Drive({}).files(XML_SOURCE, SHEET_SOURCE)

    assert [(f.source, f.problem, f.rows) for f in loaded] == [
        (XML_SOURCE.name, "GoogleError", ()),
        (SHEET_SOURCE.name, "GoogleError", ()),
    ]


async def test_a_refused_folder_does_not_stop_the_next_source() -> None:
    """R-C23: the source after a failed listing is still read."""
    tree = _facturas(_file("file-a-0001", "a.xml"))
    tree[ROOT].append(_folder("folder-cerrada", "Cerrada"))
    refused = XML_SOURCE.model_copy(update={"name": "cerrada", "path": "Cerrada"})

    failed, read = await _Drive(tree, {"file-a-0001": INVOICE}).files(refused, XML_SOURCE)

    assert (failed.file_name, failed.problem) == ("Cerrada", "GoogleError")
    assert (read.file_name, read.problem, len(read.rows)) == ("a.xml", None, 1)


async def test_a_subfolder_refused_mid_walk_keeps_the_files_already_read() -> None:
    """R-C23: what a source gave before its listing failed stays."""
    tree = _facturas(_file("file-a-0001", "a.xml"), _folder("folder-cerrada", "z-cerrada"))

    read, failed = await _Drive(tree, {"file-a-0001": INVOICE}).files(XML_SOURCE)

    assert (read.file_name, len(read.rows)) == ("a.xml", 1)
    assert (failed.file_name, failed.problem) == (XML_SOURCE.path, "GoogleError")


def test_a_csv_over_the_column_limit_is_too_big() -> None:
    """R-C23: a CSV row wider than the column limit is refused, as an xlsx one is."""
    with pytest.raises(TooBig, match="columns"):
        _csv_table(",".join("x" * (MAX_COLUMNS + 1)).encode())
