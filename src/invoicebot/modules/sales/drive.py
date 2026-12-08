"""The quotation's folder, proforma file and PDF in Drive (R-Q30, R-Q31).

Runs after the handler's commit (E-D063). One job per quotation at a time, and each writes the record
as it is once the job has its turn.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection

from invoicebot.kernel.storage import Folders, SheetValues
from invoicebot.modules.sales import proforma, records
from invoicebot.modules.sales.audit import By
from invoicebot.modules.sales.settings import DEFAULT_LANGUAGE, SalesSettings

QUOTE_FOLDER = "1_Cotizacion"
_PDF_MIME = "application/pdf"
_LOCK_SQL = "SELECT pg_advisory_xact_lock(hashtext(%s))"


@dataclass(frozen=True, slots=True)
class Files:
    """What the file jobs work with."""

    #: A connection whose transaction commits when the ``with`` body ends without error.
    transaction: Callable[[], AbstractAsyncContextManager[AsyncConnection[Any]]]
    folders: Folders
    sheets: SheetValues
    settings: SalesSettings
    operations_folder_id: str
    timezone: str


@dataclass(frozen=True, slots=True)
class Customer:
    """The names the folder and the file carry, read by the caller from the catalog."""

    short_name: str
    name: str


async def write_file(files: Files, quote_id: int, by: By, customer: Customer) -> proforma.HandEdit | None:
    """Bring the draft's file up to date with its record, creating folder and file when missing.

    A file edited by hand is not written over: the record takes what it says, and that is returned.
    A quotation that is no longer a draft is left alone.

    Raises:
        StorageUnavailable: Drive or Sheets failed; calling again is safe.
        proforma.ProformaUnreadable: the edited file cannot be read.
        proforma.TooManyLines: the record has more lines than the file holds.
    """
    async with files.transaction() as conn:
        quote = await _take_turn(conn, quote_id)
        if quote.state != "draft":
            return None
        version = await records.current_version(conn, quote)
        lines = await records.version_lines(conn, version.id)
        content = proforma.content_of(lines, version.total, version.terms)
        folder_id = quote.folder_id or await files.folders.ensure_folder(
            files.operations_folder_id, proforma.folder_name(quote.number, customer.short_name)
        )
        file_id = version.file_id or await _copy(
            files, folder_id, quote, version, await records.earlier_file(conn, quote, version)
        )
        if version.file_digest is not None:
            found = await proforma.read(files.sheets, file_id)
            if proforma.is_hand_edit(found, version.file_digest, content):
                edit = proforma.hand_edit(found, lines)
                await _take(conn, by, quote, edit)
                await records.set_file(conn, quote, folder_id, file_id, proforma.digest(found))
                return edit
        today = by.at.astimezone(ZoneInfo(files.timezone)).date()
        heading = proforma.Heading(quote.number, customer.name, today, valid_until(version, today))
        await proforma.write(files.sheets, file_id, heading, content)
        await records.set_file(conn, quote, folder_id, file_id, proforma.digest(content))
    return None


async def save_pdf(files: Files, quote_id: int) -> str:
    """Export the customer tab beside the file, replacing the version's one PDF; returns its id.

    Raises:
        StorageUnavailable: Drive or Sheets failed; calling again is safe.
        LookupError: the version has no file yet (:func:`write_file` makes it).
    """
    async with files.transaction() as conn:
        quote = await _take_turn(conn, quote_id)
        version = await records.current_version(conn, quote)
        if quote.folder_id is None or version.file_id is None:
            raise LookupError(f"{quote.number} has no proforma file")
        data = await files.sheets.export_tab_pdf(version.file_id, files.settings.proforma_tab)
        folder_id = await files.folders.ensure_folder(quote.folder_id, QUOTE_FOLDER)
        name = f"{proforma.file_name(quote.number, version.version)}.pdf"
        found = await files.folders.child(folder_id, name)
        if found is None:
            pdf_id = await files.folders.put_file(folder_id, name, data, _PDF_MIME)
        else:
            pdf_id = found.id
            await files.folders.replace_file(pdf_id, data, _PDF_MIME)
        await records.set_pdf(conn, quote, pdf_id, name)
    return pdf_id


async def _take_turn(conn: AsyncConnection[Any], quote_id: int) -> records.Quote:
    await conn.execute(_LOCK_SQL, (f"sales-file:{quote_id}",))
    quote = await records.get_quote(conn, quote_id)
    if quote is None:
        raise LookupError(f"no quotation {quote_id}")
    return quote


async def _copy(
    files: Files, folder_id: str, quote: records.Quote, version: records.Version, earlier: str | None
) -> str:
    """Copy the earlier version's file, else the template of the language (R-Q30, R-Q36)."""
    templates = files.settings.proforma_templates
    source = earlier or templates.get(version.language) or templates[DEFAULT_LANGUAGE]
    inside = await files.folders.ensure_folder(folder_id, QUOTE_FOLDER)
    name = proforma.file_name(quote.number, version.version)
    if version.language != DEFAULT_LANGUAGE:  # a copy of its own: same-named files are kept (E-D278)
        name = f"{name}_{version.language}"
    return await files.folders.copy_file(source, inside, name)


def pdf_link(file_id: str) -> str:
    """Where a person opens the exported PDF."""
    return f"https://drive.google.com/file/d/{file_id}/view"


def valid_until(version: records.Version, today: date) -> date:
    """The stored day, or for an unsent draft the one it would get if sent today."""
    return version.valid_until or today + timedelta(days=version.validity_days)


async def _take(conn: AsyncConnection[Any], by: By, quote: records.Quote, edit: proforma.HandEdit) -> None:
    await records.replace_lines(conn, by, quote, edit.lines, edit.total)
    await records.set_terms(conn, by, quote, edit.terms)
