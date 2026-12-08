"""Cap a run's workers to what the shared test Postgres can take (``db_slots``).

This has to happen in the controlling process, before xdist starts its workers and
before any test is timed.
"""

import os
from pathlib import Path

import psycopg
import pytest
from psycopg import conninfo

from db_slots import DEFAULT_TEST_DATABASE_URL, take_slots

UNIT_DIR = Path(__file__).parent / "unit"
# One directory for every checkout of this user, so their runs share the slots.
SLOT_DIR = Path.home() / ".cache" / "invoicebot-test-db"


def _uses_database(config: pytest.Config) -> bool:
    """Say whether the run selects anything outside the unit tests."""
    return any(not Path(arg.split("::")[0]).resolve().is_relative_to(UNIT_DIR) for arg in config.args)


@pytest.hookimpl(tryfirst=True)
def pytest_cmdline_main(config: pytest.Config) -> None:
    """Take this run's database slots and start no more workers than that."""
    if hasattr(config, "workerinput") or config.option.collectonly or not _uses_database(config):
        return
    params = conninfo.conninfo_to_dict(os.environ.get("TEST_DATABASE_URL", DEFAULT_TEST_DATABASE_URL))
    try:
        with psycopg.connect(conninfo.make_conninfo(**{**params, "dbname": "postgres"})) as conn:
            row = conn.execute("SHOW max_connections").fetchone()
    except psycopg.OperationalError:
        return  # the integration tests report it themselves
    assert row is not None
    workers = getattr(config.option, "numprocesses", None)
    wanted = (os.cpu_count() or 1) if isinstance(workers, str) else workers or 1
    server = f"{params.get('host', 'localhost')}-{params.get('port', 5432)}"
    slots = take_slots(SLOT_DIR, server, wanted, int(row[0]))
    config.add_cleanup(lambda: [slot.close() for slot in slots])
    if workers:
        config.option.numprocesses = len(slots)
