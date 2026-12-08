"""Share one test Postgres between every test run on this machine.

Each integration worker keeps a session pool, so connections grow with the number of
workers, and parallel runs (``-n 8``, several checkouts) went over ``max_connections``.
Before it starts, a run takes one slot per worker and starts only that many; when every
slot is taken it waits. The slots are file locks, so they free themselves when the run
ends or dies.
"""

import fcntl
import sys
import time
from pathlib import Path
from typing import IO

# The pool's five (store/db.py) and one more for a reset or a test's own connection.
CONNECTIONS_PER_WORKER = 6
POLL_S = 0.5
DEFAULT_TEST_DATABASE_URL = "postgresql://invoicebot:invoicebot@localhost:5432/invoicebot_test"


def slot_count(max_connections: int) -> int:
    """Return how many workers a server with ``max_connections`` takes at once."""
    return max(1, max_connections // CONNECTIONS_PER_WORKER)


def _try_lock(path: Path) -> IO[str] | None:
    """Return the open, locked file, or None when another process holds it."""
    handle = path.open("a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


def take_slots(directory: Path, server: str, wanted: int, max_connections: int) -> list[IO[str]]:
    """Take up to ``wanted`` of ``server``'s slots, waiting until at least one is free.

    The caller keeps the returned files open for as long as it uses the database.
    """
    directory.mkdir(parents=True, exist_ok=True)
    waiting = False
    while True:
        taken: list[IO[str]] = []
        for number in range(slot_count(max_connections)):
            if len(taken) < wanted and (slot := _try_lock(directory / f"{server}.{number}")):
                taken.append(slot)
        if taken:
            return taken
        if not waiting:
            sys.stderr.write("waiting for another test run to free the test database\n")
            sys.stderr.flush()
            waiting = True
        time.sleep(POLL_S)
