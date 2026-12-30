"""Chat commands: parse them, answer ``/ayuda`` and resolve the invoice they name (R-10).

A text starting with ``/`` is a command, handled before edits and overrides. A command
acts only on the sender profile's own invoices unless the sender is an admin; an id that
does not exist and one belonging to another profile get the same BR-S07 answer, so ids
cannot be probed (R-10.1). Everything here happens in the caller's transaction.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import Any, Protocol

from psycopg import AsyncConnection

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.channels.buttons import command_button_id
from invoicebot.config.checks import BUTTON_TITLE_MAX
from invoicebot.config.models import Flow
from invoicebot.extract.fields import REQUIRED
from invoicebot.net.taught_url import TaughtUrlError
from invoicebot.pipeline.actions import FieldAskSetup, cancel_invoice
from invoicebot.pipeline.deliver import DELIVER_STEP
from invoicebot.pipeline.flow_docs import perunio_offerable, perunio_retryable, without_held_pdf
from invoicebot.pipeline.manual_message import RULE_EXHAUSTED
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.pipeline.payments import pagado
from invoicebot.pipeline.questions import RULE_DOCS_NEEDED, RULE_REPROCESS
from invoicebot.pipeline.resume import retry_delivery, retry_documents, retry_reading
from invoicebot.pipeline.review import REVIEW_ASKED_KEY
from invoicebot.pipeline.status import status_text
from invoicebot.pipeline.teach import TeachContext, TeachSetup, teach
from invoicebot.queue import outbox
from invoicebot.queue.jobs import enqueue
from invoicebot.rules.messages_es import (
    BUTTON_MY_INVOICES,
    CANCEL_LATE,
    COMMAND_NEEDS_ID,
    COMMAND_PICK,
    COMMAND_PICK_NONE,
    COMMAND_PICK_TITLE,
    COMMAND_PICK_TITLE_SHORT,
    ESTADO_HINT,
    ESTADO_NONE,
    GAP_IGNORED,
    GAP_UNKNOWN,
    GAPS_EMPTY,
    GAPS_HEADER,
    GAPS_ISSUE,
    GAPS_LINE,
    GAPS_TRUNCATED,
    HELP_AYUDA,
    HELP_CANCELAR,
    HELP_ESTADO,
    HELP_GAP,
    HELP_GAPS,
    HELP_HEADER,
    HELP_PAGADO,
    HELP_PENDIENTES,
    HELP_PERUNIO,
    HELP_PORTAL,
    HELP_REPROCESAR,
    HELP_RESET,
    HELP_REVISAR,
    HELP_SALUD,
    KIND_DESC,
    MESSAGES,
    PENDING_BATCH_LINE,
    PENDING_BOUNCED_LINE,
    PENDING_FILES_HINT,
    PENDING_HEADER,
    PENDING_LINE,
    PENDING_MISSING,
    PENDING_MORE,
    PENDING_NO_ISSUER,
    PENDING_NONE,
    PERUNIO_MAIL_STOPPED_LINE,
    REPROCESS_NOT_ALLOWED,
    REPROCESS_STARTED,
    REPROCESS_TOO_SOON,
    RESET_BUSY,
    RESET_PREVIEW,
    RESET_STARTED,
    RESET_UNAVAILABLE,
    REVIEW_STARTED,
    SALUD_FAILING,
    SALUD_LOOPING,
    SALUD_OK,
    docs_desc,
    fields_desc,
    state_desc,
)
from invoicebot.states import (
    BATCHED,
    CANCELLABLE,
    DELIVERING,
    EXTRACT_FAILED,
    FAILED,
    FETCHING_DOCS,
    MANUAL_REQUIRED,
    PENDING_USER,
)
from invoicebot.store import padron
from invoicebot.store.flow_b import (
    FAILED_BATCH_STATE,
    PERUNIO_CHOSEN,
    PREPARED_BATCH_STATE,
    REVIEW_BATCH_STATE,
    get_batch_state,
    merge_flow_data,
)
from invoicebot.store.gaps import GapRow, ignore_gap, open_gaps
from invoicebot.store.invoices import (
    InvoiceHead,
    PendingRow,
    fetch_round_started_within,
    get_file_path,
    get_state_rule,
    list_pending,
    list_recent,
    list_recent_in,
    load_flow,
    load_invoice_head,
    load_reading,
    lock_invoice,
    set_state,
)
from invoicebot.store.mail_jobs import has_mail_job

#: Rule that answers an id the sender cannot see, whether it exists or not (BR-S07).
RULE_NOT_FOUND = "BR-S07"

#: Rules that answer /perunio: the XML was asked of Perunio, or it cannot be (BR-F32, BR-F33).
RULE_PERUNIO_ASKED = "BR-F32"
RULE_PERUNIO_NOT_ALLOWED = "BR-F33"

#: Rule that answers /revisar for an invoice with no prepared mail to review (D194).
RULE_NO_REVIEW = "BR-D22"
#: The most digits an invoice id may have; any 18-digit number fits a BIGINT (R-12.8).
MAX_ID_DIGITS = 18
#: A RUC's exact number of digits (R-11.4).
RUC_DIGITS = 11
#: How long a prepared batch waits before ``/pendientes`` mentions it (S11.4).
PREPARED_REMIND_DAYS = 2
#: The most lines ``/pendientes`` lists before it counts the rest (S11.4).
MAX_PENDING_LINES = 20
#: How many invoices ``/estado`` with no id lists, newest first (D188).
ESTADO_RECENT = 5
#: How many parked questions ``/pendientes`` sends again in one answer (S4.8).
PENDING_REQUEUES = 3
#: The least time between two sends of the same parked question (S4.8, D94).
PENDING_REQUEUE_INTERVAL = timedelta(minutes=10)
#: The most open gaps ``/gaps`` lists before it says there are more (S8.9, D139).
MAX_GAP_LINES = 20
#: The ``/gap`` argument that ignores a gap (S8.9, D139).
GAP_IGNORE_ARG = "ignorar"
#: The ``/reiniciar`` argument that confirms the reset; the case matters (D229).
RESET_CONFIRM_ARG = "BORRAR"
#: The states ``/reprocesar`` with no id lists and :func:`_requeue` acts on (S4.9, D96, D226).
REPROCESS_STATES: frozenset[str] = frozenset({FAILED, MANUAL_REQUIRED, BATCHED, FETCHING_DOCS})
#: The states whose ``/reprocesar`` starts a fetch round, so ``reprocess_min_interval_s`` brakes it (D226).
FETCH_ROUND_STATES: frozenset[str] = frozenset({FAILED, MANUAL_REQUIRED, FETCHING_DOCS})


@dataclass(frozen=True)
class PaymentFlow:
    """The flow whose payments a sender may record (R-7.12): its id and reimbursement cap."""

    flow_id: str
    cap: Decimal | None


class Resetter(Protocol):
    """The reset ``/reiniciar`` drives (D229); an implementation must not block the caller in ``start``."""

    async def preview(self) -> int:
        """Return how many invoices a reset would delete."""
        ...

    def start(self, addressee: Addressee) -> bool:
        """Start the reset in the background, answering ``addressee`` when it ends, and return True.

        Return False, starting nothing, when a reset is already running.
        """
        ...


@dataclass(frozen=True)
class CommandContext:
    """What a command needs beyond its message: admins, the timezone, the payment flow and teaching.

    ``reprocess_min_interval_s`` is the least time between two fetch rounds that
    ``/reprocesar`` may start; 0 means no wait (D171). No default, so a new entry
    point cannot drop D171's brake. ``review_flows`` names the flows whose mailer
    sends only after a review, the ones ``/revisar`` may act on (D194).
    """

    admins: frozenset[str]
    timezone: str
    reprocess_min_interval_s: int
    payment_flow: PaymentFlow | None = None
    teach: TeachSetup | None = None
    review_flows: frozenset[str] = frozenset()
    reset: Resetter | None = None
    looping: Callable[[], list[str]] | None = None
    failing: Callable[[], list[str]] | None = None
    #: Perunio can run: a real port and its key, the owner's SUNAT switch off (BR-F32, E-D660).
    perunio_runs: bool = False
    #: The flows and resolver the fetch round uses: /perunio names its documents from them (R-S5).
    field_ask: FieldAskSetup | None = None


#: A command applied in the caller's transaction: its connection, sender, argument and context.
type Handler = Callable[[AsyncConnection[Any], InboundMessage, str, CommandContext], Awaitable[None]]


@dataclass(frozen=True)
class Command:
    """One chat command: the handler it runs, its help line and who may run it."""

    handler: Handler
    help: str
    admin_only: bool = False


def parse_command(text: str) -> tuple[str, str] | None:
    """Return a leading ``/name`` and its argument, or None when the text is not a command.

    The name is lower-cased, so ``/AYUDA`` is ``/ayuda``; the argument is the rest of the
    text, stripped. A bare ``/`` names nothing and is not a command.
    """
    stripped = text.strip()
    if not stripped.startswith("/"):
        return None
    parts = stripped[1:].split(maxsplit=1)
    if not parts:
        return None
    return parts[0].lower(), parts[1].strip() if len(parts) == 2 else ""


async def handle_command(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    name: str,
    arg: str,
    *,
    context: CommandContext,
) -> None:
    """Run the named command in the caller's transaction.

    An unknown name, or an admin command from a sender who is not an admin, answers
    the help exactly alike (R-10.1).
    """
    is_admin = msg.profile_id in context.admins
    command = COMMANDS.get(name)
    if command is None or (command.admin_only and not is_admin):
        await _reply(conn, msg, None, help_text(is_admin))
        return
    await command.handler(conn, msg, arg, context)


async def resolve_target(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    command: str,
    arg: str,
    admins: frozenset[str],
) -> tuple[int, InvoiceHead] | None:
    """Resolve the invoice a command names, queueing its refusal and returning None.

    ``arg`` is ``12`` or ``#12``; anything else asks for the id. An invoice that does not
    exist, or belongs to another profile while the sender is not an admin, gets the same
    BR-S07 answer (R-10.1).
    """
    invoice_id = _invoice_id(arg)
    if invoice_id is None:
        await _reply(conn, msg, None, COMMAND_NEEDS_ID.format(command=command))
        return None
    head = await load_invoice_head(conn, invoice_id)
    if head is None or (head.profile_id != msg.profile_id and msg.profile_id not in admins):
        await _reply(
            conn,
            msg,
            RULE_NOT_FOUND,
            MESSAGES[RULE_NOT_FOUND].format(id=invoice_id),
            buttons=[Button(id=command_button_id("estado"), title=BUTTON_MY_INVOICES)],
        )
        return None
    return invoice_id, head


def help_text(is_admin: bool) -> str:
    """Return the help: the header followed by each command's line, in command order.

    An admin command's line is listed only when ``is_admin`` is true, so a sender who
    cannot run it does not learn it exists (R-10.1).
    """
    lines = [command.help for _name, command in _visible(is_admin)]
    return "\n".join([HELP_HEADER, *lines])


def menu_entries(is_admin: bool) -> list[tuple[str, str]]:
    """Return the chat menu's ``(command, description)`` pairs the sender may run, in help order (D187)."""
    return [(name, command.help.partition(": ")[2]) for name, command in _visible(is_admin)]


def _visible(is_admin: bool) -> Iterator[tuple[str, Command]]:
    """Yield the commands ``is_admin`` may run, in help order (R-10.1)."""
    return ((name, command) for name, command in COMMANDS.items() if is_admin or not command.admin_only)


def _invoice_id(arg: str) -> int | None:
    """Return the invoice id in ``arg`` (``12`` or ``#12``), or None when it is not one."""
    digits = arg.removeprefix("#")
    if not (digits.isascii() and digits.isdigit()) or len(digits) > MAX_ID_DIGITS:
        return None
    return int(digits)


async def _ayuda(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    _arg: str,
    context: CommandContext,
) -> None:
    """Answer with every command the sender may run and what it does (R-10.1)."""
    await _reply(conn, msg, None, help_text(msg.profile_id in context.admins))


async def _estado(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    arg: str,
    context: CommandContext,
) -> None:
    """Answer with the invoice's :func:`status_text` (S4.9).

    With no id, list the sender's newest invoices in ``/pendientes`` line form (D188).
    A target the sender cannot see is refused by :func:`resolve_target` (R-10.1).
    """
    if not arg:
        await _list_recent(conn, msg)
        return
    target = await resolve_target(conn, msg, "estado", arg, context.admins)
    if target is None:
        return
    invoice_id, _head = target
    await _reply(conn, msg, None, await status_text(conn, invoice_id))


async def _list_recent(conn: AsyncConnection[Any], msg: InboundMessage) -> None:
    """List the sender's newest invoices, one line each, then how to see one (D188)."""
    rows = await list_recent(conn, msg.profile_id, ESTADO_RECENT)
    if not rows:
        await _reply(conn, msg, None, ESTADO_NONE)
        return
    lines = [*await _pending_lines(conn, rows), ESTADO_HINT.format(id=rows[0].id)]
    await _reply(conn, msg, None, "\n".join(lines))


async def _cancelar(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    arg: str,
    context: CommandContext,
) -> None:
    """Cancel the named invoice when its state is CANCELLABLE, or explain why not (S4.9, D96).

    With no id, list the sender's cancellable invoices as buttons (D189).
    """
    if not arg:
        await _list_choices(conn, msg, "cancelar", CANCELLABLE)
        return
    target = await resolve_target(conn, msg, "cancelar", arg, context.admins)
    if target is None:
        return
    invoice_id, head = target
    if head.state in CANCELLABLE:
        await cancel_invoice(conn, invoice_id, msg, expected=head.state)
        return
    text = CANCEL_LATE.format(id=invoice_id, state_desc=state_desc(head.state))
    await _reply(conn, msg, None, text)


async def _reprocesar(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    arg: str,
    context: CommandContext,
) -> None:
    """Restart the named invoice's fetch or failed delivery, or explain why it cannot (S4.9, D96, D171).

    With no id, list the invoices ``_requeue`` can act on as buttons (D189).
    """
    if not arg:
        await _list_choices(conn, msg, "reprocesar", REPROCESS_STATES, batch_state=FAILED_BATCH_STATE)
        return
    target = await resolve_target(conn, msg, "reprocesar", arg, context.admins)
    if target is None:
        return
    invoice_id, head = target
    if head.state in FETCH_ROUND_STATES and await fetch_round_started_within(
        conn, invoice_id, context.reprocess_min_interval_s
    ):
        await _reply(conn, msg, None, REPROCESS_TOO_SOON.format(id=invoice_id))
        return
    if await _requeue(conn, invoice_id, head.state):
        text = REPROCESS_STARTED.format(id=invoice_id)
        await _reply(conn, msg, RULE_REPROCESS, text, invoice_id=invoice_id)
        return
    text = REPROCESS_NOT_ALLOWED.format(id=invoice_id, state_desc=state_desc(head.state))
    await _reply(conn, msg, None, text)


async def _list_choices(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    command: str,
    states: frozenset[str],
    *,
    batch_state: str | None = None,
) -> None:
    """List the sender's invoices in ``states`` as buttons, or answer COMMAND_PICK_NONE (D189).

    At most :data:`ESTADO_RECENT` rows, newest first; a press of one runs the command
    with that invoice's id as its argument. ``batch_state`` keeps only the ``BATCHED``
    invoices whose batch is in it, as :func:`list_recent_in` says.
    """
    rows = await list_recent_in(conn, msg.profile_id, states, ESTADO_RECENT, batch_state=batch_state)
    if not rows:
        await _reply(conn, msg, None, COMMAND_PICK_NONE.format(verb=command))
        return
    buttons = [Button(id=command_button_id(command, str(row.id)), title=_pick_title(row)) for row in rows]
    await _reply(conn, msg, None, COMMAND_PICK.format(verb=command), buttons=buttons)


def _pick_title(row: PendingRow) -> str:
    """Return a pick button's title, short when the invoice lacks its number or it would not fit (D189)."""
    if row.serie is None or row.numero is None:
        return COMMAND_PICK_TITLE_SHORT.format(id=row.id)
    title = COMMAND_PICK_TITLE.format(id=row.id, serie=row.serie, numero=row.numero)
    if len(title) > BUTTON_TITLE_MAX:
        return COMMAND_PICK_TITLE_SHORT.format(id=row.id)
    return title


async def _requeue(conn: AsyncConnection[Any], invoice_id: int, state: str) -> bool:
    """Queue the step the invoice's state needs, returning whether there is one (S4.9, D96).

    A failed invoice that never got a flow is read again (BR-S03, D190).
    """
    if state == BATCHED:
        return await retry_delivery(conn, invoice_id)
    if state == FAILED and await load_flow(conn, invoice_id) is None:
        await retry_reading(conn, invoice_id)
        return True
    if state in REPROCESS_STATES:
        return await retry_documents(conn, invoice_id, state)
    return False


async def _pendientes(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    _arg: str,
    context: CommandContext,
) -> None:
    """List what waits on the sender and send their parked questions again (S4.8, S4.9, S11.4).

    Only the sender's own invoices are listed; a parked row shows the state it was
    waiting in (D94). The first :data:`PENDING_REQUEUES` parked invoices get their
    question sent again with the same buttons, so a lapsed question comes back, but
    one sent within :data:`PENDING_REQUEUE_INTERVAL` is not repeated (S4.8).
    """
    rows, total = await list_pending(
        conn,
        msg.profile_id,
        limit=MAX_PENDING_LINES,
        remind_days=PREPARED_REMIND_DAYS,
        waiting_batch_states=(PREPARED_BATCH_STATE, REVIEW_BATCH_STATE),
        timezone=context.timezone,
    )
    if not rows:
        await _reply(conn, msg, None, PENDING_NONE)
        return
    lines = [PENDING_HEADER, *await _pending_lines(conn, rows)]
    if total > len(rows):
        lines.append(PENDING_MORE.format(count=total - len(rows)))
    if any(row.state == MANUAL_REQUIRED for row in rows):
        lines.append(PENDING_FILES_HINT)
    await _reply(conn, msg, None, "\n".join(lines))
    await _requeue_parked(conn, msg, rows)


async def _pending_lines(conn: AsyncConnection[Any], rows: Sequence[PendingRow]) -> list[str]:
    """Return the list line of each pending row, naming a failed extraction's gaps (D188)."""
    return [_pending_line(row, missing=await _missing_text(conn, row)) for row in rows]


async def _missing_text(conn: AsyncConnection[Any], row: PendingRow) -> str | None:
    """Return ``PENDING_MISSING`` for an EXTRACT_FAILED row, or None (D188).

    A row is failed when its state or its parked ``waiting_state`` is ``EXTRACT_FAILED``.
    A row with no stored reading lacks every required field; a failed row that lacks none
    (a bad RUC, BR-E02) keeps its issuer cell.
    """
    if EXTRACT_FAILED not in (row.state, row.waiting_state):
        return None
    reading = await load_reading(conn, row.id)
    missing = REQUIRED if reading is None else reading.missing_required()
    if not missing:
        return None
    return PENDING_MISSING.format(fields_desc=fields_desc(missing))


def _pending_line(row: PendingRow, *, missing: str | None = None) -> str:
    """Return the line ``/pendientes`` lists for one invoice (S4.8, S11.4).

    ``missing`` is the issuer cell of a failed extraction, loaded by the caller so this
    stays pure (D188); every other row names its razón social or ``PENDING_NO_ISSUER``.
    """
    issuer = missing if missing is not None else row.razon_social or PENDING_NO_ISSUER
    if row.batch_bounced:
        return PENDING_BOUNCED_LINE.format(id=row.id, issuer=issuer)
    if row.state == BATCHED and row.batch_prepared_at is not None:
        return PENDING_BATCH_LINE.format(id=row.id, issuer=issuer, prepared_at=row.batch_prepared_at)
    total = "—" if row.total is None else f"{row.total:.2f}"
    state = row.waiting_state if row.state == PENDING_USER and row.waiting_state else row.state
    return PENDING_LINE.format(
        id=row.id,
        issuer=issuer,
        total=total,
        state_desc=state_desc(state),
    )


async def _requeue_parked(conn: AsyncConnection[Any], msg: InboundMessage, rows: list[PendingRow]) -> None:
    """Queue the stored question again for the first few parked invoices (S4.8, D94).

    The re-ask goes to the channel the ``/pendientes`` came from and to its sender
    (D188, R-3.7).
    """
    addressee = Addressee(msg.channel, msg.profile_id)
    requeued = 0
    for row in rows:
        if requeued == PENDING_REQUEUES:
            return
        if row.state != PENDING_USER or row.waiting_rule_id is None:
            continue
        await outbox.requeue_last(
            conn,
            row.id,
            row.waiting_rule_id,
            PENDING_REQUEUE_INTERVAL,
            channel=addressee.channel,
            to=addressee.profile_id,
        )
        requeued += 1


async def _portal(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    arg: str,
    context: CommandContext,
) -> None:
    """Propose the named issuer's portal link and ask the owner to approve it (R-11.4).

    A malformed argument answers the usage line; when teaching is not wired, the
    command is unknown and answers the help (R-10.1).
    """
    if context.teach is None:
        await _reply(conn, msg, None, help_text(msg.profile_id in context.admins))
        return
    parts = arg.split()
    if len(parts) != 2 or not _is_ruc(parts[0]):
        await _reply(conn, msg, None, HELP_PORTAL)
        return
    ruc, url = parts
    name = (await padron.names(conn, [ruc])).get(ruc)
    try:
        await teach(
            conn,
            TeachContext(
                profiles=context.teach.profiles,
                owner_profile=context.teach.owner_profile,
                sender=Addressee(msg.channel, msg.profile_id),
                resolver=context.teach.resolver,
                proposals_per_hour=context.teach.proposals_per_hour,
            ),
            int(ruc),
            name,
            url,
        )
    except TaughtUrlError:
        await _reply(conn, msg, None, HELP_PORTAL)


def _is_ruc(token: str) -> bool:
    """Return whether ``token`` is exactly :data:`RUC_DIGITS` ASCII digits (R-11.4)."""
    return token.isascii() and token.isdigit() and len(token) == RUC_DIGITS


async def _gaps(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    _arg: str,
    _context: CommandContext,
) -> None:
    """List the open or reported gaps, most recently seen first (S8.9, D139)."""
    rows = await open_gaps(conn, MAX_GAP_LINES + 1)
    if not rows:
        await _reply(conn, msg, None, GAPS_EMPTY)
        return
    lines = [GAPS_HEADER, *(_gap_line(row) for row in rows[:MAX_GAP_LINES])]
    if len(rows) > MAX_GAP_LINES:
        lines.append(GAPS_TRUNCATED)
    await _reply(conn, msg, None, "\n".join(lines))


async def _salud(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    _arg: str,
    context: CommandContext,
) -> None:
    """Name the background tasks that keep restarting or failing; the public ``/health`` does not (R-9.14)."""
    looping = [] if context.looping is None else context.looping()
    failing = [] if context.failing is None else context.failing()
    lines = []
    if looping:
        lines.append(SALUD_LOOPING.format(tasks=", ".join(looping)))
    if failing:
        lines.append(SALUD_FAILING.format(tasks=", ".join(failing)))
    await _reply(conn, msg, None, "\n".join(lines) if lines else SALUD_OK)


def _gap_line(row: GapRow) -> str:
    """Return the line ``/gaps`` lists for one gap, with its issue link when it has one (S8.9)."""
    issue = "" if row.issue_url is None else GAPS_ISSUE.format(issue_url=row.issue_url)
    return GAPS_LINE.format(
        fingerprint=row.fingerprint,
        kind=KIND_DESC.get(row.kind, row.kind),
        subject=row.subject,
        count=row.count,
        issue=issue,
    )


async def _gap(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    arg: str,
    _context: CommandContext,
) -> None:
    """Stop reporting the gap ``/gap ignorar <fingerprint>`` names (S8.9, D139).

    Any other argument answers the usage line.
    """
    parts = arg.split()
    if len(parts) != 2 or parts[0] != GAP_IGNORE_ARG:
        await _reply(conn, msg, None, HELP_GAP)
        return
    fingerprint = parts[1]
    text = GAP_IGNORED if await ignore_gap(conn, fingerprint) else GAP_UNKNOWN
    await _reply(conn, msg, None, text.format(fingerprint=fingerprint))


async def _reset(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    arg: str,
    context: CommandContext,
) -> None:
    """Preview the reset with no argument, run it on ``BORRAR``, else answer the usage line (D229)."""
    if context.reset is None:
        await _reply(conn, msg, None, RESET_UNAVAILABLE)
    elif not arg:
        count = await context.reset.preview()
        await _reply(conn, msg, None, RESET_PREVIEW.format(count=count))
    elif arg == RESET_CONFIRM_ARG:
        started = context.reset.start(Addressee(msg.channel, msg.profile_id))
        await _reply(conn, msg, None, RESET_STARTED if started else RESET_BUSY)
    else:
        await _reply(conn, msg, None, HELP_RESET)


async def _reply(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    rule_id: str | None,
    text: str,
    *,
    buttons: Sequence[Button] = (),
    invoice_id: int | None = None,
) -> None:
    """Queue ``text`` for the command's sender in the caller's transaction, on ``invoice_id`` if given."""
    to = Addressee(msg.channel, msg.profile_id)
    await queue_message(conn, to, text, invoice_id=invoice_id, rule_id=rule_id, buttons=buttons)


async def _revisar(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    arg: str,
    context: CommandContext,
) -> None:
    """Send a prepared or review batch to deliver, which posts its mail for review (D194).

    The sender gets REVIEW_STARTED at once, so the command never looks ignored.

    Anything not reviewable, a missing or bad id included, answers BR-D22.
    """
    invoice_id = _invoice_id(arg)
    if invoice_id is None or not await _reviewable(conn, invoice_id, context.review_flows):
        await _reply(conn, msg, RULE_NO_REVIEW, MESSAGES[RULE_NO_REVIEW].format(id=arg))
        return
    await set_state(conn, invoice_id, DELIVERING, expected=BATCHED)
    await merge_flow_data(conn, invoice_id, {REVIEW_ASKED_KEY: True})
    await enqueue(conn, invoice_id, DELIVER_STEP)
    await _reply(conn, msg, None, REVIEW_STARTED.format(id=invoice_id))


async def _reviewable(conn: AsyncConnection[Any], invoice_id: int, review_flows: frozenset[str]) -> bool:
    """Return whether the invoice is a prepared or review, unmailed batch on a review flow (D194).

    A ``review`` batch qualifies so a BR-D19 the owner lost can be posted again.
    """
    head = await load_invoice_head(conn, invoice_id)
    return (
        head is not None
        and head.state == BATCHED
        and await get_batch_state(conn, invoice_id) in {PREPARED_BATCH_STATE, REVIEW_BATCH_STATE}
        and not await has_mail_job(conn, invoice_id)
        and await load_flow(conn, invoice_id) in review_flows
    )


async def _perunio(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    arg: str,
    context: CommandContext,
) -> None:
    """Ask Perunio for the missing document of a waiting invoice (BR-F32, BR-F33, D261, R-S5).

    The choice is stored and a new fetch round runs Perunio alone. Without an id the command
    shows its help line: a Perunio call costs a credit, so there is no list of invoices to press.
    """
    if not arg:
        await _reply(conn, msg, None, HELP_PERUNIO)
        return
    target = await resolve_target(conn, msg, "perunio", arg, context.admins)
    if target is None:
        return
    invoice_id, head = target
    await lock_invoice(conn, invoice_id)  # two presses at once: the second sees the first's choice (R-S5)
    head = await load_invoice_head(conn, invoice_id) or head  # the state may have moved before the lock
    flow = await _round_flow(conn, invoice_id, context.field_ask)
    started = (
        context.perunio_runs
        and flow is not None  # no flow or nothing left to ask: retry_documents below must not start a round
        and await _stopped_for_the_xml(conn, invoice_id, head)
        and await retry_documents(conn, invoice_id, head.state)
    )
    if flow is None or not started:
        text = MESSAGES[RULE_PERUNIO_NOT_ALLOWED].format(id=invoice_id)
        await _reply(conn, msg, RULE_PERUNIO_NOT_ALLOWED, text, invoice_id=invoice_id)
        return
    await merge_flow_data(conn, invoice_id, {PERUNIO_CHOSEN: True})
    wanted = docs_desc(flow.required_docs)
    text = MESSAGES[RULE_PERUNIO_ASKED].format(id=invoice_id, docs=wanted)
    if head.state == FETCHING_DOCS and await _promised_mailbox_looks(conn, invoice_id):
        text = f"{text}\n{PERUNIO_MAIL_STOPPED_LINE}"
    await _reply(conn, msg, RULE_PERUNIO_ASKED, text, invoice_id=invoice_id)


async def _round_flow(
    conn: AsyncConnection[Any], invoice_id: int, setup: FieldAskSetup | None
) -> Flow | None:
    """Return the flow the Perunio round runs from, less the held PDF, or None when it asks for nothing.

    The same resolution as the fetch round's (the owner's saved documents, ``without_held_pdf``), so the
    reply and the round name the same documents (R-S5).
    """
    name = await load_flow(conn, invoice_id)
    if setup is None or name is None or name not in setup.flows:
        return None
    flow = await without_held_pdf(conn, invoice_id, await setup.flow_resolver(conn, name, setup.flows[name]))
    return flow if flow.required_docs else None


async def _promised_mailbox_looks(conn: AsyncConnection[Any], invoice_id: int) -> bool:
    """Return whether BR-F13 promised the mailbox looks the press ends (R-S5).

    Only a flow that looks in the mailbox sends BR-F13, so the line is never said for another flow.
    """
    return await outbox.newest_rule(conn, invoice_id, (RULE_DOCS_NEEDED, RULE_REPROCESS)) == RULE_DOCS_NEEDED


async def _stopped_for_the_xml(conn: AsyncConnection[Any], invoice_id: int, head: InvoiceHead) -> bool:
    """Return whether Perunio may be pressed now: BR-F07 offers it or a try is unconfirmed (R-S5).

    An unconfirmed try may be pressed again while the invoice still waits for its documents too, and
    after [📎 Te envío el PDF] (BR-F13), which keeps the button.
    """
    if head.state == FETCHING_DOCS:
        return await perunio_retryable(conn, invoice_id)
    if head.state != MANUAL_REQUIRED:
        return False
    waiting = await get_state_rule(conn, invoice_id)
    if waiting == (MANUAL_REQUIRED, RULE_DOCS_NEEDED):
        return await perunio_retryable(conn, invoice_id)
    return waiting == (MANUAL_REQUIRED, RULE_EXHAUSTED) and (
        await perunio_retryable(conn, invoice_id)
        or (
            await get_file_path(conn, invoice_id, "xml") is None and await perunio_offerable(conn, invoice_id)
        )
    )


#: The commands a text may name; the help lists them in this order.
COMMANDS: Mapping[str, Command] = {
    "ayuda": Command(_ayuda, HELP_AYUDA),
    "estado": Command(_estado, HELP_ESTADO),
    "cancelar": Command(_cancelar, HELP_CANCELAR),
    "reprocesar": Command(_reprocesar, HELP_REPROCESAR),
    "pendientes": Command(_pendientes, HELP_PENDIENTES),
    "perunio": Command(_perunio, HELP_PERUNIO),
    "pagado": Command(pagado, HELP_PAGADO),
    "portal": Command(_portal, HELP_PORTAL),
    "revisar": Command(_revisar, HELP_REVISAR, admin_only=True),
    "gaps": Command(_gaps, HELP_GAPS, admin_only=True),
    "gap": Command(_gap, HELP_GAP, admin_only=True),
    "reiniciar": Command(_reset, HELP_RESET, admin_only=True),
    "salud": Command(_salud, HELP_SALUD, admin_only=True),
}
