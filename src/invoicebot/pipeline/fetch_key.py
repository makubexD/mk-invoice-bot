"""Start an invoice from a typed document key: the invoice, its reading and the ``fetch_key`` job (R-S10).

The sender typed RUC, series and number, so there is no photo to read. The key becomes a reading
whose fields all come from ``clave``, and the natural key is claimed at once, so a document the
profile already holds is a duplicate before anything is fetched (BR-E04). This module depends on
``store``, ``queue`` and the pipeline's reply helpers, never on ``api`` or ``events``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, Literal
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection, Rollback

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.channels.buttons import button_id
from invoicebot.extract.fields import Field, Reading
from invoicebot.pipeline.edits import parse_field
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.pipeline.questions import STATUS_ACTION
from invoicebot.pipeline.route import NATURAL_KEY_FIELDS, RULE_DUPLICATE, natural_key
from invoicebot.pipeline.steps import FETCH_KEY_STEP
from invoicebot.pipeline.summary import issuer_desc
from invoicebot.queue.jobs import enqueue
from invoicebot.rules.messages_es import BUTTON_STATUS, MESSAGES, TIPO_NAME
from invoicebot.store.flow_b import load_flow_data, merge_flow_data
from invoicebot.store.invoices import (
    Duplicate,
    claim_natural_key,
    count_active_jobs,
    create_invoice,
    load_reading,
    save_reading,
)
from invoicebot.store.messages import link_message_to_invoice
from invoicebot.sunat.key_text import KeyText

#: The flow-data entry that holds the key an invoice without a file is waiting on (R-S10).
KEY_DATA: Final = "clave"
#: BR-S01: the sender already has ``max_queued`` active jobs.
RULE_BACK_PRESSURE: Final = "BR-S01"  # shortcut: intake.py names it too; one home once both import it
#: BR-K01: the key was taken and the document is being looked up.
RULE_KEY_RECEIVED: Final = "BR-K01"
#: The reading's confidence for a field the owner typed.
TYPED_CONFIDENCE: Final = 1.0


@dataclass(frozen=True)
class KeyStart:
    """What starting a key fetch did: ``invoice_id`` is None unless an invoice was created."""

    status: Literal["queued", "duplicate", "back_pressure"]
    invoice_id: int | None


async def key_of(conn: AsyncConnection[Any], invoice_id: int) -> KeyText | None:
    """Return the key an invoice without a file is waiting on, or None when it holds none (R-S10)."""
    entry = (await load_flow_data(conn, invoice_id)).get(KEY_DATA)
    if not isinstance(entry, dict):
        return None
    try:
        return KeyText(entry["ruc"], entry["tipo"], entry["serie"], entry["numero"])
    except KeyError:
        return None


async def start_key_fetch(
    conn: AsyncConnection[Any], msg: InboundMessage, key: KeyText, max_queued: int, timezone: str
) -> KeyStart:
    """Create the invoice for ``key`` and queue its fetch, in the caller's transaction (R-S10).

    A full queue answers BR-S01 and creates nothing. A key a live invoice of the profile holds
    answers BR-E04 and leaves no invoice behind: the creation is rolled back with a savepoint.
    """
    addressee = Addressee(msg.channel, msg.profile_id)
    active = await count_active_jobs(conn, msg.profile_id)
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
    """Return the reading the key spells: four ``clave`` fields, canonical as an edit gives them."""
    typed = {"ruc_emisor": key.ruc, "tipo": key.tipo, "serie": key.serie, "numero": key.numero}
    fields = {
        name: Field(_canonical(name, typed[name]), "clave", TYPED_CONFIDENCE) for name in NATURAL_KEY_FIELDS
    }
    return Reading(fields, None)


def _canonical(name: str, value: str) -> str:
    """Return ``value`` as an edit would store it; a value the edit rules refuse (tipo 07, 08) stays."""
    return parse_field(name, value).fields.get(name, value)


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
