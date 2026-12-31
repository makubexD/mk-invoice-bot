"""Job handler that reads one invoice photo or PDF in a helper process (S3.11, R-2.1, R-2.15).

:func:`make_extract_handler` builds the handler of the ``extract`` job step. QR decoding and
OCR run in ``python -m invoicebot.extract`` under the heavy-work slot, so the bot process
never loads OpenCV, zxing, Tesseract or pypdfium2 and their memory returns when the helper
exits (D78, D122). The file's bytes go to the helper on stdin, so it never opens a path under
the data root (D158). The helper's one JSON line is validated before use. The outcome's state
change, next job and outbox message commit in one transaction (CLAUDE.md "Database").
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Final, Literal

from psycopg import AsyncConnection
from pydantic import BaseModel, ConfigDict, ValidationError

from invoicebot.channels.base import AttachmentKind, Button
from invoicebot.channels.media_limits import max_bytes_for
from invoicebot.config.models import Extraction, MediaLimits, Profile, Routing
from invoicebot.extract.buyer_match import match_buyer, neighbour_rucs, own_match_distance
from invoicebot.extract.fields import (
    QR_ISSUER,
    REQUIRED,
    RUC_LENGTH,
    UNCHECKED_BUYER_RUC,
    Reading,
    reading_from_json,
    without_hints,
)
from invoicebot.extract.names import QrDecoder, QrStatus, QrVariant
from invoicebot.extract.padron import with_padron
from invoicebot.extract.parties import (
    confirm_own_buyer,
    confirm_own_dni,
    confirm_printed_own_buyer,
    with_own_buyer,
)
from invoicebot.extract.validate import (
    RULE_BAD_RUC,
    RULE_UNSUPPORTED_TIPO,
    check_issuer,
    check_tipo,
    doubtful_fields,
)
from invoicebot.gaps.kinds import fingerprint
from invoicebot.github.issue_text import IssueFields
from invoicebot.helper import run_helper
from invoicebot.pipeline.bare_pdf import is_bare_pdf, settle_unreadable
from invoicebot.pipeline.gaps import GapContext, GapSighting, close_open, raise_gap
from invoicebot.pipeline.handlers import (
    EXTRACT_STEP,
    RULE_MEDIA_REJECTED,
    MediaRejection,
    reject_media,
)
from invoicebot.pipeline.learning import keep_reading
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.pipeline.questions import PRINTED_SOURCES, unreadable_buttons
from invoicebot.pipeline.unreadable import RULE_UNREADABLE, unreadable_text
from invoicebot.queue.jobs import Job, enqueue
from invoicebot.queue.worker import HEAVY, Handler
from invoicebot.rules.messages_es import KIND_SUBJECT, MESSAGES, tipo_phrase
from invoicebot.states import CANCELLED, EXTRACT_FAILED, EXTRACTING, RECEIVED, ROUTING, StateMoved
from invoicebot.store.db import Pool
from invoicebot.store.flow_b import SENT_PDF_DIGITAL, merge_flow_data
from invoicebot.store.invoices import InvoiceHead, get_file_path, load_invoice_head, save_reading, set_state
from invoicebot.store.padron import lookup, names

#: BR-E07 counts megapixels; OpenCV's decode cap counts pixels.
PIXELS_PER_MEGAPIXEL = 1_000_000
#: The helper prints one small JSON object; anything larger is a bug the queue retries (R-9.2).
MAX_HELPER_OUTPUT_BYTES = 64 * 1024
logger = logging.getLogger(__name__)

type RuleId = Literal["BR-E01", "BR-E02", "BR-E05", "BR-E12"]

#: We issued the document: a sale, not an expense (BR-E12, D246).
RULE_OWN_ISSUE: Final = "BR-E12"

#: Job step that routes a read invoice (S4.1).
ROUTE_STEP = "route"
#: Attachment kinds the helper reads, photo first when an invoice somehow has both (R-2.15).
READABLE_KINDS: tuple[AttachmentKind, ...] = ("photo", "pdf")
#: The helper's error when a PDF is over ``limits.media.max_pdf_pages`` (BR-E07, R-2.15).
TOO_MANY_PAGES: Final = "too_many_pages"
#: States in which the handler acts; any other state is left untouched (R-9.4).
ACTIVE_STATES = frozenset({RECEIVED, EXTRACTING})
#: The gap a repeating unreadable invoice from one issuer raises (BR-E06).
PARSER_MISS = "PARSER_MISS"
#: A RUC is the 11-digit document number (R-11.12).
_RUC_DIGITS = re.compile(r"[0-9]{11}")
#: State each failure rule leaves the invoice in (spec 06).
FAILURE_STATE: dict[RuleId, str] = {
    RULE_UNREADABLE: EXTRACT_FAILED,
    RULE_BAD_RUC: EXTRACT_FAILED,
    RULE_UNSUPPORTED_TIPO: CANCELLED,
    RULE_OWN_ISSUE: CANCELLED,
}


@dataclass(frozen=True)
class _Failure:
    """The rule an invoice failed with and the partial reading that shows why (BR-E01, BR-E06)."""

    rule_id: RuleId
    reading: Reading | None
    #: The printed fields read below the review threshold, which BR-E01 names as doubtful (D212).
    doubtful: tuple[str, ...] = ()


@dataclass(frozen=True)
class ExtractInputs:
    """What the extract handler reads an invoice with (S3.11, D199).

    ``rules_path`` is the parsing-rule file the helper reads the OCR fields with, and
    ``own_rucs`` are the RUCs the bot files invoices for (``owner.ruc``, ``work.ruc``), and
    ``routing`` holds the rules whose ``num_doc_adq`` RUCs a misread buyer is matched to
    (D213; config load has already resolved their ``{owner.ruc}`` placeholders).
    """

    extraction: Extraction
    media: MediaLimits
    rules_path: Path
    own_rucs: frozenset[str]
    routing: Routing
    #: The owner's RUC; a near-RUC match to it that beats its padrón neighbours skips BR-R04 (D216).
    owner_ruc: str
    #: Per profile id, the flows it may route to; a buyer match uses only their rules' RUCs (D225).
    flows_by_profile: Mapping[str, frozenset[str]]
    #: Where each photo's read is kept (R-2.16); ``None`` keeps nothing.
    data_dir: Path | None
    #: The owner's DNI, trusted as the buyer of a boleta (D248).
    owner_dni: str | None = None
    #: Flows whose ``manual_uploads`` lists ``pdf``: a bare PDF may fold into their waiting receipts (D262).
    pdf_flows: frozenset[str] = frozenset()


def flows_by_profile(profiles: Mapping[str, Profile]) -> dict[str, frozenset[str]]:
    """Return each profile's flows, the ``ExtractInputs.flows_by_profile`` value (D225)."""
    return {pid: frozenset(p.flows) for pid, p in profiles.items()}


class _HelperResult(BaseModel):
    """The one JSON object :mod:`invoicebot.extract` writes to stdout."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reading: dict[str, Any] | None
    variant: QrVariant | None
    decoder: QrDecoder | None
    qr: QrStatus | None = None
    ocr: bool
    error: Literal["unreadable", "too_many_pages"] | None
    passes: list[dict[str, Any]] = []
    ms: int | None = None


async def _keep_case(
    data_dir: Path | None, invoice_id: int, kind: AttachmentKind, result: _HelperResult
) -> None:
    """Keep what the helper read from a photo; a PDF, or no ``data_dir``, keeps nothing (R-2.16)."""
    if data_dir is None or kind != "photo":
        return
    await asyncio.to_thread(keep_reading, data_dir, invoice_id, result.model_dump())


def make_extract_handler(
    pool: Pool,
    inputs: ExtractInputs,
    gaps: GapContext,
    helper_prefix: Sequence[str],
) -> Handler:
    """Build the handler that reads an invoice's photo or PDF and queues its routing (S3.11).

    ``inputs`` carries the config the helper reads with and the bot's own RUCs, and
    ``gaps`` is who hears about an issuer whose invoices keep being unreadable (BR-E06).
    ``helper_prefix`` is prepended to the helper's argv; empty outside the image (D147).
    The handler acts only on an invoice in ``RECEIVED`` or ``EXTRACTING``. An invoice with no
    photo or PDF file ends with BR-E01 and a message asking for a photo or typed data. A PDF
    over the page cap ends ``CANCELLED`` with BR-E07 ``too_many_pages`` through
    :func:`reject_media` (R-2.15). A
    photo or PDF it cannot read, a required field it does not find, a bad issuer RUC and an
    unsupported document type end the invoice with BR-E01, BR-E02 or BR-E05 and a message to
    the sender. A BR-E01 reading that still shows the issuer's 11-digit RUC counts one
    PARSER_MISS sighting for that issuer. A reading that passes them is stored and the invoice
    moves to ``ROUTING`` with a ``route`` job and closes its issuer's PARSER_MISS gap (D257).
    A reading whose issuer is one of
    ``inputs.own_rucs`` and whose buyer is not has the two swapped before any of this (D199);
    with no buyer read, that RUC becomes the buyer and the issuer is asked for (D222).
    A QR that is not inferred and names ``inputs.owner_ruc`` as the issuer ends the invoice
    ``CANCELLED`` with BR-E12 instead: we issued it.
    A helper that exits non-zero for any other
    reason raises, so the queue retries and, after its limit, fails the invoice with BR-S03.
    """

    ctx = _FailureContext(gaps, inputs.pdf_flows)

    async def handle(job: Job) -> None:
        started = time.perf_counter()
        async with pool.connection() as conn:
            invoice = await load_invoice_head(conn, job.invoice_id)
            if invoice is None or invoice.state not in ACTIVE_STATES:
                return
        file_to_read = await _file_or_reject(pool, job.invoice_id, invoice, ctx, started)
        if file_to_read is None:
            return
        path, kind = file_to_read

        async with pool.connection() as conn, conn.transaction():
            try:
                await set_state(conn, job.invoice_id, EXTRACTING, expected=invoice.state)
            except StateMoved:
                # D95: a /cancelar between the read above and here wins; do not run the helper.
                return

        try:
            result = await run_extract_helper(
                path, kind, inputs.extraction, inputs.media, inputs.rules_path, helper_prefix
            )
        except TimeoutError:
            await _finish(
                pool,
                job.invoice_id,
                invoice,
                _Failure(RULE_UNREADABLE, None),
                ctx,
                expected=EXTRACTING,
            )
            _log_outcome(job.invoice_id, None, RULE_UNREADABLE, started)
            return

        await _keep_case(inputs.data_dir, job.invoice_id, kind, result)
        await _mark_digital_pdf(pool, job.invoice_id, kind, result)

        if result.error == TOO_MANY_PAGES:
            await reject_media(
                pool,
                MediaRejection(
                    job.invoice_id,
                    Addressee(invoice.origin_channel, invoice.profile_id),
                    kind,
                    TOO_MANY_PAGES,
                    inputs.media,
                    expected=EXTRACTING,
                ),
            )
            _log_outcome(job.invoice_id, result, RULE_MEDIA_REJECTED, started)
            return

        rule_id, reading = await _drop_unknown_repair(
            pool,
            *_classify(
                result,
                inputs.extraction.supported_tipos,
                inputs.own_rucs,
                inputs.owner_ruc,
                inputs.owner_dni,
            ),
        )
        if reading is not None:
            # Before the split, so a BR-E01 reading the user completes also routes on the matched buyer.
            async with pool.connection() as conn:
                reading = await _with_buyer_match(
                    conn,
                    reading,
                    inputs.routing,
                    inputs.flows_by_profile.get(invoice.profile_id, frozenset()),
                    inputs.owner_ruc,
                )
        if rule_id is not None:
            await _finish(
                pool,
                job.invoice_id,
                invoice,
                _Failure(rule_id, reading, _doubtful(reading, inputs.extraction)),
                ctx,
                expected=EXTRACTING,
            )
            _log_outcome(job.invoice_id, result, rule_id, started)
            return
        if reading is None:
            raise RuntimeError("extract helper returned neither a reading nor a rule")

        async with pool.connection() as conn, conn.transaction():
            await save_reading(conn, job.invoice_id, reading)
            await _close_parser_gap(conn, reading, gaps)
            await set_state(conn, job.invoice_id, ROUTING, expected=EXTRACTING)
            await enqueue(conn, job.invoice_id, ROUTE_STEP)
        _log_outcome(job.invoice_id, result, None, started)

    return handle


@dataclass(frozen=True)
class _FailureContext:
    """What ending an invoice with a failure rule needs besides the invoice itself."""

    gaps: GapContext
    pdf_flows: frozenset[str]


def _has_key(reading: Reading) -> bool:
    """Return whether the reading holds all four parts of the invoice's key (D93, D262)."""
    return all(reading.value(name) for name in ("ruc_emisor", "tipo", "serie", "numero"))


async def _settled_bare_pdf(
    pool: Pool,
    invoice_id: int,
    invoice: InvoiceHead,
    reading: Reading | None,
    pdf_flows: frozenset[str],
    expected: str,
) -> bool:
    """Settle a bare PDF whose key could not be read with D102's matching (D262).

    A reading with all four key parts is left to the route step, which places it by its key.
    """
    if reading is not None and _has_key(reading):
        return False
    async with pool.connection() as conn, conn.transaction():
        if not await is_bare_pdf(conn, invoice_id):
            return False
        addressee = Addressee(invoice.origin_channel, invoice.profile_id)
        try:
            return await settle_unreadable(
                conn, invoice_id, invoice.profile_id, addressee, pdf_flows, expected=expected
            )
        except StateMoved:
            return True  # D95: a /cancelar meanwhile wins; nothing is moved


async def _mark_digital_pdf(pool: Pool, invoice_id: int, kind: AttachmentKind, result: _HelperResult) -> None:
    """Record that the invoice's PDF was read from its text layer, so it is the digital document (D261).

    Done before the reading is judged, so a PDF whose missing field the sender completes is digital too.
    """
    if kind != "pdf" or result.ocr or result.error is not None:
        return
    async with pool.connection() as conn:
        await merge_flow_data(conn, invoice_id, {SENT_PDF_DIGITAL: True})


async def _file_or_reject(
    pool: Pool,
    invoice_id: int,
    invoice: InvoiceHead,
    ctx: _FailureContext,
    started: float,
) -> tuple[str, AttachmentKind] | None:
    """Return the photo or PDF to read, or None when the invoice is ended here (R-2.15).

    An invoice with no photo or PDF file ends with BR-E01 and a message asking for a photo or
    typed data. The download step already refused a file over its byte cap (R-1.11).
    """
    async with pool.connection() as conn:
        file_to_read = await _file_to_read(conn, invoice_id)
    if file_to_read is None:
        await _finish(
            pool,
            invoice_id,
            invoice,
            _Failure(RULE_UNREADABLE, None),
            ctx,
            expected=invoice.state,
        )
        _log_outcome(invoice_id, None, RULE_UNREADABLE, started)
        return None
    return file_to_read


async def _file_to_read(conn: AsyncConnection[Any], invoice_id: int) -> tuple[str, AttachmentKind] | None:
    """Return the invoice's photo or PDF path and its kind, or None when it has neither (R-2.15)."""
    for kind in READABLE_KINDS:
        if (path := await get_file_path(conn, invoice_id, kind)) is not None:
            return path, kind
    return None


async def run_extract_helper(
    path: str,
    kind: AttachmentKind,
    extraction_cfg: Extraction,
    media: MediaLimits,
    rules_path: Path,
    helper_prefix: Sequence[str],
) -> _HelperResult:
    """Run the extract helper under the heavy slot and return its validated result.

    ``helper_prefix`` is prepended to the helper's argv (D147). The helper receives the input
    kind, that kind's byte cap, the PDF caps, the OCR config and ``rules_path`` as arguments,
    and the file's bytes on stdin — never its path (D158). It runs with a minimal environment
    and an import path that does not include the working directory, and its whole process group
    is killed and reaped on every exit — timeout, crash or cancellation — so no decode process
    or child it started outlives its job (R-9.2).

    Raises:
        TimeoutError: when the helper outlives ``helper_timeout_s``; it is killed and
            reaped first.
        RuntimeError: when the input file cannot be read or is over the media cap, the
            helper exits non-zero, prints more than ``MAX_HELPER_OUTPUT_BYTES`` or prints
            malformed JSON.
    """
    data = await asyncio.to_thread(_read_capped, Path(path), max_bytes_for(kind, media))
    argv = [*helper_prefix, *helper_argv(kind, extraction_cfg, media, rules_path)]
    env = extract_helper_env(media)
    async with HEAVY:
        stdout = await run_helper(argv, data, env, extraction_cfg.helper_timeout_s, MAX_HELPER_OUTPUT_BYTES)
    return _parse_result(stdout)


def extract_helper_env(media: MediaLimits) -> dict[str, str]:
    """Return the extract helper's minimal environment (R-1.11, R-9.1)."""
    return {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        # Cap the pixels OpenCV may decode, so a decompression bomb is refused early (R-1.11).
        "OPENCV_IO_MAX_IMAGE_PIXELS": str(media.max_megapixels * PIXELS_PER_MEGAPIXEL),
        # One Tesseract thread per job on the 2 GB host.
        "OMP_THREAD_LIMIT": "1",
        # OpenBLAS reserves address space per core when numpy loads; on a 20-core host that
        # passed the helper's 3 GiB RLIMIT_AS before any byte was read (R-9.1, 9f trial).
        "OPENBLAS_NUM_THREADS": "1",
    }


def _read_capped(path: Path, max_bytes: int) -> bytes:
    """Read the extract input, refusing it unread when it is over the media cap (R-1.11).

    Raises:
        RuntimeError: when the file cannot be read or is larger than ``max_bytes``.
    """
    try:
        if path.stat().st_size > max_bytes:
            raise RuntimeError("extract input exceeds the media cap")
        return path.read_bytes()
    except OSError as err:
        raise RuntimeError("extract input cannot be read") from err


def helper_argv(
    kind: AttachmentKind, extraction_cfg: Extraction, media: MediaLimits, rules_path: Path
) -> list[str]:
    """Return the extract helper's argv for one input kind (D78, D122, D158).

    The input itself travels on the helper's stdin, never as an argument (D158). The golden-set
    test and the accuracy report run the helper with this same argv, so they measure what the
    pipeline reads (R-2.9).
    """
    return [
        sys.executable,
        "-P",
        "-m",
        "invoicebot.extract",
        str(extraction_cfg.max_image_px),
        str(max_bytes_for(kind, media)),
        extraction_cfg.ocr.engine,
        extraction_cfg.ocr.lang,
        str(extraction_cfg.ocr.psm),
        str(extraction_cfg.ocr.timeout_s),
        str(rules_path),
        str(extraction_cfg.review_threshold),
        ",".join(str(rate) for rate in extraction_cfg.igv_rates),
        kind,
        str(media.max_pdf_pages),
        str(extraction_cfg.pdf_min_text_chars),
    ]


def _parse_result(stdout: bytes) -> _HelperResult:
    """Validate the helper's stdout; malformed output is a bug the queue retries (R-9.16)."""
    try:
        return _HelperResult.model_validate_json(stdout)
    except ValidationError:
        # The pydantic error quotes the input, which may be a RUC or an amount (R-9.16).
        raise RuntimeError("extract helper printed malformed JSON") from None


def _classify(
    result: _HelperResult,
    supported: Sequence[str],
    own_rucs: frozenset[str],
    owner_ruc: str,
    owner_dni: str | None,
) -> tuple[RuleId | None, Reading | None]:
    """Return the rule the reading breaks and the reading itself (R-2.13, BR-E02, BR-E05, BR-E12).

    A document whose QR names ``owner_ruc`` as its issuer is refused first, even with fields
    missing, and keeps that issuer unswapped (BR-E12). Otherwise an own RUC read as the issuer
    is swapped with the buyer first, so a partial BR-E01 reading names the store too (D199);
    with no buyer read it becomes the buyer (D222). An own RUC already read as the buyer is
    trusted before that when the QR vouches for it (D248, D277).
    """
    if result.error is not None or result.reading is None:
        return RULE_UNREADABLE, None
    try:
        reading = reading_from_json(result.reading)
    except ValueError:
        # The helper's payload quotes values such as a RUC or an amount (R-9.16).
        raise RuntimeError("extract helper printed malformed JSON") from None
    qr_issuer = reading.fields.get(QR_ISSUER)
    if qr_issuer is not None and qr_issuer.flag != "inferred" and qr_issuer.value == owner_ruc:
        return RULE_OWN_ISSUE, replace(reading, fields={**reading.fields, "ruc_emisor": qr_issuer})
    reading = confirm_own_dni(confirm_own_buyer(reading, own_rucs), owner_dni)
    reading = confirm_printed_own_buyer(reading, own_rucs, _pass_rucs(result.passes))
    reading = with_own_buyer(reading, own_rucs)
    if reading.missing_required():
        # Keep the partial reading so BR-E06 can still see an issuer RUC it did read.
        return RULE_UNREADABLE, reading
    issuer = reading.fields["ruc_emisor"].value
    if (rule_id := check_issuer(issuer)) is not None:
        return rule_id, reading
    tipo = reading.fields["tipo"].value
    if (tipo_rule := check_tipo(tipo, supported)) is not None:
        return tipo_rule, reading
    return None, reading


def _pass_rucs(passes: Sequence[Mapping[str, Any]]) -> frozenset[str]:
    """Return every RUC the OCR passes read, as issuer or as buyer; a DNI is left out (D277)."""
    numbers = (
        read["fields"][name]["value"]
        for read in passes
        for name in ("ruc_emisor", "num_doc_adq")
        if name in read["fields"]
    )
    return frozenset(number for number in numbers if len(number) == RUC_LENGTH)


async def _drop_unknown_repair(
    pool: Pool,
    rule_id: RuleId | None,
    reading: Reading | None,
) -> tuple[RuleId | None, Reading | None]:
    """Drop an inferred issuer RUC the padrón does not hold, so BR-E01 lists it missing (R-2.4, D212).

    A repaired RUC can pass the check digit by chance; only a padrón row confirms it. A
    wrong repair then becomes a missing field, never a wrong issuer. Any other reading,
    and any RUC the reader found as printed, is returned unchanged.
    """
    field = None if reading is None else reading.fields.get("ruc_emisor")
    if reading is None or field is None or field.flag != "inferred":
        return rule_id, reading
    async with pool.connection() as conn:
        if await lookup(conn, field.value) is not None:
            return rule_id, reading
    kept = {name: kept_field for name, kept_field in reading.fields.items() if name != "ruc_emisor"}
    return RULE_UNREADABLE, replace(reading, fields=kept)


async def _with_padron(conn: AsyncConnection[Any], reading: Reading) -> Reading:
    """Return ``reading`` with its issuer's razón social from the padrón when it has one (R-2.5).

    The lookup is read-only and runs on the caller's connection while the OCR issuer-name hint is
    still present, so a matching name can confirm an OCR-read ``ruc_emisor`` (D216).
    """
    ruc = reading.value("ruc_emisor")
    if ruc is None:
        return reading
    row = await lookup(conn, ruc)
    return with_padron(reading, None if row is None else row.razon_social)


def _routing_rucs(routing: Routing, flows: frozenset[str]) -> frozenset[str]:
    """Return the RUC-shaped buyer values the routing rules of ``flows`` name (D225)."""
    return frozenset(
        value
        for rule in routing.rules
        if rule.flow in flows
        for value in rule.when.get("num_doc_adq", [])
        if len(value) == RUC_LENGTH and value.isdigit()
    )


async def _neighbour_names(conn: AsyncConnection[Any], reading: Reading, owner_ruc: str) -> dict[str, str]:
    """Return the padrón names of the valid RUCs as near the buyer hint as ``owner_ruc`` is (D216).

    ``{}`` when the hint is not near ``owner_ruc``. The candidates are built in a thread: at
    three digits that is a few tenths of a second of CPU.
    """
    distance = own_match_distance(reading, owner_ruc)
    if distance is None:
        return {}
    hint = reading.fields[UNCHECKED_BUYER_RUC].value
    return await names(conn, await asyncio.to_thread(neighbour_rucs, hint, distance))


async def _with_buyer_match(
    conn: AsyncConnection[Any], reading: Reading, routing: Routing, flows: frozenset[str], owner_ruc: str
) -> Reading:
    """Return ``reading`` with its padrón name and its buyer matched to a routing RUC (R-2.5, D213).

    The issuer's padrón lookup runs first, while the D216 issuer-name hint is present. Only a
    reading with the unchecked buyer RUC hint looks up the routing RUCs, on the caller's
    connection. A routing RUC with no padrón row is skipped. When the hint is near
    ``owner_ruc``, the padrón names of its neighbours let ``match_buyer`` take the owner by
    its name margin (D216). The hints are dropped either way, so a buyer's name read by OCR is
    never stored.
    """
    reading = await _with_padron(conn, reading)
    if UNCHECKED_BUYER_RUC not in reading.fields:
        return without_hints(reading)
    routing_names: dict[str, str] = {}
    for ruc in sorted(_routing_rucs(routing, flows)):
        row = await lookup(conn, ruc)
        if row is not None:
            routing_names[ruc] = row.razon_social
    neighbours = await _neighbour_names(conn, reading, owner_ruc)
    return without_hints(match_buyer(reading, routing_names, owner_ruc, neighbours))


async def _finish(
    pool: Pool,
    invoice_id: int,
    invoice: InvoiceHead,
    failure: _Failure,
    ctx: _FailureContext,
    *,
    expected: str,
) -> None:
    """Record a failure rule and tell the sender why, in one transaction (BR-E01).

    The write only lands while the invoice is still in ``expected``: an invoice moved on
    by ``/cancelar`` or an edit wins, ``set_state`` raises :class:`StateMoved` and the
    transaction rolls back, so no message and no BR-E06 gap is stored (D95). A partial
    reading is saved, so an edit that types only the missing fields builds on it (D188).
    A BR-E01 reading that still carries the issuer's RUC counts one PARSER_MISS sighting
    there. A bare PDF whose key is unreadable is settled by D102's matching instead (D262).
    """
    if await _settled_bare_pdf(pool, invoice_id, invoice, failure.reading, ctx.pdf_flows, expected):
        return
    rule_id = failure.rule_id
    text, buttons = _failure_reply(invoice_id, failure)
    async with pool.connection() as conn, conn.transaction():
        await set_state(conn, invoice_id, FAILURE_STATE[rule_id], rule_id=rule_id, expected=expected)
        if failure.reading is not None:
            await save_reading(conn, invoice_id, failure.reading)
        await queue_message(
            conn,
            Addressee(invoice.origin_channel, invoice.profile_id),
            invoice_id=invoice_id,
            rule_id=rule_id,
            text=text,
            buttons=buttons,
        )
        if (
            rule_id == RULE_UNREADABLE
            and (sighting := _parser_miss_sighting(invoice_id, failure.reading)) is not None
        ):
            await raise_gap(conn, ctx.gaps, sighting)


async def _close_parser_gap(conn: AsyncConnection[Any], reading: Reading, gaps: GapContext) -> None:
    """End the issuer's PARSER_MISS gap: a receipt of that issuer was read whole (D257)."""
    ruc_emisor = reading.value("ruc_emisor")
    if ruc_emisor is not None:
        await close_open(conn, fingerprint(PARSER_MISS, ruc_emisor), gaps.gaps_cfg.github.repo)


def _parser_miss_sighting(invoice_id: int, reading: Reading | None) -> GapSighting | None:
    """Build one PARSER_MISS sighting from the reading's issuer RUC (BR-E06, R-11.12).

    Returns ``None`` when the reading is missing or its issuer RUC is not exactly 11
    digits, so an unreadable photo that shows no usable issuer raises nothing.
    """
    if reading is None:
        return None
    ruc_emisor = reading.value("ruc_emisor")
    if ruc_emisor is None or _RUC_DIGITS.fullmatch(ruc_emisor) is None:
        return None
    return GapSighting(
        kind=PARSER_MISS,
        parts=(ruc_emisor,),
        subject=KIND_SUBJECT[PARSER_MISS].format(ruc_emisor=ruc_emisor),
        invoice_id=invoice_id,
        fields=IssueFields(
            kind=PARSER_MISS,
            fingerprint=fingerprint(PARSER_MISS, ruc_emisor),
            ruc_emisor=int(ruc_emisor),
            razon_social=reading.value("razon_social"),
            tipo=reading.value("tipo"),
            reasons=(),
            portal_key=None,
            hint_url=None,
        ),
    )


def _failure_reply(invoice_id: int, failure: _Failure) -> tuple[str, list[Button]]:
    """Return the failure rule's text and buttons (spec 06).

    BR-E01 names the required fields the reading kept, the doubtful ones apart (D212), and
    the ones still missing, and carries [Editar] / [Cancelar] (BR-E01, D188); the other
    rules keep their text and no buttons.
    """
    if failure.rule_id == RULE_UNREADABLE:
        return unreadable_text(invoice_id, failure.reading, failure.doubtful), unreadable_buttons(invoice_id)
    return _message(failure.rule_id, failure.reading), []


def _doubtful(reading: Reading | None, extraction: Extraction) -> tuple[str, ...]:
    """Return the required fields read from the printed text that need review (D212).

    Doubtful means what :func:`doubtful_fields` says, so BR-E01 and the summary agree.
    """
    if reading is None:
        return ()
    doubtful = doubtful_fields(reading, extraction.review_threshold, extraction.igv_rates)
    return tuple(
        name
        for name in doubtful
        if name in REQUIRED
        and (field := reading.fields.get(name)) is not None
        and field.source in PRINTED_SOURCES
    )


def _message(rule_id: RuleId, reading: Reading | None) -> str:
    """Return the rule's es-PE message, filling the value BR-E02 and BR-E05 name (spec 06)."""
    if rule_id == RULE_BAD_RUC:
        return MESSAGES[rule_id].format(ruc="" if reading is None else reading.value("ruc_emisor") or "")
    if rule_id == RULE_UNSUPPORTED_TIPO:
        tipo = "" if reading is None else reading.value("tipo") or ""
        return MESSAGES[rule_id].format(tipo_desc=tipo_phrase(tipo))
    if rule_id == RULE_OWN_ISSUE:
        ruc = "" if reading is None else reading.value("ruc_emisor") or ""
        return MESSAGES[rule_id].format(ruc_emisor=ruc)
    return MESSAGES[rule_id]


def _log_outcome(
    invoice_id: int,
    result: _HelperResult | None,
    rule_id: str | None,
    started: float,
) -> None:
    """Log ids, decoder, QR status, whether OCR ran and timing; never an extracted value (R-9.16)."""
    logger.info(
        "step done",
        extra={
            "step": EXTRACT_STEP,
            "invoice_id": invoice_id,
            "variant": None if result is None else result.variant,
            "decoder": None if result is None else result.decoder,
            "qr": None if result is None else result.qr,
            "ocr": None if result is None else result.ocr,
            "rule_id": rule_id,
            "duration_ms": int((time.perf_counter() - started) * 1000),
        },
    )
