"""E9 closing: the history scan reports a pattern's name, never the secret, and sees deleted secrets."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import history_scan

FAKE_TOKEN = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603  # argument list, never a shell
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],  # noqa: S607  # git from PATH
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q")
    (tmp_path / "a.txt").write_text("hello\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "first")
    return tmp_path


def test_clean_history_exits_zero(repo: Path) -> None:
    """E9: a history with no secret exits 0."""
    assert history_scan.main(["--repo", str(repo)]) == 0


def test_deleted_secret_is_still_found(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """E9: a token added and later deleted still exits 1 and names the commit that added it."""
    (repo / "b.txt").write_text(f"token={FAKE_TOKEN}\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "adds")
    added = _git(repo, "rev-parse", "HEAD")
    (repo / "b.txt").write_text("gone\n")
    _git(repo, "commit", "-qam", "removes")
    assert history_scan.main(["--repo", str(repo)]) == 1
    out = capsys.readouterr().out
    assert added[:12] in out
    assert "b.txt" in out
    assert "github token" in out


def test_output_never_holds_the_secret(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """E9: neither stdout nor stderr ever contains the matched text."""
    (repo / "b.txt").write_text(f"token={FAKE_TOKEN}\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "adds")
    history_scan.main(["--repo", str(repo)])
    captured = capsys.readouterr()
    assert FAKE_TOKEN not in captured.out + captured.err


def test_allowed_hit_is_not_reported(repo: Path) -> None:
    """E9: a reviewed false positive given as sha:path does not fail the scan."""
    (repo / "b.txt").write_text(f"token={FAKE_TOKEN}\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "adds")
    sha = _git(repo, "rev-parse", "HEAD")
    assert history_scan.main(["--repo", str(repo), "--allow", f"{sha[:12]}:b.txt"]) == 0
