"""E-D050: the loops that run a module's periodic tasks."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest

from invoicebot.kernel.daily import DailySettings, module_periodic_loops
from invoicebot.kernel.registry import Module, PeriodicTask, Registry, TaskContext

_EVERY = timedelta(minutes=5)


class _Registry:
    def __init__(self, *modules: Module) -> None:
        self.modules = modules


def _module(*periodic: PeriodicTask) -> Module:
    return cast(Module, type("_Module", (), {"name": "demo", "periodic": periodic})())


def _loops(*modules: Module) -> tuple[Any, ...]:
    settings = DailySettings("owner", lambda: datetime.now(UTC), timedelta(minutes=30))
    registry = cast(Registry, _Registry(*modules))
    return module_periodic_loops(registry, cast(Any, None), cast(Any, None), {}, settings)


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Replace the sleep; the third wait is cancelled, as the app's shutdown would."""
    seen: list[float] = []

    async def sleep(seconds: float) -> None:
        seen.append(seconds)
        if len(seen) > 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(asyncio, "sleep", sleep)
    return seen


async def test_a_loop_waits_runs_twice_and_ends_on_cancel(waits: list[float]) -> None:
    """E-D050: wait, run, repeat until cancelled."""
    runs: list[int] = []

    async def run(context: TaskContext) -> None:
        runs.append(len(waits))

    [loop] = _loops(_module(PeriodicTask("sync", _EVERY, run)))

    with pytest.raises(asyncio.CancelledError):
        await loop()

    assert runs == [1, 2]
    assert waits == [300.0, 300.0, 300.0]


async def test_an_error_does_not_stop_the_next_run(
    waits: list[float], caplog: pytest.LogCaptureFixture
) -> None:
    """E-D050: a failure is logged by type only and the loop carries on."""
    runs: list[int] = []

    async def run(context: TaskContext) -> None:
        runs.append(1)
        raise ValueError("private detail")

    [loop] = _loops(_module(PeriodicTask("sync", _EVERY, run)))

    with pytest.raises(asyncio.CancelledError):
        await loop()

    assert len(runs) == 2
    assert "ValueError" in caplog.text
    assert "private detail" not in caplog.text


async def test_a_cancel_during_a_run_ends_the_loop(waits: list[float]) -> None:
    """E-D050: cancellation is never swallowed."""

    async def run(context: TaskContext) -> None:
        raise asyncio.CancelledError

    [loop] = _loops(_module(PeriodicTask("sync", _EVERY, run)))

    with pytest.raises(asyncio.CancelledError):
        await loop()

    assert len(waits) == 1


def test_a_module_without_periodic_tasks_adds_no_loop() -> None:
    """E-D050: only declared tasks loop."""
    assert _loops(_module()) == ()
