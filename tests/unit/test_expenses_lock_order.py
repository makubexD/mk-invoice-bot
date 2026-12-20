"""E-D085: the expenses lock is taken first, the book's own lock second, never the other way round."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, Literal

import pytest

from invoicebot.modules.expenses import after, drive
from invoicebot.modules.expenses.book import BOOK_LOCK


class _Recording(asyncio.Lock):
    """An expenses lock that notes whether the book's lock was already held when it was taken."""

    def __init__(self) -> None:
        super().__init__()
        self.book_held_on_take: list[bool] = []

    async def acquire(self) -> Literal[True]:
        self.book_held_on_take.append(BOOK_LOCK.locked())
        return await super().acquire()


async def test_job_takes_the_expenses_lock_before_the_book_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    env = SimpleNamespace(lock=_Recording())
    seen: list[tuple[bool, bool]] = []

    async def sync_files(*_args: Any) -> None:
        seen.append((env.lock.locked(), BOOK_LOCK.locked()))

    async def sync_book(*_args: Any) -> None:
        # what the real book steps do: take the book's lock while the expenses lock is held
        assert env.lock.locked(), "the book lock was taken without the expenses lock (E-D085)"
        assert not BOOK_LOCK.locked(), "the book lock was already held when the job took it (E-D085)"
        async with BOOK_LOCK:
            seen.append((env.lock.locked(), BOOK_LOCK.locked()))

    async def report(*_args: Any) -> None:
        return None

    monkeypatch.setattr(drive, "sync_files", sync_files)
    monkeypatch.setattr(after, "_sync_book", sync_book)
    monkeypatch.setattr(after, "report_gone", report)
    monkeypatch.setattr(after, "report_held", report)

    await after.after_message(env, 1, person="p", rewrite=False)(SimpleNamespace(transaction=None))

    assert env.lock.book_held_on_take == [False], "the expenses lock was taken while the book lock was held"
    assert seen == [(True, False), (True, True)]
    assert not env.lock.locked()
    assert not BOOK_LOCK.locked()


async def test_book_lock_held_first_is_detected() -> None:
    """The recorder fails the right way round: taking the expenses lock under the book lock is seen."""
    lock = _Recording()
    async with BOOK_LOCK, lock:
        pass
    assert lock.book_held_on_take == [True]
