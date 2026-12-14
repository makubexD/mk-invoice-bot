"""Integration test for the memory and latency report (R-9.1, R-9.2, D160)."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "memprofile.py"


@pytest.mark.timeout(150)
async def test_memprofile_reports_two_invoices(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    test_database_url: str,
    tmp_path: Path,
) -> None:
    """R-9.1: two synthetic invoices go through the pipeline and the report exits 0.

    The script runs as its own process, so the peak it checks is its own and not pytest's.
    """
    env = {**os.environ, "DATABASE_URL": test_database_url}
    env.pop("GITHUB_STEP_SUMMARY", None)
    out, err = tmp_path / "out", tmp_path / "err"  # files, so a timeout keeps the output
    with out.open("wb") as out_file, err.open("wb") as err_file:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            str(SCRIPT),
            "--invoices",
            "2",
            env=env,
            stdout=out_file,
            stderr=err_file,
        )

    try:
        async with asyncio.timeout(120):
            await process.wait()
    except TimeoutError:
        process.kill()  # the assert below then shows what the script had written
        await process.wait()

    assert process.returncode == 0, out.read_text() + err.read_text()
    report = json.loads(out.read_text())
    assert report["invoices"] == 2
    assert 0 < report["steady_mb"] <= report["peak_mb"]
