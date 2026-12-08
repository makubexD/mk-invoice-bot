"""Unit tests for the admin's switch for paid WhatsApp templates (E-D220)."""

from datetime import UTC, datetime

import pytest

from invoicebot.kernel.live_settings import LiveSettings
from invoicebot.kernel.setting_store import StoredSetting
from invoicebot.modules.admin.settings import PAID_TEMPLATES_KEY, live_section, paid_templates_on


def test_nothing_is_paid_for_by_default() -> None:
    """E-D220: with no host value and no change in the bot, paying is off."""
    assert not paid_templates_on(LiveSettings([live_section({})]))


def test_the_switch_works_without_a_restart() -> None:
    """E-D220: a saved change is read at the next send, and restoring turns it off again."""
    settings = LiveSettings([live_section({})])

    settings.put(PAID_TEMPLATES_KEY, StoredSetting(PAID_TEMPLATES_KEY, "on", "p-1", datetime.now(UTC)))
    assert paid_templates_on(settings)

    settings.put(PAID_TEMPLATES_KEY, None)
    assert not paid_templates_on(settings)


def test_without_the_admin_module_nothing_is_paid_for() -> None:
    """E-D220: an ERP that declares no such setting never pays."""
    assert not paid_templates_on(LiveSettings(()))


def test_an_unknown_host_value_is_refused() -> None:
    """R-A17: only off and on are accepted."""
    with pytest.raises(ValueError, match="whatsapp_paid_templates"):
        live_section({"whatsapp_paid_templates": "maybe"})
