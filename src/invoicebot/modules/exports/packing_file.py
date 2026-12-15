"""Making the packing list's two files: the data Sheet, and the PDF drawn from it (R-E23, R-E37).

Everything printed is read back from the Sheet, so a person's change there is what gets printed. A call
that failed is safe to repeat: the Sheet is found by id or name, and an unsent PDF is replaced by id.
"""

from __future__ import annotations

import asyncio
import textwrap
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from functools import partial
from zoneinfo import ZoneInfo

from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.report_format import shown_date
from invoicebot.kernel.storage import Cell, SignInNeeded, StorageRefused
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.exports import documents, drive, images, packing_data, packing_pdf, records
from invoicebot.modules.exports.audit import By
from invoicebot.modules.exports.screens import Seams
from invoicebot.modules.sales import api as sales_api

#: How the PDF is recorded in ``exports_files``.
KIND = "packing_list"
_STEM = "packing_list"
_PDF_MIME = "application/pdf"
#: What the page holds (R-E38); a longer value of the records is cut, and the Sheet shows it.
_BUYER_LINES, _LINE_CHARS, _DESCRIPTION_CHARS = 6, 90, 120


@dataclass(frozen=True, slots=True)
class Made:
    """The list as printed and where its two files are."""

    data: packing_data.PackingList
    sheet_id: str
    pdf_id: str


def printed(texts: Mapping[str, str], text_id: str) -> str:
    """The text as the page prints it: "-" prints nothing."""
    return "" if texts[text_id] == "-" else texts[text_id]


def description(text: str) -> str:
    """A line's description as the list prints it: one line that fits."""
    return " ".join(text.split())[:_DESCRIPTION_CHARS]


async def is_gone(seams: Seams, sheet_id: str) -> bool:
    """Whether the Sheet is out of Drive: in the bin, deleted for good or no longer ours to open.

    Raises:
        StorageUnavailable: Drive cannot answer now, or the account has to sign in again.
    """
    try:
        return await seams.folders.look(sheet_id) is None
    except SignInNeeded:
        raise
    except StorageRefused:
        return True


async def make(
    ctx: ModuleContext,
    seams: Seams,
    operation: records.Operation,
    lines: Sequence[packing_data.Line] | None,
) -> Made:
    """Bring the Sheet up to date and draw the PDF from it.

    ``lines`` are the operation's lines with their weights, written to the Sheet with the ticket's
    total; None leaves the Sheet as the person has it.

    Raises:
        PackingListError: a cell of the Sheet cannot be printed.
        StorageUnavailable: Drive or Sheets cannot be used now.
    """
    sale = await sales_api.sale(ctx.conn, operation.quote_id)
    if sale is None:
        raise RuntimeError("an operation without its quotation")
    customer = await catalog_api.get_customer(ctx.conn, ctx.areas, operation.customer_id)
    folder_id = await drive.documents_folder(
        seams.folders, seams.operations_folder_id, sale, "" if customer is None else customer.short_name
    )
    held = await documents.get(ctx.conn, operation.id)
    sheet_id = held.packing_sheet_id
    if sheet_id is not None and await is_gone(seams, sheet_id):
        sheet_id = None  # binned or deleted: another one is made
    if sheet_id is None:
        if lines is None:
            raise packing_data.PackingListError("A", _STEM)
        sheet_id = await seams.folders.create_spreadsheet(folder_id, f"{operation.number}_{_STEM}_datos")
        tab = (await seams.sheets.tabs(sheet_id))[0]
        rows = packing_data.to_rows(await _prefill(ctx, seams, operation, customer, lines))
        await seams.sheets.replace_tab(sheet_id, tab, rows)
        changes = {"packing_sheet_id": sheet_id}
        await documents.save(ctx.conn, By(ctx.person, ctx.now), operation, changes)
        rows = await _rows(seams, sheet_id, tab)
    else:
        tab = (await seams.sheets.tabs(sheet_id))[0]
        rows = await _rows(seams, sheet_id, tab)
        if lines is not None:
            rows = await _write_lines(seams, (sheet_id, tab), rows, lines, held.ticket_kg)
    if lines is not None:
        await documents.save(ctx.conn, By(ctx.person, ctx.now), operation, {"packing_stale": False})
    data = packing_data.from_rows(rows)
    pictures = await images.pictures(ctx.conn)
    design = seams.settings.current.design
    pdf = await asyncio.to_thread(packing_pdf.draw, data, pictures, design)
    pdf_id = await _save_pdf(ctx, seams, operation, folder_id, pdf)
    drawn = {"packing_printed_at": ctx.now}
    await documents.save(ctx.conn, By(ctx.person, ctx.now), operation, drawn)
    return Made(data, sheet_id, pdf_id)


async def rewrite(
    seams: Seams, sheet_id: str, lines: Sequence[packing_data.Line], ticket_kg: Decimal
) -> None:
    """Write these lines in the Sheet and draw nothing: the person asks for the PDF.

    Raises:
        PackingListError: the Sheet's rows cannot be named.
        StorageUnavailable: Drive or Sheets cannot be used now.
    """
    tab = (await seams.sheets.tabs(sheet_id))[0]
    rows = await _rows(seams, sheet_id, tab)
    await _write_lines(seams, (sheet_id, tab), rows, lines, ticket_kg)


async def reseal(seams: Seams, sheet_id: str, seal_customs: str, seal_line: str) -> None:
    """Write these seals in the Sheet and draw nothing: the person asks for the PDF (R-E29).

    Raises:
        PackingListError: a seal's row is gone, or the rows hold one nobody can name.
        StorageUnavailable: Drive or Sheets cannot be used now.
    """
    tab = (await seams.sheets.tabs(sheet_id))[0]
    rows = await _rows(seams, sheet_id, tab)
    await _write_changed(seams, (sheet_id, tab), rows, packing_data.with_seals(rows, seal_customs, seal_line))


async def _rows(seams: Seams, sheet_id: str, tab: str) -> list[list[Cell]]:
    return await seams.sheets.read(sheet_id, tab, 1, None, "A", "E")


async def _write_lines(
    seams: Seams,
    place: tuple[str, str],
    rows: list[list[Cell]],
    lines: Sequence[packing_data.Line],
    total: Decimal | None,
) -> list[list[Cell]]:
    """Write only the rows the new lines and total change, and return them all (E-D453)."""
    if total is None:
        raise RuntimeError("lines weighed without a ticket")
    changed = packing_data.with_lines(rows, lines, total)
    await _write_changed(seams, place, rows, changed)
    return changed


async def _write_changed(
    seams: Seams, place: tuple[str, str], rows: list[list[Cell]], changed: list[list[Cell]]
) -> None:
    for number, row in enumerate(changed, start=1):
        if number > len(rows) or row != rows[number - 1]:
            await seams.sheets.write(*place, number, "A", row)


def _block(parts: Sequence[str | None]) -> str:
    wrapped = [line for part in parts if part for line in textwrap.wrap(part, _LINE_CHARS)]
    return "\n".join(wrapped[:_BUYER_LINES])


async def _prefill(
    ctx: ModuleContext,
    seams: Seams,
    operation: records.Operation,
    customer: catalog_api.Party | None,
    lines: Sequence[packing_data.Line],
) -> packing_data.PackingList:
    """What a new Sheet says: the operation, its customer and the texts in use (R-E37)."""
    noted = await records.get_unit(ctx.conn, operation.id)
    total = (await documents.get(ctx.conn, operation.id)).ticket_kg
    if total is None:
        raise RuntimeError("lines weighed without a ticket")

    text = partial(printed, ctx.texts)

    buyer: tuple[str | None, ...] = ()
    if customer is not None:
        name = customer.legal_name or customer.short_name
        buyer = (name, customer.address, customer.country, customer.tax_id)
    today = ctx.now.astimezone(ZoneInfo(ctx.timezone)).date()
    pallets = None if noted is None or noted.pallets is None else Decimal(noted.pallets)
    return packing_data.PackingList(
        letterhead=text("EM-301"),
        seller=text("EM-304"),
        buyer=_block(buyer),
        origin=seams.settings.current.loading_port,
        destination=operation.destination_port or "",
        date=shown_date(ctx.settings, today),
        remarks="",
        container_type=operation.container_type or "",
        container=(noted and noted.container) or "",
        seal_customs=(noted and noted.seal_customs) or "",
        seal_line=(noted and noted.seal_line) or "",
        tare_kg=None if noted is None else noted.tare_kg,
        pallets=pallets,
        gross_total_kg=total,
        words={text_id: text(text_id) for text_id in packing_data.WORD_IDS},
        lines=tuple(lines),
    )


async def _save_pdf(
    ctx: ModuleContext, seams: Seams, operation: records.Operation, folder_id: str, data: bytes
) -> str:
    """Replace the unsent PDF, or add one beside those already sent, named ``_2``, ``_3``."""
    filed = await records.files_of(ctx.conn, operation.id)
    made = [file for file in filed if file.kind == KIND]
    sent_at = (await documents.get(ctx.conn, operation.id)).sent_at
    unsent = made[-1] if made and (sent_at is None or made[-1].added_at > sent_at) else None
    # Found by id, never by name: a person's upload of that name is kept (R-G10).
    if unsent is not None and await seams.folders.look(unsent.file_id) is not None:
        await seams.folders.replace_file(unsent.file_id, data, _PDF_MIME)
        return unsent.file_id
    taken = {file.name for file in filed}
    stem = f"{operation.number}_{_STEM}"
    name, place = f"{stem}.pdf", 1
    while name in taken:
        place += 1
        name = f"{stem}_{place}.pdf"
    file_id = await seams.folders.put_file(folder_id, name, data, _PDF_MIME)
    by = By(ctx.person, ctx.now)
    await records.add_file(ctx.conn, by, operation, records.NewFile(KIND, file_id, name))
    return file_id
