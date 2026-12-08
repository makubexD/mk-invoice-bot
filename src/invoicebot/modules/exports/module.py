"""The exports module as the kernel registers it (R-E1)."""

from __future__ import annotations

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.live_settings import EXPORTS, LiveSection, NumberKind, Setting, TextKind, TimeKind
from invoicebot.kernel.registry import AREA_TITLES, MenuEntry, Module, ModuleContext, ModuleOff
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.exports import ids
from invoicebot.modules.exports.settings import ExportsSettings
from invoicebot.modules.exports.texts_es import EXPORTS as CATALOG

NAME = ids.NAME


async def _home(ctx: ModuleContext, msg: InboundMessage) -> None:  # noqa: ARG001  # the Handler port
    """EM-001; the operations under it come with the next steps of the plan."""
    await ctx.reply("EM-001")


def _live(erp: ErpConfig) -> LiveSection[ExportsSettings]:
    time, word = TimeKind(), TextKind()
    items = (
        Setting("exports.load_hour", EXPORTS, "EM-184", time),
        Setting("exports.guide_gross_kg", EXPORTS, "EM-185", NumberKind(), "EM-036"),
        Setting("exports.guide_from", EXPORTS, "EM-186", time),
        Setting("exports.guide_until", EXPORTS, "EM-187", time),
        Setting("exports.payment_terms", EXPORTS, "EM-188", word),
        Setting("exports.incoterm", EXPORTS, "EM-189", word),
        Setting("exports.loading_port", EXPORTS, "EM-190", word),
        Setting("exports.documents_at", EXPORTS, "EM-191", time),
        Setting("exports.bl_from", EXPORTS, "EM-192", time),
        Setting("exports.bl_until", EXPORTS, "EM-193", time),
    )
    return LiveSection(erp.modules.get(NAME, {}), ExportsSettings.model_validate, items)


def build(erp: ErpConfig, _roles: Roles, deps: ModuleDeps | None) -> Module:
    """Return the exports module.

    Raises:
        ModuleOff: Drive or ``sales`` is missing; the others still start.
        ValueError: ``modules.exports`` holds a bad value or an unknown key.
    """
    if "sales" not in erp.enabled:
        raise ModuleOff("sales is not enabled")
    if deps is None or deps.folders is None or erp.operations_folder_id is None:
        raise ModuleOff("Drive is not wired")
    return Module(
        name=NAME,
        area=ids.AREA,
        title=AREA_TITLES[ids.AREA],
        commands=(MenuEntry(ids.COMMAND, "EM-194"),),
        button_prefix=ids.PREFIX,
        handle=_home,
        catalog=CATALOG,
        settings=_live(erp),
    )
