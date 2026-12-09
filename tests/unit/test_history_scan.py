"""E9 closing: the history scan reports a pattern's name, never the secret, and sees deleted secrets."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "history_scan.py"


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("history_scan", SCRIPT)
    if spec is None or spec.loader is None:
        raise ImportError(SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules["history_scan"] = module  # its dataclass looks its own module up
    spec.loader.exec_module(module)
    return module


history_scan = _load_script()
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


def test_not_a_repository_is_an_error_not_clean(tmp_path: Path) -> None:
    """E9: a directory that is not a git repository exits 2, never a false clean 0."""
    assert history_scan.main(["--repo", str(tmp_path)]) == 2


def test_path_with_space_and_non_ascii_name_is_reported(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """E9: a file with a space and an accent in its name is attributed to the right path."""
    (repo / "ñ b.txt").write_text(f"token={FAKE_TOKEN}\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "adds")
    assert history_scan.main(["--repo", str(repo)]) == 1
    assert "ñ b.txt github token" in capsys.readouterr().out


def test_provider_patterns_match_the_projects_own_secrets() -> None:
    """E9: Meta, Google, LLM and Telegram-in-URL tokens are all recognised."""
    samples = {
        "meta access token": "WHATSAPP_TOKEN=EAA" + "x" * 50,
        "google oauth secret": "client_secret: GOCSPX-" + "a" * 24,
        "llm api key": "key = sk-ant-" + "a" * 40,
        "telegram bot token": "https://api.telegram.org/bot123456789:" + "A" * 35 + "/getMe",
        "bearer value": '"Authorization": "Bearer ' + "a" * 40 + '"',
    }
    for name, line in samples.items():
        hits = list(history_scan.scan_lines(iter([f"commit {'a' * 40}", "+++ b/x.txt", "+" + line])))
        assert [h.pattern for h in hits] == [name], name


def test_short_allow_prefix_is_refused(repo: Path) -> None:
    """E9: an --allow entry with a short sha prefix or no path would hide too much and is refused."""
    with pytest.raises(SystemExit):
        history_scan.main(["--repo", str(repo), "--allow", "ab:b.txt"])
