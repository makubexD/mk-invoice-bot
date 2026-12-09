"""R-K41, BR-O08: a periodic task that leaves work undone for a lasting reason ends with ``TaskDegraded``.

``repeat`` counts only a failure that escapes the task, so these tasks raise it after the rest of their work.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from invoicebot.kernel.registry import TaskDegraded
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.receipts import screens as receipt_screens
from invoicebot.modules.sales import evidence


class _Conn:
    pass


class _Files:
    """Stands for ``drive.Files``: only ``transaction`` is used by the code under test."""

    @asynccontextmanager
    async def transaction(self) -> Any:
        yield _Conn()


class _Ctx:
    @asynccontextmanager
    async def transaction(self) -> Any:
        yield _Conn()


def _evidence_rig(monkeypatch: pytest.MonkeyPatch, outcomes: dict[int, Exception | None]) -> list[int]:
    """Make ``file_share`` answer per receipt id (None = filed) and return the ids it was asked for."""
    asked: list[int] = []

    async def waiting(conn: object) -> list[tuple[int, int]]:
        return [(receipt, 1) for receipt in outcomes]

    async def file_share(files: object, data_dir: Path, receipt_id: int, quote_id: int) -> str:
        asked.append(receipt_id)
        if (error := outcomes[receipt_id]) is not None:
            raise error
        return "name"

    monkeypatch.setattr(evidence.payments, "waiting_evidence", waiting)
    monkeypatch.setattr(evidence, "file_share", file_share)
    return asked


async def test_sales_evidence_with_drive_down_stops_and_says_so(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """BR-O08: Drive unavailable leaves the rest for the next run and the run counts as failed."""
    asked = _evidence_rig(monkeypatch, {1: StorageUnavailable(), 2: None})

    with pytest.raises(TaskDegraded):
        await evidence.file_waiting(_Files(), tmp_path)  # type: ignore[arg-type]  # a stand-in for Files

    assert asked == [1]


async def test_sales_evidence_with_a_missing_staged_file_files_the_rest_then_says_so(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """BR-O08: a receipt whose staged file is gone does not hold the others; the run counts as failed."""
    asked = _evidence_rig(monkeypatch, {1: FileNotFoundError(), 2: None})

    with pytest.raises(TaskDegraded):
        await evidence.file_waiting(_Files(), tmp_path)  # type: ignore[arg-type]  # a stand-in for Files

    assert asked == [1, 2]


async def test_sales_evidence_that_all_files_is_quiet(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """BR-O08: a run that files everything raises nothing."""
    asked = _evidence_rig(monkeypatch, {1: None, 2: None})

    await evidence.file_waiting(_Files(), tmp_path)  # type: ignore[arg-type]  # a stand-in for Files

    assert asked == [1, 2]


async def test_a_failing_receipt_claim_does_not_hold_the_others_and_says_so() -> None:
    """BR-O08: each claim has its own transaction; after all were tried the run counts as failed."""
    done: list[int] = []

    class _Claim:
        def __init__(self, claim_id: int) -> None:
            self.id = claim_id

    async def due(conn: object) -> list[Any]:
        return [_Claim(1), _Claim(2), _Claim(3)]

    async def act(conn: object, claim: Any) -> None:
        if claim.id == 2:
            raise RuntimeError("boom")
        done.append(claim.id)

    with pytest.raises(TaskDegraded):
        await receipt_screens.for_each_claim(_Ctx(), due, act)  # type: ignore[arg-type]  # a stand-in

    assert done == [1, 3]


async def test_claims_that_all_work_raise_nothing() -> None:
    """BR-O08: no failure, no TaskDegraded."""

    async def due(conn: object) -> list[Any]:
        return []

    async def act(conn: object, claim: Any) -> None:
        raise AssertionError("no claim is due")

    await receipt_screens.for_each_claim(_Ctx(), due, act)  # type: ignore[arg-type]  # a stand-in
