"""Cap a run's workers to what the shared test Postgres can take (``db_slots``).

This has to happen in the controlling process, before xdist starts its workers and
before any test is timed.
"""

import os
import time
from pathlib import Path

import psycopg
import pytest
from psycopg import conninfo

from db_slots import DEFAULT_TEST_DATABASE_URL, POLL_S, server_key, take_slots, wanted_workers

UNIT_DIR = Path(__file__).parent / "unit"
# One directory for every checkout of this user, so their runs share the slots.
SLOT_DIR = Path.home() / ".cache" / "invoicebot-test-db"


def _uses_database(config: pytest.Config) -> bool:
    """Say whether the run selects anything outside the unit tests."""
    return any(not Path(arg.split("::")[0]).resolve().is_relative_to(UNIT_DIR) for arg in config.args)


def _max_connections(dsn: str) -> int | None:
    """Ask the server its limit, waiting while it is full; None when it is unreachable."""
    while True:
        try:
            with psycopg.connect(dsn, connect_timeout=5) as conn:
                row = conn.execute("SHOW max_connections").fetchone()
        except psycopg.OperationalError as error:
            # A refused connection carries no SQLSTATE, only the server's text.
            if "too many clients" not in str(error):
                return None
            time.sleep(POLL_S)
            continue
        assert row is not None
        return int(row[0])


@pytest.hookimpl(tryfirst=True)
def pytest_cmdline_main(config: pytest.Config) -> None:
    """Take this run's database slots and start no more workers than that."""
    if hasattr(config, "workerinput") or config.option.collectonly or not _uses_database(config):
        return
    params = conninfo.conninfo_to_dict(os.environ.get("TEST_DATABASE_URL", DEFAULT_TEST_DATABASE_URL))
    limit = _max_connections(conninfo.make_conninfo(**{**params, "dbname": "postgres"}))
    if limit is None:
        return  # the integration tests report it themselves
    workers = getattr(config.option, "numprocesses", None)
    wanted = wanted_workers(workers, os.cpu_count() or 1)
    server = server_key(str(params.get("host", "localhost")), str(params.get("port", 5432)))
    slots = take_slots(SLOT_DIR, server, wanted, limit)
    config.add_cleanup(lambda: [slot.close() for slot in slots])
    if workers:
        config.option.numprocesses = len(slots)
