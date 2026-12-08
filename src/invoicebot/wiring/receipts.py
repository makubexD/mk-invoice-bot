"""Capture as a receipt user sees it: the person exists and has one filing-only flow (R-U4, E-D240).

Capture reads who a sender is, what flows they have and where files go from its ``Config``. A person
added in the bot is not in ``config.yaml``, so for their messages and jobs capture is given a copy of
it that holds them and nothing of the owner's flows.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import InboundMessage
from invoicebot.config.models import (
    Config,
    Flow,
    GoogleDriveSink,
    GoogleSheetsSink,
    Profile,
    Routing,
    RoutingRule,
)
from invoicebot.kernel.context import ReceiptIntake
from invoicebot.kernel.people import DbSenders
from invoicebot.kernel.registry import RECEIPTS_AREA, Registry
from invoicebot.kernel.store import DbPerson
from invoicebot.pipeline.commands import parse_command
from invoicebot.pipeline.intake import handle_inbound
from invoicebot.pipeline.intake_config import intake_settings
from invoicebot.sunat.key_text import parse_key_text

FLOW = "recibos"
_FLOW_LABEL = "Recibos"
_NAME_MAX = 40
#: What a folder name may hold besides letters and digits: no ``/`` and no template braces (R-U5).
_NAME_PUNCTUATION = frozenset(" ._-")
#: The capture commands a receipt user may run: their own receipts only (R-U3, R-U6).
COMMANDS = ("estado", "pendientes", "cancelar", "reprocesar")


@dataclass(frozen=True)
class ReceiptTarget:
    """Where receipts are filed: the Google account, the Drive folder and the sheet tab (R-U2)."""

    account: str
    folder_id: str
    spreadsheet_id: str
    tab: str


def folder_name(person: DbPerson) -> str:
    """Name the person's folder and "Persona" cell: their cleaned name and their id (R-U5, E-D242).

    The name came from a channel profile, so only letters, digits, spaces and ``. _ -`` are kept.
    """
    kept = "".join(c for c in person.display_name if c.isalnum() or c in _NAME_PUNCTUATION)
    name = " ".join(kept.split())[:_NAME_MAX].strip(" ._-")
    return f"{name} ({person.profile_id})" if name else person.profile_id


def _flow(person: DbPerson, target: ReceiptTarget) -> Flow:
    """The one flow a receipt user has: read, file in their folder, write their row (R-U4, R-U5)."""
    name = folder_name(person)
    return Flow(
        label=_FLOW_LABEL,
        accepted_tipos=["01", "03"],
        fetchers=[],
        required_docs=[],
        deliver_without_docs=False,
        sinks=[
            GoogleDriveSink(
                kind="google_drive",
                account=target.account,
                root_folder_id=target.folder_id,
                path=name + "/{fecha:%Y}/{fecha:%m}",
                filename="{fecha:%Y-%m-%d}_{ruc_emisor}_{serie}-{numero}",
                upload=["photo", "pdf", "xml"],
            ),
            GoogleSheetsSink(
                kind="google_sheets",
                account=target.account,
                spreadsheet_id=target.spreadsheet_id,
                tab=target.tab,
                existing=True,
                columns={
                    "Persona": name,
                    "Fecha": "{fecha:%d/%m/%Y}",
                    "RUC": "{ruc_emisor}",
                    "Razón social": "{razon_social}",
                    "Tipo": "{tipo_desc}",
                    "Serie-Número": "{serie}-{numero}",
                    "Base": "{base}",
                    "IGV": "{igv}",
                    "Total": "{total}",
                    "Foto": "{link_photo}",
                    "PDF": "{link_pdf}",
                },
            ),
        ],
    )


def view(cfg: Config, person: DbPerson, target: ReceiptTarget) -> Config:
    """Return the config capture runs with for ``person``'s messages and jobs (R-U4, E-D240).

    Only the receipts flow exists, only the company's RUC routes to it and another buyer is refused.
    The person is not an admin and chat teaching is off. ``model_copy`` skips validation on purpose:
    ``config.yaml`` may not name a ``p-<n>`` profile, and this copy exists to hold one.
    """
    profile = Profile(
        name=person.display_name,
        legal_name=folder_name(person),
        whatsapp=person.whatsapp,
        telegram_user_id=person.telegram_user_id,
        flows=[FLOW],
    )
    rule = RoutingRule(id=FLOW, when={"num_doc_adq": [cfg.owner.ruc]}, flow=FLOW)
    return cfg.model_copy(
        update={
            "profiles": {**cfg.profiles, person.profile_id: profile},
            "flows": {FLOW: _flow(person, target)},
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
        return command[0] in COMMANDS
    if msg.button_id is not None:
        return True
    # A document key starts a fetch that can cost money (R-S8).
    return bool(msg.text.strip()) and parse_key_text(msg.text) is None


def target_of(registry: Registry) -> Callable[[], ReceiptTarget] | None:
    """Return where receipts are filed now, read on each call, or None while the module is off (R-U2)."""
    live = next((m.settings for m in registry.modules if m.area == RECEIPTS_AREA), None)
    if live is None:
        return None

    def target() -> ReceiptTarget:
        current: Any = live.current  # the receipts module's model, which this package may not import
        return ReceiptTarget(
            current.account, current.folder_id, current.sheet.spreadsheet_id, current.sheet.tab
        )

    return target


def intake(cfg: Config, registry: Registry, senders: DbSenders) -> ReceiptIntake | None:
    """Return capture's intake for receipt users, or None while the module is off (R-U3)."""
    target = target_of(registry)
    if target is None:
        return None

    async def take(conn: AsyncConnection[Any], msg: InboundMessage) -> bool:
        person = senders.get(msg.profile_id)
        if person is None or not takes(msg):
            return False
        settings = intake_settings(view(cfg, person, target()))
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
