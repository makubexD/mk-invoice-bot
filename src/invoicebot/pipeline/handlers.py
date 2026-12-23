"""Job handlers of the pipeline: download an invoice's media (R-1.4, R-1.11).

:func:`make_download_handler` builds the handler of the ``download_media`` job
step with its pool, one media source per channel, data directory and media
limits injected. The download itself runs with no transaction open; only its
outcome is recorded, in one transaction, so the state change and the outbox
message (or the file row and its ``extract`` job) commit together.
"""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from psycopg import AsyncConnection

from invoicebot.channels.base import Attachment, AttachmentKind, InboundMessage, MediaSource
from invoicebot.channels.media_limits import MediaRejected, RejectionReason
from invoicebot.config.models import MediaLimits, MediaMaxBytes
from invoicebot.pipeline.learning import keep_photo
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.pipeline.steps import EXTRACT_STEP as EXTRACT_STEP
from invoicebot.queue.jobs import Job, enqueue
from invoicebot.queue.worker import Handler
from invoicebot.rules.messages_es import MESSAGES, REJECTION_DESC
from invoicebot.states import CANCELLED
from invoicebot.store.db import Pool
from invoicebot.store.invoices import FileRecord, add_file, has_file, set_state

#: Rule that cancels media over a cap or of an unsupported type (BR-E07).
RULE_MEDIA_REJECTED = "BR-E07"
#: Bytes in a megabyte, for BR-E07's photo and PDF caps.
MEGABYTE = 1024 * 1024
TMP_DIRECTORY = "tmp"

#: Why a file is refused: the media checks' reasons plus a PDF over the page cap (D122).
type RejectReason = RejectionReason | Literal["too_many_pages"]


@dataclass(frozen=True)
class MediaRejection:
    """A file the pipeline refuses with BR-E07, and who to tell why (R-1.11, BR-E07)."""

    invoice_id: int
    addressee: Addressee
    kind: AttachmentKind
    reason: RejectReason
    limits: MediaLimits
    #: The state the invoice must still be in, or None to cancel it whatever its state (D95).
    expected: str | None = None


def make_download_handler(
    pool: Pool,
    sources: Mapping[str, MediaSource],
    data_dir: Path,
    limits: MediaLimits,
) -> Handler:
    """Build the handler that downloads an invoice's first attachment (R-1.4).

    ``sources`` maps a channel name to the source that downloads its media, and
    the channel of the invoice's message picks one; a channel with no source raises
    ``LookupError``. A successful download stores a ``files`` row, enqueues the
    ``extract`` step in the same transaction and leaves the invoice in
    ``RECEIVED``; an invoice that already has a file is left untouched, so a
    retried job neither downloads nor enqueues it twice. ``MediaRejected``
    cancels the invoice with BR-E07 and replies to the sender; the handler
    returns normally, so the job completes rather than retrying. Any other
    exception propagates for the queue to retry. A photo is also copied into the
    invoice's learning folder; a failed copy does not fail the download (R-2.16).
    """

    async def handle(job: Job) -> None:
        async with pool.connection() as conn:
            if await has_file(conn, job.invoice_id):
                return
        msg = await _load_message(pool, job.invoice_id)
        source = sources.get(msg.channel)
        if source is None:
            raise LookupError(f"no media source for channel {msg.channel}")
        attachment = _first_attachment(msg)
        try:
            media = await source.download(
                attachment.media_ref,
                attachment.kind,
                data_dir / TMP_DIRECTORY,
                limits,
            )
        except MediaRejected as rejected:
            await reject_media(
                pool,
                MediaRejection(
                    job.invoice_id,
                    Addressee(msg.channel, msg.profile_id),
                    attachment.kind,
                    rejected.reason,
                    limits,
                ),
            )
            return
        if attachment.kind == "photo":
            await asyncio.to_thread(keep_photo, data_dir, job.invoice_id, media.path)
        record = FileRecord(
            kind=attachment.kind,
            local_path=str(media.path),
            remote_ref=attachment.media_ref,
            sha256=media.sha256,
            size=media.size,
        )
        async with pool.connection() as conn, conn.transaction():
            await add_file(conn, job.invoice_id, record)
            await enqueue(conn, job.invoice_id, EXTRACT_STEP)

    return handle


async def _load_message(pool: Pool, invoice_id: int) -> InboundMessage:
    """Read the oldest linked message that carries the invoice's document (R-1.5, R-S12)."""
    async with pool.connection() as conn, conn.transaction():
        msg = await document_message(conn, invoice_id)
    if msg is None:
        raise RuntimeError(f"invoice {invoice_id} has no message with a photo or PDF")
    return msg


async def document_message(conn: AsyncConnection[Any], invoice_id: int) -> InboundMessage | None:
    """Return the oldest message linked to ``invoice_id`` whose attachment is a photo or PDF, or None.

    A key invoice starts from a text, so its document is a PDF sent later (R-S12). An XML never
    is the document.
    """
    cur = await conn.execute(
        """
        SELECT payload_json
        FROM messages
        WHERE invoice_id = %s
          AND payload_json->'attachments'->0->>'kind' IN ('photo', 'pdf')
        ORDER BY received_at, external_id
        LIMIT 1
        """,
        (invoice_id,),
    )
    row = await cur.fetchone()
    return None if row is None else InboundMessage.model_validate(row[0])


def _first_attachment(msg: InboundMessage) -> Attachment:
    """Return the message's first attachment, raising when it has none."""
    if not msg.attachments:
        raise RuntimeError(f"invoice message {msg.external_id} has no attachment")
    return msg.attachments[0]


async def reject_media(pool: Pool, rejection: MediaRejection) -> None:
    """Cancel the invoice with BR-E07 and tell its sender why (R-1.11, BR-E07).

    Shared by the download step, which refuses an oversized or malformed file, and the
    extract step, which refuses a PDF over the page cap (D122). With ``expected`` set, an
    invoice moved on by ``/cancelar`` raises :class:`StateMoved` and nothing is stored.
    """
    text = media_rejected_text(rejection.reason, rejection.limits)
    async with pool.connection() as conn, conn.transaction():
        await set_state(
            conn,
            rejection.invoice_id,
            CANCELLED,
            rule_id=RULE_MEDIA_REJECTED,
            expected=rejection.expected,
        )
        await queue_message(
            conn,
            rejection.addressee,
            invoice_id=rejection.invoice_id,
            rule_id=RULE_MEDIA_REJECTED,
            text=text,
        )


def media_rejected_text(reason: RejectReason, limits: MediaLimits) -> str:
    """Return BR-E07 for ``reason``, with the caps of ``limits`` (R-1.11)."""
    return refusal_text(_reason_desc(reason, limits), limits.max_bytes)


def refusal_text(reason_desc: str, max_bytes: MediaMaxBytes) -> str:
    """Return BR-E07 saying ``reason_desc``, with the photo and PDF caps (R-1.11)."""
    return MESSAGES[RULE_MEDIA_REJECTED].format(
        reason_desc=reason_desc,
        image_mb=max_bytes.image // MEGABYTE,
        pdf_mb=max_bytes.pdf // MEGABYTE,
    )


def _reason_desc(reason: RejectReason, limits: MediaLimits) -> str:
    """Return BR-E07's reason text, naming the page cap when that is the reason (D122)."""
    return REJECTION_DESC[reason].format(max_pages=limits.max_pdf_pages)
