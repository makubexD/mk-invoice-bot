"""Unit test for the memory report's own-peak reading (R-9.1, D160)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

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
