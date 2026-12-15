"""The CI workflow keeps the checks the requirements ask of every run."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "ci.yml"


def _jobs_running(command: str) -> list[dict[str, Any]]:
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    return [job for job in jobs.values() if any(command in step.get("run", "") for step in job["steps"])]


@pytest.mark.parametrize("scan", ["pip-audit", "bandit"])
def test_the_security_scans_run_on_every_push_and_pull_request(scan: str) -> None:
    """R-9.17: each scan runs once, in a job no condition can skip."""
    (job,) = _jobs_running(scan)

    assert "if" not in job
    assert "needs" not in job
    assert all("if" not in step for step in job["steps"] if scan in step.get("run", ""))


def test_gitleaks_runs_in_the_ungated_job_too() -> None:
    """R-9.17: the secret scan is in the same job."""
    (job,) = _jobs_running("pip-audit")

    assert any("gitleaks" in step.get("uses", "") for step in job["steps"])
