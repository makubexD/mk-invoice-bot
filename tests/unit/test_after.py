"""The after-commit runner's ``settle`` (D5)."""

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from invoicebot.kernel.after import AfterCommit


@pytest.mark.timeout(5)  # a spin never yields, so only the signal timeout can end it
async def test_settle_returns_when_a_job_just_ended() -> None:
    """D5: a finished job whose clean-up has not run yet must not make ``settle`` spin."""
    unused: Any = None
    settings: Any = SimpleNamespace(owner=None, clock=None, focus_timeout=None, admins=None)
    module: Any = SimpleNamespace(name="x")
    ran = asyncio.get_running_loop().create_future()

    async def job(_context: object) -> None:
        ran.set_result(None)

    after = AfterCommit(unused, unused, unused, settings)
    after.start(module, [job])
    await ran  # wakes this test before the task's own done callback

    await after.settle()
