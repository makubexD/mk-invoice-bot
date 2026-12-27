"""Run the stub-engine check of ``deploy/deploy.sh`` and the ops repo clone, so CI runs it."""

import shutil
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "deploy" / "test_deploy_directory.sh"


def test_the_deploy_checks_the_store_directory_before_it_moves_the_clone() -> None:
    """R-9.6: the cases are in the script; it replaces the container engine with a stub."""
    bash = shutil.which("bash")
    assert bash is not None

    result = subprocess.run(  # noqa: S603 - a fixed script of this repository, no outside input
        [bash, str(SCRIPT)], capture_output=True, text=True, check=False, timeout=110
    )

    assert result.returncode == 0, result.stdout + result.stderr
