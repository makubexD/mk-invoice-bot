"""E9: the old repository name survives only where renaming it would break something."""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OLD_NAME = "mk-invoice-bot"
#: History, not references: specs, archived and dated plans, and test data.
_SKIPPED_PREFIXES = ("specs/", "docs/archive/", "tests/")
#: The OneDrive backup folder (live dumps stay where they are), the ops-repo placeholder and the ops
#: repo's check, which checks this repository out.
KEPT = frozenset(
    {"config/example.yaml", "docs/manual/host.md", "deploy/ops-repo/.github/workflows/stores-check.yml"}
)


def _tracked() -> list[str]:
    out = subprocess.run(  # noqa: S603  # argument list, never a shell
        ["git", "-C", str(ROOT), "ls-files"],  # noqa: S607  # git from PATH
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return out.splitlines()


def test_old_name_only_where_it_must_stay() -> None:
    """E9: no file other than the kept ones names mk-invoice-bot, so the rename stays complete."""
    holders = {
        path
        for path in _tracked()
        if not path.startswith(_SKIPPED_PREFIXES)
        and not (path.startswith("docs/plan-") and path.endswith(".md"))
        and (ROOT / path).is_file()
        and OLD_NAME in (ROOT / path).read_text(errors="replace")
    }
    extra, lost = sorted(holders - KEPT), sorted(KEPT - holders)
    assert holders == KEPT, f"unexpected holders of {OLD_NAME}: {extra}; lost: {lost}"
