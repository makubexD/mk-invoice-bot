"""The receipts module: a receipt user's document becomes a claim the admin approves and repays.

Capture reads the document (the kernel's front door and the wiring send it there); from then on the
claim is this module's. An approved claim is an ordinary expense, so the module needs ``expenses``.
"""

from __future__ import annotations

from datetime import timedelta
from functools import partial

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel import guides
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.notices import admins
from invoicebot.kernel.registry import (
    AREA_TITLES,
    RECEIPTS_AREA,
    MenuEntry,
    Module,
    ModuleContext,
    ModuleOff,
    PeriodicTask,
)
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.receipts import approval, claims, listing, screens
from invoicebot.modules.receipts.texts_es import COMMAND_LIST, RECEIPTS
from invoicebot.modules.receipts.way import WAY_BACK

NAME = "receipts"
#: The Menú command, which the screens take as "open the list".
COMMAND = "reembolsos"
#: The summary's counts go out with this area's lines (E-D496).
_SUMMARY_AREA = "gastos"


def build(erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
    """Return the receipts module.

    Raises:
        ModuleOff: ``expenses`` is not enabled (R-U2), or the files and capture's release are not given.
    """
    if "expenses" not in erp.enabled:
        raise ModuleOff("expenses is not enabled", "needs", ("expenses",))
    if deps is None or deps.data_dir is None or deps.receipt_release is None:
        raise ModuleOff("there is no data folder or capture release")
    seams = screens.Seams(
        deps.data_dir,
        admins(roles.owner_profile, roles.admin_profiles),
        deps.sunat,
        deps.expenses_seams,
        deps.receipt_release,
    )

    async def handle(ctx: ModuleContext, msg: InboundMessage) -> None:
        await screens.TABLE.dispatch(ctx, seams, msg, COMMAND)

    wait = timedelta(minutes=erp.focus_timeout_minutes)
    return Module(
        name=NAME,
        area=RECEIPTS_AREA,
        title=AREA_TITLES[RECEIPTS_AREA],
        commands=(MenuEntry(COMMAND, COMMAND_LIST), guides.entry(guides.RECEIPTS)),
        button_prefix=screens.PREFIX,
        handle=guides.WithGuide(handle, guides.RECEIPTS),
        catalog=RECEIPTS,
        way_back=WAY_BACK,
        text_steps=frozenset({screens.REASON_STEP, approval.REJECT_STEP}),
        periodic=(
            PeriodicTask("ask", screens.ASK_EVERY, partial(screens.ask, wait=wait)),
            PeriodicTask("repaid", listing.WATCH_EVERY, partial(listing.watch, release=seams.release)),
            PeriodicTask("purge", listing.PURGE_EVERY, partial(listing.purge, data_dir=seams.data_dir)),
        ),
        summary=listing.OpenClaims(seams.admins),
        summary_area=_SUMMARY_AREA,
        take_claim=claims.add,
    )
