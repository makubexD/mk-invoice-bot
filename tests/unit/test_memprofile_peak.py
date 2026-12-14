"""Unit tests for the memory report's readings and limits (R-9.1, D160)."""

from __future__ import annotations

import runpy
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "memprofile.py"
BALLAST_MB = 400
CHILD = "import runpy, sys; print(runpy.run_path(sys.argv[1])['_peak_mb']())"


def test_peak_mb_after_a_large_parent_counts_only_its_own_process() -> None:
    """R-9.1: a parent's earlier peak is not part of the script's peak memory."""
    ballast = b"\x01" * (BALLAST_MB * 1024 * 1024)  # non-zero, so every page is resident
    del ballast

    result = subprocess.run(  # noqa: S603 - fixed argv built here, never a shell
        [sys.executable, "-c", CHILD, str(SCRIPT)],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )

    assert float(result.stdout) < BALLAST_MB


@pytest.mark.parametrize(("steady_mb", "ok"), [(350.0, True), (350.1, False)])
def test_report_steady_state_over_the_limit_is_not_ok(steady_mb: float, ok: bool) -> None:
    """R-9.1: a steady state above 350 MB fails the report."""
    report = runpy.run_path(str(SCRIPT))["_Report"]
    result = report(
        peak_mb=400.0, steady_mb=steady_mb, ack_s_max=0.1, summary_s_max=1.0, invoices=10, missing=0
    )

    assert result.ok is ok
