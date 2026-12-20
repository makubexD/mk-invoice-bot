"""Admin "Ajustes": every button id built from a setting key fits the channel."""

import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml

from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.live_settings import LiveSettings
from invoicebot.modules import AVAILABLE
from invoicebot.modules.admin.settings_screens import PREFIX
from invoicebot.modules.admin.settings_step import marked
from invoicebot.modules.exports.settings import ExportsSettings

_EXAMPLE = Path(__file__).resolve().parents[2] / "config" / "erp.example.yaml"
#: Telegram's limit on a button's callback data, in bytes.
_MAX_BYTES = 64
#: The verbs whose button carries a setting key and a mark.
_VERBS = ("save", "keep", "drop")


def _setting_keys() -> list[str]:
    """The key of every setting any shipped module declares."""
    # The example's module sections are commented out; uncomment them to build every module.
    head, sections = _EXAMPLE.read_text(encoding="utf-8").split("modules: {}\n")
    sections = re.sub(r"(?m)^  # ", "  ", sections)
    raw = yaml.safe_load(head + "modules:\n" + re.sub(r'"<[^<>"\n]*>"', '"1ExampleId0000000"', sections))
    raw.setdefault("modules", {})["tax"] = {"folder_id": "1ExampleId0000000"}
    shared = {"operations_folder_id": "1ExampleId0000000", "mail": {"account": "ejemplo"}}  # sales needs both
    erp = ErpConfig.model_validate({**raw, **shared, "enabled": list(AVAILABLE)})
    modules = [build(erp, Roles("owner", frozenset()), MagicMock()) for build in AVAILABLE.values()]
    return [item.key for item in LiveSettings(m.settings for m in modules if m.settings).items()]


def _too_long(keys: list[str]) -> list[str]:
    ids = (marked(f"{PREFIX}{verb}_{key}", {}) for key in keys for verb in _VERBS)
    return [button_id for button_id in ids if len(button_id.encode()) > _MAX_BYTES]


def test_every_marked_setting_button_fits_in_64_bytes() -> None:
    """R-A18: a key too long for Telegram fails here, not on the person's screen."""
    keys = _setting_keys()

    assert keys
    assert _too_long(keys) == []
    assert _too_long(["x" * 60]) != []


@pytest.mark.parametrize(
    "typed",
    ["Ana@Ejemplo.pe; carga@ejemplo.pe,ana@ejemplo.pe", ["ana@ejemplo.pe", "carga@ejemplo.pe"]],
    ids=["typed in /admin", "a list in the host file"],
)
def test_the_forwarder_addresses_are_kept_clean(typed: object) -> None:
    """R-E31: each address once, lower-cased."""
    settings = ExportsSettings.model_validate({"forwarder_emails": typed})

    assert settings.forwarders == {"ana@ejemplo.pe", "carga@ejemplo.pe"}


@pytest.mark.parametrize("typed", ["ana", "ana@ejemplo.pe, carga", "Ana <ana@ejemplo.pe>", 5, [5]])
def test_something_that_is_not_an_address_is_refused(typed: object) -> None:
    """R-E31: /admin saves nothing the watch could not compare with a sender."""
    with pytest.raises(ValueError, match="forwarder_emails"):
        ExportsSettings.model_validate({"forwarder_emails": typed})


def test_no_forwarder_is_the_default() -> None:
    """R-E31: with none configured, no sender is the forwarder's."""
    assert ExportsSettings().forwarders == frozenset()
