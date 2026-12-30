"""Register in capture a PDF the bot already holds, as a message of the person who asked (R-W19).

The file is stored before the job is queued, so the invoice goes straight to ``extract`` and
``download`` has nothing to do (E-D465). From there capture's own checks and messages apply.
"""

import asyncio
import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from psycopg import AsyncConnection

from invoicebot.channels.base import Attachment, ChannelName, InboundMessage
from invoicebot.channels.profiles import sender_role
from invoicebot.config.models import Config
from invoicebot.fetchers.base import is_pdf
from invoicebot.kernel import store
from invoicebot.kernel.wiring import InvoiceRefused
from invoicebot.pipeline.handlers import TMP_DIRECTORY
from invoicebot.pipeline.intake import LOCK_PREFIX, RULE_ACK
from invoicebot.pipeline.intake_config import admin_profiles
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.pipeline.steps import EXTRACT_STEP
from invoicebot.queue.jobs import enqueue
from invoicebot.rules.messages_es import MESSAGES
from invoicebot.store.invoices import FileRecord, add_file, create_invoice
from invoicebot.store.messages import link_message_to_invoice, store_inbound

PDF_MIME = "application/pdf"
#: Marks a message and its file as handed over by the bot, not received from a channel.
HANDED_REF = "erp-register"


@dataclass(frozen=True, slots=True)
class CaptureRegistrar:
    """Capture's door for a module that holds an invoice's PDF."""

    cfg: Config
    data_dir: Path

    @property
    def max_pdf_bytes(self) -> int:
        """Capture's PDF cap."""
        return self.cfg.limits.media.max_bytes.pdf

    def can_register(self, profile_id: str) -> bool:
        """Only a config profile has capture flows to route an invoice to."""
        return profile_id in self.cfg.profiles

    async def lock(self, conn: AsyncConnection[Any], profile_id: str) -> None:
        """Take the lock capture's intake takes for this person, until the transaction ends (PT-2)."""
        await conn.execute(store.LOCK_SQL, (LOCK_PREFIX + profile_id,))

    async def register(
        self,
        conn: AsyncConnection[Any],
        profile_id: str,
        channel: ChannelName,
        pdf: bytes,
        *,
        ack: bool = True,
    ) -> int:
        """Create the invoice, its file and its ``extract`` job in the caller's transaction.

        ``ack=False`` queues no BR-S09 acknowledgement: the caller sends its own message in the same
        transaction (inbox R-I18).

        The same bytes registered twice are two invoices here; capture's route step answers
        the second one as a duplicate (BR-E04).

        Raises:
            InvoiceRefused: the file is over capture's PDF cap or is not a PDF; nothing is written.
            ValueError: the profile cannot capture.
        """
        if not self.can_register(profile_id):
            raise ValueError("this profile has no capture flow")
        if len(pdf) > self.max_pdf_bytes:
            raise InvoiceRefused("too large")
        if not is_pdf(pdf):
            raise InvoiceRefused("not a PDF")
        ref = f"{HANDED_REF}-{uuid4().hex}"
        path = self.data_dir / TMP_DIRECTORY / f"{ref}.pdf"
        await self.lock(conn, profile_id)
        # shortcut: a rolled back transaction leaves this file in tmp, as a failed download does.
        await asyncio.to_thread(_write, path, pdf)
        msg = InboundMessage(
            channel=channel,
            external_id=ref,
            profile_id=profile_id,
            sender_role=sender_role(profile_id, self.cfg.owner.profile, admin_profiles(self.cfg)),
            attachments=[Attachment(kind="pdf", media_ref=ref, mime=PDF_MIME, size=len(pdf))],
            received_at=await store.db_now(conn),
        )
        await store_inbound(conn, msg)
        invoice_id = await create_invoice(conn, profile_id, channel)
        await link_message_to_invoice(conn, channel, ref, invoice_id)
        record = FileRecord(
            kind="pdf",
            local_path=str(path),
            remote_ref=ref,
            sha256=hashlib.sha256(pdf).hexdigest(),
            size=len(pdf),
        )
        await add_file(conn, invoice_id, record)
        # shortcut: no BR-S01 queue cap; a press registers one invoice, and the inbox's scan is capped by
        # ``max_registered_per_day``.
        await enqueue(conn, invoice_id, EXTRACT_STEP)
        if ack:
            text = MESSAGES[RULE_ACK].format(id=invoice_id)
            await queue_message(conn, Addressee(channel, profile_id), text, rule_id=RULE_ACK)
        return invoice_id


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
