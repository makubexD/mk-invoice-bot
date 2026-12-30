"""Job handler that attaches a sender's uploads to a stuck invoice (S7.5, R-1.5).

:func:`make_attach_handler` builds the handler of the ``attach_upload`` job step. It acts
on a ``MANUAL_REQUIRED`` invoice (D101), and on a receipt still fetching that
was handed its digital PDF (D269): each linked PDF or XML the flow lets a sender
upload is downloaded, a PDF must carry a PDF header (BR-D15), an XML is checked like a
fetched one (R-5.6), and the kept files are stored with their media ref in one transaction. A
rejected upload is answered once and its media ref recorded, so a later job neither fetches
nor answers it again (D103). When every required document is present the invoice moves to
``DELIVERING`` with its deliver job; otherwise BR-D09 says what is still missing. A run that
stores nothing records its rejections and leaves the invoice in ``MANUAL_REQUIRED``.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import (
    Attachment,
    ChannelName,
    DownloadedMedia,
    MediaSource,
    MediaTransient,
    MediaUnusable,
)
from invoicebot.channels.media_limits import MediaRejected
from invoicebot.config.models import Config, Flow, MediaLimits
from invoicebot.extract.fields import Reading
from invoicebot.extract.ubl import XmlRejected, matches_invoice, parse_invoice_xml
from invoicebot.fetchers.base import is_pdf
from invoicebot.pipeline.fetch_exit import deliver_with_pdf
from invoicebot.pipeline.flow_docs import FlowResolver, as_configured, without_held_pdf
from invoicebot.pipeline.handlers import (
    RULE_MEDIA_REJECTED,
    TMP_DIRECTORY,
    media_rejected_text,
)
from invoicebot.pipeline.intake import UPLOAD_KINDS
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.pipeline.questions import RULE_MISSING_DOCS
from invoicebot.pipeline.steps import DELIVER_STEP
from invoicebot.queue.jobs import Job, enqueue
from invoicebot.queue.worker import Handler
from invoicebot.rules.messages_es import (
    MESSAGES,
    UPLOAD_XML_INVALID,
    UPLOAD_XML_MISMATCH,
    docs_desc,
)
from invoicebot.states import DELIVERING, FETCHING_DOCS, MANUAL_REQUIRED, WAITING_CAPTCHA
from invoicebot.store.db import Pool
from invoicebot.store.flow_b import FOLDED_PDF_KEY, SENT_PDF_DIGITAL, load_flow_data, merge_flow_data
from invoicebot.store.invoices import (
    FileRecord,
    InvoiceHead,
    StoredUpload,
    add_file,
    list_unattached_uploads,
    load_flow,
    load_invoice_head,
    load_reading,
    lock_invoice,
    missing_docs,
    record_upload_rejection,
    set_state,
)

logger = logging.getLogger(__name__)

#: BR-F09's reply when an uploaded XML is unsafe or invalid.
RULE_XML_INVALID = "BR-F09"
#: BR-F06's reply when an uploaded XML is not this invoice's.
RULE_XML_MISMATCH = "BR-F06"
#: BR-D15's reply when an uploaded PDF does not start with a PDF header.
RULE_PDF_INVALID = "BR-D15"
#: BR-E11's reply when an upload cannot be downloaded at all.
RULE_DOWNLOAD_FAILED = "BR-E11"
#: States that take an upload: the stuck one, and a receipt still fetching that was handed its PDF (D269).
_TAKES_UPLOADS = (MANUAL_REQUIRED, FETCHING_DOCS, WAITING_CAPTCHA)


@dataclass(frozen=True)
class _Inputs:
    """One invoice's attach inputs, shared by every decision branch."""

    job: Job
    cfg: Config
    head: InvoiceHead
    flow: Flow
    reading: Reading
    uploads: Sequence[StoredUpload]
    folded_ref: str | None
    serie: str
    numero: str


@dataclass(frozen=True)
class _Rejection:
    """A reply the sender gets for one upload that was not kept (D103)."""

    media_ref: str
    rule_id: str
    text: str


@dataclass(frozen=True)
class _Outcome:
    """The files one run keeps, the kinds they add and the replies it queues."""

    kept: tuple[FileRecord, ...]
    stored_kinds: tuple[str, ...]
    replies: tuple[_Rejection, ...]


def make_attach_handler(
    pool: Pool,
    cfg: Config,
    media: Mapping[str, MediaSource],
    data_dir: Path,
    limits: MediaLimits,
    flow_resolver: FlowResolver = as_configured,
) -> Handler:
    """Build the handler that attaches a stuck invoice's uploaded files (S7.5).

    ``media`` maps a channel name to the source that downloads its uploads; each upload's
    own message channel picks one, not the invoice's origin (D102, D165). An invoice
    outside ``MANUAL_REQUIRED`` and the fetching states is left untouched, and so is one whose linked
    uploads are all stored already, so a redelivered job writes nothing (D101). A receipt still
    fetching (D269) takes only the one PDF folded into it. A missing reading, flow or media source
    raises, so the queue retries the job.
    """

    async def handle(job: Job) -> None:
        async with pool.connection() as conn:
            head = await load_invoice_head(conn, job.invoice_id)
            if head is None or head.state not in _TAKES_UPLOADS:
                return
            uploads = await list_unattached_uploads(conn, job.invoice_id, UPLOAD_KINDS)
            if not uploads:
                return
            reading = await load_reading(conn, job.invoice_id)
            folded = (await load_flow_data(conn, job.invoice_id)).get(FOLDED_PDF_KEY)
            flow_name = await load_flow(conn, job.invoice_id)
            configured = None if flow_name is None else cfg.flows.get(flow_name)
            flow = (
                None
                if configured is None or flow_name is None
                else await without_held_pdf(
                    conn, job.invoice_id, await flow_resolver(conn, flow_name, configured)
                )
            )
        if reading is None:
            raise RuntimeError(f"invoice {job.invoice_id} has no reading")
        if flow_name is None:
            raise RuntimeError(f"invoice {job.invoice_id} was not routed")
        if flow is None:
            raise RuntimeError(f"invoice {job.invoice_id} has unknown flow {flow_name!r}")
        serie, numero = _serie_numero(reading, job.invoice_id)
        inputs = _Inputs(
            job=job,
            cfg=cfg,
            head=head,
            flow=flow,
            reading=reading,
            uploads=uploads,
            folded_ref=folded if isinstance(folded, str) else None,
            serie=serie,
            numero=numero,
        )
        out_dir = data_dir / TMP_DIRECTORY / str(job.invoice_id) / f"{job.id}-{uuid.uuid4().hex}"
        committed = False
        try:
            outcome = await _collect(inputs, media, out_dir, limits)
            async with pool.connection() as conn, conn.transaction():
                stored = await _commit(conn, inputs, outcome)
                committed = True
        except BaseException:
            # R-9.2: a run that did not commit leaves no partial files behind; a committed run keeps them.
            if not committed:
                shutil.rmtree(out_dir, ignore_errors=True)
            raise
        if not stored:
            shutil.rmtree(out_dir, ignore_errors=True)

    return handle


async def _collect(
    inputs: _Inputs,
    media: Mapping[str, MediaSource],
    out_dir: Path,
    limits: MediaLimits,
) -> _Outcome:
    """Download each allowed upload and keep the ones that pass its checks (R-1.5, R-5.6, BR-D15)."""
    kept: list[FileRecord] = []
    stored_kinds: list[str] = []
    replies: list[_Rejection] = []
    for stored in inputs.uploads:
        upload = stored.attachment
        if inputs.head.state != MANUAL_REQUIRED and upload.media_ref != inputs.folded_ref:
            continue  # a receipt still fetching takes only the PDF folded into it (D269)
        if upload.kind not in inputs.flow.manual_uploads:
            logger.debug(
                "upload kind not allowed",
                extra={"invoice_id": inputs.job.invoice_id, "kind": upload.kind},
            )
            continue
        downloaded = await _download(
            media,
            stored.channel,
            upload,
            out_dir,
            limits,
            inputs.job.invoice_id,
        )
        if isinstance(downloaded, _Rejection):
            replies.append(downloaded)
            continue
        rejection = await _rejection(downloaded, upload, inputs)
        if rejection is not None:
            _discard(downloaded)
            replies.append(rejection)
            continue
        kept.append(
            FileRecord(
                kind=upload.kind,
                local_path=str(downloaded.path),
                remote_ref=upload.media_ref,
                sha256=downloaded.sha256,
                size=downloaded.size,
            )
        )
        stored_kinds.append(upload.kind)
    return _Outcome(kept=tuple(kept), stored_kinds=tuple(stored_kinds), replies=tuple(replies))


async def _download(
    media: Mapping[str, MediaSource],
    channel: ChannelName,
    upload: Attachment,
    out_dir: Path,
    limits: MediaLimits,
    invoice_id: int,
) -> DownloadedMedia | _Rejection:
    """Download one upload; a file the media checks refuse is answered with BR-E07 (R-1.11).

    An ill-formed or unusable media ref is logged and answered with BR-E11.

    A channel with no registered source raises ``LookupError``; the queue retries the job
    and parks it after ``MAX_ATTEMPTS`` (BR-S03).
    """
    source = media.get(channel)
    if source is None:
        raise LookupError(f"no media source for channel {channel!r}")
    try:
        return await source.download(upload.media_ref, upload.kind, out_dir, limits)
    except MediaRejected as rejected:
        text = media_rejected_text(rejected.reason, limits)
        return _Rejection(upload.media_ref, RULE_MEDIA_REJECTED, text)
    except ValueError as rejected:
        logger.warning(
            "upload skipped",
            extra={"invoice_id": invoice_id, "reason": str(rejected)},
        )
        return _download_failed(upload)
    except MediaTransient:
        raise  # the queue retries the job; a skip would lose the upload
    except MediaUnusable as unusable:
        logger.warning(
            "upload skipped",
            extra={"invoice_id": invoice_id, "type": type(unusable.__cause__ or unusable).__name__},
        )
        return _download_failed(upload)


def _download_failed(upload: Attachment) -> _Rejection:
    """The reply for an upload no retry can download (BR-E11)."""
    return _Rejection(upload.media_ref, RULE_DOWNLOAD_FAILED, MESSAGES[RULE_DOWNLOAD_FAILED])


async def _rejection(media: DownloadedMedia, upload: Attachment, inputs: _Inputs) -> _Rejection | None:
    """Return the reply for an upload that is not kept, or None (BR-F06, BR-F09, BR-D15)."""
    if upload.kind == "xml":
        return await _xml_rejection(media, upload, inputs)
    if upload.kind == "pdf":
        return await _pdf_rejection(media, upload)
    return None


async def _pdf_rejection(media: DownloadedMedia, upload: Attachment) -> _Rejection | None:
    """Return the reply for a PDF without a PDF header, or None (BR-D15)."""
    data = await asyncio.to_thread(media.path.read_bytes)
    if is_pdf(data):
        return None
    return _Rejection(upload.media_ref, RULE_PDF_INVALID, MESSAGES["BR-D15"])


async def _xml_rejection(media: DownloadedMedia, upload: Attachment, inputs: _Inputs) -> _Rejection | None:
    """Return the reply for an XML that is unsafe or not this invoice's, or None (BR-F06, BR-F09)."""
    try:
        xml = parse_invoice_xml(await asyncio.to_thread(media.path.read_bytes))
    except XmlRejected:
        return _Rejection(upload.media_ref, RULE_XML_INVALID, UPLOAD_XML_INVALID)
    if matches_invoice(xml, inputs.reading):
        return None
    return _Rejection(
        upload.media_ref,
        RULE_XML_MISMATCH,
        UPLOAD_XML_MISMATCH.format(serie=inputs.serie, numero=inputs.numero),
    )


async def _commit(conn: AsyncConnection[Any], inputs: _Inputs, outcome: _Outcome) -> bool:
    """Store the kept files and record each rejection in the caller's transaction.

    Returns whether it stored any file. The state is re-read first, so a run whose invoice
    moved on writes nothing (D95). A run that stored no file records its rejections and
    returns without the missing-docs check or the move to ``DELIVERING`` (D103).
    """
    await lock_invoice(conn, inputs.job.invoice_id)  # a fetch job's commit finishes first (D269)
    head = await load_invoice_head(conn, inputs.job.invoice_id)
    if head is None or head.state not in _TAKES_UPLOADS:
        return False
    addressee = Addressee(inputs.head.origin_channel, inputs.head.profile_id)
    told_download_failed = False
    for rejection in outcome.replies:
        recorded = await record_upload_rejection(
            conn, inputs.job.invoice_id, rejection.media_ref, rejection.rule_id
        )
        if not recorded:
            continue  # an overlapping run already answered this upload (D103)
        failed = rejection.rule_id == RULE_DOWNLOAD_FAILED
        if failed and told_download_failed:
            continue  # BR-E11 names no file, so one covers every failed one
        told_download_failed = told_download_failed or failed
        await queue_message(
            conn,
            addressee,
            # BR-E11 is a notice: tied to the invoice it would pose as its newest question.
            invoice_id=None if failed else inputs.job.invoice_id,
            rule_id=rejection.rule_id,
            text=rejection.text,
        )
    if not await _store_kept(conn, inputs, head.state, outcome):
        return False
    missing = await missing_docs(conn, inputs.job.invoice_id, inputs.flow.required_docs)
    if head.state != MANUAL_REQUIRED:
        await _settle_fetching(conn, inputs, head.state, missing)
    elif not missing:
        await set_state(conn, inputs.job.invoice_id, DELIVERING, expected=MANUAL_REQUIRED)
        await enqueue(conn, inputs.job.invoice_id, DELIVER_STEP)
    else:
        await _reply_missing(conn, inputs, outcome, missing, addressee)
    return True


async def _store_kept(conn: AsyncConnection[Any], inputs: _Inputs, state: str, outcome: _Outcome) -> bool:
    """Store the kept files and return whether any was stored (D269).

    A receipt that is not ``MANUAL_REQUIRED`` takes only the PDF folded into it, whatever state the
    run started with; once that PDF is stored the receipt holds the sender's digital PDF (D261).
    """
    kept = outcome.kept
    if state != MANUAL_REQUIRED:
        kept = tuple(record for record in kept if record.remote_ref == inputs.folded_ref)
    for record in kept:
        await add_file(conn, inputs.job.invoice_id, record)
    if any(record.remote_ref == inputs.folded_ref for record in kept):
        await merge_flow_data(conn, inputs.job.invoice_id, {SENT_PDF_DIGITAL: True})
    return bool(kept)


async def _settle_fetching(
    conn: AsyncConnection[Any], inputs: _Inputs, state: str, missing: Sequence[str]
) -> None:
    """Move a receipt that was still fetching on, now that the sender's digital PDF is stored (D269).

    With nothing missing it goes to ``DELIVERING``; with the XML still missing it stays as it is, a
    captcha ask included, and nothing is said: the round goes on for the XML alone.
    """
    if not missing:
        await deliver_with_pdf(conn, inputs.cfg, inputs.job.invoice_id, expected=state)


async def _reply_missing(
    conn: AsyncConnection[Any],
    inputs: _Inputs,
    outcome: _Outcome,
    missing: Sequence[str],
    addressee: Addressee,
) -> None:
    """Queue BR-D09 naming what arrived and what is still missing (BR-D09)."""
    text = MESSAGES[RULE_MISSING_DOCS].format(
        received_desc=docs_desc(outcome.stored_kinds),
        missing_desc=docs_desc(missing),
        serie=inputs.serie,
        numero=inputs.numero,
    )
    await queue_message(
        conn,
        addressee,
        invoice_id=inputs.job.invoice_id,
        rule_id=RULE_MISSING_DOCS,
        text=text,
    )


def _serie_numero(reading: Reading, invoice_id: int) -> tuple[str, str]:
    """Return the invoice's serie and numero, raising when the reading lacks one."""
    serie = reading.value("serie")
    numero = reading.value("numero")
    if serie is None or numero is None:
        raise RuntimeError(f"invoice {invoice_id} lacks its serie or numero")
    return serie, numero


def _discard(media: DownloadedMedia) -> None:
    """Remove a rejected upload's file and the directory the download made for it."""
    shutil.rmtree(media.path.parent, ignore_errors=True)
