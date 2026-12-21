"""The partner module as the kernel registers it (R-PD13). It needs the catalog's read API and SUNAT."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel import numbers
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import MenuEntry, Module, ModuleContext, ModuleOff
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.partner import ids, screens, texts_es
from invoicebot.modules.partner.mail import PartnerMail
from invoicebot.modules.partner.mail_files import FilesSeams

NAME = ids.NAME


@dataclass(frozen=True)
class Handler:
    """The partner module's handler, holding the seams its screens and mail filing need (R-PD13)."""

    seams: screens.Seams
    files: FilesSeams | None = None

    async def __call__(self, ctx: ModuleContext, msg: InboundMessage) -> None:
        """Open the pressed screen, the command or the home (R-PD13)."""
        await screens.TABLE.dispatch(ctx, self.seams, msg, ids.COMMAND)


def _series(erp: ErpConfig) -> Callable[[str], numbers.Series]:
    """The series partner quotations are numbered from: sales' prefix and the kernel's counter (R-Q22)."""
    prefix = numbers.host_prefix(erp)

    def build(timezone: str) -> numbers.Series:
        return numbers.Series(prefix, timezone, ())

    return build


def _files_seams(erp: ErpConfig, deps: ModuleDeps) -> FilesSeams | None:
    """The Drive and mailbox seams for filing mail attachments, or None when one is missing (R-PD11)."""
    if deps.folders is None or deps.company_mail is None or erp.operations_folder_id is None:
        return None
    return FilesSeams(deps.folders, deps.company_mail, erp.operations_folder_id)


def build(erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
    """Return the partner module.

    Raises:
        ModuleOff: ``catalog`` is not enabled, or SUNAT is not wired.
    """
    if "catalog" not in erp.enabled:
        raise ModuleOff("catalog is not enabled", "needs", ("catalog",))
    if deps is None:
        raise ModuleOff("SUNAT is not wired")
    seams = screens.Seams(sunat=deps.sunat, series=_series(erp), roles=roles)
    partner_mail = PartnerMail(roles)
    deps.partner_mail.held = partner_mail.incoming
    return Module(
        name=NAME,
        area=ids.AREA,
        title=texts_es.PARTNER.title,
        commands=(MenuEntry(ids.COMMAND, texts_es.MENU),),
        button_prefix=ids.PREFIX,
        handle=Handler(seams, _files_seams(erp, deps)),
        catalog=texts_es.PARTNER,
        text_steps=frozenset(screens.TABLE.steps),
        mail=partner_mail,
    )
