"""Capture as a receipt user sees it: the person exists and has one read-only flow (R-U4, E-D240).

Capture reads who a sender is, what flows they have and where files go from its ``Config``. A person
added in the bot is not in ``config.yaml``, so for their messages and jobs capture is given a copy of
it that holds them and nothing of the owner's flows. Where capture would file their document, the
receipts module takes it as a claim instead (R-U9).
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import InboundMessage
from invoicebot.config.models import (
    Config,
    Flow,
    Profile,
    Routing,
    RoutingRule,
)
from invoicebot.extract.fields import ISSUER_NAME
from invoicebot.extract.ubl import invoice_currency
from invoicebot.kernel.capture_docs import effective_flow
from invoicebot.kernel.context import ReceiptIntake, ReceiptTake
from invoicebot.kernel.menu import RECEIPT_COMMANDS
from invoicebot.kernel.people import DbSenders
from invoicebot.kernel.registry import (
    RECEIPTS_AREA,
    RECEIPTS_FOLDER,
    Module,
    ReadReceipt,
    Registry,
)
from invoicebot.kernel.store import DbPerson
from invoicebot.pipeline.commands import parse_command
from invoicebot.pipeline.extract import ROUTE_STEP
from invoicebot.pipeline.handlers import EXTRACT_STEP
from invoicebot.pipeline.intake import handle_inbound
from invoicebot.pipeline.intake_config import intake_settings
from invoicebot.pipeline.steps import ATTACH_STEP, DELIVER_STEP, FETCH_STEP, SUNAT_RECHECK_STEP
from invoicebot.pipeline.validate import VALIDATE_STEP
from invoicebot.queue.jobs import Job
from invoicebot.queue.worker import Handler
from invoicebot.states import DELIVERING, DONE, StateMoved
from invoicebot.store.db import Pool
from invoicebot.store.flow_b import take_photo_paths
from invoicebot.store.invoices import (
    FileKind,
    get_file_path,
    held_by_another,
    load_invoice_head,
    load_reading,
    set_state,
    sunat_answer,
)
from invoicebot.sunat.key_text import parse_key_text
from invoicebot.sunat.verdict import confirms

FLOW = "recibos"
_FLOW_LABEL = "Recibos"
_NAME_MAX = 40
#: The file a claim keeps, best first: the photo when there is no PDF, the XML when there is neither.
_KEPT_KINDS: tuple[FileKind, ...] = ("pdf", "photo", "xml")
_MIMES = {".pdf": "application/pdf", ".xml": "application/xml", ".png": "image/png", ".jpg": "image/jpeg"}
#: The catalogued routing rule "the buyer is the company's RUC": capture refuses any other id.
_COMPANY_RULE = "BR-R01"
#: What the profile's legal name may hold besides letters and digits: no ``/`` and no template braces.
_NAME_PUNCTUATION = frozenset(" ._-")
#: The job steps that read the config, so they run with the person's view of it (R-U4).
VIEW_STEPS = (
    EXTRACT_STEP,
    ROUTE_STEP,
    VALIDATE_STEP,
    SUNAT_RECHECK_STEP,
    FETCH_STEP,
    ATTACH_STEP,
    DELIVER_STEP,
)


def plain_name(person: DbPerson) -> str:
    """Return the person's legal name in capture's copy of the config: cleaned name and id (E-D240).

    The name came from a channel profile, so only letters, digits, spaces and ``. _ -`` are kept.
    """
    kept = "".join(c for c in person.display_name if c.isalnum() or c in _NAME_PUNCTUATION)
    name = " ".join(kept.split())[:_NAME_MAX].strip(" ._-")
    return f"{name} ({person.profile_id})" if name else person.profile_id


#: The one flow a receipt user has: read and check, nothing fetched and nothing filed (R-U4, E-D490).
_FLOW = Flow(
    label=_FLOW_LABEL,
    accepted_tipos=["01", "03"],
    fetchers=[],
    required_docs=[],
    deliver_without_docs=False,
    sinks=[],
)


def view(cfg: Config, person: DbPerson) -> Config:
    """Return the config capture runs with for ``person``'s messages and jobs (R-U4, E-D240).

    Only the receipts flow exists, only the company's RUC routes to it and another buyer is refused.
    The person is not an admin and chat teaching is off. ``model_copy`` skips validation on purpose:
    ``config.yaml`` may not name a ``p-<n>`` profile, and this copy exists to hold one.
    """
    profile = Profile(
        name=person.display_name,
        legal_name=plain_name(person),
        whatsapp=person.whatsapp,
        telegram_user_id=person.telegram_user_id,
        flows=[FLOW],
    )
    rule = RoutingRule(id=_COMPANY_RULE, when={"num_doc_adq": [cfg.owner.ruc]}, flow=FLOW)
    return cfg.model_copy(
        update={
            "profiles": {**cfg.profiles, person.profile_id: profile},
            "flows": {FLOW: _FLOW},
            "routing": Routing(confirm_mode=cfg.routing.confirm_mode, rules=[rule], unmatched="reject"),
            "gaps": cfg.gaps.model_copy(update={"teach_via_chat": False}),
        }
    )


def takes(msg: InboundMessage) -> bool:
    """Whether capture takes ``msg`` from a receipt user (R-U3).

    A command button carries the command as its id, so it passes the same list as a typed one.
    """
    if msg.attachments or msg.refused_file:
        return True
    command = parse_command(msg.button_id if msg.button_id is not None else msg.text)
    if command is not None:
        return command[0] in RECEIPT_COMMANDS
    if msg.button_id is not None:
        return True
    # A document key starts a fetch that can cost money (R-S8).
    return bool(msg.text.strip()) and parse_key_text(msg.text) is None


def receipts_module(registry: Registry) -> Module | None:
    """Return the receipts module, or None while it is off (R-U2)."""
    return next((m for m in registry.modules if m.area == RECEIPTS_AREA), None)


def intake(cfg: Config, registry: Registry, senders: DbSenders) -> ReceiptIntake | None:
    """Return capture's intake for receipt users, or None while the module is off (R-U3)."""
    if receipts_module(registry) is None:
        return None

    async def take(conn: AsyncConnection[Any], msg: InboundMessage) -> ReceiptTake:
        person = senders.get(msg.profile_id)
        if person is None or not takes(msg):
            return ReceiptTake.REFUSED
        settings = intake_settings(view(cfg, person), effective_flow)
        result = await handle_inbound(
            conn,
            msg,
            max_queued_per_sender=settings.max_queued_per_sender,
            media_max_bytes=settings.media_max_bytes,
            timezone=settings.timezone,
            roles=settings.roles,
        )
        return ReceiptTake.UNREAD if result.unread else ReceiptTake.TAKEN

    return take


TakeClaim = Callable[[AsyncConnection[Any], ReadReceipt], Awaitable[None]]


#: The fields a claim is paid by; one the sender typed is flagged on the card (E-D501).
_CLAIMED = ("tipo", "ruc_emisor", "serie", "numero", "total")


def _keep(source: Path, folder: Path, invoice_id: int, kind: str) -> tuple[Path, str]:
    """Copy ``source`` to the claim's own file and return it with the sha256 of its bytes."""
    suffix = f".{kind}" if kind != "photo" else ".png" if source.suffix.lower() == ".png" else ".jpg"
    data = source.read_bytes()
    folder.mkdir(parents=True, exist_ok=True)
    kept = folder / f"{invoice_id}{suffix}"
    kept.write_bytes(data)
    return kept, hashlib.sha256(data).hexdigest()


async def _read(conn: AsyncConnection[Any], invoice_id: int, folder: Path) -> ReadReceipt:
    """Copy the invoice's document and return what the claim records about it."""
    head = await load_invoice_head(conn, invoice_id)
    reading = await load_reading(conn, invoice_id)
    paths = {kind: await get_file_path(conn, invoice_id, kind) for kind in _KEPT_KINDS}
    kind = next((k for k in _KEPT_KINDS if paths[k] is not None), None)
    total = None if reading is None else reading.amount("total")
    if head is None or reading is None or total is None or kind is None:
        raise ValueError(f"invoice {invoice_id} has no reading or file to claim")
    # shortcut: capture reads no currency, so only an XML can say it is dollars; the admin sees
    # the document itself before approving.
    xml = paths["xml"]
    currency = None if xml is None else invoice_currency(await asyncio.to_thread(Path(xml).read_bytes))
    if currency not in (None, "PEN", "USD"):
        # Failing is seen; a claim in soles for another currency's amount would not be.
        raise ValueError(f"invoice {invoice_id} is in a currency no claim can hold")
    ruc = reading.value("ruc_emisor") or ""
    answer = await sunat_answer(conn, invoice_id)
    seen = await held_by_another(conn, invoice_id)
    # Last, so that a failure above leaves no copy behind.
    kept, sha256 = await asyncio.to_thread(_keep, Path(str(paths[kind])), folder, invoice_id, kind)
    return ReadReceipt(
        invoice_id=invoice_id,
        sender=head.profile_id,
        ruc=ruc,
        tipo=reading.value("tipo") or "",
        serie=reading.value("serie") or "",
        numero=reading.value("numero") or "",
        vendor=reading.value("razon_social") or reading.value(ISSUER_NAME) or ruc,
        total=total,
        currency=currency or "PEN",
        sha256=sha256,
        file_name=kept.name,
        mime=_MIMES[kept.suffix],
        seen_in_capture=seen,
        typed_by_sender=any(
            (field := reading.fields.get(name)) is not None and field.source == "user" for name in _CLAIMED
        ),
        sunat_unconfirmed=answer is not None and not confirms(answer[0]),
    )


def claim_handler(pool: Pool, data_dir: Path, take_claim: TakeClaim) -> Handler:
    """Build the filing step of a receipt user: a claim, and capture's invoice done (R-U9, E-D490).

    A job whose invoice is no longer ``DELIVERING`` does nothing. The claim and ``DONE`` commit
    together; capture's photo is deleted only after that.
    """

    async def handle(job: Job) -> None:
        folder = data_dir / RECEIPTS_FOLDER
        async with pool.connection() as conn:
            head = await load_invoice_head(conn, job.invoice_id)
            if head is None or head.state != DELIVERING:
                return
            receipt = await _read(conn, job.invoice_id, folder)
        try:
            async with pool.connection() as conn, conn.transaction():
                await set_state(conn, job.invoice_id, DONE, expected=DELIVERING)
                await take_claim(conn, receipt)
                photos = await take_photo_paths(conn, job.invoice_id)
        except StateMoved as moved:
            if moved.actual != DONE:  # DONE: another run of this job owns the same kept file
                await asyncio.to_thread((folder / receipt.file_name).unlink, missing_ok=True)
            return
        for photo in photos:
            await asyncio.to_thread(photo.unlink, missing_ok=True)

    return handle


@dataclass(frozen=True)
class PersonJobs:
    """What running a receipt user's job needs; ``build`` makes the handlers for one config."""

    pool: Pool
    cfg: Config
    senders: DbSenders
    data_dir: Path
    build: Callable[[Config], Mapping[str, Handler]]


def per_person(jobs: PersonJobs, registry: Registry, handlers: Mapping[str, Handler]) -> dict[str, Handler]:
    """Return ``handlers`` with a receipt user's jobs run on their view of the config (R-U4).

    Any other job runs as before. While the module is off, or once the person is gone, their job also
    reaches the owner's handler, which does not know them and fails it: nothing of theirs is ever
    processed with the owner's flows.
    """
    module = receipts_module(registry)
    if module is None or module.take_claim is None:
        return dict(handlers)
    claim = claim_handler(jobs.pool, jobs.data_dir, module.take_claim)

    async def run(job: Job) -> None:
        async with jobs.pool.connection() as conn:
            head = await load_invoice_head(conn, job.invoice_id)
        person = None if head is None else jobs.senders.get(head.profile_id)
        if person is None:
            await handlers[job.step](job)
            return
        if job.step == DELIVER_STEP:
            await claim(job)
            return
        await jobs.build(view(jobs.cfg, person))[job.step](job)

    # The claim step exists even when no flow of the owner's registers a delivery.
    return {**handlers, **{step: run for step in VIEW_STEPS if step in handlers or step == DELIVER_STEP}}
