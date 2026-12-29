"""The admin module's one public entry: build it for the registry (R-K2)."""

from invoicebot.kernel import guides
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import AREA_TITLES, FileSteps, MenuEntry, Module
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.admin import NAME, join, messages, module_screens, settings_change
from invoicebot.modules.admin import texts_es as texts
from invoicebot.modules.admin.handler import COMMAND, PREFIX, TEXT_STEPS, AdminHandler
from invoicebot.modules.admin.settings import live_section, paid_templates_on
from invoicebot.modules.admin.way import WAY_BACK

__all__ = ["NAME", "build", "paid_templates_on"]


def build(erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
    """Return the admin module; from ``erp.yaml`` it reads the bot name, ``enabled`` and its own section."""
    return Module(
        name=NAME,
        area=NAME,
        title=AREA_TITLES[NAME],
        commands=(MenuEntry(COMMAND, texts.MENU_TITLE), guides.entry(guides.ADMIN)),
        button_prefix=PREFIX,
        handle=guides.WithGuide(
            AdminHandler(
                roles,
                erp.telegram_bot_username,
                whatsapp_number=erp.whatsapp_bot_number,
                catalog_enabled="catalog" in erp.enabled,
                bank_enabled="bank" in erp.enabled,
                control=None if deps is None else deps.control,
                sunat=None if deps is None else deps.sunat,
                draft_writer=None if deps is None else deps.partner_draft,
            ),
            guides.ADMIN,
        ),
        catalog=texts.ADMIN_CATALOG,
        way_back=WAY_BACK,
        text_steps=messages.TEXT_STEPS | settings_change.TEXT_STEPS | module_screens.TEXT_STEPS | TEXT_STEPS,
        files=FileSteps(
            frozenset({settings_change.IMAGE_STEP}),
            lambda _focus: None,
            settings_change.IMAGE_STEP,
            ask_elsewhere=False,
        ),
        settings=live_section(erp.modules.get(NAME, {})),
        daily=(join.PURGE_TASK,),
    )
