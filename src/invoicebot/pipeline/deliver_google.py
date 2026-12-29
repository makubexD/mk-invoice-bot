"""Job handler that files an invoice in Google Drive and its row in Sheets (S9.2 to S9.4).

:func:`make_google_deliver_handler` builds the handler of the ``deliver`` job step for a
Google flow. It acts only on an invoice in ``DELIVERING`` (R-9.4): it reads the invoice and
its local files in one short connection, runs the flow's Drive sink, then its Sheets sink,
with no connection held, then in one transaction moves the invoice to ``DONE``, queues
its completion message and clears the photo paths. A flow with no Drive sink writes only its
row and completes with BR-D18 (D144). Only after that transaction commits are the photo, PDF
and XML files deleted (R-9.7). A revoked Google token parks the invoice in ``PENDING_AUTH``
with BR-D01; a Google failure propagates so the queue retries it.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from psycopg import AsyncConnection

from invoicebot.auth.msal_cache import AuthRequired
from invoicebot.channels.base import Button
from invoicebot.channels.buttons import button_id
from invoicebot.config.models import (
    Config,
    Flow,
    GoogleDriveSink,
    GoogleSheetsSink,
    Profile,
)
from invoicebot.extract.fields import Reading
from invoicebot.extract.ubl import parse_invoice_xml
from invoicebot.pipeline import drive_ids
from invoicebot.pipeline.chat_docs import keep_documents
from invoicebot.pipeline.deliver import TEMPLATE_INVALID, asked_xml_buyer
from invoicebot.pipeline.gaps import close_if_fixed
from invoicebot.pipeline.orphan_row import release_if_stale
from invoicebot.pipeline.outgoing import Addressee, outbound, queue_outbound, safe_links
from invoicebot.pipeline.pending_auth import GOOGLE, park_for_auth
from invoicebot.pipeline.questions import DOCS_ACTION
from invoicebot.pipeline.route import natural_key
from invoicebot.pipeline.steps import DELIVER_STEP
from invoicebot.pipeline.values import invoice_values, xml_amounts_line
from invoicebot.queue.jobs import Job
from invoicebot.queue.worker import Handler
from invoicebot.rules.messages_es import BUTTON_DOCS, LINK_TITLE_FOLDER, LINK_TITLE_ROW, MESSAGES
from invoicebot.sinks.base import FolderDrive, RowSheet
from invoicebot.sinks.drive_files import LINK_FOLDER, DriveInput, file_to_drive, photo_file_name
from invoicebot.sinks.expr import render
from invoicebot.sinks.sheet_rows import LINK_ROW, upsert_row
from invoicebot.states import DELIVERING, DONE
from invoicebot.store.db import Pool
from invoicebot.store.flow_b import load_flow_data, take_photo_paths
from invoicebot.store.invoices import (
    InvoiceHead,
    get_file_path,
    load_flow,
    load_invoice_head,
    load_reading,
    load_sunat_status,
    photo_paths,
    set_pending_row,
    set_state,
)

logger = logging.getLogger(__name__)

#: BR-D16: the rule that reports a delivered invoice with its row and folder links (S9.4).
RULE_DONE = "BR-D16"
#: BR-D17: the rule that reports a delivered invoice that still has no PDF (R-8.1).
RULE_DONE_NO_PDF = "BR-D17"
#: BR-D18: the rule that reports a Sheets-only flow's delivered row (D144).
RULE_ROW_ONLY = "BR-D18"
#: The provider slug in BR-D01's admin text, which names ``scripts/auth_<slug>.py``.
AUTH_PROVIDER_SLUG = GOOGLE


@dataclass(frozen=True)
class GoogleDeliverContext:
    """The flow A delivery handler's dependencies, one Drive and Sheets per account (D129)."""

    pool: Pool
    cfg: Config
    drives: Mapping[str, FolderDrive]
    sheets: Mapping[str, RowSheet]
    admins: Mapping[str, Profile]
    data_dir: Path


@dataclass(frozen=True)
class _Invoice:
    """One invoice's delivery inputs, read before any Google call."""

    job: Job
    head: InvoiceHead
    reading: Reading
    flow: Flow
    flow_data: Mapping[str, Any]
    files: DriveInput
    base: dict[str, object]
    #: The completion message's line about the XML's amounts, "" when none differs (R-2.7).
    xml_amounts: str
    pdf_path: Path | None
    xml_path: Path | None


@dataclass(frozen=True)
class _Sinks:
    """The sinks a delivery needs: Sheets always, Drive when the flow has one (R-6.1, R-6.2, D144)."""

    drive: GoogleDriveSink | None
    sheets: GoogleSheetsSink


def make_google_deliver_handler(context: GoogleDeliverContext) -> Handler:
    """Build the handler that files a Google flow's invoice and writes its Sheets row (S9.2 to S9.4).

    An invoice outside ``DELIVERING`` is left untouched (R-9.4). The Drive and Sheets sinks
    run with no database connection held; a retry repeats both, which is safe because Drive
    reuses names and Sheets upserts by key (R-6.3). A flow with no Drive sink writes only its
    row (D144). A revoked token parks the invoice until the account signs in (BR-D01).
    """

    async def handle(job: Job) -> None:
        started = time.perf_counter()
        invoice = await load_inputs(context, job, (DELIVERING,))
        if invoice is None:
            return
        if await asked_xml_buyer(context.pool, context.cfg, invoice, invoice.files.xml):
            return
        sinks = flow_sinks(invoice.flow)
        try:
            values = await run_sinks(context, invoice, sinks)
        except AuthRequired as required:
            await _park_auth(context, invoice, required)
            return
        await _complete(context, invoice, values, sinks)
        logger.info(
            "step done",
            extra={
                "step": DELIVER_STEP,
                "invoice_id": job.invoice_id,
                "duration_ms": int((time.perf_counter() - started) * 1000),
            },
        )

    return handle


async def load_inputs(context: GoogleDeliverContext, job: Job, states: Collection[str]) -> _Invoice | None:
    """Read the invoice's filing inputs, or return None when it is in none of ``states`` (R-9.4).

    All database reads happen in one short connection; the file bytes are read off the event
    loop afterwards, so no connection is held while Google is called.
    """
    async with context.pool.connection() as conn:
        head = await load_invoice_head(conn, job.invoice_id)
        if head is None or head.state not in states:
            return None
        reading = await load_reading(conn, job.invoice_id)
        flow_name = await load_flow(conn, job.invoice_id)
        photos = await photo_paths(conn, job.invoice_id)
        pdf_path = await get_file_path(conn, job.invoice_id, "pdf")
        xml_path = await get_file_path(conn, job.invoice_id, "xml")
        sunat_status = await load_sunat_status(conn, job.invoice_id)
        flow_data = await load_flow_data(conn, job.invoice_id)
        known = await drive_ids.load(conn, job.invoice_id)
    if reading is None or flow_name is None:
        raise RuntimeError(f"invoice {job.invoice_id} lacks its reading or flow")
    flow = context.cfg.flows.get(flow_name)
    if flow is None:
        raise RuntimeError(f"invoice {job.invoice_id} has unknown flow {flow_name!r}")
    pdf = None if pdf_path is None else await asyncio.to_thread(Path(pdf_path).read_bytes)
    xml = None if xml_path is None else await asyncio.to_thread(Path(xml_path).read_bytes)
    xml_reading = None if xml is None else parse_invoice_xml(xml)
    return _Invoice(
        job=job,
        head=head,
        reading=reading,
        flow=flow,
        flow_data=flow_data,
        files=DriveInput(photos=photos, pdf=pdf, xml=xml, known=known),
        base=invoice_values(reading, xml_reading, sunat_status),
        xml_amounts=xml_amounts_line(reading, xml_reading),
        pdf_path=None if pdf_path is None else Path(pdf_path),
        xml_path=None if xml_path is None else Path(xml_path),
    )


def flow_sinks(flow: Flow) -> _Sinks:
    """Return the flow's Sheets sink and its Drive sink when it has one (R-6.1, R-6.2, D144).

    Raises:
        RuntimeError: The flow has no ``google_sheets`` sink, so there is nowhere to write.
    """
    drive = next((sink for sink in flow.sinks if isinstance(sink, GoogleDriveSink)), None)
    sheets = next((sink for sink in flow.sinks if isinstance(sink, GoogleSheetsSink)), None)
    if sheets is None:
        raise RuntimeError(f"flow {flow.label!r} has no 'google_sheets' sink")
    return _Sinks(drive=drive, sheets=sheets)


async def run_sinks(
    context: GoogleDeliverContext,
    invoice: _Invoice,
    sinks: _Sinks,
    cells: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Run the flow's sinks in order, merging each one's links into the values (R-6.1, R-6.2).

    The natural key is claimed from the reading before the first call; a missing part is a
    ``RuntimeError``, like any other missing delivery input. A retry repeats both sinks, which
    is safe because Drive reuses a file of the same name and bytes (D265) and Sheets upserts by
    key (R-6.3). A flow with no Drive sink skips the upload, so its row has no Drive links (D144).
    ``cells`` replaces values after the Drive links and before the row is written (D251).
    """
    key = natural_key(invoice.head.profile_id, invoice.reading)
    if key is None:
        raise RuntimeError(f"invoice {invoice.job.invoice_id} has no natural key")
    values = dict(invoice.base)
    values["razon_social"] = _razon_social(values["ruc_emisor"], values["razon_social"])
    if sinks.drive is not None:
        result = await file_to_drive(sinks.drive, context.drives[sinks.drive.account], invoice.files, values)
        values.update(result.links)
        async with context.pool.connection() as conn, conn.transaction():
            await drive_ids.save(conn, invoice.job.invoice_id, sinks.drive.account, result.uploaded)
    values.update(cells or {})
    values.update(await upsert_row(sinks.sheets, context.sheets[sinks.sheets.account], key, values))
    return values


async def _park_auth(context: GoogleDeliverContext, invoice: _Invoice, required: AuthRequired) -> None:
    """Park the invoice until the Google account signs in and alert its sender and admins (BR-D01)."""
    async with context.pool.connection() as conn, conn.transaction():
        await park_for_auth(
            conn,
            invoice.head,
            invoice.job.invoice_id,
            AUTH_PROVIDER_SLUG,
            required.account,
            context.admins,
        )


def _razon_social(ruc_emisor: object, razon_social: object) -> object:
    """Return the issuer's name, or ``RUC {ruc_emisor}`` when it has none (BR-D18).

    A QR-only boleta has no XML and no readable name, so the Sheets row and BR-D16, BR-D17
    and BR-D18 alike show the issuer's RUC rather than ``None``.
    """
    if razon_social is None or razon_social == "":
        return f"RUC {ruc_emisor}"
    return razon_social


async def _complete(
    context: GoogleDeliverContext, invoice: _Invoice, values: dict[str, object], sinks: _Sinks
) -> None:
    """Close the delivery and, after the commit, delete the local files (R-9.7, BR-D16 to BR-D18).

    A flow with no Drive sink reports BR-D18, its row without a folder link (D144); otherwise
    the rule reports whether the PDF is there (BR-D16, BR-D17). The row and folder links go
    with the message as links, not in its text, and an empty one is left out (D194). The
    state change, the completion message and the photo-path clearing commit together; only
    once they have does the handler unlink the photo, PDF and XML files. A cancellation
    before the commit deletes nothing, and a ``StateMoved`` rolls the transaction back.
    """
    if sinks.drive is None:
        rule = RULE_ROW_ONLY
    else:
        rule = RULE_DONE_NO_PDF if invoice.files.pdf is None else RULE_DONE
    text = MESSAGES[rule].format(
        serie=values["serie"],
        numero=values["numero"],
        razon_social=values["razon_social"],
        total=values["total"],
    )
    text += invoice.xml_amounts
    kept = await _keep_chat_documents(context, invoice, values, sinks)
    buttons = [Button(id=button_id(invoice.job.invoice_id, DOCS_ACTION), title=BUTTON_DOCS)] if kept else []
    pairs = [(LINK_TITLE_ROW, values[LINK_ROW]), (LINK_TITLE_FOLDER, values.get(LINK_FOLDER, ""))]
    message = outbound(
        Addressee(invoice.head.origin_channel, invoice.head.profile_id),
        text,
        rule_id=rule,
        links=safe_links([(title, str(url)) for title, url in pairs if url]),
        buttons=buttons,
    )
    async with context.pool.connection() as conn, conn.transaction():
        await set_state(conn, invoice.job.invoice_id, DONE, rule_id=rule, expected=DELIVERING)
        await _settle_pending_row(conn, context, invoice)
        await queue_outbound(conn, message, invoice_id=invoice.job.invoice_id)
        # The invoice got past the delivery step, so its fixed template gap closes (R-11.9).
        await close_if_fixed(conn, invoice.job.invoice_id, TEMPLATE_INVALID, context.cfg.gaps.github.repo)
        photos = await take_photo_paths(conn, invoice.job.invoice_id)
    # shortcut: the PDF and XML rows keep their local_path pointing at the files deleted here;
    # no later flow A step reads them (R-9.7).
    documents = [path for path in (invoice.pdf_path, invoice.xml_path) if path is not None]
    for path in [*photos, *documents]:
        await asyncio.to_thread(path.unlink, missing_ok=True)


async def _settle_pending_row(
    conn: AsyncConnection[Any], context: GoogleDeliverContext, invoice: _Invoice
) -> None:
    """Clear the early row's record; one this delivery did not overwrite is released (BR-D30)."""
    invoice_id = invoice.job.invoice_id
    current = (natural_key(invoice.head.profile_id, invoice.reading), await load_flow(conn, invoice_id))
    await release_if_stale(conn, context.admins, context.cfg.flows, invoice_id, current)
    await set_pending_row(conn, invoice_id, None)


async def _keep_chat_documents(
    context: GoogleDeliverContext, invoice: _Invoice, values: dict[str, object], sinks: _Sinks
) -> bool:
    """Keep the kinds the flow lists in ``chat_documents`` and return whether any was kept (D206, BR-D24).

    The files are still on disk here: they are unlinked only after the DONE transaction. A
    failure is logged and never fails the delivery.
    """
    kinds = invoice.flow.chat_documents
    if not kinds:
        return False
    try:
        files = await asyncio.to_thread(_chat_files, invoice, values, sinks, kinds)
        return await asyncio.to_thread(keep_documents, context.data_dir, invoice.job.invoice_id, files) > 0
    except (OSError, ValueError) as exc:  # the error's text may hold a file name with a legal name
        logger.warning(
            "could not keep the chat documents of invoice %s (D206)",
            invoice.job.invoice_id,
            extra={"error": type(exc).__name__},
        )
        return False


def _chat_files(
    invoice: _Invoice, values: dict[str, object], sinks: _Sinks, kinds: Sequence[str]
) -> list[tuple[str, bytes]]:
    """Return the ``(name, bytes)`` of each listed kind the invoice has, named as on Drive (D206).

    A flow with no Drive sink has no Drive name, so the local file names are used.
    """
    base = None if sinks.drive is None else render(sinks.drive.filename, values)
    files: list[tuple[str, bytes]] = []
    if "photo" in kinds:
        for index, photo in enumerate(invoice.files.photos):
            name = photo.name if base is None else photo_file_name(base, index)
            files.append((name, photo.read_bytes()))
    for kind, path, data in (
        ("pdf", invoice.pdf_path, invoice.files.pdf),
        ("xml", invoice.xml_path, invoice.files.xml),
    ):
        if kind in kinds and path is not None and data is not None:
            files.append((path.name if base is None else f"{base}.{kind}", data))
    return files
