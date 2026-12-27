"""Run the variable-resolution check of ``deploy/deploy-live.sh --print-env``, so CI runs it."""

import shutil
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "deploy" / "test_deploy_live_args.sh"


def test_the_live_wrapper_resolves_its_variables_and_the_ops_repo_clone() -> None:
    """R-9.6: the cases are in the script; --print-env touches no engine and no directory."""
    bash = shutil.which("bash")
    assert bash is not None

    result = subprocess.run(  # noqa: S603 - a fixed script of this repository, no outside input
        [bash, str(SCRIPT)], capture_output=True, text=True, check=False, timeout=50
    )

    assert result.returncode == 0, result.stdout + result.stderr
