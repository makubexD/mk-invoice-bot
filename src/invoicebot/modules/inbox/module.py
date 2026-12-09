"""The inbox module as the kernel registers it (R-I1). Only the admin is answered."""

from __future__ import annotations

from collections.abc import Mapping

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import Handler, MenuEntry, Module, ModuleContext, ModuleOff
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.inbox import ids, screens, texts_es
from invoicebot.modules.inbox.intake import Intake
from invoicebot.modules.inbox.screens_link import Linking
from invoicebot.modules.inbox.summary import InboxSummary

NAME = ids.NAME


def _handler(buttons: Mapping[str, screens.Screen]) -> Handler:
    async def handle(ctx: ModuleContext, msg: InboundMessage) -> None:
        """Open the pressed screen; anything else opens the list."""
        function = None
        arg = ""
        if msg.button_id is not None:
            name, _, arg = msg.button_id.removeprefix(ids.PREFIX).partition("_")
            function = buttons.get(name)
        if function is None:
            await screens.listing(ctx)
            return
        await function(ctx, msg, arg)

    return handle


def build(erp: ErpConfig, _roles: Roles, deps: ModuleDeps | None) -> Module:
    """Return the inbox module.

    Raises:
        ModuleOff: the config has no company mailbox, or the server cannot reach one.
    """
    if erp.mail is None:
        raise ModuleOff("inbox needs the mail section", "missing", ("mail",))
    if deps is None or deps.company_mail is None:
        raise ModuleOff("inbox needs the company mailbox")
    return Module(
        name=NAME,
        area=ids.AREA,
        title=texts_es.INBOX.title,
        commands=(MenuEntry(ids.COMMAND, "BZ-101"),),
        button_prefix=ids.PREFIX,
        handle=_handler(screens.SCREENS | Linking(deps.company_mail, deps.expenses_seams).screens),
        catalog=texts_es.INBOX,
        mail=Intake(),
        summary=InboxSummary(),
    )
