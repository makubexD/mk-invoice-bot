"""The quotation's folder, proforma file and PDF in Drive (R-Q30, R-Q31).

Runs after the handler's commit (E-D063). One job per quotation at a time, and each writes the record
as it is once the job has its turn. No transaction stays open while Drive or Sheets answers: a job
reads, closes, calls Google, and stores the result in a second short transaction.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection

from invoicebot.kernel import numbers
from invoicebot.kernel.drive_links import file_url
from invoicebot.kernel.report_format import DEFAULT_DATE_FORMAT
from invoicebot.kernel.storage import Folders, SheetValues, StorageRefused
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.sales import approval, ids, proforma, records
from invoicebot.modules.sales.audit import By
from invoicebot.modules.sales.settings import DEFAULT_LANGUAGE, SalesSettings

#: The approval states that lock a guarded version's file (R-PD4, R-PD8).
_LOCKED_STATES = frozenset({"pending_approval", "rejected"})
_PDF_MIME = "application/pdf"
_APPROVAL_SQL = """
    SELECT q.operation_id IS NOT NULL, v.state, v.markup_method, v.markup_pct, v.rate,
           v.rate_date, v.rate_source,
           ARRAY(SELECT l.markup_pct FROM sales_lines l WHERE l.version_id = v.id ORDER BY l.position)
    FROM sales_quotes q
    JOIN sales_versions v ON v.quote_id = q.id AND v.version = q.current_version
    WHERE q.id = %s
"""


class Turns:
    """One file job per quotation at a time; a waiting job holds no database connection.

    In-process, because the bot is one process.
    """

    def __init__(self) -> None:
        self._locks: dict[int, asyncio.Lock] = {}

    def of(self, quote_id: int) -> asyncio.Lock:
        """The lock of one quotation."""
        return self._locks.setdefault(quote_id, asyncio.Lock())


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
    turns: Turns = field(default_factory=Turns)
    #: How a line typed into the file finds its product (R-Q31); None matches nothing.
    matching: catalog_api.Matching | None = None
    #: How the date of the file is written (``report.date_format``).
    date_format: str = DEFAULT_DATE_FORMAT


@dataclass(frozen=True, slots=True)
class Customer:
    """The names the folder and the file carry, read by the caller from the catalog."""

    short_name: str
    name: str


@dataclass(frozen=True, slots=True)
class Written:
    """What bringing the file up to date came to: the hand edit taken, and whether it split (R-PD10)."""

    edit: proforma.HandEdit | None
    split: bool


async def write_file(files: Files, quote_id: int, by: By, customer: Customer) -> proforma.HandEdit | None:
    """Bring the draft's file up to date with its record, creating folder and file when missing.

    A file edited by hand is not written over: the record takes what it says, and that is returned.
    A version that may no longer be edited is left alone.

    Raises:
        StorageUnavailable: Drive or Sheets failed; calling again is safe.
        proforma.ProformaUnreadable: the edited file cannot be read.
        proforma.TooManyLines: the record has more lines than the file holds.
    """
    return (await write(files, quote_id, by, customer)).edit


async def write(files: Files, quote_id: int, by: By, customer: Customer) -> Written:
    """Bring the file up to date and report whether a guarded approval was split (R-PD10)."""
    async with files.turns.of(quote_id):
        while True:
            try:
                return await _bring_up_to_date(files, quote_id, by, customer)
            except _RecordMoved:  # changed under a hand edit: look again, at the record as it is now
                continue


async def _bring_up_to_date(files: Files, quote_id: int, by: By, customer: Customer) -> Written:
    async with files.transaction() as conn:
        record = await _record(conn, quote_id)
        if not await records.editable(conn, quote_id):
            return Written(None, False)
        if _locked(record.approval):
            return Written(None, False)
        earlier = await records.earlier_file(conn, record.quote, record.version)
    quote, version = record.quote, record.version
    content = proforma.content_of(record.lines, version.total, version.terms, record.approval)
    folder_id = quote.folder_id or await files.folders.ensure_folder(
        files.operations_folder_id, numbers.folder_name(quote.number, customer.short_name)
    )
    file_id = version.file_id or await _copy(files, folder_id, quote, version, earlier)
    if version.file_digest is not None:
        found = await proforma.read(files.sheets, file_id)
        if proforma.is_hand_edit(found, version.file_digest, content):
            edit = proforma.hand_edit(found, record.lines, version.file_digest, content)
            edit = await _match_products(files, edit)
            split = await _take(files, by, record, edit, (folder_id, file_id, proforma.digest(found)))
            return Written(edit, split)
        # Said before writing: a write that stops half way leaves ranges of both.
        pending = f"{version.file_digest}|{proforma.digest(content)}"
        await _remember(files, record, folder_id, file_id, pending)
    today = by.at.astimezone(ZoneInfo(files.timezone)).date()
    heading = proforma.Heading(quote.number, customer.name, today, valid_until(version, today))
    await proforma.write(files.sheets, file_id, heading, content, files.date_format)
    await _remember(files, record, folder_id, file_id, proforma.digest(content))
    return Written(None, False)


def _locked(approval_facts: proforma.Approval) -> bool:
    """Whether the guarded quotation's version waits for or received the owner's decision (R-PD4, R-PD8)."""
    return approval_facts.guarded and approval_facts.state in _LOCKED_STATES


@dataclass(frozen=True, slots=True)
class Pdf:
    """The version's exported PDF: where it is in Drive and what it holds."""

    file_id: str
    name: str
    data: bytes


async def save_pdf(files: Files, quote_id: int) -> Pdf:
    """Export the customer tab beside the file, replacing the version's one PDF.

    Raises:
        StorageUnavailable: Drive or Sheets failed; calling again is safe.
        LookupError: the version has no file yet (:func:`write_file` makes it), or it is frozen and
            keeps the PDF it has (R-E20).
    """
    async with files.turns.of(quote_id):
        async with files.transaction() as conn:
            record = await _record(conn, quote_id)
        quote, version = record.quote, record.version
        if quote.folder_id is None or version.file_id is None:
            raise LookupError(f"{quote.number} has no proforma file")
        if version.frozen and version.pdf_file_id is not None:
            raise LookupError(f"{quote.number} v{version.version} is frozen")
        data = await files.sheets.export_tab_pdf(version.file_id, files.settings.proforma_tab)
        name = f"{proforma.file_name(files.settings.proforma_name, quote.number, version.version)}.pdf"
        folder_id = await files.folders.ensure_folder(quote.folder_id, numbers.QUOTE_FOLDER)
        # Found by id, never by name: a person's upload of that name is kept (R-G10).
        if version.pdf_file_id and await _still_there(files.folders, version.pdf_file_id):
            pdf_id = version.pdf_file_id
            await files.folders.replace_file(pdf_id, data, _PDF_MIME)
        else:
            pdf_id = await files.folders.put_file(folder_id, name, data, _PDF_MIME)
        # An edit may not be in the file yet, or land during the export: the PDF is then out of date.
        content = proforma.content_of(record.lines, version.total, version.terms, record.approval)
        behind = version.file_digest != proforma.digest(content)
        async with files.transaction() as conn:
            now = await _record(conn, quote_id, lock=True)
            # After a switch of version, the exported one is no longer edited: only its sheet can lag.
            moved = now.version.id == version.id and (now.version, now.lines) != (version, record.lines)
            stale = behind or moved
            await records.set_pdf(conn, quote, pdf_id, name, stale=stale)
    return Pdf(pdf_id, name, data)


class _RecordMoved(Exception):
    """The record changed while its file was being read."""


@dataclass(frozen=True, slots=True)
class _Record:
    """The quotation as a job read it."""

    quote: records.Quote
    version: records.Version
    lines: list[records.Line]
    approval: proforma.Approval


async def _record(conn: AsyncConnection[Any], quote_id: int, *, lock: bool = False) -> _Record:
    quote = await records.get_quote(conn, quote_id, lock=lock)
    if quote is None:
        raise LookupError(f"no quotation {quote_id}")
    version = await records.current_version(conn, quote)
    return _Record(
        quote,
        version,
        await records.version_lines(conn, version.id),
        await _approval(conn, quote_id),
    )


async def _approval(conn: AsyncConnection[Any], quote_id: int) -> proforma.Approval:
    """The approval facts the proforma needs; reads rows past ``records`` (R-PD9)."""
    row = await (await conn.execute(_APPROVAL_SQL, (quote_id,))).fetchone()
    if row is None:
        raise LookupError(f"no quotation {quote_id}")
    guarded, state, method, pct, rate, rate_date, rate_source, line_pcts = row
    return proforma.Approval(
        guarded=bool(guarded),
        state=str(state),
        markup_method=None if method is None else str(method),
        markup_pct=None if pct is None else Decimal(str(pct)),
        line_pcts=tuple(None if one is None else Decimal(str(one)) for one in (line_pcts or ())),
        rate=None if rate is None else Decimal(str(rate)),
        rate_date=rate_date if isinstance(rate_date, date) else None,
        rate_source=None if rate_source is None else str(rate_source),
    )


async def _remember(files: Files, read: _Record, folder_id: str, file_id: str, digest: str) -> None:
    """Store what the file holds, unless the chat moved to another version or language meanwhile."""
    async with files.transaction() as conn:
        now = await _record(conn, read.quote.id, lock=True)
        if (now.version.id, now.version.language) == (read.version.id, read.version.language):
            await records.set_file(conn, now.quote, folder_id, file_id, digest)


async def _copy(
    files: Files, folder_id: str, quote: records.Quote, version: records.Version, earlier: str | None
) -> str:
    """Copy the earlier version's file, else the template of the language (R-Q30, R-Q36)."""
    templates = files.settings.proforma_templates
    source = earlier or templates.get(version.language) or templates[DEFAULT_LANGUAGE]
    inside = await files.folders.ensure_folder(folder_id, numbers.QUOTE_FOLDER)
    name = proforma.file_name(files.settings.proforma_name, quote.number, version.version)
    if version.language != DEFAULT_LANGUAGE:  # a copy of its own: same-named files are kept (E-D278)
        name = f"{name}_{version.language}"
    return await files.folders.copy_file(source, inside, name)


async def _still_there(folders: Folders, file_id: str) -> bool:
    """False when the file is in the bin, or Drive refuses it because it was deleted for good."""
    try:
        return await folders.look(file_id) is not None
    except StorageRefused:
        return False


def pdf_link(file_id: str) -> str:
    """Where a person opens the exported PDF."""
    return file_url(file_id)


def valid_until(version: records.Version, today: date) -> date:
    """The stored day, or for an unsent draft the one it would get if sent today."""
    return version.valid_until or today + timedelta(days=version.validity_days)


async def _match_products(files: Files, edit: proforma.HandEdit) -> proforma.HandEdit:
    """Give each line without a product the one the catalog is sure of; the typed words stay (R-Q31).

    A line typed with another unit keeps no product: quantity and cost are per export unit (R-Q25).
    """
    unknown = [line.text for line in edit.lines if line.product_id is None]
    if files.matching is None or not unknown:
        return edit
    async with files.transaction() as conn:
        matches = await catalog_api.match_names(conn, frozenset({ids.AREA}), unknown, files.matching)
    found = dict(zip(unknown, (one.product for one in matches), strict=True))
    lines = tuple(
        replace(line, product_id=product.id, unit=product.export_unit)
        if line.product_id is None
        and (product := found[line.text]) is not None
        and (line.unit is None or line.unit.casefold() == (product.export_unit or "").casefold())
        else line
        for line in edit.lines
    )
    return replace(edit, lines=lines)


async def _take(
    files: Files, by: By, read: _Record, edit: proforma.HandEdit, written: tuple[str, str, str]
) -> bool:
    """Give the record what the file says, under the quotation's lock.

    A guarded approved version is split first: the edit lands on a new pending version and the
    approved one is never rewritten (R-PD10). Returns whether it split. A guarded version in
    ``pending_approval`` or ``rejected`` never reaches here: :func:`_bring_up_to_date` leaves it
    alone, and a change to such a state raises :class:`_RecordMoved`.

    Raises:
        _RecordMoved: the record changed since it was read.
    """
    async with files.transaction() as conn:
        now = await _record(conn, read.quote.id, lock=True)
        if now != read:
            raise _RecordMoved
        quote = now.quote
        split = False
        if now.approval.guarded and now.approval.state == "approved":
            await records.new_version(conn, by, quote)
            current = await records.get_quote(conn, quote.id, lock=True)
            if current is None:
                raise LookupError(f"no quotation {read.quote.id}")
            version = await records.current_version(conn, current)
            await approval.set_pending_approval(conn, version.id)
            quote = current
            split = True
        await records.replace_lines(conn, by, quote, edit.lines, edit.total)
        await records.set_terms(conn, by, quote, edit.terms)
        await records.set_file(conn, quote, *written)
        return split
