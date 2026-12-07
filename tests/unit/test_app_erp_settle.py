"""The shutdown waits: the modules' after-commit jobs and the SUNAT records (D5, E-D121, E-D124)."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Coroutine
from pathlib import Path
from typing import Any, cast

import pytest

from invoicebot import app as app_module
from invoicebot.modules.bank import intake
from invoicebot.sunat.credits import RecordingPort

_COMPOSE = Path(__file__).parents[2] / "deploy" / "compose.live.yml"


class _Door:
    """A front door with one job already running, as ``settle`` sees it."""

    def __init__(self, job: asyncio.Task[None]) -> None:
        self._job = job

    async def settle(self) -> None:
        await asyncio.gather(self._job)


def _wiring(door: _Door) -> Any:
    return cast(Any, type("Wiring", (), {"front_door": door}))


async def test_shutdown_waits_for_a_running_job() -> None:
    """D5: a deploy does not lose the work a committed message started."""
    done: list[str] = []

    async def job() -> None:
        await asyncio.sleep(0.01)
        done.append("job")

    async with app_module._erp_settled(_wiring(_Door(asyncio.create_task(job())))):
        pass

    assert done == ["job"]


async def test_shutdown_gives_up_on_a_stuck_job(caplog: pytest.LogCaptureFixture) -> None:
    """E-D121: a call that never returns is cancelled and logged once, claiming no loss."""
    task = asyncio.create_task(asyncio.Event().wait())
    stuck = cast("asyncio.Task[None]", task)

    with caplog.at_level(logging.ERROR):
        async with app_module._erp_settled(_wiring(_Door(stuck)), timeout_s=0.01):
            pass

    assert task.cancelled()
    [message] = [r.message for r in caplog.records]
    assert message == "ERP after-commit jobs still running when the shutdown wait ended"


def _port_writing(record: Coroutine[Any, Any, Any]) -> tuple[RecordingPort, asyncio.Task[Any]]:
    """The real port with one record still being written; neither its inner port nor its pool is used."""
    port = RecordingPort(cast(Any, None), cast(Any, None))
    port._spawn(record)
    [task] = port._pending
    return port, task


async def test_shutdown_waits_for_a_sunat_record(caplog: pytest.LogCaptureFixture) -> None:
    """R-S7, E-D124: a record that ends is written before the pool closes."""
    port, record = _port_writing(asyncio.sleep(0.01))

    with caplog.at_level(logging.ERROR):
        async with app_module._settled(port):
            pass

    assert record.done()
    assert not record.cancelled()
    assert caplog.records == []


async def test_shutdown_gives_up_on_a_stuck_sunat_record(caplog: pytest.LogCaptureFixture) -> None:
    """E-D124: a record that never ends is cancelled and logged once."""
    port, record = _port_writing(asyncio.Event().wait())

    with caplog.at_level(logging.ERROR):
        async with app_module._settled(port, timeout_s=0.01):
            pass

    assert record.cancelled()
    assert [r.message for r in caplog.records] == ["SUNAT records abandoned at shutdown"]


def test_the_live_container_outlasts_the_wait() -> None:
    """E-D121, E-D123: podman must not kill the app while it still waits."""
    found = re.search(r"^\s*stop_grace_period: (\d+)s$", _COMPOSE.read_text(encoding="utf-8"), re.M)

    assert found is not None
    # The reset's drain runs first, then the ERP's wait, then SUNAT's records; none shares another's time.
    # A statement being uploaded when the ERP's wait ends gets its own extra time.
    waits = (app_module.RESET_DRAIN_S, app_module.ERP_SETTLE_S, intake._FINISH_S, app_module.SUNAT_SETTLE_S)
    assert int(found[1]) > sum(waits)
