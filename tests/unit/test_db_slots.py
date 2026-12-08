"""The shared slots that keep parallel test runs inside Postgres's connection limit."""

import threading
from pathlib import Path

import pytest

from db_slots import server_key, slot_count, take_slots, wanted_workers


@pytest.mark.parametrize(("max_connections", "slots"), [(20, 3), (100, 16), (4, 1)])
def test_slot_count_leaves_each_worker_its_connections(max_connections: int, slots: int) -> None:
    """R-9.13: the dev server's 20 connections take three workers, never none."""
    assert slot_count(max_connections) == slots


@pytest.mark.parametrize(("numprocesses", "wanted"), [(None, 1), (0, 1), (8, 8), ("auto", 4), ("logical", 4)])
def test_wanted_workers_follows_the_n_option(numprocesses: int | str | None, wanted: int) -> None:
    """R-9.13: a run without ``-n`` still takes one slot."""
    assert wanted_workers(numprocesses, 4) == wanted


def test_server_key_names_one_server_one_way() -> None:
    """R-9.13: loopback spellings share slots, and a socket path stays a file name."""
    assert server_key("127.0.0.1", "5432") == server_key("localhost", "5432")
    assert "/" not in server_key("/var/run/postgresql", "5432")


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
