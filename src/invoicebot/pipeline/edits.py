"""Parse and apply the ``campo=valor`` edits a sender types in chat (R-3.5, D97).

An edit line names one invoice field and its new value. Aliases shorten the field's
name, ``motivo``/``descripcion`` stay with :mod:`invoicebot.pipeline.overrides`, and
each value is normalised here so the caller stores a canonical reading field. A value
the field's rule rejects becomes an :class:`EditError` that names the business rule
when there is one; the caller answers with the first error and changes nothing.
:func:`apply_edits` stores the accepted fields on the invoice the message targets and
re-routes it, so the route handler validates the new values and sends the summary again;
a ``PENDING_USER`` invoice is unparked first (D94).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from types import MappingProxyType
from typing import Any, Final

from psycopg import AsyncConnection

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.extract.confirm import without_sunat
from invoicebot.extract.fields import (
    DNI_DOCUMENT_TYPE,
    FULL_CONFIDENCE,
    REQUIRED,
    RUC_DOCUMENT_TYPE,
    Field,
    Reading,
    finite_decimal,
)
from invoicebot.extract.validate import (
    DNI_LENGTH,
    RULE_BAD_DATE,
    RULE_BAD_RUC,
    buyer_number_fits,
    check_issuer,
    check_serie,
)
from invoicebot.pipeline.extract import ROUTE_STEP
from invoicebot.pipeline.fetch_key import correct_key
from invoicebot.pipeline.key_data import awaiting_key
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.pipeline.overrides import (
    MAX_OVERRIDE_CHARS,
    OVERRIDE_KEYS,
    edit_target,
    without_accents,
)
from invoicebot.pipeline.questions import (
    CAP_ASKED_KEY,
    CAP_TOTAL_KEY,
    RULE_BUYER,
    RULE_TIPO,
    RULE_XML_BUYER,
    XML_BUYER_KEY,
    XML_SEEN_KEY,
    unreadable_buttons,
)
from invoicebot.pipeline.route import NATURAL_KEY_FIELDS
from invoicebot.pipeline.unreadable import ALIASES, RULE_UNREADABLE, unreadable_text
from invoicebot.queue import outbox
from invoicebot.queue.jobs import enqueue
from invoicebot.ruc import is_valid_ruc
from invoicebot.rules.messages_es import (
    EDIT_INVALID,
    EDIT_LATE,
    MESSAGES,
    fields_desc,
    state_desc,
)
from invoicebot.states import (
    CONFIRMING,
    EDITABLE,
    EXTRACT_FAILED,
    MANUAL_REQUIRED,
    PENDING_USER,
    ROUTING,
    WAITING_CAPTCHA,
)
from invoicebot.store import captchas
from invoicebot.store.flow_b import PERUNIO_CHOSEN, load_flow_data, merge_flow_data
from invoicebot.store.invoices import (
    clear_editing,
    clear_sunat_status,
    drop_documents,
    get_state_rule,
    get_waiting,
    load_reading,
    save_reading,
    set_state,
    start_fetch_round,
    unpark,
)
from invoicebot.sunat.key_text import KeyText
from invoicebot.text import replace_unsafe_chars

#: The most edit lines one message may carry; later lines each get an error.
MAX_EDIT_LINES = 10
#: The document type implied by a serie's first letter (R-3.5, D97).
TIPO_BY_SERIE_PREFIX: Mapping[str, str] = {"F": "01", "B": "03"}
#: The stored routing answers (D92) each edited field invalidates: the flow, the buyer
#: check and the cap follow the buyer, the brand the issuer and serie, the cap the total (R-3.5).
STALE_ANSWERS: Mapping[str, frozenset[str]] = {
    "num_doc_adq": frozenset({"flow", "buyer_ok", "cap_ok", CAP_TOTAL_KEY, XML_BUYER_KEY}),
    "ruc_emisor": frozenset({"comercio", XML_BUYER_KEY, XML_SEEN_KEY}),
    "tipo": frozenset({XML_BUYER_KEY, XML_SEEN_KEY}),
    "serie": frozenset({"comercio", XML_BUYER_KEY, XML_SEEN_KEY}),
    "numero": frozenset({XML_BUYER_KEY, XML_SEEN_KEY}),
    "total": frozenset({"cap_ok", CAP_TOTAL_KEY}),
}
#: A change to one of these means other documents, so the ones already stored are dropped (D246).
_DOCUMENT_FIELDS: Final = frozenset({*NATURAL_KEY_FIELDS, "num_doc_adq"})
#: [Confirmar] was said of the values as they were, and a cap question asked at delivery is
#: left behind by the edit's new round, so any changed value drops both (D126, R-7.13).
_STALE_ON_ANY_EDIT: Final = frozenset({"confirmed", CAP_ASKED_KEY})
#: The field each doubt question asks about; answering it with the value read still routes (D246).
_DOUBT_FIELDS: Final = {RULE_BUYER: "num_doc_adq", RULE_TIPO: "tipo"}
_DATE_PATTERN = re.compile(r"([0-9]{2})[/-]([0-9]{2})[/-]([0-9]{4})")
#: At most 10 integer digits, since ``invoices.total`` is ``NUMERIC(12,2)`` (R-3.5).
_TOTAL_PATTERN = re.compile(r"[0-9]{1,10}(?:[.,][0-9]{1,2})?")
#: Where a further ``key=value`` pair starts after whitespace in one edit line (D188).
_PAIR_START_PATTERN = re.compile(r"(?<!\S)([^\s=]+)=")
#: The longest edit line read; a longer one is one error, before any pattern runs on it.
_MAX_LINE_CHARS = MAX_EDIT_LINES * (MAX_OVERRIDE_CHARS + 32)

_Validator = Callable[[str], tuple[str | None, str | None]]


@dataclass(frozen=True)
class EditError:
    """One edit line the parse rejected, with the rule and field it concerns (R-3.5)."""

    rule_id: str | None
    line: str
    field: str | None
    value: str


@dataclass(frozen=True)
class Edits:
    """The canonical fields and the rejected lines of one edit message (R-3.5, D97).

    ``tipo_inferred`` says ``fields["tipo"]`` came from the serie's first letter, not the sender.
    """

    fields: Mapping[str, str]
    errors: tuple[EditError, ...]
    tipo_inferred: bool = False


@dataclass(frozen=True)
class _KeyEdit:
    """The key invoice an edit targets, as :func:`apply_fields` found it."""

    invoice_id: int
    state: str
    key: KeyText
    timezone: str | None
    key_downloads: bool


#: The document types a serie's first letter never implies: credit and debit notes.
NOTE_TIPOS = frozenset({"07", "08"})
#: BR-E09_ok: one field's answer matched the reading and is confirmed (D215).
RULE_FIELD_CONFIRMED = "BR-E09_ok"
#: BR-K07: no document can be downloaded by its key, so none is corrected (E-D660).
RULE_NO_KEY_DOWNLOADS = "BR-K07"


def parse_edits(text: str) -> Edits:
    """Return the fields and errors of the ``campo=valor`` lines in ``text`` (R-3.5, D97, D188).

    A line without ``=`` is ignored. Keys are case-insensitive and accent-free after
    ``strip``; ``motivo`` and ``descripcion`` are skipped. A line whose first key is
    known may carry several pairs, each starting at a known key after whitespace, and
    each pair counts as one assignment (D188). Assignments past :data:`MAX_EDIT_LINES`
    and values longer than :data:`MAX_OVERRIDE_CHARS` are errors, and so is a line longer
    than ``_MAX_LINE_CHARS`` as a whole. A serie without a
    well-formed ``tipo`` gets one from its first letter.
    """
    fields: dict[str, str] = {}
    errors: list[EditError] = []
    assignments = 0
    for raw in text.splitlines():
        if "=" not in raw:
            continue
        if len(raw) > _MAX_LINE_CHARS:
            assignments += 1
            errors.append(EditError(None, raw[:MAX_OVERRIDE_CHARS], None, raw))
            continue
        for line in _split_pairs(raw.strip()):
            assignments += 1
            key, _, raw_value = line.partition("=")
            name = _canonical_key(key)
            value = raw_value.strip()
            if name in OVERRIDE_KEYS:
                continue
            if assignments > MAX_EDIT_LINES or len(value) > MAX_OVERRIDE_CHARS:
                errors.append(EditError(None, line, name, value))
            elif name is None:
                errors.append(EditError(None, line, None, value))
            else:
                _apply(fields, errors, name, line, value)
    inferred = _infer_tipo(fields)
    return Edits(MappingProxyType(fields), tuple(errors), inferred)


def parse_field(name: str, value: str) -> Edits:
    """Return ``value`` validated as the one field ``name``, never read as an edit line (D215).

    ``value`` is a typed or pressed answer, so an ``=`` in it is part of the value and never
    starts another field. A value over :data:`MAX_OVERRIDE_CHARS` or on more than one line is
    an error that echoes the value. A serie without a well-formed ``tipo`` gets one from its
    first letter, as in :func:`parse_edits`.
    """
    fields: dict[str, str] = {}
    errors: list[EditError] = []
    text = value.strip()
    if len(text.splitlines()) > 1 or len(text) > MAX_OVERRIDE_CHARS:
        errors.append(EditError(None, text, name, text))
    else:
        _apply(fields, errors, name, text, text)
    inferred = _infer_tipo(fields)
    return Edits(MappingProxyType(fields), tuple(errors), inferred)


def _split_pairs(line: str) -> list[str]:
    """Return the ``key=value`` pair texts of one stripped edit line (D188).

    A line whose first key is unknown is one pair, so it fails validation as a whole; a
    free-text key (``motivo``, ``descripcion``) keeps the rest of the line as its value.
    Otherwise a further pair starts after whitespace at a word :func:`_canonical_key`
    knows followed by ``=``, and its value runs up to the next pair's start.
    """
    first_key = _canonical_key(line.partition("=")[0])
    if first_key is None or first_key in OVERRIDE_KEYS:
        return [line]
    starts = [0]
    for match in _PAIR_START_PATTERN.finditer(line):
        if match.start() > 0 and _canonical_key(match.group(1)) is not None:
            starts.append(match.start())
    pairs: list[str] = []
    for index, start in enumerate(starts):
        end = starts[index + 1] if index + 1 < len(starts) else len(line)
        pairs.append(line[start:end].strip())
    return pairs


async def apply_edits(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    edits: Edits,
    *,
    timezone: str | None = None,
    key_downloads: bool,
) -> int | None:
    """Store accepted edits on their target invoice and send it back to routing (R-3.5, D97).

    The target is the message's edit target (the quoted invoice, else the profile's newest
    open one). No target changes nothing and returns None. A rejected line gets the first
    error's text and changes nothing. A ``PENDING_USER`` invoice is unparked first, so the
    edit applies to the state it was waiting in (D94). A state outside ``EDITABLE`` gets
    ``EDIT_LATE``. From ``EXTRACT_FAILED`` a reading still missing a required field gets
    BR-E01 and one with a bad issuer RUC gets BR-E02, and both stay; any other accepted
    edit stores its fields with source ``user``,
    drops the stored answers that depended on an edited field (so routing asks only those
    again, R-3.5) and moves to ``ROUTING`` with a ``route`` job, all in the caller's
    transaction. An [Editar] pin on the invoice is cleared once its fields are stored (D90).
    With ``key_downloads`` False a key correction answers BR-K07 instead (E-D660).
    """
    invoice_id = await edit_target(conn, msg)
    if invoice_id is None:
        return None
    if edits.errors:
        await _reply_error(conn, msg, invoice_id, edits.errors[0])
        return invoice_id
    return await apply_fields(conn, msg, invoice_id, edits, timezone=timezone, key_downloads=key_downloads)


async def answer_field(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    invoice_id: int,
    field: str,
    text: str,
) -> None:
    """Validate ``text`` as the value of the pinned ``field`` and apply it (BR-E02, BR-E03, D215).

    A rejected value gets the edit error's text and the pin stays, so the sender can answer again.
    """
    edits = parse_field(field, text)
    if edits.errors:
        await _reply_error(conn, msg, invoice_id, edits.errors[0])
        return
    await apply_fields(conn, msg, invoice_id, edits)


async def apply_fields(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    invoice_id: int,
    edits: Edits,
    *,
    timezone: str | None = None,
    key_downloads: bool = False,
) -> int:
    """Store the validated fields of ``edits`` on ``invoice_id``, route again or confirm them (R-3.5, D215).

    The state rules are those of :func:`apply_edits`. Outside ``EXTRACT_FAILED``, fields that
    all equal the stored reading's values are only confirmed: they are saved with source
    ``user``, the pin is cleared and ``BR-E09_ok`` is sent; answers, state and jobs stay.
    A parked invoice then asks its stored question again, so the chat does not end on the
    confirmation (D226). A key invoice with no file has nothing to route: see :func:`_edit_key`.
    """
    editable = await _editable_state(conn, msg, invoice_id)
    if editable is None:
        return invoice_id
    state, parked_rule = editable
    fields = edits.fields
    key = await awaiting_key(conn, invoice_id)
    if key is not None:
        await _edit_key(conn, msg, _KeyEdit(invoice_id, state, key, timezone, key_downloads), edits)
        return invoice_id
    stored = await load_reading(conn, invoice_id)
    reading = _edited_reading(stored, fields)
    if _changes_asked(stored, fields):
        reading = without_sunat(reading, fields)
        await clear_sunat_status(conn, invoice_id)
    await save_reading(conn, invoice_id, reading)
    confirms_only = state != EXTRACT_FAILED and _unchanged(stored, fields)
    if confirms_only and not await _answers_doubt(conn, invoice_id, state, fields):
        await clear_editing(conn, invoice_id)
        text = MESSAGES[RULE_FIELD_CONFIRMED].format(fields_desc=fields_desc(list(fields)))
        await _reply(conn, msg, invoice_id, text, rule_id=RULE_FIELD_CONFIRMED)
        if parked_rule is not None:
            await outbox.requeue_last(
                conn, invoice_id, parked_rule, timedelta(0), channel=msg.channel, to=msg.profile_id
            )
        return invoice_id
    await _drop_stale_answers(conn, invoice_id, fields)
    changed = {
        name for name in _DOCUMENT_FIELDS & set(fields) if not _unchanged(stored, {name: fields[name]})
    }
    if changed:
        # Uploads were matched against the old key, which a new buyer alone does not change.
        uploaded = bool(changed & set(NATURAL_KEY_FIELDS))
        await drop_documents(conn, invoice_id, uploaded=uploaded, rule_id=RULE_XML_BUYER)
    if state == EXTRACT_FAILED and (problem := _still_failed(invoice_id, reading)):
        # The pin stays: the reply asks for more fields of this same invoice (D90).
        rule_id, text = problem
        # /pendientes repeats the stored rule's question, so it must be the one asked now.
        await set_state(conn, invoice_id, EXTRACT_FAILED, rule_id=rule_id, expected=state)
        await _reply(conn, msg, invoice_id, text, rule_id=rule_id, buttons=unreadable_buttons(invoice_id))
        return invoice_id
    await clear_editing(conn, invoice_id)
    if state == WAITING_CAPTCHA:
        # The ask was for the old values: drop it, so its try does not count and its answer lands nowhere.
        # shortcut: its image stays until housekeeping removes the invoice's folder (no data dir here).
        await captchas.delete(conn, invoice_id)
        await start_fetch_round(conn, invoice_id)
    # The Perunio choice belonged to the round this edit ends: the new round runs the flow as set (R-S5).
    if (await load_flow_data(conn, invoice_id)).get(PERUNIO_CHOSEN):
        await merge_flow_data(conn, invoice_id, {PERUNIO_CHOSEN: False})
    await set_state(conn, invoice_id, ROUTING, expected=state)
    await enqueue(conn, invoice_id, ROUTE_STEP)
    return invoice_id


def _still_failed(invoice_id: int, reading: Reading) -> tuple[str, str] | None:
    """Return the rule and text a reading still fails with, or None when it can route (BR-E01, BR-E02)."""
    if reading.missing_required():
        return RULE_UNREADABLE, unreadable_text(invoice_id, reading)
    ruc = reading.fields["ruc_emisor"].value
    if (rule_id := check_issuer(ruc)) is None:
        return None
    return rule_id, MESSAGES[rule_id].format(ruc=ruc)


async def _edit_key(conn: AsyncConnection[Any], msg: InboundMessage, target: _KeyEdit, edits: Edits) -> None:
    """Correct the key of an invoice that waits for the sender, or answer ``EDIT_LATE`` (R-S12).

    Only the four key fields can change, and only in ``MANUAL_REQUIRED``. ``timezone`` dates the
    duplicate answer; only a typed edit carries it, the one way to edit an invoice with no summary.
    A credit or debit note keeps its tipo when the serie changes, since the tipo a serie implies is
    an invoice's or a boleta's and would buy another document. A typed tipo wins (R-S9).
    Where nothing can be downloaded by key the answer is BR-K07 and nothing changes (E-D660).
    """
    fields = edits.fields
    other = set(fields) - set(NATURAL_KEY_FIELDS)
    if target.timezone is None or target.state != MANUAL_REQUIRED or other:
        text = EDIT_LATE.format(id=target.invoice_id, state_desc=state_desc(target.state))
        await _reply(conn, msg, target.invoice_id, text)
        return
    if not target.key_downloads:
        text = MESSAGES[RULE_NO_KEY_DOWNLOADS]
        await _reply(conn, msg, target.invoice_id, text, rule_id=RULE_NO_KEY_DOWNLOADS)
        return
    old = target.key
    keeps_tipo = old.tipo in NOTE_TIPOS and edits.tipo_inferred
    key = KeyText(
        ruc=fields.get("ruc_emisor", old.ruc),
        tipo=old.tipo if keeps_tipo else fields.get("tipo", old.tipo),
        serie=fields.get("serie", old.serie),
        numero=fields.get("numero", old.numero),
    )
    await clear_editing(conn, target.invoice_id)
    await correct_key(conn, msg, target.invoice_id, key, target.timezone)


async def _editable_state(
    conn: AsyncConnection[Any], msg: InboundMessage, invoice_id: int
) -> tuple[str, str | None] | None:
    """Return ``(state, parked rule id)`` after unparking, or None after replying ``EDIT_LATE`` (D94, D97).

    The rule id is the question the invoice was parked on, None when it was not parked (D226).
    """
    state = await _state_of(conn, invoice_id)
    parked_rule = None
    if state == PENDING_USER:
        waiting = await get_waiting(conn, invoice_id)
        parked_rule = None if waiting is None else waiting[1]
        await unpark(conn, invoice_id)
        state = await _state_of(conn, invoice_id)
    if state not in EDITABLE:
        text = EDIT_LATE.format(id=invoice_id, state_desc=state_desc(state))
        await _reply(conn, msg, invoice_id, text)
        return None
    return state, parked_rule


async def _state_of(conn: AsyncConnection[Any], invoice_id: int) -> str:
    """Return the invoice's state, or raise when it does not exist."""
    current = await get_state_rule(conn, invoice_id)
    if current is None:
        raise RuntimeError(f"invoice {invoice_id} does not exist")
    return current[0]


async def _answers_doubt(
    conn: AsyncConnection[Any], invoice_id: int, state: str, fields: Mapping[str, str]
) -> bool:
    """Return whether ``fields`` answer the open BR-R04 or BR-R12 question, so it routes again (D246)."""
    if state != CONFIRMING:
        return False
    current = await get_state_rule(conn, invoice_id)
    return current is not None and _DOUBT_FIELDS.get(current[1] or "") in fields


def _changes_asked(reading: Reading | None, fields: Mapping[str, str]) -> bool:
    """Return whether an edit gives a value SUNAT is asked about a different one (D244)."""
    return not _unchanged(reading, {name: value for name, value in fields.items() if name in REQUIRED})


def _unchanged(reading: Reading | None, fields: Mapping[str, str]) -> bool:
    """Return whether every field already holds that value in the stored reading (D215)."""
    if reading is None:
        return False
    return all(
        name in reading.fields and _same_value(name, reading.fields[name].value, value)
        for name, value in fields.items()
    )


def _same_value(name: str, stored: str, typed: str) -> bool:
    """Compare two field values, amounts as numbers so ``45.5`` is ``45.50`` (BR-E09)."""
    if name == "total":
        amount = finite_decimal(stored)
        return amount is not None and amount == finite_decimal(typed)
    return stored == typed


async def _drop_stale_answers(
    conn: AsyncConnection[Any],
    invoice_id: int,
    edited: Mapping[str, str],
) -> None:
    """Remove [Confirmar] and the answers the edited fields invalidate (R-3.5, D92, D126)."""
    stale = _STALE_ON_ANY_EDIT.union(*(STALE_ANSWERS.get(name, frozenset()) for name in edited))
    stored = (await load_flow_data(conn, invoice_id)).get("answers")
    if not isinstance(stored, dict):
        return
    kept = {key: value for key, value in stored.items() if key not in stale}
    await merge_flow_data(conn, invoice_id, {"answers": kept})


def _edited_reading(reading: Reading | None, edits: Mapping[str, str]) -> Reading:
    """Return the stored reading with each edited field given source ``user`` (D97).

    An invoice with no stored reading, such as one in ``EXTRACT_FAILED`` for an unreadable
    photo, starts from an empty reading and keeps no document URL.
    """
    base = Reading(fields={}, document_url=None) if reading is None else reading
    user_fields = {name: Field(value, "user", FULL_CONFIDENCE) for name, value in edits.items()}
    total = base.fields.get("total")
    if "total" in edits and total is not None and _same_value("total", total.value, edits["total"]):
        user_fields["total"] = Field(total.value, "user", FULL_CONFIDENCE)
    if "num_doc_adq" in edits:
        user_fields["tipo_doc_adq"] = _buyer_type(base, edits["num_doc_adq"])
    return replace(base, fields={**base.fields, **user_fields})


def _buyer_type(reading: Reading, num_doc: str) -> Field:
    """Return the document type of the typed buyer number (BR-R03, BR-R10).

    The read type stays when the number is the one read and fits it; else eight digits are a
    DNI and eleven a RUC, the only lengths an edit accepts.
    """
    kind = reading.value("tipo_doc_adq")
    if kind is None or num_doc != reading.value("num_doc_adq") or not buyer_number_fits(kind, num_doc):
        kind = DNI_DOCUMENT_TYPE if len(num_doc) == DNI_LENGTH else RUC_DOCUMENT_TYPE
    return Field(kind, "user", FULL_CONFIDENCE)


def error_text(error: EditError) -> str:
    """Return the reply text for one rejected edit line (BR-E02, BR-E03, R-3.5, R-12.8).

    The invalid-line reply echoes the line with its unsafe characters replaced and
    capped at :data:`MAX_OVERRIDE_CHARS`, so untrusted text cannot carry controls into
    the answer (R-12.8).
    """
    if error.rule_id == RULE_BAD_RUC:
        return MESSAGES[RULE_BAD_RUC].format(ruc=_echo(error.value))
    if error.rule_id == RULE_BAD_DATE:
        return MESSAGES[RULE_BAD_DATE].format(fecha=_echo(error.value))
    return EDIT_INVALID.format(line=_echo(error.line))


def _echo(text: str) -> str:
    """Return untrusted ``text`` with unsafe characters replaced, capped for a reply (R-12.8)."""
    return replace_unsafe_chars(text)[:MAX_OVERRIDE_CHARS]


async def _reply_error(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    invoice_id: int,
    error: EditError,
) -> None:
    """Queue the text for the first rejected edit line (BR-E02, BR-E03, R-3.5)."""
    await _reply(conn, msg, invoice_id, error_text(error), rule_id=error.rule_id)


async def _reply(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    invoice_id: int,
    text: str,
    *,
    rule_id: str | None = None,
    buttons: Sequence[Button] = (),
) -> None:
    """Queue one reply to the message's sender in the caller's transaction."""
    await queue_message(
        conn,
        Addressee(msg.channel, msg.profile_id),
        text,
        invoice_id=invoice_id,
        rule_id=rule_id,
        buttons=buttons,
    )


def _apply(
    fields: dict[str, str],
    errors: list[EditError],
    name: str,
    line: str,
    value: str,
) -> None:
    """Validate one line's value and store it, or record its error (R-3.5)."""
    normalized, rule_id = _VALIDATORS[name](value)
    if normalized is None:
        errors.append(EditError(rule_id, line, name, value))
    else:
        fields[name] = normalized


def _infer_tipo(fields: dict[str, str]) -> bool:
    """Add ``tipo`` from the serie's first letter when the sender gave none (D97); report if added."""
    serie = fields.get("serie")
    if serie is None or "tipo" in fields:
        return False
    tipo = TIPO_BY_SERIE_PREFIX.get(serie[0])
    if tipo is None:
        return False
    fields["tipo"] = tipo
    return True


def _canonical_key(key: str) -> str | None:
    """Return the canonical field name for ``key``, or None when the key is unknown (D97)."""
    name = without_accents(key.strip().lower())
    if name in OVERRIDE_KEYS or name in _VALIDATORS:
        return name
    return ALIASES.get(name)


def _ruc(value: str) -> tuple[str | None, str | None]:
    """Return the RUC, or BR-E02 when its check digit fails (BR-E02)."""
    if not is_valid_ruc(value):
        return None, RULE_BAD_RUC
    return value, None


def _num_doc(value: str) -> tuple[str | None, str | None]:
    """Return the buyer document, accepted at 8 or 11 digits (R-3.5)."""
    if len(value) in (8, 11) and value.isascii() and value.isdigit():
        return value, None
    return None, None


def _fecha(value: str) -> tuple[str | None, str | None]:
    """Return the date in ISO form, or BR-E03 when it is malformed or impossible (BR-E03)."""
    match = _DATE_PATTERN.fullmatch(value)
    if match is None:
        return None, RULE_BAD_DATE
    day, month, year = (int(part) for part in match.groups())
    try:
        return date(year, month, day).isoformat(), None
    except ValueError:
        return None, RULE_BAD_DATE


def _total(value: str) -> tuple[str | None, str | None]:
    """Return the amount with a dot, at most two decimals, or an error (R-3.5)."""
    if _TOTAL_PATTERN.fullmatch(value) is None:
        return None, None
    return value.replace(",", "."), None


def _serie(value: str) -> tuple[str | None, str | None]:
    """Return the serie upper-cased, or an error when it does not match (R-2.4)."""
    upper = value.upper()
    if not check_serie(upper):
        return None, None
    return upper, None


def _numero(value: str) -> tuple[str | None, str | None]:
    """Return the 1-8 digit number without leading zeros, or an error (R-3.5)."""
    if not 1 <= len(value) <= 8 or not value.isascii() or not value.isdigit():
        return None, None
    return value.lstrip("0") or "0", None


def _tipo(value: str) -> tuple[str | None, str | None]:
    """Return the document type, accepted only as 01 or 03 (R-3.5)."""
    if value in ("01", "03"):
        return value, None
    return None, None


_VALIDATORS: Mapping[str, _Validator] = {
    "ruc_emisor": _ruc,
    "num_doc_adq": _num_doc,
    "fecha_emision": _fecha,
    "total": _total,
    "serie": _serie,
    "numero": _numero,
    "tipo": _tipo,
}
