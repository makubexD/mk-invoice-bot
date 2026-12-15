"""BR-O06 (observability): a Perunio record that fails is logged with its class and place, never its text."""

import logging
from datetime import UTC, datetime
from typing import Any, cast

import pytest

from invoicebot.sunat.credits import RecordingPort


class _BrokenPool:
    def connection(self, **_: Any) -> Any:
        raise RuntimeError("secret detail 20123456789")


async def test_failed_record_logs_class_and_place_not_text(caplog: pytest.LogCaptureFixture) -> None:
    """BR-O06: a lost credits reading names the error class and file:line, without the error text."""
    port = RecordingPort(cast(Any, None), cast(Any, _BrokenPool()))
    with caplog.at_level(logging.WARNING, logger="invoicebot.sunat.credits"):
        await port._record_success(5, datetime.now(UTC))
    text = caplog.text
    assert "RuntimeError at " in text
    assert "test_sunat_credits_log.py" in text
    assert "20123456789" not in text
