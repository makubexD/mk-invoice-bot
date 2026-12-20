"""Unit tests for what ``/health`` says of a restarting background task (BR-O06, BR-O07, R-9.14)."""

import asyncio
from datetime import timedelta
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

import invoicebot.app as app_module
from invoicebot.app import _looping, create_app
from invoicebot.kernel.daily import repeat
from invoicebot.ops.supervision import LOOP_AFTER, WINDOW_S, FailingTasks, Supervision
from invoicebot.pipeline.park import PARK_SWEEP_S


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_a_task_that_ended_three_times_in_an_hour_is_looping() -> None:
    """R-9.14: the third end within the window marks a critical task as restarting in a loop."""
    clock = _Clock()
    seen = Supervision(clock)

    for _ in range(LOOP_AFTER - 1):
        seen.ended("selfcheck")
    assert seen.looping() == []
    seen.ended("selfcheck")

    assert seen.looping() == ["selfcheck"]


def test_ends_older_than_the_window_are_forgotten() -> None:
    """R-9.14: a task that failed three times long ago and has run well since is not looping."""
    clock = _Clock()
    seen = Supervision(clock)
    for _ in range(LOOP_AFTER):
        seen.ended("daily")

    clock.now = WINDOW_S + 1

    assert seen.looping() == []


def test_only_critical_tasks_are_reported() -> None:
    """R-9.14: a looping module task does not fail /health; the critical ones do."""
    seen = Supervision(_Clock())
    for _ in range(LOOP_AFTER):
        seen.ended("park")
        seen.ended("outbox")

    assert seen.looping() == ["outbox"]


@pytest.mark.parametrize("name", ["reevaluate", "menus", "worker"])
def test_a_restarting_gap_check_menu_loop_or_worker_is_reported(name: str) -> None:
    """R-9.14: the gap check, Menú loop and worker restart every 5 s unseen; /health names them."""
    seen = Supervision(_Clock())
    for _ in range(LOOP_AFTER):
        seen.ended(name)

    assert seen.looping() == [name]


async def test_supervise_restarts_a_failing_or_returning_task_and_notes_each_end(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """BR-O06, R-9.16: ``_supervise`` runs the factory again after a raise and after a return, noting both."""
    monkeypatch.setattr(app_module, "RESTART_DELAY_S", 0.0)
    calls: list[int] = []
    enough = asyncio.Event()

    async def factory() -> None:
        calls.append(len(calls))
        if len(calls) > LOOP_AFTER:
            enough.set()
        if len(calls) % 2:
            raise RuntimeError("boom")

    seen = Supervision()
    task = asyncio.create_task(app_module._supervise("selfcheck", factory, seen))
    await asyncio.wait_for(enough.wait(), timeout=5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert len(calls) >= LOOP_AFTER + 1
    assert seen.looping() == ["selfcheck"]
    died = [r for r in caplog.records if "died" in r.getMessage()]
    assert (died[0].error_type, died[0].exc_info) == ("RuntimeError", None)
    assert "test_supervision.py:" in died[0].where
    assert "boom" not in caplog.text


def test_health_is_503_without_naming_the_looping_task() -> None:
    """R-9.14: a healthy database does not hide a critical task that keeps restarting; the public body keeps
    its name to itself (the owner reads it with /salud)."""

    async def ping() -> bool:
        return True

    app = create_app(ping)
    app.state.supervision = seen = Supervision()
    client = TestClient(app)
    assert client.get("/health").status_code == 200

    for _ in range(LOOP_AFTER):
        seen.ended("daily")
    response = client.get("/health")

    assert response.status_code == 503
    assert response.json() == {"status": "degraded", "db": "ok"}
    assert "daily" not in response.text


@pytest.mark.parametrize(
    ("loop", "name"),
    [
        (partial(lambda *a: None, "expenses", type("T", (), {"key": "sync"})()), "erp-expenses_sync"),
        (partial(lambda *a: None, "mail_watch", 1), "erp-mail_watch"),
        (lambda: None, "erp-periodic-3"),
    ],
)
def test_a_module_loop_is_supervised_under_its_task_name(loop: Any, name: str) -> None:
    """BR-O08: the supervisor logs a module's loop by module and task key, not by its position."""
    assert app_module._periodic_name(loop, 3) == name


def test_the_park_sweep_runs_under_the_periodic_runner_with_its_alert() -> None:
    """BR-O08, D238: a sweep that keeps failing tells the admins, as a module's task does."""
    cfg = SimpleNamespace(
        profiles={},
        ops=SimpleNamespace(self_alerts=SimpleNamespace(realert_hours=1)),
        limits=SimpleNamespace(question_timeout_h=24),
        owner=SimpleNamespace(timezone="America/Lima"),
    )
    steps = SimpleNamespace(pool=object(), directory=None, settings=SimpleNamespace(data_dir=Path("/data")))
    started: Any = SimpleNamespace(cfg=cfg, steps=steps)
    worker: Any = SimpleNamespace(run=None)

    factory: Any = app_module._background_tasks(started, worker, worker, [], None)["park"]

    assert factory.func is repeat
    assert factory.args[:2] == ("park", timedelta(seconds=PARK_SWEEP_S))
    assert factory.args[3] is not None


def test_salud_reads_the_supervision_the_app_state_holds() -> None:
    """R-9.14: the callable the intake gets is empty before the tasks start, then names a looping task."""
    app = create_app(_no_ping)
    looping = partial(_looping, app)
    assert looping() == []

    app.state.supervision = seen = Supervision()
    for _ in range(LOOP_AFTER):
        seen.ended("outbox")

    assert looping() == ["outbox"]


async def test_a_failing_task_is_listed_sorted_and_the_alert_gets_its_failures() -> None:
    """R-9.14: the watched hook lists a failing task and passes the failures to the alert."""
    failing = FailingTasks()
    alerts: list[tuple[str, int]] = []

    async def alert(name: str, failures: int) -> None:
        alerts.append((name, failures))

    watch = failing.watch(alert)
    await watch("demo_sync", 3)
    await watch("other_task", 5)

    assert failing.names() == ["demo_sync", "other_task"]
    assert alerts == [("demo_sync", 3), ("other_task", 5)]


async def test_a_zero_failure_removes_the_task_without_alerting() -> None:
    """R-9.14: a good run removes the task from the list and does not call the alert."""
    failing = FailingTasks()
    alerts: list[tuple[str, int]] = []

    async def alert(name: str, failures: int) -> None:
        alerts.append((name, failures))

    watch = failing.watch(alert)
    await watch("demo_sync", 3)
    await watch("demo_sync", 0)

    assert failing.names() == []
    assert alerts == [("demo_sync", 3)]


async def test_a_task_stays_listed_when_the_alert_raises() -> None:
    """R-9.14: the name is added before the alert runs, so a failed alert leaves it listed."""

    async def alert(name: str, failures: int) -> None:
        raise ValueError("outbox unavailable")

    failing = FailingTasks()
    watch = failing.watch(alert)

    with pytest.raises(ValueError, match="outbox unavailable"):
        await watch("demo_sync", 3)

    assert failing.names() == ["demo_sync"]


async def _no_ping() -> bool:
    return True
