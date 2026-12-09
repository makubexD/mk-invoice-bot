"""A filing error is logged by class: a file name or number inside its text never reaches the log."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from invoicebot.kernel.registry import TaskDegraded
from invoicebot.logging import error_where
from invoicebot.modules.sales import evidence

pytestmark = pytest.mark.asyncio(loop_scope="session")


class _Files:
    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        yield None


@pytest.mark.parametrize("error", [FileNotFoundError("/data/+51999888777.pdf")])
async def test_an_unfilable_receipt_logs_its_class_and_not_its_text(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, error: Exception
) -> None:
    async def waiting(conn: Any) -> list[tuple[int, int]]:
        return [(7, 1)]

    async def file_share(*args: Any) -> None:
        raise error

    monkeypatch.setattr(evidence.payments, "waiting_evidence", waiting)
    monkeypatch.setattr(evidence, "file_share", file_share)
    with (
        caplog.at_level(logging.WARNING, logger="invoicebot.modules.sales.evidence"),
        pytest.raises(TaskDegraded),
    ):
        await evidence.file_waiting(_Files(), Path("/nonexistent"))  # type: ignore[arg-type]

    assert f"receipt 7 cannot be filed: {type(error).__name__}" in caplog.text
    assert [r.levelno for r in caplog.records if "cannot be filed" in r.getMessage()] == [logging.ERROR]
    assert "+51999888777" not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)


def test_error_where_names_the_place_and_never_the_text() -> None:
    try:
        raise RuntimeError("+51999888777")
    except RuntimeError as err:
        where = error_where(err)
    assert where.startswith("test_sales_evidence_log.py:")
    assert "+51999888777" not in where
