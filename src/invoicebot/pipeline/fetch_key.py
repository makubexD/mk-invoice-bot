"""Start an invoice from a typed document key: the invoice, its reading and the ``fetch_key`` job (R-S10).

The sender typed RUC, series and number, so there is no photo to read. The key becomes a reading
whose fields all come from ``clave``, and the natural key is claimed at once, so a document the
profile already holds is a duplicate before anything is fetched (BR-E04). This module depends on
``store``, ``queue`` and the pipeline's reply helpers, never on ``api`` or ``events``.

The ``fetch_key`` handler gets the PDF through the SUNAT port and never pays for it twice (R-S11, E-D055):
what the port returns is kept on disk before anything else can fail, and a rerun reads it back.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any, Final, Literal
from zoneinfo import ZoneInfo

import psycopg
from psycopg import AsyncConnection, Rollback

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.channels.buttons import button_id, command_button_id
from invoicebot.channels.media_limits import DIRECTORY_MODE
from invoicebot.config.models import MediaMaxBytes
from invoicebot.extract.fields import Field, Reading
from invoicebot.fetchers.base import is_pdf
from invoicebot.fetchers.perunio import FILE_MODE, keep_paid, keep_paid_through_cancel, load_paid, paid_dir
from invoicebot.logging import error_where
from invoicebot.pipeline.handlers import TMP_DIRECTORY
from invoicebot.pipeline.key_data import KEY_DATA, REMOTE_REF_PREFIX, awaiting_key, key_of
from invoicebot.pipeline.orphan_row import queue_row_check
from invoicebot.pipeline.outgoing import Addressee, queue_message, queue_stale
from invoicebot.pipeline.questions import RULE_DOCS_NEEDED, RULE_REPROCESS, STATUS_ACTION
from invoicebot.pipeline.route import NATURAL_KEY_FIELDS, RULE_DUPLICATE, natural_key
from invoicebot.pipeline.steps import DOWNLOAD_STEP, EXTRACT_STEP, FETCH_KEY_STEP
from invoicebot.pipeline.summary import issuer_desc
from invoicebot.pipeline.teach import RULE_DONT_KNOW, RULE_SENDER_REJECTED
from invoicebot.queue import outbox
from invoicebot.queue.jobs import Job, enqueue, is_superseded
from invoicebot.queue.worker import Handler
from invoicebot.rules.messages_es import (
    BUTTON_FIX,
    BUTTON_RETRY,
    BUTTON_SEND_PDF,
    BUTTON_STATUS,
    BUTTON_VOID,
    KEY_BAD_PDF_LINE,
    KEY_BLOCKED_LINE,
    KEY_DOWNLOADS_OFF_LINE,
    KEY_GAVE_UP_LINE,
    KEY_MAY_HAVE_BILLED_LINE,
    KEY_NOT_DOWNLOADABLE_LINE,
    MESSAGES,
    REPROCESS_STARTED,
    TIPO_NAME,
    UNTIL_TODAY,
    UNTIL_TOMORROW,
)
from invoicebot.states import CANCELLED, FAILED, MANUAL_REQUIRED, RECEIVED, StateMoved
from invoicebot.store.db import Pool
from invoicebot.store.flow_b import load_flow_data, merge_flow_data
from invoicebot.store.invoices import (
    Duplicate,
    FileRecord,
    add_file,
    claim_natural_key,
    clear_sunat_status,
    count_invoices_due,
    create_invoice,
    has_file,
    load_invoice_head,
    load_reading,
    lock_invoice,
    save_reading,
    set_state,
)
from invoicebot.store.messages import link_message_to_invoice, list_open_invoices
from invoicebot.sunat.key_text import KeyText
from invoicebot.sunat.port import (
    DocFile,
    DocKey,
    SunatBlocked,
    SunatDownloadsOff,
    SunatInvalid,
    SunatNotDownloadable,
    SunatNotFound,
    SunatPort,
    SunatPortError,
    SunatUnavailable,
    doc_key_text,
)

logger = logging.getLogger(__name__)

#: BR-S01: the sender already has ``max_queued`` invoices with a job due now.
RULE_BACK_PRESSURE: Final = "BR-S01"
#: BR-K01: the key was taken and the document is being looked up.
RULE_KEY_RECEIVED: Final = "BR-K01"
#: BR-K05: the key's document could not be had, and the person decides what next.
RULE_KEY_FAILED: Final = "BR-K05"
#: BR-K04: Perunio does not answer, and the fetch is tried again by itself.
RULE_KEY_WAITING: Final = "BR-K04"
#: BR-K03: SUNAT has no such document, and the person is asked whether the key is right.
RULE_KEY_NOT_FOUND: Final = "BR-K03"
#: The prefix of this flow's button ids, ``k<invoice id>:<action>``. It never starts ``k_``, the ERP's.
KEY_BUTTON_PREFIX: Final = "k"
KEY_ACTION_FIX: Final = "fix"
KEY_ACTION_PDF: Final = "pdf"
KEY_ACTION_RETRY: Final = "retry"
_KEY_ACTIONS: Final = frozenset({KEY_ACTION_FIX, KEY_ACTION_PDF, KEY_ACTION_RETRY})
SECONDS_PER_MINUTE: Final = 60
#: BR-S09: the sender's PDF was taken and is being read.
RULE_PDF_TAKEN: Final = "BR-S09"
#: The rules whose text asks the sender for a PDF; only BR-F13 names a key invoice (R-S12).
_PDF_ASKS: Final = (RULE_DOCS_NEEDED, RULE_DONT_KNOW, RULE_SENDER_REJECTED)
#: The attachment kind of the PDF a sender sends in place of the fetch.
_PDF_ATTACHMENT: Final = "pdf"
#: BR-K06: the sender is asked for the corrected key.
RULE_KEY_FIX: Final = "BR-K06"
_KEY_PRESS: Final = re.compile(rf"{KEY_BUTTON_PREFIX}([0-9]{{1,9}}):([a-z]+)")
#: The folder, inside the invoice's tmp folder, that holds the PDF a typed key fetched.
CLAVE_DIRECTORY: Final = "clave"
#: The only kind a key fetch asks for.
_PDF_KINDS: Final = frozenset({"pdf"})
#: The reading's confidence for a field the owner typed.
TYPED_CONFIDENCE: Final = 1.0


@dataclass(frozen=True)
class KeyStart:
    """What starting a key fetch did: ``invoice_id`` is None unless an invoice was created."""

    status: Literal["queued", "duplicate", "back_pressure"]
    invoice_id: int | None


async def start_key_fetch(
    conn: AsyncConnection[Any], msg: InboundMessage, key: KeyText, max_queued: int, timezone: str
) -> KeyStart:
    """Create the invoice for ``key`` and queue its fetch, in the caller's transaction (R-S10).

    A full queue answers BR-S01 and creates nothing. A key a live invoice of the profile holds
    answers BR-E04 and leaves no invoice behind: the creation is rolled back with a savepoint.
    """
    addressee = Addressee(msg.channel, msg.profile_id)
    active = await count_invoices_due(conn, msg.profile_id)
    if active >= max_queued:
        text = MESSAGES[RULE_BACK_PRESSURE].format(n=active)
        await queue_message(conn, addressee, text, rule_id=RULE_BACK_PRESSURE)
        return KeyStart("back_pressure", None)
    reading = _reading(key)
    holder: Duplicate | None = None
    invoice_id = 0
    async with conn.transaction():  # a savepoint inside the caller's transaction
        invoice_id = await create_invoice(conn, msg.profile_id, msg.channel)
        claimed = natural_key(msg.profile_id, reading)
        holder = None if claimed is None else await claim_natural_key(conn, invoice_id, claimed)
        if holder is not None:
            raise Rollback  # nothing is created for a document already held
    if holder is not None:
        await _answer_duplicate(conn, addressee, holder.invoice_id, holder.created_at, reading, timezone)
        return KeyStart("duplicate", holder.invoice_id)
    await save_reading(conn, invoice_id, reading)
    await merge_flow_data(
        conn,
        invoice_id,
        {
            KEY_DATA: {
                "ruc": key.ruc,
                "tipo": key.tipo,
                "serie": key.serie,
                "numero": key.numero,
                "retry_until": None,
                "fixing": False,
                "blocked": None,
            }
        },
    )
    await link_message_to_invoice(conn, msg.channel, msg.external_id, invoice_id)
    await enqueue(conn, invoice_id, FETCH_KEY_STEP)
    text = MESSAGES[RULE_KEY_RECEIVED].format(
        tipo_name=TIPO_NAME[key.tipo], serie=key.serie, numero=key.numero, ruc=key.ruc, id=invoice_id
    )
    await queue_message(conn, addressee, text, invoice_id=invoice_id, rule_id=RULE_KEY_RECEIVED)
    return KeyStart("queued", invoice_id)


def _reading(key: KeyText) -> Reading:
    """Return the reading the key spells: four ``clave`` fields, canonical as an edit stores them."""
    numero = key.numero.lstrip("0") or "0"
    typed = {"ruc_emisor": key.ruc, "tipo": key.tipo, "serie": key.serie.upper(), "numero": numero}
    fields = {name: Field(typed[name], "clave", TYPED_CONFIDENCE) for name in NATURAL_KEY_FIELDS}
    return Reading(fields, None)


async def _answer_duplicate(
    conn: AsyncConnection[Any],
    addressee: Addressee,
    holder_id: int,
    arrived: datetime,
    reading: Reading,
    timezone: str,
) -> None:
    """Tell the sender the holder already has this document (BR-E04), as the route step does."""
    held = await load_reading(conn, holder_id) or reading
    text = MESSAGES[RULE_DUPLICATE].format(
        created_at=arrived.astimezone(ZoneInfo(timezone)),
        id=holder_id,
        issuer=issuer_desc(held),
        total=held.value("total") or "",
    )
    status = Button(id=button_id(holder_id, STATUS_ACTION), title=BUTTON_STATUS.format(id=holder_id))
    await queue_message(conn, addressee, text, rule_id=RULE_DUPLICATE, buttons=[status])


@dataclass(frozen=True)
class KeyRetry:
    """When a key fetch that Perunio does not answer is asked again, and the time it gives up (R-S12)."""

    minutes: int = 30
    until: time = time(18, 0)


@dataclass(frozen=True)
class KeyFetchSetup:
    """What the ``fetch_key`` handler needs: the port, where files go, the PDF cap and the retry policy."""

    port: SunatPort
    data_dir: Path
    max_bytes: MediaMaxBytes
    retry: KeyRetry
    timezone: str


def make_fetch_key_handler(pool: Pool, setup: KeyFetchSetup) -> Handler:
    """Build the handler of the ``fetch_key`` step: the PDF of the key's document, paid for once (R-S11).

    A job that is superseded, or whose fetch is over (see :func:`_still_fetching`), does nothing,
    and one whose fetch ends while the port answers changes nothing. A paid PDF is kept before
    anything else can fail, so a job the queue retries reads it back instead of calling the port
    again. A failure that leaves no kept PDF ends with BR-K05 rather than a retry that would pay twice.
    """

    async def handle(job: Job) -> None:
        try:
            await _fetch(pool, setup, job)
        except StateMoved:
            return  # the invoice moved on while the PDF was fetched: the job is done (D95)

    return handle


async def final_failure(conn: AsyncConnection[Any], invoice_id: int, line: str) -> None:
    """Park the invoice in ``MANUAL_REQUIRED`` and tell the sender BR-K05 with the one ``line`` tried.

    Raises ``StateMoved`` when the invoice is no longer ``RECEIVED``. The caller owns the transaction.
    """
    await set_state(conn, invoice_id, MANUAL_REQUIRED, rule_id=RULE_KEY_FAILED, expected=RECEIVED)
    key = await key_of(conn, invoice_id)
    head = await load_invoice_head(conn, invoice_id)
    if key is None or head is None:
        raise RuntimeError(f"invoice {invoice_id} has no key to report on")
    text = MESSAGES[RULE_KEY_FAILED].format(
        id=invoice_id, serie=key.serie, numero=key.numero, ruc=key.ruc, tried=line
    )
    buttons = [_key_button(invoice_id, KEY_ACTION_RETRY, BUTTON_RETRY), *_pdf_and_void(invoice_id)]
    await queue_message(
        conn,
        Addressee(head.origin_channel, head.profile_id),
        text,
        invoice_id=invoice_id,
        rule_id=RULE_KEY_FAILED,
        buttons=buttons,
    )


def key_button_id(invoice_id: int, action: str) -> str:
    """Return the id of a key flow button: ``k<invoice id>:<action>``, never readable as a ``k_`` id."""
    return f"{KEY_BUTTON_PREFIX}{invoice_id}:{action}"


def _key_button(invoice_id: int, action: str, title: str) -> Button:
    return Button(id=key_button_id(invoice_id, action), title=title)


def _pdf_and_void(invoice_id: int) -> list[Button]:
    """Return the two buttons every key failure offers: send the PDF, or cancel."""
    return [
        _key_button(invoice_id, KEY_ACTION_PDF, BUTTON_SEND_PDF),
        Button(id=command_button_id("cancelar", str(invoice_id)), title=BUTTON_VOID),
    ]


async def _not_found(conn: AsyncConnection[Any], invoice_id: int) -> None:
    """Park the invoice and ask the sender whether the key is right (BR-K03, R-S12)."""
    await set_state(conn, invoice_id, MANUAL_REQUIRED, rule_id=RULE_KEY_NOT_FOUND, expected=RECEIVED)
    key = await key_of(conn, invoice_id)
    head = await load_invoice_head(conn, invoice_id)
    if key is None or head is None:
        raise RuntimeError(f"invoice {invoice_id} has no key to report on")
    text = MESSAGES[RULE_KEY_NOT_FOUND].format(
        tipo_name=TIPO_NAME[key.tipo], serie=key.serie, numero=key.numero, ruc=key.ruc
    )
    await queue_message(
        conn,
        Addressee(head.origin_channel, head.profile_id),
        text,
        invoice_id=invoice_id,
        rule_id=RULE_KEY_NOT_FOUND,
        buttons=[_key_button(invoice_id, KEY_ACTION_FIX, BUTTON_FIX), *_pdf_and_void(invoice_id)],
    )


async def _end_with(pool: Pool, setup: KeyFetchSetup, invoice_id: int, err: SunatPortError) -> bool:
    """End the fetch with the outcome ``err`` calls for; return False when it calls for none."""
    async with pool.connection() as conn, conn.transaction():
        if not await _still_fetching(conn, invoice_id):
            return True
        if isinstance(err, SunatNotFound | SunatInvalid):
            await _not_found(conn, invoice_id)
        elif isinstance(err, SunatNotDownloadable):
            off = isinstance(err, SunatDownloadsOff)
            await final_failure(
                conn, invoice_id, KEY_DOWNLOADS_OFF_LINE if off else KEY_NOT_DOWNLOADABLE_LINE
            )
        elif isinstance(err, SunatBlocked):
            await final_failure(conn, invoice_id, KEY_BLOCKED_LINE)
            entry = (await load_flow_data(conn, invoice_id)).get(KEY_DATA)
            await merge_flow_data(conn, invoice_id, {KEY_DATA: {**(entry or {}), "blocked": err.kind}})
        elif isinstance(err, SunatUnavailable) and err.may_have_billed:
            await final_failure(conn, invoice_id, KEY_MAY_HAVE_BILLED_LINE)
        elif isinstance(err, SunatUnavailable):
            await _wait_and_retry(conn, setup, invoice_id, err)
        else:
            return False
    return True


async def _wait_and_retry(
    conn: AsyncConnection[Any], setup: KeyFetchSetup, invoice_id: int, err: SunatUnavailable
) -> None:
    """Ask again later while Perunio does not answer, and give up at the deadline (BR-K04, R-S12).

    The first time stores the deadline and tells the sender. Every time, at or past the deadline the
    fetch ends with BR-K05; before it, the next ``fetch_key`` job is queued, never later than the deadline.
    """
    cur = await conn.execute("SELECT now()")
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("SELECT now() yielded no row")
    now: datetime = row[0]
    zone = ZoneInfo(setup.timezone)
    entry = dict((await load_flow_data(conn, invoice_id)).get(KEY_DATA) or {})
    stored = entry.get("retry_until")
    deadline = datetime.fromisoformat(stored) if stored else _first_deadline(now, setup.retry, zone)
    until = (
        UNTIL_TOMORROW if deadline.astimezone(zone).date() > now.astimezone(zone).date() else UNTIL_TODAY
    ).format(hhmm=f"{deadline.astimezone(zone):%H:%M}")
    if now >= deadline:
        await final_failure(conn, invoice_id, KEY_GAVE_UP_LINE.format(until=until))
        return
    if stored is None:
        await merge_flow_data(conn, invoice_id, {KEY_DATA: {**entry, "retry_until": deadline.isoformat()}})
        head = await load_invoice_head(conn, invoice_id)
        if head is None:
            raise RuntimeError(f"invoice {invoice_id} vanished")
        await queue_message(
            conn,
            Addressee(head.origin_channel, head.profile_id),
            MESSAGES[RULE_KEY_WAITING].format(minutes=setup.retry.minutes, until=until),
            invoice_id=invoice_id,
            rule_id=RULE_KEY_WAITING,
        )
    wait = timedelta(seconds=max(setup.retry.minutes * SECONDS_PER_MINUTE, err.retry_after or 0))
    await enqueue(conn, invoice_id, FETCH_KEY_STEP, run_after=min(now + wait, deadline))


def _first_deadline(now: datetime, retry: KeyRetry, zone: ZoneInfo) -> datetime:
    """Return tomorrow's ``retry.until`` in ``zone``, counting today by the local date of ``now``."""
    tomorrow = now.astimezone(zone).date() + timedelta(days=1)
    return datetime.combine(tomorrow, retry.until, tzinfo=zone)


async def _fetch(pool: Pool, setup: KeyFetchSetup, job: Job) -> None:
    """Run one ``fetch_key`` job: find the key, get the PDF once, store it, or end with the port's error."""
    try:
        await _fetch_and_store(pool, setup, job)
    except SunatPortError as err:
        if not await _end_with(pool, setup, job.invoice_id, err):
            raise


async def _fetch_and_store(pool: Pool, setup: KeyFetchSetup, job: Job) -> None:
    """Get the PDF of the job's key, paying once, and file it; a port error propagates."""
    async with pool.connection() as conn, conn.transaction():
        key = await _waiting_key(conn, job)
    if key is None:
        return
    doc = key.doc_key()
    where = {"invoice_id": str(job.invoice_id), "job": str(job.id)}
    invoice_dir = setup.data_dir / TMP_DIRECTORY / str(job.invoice_id)
    files, kept = await _paid_files(pool, setup, job.invoice_id, doc, where)
    pdf = next((file for file in files if file.kind == "pdf"), None)
    if pdf is None or not is_pdf(pdf.content) or len(pdf.content) > setup.max_bytes.pdf:
        await _give_up(pool, job.invoice_id)
        return
    try:
        await _store_pdf(pool, job.invoice_id, invoice_dir, doc, pdf)
    except (OSError, psycopg.Error) as err:
        if kept:
            raise  # the queue's retry reads the kept PDF back: no second charge
        logger.error(
            "fetch_key: storing a paid PDF that was not kept failed: %s at %s (invoice %s, job %s)",
            type(err).__name__,
            error_where(err),
            job.invoice_id,
            job.id,
        )
        await _give_up(pool, job.invoice_id)


async def _waiting_key(conn: AsyncConnection[Any], job: Job) -> KeyText | None:
    """Return the key ``job`` fetches, or None when it has nothing to do (superseded, or fetch over)."""
    if await is_superseded(conn, job) or not await _still_fetching(conn, job.invoice_id):
        return None
    return await key_of(conn, job.invoice_id)


async def _still_fetching(conn: AsyncConnection[Any], invoice_id: int) -> bool:
    """Lock the invoice and return whether its fetch still decides what happens to it (R-S12).

    False once it left ``RECEIVED``, has a file, or the sender's PDF was taken in place of the fetch.
    The lock is held until the caller's transaction ends.
    """
    await lock_invoice(conn, invoice_id)
    head = await load_invoice_head(conn, invoice_id)
    if head is None or head.state != RECEIVED or await has_file(conn, invoice_id):
        return False
    entry = (await load_flow_data(conn, invoice_id)).get(KEY_DATA)
    return not (isinstance(entry, dict) and entry.get("pdf_taken"))


async def _paid_files(
    pool: Pool, setup: KeyFetchSetup, invoice_id: int, doc: DocKey, where: dict[str, str]
) -> tuple[tuple[DocFile, ...], bool]:
    """Return the files of ``doc`` and whether this invoice keeps them, buying only when none was paid for.

    The invoice's own kept PDF comes first, then one a cancelled or failed invoice of the same profile
    paid for, which is copied into this invoice's folder (E-D055, E-D077).
    """
    tmp_root = setup.data_dir / TMP_DIRECTORY
    kept_dir = paid_dir(tmp_root / str(invoice_id), doc)
    files = await asyncio.to_thread(load_paid, kept_dir, _PDF_KINDS, where)
    if files:
        return files, True
    async with pool.connection() as conn:
        ended = await _ended_invoice_ids(conn, invoice_id)
    folders = {other: paid_dir(tmp_root / str(other), doc) for other in ended}
    source, files = await asyncio.to_thread(_first_pdf, folders, setup.max_bytes.pdf, where)
    if files:
        logger.info("fetch_key: reusing the PDF paid for by invoice %s", source, extra=where)
        return files, await asyncio.to_thread(keep_paid, kept_dir, files, where)
    # shortcut: no lock is held over the port call, so a PDF the owner sends mid-purchase still pays once,
    # and a key retyped while a cancelled invoice's purchase is still running pays again.
    return await _buy(setup.port, doc, kept_dir, where)


async def _ended_invoice_ids(conn: AsyncConnection[Any], invoice_id: int) -> list[int]:
    """Return the cancelled and failed invoices of ``invoice_id``'s profile, newest first.

    These are the states that free a key to be typed again.
    """
    cur = await conn.execute(
        """
        SELECT other.id FROM invoices AS other
        JOIN invoices AS mine ON mine.profile_id = other.profile_id
        WHERE mine.id = %s AND other.id <> mine.id AND other.state = ANY(%s)
        ORDER BY other.id DESC
        """,
        (invoice_id, [CANCELLED, FAILED]),
    )
    return [int(row[0]) for row in await cur.fetchall()]


def _first_pdf(
    folders: dict[int, Path], max_bytes: int, where: dict[str, str]
) -> tuple[int | None, tuple[DocFile, ...]]:
    """Return the first usable PDF kept in ``folders`` and the invoice that holds it, or nothing."""
    for invoice_id, folder in folders.items():
        for file in load_paid(folder, _PDF_KINDS, where):
            if is_pdf(file.content) and len(file.content) <= max_bytes:
                return invoice_id, (file,)
    return None, ()


async def _buy(
    port: SunatPort, doc: DocKey, kept_dir: Path, where: dict[str, str]
) -> tuple[tuple[DocFile, ...], bool]:
    """Ask the port for the PDF and keep what it paid for at once; return the files and if they were kept.

    A port error that carries a paid PDF counts as found: the PDF is used and the error type, with a
    block's kind, is logged (R-S2).
    Any other port error propagates to ``_fetch``, which gives it its outcome (R-S12). A cancelled call,
    as at shutdown, keeps its paid files and stays cancelled (E-D055).
    """
    try:
        files = (await port.fetch_document(doc, _PDF_KINDS)).files
    except asyncio.CancelledError as err:
        # no thread: a second cancel at shutdown could drop a write still queued for one
        keep_paid(kept_dir, getattr(err, "paid_files", ()), where)
        raise
    except SunatPortError as err:
        if not any(file.kind == "pdf" for file in err.paid_files):
            raise
        detail = f" ({err.kind})" if isinstance(err, SunatBlocked) else ""
        logger.warning(
            "fetch_key: the port failed after the PDF was paid: %s%s", type(err).__name__, detail, extra=where
        )
        files = err.paid_files
    return files, await keep_paid_through_cancel(kept_dir, files, where)


async def _give_up(pool: Pool, invoice_id: int) -> None:
    """End with BR-K05 and the bad-PDF line: the PDF the provider returned cannot be used."""
    async with pool.connection() as conn, conn.transaction():
        if await _still_fetching(conn, invoice_id):
            await final_failure(conn, invoice_id, KEY_BAD_PDF_LINE)


async def _store_pdf(pool: Pool, invoice_id: int, invoice_dir: Path, doc: DocKey, pdf: DocFile) -> None:
    """Write the PDF under the invoice's tmp folder, then file it and queue ``extract`` in one transaction."""
    path = invoice_dir / CLAVE_DIRECTORY / f"{doc_key_text(doc)}.pdf"
    await asyncio.to_thread(_write_private, path, pdf.content)
    record = FileRecord(
        kind="pdf",
        local_path=str(path),
        remote_ref=f"{REMOTE_REF_PREFIX}{doc_key_text(doc)}",
        sha256=hashlib.sha256(pdf.content).hexdigest(),
        size=len(pdf.content),
    )
    async with pool.connection() as conn, conn.transaction():
        if not await _still_fetching(conn, invoice_id):
            return  # a paid PDF stays kept, but it is not the invoice's file
        await add_file(conn, invoice_id, record)
        await enqueue(conn, invoice_id, EXTRACT_STEP)


def _write_private(path: Path, content: bytes) -> None:
    """Write ``content`` to ``path`` (owner only) through a ``.part`` file, so a half file is never read."""
    path.parent.mkdir(mode=DIRECTORY_MODE, parents=True, exist_ok=True)
    path.parent.chmod(DIRECTORY_MODE)  # mkdir's mode is cut by the umask, and an old folder keeps its own
    part = path.with_name(f"{path.name}.{uuid.uuid4().hex}.part")
    try:
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, FILE_MODE)
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        part.replace(path)
    except OSError:
        with contextlib.suppress(OSError):
            part.unlink()
        raise


def is_key_button(button_id: str) -> bool:
    """Return whether ``button_id`` is a key flow button: ``k<invoice id>:<action>``."""
    return _KEY_PRESS.fullmatch(button_id) is not None


async def retry_key_fetch(conn: AsyncConnection[Any], invoice_id: int, state: str) -> bool:
    """Send a key invoice that waits for the person back to ``RECEIVED`` with a new ``fetch_key`` job (R-S12).

    Only an invoice in ``MANUAL_REQUIRED`` or ``FAILED`` that holds its key and has no file
    goes back; anything else returns False and changes nothing. ``state`` is the invoice's current
    state, and the move is guarded by it. The caller owns the transaction.
    """
    if state not in (MANUAL_REQUIRED, FAILED) or await awaiting_key(conn, invoice_id) is None:
        return False
    await set_state(conn, invoice_id, RECEIVED, expected=state)
    await _update_key_data(conn, invoice_id, retry_until=None, blocked=None, fixing=False, pdf_taken=False)
    await enqueue(conn, invoice_id, FETCH_KEY_STEP)
    return True


async def key_invoice_fixing(conn: AsyncConnection[Any], profile_id: str) -> int | None:
    """Return the profile's newest key invoice that waits for a corrected key, or None (R-S12)."""
    cur = await conn.execute(
        """
        SELECT id FROM invoices
        WHERE profile_id = %s AND state = %s AND flow_data_json->'clave'->>'fixing' = 'true'
        ORDER BY id DESC LIMIT 1
        """,
        (profile_id, MANUAL_REQUIRED),
    )
    row = await cur.fetchone()
    return None if row is None else int(row[0])


async def correct_key(
    conn: AsyncConnection[Any], msg: InboundMessage, invoice_id: int, key: KeyText, timezone: str
) -> None:
    """Replace the key of a ``MANUAL_REQUIRED`` invoice and fetch it again (R-S12, BR-E04).

    The reading's four fields change, the natural key is claimed again and the sender is told the
    fetch restarts. A live holder of the new key cancels this invoice with BR-E04 instead. The
    caller owns the transaction.
    """
    reading = _reading(key)
    claimed = natural_key(msg.profile_id, reading)
    holder = None if claimed is None else await claim_natural_key(conn, invoice_id, claimed)
    if holder is not None:
        await set_state(conn, invoice_id, CANCELLED, rule_id=RULE_DUPLICATE, expected=MANUAL_REQUIRED)
        await queue_row_check(conn, invoice_id)
        await _answer_duplicate(
            conn,
            Addressee(msg.channel, msg.profile_id),
            holder.invoice_id,
            holder.created_at,
            reading,
            timezone,
        )
        return
    await save_reading(conn, invoice_id, reading)
    await clear_sunat_status(conn, invoice_id)
    await _update_key_data(
        conn, invoice_id, ruc=key.ruc, tipo=key.tipo, serie=key.serie, numero=key.numero, fixing=False
    )
    if await retry_key_fetch(conn, invoice_id, MANUAL_REQUIRED):
        await _say_refetching(conn, Addressee(msg.channel, msg.profile_id), invoice_id)


async def _say_refetching(conn: AsyncConnection[Any], addressee: Addressee, invoice_id: int) -> None:
    """Tell the sender their invoice is being tried again."""
    await queue_message(
        conn,
        addressee,
        REPROCESS_STARTED.format(id=invoice_id),
        invoice_id=invoice_id,
        rule_id=RULE_REPROCESS,
    )


async def handle_key_press(conn: AsyncConnection[Any], msg: InboundMessage, button_id: str) -> bool:
    """Run a ``k<id>:<action>`` button from the invoice's own sender; return False when it is ignored (R-S12).

    Only in ``MANUAL_REQUIRED``: any other state is a stale press answered with BR-S02. ``retry`` fetches
    again, ``fix`` asks for the corrected key (BR-K06) and ``pdf`` asks for the PDF. A press for another
    profile's invoice, or an unknown action, is logged and changes nothing.
    """
    match = _KEY_PRESS.fullmatch(button_id)
    head = None if match is None else await load_invoice_head(conn, int(match.group(1)))
    if (
        match is None
        or head is None
        or head.profile_id != msg.profile_id
        or match.group(2) not in _KEY_ACTIONS
    ):
        logger.info("ignored key button", extra={"profile_id": msg.profile_id})
        return False
    invoice_id = int(match.group(1))
    addressee = Addressee(msg.channel, msg.profile_id)
    if head.state != MANUAL_REQUIRED or await awaiting_key(conn, invoice_id) is None:
        await queue_stale(conn, addressee, invoice_id, head.state)
        return True
    action = match.group(2)
    if action == KEY_ACTION_RETRY:
        await retry_key_fetch(conn, invoice_id, head.state)
        await _say_refetching(conn, addressee, invoice_id)
    elif action == KEY_ACTION_FIX:
        await _update_key_data(conn, invoice_id, fixing=True)
        await queue_message(
            conn,
            addressee,
            MESSAGES[RULE_KEY_FIX].format(id=invoice_id),
            invoice_id=invoice_id,
            rule_id=RULE_KEY_FIX,
        )
    else:
        await _ask_key_pdf(conn, addressee, invoice_id)
    return True


async def _update_key_data(conn: AsyncConnection[Any], invoice_id: int, **changes: Any) -> None:
    """Set ``changes`` in the invoice's key flow data, keeping the rest of it."""
    entry = (await load_flow_data(conn, invoice_id)).get(KEY_DATA)
    await merge_flow_data(
        conn, invoice_id, {KEY_DATA: {**(entry if isinstance(entry, dict) else {}), **changes}}
    )


async def take_key_upload(conn: AsyncConnection[Any], msg: InboundMessage, invoice_id: int) -> bool:
    """Answer an upload for a key invoice that waits and has no file (R-S12).

    ``invoice_id`` is the open invoice the upload matched: in ``MANUAL_REQUIRED``, or in ``RECEIVED``
    with a queued retry. A PDF continues the invoice: download it, then extract, and the fetch is
    over (``pdf_taken``). Anything else asks for the PDF and links nothing, since ``attach_upload``
    needs a routed invoice. Returns False, changing nothing, for any other invoice; the caller then
    treats the upload as an ordinary one. The caller owns the transaction.
    """
    head = await load_invoice_head(conn, invoice_id)
    if head is None or not await _waits_for_file(conn, invoice_id, head.state):
        return False
    addressee = Addressee(msg.channel, msg.profile_id)
    if not any(attachment.kind == _PDF_ATTACHMENT for attachment in msg.attachments):
        await _ask_key_pdf(conn, addressee, invoice_id)
        return True
    await link_message_to_invoice(conn, msg.channel, msg.external_id, invoice_id)
    await set_state(conn, invoice_id, RECEIVED, rule_id=RULE_PDF_TAKEN, expected=head.state)
    await _update_key_data(conn, invoice_id, fixing=False, blocked=None, pdf_taken=True)
    await enqueue(conn, invoice_id, DOWNLOAD_STEP)
    await queue_message(
        conn,
        addressee,
        MESSAGES[RULE_PDF_TAKEN].format(id=invoice_id),
        invoice_id=invoice_id,
        rule_id=RULE_PDF_TAKEN,
    )
    return True


async def asked_key_pdf(conn: AsyncConnection[Any], profile_id: str) -> int | None:
    """Return the key invoice whose PDF the bot asked the sender for last, if it still waits (R-S12).

    It takes an unquoted upload when several invoices are open. A newer message that asks for a
    PDF about anything else ends the claim.
    """
    asked = await outbox.newest_of(conn, profile_id, _PDF_ASKS)
    if asked is None or asked[0] != RULE_DOCS_NEEDED or asked[1] is None:
        return None
    invoice_id = asked[1]
    open_ids = {open_id for open_id, _, _ in await list_open_invoices(conn, profile_id)}
    if invoice_id not in open_ids or await awaiting_key(conn, invoice_id) is None:
        return None
    return invoice_id


async def _waits_for_file(conn: AsyncConnection[Any], invoice_id: int, state: str) -> bool:
    """Return whether ``invoice_id`` is a key invoice with no file that an upload can continue."""
    return state in (MANUAL_REQUIRED, RECEIVED) and await awaiting_key(conn, invoice_id) is not None


async def _ask_key_pdf(conn: AsyncConnection[Any], addressee: Addressee, invoice_id: int) -> None:
    """Ask the sender for the invoice's PDF (R-S12)."""
    await queue_message(
        conn, addressee, MESSAGES["BR-F13_upload"], invoice_id=invoice_id, rule_id=RULE_DOCS_NEEDED
    )
