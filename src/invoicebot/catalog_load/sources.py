"""The files of the configured Drive sources, as ``LoadFile`` values for the first load (R-C23, E-D073).

Each source names a folder under the Drive root and says what its files hold: invoice XMLs, or
spreadsheets read by the source's column map. Files come in path, then name order, so two runs read the
same order. A file that cannot be read is a ``LoadFile`` with a problem (the error's class name, never its
text or the file's content) and the walk goes on. A listing that fails ends its source the same way, and
the next source is read (R-C23). A 401 is raised: the account needs a sign-in.
"""

from __future__ import annotations

import asyncio
import csv
import io
from collections.abc import AsyncIterator, Callable, Sequence
from typing import Final

import httpx

from invoicebot.catalog_load.drive import DriveEntry, DriveReader, TooLarge
from invoicebot.catalog_load.sheet_rows import MissingColumns, sheet_rows
from invoicebot.catalog_load.xlsx import MAX_COLUMNS, MAX_ROWS, TooBig, first_sheet
from invoicebot.catalog_load.xml_files import XML_SUFFIX, ZIP_SUFFIX, xml_files
from invoicebot.extract.ubl import MAX_XML_BYTES
from invoicebot.kernel.storage import PURCHASES_FOLDER
from invoicebot.modules.catalog.api import LoadFile, LoadSource
from invoicebot.sinks.google_api import GoogleError
from invoicebot.sinks.xlsx_patch import TemplateError

GOOGLE_SHEET_MIME: Final = "application/vnd.google-apps.spreadsheet"
FOLDER_NOT_FOUND: Final = "carpeta no encontrada"
#: Mailed invoices are filed under this folder by Gastos; their sender was never checked (R-G20).
SKIPPED_FOLDER: Final = f"se omitió {PURCHASES_FOLDER}"
_SKIP: Final = frozenset({PURCHASES_FOLDER.casefold()})
UNREAD_FORMAT: Final = "formato no leído"
NOT_A_PRICE_SHEET: Final = "no es una hoja de precios"
_PDF_MIME: Final = "application/pdf"
_IMAGE_MIME_PREFIX: Final = "image/"
_MAX_FILE_BYTES: Final = 25 * 1024 * 1024
_ZIP_MAX_BYTES: Final = 4 * MAX_XML_BYTES
_XLSX_SUFFIX: Final = ".xlsx"
_CSV_SUFFIX: Final = ".csv"
_CSV_ENCODING: Final = "utf-8-sig"
_LISTING_ERRORS: Final = (GoogleError, TooLarge, httpx.HTTPError)
_FILE_ERRORS: Final = (GoogleError, TooLarge, ValueError, TemplateError, TooBig, csv.Error, httpx.HTTPError)


async def drive_files(
    reader: DriveReader, root_id: str, sources: Sequence[LoadSource]
) -> AsyncIterator[LoadFile]:
    """Yield a ``LoadFile`` for every file under each source's folder.

    A folder named ``PURCHASES_FOLDER`` (anywhere in a path or the tree) is never read; one trailing
    ``LoadFile`` with a problem says so, however many there were. A source whose listing fails gives one
    ``LoadFile`` with a problem, after the files already yielded from it.

    Raises:
        AuthRequired: the account's sign-in was refused.
        ValueError: ``root_id`` is not a Drive id.
    """
    skipped: list[str] = []
    for source in sources:
        if any(name.strip().casefold() in _SKIP for name in source.path.split("/")):
            skipped.append(source.path)
            continue
        try:
            async for file in _source_files(reader, root_id, source, lambda e: skipped.append(e.name)):
                yield file
        except _LISTING_ERRORS as err:
            yield LoadFile(source.name, source.path, source.path, (), problem=type(err).__name__)
    if skipped:
        yield LoadFile("drive", "", "carpeta", (), problem=SKIPPED_FOLDER)


async def _source_files(
    reader: DriveReader, root_id: str, source: LoadSource, on_skip: Callable[[DriveEntry], None]
) -> AsyncIterator[LoadFile]:
    """Yield the files of one source's folder, or the one problem that it is not there."""
    folder_id = await reader.resolve(root_id, source.path.split("/"))
    if folder_id is None:
        yield LoadFile(source.name, source.path, source.path, (), problem=FOLDER_NOT_FOUND)
        return
    async for entry in reader.walk(folder_id, skip=_SKIP, on_skip=on_skip):
        yield await _read(reader, source, entry)


async def _read(reader: DriveReader, source: LoadSource, entry: DriveEntry) -> LoadFile:
    """Return the file's rows, or why it has none; any reader error becomes the file's problem."""
    try:
        files = await _files(reader, source, entry)
    except _FILE_ERRORS as err:
        return LoadFile(source.name, entry.id, entry.name, (), problem=type(err).__name__)
    return files[0] if len(files) == 1 else _joined(source, entry, files)


async def _files(reader: DriveReader, source: LoadSource, entry: DriveEntry) -> list[LoadFile]:
    name = entry.name.lower()
    if source.kind == "invoice_xml" and name.endswith((XML_SUFFIX, ZIP_SUFFIX)):
        limit = _ZIP_MAX_BYTES if name.endswith(ZIP_SUFFIX) else MAX_XML_BYTES
        data = await reader.download(entry.id, limit)
        return await xml_files(data, entry.name, source=source.name, ref=entry.id)
    if source.kind == "sheet" and (entry.mime_type == GOOGLE_SHEET_MIME or name.endswith(_XLSX_SUFFIX)):
        data = (
            await reader.export_xlsx(entry.id, _MAX_FILE_BYTES)
            if entry.mime_type == GOOGLE_SHEET_MIME
            else await reader.download(entry.id, _MAX_FILE_BYTES)
        )
        return [_sheet_file(source, entry, await asyncio.to_thread(first_sheet, data))]
    if source.kind == "sheet" and name.endswith(_CSV_SUFFIX):
        data = await reader.download(entry.id, _MAX_FILE_BYTES)
        return [_sheet_file(source, entry, _csv_table(data))]
    if entry.mime_type == _PDF_MIME or entry.mime_type.startswith(_IMAGE_MIME_PREFIX):
        return [LoadFile(source.name, entry.id, entry.name, (), is_scan=True)]
    return [LoadFile(source.name, entry.id, entry.name, (), problem=UNREAD_FORMAT)]


def _joined(source: LoadSource, entry: DriveEntry, files: list[LoadFile]) -> LoadFile:
    """Return one file for a zip's several XMLs: all rows, and the first problem or ignore, if any."""
    rows = tuple(row for loaded in files for row in loaded.rows)
    problem = next((loaded.problem for loaded in files if loaded.problem), None)
    ignored = next((loaded.ignored for loaded in files if loaded.ignored), None) if not rows else None
    return LoadFile(source.name, entry.id, entry.name, rows, problem=problem, ignored=ignored)


def _sheet_file(source: LoadSource, entry: DriveEntry, table: list[list[str]]) -> LoadFile:
    try:
        rows = sheet_rows(table, source, file_ref=entry.id, file_name=entry.name)
    except MissingColumns:
        return LoadFile(source.name, entry.id, entry.name, (), ignored=NOT_A_PRICE_SHEET)
    return LoadFile(source.name, entry.id, entry.name, rows)


def _csv_table(data: bytes) -> list[list[str]]:
    """Return the CSV's cells; the delimiter is the ``;`` or ``,`` that the first line holds more of.

    Raises:
        TooBig: the file is over ``MAX_ROWS`` rows or ``MAX_COLUMNS`` columns.
        ValueError: the bytes are not UTF-8.
    """
    text = data.decode(_CSV_ENCODING)
    first_line = text.partition("\n")[0]
    delimiter = ";" if first_line.count(";") > first_line.count(",") else ","
    table: list[list[str]] = []
    for row in csv.reader(io.StringIO(text), delimiter=delimiter):
        if len(table) >= MAX_ROWS:
            raise TooBig(f"more than {MAX_ROWS} rows")
        if len(row) > MAX_COLUMNS:
            raise TooBig(f"more than {MAX_COLUMNS} columns")
        table.append(row)
    return table
