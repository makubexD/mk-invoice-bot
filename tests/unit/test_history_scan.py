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
        hits = list(
            history_scan.scan_lines(
                iter([f"commit {'a' * 40}", "diff --git a/x.txt b/x.txt", "+++ b/x.txt", "@@ @@", "+" + line])
            )
        )
        assert [h.pattern for h in hits] == [name], name


def test_short_allow_prefix_is_refused(repo: Path) -> None:
    """E9: an --allow entry with a short sha prefix or no path would hide too much and is refused."""
    with pytest.raises(SystemExit):
        history_scan.main(["--repo", str(repo), "--allow", "ab:b.txt"])


def _commit_token(repo: Path, name: str) -> None:
    (repo / name).write_text(f"token={FAKE_TOKEN}\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "adds")


def test_shallow_clone_is_refused(repo: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    """E9: a shallow clone sees only part of the history, so it exits 2, never clean."""
    _commit_token(repo, "b.txt")
    clone = tmp_path_factory.mktemp("clone") / "c"
    subprocess.run(  # noqa: S603  # argument list, never a shell
        ["git", "clone", "-q", "--depth", "1", f"file://{repo}", str(clone)],  # noqa: S607  # git from PATH
        check=True,
        capture_output=True,
    )
    assert history_scan.main(["--repo", str(clone)]) == 2


def test_root_commit_is_scanned_even_when_git_is_set_not_to_show_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E9: a secret in the very first commit is found whatever log.showRoot says."""
    _git(tmp_path, "init", "-q")
    _commit_token(tmp_path, "a.txt")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "log.showRoot")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "false")
    assert history_scan.main(["--repo", str(tmp_path)]) == 1


def test_path_git_quotes_is_still_reported(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """E9: a file name with a double quote (which git C-quotes) is scanned, not skipped."""
    _commit_token(repo, 'we"ird.txt')
    assert history_scan.main(["--repo", str(repo)]) == 1
    assert "github token" in capsys.readouterr().out


def test_added_line_starting_with_plus_signs_is_content() -> None:
    """E9: an added line that itself starts with ++ is scanned, not taken for a file header."""
    stream = [f"commit {'a' * 40}", "diff --git a/x b/x", "+++ b/x", "@@ -0,0 +1 @@", "+++" + FAKE_TOKEN]
    assert [h.pattern for h in history_scan.scan_lines(iter(stream))] == ["github token"]


def test_a_hooks_git_dir_does_not_redirect_the_scan(
    repo: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E9: GIT_DIR in the environment (a git hook) never makes the scan read another repository."""
    other = tmp_path_factory.mktemp("other")
    monkeypatch.setenv("GIT_DIR", str(repo / ".git"))
    assert history_scan.main(["--repo", str(other)]) == 2


def test_refresh_and_microsoft_and_named_secrets_match() -> None:
    """E9: Google and Microsoft refresh tokens are recognised."""
    samples = {
        "google refresh token": "token: 1//0" + "a" * 45,
        "microsoft refresh token": "rt = M.C507_BAY.0.U." + "a" * 50,
    }
    for name, line in samples.items():
        hits = list(
            history_scan.scan_lines(
                iter([f"commit {'a' * 40}", "diff --git a/x b/x", "+++ b/x", "@@ @@", "+" + line])
            )
        )
        assert name in [h.pattern for h in hits], name
