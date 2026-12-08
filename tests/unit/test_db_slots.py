"""The shared slots that keep parallel test runs inside Postgres's connection limit."""

import threading
from pathlib import Path

import pytest

from db_slots import slot_count, take_slots


@pytest.mark.parametrize(("max_connections", "slots"), [(20, 3), (100, 16), (4, 1)])
def test_slot_count_leaves_each_worker_its_connections(max_connections: int, slots: int) -> None:
    """R-9.13: the dev server's 20 connections take three workers, never none."""
    assert slot_count(max_connections) == slots


def test_take_slots_gives_no_more_than_wanted_or_free(tmp_path: Path) -> None:
    """R-9.13: runs share the slots, and each server has its own."""
    first = take_slots(tmp_path, "db-5432", 2, 20)
    second = take_slots(tmp_path, "db-5432", 8, 20)
    other = take_slots(tmp_path, "db-5433", 8, 20)

    assert [len(first), len(second), len(other)] == [2, 1, 3]
    for slot in first + second + other:
        slot.close()


def test_take_slots_all_taken_waits_until_one_is_free(tmp_path: Path) -> None:
    """R-9.13: a run over the limit waits and then starts."""
    held = take_slots(tmp_path, "db-5432", 1, 6)
    got = threading.Event()

    def take() -> None:
        for slot in take_slots(tmp_path, "db-5432", 1, 6):
            slot.close()
        got.set()

    thread = threading.Thread(target=take, daemon=True)
    thread.start()
    assert not got.wait(1)

    held[0].close()
    assert got.wait(5)
    thread.join(5)
