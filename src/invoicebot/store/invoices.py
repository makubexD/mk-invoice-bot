"""Invoice, file and channel-window persistence for the intake pipeline.

Every function takes the caller's connection and never commits: the caller
owns the transaction (R-1.1, R-1.4, R-1.10).
"""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, cast

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from invoicebot.channels.base import Attachment, AttachmentKind, ChannelName
from invoicebot.extract.fields import Reading, reading_from_json, reading_to_json
from invoicebot.rules.catalog import RULES
from invoicebot.states import (
    BATCHED,
    CANCELLED,
    DONE,
    EDITABLE,
    FAILED,
    FETCHING_DOCS,
    MANUAL_REQUIRED,
    NEEDS_RULE,
    PENDING_USER,
    WAITING_FOR_USER,
    StateMoved,
)
from invoicebot.store.flow_b import BOUNCED_BATCH_STATE

#: Length of the WhatsApp customer-service window, in hours (R-1.10).
WINDOW_HOURS = 24
WINDOW_MARGIN_MINUTES = 5

#: Rule that parks an invoice whose question went unanswered (BR-S08).
RULE_PARKED = "BR-S08"

#: The kinds an invoice's file may have: the channel attachments plus flow B's own files.
type FileKind = AttachmentKind | Literal["eml", "manifest"]


@dataclass(frozen=True)
class FileRecord:
    """A file to attach to an invoice: where it came from and what it is (R-1.4)."""

    kind: FileKind
    local_path: str | None
    remote_ref: str | None
    sha256: str
    size: int


@dataclass(frozen=True)
class InvoiceHead:
    """The invoice columns the pipeline handlers act on (R-1.1)."""

    state: str
    profile_id: str
    origin_channel: ChannelName


@dataclass(frozen=True)
class Duplicate:
    """The invoice still holding a natural key, and when it arrived (BR-E04, D93)."""

    invoice_id: int
    created_at: datetime


@dataclass(frozen=True)
class InvoiceRef:
    """A parked invoice and who to tell about it (BR-S08)."""

    id: int
    profile_id: str
    origin_channel: ChannelName


@dataclass(frozen=True)
class PendingRow:
    """An invoice that waits on the sender, for ``/pendientes`` (S4.8, S11.4).

    ``razon_social`` is the invoice's own name, else the padrón's for its ``ruc_emisor``
    (R-2.5): extraction keeps the padrón name in the reading, not in the column.
    """

    id: int
    state: str
    waiting_state: str | None
    waiting_rule_id: str | None
    razon_social: str | None
    total: Decimal | None
    batch_prepared_at: date | None
    serie: str | None
    numero: str | None
    batch_bounced: bool


async def create_invoice(conn: AsyncConnection[Any], profile_id: str, origin_channel: ChannelName) -> int:
    """Insert an invoice in RECEIVED for profile_id and return its id (R-1.1)."""
    cur = await conn.execute(
        """
        INSERT INTO invoices (profile_id, origin_channel, state)
        VALUES (%s, %s, 'RECEIVED')
        RETURNING id
        """,
        (profile_id, origin_channel),
    )
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("INSERT INTO invoices RETURNING id yielded no row")
    return int(row[0])


async def get_state(conn: AsyncConnection[Any], invoice_id: int) -> tuple[str, str] | None:
    """Return ``(state, profile_id)`` for invoice_id, or None when it does not exist."""
    cur = await conn.execute("SELECT state, profile_id FROM invoices WHERE id = %s", (invoice_id,))
    row = await cur.fetchone()
    if row is None:
        return None
    return str(row[0]), str(row[1])


async def get_state_rule(conn: AsyncConnection[Any], invoice_id: int) -> tuple[str, str | None] | None:
    """Return ``(state, rule_id)`` for invoice_id, or None when it does not exist."""
    cur = await conn.execute("SELECT state, rule_id FROM invoices WHERE id = %s", (invoice_id,))
    row = await cur.fetchone()
    if row is None:
        return None
    return str(row[0]), None if row[1] is None else str(row[1])


async def get_waiting(conn: AsyncConnection[Any], invoice_id: int) -> tuple[str | None, str | None] | None:
    """Return ``(waiting_state, waiting_rule_id)`` for invoice_id, or None when it does not exist."""
    cur = await conn.execute(
        "SELECT waiting_state, waiting_rule_id FROM invoices WHERE id = %s",
        (invoice_id,),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    return (None if row[0] is None else str(row[0])), (None if row[1] is None else str(row[1]))


async def load_invoice_head(conn: AsyncConnection[Any], invoice_id: int) -> InvoiceHead | None:
    """Return the invoice's state, profile and channel, or None when it does not exist."""
    cur = await conn.execute(
        "SELECT state, profile_id, origin_channel FROM invoices WHERE id = %s",
        (invoice_id,),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    return InvoiceHead(
        state=str(row[0]),
        profile_id=str(row[1]),
        origin_channel=cast(ChannelName, row[2]),
    )


async def issuer_ruc(conn: AsyncConnection[Any], invoice_id: int) -> int | None:
    """Return the invoice's issuer RUC, or None when it has none or does not exist (D193)."""
    cur = await conn.execute("SELECT ruc_emisor FROM invoices WHERE id = %s", (invoice_id,))
    row = await cur.fetchone()
    return None if row is None or row[0] is None else int(row[0])


async def newest_waiting_invoice(conn: AsyncConnection[Any], ruc_emisor: int) -> int | None:
    """Return the issuer's newest invoice still waiting for documents, or None (D193).

    Waiting means ``FETCHING_DOCS`` or ``MANUAL_REQUIRED``; newest is the highest id, as
    ids grow with arrival. Does not commit.
    """
    cur = await conn.execute(
        "SELECT id FROM invoices WHERE ruc_emisor = %s AND state = ANY(%s) ORDER BY id DESC LIMIT 1",
        (ruc_emisor, [FETCHING_DOCS, MANUAL_REQUIRED]),
    )
    row = await cur.fetchone()
    return None if row is None else int(row[0])


#: States of a receipt that was read and filed: a probe may look at it without changing it (D272).
_PROBEABLE_STATES = (DONE, BATCHED)


async def probe_invoice(
    conn: AsyncConnection[Any], ruc_emisor: int, *, profile_id: str | None = None
) -> int | None:
    """Return the invoice a taught link is probed on: the issuer's newest waiting, else filed one (D272).

    Waiting wins (D193); a filed receipt (``DONE``, ``BATCHED``) is only looked at, so a store whose
    receipts all arrived by Perunio or a dropped PDF can still be flagged. With ``profile_id`` the filed
    fallback takes only that profile's receipts: a link nobody approved yet never gets another
    profile's saved values. None when there is no invoice. Does not commit.
    """
    waiting = await newest_waiting_invoice(conn, ruc_emisor)
    if waiting is not None:
        return waiting
    cur = await conn.execute(
        "SELECT id FROM invoices WHERE ruc_emisor = %s AND state = ANY(%s)"
        " AND (%s::text IS NULL OR profile_id = %s) ORDER BY id DESC LIMIT 1",
        (ruc_emisor, list(_PROBEABLE_STATES), profile_id, profile_id),
    )
    row = await cur.fetchone()
    return None if row is None else int(row[0])


async def lock_invoice(conn: AsyncConnection[Any], invoice_id: int) -> None:
    """Lock invoice_id's row for the caller's transaction (D95).

    A job that takes this lock before it writes serializes against an edit's update: an
    edit that committed first leaves a newer job, so the older run sees it as superseded.
    Does not commit.
    """
    await conn.execute("SELECT 1 FROM invoices WHERE id = %s FOR UPDATE", (invoice_id,))


async def set_flow(conn: AsyncConnection[Any], invoice_id: int, flow: str) -> None:
    """Store the flow the invoice was routed to (R-3.1)."""
    await conn.execute("UPDATE invoices SET flow_id = %s WHERE id = %s", (flow, invoice_id))


async def start_fetch_round(conn: AsyncConnection[Any], invoice_id: int) -> None:
    """Start a new fetch round for invoice_id with the database clock (D166).

    The chain decision, the retry counts and BR-F07's list read only the attempts at
    or after ``fetch_round_at``; the full log stays for the per-portal stats. Does not
    commit.
    """
    await conn.execute(
        "UPDATE invoices SET fetch_round_at = now() WHERE id = %s",
        (invoice_id,),
    )


async def fetch_round_start(conn: AsyncConnection[Any], invoice_id: int) -> datetime | None:
    """Return when invoice_id's current fetch round started, or None when it has none (D166)."""
    cur = await conn.execute("SELECT fetch_round_at FROM invoices WHERE id = %s", (invoice_id,))
    row = await cur.fetchone()
    return None if row is None else row[0]


async def fetch_round_started_within(conn: AsyncConnection[Any], invoice_id: int, seconds: int) -> bool:
    """Whether invoice_id's fetch round started within the last ``seconds`` (D171).

    A NULL round and a missing invoice count as not recent. Reads the database clock
    and does not commit.
    """
    cur = await conn.execute(
        "SELECT fetch_round_at > now() - make_interval(secs => %s) FROM invoices WHERE id = %s",
        (seconds, invoice_id),
    )
    row = await cur.fetchone()
    return row is not None and bool(row[0])


async def load_flow(conn: AsyncConnection[Any], invoice_id: int) -> str | None:
    """Return the flow the invoice was routed to, or None before routing or when it does not exist."""
    cur = await conn.execute("SELECT flow_id FROM invoices WHERE id = %s", (invoice_id,))
    row = await cur.fetchone()
    return None if row is None or row[0] is None else str(row[0])


async def set_state(
    conn: AsyncConnection[Any],
    invoice_id: int,
    state: str,
    *,
    rule_id: str | None = None,
    error: str | None = None,
    expected: str | None = None,
) -> None:
    """Move invoice_id to state, record rule_id and error, and stamp updated_at.

    A state in ``NEEDS_RULE`` requires a catalogued rule id (S5.2), and any rule id
    given must be in :data:`invoicebot.rules.catalog.RULES`. With ``expected``, the
    UPDATE only matches a row still in that state; when it moved on, :class:`StateMoved`
    carries the state found and the row is left unchanged (D95). Does not commit.
    """
    if state in NEEDS_RULE and rule_id is None:
        raise ValueError(f"{state} needs a rule id")
    if rule_id is not None and rule_id not in RULES:
        raise ValueError(f"unknown rule id {rule_id!r}")
    if expected is None:
        await conn.execute(
            """
            UPDATE invoices
            SET state = %s,
                rule_id = %s,
                error = %s,
                updated_at = now()
            WHERE id = %s
            """,
            (state, rule_id, error, invoice_id),
        )
        return
    cur = await conn.execute(
        """
        UPDATE invoices
        SET state = %s,
            rule_id = %s,
            error = %s,
            updated_at = now()
        WHERE id = %s
          AND state = %s
        """,
        (state, rule_id, error, invoice_id, expected),
    )
    if cur.rowcount == 0:
        raise StateMoved(invoice_id, expected, await _read_state(conn, invoice_id))


async def _read_state(conn: AsyncConnection[Any], invoice_id: int) -> str | None:
    """Return the stored state of invoice_id, or None when the row does not exist."""
    cur = await conn.execute("SELECT state FROM invoices WHERE id = %s", (invoice_id,))
    row = await cur.fetchone()
    return None if row is None else str(row[0])


async def file_holder(conn: AsyncConnection[Any], invoice_id: int, profile_id: str) -> Duplicate | None:
    """Return the oldest older invoice of profile_id that holds a photo or PDF of invoice_id (BR-E04, D222).

    The same bytes (equal ``sha256``) are the same document whatever number was read
    from them. A ``FAILED`` or ``CANCELLED`` holder does not count, and neither does an
    XML or spreadsheet. Only an older invoice holds the file, so a resend still in flight
    never cancels the invoice it repeats. Does not commit.
    """
    cur = await conn.execute(
        """
        SELECT i.id, i.created_at
        FROM invoices i
        JOIN files held ON held.invoice_id = i.id AND held.kind IN ('photo', 'pdf')
        JOIN files mine ON mine.sha256 = held.sha256
                       AND mine.invoice_id = %s
                       AND mine.kind IN ('photo', 'pdf')
        WHERE i.profile_id = %s
          AND i.id < %s
          AND i.state NOT IN (%s, %s)
        ORDER BY i.created_at, i.id
        LIMIT 1
        """,
        (invoice_id, profile_id, invoice_id, FAILED, CANCELLED),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    return Duplicate(invoice_id=int(row[0]), created_at=cast(datetime, row[1]))


async def held_by_another(conn: AsyncConnection[Any], invoice_id: int) -> bool:
    """Whether another profile's invoice holds the same document or the same photo or PDF (R-U17).

    The document is its issuer, type, series and number. A ``FAILED`` or ``CANCELLED``
    holder does not count. Does not commit.
    """
    cur = await conn.execute(
        """
        SELECT EXISTS (
            SELECT 1
            FROM invoices mine
            JOIN invoices o ON o.profile_id <> mine.profile_id AND o.state NOT IN (%s, %s)
            WHERE mine.id = %s
              AND ((o.ruc_emisor, o.tipo, o.serie, o.numero)
                    = (mine.ruc_emisor, mine.tipo, mine.serie, mine.numero)
                OR EXISTS (
                    SELECT 1
                    FROM files held
                    JOIN files own ON own.sha256 = held.sha256 AND own.invoice_id = mine.id
                    WHERE held.invoice_id = o.id
                      AND held.kind IN ('photo', 'pdf') AND own.kind IN ('photo', 'pdf')))
        )
        """,
        (FAILED, CANCELLED, invoice_id),
    )
    row = await cur.fetchone()
    return row is not None and bool(row[0])


async def claim_natural_key(conn: AsyncConnection[Any], invoice_id: int, key: str) -> Duplicate | None:
    """Claim ``key`` for invoice_id and return the invoice still holding it (BR-E04, D93).

    A ``FAILED`` or ``CANCELLED`` holder gives the key up first. Any other holder wins
    and is returned, leaving this invoice without a key. Otherwise this invoice takes
    the key, replacing one it claimed before. A unique violation from a concurrent
    claim propagates; the job retries and then finds the holder. Does not commit.
    """
    await conn.execute(
        """
        UPDATE invoices
        SET natural_key = NULL
        WHERE natural_key = %s
          AND id <> %s
          AND state IN (%s, %s)
        """,
        (key, invoice_id, FAILED, CANCELLED),
    )
    cur = await conn.execute(
        """
        SELECT id, created_at
        FROM invoices
        WHERE natural_key = %s
          AND id <> %s
        LIMIT 1
        """,
        (key, invoice_id),
    )
    row = await cur.fetchone()
    if row is not None:
        return Duplicate(invoice_id=int(row[0]), created_at=cast(datetime, row[1]))
    await conn.execute("UPDATE invoices SET natural_key = %s WHERE id = %s", (key, invoice_id))
    return None


def pending_auth_key(provider: str, account: str) -> str:
    """Return the ``error`` value that names a parked invoice's account (BR-D01)."""
    return f"{provider}:{account}"


async def resume_pending_auth(conn: AsyncConnection[Any], provider: str, account: str) -> list[int]:
    """Move the ``PENDING_AUTH`` invoices parked for ``provider``'s ``account`` to ``DELIVERING`` (BR-D01).

    Only the invoices whose ``error`` is ``<provider>:<account>`` resume, so a sign-in never
    moves another account's parked invoice. The caller adds each invoice's ``deliver`` job in
    the same transaction, so a crash never leaves an invoice ``DELIVERING`` without its job.
    """
    cur = await conn.execute(
        """
        UPDATE invoices
        SET state = 'DELIVERING',
            rule_id = NULL,
            error = NULL,
            updated_at = now()
        WHERE state = 'PENDING_AUTH'
          AND error = %s
        RETURNING id
        """,
        (pending_auth_key(provider, account),),
    )
    return [int(row[0]) for row in await cur.fetchall()]


async def park_stale(conn: AsyncConnection[Any], timeout_h: int) -> list[InvoiceRef]:
    """Park invoices whose question went unanswered for ``timeout_h`` hours (BR-S08).

    Each invoice still in ``WAITING_FOR_USER`` whose last update is older than the
    timeout moves to ``PENDING_USER``, keeping the state and rule it was waiting in
    so an answer can resume it (D94). The database clock decides the age. Returns the
    invoices moved, for the caller to tell their senders. Does not commit.
    """
    cur = await conn.execute(
        """
        UPDATE invoices
        SET waiting_state = state,
            waiting_rule_id = rule_id,
            state = %s,
            rule_id = %s,
            updated_at = now()
        WHERE state = ANY(%s)
          AND updated_at < now() - make_interval(hours => %s)
        RETURNING id, profile_id, origin_channel
        """,
        (PENDING_USER, RULE_PARKED, list(WAITING_FOR_USER), timeout_h),
    )
    return [
        InvoiceRef(
            id=int(row[0]),
            profile_id=str(row[1]),
            origin_channel=cast(ChannelName, row[2]),
        )
        for row in await cur.fetchall()
    ]


async def unpark(conn: AsyncConnection[Any], invoice_id: int) -> bool:
    """Restore a parked invoice's waiting state and rule, returning whether it did (D94).

    Only a ``PENDING_USER`` row that stored its ``waiting_state`` is resumed; the waiting
    columns are cleared and the database clock stamps ``updated_at``. Any other state
    returns False, while a ``PENDING_USER`` row with no ``waiting_state`` is a broken
    invariant and raises ``RuntimeError``, so the caller's transaction rolls back (D226).
    Does not commit.
    """
    cur = await conn.execute(
        """
        UPDATE invoices
        SET state = waiting_state,
            rule_id = waiting_rule_id,
            waiting_state = NULL,
            waiting_rule_id = NULL,
            updated_at = now()
        WHERE id = %s
          AND state = %s
          AND waiting_state IS NOT NULL
        """,
        (invoice_id, PENDING_USER),
    )
    if cur.rowcount == 1:
        return True
    cur = await conn.execute("SELECT state FROM invoices WHERE id = %s", (invoice_id,))
    row = await cur.fetchone()
    if row is not None and row[0] == PENDING_USER:
        raise RuntimeError(f"invoice {invoice_id} parked without a waiting state")
    return False


async def list_pending(
    conn: AsyncConnection[Any],
    profile_id: str,
    *,
    limit: int,
    remind_days: int,
    waiting_batch_states: Sequence[str],
    timezone: str,
) -> tuple[list[PendingRow], int]:
    """Return the profile's invoices that wait on it, oldest first, and how many match.

    A row waits on the sender when it is ``PENDING_USER``, ``WAITING_FOR_USER`` or
    ``MANUAL_REQUIRED``, or when it is ``BATCHED`` on a ``waiting_batch_states`` batch
    that has sat at least ``remind_days`` days (S4.8, S11.4). Those states are a draft the
    sender must send and a mail posted for review (D194). A ``DONE`` row in a ``bounced`` batch is
    listed at once, with no ``remind_days`` wait, and flagged ``batch_bounced``
    (D225). ``limit`` caps the rows
    returned; the count covers every match. ``timezone`` is the owner's zone: a batch's
    ``batch_prepared_at`` is its ``updated_at`` as a date there. The database clock
    measures a batch's age, and ``updated_at`` stamps it because nothing updates a
    ``BATCHED`` invoice until it leaves that state. Does not commit.
    """
    cur = await conn.execute(
        """
        SELECT i.id,
               i.state,
               i.waiting_state,
               i.waiting_rule_id,
               COALESCE(i.razon_social, p.razon_social),
               i.total,
               (i.updated_at AT TIME ZONE %s)::date,
               count(*) OVER () AS total_count,
               i.serie,
               i.numero,
               COALESCE(b.state = %s, false)
        FROM invoices AS i
        LEFT JOIN batches AS b ON b.id = i.batch_id
        LEFT JOIN padron AS p ON p.ruc = i.ruc_emisor
        WHERE i.profile_id = %s
          AND (
                i.state = ANY(%s)
                OR (
                    i.state = %s
                    AND b.state = ANY(%s)
                    AND i.updated_at <= now() - make_interval(days => %s)
                )
                OR (i.state = %s AND b.state = %s)
              )
        ORDER BY i.updated_at ASC, i.id ASC
        LIMIT %s
        """,
        (
            timezone,
            BOUNCED_BATCH_STATE,
            profile_id,
            [PENDING_USER, MANUAL_REQUIRED, *WAITING_FOR_USER],
            BATCHED,
            list(waiting_batch_states),
            remind_days,
            DONE,
            BOUNCED_BATCH_STATE,
            limit,
        ),
    )
    raw = await cur.fetchall()
    rows = [
        PendingRow(
            id=int(row[0]),
            state=str(row[1]),
            waiting_state=None if row[2] is None else str(row[2]),
            waiting_rule_id=None if row[3] is None else str(row[3]),
            razon_social=None if row[4] is None else str(row[4]),
            total=cast(Decimal | None, row[5]),
            batch_prepared_at=cast(date, row[6]) if str(row[1]) == BATCHED else None,
            serie=None if row[8] is None else str(row[8]),
            numero=None if row[9] is None else str(row[9]),
            batch_bounced=bool(row[10]),
        )
        for row in raw
    ]
    return rows, (int(raw[0][7]) if raw else 0)


#: The columns and joins a list row carries; :func:`list_recent` and its filters share them.
_LIST_SELECT = """
    SELECT i.id,
           i.state,
           i.waiting_state,
           i.waiting_rule_id,
           COALESCE(i.razon_social, p.razon_social),
           i.total,
           i.serie,
           i.numero
    FROM invoices AS i
    LEFT JOIN padron AS p ON p.ruc = i.ruc_emisor
"""


def _pending_row(row: Sequence[Any]) -> PendingRow:
    """Map a ``_LIST_SELECT`` row to a :class:`PendingRow`; a listed invoice is not a batch (D188)."""
    return PendingRow(
        id=int(row[0]),
        state=str(row[1]),
        waiting_state=None if row[2] is None else str(row[2]),
        waiting_rule_id=None if row[3] is None else str(row[3]),
        razon_social=None if row[4] is None else str(row[4]),
        total=cast(Decimal | None, row[5]),
        batch_prepared_at=None,
        serie=None if row[6] is None else str(row[6]),
        numero=None if row[7] is None else str(row[7]),
        batch_bounced=False,
    )


async def list_recent(
    conn: AsyncConnection[Any],
    profile_id: str,
    limit: int,
) -> list[PendingRow]:
    """Return the profile's newest invoices by ``created_at``, newest first (D188).

    The columns match :func:`list_pending`, so ``/estado`` can reuse its line; an invoice
    is not a prepared batch here, so ``batch_prepared_at`` is None. ``limit`` caps the
    rows returned. The database clock stamps ``created_at``; ``id`` breaks a tie. Does not
    commit.
    """
    cur = await conn.execute(
        _LIST_SELECT
        + """
        WHERE i.profile_id = %s
        ORDER BY i.created_at DESC, i.id DESC
        LIMIT %s
        """,
        (profile_id, limit),
    )
    return [_pending_row(row) for row in await cur.fetchall()]


async def list_recent_in(
    conn: AsyncConnection[Any],
    profile_id: str,
    states: Collection[str],
    limit: int,
    *,
    batch_state: str | None = None,
) -> list[PendingRow]:
    """Return the profile's newest invoices in ``states``, newest first (D189, S4.9).

    Same columns, order and ``limit`` as :func:`list_recent`, but only the invoices whose
    state is in ``states``; an empty ``states`` returns nothing. With ``batch_state``, a
    ``BATCHED`` invoice is listed only when its batch is in that state, so ``/reprocesar``
    lists only the batches it can resend. Does not commit.
    """
    cur = await conn.execute(
        _LIST_SELECT
        + """
        LEFT JOIN batches AS b ON b.id = i.batch_id
        WHERE i.profile_id = %s
          AND i.state = ANY(%s)
          AND (i.state <> %s OR %s::text IS NULL OR b.state = %s)
        ORDER BY i.created_at DESC, i.id DESC
        LIMIT %s
        """,
        (profile_id, list(states), BATCHED, batch_state, batch_state, limit),
    )
    return [_pending_row(row) for row in await cur.fetchall()]


async def count_invoices_due(conn: AsyncConnection[Any], profile_id: str) -> int:
    """Count the profile's invoices with a job due now, each once (BR-S01).

    A job parked at infinity or waiting for a later retry is not work to do now.
    """
    cur = await conn.execute(
        """
        SELECT count(DISTINCT j.invoice_id)
        FROM jobs AS j
        JOIN invoices AS i ON i.id = j.invoice_id
        WHERE i.profile_id = %s
          AND j.run_after <= statement_timestamp()
        """,
        (profile_id,),
    )
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("SELECT count(*) yielded no row")
    return int(row[0])


#: The flow-data key an [Editar] press sets on its invoice (R-3.5, D90).
EDITING_KEY = "editing"


async def mark_editing(
    conn: AsyncConnection[Any], profile_id: str, invoice_id: int, field: str | None
) -> None:
    """Pin invoice_id as its profile's edit target, clearing the profile's other pins (R-3.5, D90).

    A ``campo=valor`` message without a quote reaches the pinned invoice even when a newer
    one is open. ``field`` names the field BR-E09 asks, so a bare answer fills it (D215);
    None pins the invoice alone. Does not commit.
    """
    await conn.execute(
        """
        UPDATE invoices
        SET flow_data_json = flow_data_json - %s
        WHERE profile_id = %s
          AND id <> %s
          AND flow_data_json ? %s
        """,
        (EDITING_KEY, profile_id, invoice_id, EDITING_KEY),
    )
    await conn.execute(
        """
        UPDATE invoices
        SET flow_data_json = flow_data_json || %s::jsonb
        WHERE id = %s
          AND profile_id = %s
        """,
        (Jsonb({EDITING_KEY: field or True}), invoice_id, profile_id),
    )


async def editing_field(conn: AsyncConnection[Any], invoice_id: int) -> str | None:
    """Return the field BR-E09 pinned on invoice_id, or None for a plain pin or none (D215)."""
    cur = await conn.execute(
        """
        SELECT flow_data_json->>%s
        FROM invoices
        WHERE id = %s
          AND jsonb_typeof(flow_data_json->%s) = 'string'
        """,
        (EDITING_KEY, invoice_id, EDITING_KEY),
    )
    row = await cur.fetchone()
    return None if row is None else str(row[0])


async def clear_editing(conn: AsyncConnection[Any], invoice_id: int) -> None:
    """Remove the edit pin from the invoice's flow data; does not commit (R-3.5, D90)."""
    await conn.execute(
        """
        UPDATE invoices
        SET flow_data_json = flow_data_json - %s
        WHERE id = %s
          AND flow_data_json ? %s
        """,
        (EDITING_KEY, invoice_id, EDITING_KEY),
    )


async def find_override_target(
    conn: AsyncConnection[Any],
    profile_id: str,
    reply_to: tuple[ChannelName, str] | None,
) -> int | None:
    """Return the invoice a chat override applies to, or None (D90).

    The quoted message's invoice wins when it belongs to the same profile; otherwise an
    invoice pinned by [Editar] comes first while it is still ``EDITABLE`` (R-3.5, D90),
    then the profile's most recent invoice that is not ``CANCELLED``/``FAILED``/``DONE``
    and whose batch is not ``sent`` (a finished invoice is only reached by quoting it). A
    quote of a message that is not stored (the bot's own summary) falls back the same
    way. Does not commit.
    """
    if reply_to is not None:
        channel, external_id = reply_to
        cur = await conn.execute(
            """
            SELECT i.id
            FROM messages AS m
            JOIN invoices AS i ON i.id = m.invoice_id
            WHERE m.channel = %s
              AND m.external_id = %s
              AND i.profile_id = %s
            """,
            (channel, external_id, profile_id),
        )
        row = await cur.fetchone()
        if row is not None:
            return int(row[0])
    cur = await conn.execute(
        """
        SELECT i.id
        FROM invoices AS i
        LEFT JOIN batches AS b ON b.id = i.batch_id
        WHERE i.profile_id = %s
          AND i.state NOT IN ('CANCELLED', 'FAILED', 'DONE')
          AND (b.state IS NULL OR b.state <> 'sent')
        ORDER BY (i.flow_data_json ? %s AND i.state = ANY(%s)) DESC, i.created_at DESC, i.id DESC
        LIMIT 1
        """,
        (profile_id, EDITING_KEY, sorted(EDITABLE)),
    )
    row = await cur.fetchone()
    return None if row is None else int(row[0])


async def add_file(conn: AsyncConnection[Any], invoice_id: int, record: FileRecord) -> int:
    """Store one file of an invoice and return its id (R-1.4)."""
    cur = await conn.execute(
        """
        INSERT INTO files (invoice_id, kind, local_path, remote_ref, sha256, size)
        VALUES (%s, %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (
            invoice_id,
            record.kind,
            record.local_path,
            record.remote_ref,
            record.sha256,
            record.size,
        ),
    )
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("INSERT INTO files RETURNING id yielded no row")
    return int(row[0])


async def has_file(conn: AsyncConnection[Any], invoice_id: int) -> bool:
    """Return True when the invoice already has at least one stored file (R-1.4)."""
    cur = await conn.execute(
        "SELECT EXISTS (SELECT 1 FROM files WHERE invoice_id = %s)",
        (invoice_id,),
    )
    row = await cur.fetchone()
    return row is not None and bool(row[0])


async def touch_window(
    conn: AsyncConnection[Any], channel: ChannelName, profile_id: str, at: datetime
) -> None:
    """Record an inbound message at ``at``, keeping the greatest time (R-1.10)."""
    await conn.execute(
        """
        INSERT INTO channel_windows (channel, recipient, last_inbound_at)
        VALUES (%s, %s, %s)
        ON CONFLICT (channel, recipient) DO UPDATE
        SET last_inbound_at = GREATEST(
            channel_windows.last_inbound_at, EXCLUDED.last_inbound_at
        )
        """,
        (channel, profile_id, at),
    )


async def window_open(conn: AsyncConnection[Any], channel: ChannelName, profile_id: str) -> bool:
    """Return True when the recipient's last inbound is inside 24 hours (R-1.10).

    It closes a few minutes early: Meta may report a send that just missed the window only by a status
    webhook, which is not read, so that message would be lost (E-D220).
    """
    cur = await conn.execute(
        """
        SELECT last_inbound_at > now() - make_interval(hours => %s, mins => -%s)
        FROM channel_windows
        WHERE channel = %s AND recipient = %s
        """,
        (WINDOW_HOURS, WINDOW_MARGIN_MINUTES, channel, profile_id),
    )
    row = await cur.fetchone()
    return row is not None and bool(row[0])


async def save_reading(conn: AsyncConnection[Any], invoice_id: int, reading: Reading) -> None:
    """Write a reading's typed columns and keep the whole reading in fields_json (R-2.6).

    Amounts go through :meth:`Reading.amount`, so an amount that is not a finite number is
    stored as NULL and stays visible in ``fields_json``. A ``fecha_emision`` that is not an
    ISO date is likewise NULL in the typed column (D80): the doubtful value is carried by
    the reading, not rejected here. The database clock stamps ``updated_at``, so an edit
    that answers BR-E01 again restarts the park clock (BR-S08).
    """
    await conn.execute(
        """
        UPDATE invoices
        SET ruc_emisor = %s,
            tipo = %s,
            serie = %s,
            numero = %s,
            fecha = %s,
            base = %s,
            igv = %s,
            total = %s,
            ruc_adq = %s,
            fields_json = %s,
            updated_at = now()
        WHERE id = %s
        """,
        (
            _ruc_emisor(reading),
            reading.value("tipo"),
            reading.value("serie"),
            reading.value("numero"),
            reading.fecha(),
            reading.amount("base"),
            reading.amount("igv"),
            reading.amount("total"),
            reading.value("num_doc_adq"),
            Jsonb(reading_to_json(reading)),
            invoice_id,
        ),
    )


async def load_reading(conn: AsyncConnection[Any], invoice_id: int) -> Reading | None:
    """Return the reading stored for invoice_id, or None when it has none (R-2.6)."""
    cur = await conn.execute("SELECT fields_json FROM invoices WHERE id = %s", (invoice_id,))
    row = await cur.fetchone()
    if row is None or row[0] is None:
        return None
    return reading_from_json(row[0])


@dataclass(frozen=True)
class CpStatus:
    """The ``estadoCp`` SUNAT answered, with the issuer's RUC state (R-4.1)."""

    estado_cp: int
    estado_ruc: str | None
    cond_domi_ruc: str | None


async def set_sunat_status(
    conn: AsyncConnection[Any], invoice_id: int, status: CpStatus | None, rechecks: int
) -> None:
    """Store the SUNAT answer for invoice_id and count its rechecks (R-4.1).

    The three status fields are JSON null when SUNAT gave no answer, and the database
    clock stamps ``checked_at``. Does not commit.
    """
    if status is None:
        estado_cp, estado_ruc, cond_domi_ruc = None, None, None
    else:
        estado_cp, estado_ruc, cond_domi_ruc = status.estado_cp, status.estado_ruc, status.cond_domi_ruc
    await conn.execute(
        """
        UPDATE invoices
        SET sunat_status_json = jsonb_build_object(
                'estado_cp', %s::int,
                'estado_ruc', %s::text,
                'cond_domi_ruc', %s::text,
                'checked_at', now(),
                'rechecks', %s::int
            )
        WHERE id = %s
        """,
        (estado_cp, estado_ruc, cond_domi_ruc, rechecks, invoice_id),
    )


async def clear_sunat_status(conn: AsyncConnection[Any], invoice_id: int) -> None:
    """Forget the SUNAT answer and its count, as if never asked (D244). Does not commit."""
    await conn.execute("UPDATE invoices SET sunat_status_json = NULL WHERE id = %s", (invoice_id,))


async def stored_sunat_status(conn: AsyncConnection[Any], invoice_id: int) -> CpStatus | None:
    """Return the stored answer, or None when there is none with a code (R-4.4)."""
    cur = await conn.execute(
        "SELECT (sunat_status_json->>'estado_cp')::int, sunat_status_json->>'estado_ruc',"
        " sunat_status_json->>'cond_domi_ruc' FROM invoices WHERE id = %s",
        (invoice_id,),
    )
    row = await cur.fetchone()
    return None if row is None or row[0] is None else CpStatus(row[0], row[1], row[2])


async def sunat_answer(conn: AsyncConnection[Any], invoice_id: int) -> tuple[int | None] | None:
    """Return ``(estado_cp,)`` as last answered, or None when SUNAT was never asked (R-4.1)."""
    cur = await conn.execute(
        "SELECT (sunat_status_json->>'estado_cp')::int FROM invoices"
        " WHERE id = %s AND sunat_status_json IS NOT NULL",
        (invoice_id,),
    )
    return await cur.fetchone()


async def bump_rechecks(conn: AsyncConnection[Any], invoice_id: int, rechecks: int) -> None:
    """Count a SUNAT check that gave no answer, keeping the last answer (R-4.1, D125).

    Only the ``rechecks`` key of ``sunat_status_json`` changes, so the stored status and
    ``checked_at`` survive an outage. Does not commit.
    """
    await conn.execute(
        """
        UPDATE invoices
        SET sunat_status_json = jsonb_set(
                COALESCE(sunat_status_json, '{}'::jsonb),
                '{rechecks}',
                to_jsonb(%s::int)
            )
        WHERE id = %s
        """,
        (rechecks, invoice_id),
    )


async def sunat_rechecks(conn: AsyncConnection[Any], invoice_id: int) -> int:
    """Return how many SUNAT checks invoice_id recorded, or 0 when it has none (R-4.1)."""
    cur = await conn.execute(
        """
        SELECT COALESCE((sunat_status_json->>'rechecks')::int, 0)
        FROM invoices
        WHERE id = %s
        """,
        (invoice_id,),
    )
    row = await cur.fetchone()
    return 0 if row is None else int(row[0])


async def lock_sunat_rechecks(conn: AsyncConnection[Any], invoice_id: int) -> tuple[str, int] | None:
    """Lock invoice_id's row and return its state and recheck count, or None when missing (D125).

    The caller compares the count it started with, so a revalidation or another recheck
    that committed first wins. Does not commit.
    """
    cur = await conn.execute(
        """
        SELECT state, COALESCE((sunat_status_json->>'rechecks')::int, 0)
        FROM invoices
        WHERE id = %s
        FOR UPDATE
        """,
        (invoice_id,),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    return str(row[0]), int(row[1])


async def record_upload_rejection(
    conn: AsyncConnection[Any], invoice_id: int, media_ref: str, rule_id: str
) -> bool:
    """Record that invoice_id's upload at media_ref was rejected under rule_id (D103).

    Returns whether this call added the row. A second run that records the same
    rejection gets ``False``, so its caller does not repeat the reply. Does not commit.
    """
    cur = await conn.execute(
        """
        INSERT INTO upload_rejections (invoice_id, media_ref, rule_id)
        VALUES (%s, %s, %s)
        ON CONFLICT (invoice_id, media_ref) DO NOTHING
        """,
        (invoice_id, media_ref, rule_id),
    )
    return cur.rowcount == 1


@dataclass(frozen=True)
class StoredUpload:
    """A linked upload and the channel of the message that carried it (R-1.5, D102).

    The channel picks the media source: an upload may reach an invoice that came in on
    another channel of the same profile (D102, D165).
    """

    channel: ChannelName
    attachment: Attachment


async def list_unattached_uploads(
    conn: AsyncConnection[Any], invoice_id: int, kinds: Sequence[str]
) -> list[StoredUpload]:
    """Return the invoice's linked uploads of ``kinds`` with no file or rejection row, oldest first.

    The attachments travel in the stored message payload; a kept upload records its media
    ref as ``files.remote_ref`` and a rejected one gets an ``upload_rejections`` row, so a
    redelivered job finds nothing left to do (R-1.5, D101, D103). Does not commit.
    """
    cur = await conn.execute(
        """
        SELECT m.channel,
               attachment->>'kind',
               attachment->>'media_ref',
               attachment->>'mime',
               attachment->>'size'
        FROM messages AS m
        CROSS JOIN LATERAL jsonb_array_elements(m.payload_json->'attachments')
             WITH ORDINALITY AS a(attachment, position)
        WHERE m.invoice_id = %s
          AND attachment->>'kind' = ANY(%s)
          AND NOT EXISTS (
              SELECT 1
              FROM files AS f
              WHERE f.invoice_id = m.invoice_id
                AND f.remote_ref = attachment->>'media_ref'
          )
          AND NOT EXISTS (
              SELECT 1
              FROM upload_rejections AS r
              WHERE r.invoice_id = m.invoice_id
                AND r.media_ref = attachment->>'media_ref'
          )
        ORDER BY m.received_at, m.external_id, a.position
        """,
        (invoice_id, list(kinds)),
    )
    return [
        StoredUpload(
            channel=cast(ChannelName, channel),
            attachment=Attachment(
                kind=cast(AttachmentKind, kind),
                media_ref=str(media_ref),
                mime=str(mime),
                size=int(size),
            ),
        )
        for channel, kind, media_ref, mime, size in await cur.fetchall()
    ]


async def get_file_path(conn: AsyncConnection[Any], invoice_id: int, kind: FileKind) -> str | None:
    """Return the local path of the invoice's newest file of ``kind``, or None."""
    cur = await conn.execute(
        """
        SELECT local_path
        FROM files
        WHERE invoice_id = %s AND kind = %s
        ORDER BY id DESC -- newest upload wins (D101)
        LIMIT 1
        """,
        (invoice_id, kind),
    )
    row = await cur.fetchone()
    if row is None or row[0] is None:
        return None
    return str(row[0])


async def missing_docs(conn: AsyncConnection[Any], invoice_id: int, required: Sequence[str]) -> list[str]:
    """Return the required kinds the invoice still lacks, in the order given (R-1.5)."""
    return [kind for kind in required if await get_file_path(conn, invoice_id, cast(FileKind, kind)) is None]


async def drop_documents(
    conn: AsyncConnection[Any], invoice_id: int, *, uploaded: bool, rule_id: str
) -> None:
    """Delete the rows of the PDFs and XMLs fetched for the invoice (R-3.5, D246); does not commit.

    With ``uploaded``, the documents the sender uploaded after the invoice arrived go too, and
    each is recorded as rejected under ``rule_id`` so no later upload run stores it again. The
    file the invoice arrived as and its photos stay.
    """
    # shortcut: the files stay on disk until housekeeping removes the invoice's folder.
    cur = await conn.execute(
        """
        DELETE FROM files
        WHERE invoice_id = %(id)s
          AND kind IN ('pdf', 'xml')
          AND (
              remote_ref IS NULL
              OR (%(uploaded)s AND id > (SELECT min(id) FROM files WHERE invoice_id = %(id)s))
          )
        RETURNING remote_ref
        """,
        {"id": invoice_id, "uploaded": uploaded},
    )
    for (media_ref,) in await cur.fetchall():
        if media_ref is not None:
            await record_upload_rejection(conn, invoice_id, str(media_ref), rule_id)


async def photo_paths(conn: AsyncConnection[Any], invoice_id: int) -> list[Path]:
    """Return the local paths of the invoice's photos, oldest first; does not commit (R-9.7).

    Read-only: the caller still owns the files until it deletes them after a committed state
    change. :func:`invoicebot.store.flow_b.take_photo_paths` is the clearing counterpart.
    """
    cur = await conn.execute(
        """
        SELECT local_path
        FROM files
        WHERE invoice_id = %s AND kind = 'photo' AND local_path IS NOT NULL
        ORDER BY id
        """,
        (invoice_id,),
    )
    return [Path(str(row[0])) for row in await cur.fetchall()]


async def load_sunat_status(conn: AsyncConnection[Any], invoice_id: int) -> dict[str, object] | None:
    """Return the invoice's stored ``sunat_status_json`` object, or None (R-4.2)."""
    cur = await conn.execute("SELECT sunat_status_json FROM invoices WHERE id = %s", (invoice_id,))
    row = await cur.fetchone()
    if row is None or not isinstance(row[0], dict):
        return None
    return cast(dict[str, object], row[0])


def _ruc_emisor(reading: Reading) -> int | None:
    """Return the issuer RUC as the BIGINT column stores it, or None when missing."""
    value = reading.value("ruc_emisor")
    return None if value is None else int(value)


async def pending_row(conn: AsyncConnection[Any], invoice_id: int) -> tuple[str, str] | None:
    """Return (key, flow) of the row filed before the invoice's PDF, or None (R-5.9, D251)."""
    cur = await conn.execute(
        "SELECT pending_row_key, pending_row_flow FROM invoices WHERE id = %s", (invoice_id,)
    )
    row = await cur.fetchone()
    if row is None or row[0] is None:
        return None
    return cast("tuple[str, str]", (row[0], row[1]))


async def set_pending_row(conn: AsyncConnection[Any], invoice_id: int, row: tuple[str, str] | None) -> None:
    """Store, replace or clear (None) the invoice's pending row (R-5.9, D251). Does not commit."""
    key, flow = row if row is not None else (None, None)
    await conn.execute(
        "UPDATE invoices SET pending_row_key = %s, pending_row_flow = %s WHERE id = %s",
        (key, flow, invoice_id),
    )


async def live_key_holder(
    conn: AsyncConnection[Any], key: str, *, excluding: int
) -> tuple[int, str | None] | None:
    """Return (id, flow) of the other invoice holding ``key`` that is still live (D251).

    ``FAILED`` and ``CANCELLED`` invoices are not live.
    """
    cur = await conn.execute(
        """
        SELECT id, flow_id
        FROM invoices
        WHERE natural_key = %s
          AND id <> %s
          AND state NOT IN (%s, %s)
        FOR UPDATE -- a cancel in flight is waited for, so the row is never handed to it
        """,
        (key, excluding, FAILED, CANCELLED),
    )
    row = await cur.fetchone()
    return None if row is None else (int(row[0]), row[1])
