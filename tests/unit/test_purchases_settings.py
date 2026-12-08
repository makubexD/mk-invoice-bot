"""R-Q2, R-Q51, spec §3: what the purchases module reads from the host file and /admin."""

from unittest.mock import AsyncMock

import pytest

from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import ModuleOff
from invoicebot.modules.purchases import module
from invoicebot.modules.purchases.settings import PurchasesSettings, missing_keys, purchases_section


def _erp(**changes: object) -> ErpConfig:
    values = {"modules": {}, "operations_folder_id": "example-operations-folder-id", "mail": object()}
    return ErpConfig.model_construct(**{**values, **changes})


def test_defaults_are_the_specs() -> None:
    """§3: 24 hours, no account of its own, the series prefix of quotations."""
    settings = PurchasesSettings.model_validate(purchases_section(_erp()))

    assert (settings.unanswered_hours, settings.default_account, settings.number_prefix) == (24, None, "COT")


def test_the_prefix_is_the_one_sales_sets() -> None:
    """R-Q51: a request with no sale shares the series, prefix included."""
    erp = _erp(modules={"sales": {"number_prefix": "PED"}})

    assert purchases_section(erp)["number_prefix"] == "PED"


@pytest.mark.parametrize("key", ["accounts", "number_prefix"])
def test_a_key_of_another_section_is_refused(key: str) -> None:
    """§3: each value has one home."""
    with pytest.raises(ValueError, match=key):
        purchases_section(_erp(modules={"purchases": {key: "x"}}))


@pytest.mark.parametrize("key", ["operations_folder_id", "mail"])
def test_a_missing_key_turns_only_purchases_off(key: str) -> None:
    """R-Q2: the log names the missing key."""
    erp = _erp(**{key: None})

    assert missing_keys(erp) == [key]
    with pytest.raises(ModuleOff, match=key):
        module.build(erp, Roles.__new__(Roles), None, sale_cancelled=AsyncMock())
