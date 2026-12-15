"""Unit tests for the SIGHUP reload decision (R-9.6, D155)."""

from __future__ import annotations

import asyncio
from typing import cast

import pytest

from invoicebot.config.models import Config, StoreDirectory
from invoicebot.reload import reload_config
from invoicebot.runtime_config import REASON_CHECK_CRASHED, ConfigRejected, RuntimeConfig

CANDIDATE = RuntimeConfig(
    cfg=cast(Config, object()),
    directory=cast(StoreDirectory, object()),
    rules=(),
)


async def test_reload_config_rejected_candidate_alerts_and_keeps_running() -> None:
    """R-9.6: a rejected candidate reports its reason and never calls restart."""
    rejected: list[str] = []
    restarts: list[bool] = []

    def load() -> RuntimeConfig:
        raise ConfigRejected("yaml")

    async def on_rejected(reason: str) -> None:
        rejected.append(reason)

    def restart() -> None:
        restarts.append(True)

    accepted = await reload_config(load, on_rejected, restart)

    assert accepted is False
    assert rejected == ["yaml"]
    assert restarts == []


async def test_reload_config_accepted_candidate_restarts_once() -> None:
    """R-9.6: a candidate that loads restarts into it without an alert."""
    rejected: list[str] = []
    restarts: list[bool] = []

    def load() -> RuntimeConfig:
        return CANDIDATE

    async def on_rejected(reason: str) -> None:
        rejected.append(reason)

    def restart() -> None:
        restarts.append(True)

    accepted = await reload_config(load, on_rejected, restart)

    assert accepted is True
    assert restarts == [True]
    assert rejected == []


async def test_reload_config_crashed_check_alerts_and_keeps_running(caplog: pytest.LogCaptureFixture) -> None:
    """R-9.6, BR-O05: a check that raises something else still alerts the admins and never restarts."""
    rejected: list[str] = []
    restarts: list[bool] = []

    def load() -> RuntimeConfig:
        raise RuntimeError("secret-detail")

    async def on_rejected(reason: str) -> None:
        rejected.append(reason)

    accepted = await reload_config(load, on_rejected, lambda: restarts.append(True))

    assert accepted is False
    assert rejected == [REASON_CHECK_CRASHED]
    assert restarts == []
    assert "RuntimeError" in caplog.text
    assert "secret-detail" not in caplog.text


async def test_reload_config_cancelled_check_propagates() -> None:
    """R-9.6: a cancelled reload is not turned into a crash alert."""
    rejected: list[str] = []

    def load() -> RuntimeConfig:
        raise asyncio.CancelledError

    async def on_rejected(reason: str) -> None:
        rejected.append(reason)

    with pytest.raises(asyncio.CancelledError):
        await reload_config(load, on_rejected, lambda: None)

    assert rejected == []
