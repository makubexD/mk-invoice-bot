"""Capture as a receipt user sees it: the person exists and has one filing-only flow (R-U4, E-D240).

Capture reads who a sender is, what flows they have and where files go from its ``Config``. A person
added in the bot is not in ``config.yaml``, so for their messages and jobs capture is given a copy of
it that holds them and nothing of the owner's flows.
"""

from __future__ import annotations

from dataclasses import dataclass

from invoicebot.config.models import (
    Config,
    Flow,
    GoogleDriveSink,
    GoogleSheetsSink,
    Profile,
    Routing,
    RoutingRule,
)
from invoicebot.kernel.store import DbPerson

FLOW = "recibos"
_FLOW_LABEL = "Recibos"
_NAME_MAX = 40
#: What a folder name may hold besides letters and digits: no ``/`` and no template braces (R-U5).
_NAME_PUNCTUATION = frozenset(" ._-")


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
