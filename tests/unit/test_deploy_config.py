"""Run the stub-engine check of ``deploy/deploy.sh --config``, so CI runs it."""

import shutil
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "deploy" / "test_deploy_config.sh"


def test_a_candidate_config_is_validated_beside_the_live_store_files() -> None:
    """R-9.6: the case is in the script; it replaces the container engine with a stub."""
    bash = shutil.which("bash")
    assert bash is not None

    result = subprocess.run(  # noqa: S603 - a fixed script of this repository, no outside input
        [bash, str(SCRIPT)], capture_output=True, text=True, check=False, timeout=50
    )

    assert result.returncode == 0, result.stdout + result.stderr
