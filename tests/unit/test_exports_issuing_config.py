"""R-E40, E-D602, E-D610: the issuing switch is the host file's alone."""

from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.live_settings import LiveSettings
from invoicebot.kernel.setting_store import StoredSetting
from invoicebot.modules.exports.module import _live
from invoicebot.modules.exports.settings import ExportsSettings, exports_section


def _section(issuing: object = None) -> LiveSettings:
    modules = {"exports": {} if issuing is None else {"issuing": issuing}}
    erp = ErpConfig.model_validate({"modules": modules})
    return LiveSettings([_live(erp, MagicMock(), MagicMock(), frozenset(), None)])


def test_no_issuing_key_gives_no_kinds_and_the_test_environment() -> None:
    """R-E40: off and `test` by default."""
    issuing = ExportsSettings().issuing

    assert issuing.kinds == frozenset()
    assert issuing.environment == "test"


def test_kinds_and_environment_are_read_from_the_host_section() -> None:
    """R-E40: the host file lists kinds and the environment."""
    erp = ErpConfig.model_validate(
        {
            "modules": {
                "exports": {"issuing": {"kinds": ["guide", "credit_note"], "environment": "production"}}
            }
        }
    )

    issuing = ExportsSettings.model_validate(exports_section(erp)).issuing

    assert issuing.kinds == {"guide", "credit_note"}
    assert issuing.environment == "production"


@pytest.mark.parametrize(
    "issuing",
    [{"kinds": ["boleta"]}, {"environment": "staging"}, {"series": "F001"}],
    ids=["unknown kind", "unknown environment", "unknown key"],
)
def test_a_bad_issuing_section_is_refused(issuing: dict[str, object]) -> None:
    """R-E40: an unknown kind, environment or key is refused."""
    with pytest.raises(ValueError, match="issuing"):
        ExportsSettings.model_validate({"issuing": issuing})


def test_issuing_is_not_an_admin_setting() -> None:
    """E-D602: no /admin item changes the switch."""
    keys = [item.key for item in _section().items()]

    assert not [key for key in keys if key.startswith("exports.issuing.") or key == "exports.issuing"]
    assert "exports.issuing_series_invoice" in keys


def test_a_stored_row_cannot_change_the_switch() -> None:
    """E-D602: a row for the switch is not in use and changes nothing."""
    live = _section({"kinds": ["guide"]})
    row = StoredSetting("exports.issuing.environment", "production", "someone", datetime.now(UTC))

    skipped = live.load([row])

    section = live.section("exports.load_hour")
    assert section is not None
    assert skipped == ["exports.issuing.environment"]
    assert section.current.issuing.environment == "test"
    assert section.current.issuing.kinds == {"guide"}


@pytest.mark.parametrize("field", ["load_hour", "guide_from", "documents_at", "bl_from"])
def test_a_start_time_is_taken_up_to_23_50(field: str) -> None:
    """R-A25: a later time could be missed by the look every few minutes, and AD-082 says so."""
    late_end = {"guide_until": "23:59", "bl_until": "23:59"}  # a window must end after it starts
    assert getattr(ExportsSettings.model_validate({field: "23:50", **late_end}), field) == "23:50"
    with pytest.raises(ValidationError):
        ExportsSettings.model_validate({field: "23:51"})
