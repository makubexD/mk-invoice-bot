"""The admin module's own setting: whether late WhatsApp notices may be paid for (E-D220)."""

from typing import Literal

from pydantic import BaseModel, ConfigDict

from invoicebot.kernel.live_settings import MESSAGING, ChoiceKind, LiveSection, LiveSettings, Setting
from invoicebot.modules.admin import texts_es as texts

PAID_TEMPLATES_KEY = "admin.whatsapp_paid_templates"
_ON = "on"
_OFF = "off"


class AdminSettings(BaseModel):
    """``modules.admin`` of ``erp.yaml``; nothing is paid for unless it says so."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    whatsapp_paid_templates: Literal["off", "on"] = "off"


def live_section(section: dict[str, object]) -> LiveSection[AdminSettings]:
    """Return the module's settings, starting from the host file's ``section``."""
    paid = Setting(
        PAID_TEMPLATES_KEY,
        MESSAGING,
        texts.PAID_TEMPLATES,
        ChoiceKind(lambda words: ((_OFF, words[texts.PAID_NO]), (_ON, words[texts.PAID_YES]))),
        owner_value=_ON,  # zero cost: only the owner's own choice may start a bill
    )
    return LiveSection(section, AdminSettings.model_validate, (paid,))


def paid_templates_on(settings: LiveSettings) -> bool:
    """Return whether the admin allows paying for WhatsApp templates now."""
    section = settings.section(PAID_TEMPLATES_KEY)
    return section is not None and section.value(PAID_TEMPLATES_KEY) == _ON
