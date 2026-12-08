"""Capture as a receipt user sees it: the person exists and has one read-only flow (R-U4, E-D240).

Capture reads who a sender is, what flows they have and where files go from its ``Config``. A person
added in the bot is not in ``config.yaml``, so for their messages and jobs capture is given a copy of
it that holds them and nothing of the owner's flows.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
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
from invoicebot.kernel.context import ReceiptIntake
from invoicebot.kernel.menu import RECEIPT_COMMANDS
from invoicebot.kernel.people import DbSenders
from invoicebot.kernel.registry import RECEIPTS_AREA, Module, Registry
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
from invoicebot.store.db import Pool
from invoicebot.store.invoices import load_invoice_head
from invoicebot.sunat.key_text import parse_key_text

FLOW = "recibos"
_FLOW_LABEL = "Recibos"
_NAME_MAX = 40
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
    """Name the person's folder and "Persona" cell: their cleaned name and their id (R-U5, E-D242).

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
    if msg.attachments:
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

    async def take(conn: AsyncConnection[Any], msg: InboundMessage) -> bool:
        person = senders.get(msg.profile_id)
        if person is None or not takes(msg):
            return False
        settings = intake_settings(view(cfg, person))
        await handle_inbound(
            conn,
            msg,
            max_queued_per_sender=settings.max_queued_per_sender,
            media_max_bytes=settings.media_max_bytes,
            timezone=settings.timezone,
            roles=settings.roles,
        )
        return True

    return take


@dataclass(frozen=True)
class PersonJobs:
    """What running a receipt user's job needs; ``build`` makes the handlers for one config."""

    pool: Pool
    cfg: Config
    senders: DbSenders
    build: Callable[[Config], Mapping[str, Handler]]


def per_person(jobs: PersonJobs, registry: Registry, handlers: Mapping[str, Handler]) -> dict[str, Handler]:
    """Return ``handlers`` with a receipt user's jobs run on their view of the config (R-U4, R-U5).

    Any other job runs as before. While the module is off, or once the person is gone, their job also
    reaches the owner's handler, which does not know them and fails it: nothing of theirs is ever
    processed with the owner's flows.
    """
    if receipts_module(registry) is None:
        return dict(handlers)

    async def run(job: Job) -> None:
        async with jobs.pool.connection() as conn:
            head = await load_invoice_head(conn, job.invoice_id)
        person = None if head is None else jobs.senders.get(head.profile_id)
        if person is None:
            await handlers[job.step](job)
            return
        await jobs.build(view(jobs.cfg, person))[job.step](job)

    return {**handlers, **{step: run for step in VIEW_STEPS if step in handlers}}
