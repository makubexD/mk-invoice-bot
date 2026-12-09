"""The receipts module's shell: what it needs and what it says (R-U2)."""

from pathlib import Path

import pytest

from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import ModuleOff
from invoicebot.kernel.texts import spec_rows
from invoicebot.modules.receipts import api
from invoicebot.modules.receipts.texts_es import RECEIPTS

_SPEC = Path(__file__).resolve().parents[2] / "specs/erp/receipts/spec.md"


def _erp(*enabled: str) -> ErpConfig:
    return ErpConfig(enabled=list(enabled))


def test_without_expenses_the_module_is_off() -> None:
    """R-U2: only this module is left off, never the whole ERP."""
    with pytest.raises(ModuleOff, match="expenses"):
        api.build(_erp("receipts"), Roles("owner", frozenset()), None)


def test_the_texts_are_the_spec_s() -> None:
    """R-U10: every ``RC-`` text is the one the spec shows."""
    assert dict(RECEIPTS.entries) == spec_rows(_SPEC, "RC-")
