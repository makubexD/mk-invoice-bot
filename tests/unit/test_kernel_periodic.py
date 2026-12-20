"""E-D050: the loops that run a module's periodic tasks."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest

from invoicebot.kernel.daily import DailySettings, module_periodic_loops
from invoicebot.kernel.registry import Module, PeriodicTask, Registry, TaskContext, TaskDegraded
from invoicebot.ops.supervision import FailingTasks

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


async def test_failures_are_counted_in_a_row_and_a_recovery_is_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """E-D050: a task that fails twice and then works logs the count, then that it works again."""
    outcomes = iter([RuntimeError("secret detail"), RuntimeError("secret detail"), None])

    async def run(context: TaskContext) -> None:
        outcome = next(outcomes)
        if outcome is not None:
            raise outcome

    waited: list[float] = []

    async def sleep(seconds: float) -> None:
        waited.append(seconds)
        if len(waited) > 3:
            raise asyncio.CancelledError

    monkeypatch.setattr(asyncio, "sleep", sleep)
    [loop] = _loops(_module(PeriodicTask("sync", _EVERY, run)))

    with caplog.at_level("INFO", logger="invoicebot.kernel.daily"), pytest.raises(asyncio.CancelledError):
        await loop()

    messages = [record.getMessage() for record in caplog.records]
    assert messages == [
        "periodic task demo_sync failed: RuntimeError (1 in a row)",
        "periodic task demo_sync failed: RuntimeError (2 in a row)",
        "periodic task demo_sync works again after 2 failures",
    ]
    assert "secret detail" not in caplog.text


async def test_a_failed_run_logs_where_it_failed_not_its_text(
    waits: list[float], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """R-9.12: the failure line carries the place (file:line) of the error, never its text."""

    async def run(context: TaskContext) -> None:
        raise RuntimeError("secret detail +51999888777")

    async def sleep(seconds: float) -> None:
        if waits:
            raise asyncio.CancelledError
        waits.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", sleep)
    [loop] = _loops(_module(PeriodicTask("sync", _EVERY, run)))

    with caplog.at_level("ERROR", logger="invoicebot.kernel.daily"), pytest.raises(asyncio.CancelledError):
        await loop()

    [record] = caplog.records
    assert record.where.startswith("test_kernel_periodic.py:")  # type: ignore[attr-defined]  # extra field
    assert "+51999888777" not in caplog.text


async def test_a_run_over_its_limit_is_stopped_and_logged(
    waits: list[float], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """E-D050: a hung run is cancelled and counted as a failure, and the loop goes on."""
    monkeypatch.setattr("invoicebot.kernel.daily.PERIODIC_RUN_TIMEOUT_S", 0.01)

    async def run(context: TaskContext) -> None:
        await asyncio.Event().wait()

    [loop] = _loops(_module(PeriodicTask("sync", _EVERY, run)))

    with caplog.at_level("ERROR", logger="invoicebot.kernel.daily"), pytest.raises(asyncio.CancelledError):
        await loop()

    assert "periodic task demo_sync timed out (1 in a row)" in caplog.text


async def test_a_timeout_raised_by_the_task_is_logged_as_a_failure(
    waits: list[float], caplog: pytest.LogCaptureFixture
) -> None:
    """E-D050: a TimeoutError of the task's own is not reported as a run over the limit."""

    async def run(context: TaskContext) -> None:
        raise TimeoutError

    [loop] = _loops(_module(PeriodicTask("sync", _EVERY, run)))

    with caplog.at_level("ERROR", logger="invoicebot.kernel.daily"), pytest.raises(asyncio.CancelledError):
        await loop()

    assert "periodic task demo_sync failed: TimeoutError (1 in a row)" in caplog.text


async def _fail_with_hook(
    monkeypatch: pytest.MonkeyPatch, hook: Any, outcomes: list[Exception | None]
) -> None:
    pending = iter(outcomes)

    async def run(context: TaskContext) -> None:
        outcome = next(pending)
        if outcome is not None:
            raise outcome

    waited: list[float] = []

    async def sleep(seconds: float) -> None:
        waited.append(seconds)
        if len(waited) > len(outcomes):
            raise asyncio.CancelledError

    monkeypatch.setattr(asyncio, "sleep", sleep)
    settings = DailySettings("owner", lambda: datetime.now(UTC), timedelta(minutes=30))
    registry = cast(Registry, _Registry(_module(PeriodicTask("sync", _EVERY, run))))
    [loop] = module_periodic_loops(registry, cast(Any, None), cast(Any, None), {}, settings, hook)
    with pytest.raises(asyncio.CancelledError):
        await loop()


async def test_failures_from_the_third_in_a_row_tell_the_hook_each_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BR-O08: the third failure in a row and each one after it tell the hook; the rate limit dedupes."""
    heard: list[tuple[str, int]] = []

    async def hook(name: str, failures: int) -> None:
        heard.append((name, failures))

    await _fail_with_hook(monkeypatch, hook, [RuntimeError()] * 4)

    assert heard == [("demo_sync", 3), ("demo_sync", 4)]


async def test_a_success_between_failures_resets_the_count(monkeypatch: pytest.MonkeyPatch) -> None:
    """BR-O08: failures that are not in a row do not alert."""
    heard: list[tuple[str, int]] = []

    async def hook(name: str, failures: int) -> None:
        heard.append((name, failures))

    outcomes: list[Exception | None] = [RuntimeError(), RuntimeError(), None, RuntimeError(), RuntimeError()]
    await _fail_with_hook(monkeypatch, hook, outcomes)

    assert heard == []


async def test_a_failing_hook_does_not_end_the_loop(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """BR-O08: an alert that cannot be queued is logged by type and the loop carries on."""

    async def hook(name: str, failures: int) -> None:
        raise ValueError("private detail")

    with caplog.at_level("ERROR", logger="invoicebot.kernel.daily"):
        await _fail_with_hook(monkeypatch, hook, [RuntimeError()] * 4)

    assert "periodic task demo_sync alert failed: ValueError" in caplog.text
    assert "private detail" not in caplog.text


async def test_a_later_streak_alerts_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """BR-O08: a success ends the streak, and the next three failures in a row tell the hook again."""
    heard: list[int] = []

    async def hook(name: str, failures: int) -> None:
        heard.append(failures)

    outcomes: list[Exception | None] = [RuntimeError()] * 3 + [None] + [RuntimeError()] * 3
    await _fail_with_hook(monkeypatch, hook, outcomes)

    assert heard == [3, 0, 3]


async def test_a_good_run_after_a_streak_tells_the_hook_the_task_works_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-9.14: the first good run after three or more failures in a row tells the hook with 0."""
    heard: list[tuple[str, int]] = []

    async def hook(name: str, failures: int) -> None:
        heard.append((name, failures))

    await _fail_with_hook(monkeypatch, hook, [RuntimeError()] * 4 + [None])

    assert heard == [("demo_sync", 3), ("demo_sync", 4), ("demo_sync", 0)]


async def test_a_task_is_listed_from_its_third_failure_and_gone_after_one_good_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-9.14: a task is listed only after its third failure in a row and dropped on its first good run."""
    failing = FailingTasks()
    alerts: list[tuple[str, int]] = []
    listed_during_runs: list[list[str]] = []

    async def alert(name: str, failures: int) -> None:
        alerts.append((name, failures))

    pending = iter([RuntimeError(), RuntimeError(), RuntimeError(), None])

    async def run(context: TaskContext) -> None:
        listed_during_runs.append(failing.names())
        outcome = next(pending)
        if outcome is not None:
            raise outcome

    waited: list[float] = []

    async def sleep(seconds: float) -> None:
        waited.append(seconds)
        if len(waited) > 4:
            raise asyncio.CancelledError

    monkeypatch.setattr(asyncio, "sleep", sleep)
    settings = DailySettings("owner", lambda: datetime.now(UTC), timedelta(minutes=30))
    registry = cast(Registry, _Registry(_module(PeriodicTask("sync", _EVERY, run))))
    [loop] = module_periodic_loops(
        registry, cast(Any, None), cast(Any, None), {}, settings, failing.watch(alert)
    )
    with pytest.raises(asyncio.CancelledError):
        await loop()

    assert listed_during_runs == [[], [], [], ["demo_sync"]]
    assert failing.names() == []
    assert alerts == [("demo_sync", 3)]


async def test_a_cancel_inside_the_hook_ends_the_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    """BR-O08: cancellation during the alert is never swallowed."""
    calls: list[int] = []

    async def hook(name: str, failures: int) -> None:
        calls.append(failures)
        raise asyncio.CancelledError

    await _fail_with_hook(monkeypatch, hook, [RuntimeError()] * 5)

    assert calls == [3]


async def test_three_degraded_runs_in_a_row_tell_the_hook(monkeypatch: pytest.MonkeyPatch) -> None:
    """BR-O08: a task that ends with TaskDegraded counts as failed, though it caught each cause itself."""
    heard: list[tuple[str, int]] = []

    async def hook(name: str, failures: int) -> None:
        heard.append((name, failures))

    await _fail_with_hook(monkeypatch, hook, [TaskDegraded("Drive is unavailable")] * 3)

    assert heard == [("demo_sync", 3)]
