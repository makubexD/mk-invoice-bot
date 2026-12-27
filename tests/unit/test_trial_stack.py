"""Tests for the trial stack: its Compose override and its secrets script (R-9.9)."""

from __future__ import annotations

import importlib.util
import stat
import subprocess
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
TOKEN = "123456789:AAsynthetic-token_for-tests-only-000000"  # noqa: S105 - made-up token


class _Tagged(yaml.SafeLoader):
    """Read Compose's ``!override`` as the plain value and ``!reset`` as None."""


def _plain(loader: yaml.SafeLoader, node: yaml.Node) -> Any:
    assert isinstance(node, yaml.SequenceNode)
    return loader.construct_sequence(node)


def _reset(loader: yaml.SafeLoader, node: yaml.Node) -> None:
    return None


_Tagged.add_constructor("!override", _plain)
_Tagged.add_constructor("!reset", _reset)


def _script(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    spec = importlib.util.spec_from_file_location("trial_secrets", ROOT / "scripts" / "trial_secrets.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_trial_stack_shares_nothing_with_the_live_one() -> None:
    """R-9.9: own project, ports and config, loopback only; no start after a reboot."""
    text = (ROOT / "deploy" / "compose.trial.yml").read_text(encoding="utf-8")
    compose = yaml.load(text, Loader=_Tagged)  # noqa: S506 - _Tagged is a SafeLoader
    app, postgres = compose["services"]["app"], compose["services"]["postgres"]

    assert compose["name"] == "invoicebot-trial"
    assert app["ports"] == ["127.0.0.1:8081:8080"]
    assert "ports: !override" in text
    assert postgres["ports"] == ["127.0.0.1:5433:5432"]
    assert "ports: !reset" not in text
    assert app["volumes"] == [
        "${TRIAL_ROOT:?}/config:/app/runtime-config:ro",
        "${TRIAL_ROOT:?}/config:/app/runtime-directory:ro",
        "${TRIAL_ROOT:?}/db/pgpass:/run/invoicebot/pgpass:ro",
    ]
    assert app["restart"] == postgres["restart"] == "no"
    assert app["image"] == "localhost/invoicebot-trial:dev"


def test_the_trial_database_password_is_a_mounted_file_never_a_literal() -> None:
    """R-9.9: no literal password in the trial override; both containers read a file under TRIAL_ROOT/db."""
    text = (ROOT / "deploy" / "compose.trial.yml").read_text(encoding="utf-8")
    compose = yaml.load(text, Loader=_Tagged)  # noqa: S506 - _Tagged is a SafeLoader
    app, postgres = compose["services"]["app"], compose["services"]["postgres"]

    assert "invoicebot:invoicebot" not in text
    assert "POSTGRES_PASSWORD: !reset null" in text
    assert postgres["environment"]["POSTGRES_PASSWORD_FILE"] == "/run/invoicebot/postgres-password"  # noqa: S105 - a path
    assert "${TRIAL_ROOT:?}/db/postgres-password:/run/invoicebot/postgres-password:ro" in postgres["volumes"]
    assert app["environment"]["DATABASE_URL"].endswith("?passfile=/run/invoicebot/pgpass")
    assert "${TRIAL_ROOT:?}/db/pgpass:/run/invoicebot/pgpass:ro" in app["volumes"]


#: The ``podman unshare chown`` calls of the last ``_run``.
CHOWNS: list[list[str]] = []


def _run(monkeypatch: pytest.MonkeyPatch, script: ModuleType, root: Path, typed: str) -> int:
    monkeypatch.setenv("TRIAL_ROOT", str(root))
    monkeypatch.setattr(script.getpass, "getpass", lambda _prompt: typed)
    calls: list[list[str]] = []
    monkeypatch.setattr(script.subprocess, "run", lambda args, **_kwargs: calls.append(args))
    code = int(script.main())
    CHOWNS[:] = [call for call in calls if "chown" in call]
    return code


def _stored(script: ModuleType, root: Path, folder: Path) -> dict[str, str]:
    identity = script.secrets_edit.load_identity(folder / "age-identity.txt")
    stored: dict[str, str] = script.secrets_edit.decrypt(folder / "secrets.age", identity)
    return stored


def test_the_token_is_stored_private_and_never_printed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-9.9: hidden input ends in mode 600 encrypted files, with the other secrets made."""
    script, root = _script(monkeypatch), tmp_path / "trial"
    assert _run(monkeypatch, script, root, TOKEN) == 0

    assert stat.S_IMODE(root.stat().st_mode) == 0o700
    for folder in (root, root / "config"):
        for name in ("age-identity.txt", "secrets.age"):
            assert stat.S_IMODE((folder / name).stat().st_mode) == 0o600
            assert TOKEN.encode() not in (folder / name).read_bytes()
    stored = _stored(script, root, root / "config")
    assert stored["telegram_bot_token"] == TOKEN
    assert len(stored["telegram_webhook_secret"]) >= 32
    assert stored["sender_hash_key"]
    out = capsys.readouterr()
    assert TOKEN not in out.out + out.err


def test_enter_keeps_the_stored_secrets(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """R-9.9: a second run with no token publishes the same secrets again."""
    script, root = _script(monkeypatch), tmp_path / "trial"
    assert _run(monkeypatch, script, root, TOKEN) == 0
    first = _stored(script, root, root)

    assert _run(monkeypatch, script, root, "") == 0
    assert _stored(script, root, root / "config") == first


def test_the_database_password_is_made_once_private_and_not_printed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-9.9: db/ is 700, both files 600, pgpass names the password, and a second run keeps it."""
    script, root = _script(monkeypatch), tmp_path / "trial"
    assert _run(monkeypatch, script, root, TOKEN) == 0
    folder = root / "db"
    password = (folder / "postgres-password").read_text(encoding="utf-8").strip()

    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    for name in ("postgres-password", "pgpass"):
        assert stat.S_IMODE((folder / name).stat().st_mode) == 0o600
    assert len(password) >= 64
    assert (folder / "pgpass").read_text(encoding="utf-8") == f"*:*:*:invoicebot:{password}\n"
    out = capsys.readouterr()
    assert password not in out.out + out.err

    assert _run(monkeypatch, script, root, "") == 0
    assert (folder / "postgres-password").read_text(encoding="utf-8").strip() == password
    assert ["podman", "unshare", "chown", "10001:10001", str(folder / "pgpass")] in CHOWNS


def test_a_missing_pgpass_is_written_again_from_the_stored_password(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """R-9.9: a run that stopped between the two files is repaired, and pgpass is handed over again."""
    script, root = _script(monkeypatch), tmp_path / "trial"
    assert _run(monkeypatch, script, root, TOKEN) == 0
    folder = root / "db"
    password = (folder / "postgres-password").read_text(encoding="utf-8").strip()
    (folder / "pgpass").unlink()

    assert _run(monkeypatch, script, root, "") == 0
    assert (folder / "pgpass").read_text(encoding="utf-8") == f"*:*:*:invoicebot:{password}\n"
    assert stat.S_IMODE((folder / "pgpass").stat().st_mode) == 0o600
    assert ["podman", "unshare", "chown", "10001:10001", str(folder / "pgpass")] in CHOWNS


@pytest.mark.parametrize("typed", ["", "not-a-token-secretvalue"])
def test_a_missing_or_malformed_token_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], typed: str
) -> None:
    """R-9.9: nothing is stored, and the typed text is not echoed."""
    script, root = _script(monkeypatch), tmp_path / "trial"

    assert _run(monkeypatch, script, root, typed) == 1
    assert not (root / "secrets.age").exists()
    assert "secretvalue" not in capsys.readouterr().err


def test_a_folder_in_the_repository_or_the_live_folder_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """R-9.9: the trial secrets never land beside the code or the live bot's."""
    script, live = _script(monkeypatch), tmp_path / "live"
    for root in (script.REPO_DIR / "config", live, live / "config"):
        with pytest.raises(ValueError, match="TRIAL_ROOT"):
            script.trial_root({"TRIAL_ROOT": str(root), "LIVE_ROOT": str(live)})


def test_a_failed_handover_to_the_container_is_reported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """R-9.9: a failing chown is an error, not a success."""
    script = _script(monkeypatch)

    def fail(*_args: object, **_kwargs: object) -> None:
        raise subprocess.CalledProcessError(1, "podman")

    monkeypatch.setenv("TRIAL_ROOT", str(tmp_path / "trial"))
    monkeypatch.setattr(script.getpass, "getpass", lambda _prompt: TOKEN)
    monkeypatch.setattr(script.subprocess, "run", fail)

    assert script.main() == 1
