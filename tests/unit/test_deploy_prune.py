"""Run the stub-engine checks of ``deploy/deploy.sh``'s cleanup, so CI runs them."""

import shutil
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "deploy" / "test_deploy_prune.sh"


def test_deploy_cleanup_removes_only_old_images_and_dumps() -> None:
    """R-9.13: the cases are in the script; it replaces the container engine with a stub."""
    bash = shutil.which("bash")
    assert bash is not None

    result = subprocess.run(  # noqa: S603 - a fixed script of this repository, no outside input
        [bash, str(SCRIPT)], capture_output=True, text=True, check=False, timeout=50
    )

    assert result.returncode == 0, result.stdout + result.stderr
