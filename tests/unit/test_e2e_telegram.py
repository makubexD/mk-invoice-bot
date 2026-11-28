"""Tests for ``scripts/e2e_telegram.py`` (D216)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "e2e_telegram.py"


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("e2e_telegram", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve annotations through sys.modules
    spec.loader.exec_module(module)
    return module


e2e = _load_script()

API_HASH = "abcdef0123456789"
FULL = {"api_id": 12345, "api_hash": API_HASH, "bot": "@my_bot", "session": "sess-token"}


def _message(message_id: int, *rows: tuple[str, ...]) -> object:
    return e2e.BotMessage(id=message_id, text="t", buttons=tuple(rows))


def test_format_message_without_buttons() -> None:
    """D216: a message with no buttons is its text alone."""
    assert e2e.format_message("hola", []) == "hola"


def test_format_message_one_row() -> None:
    """D216: one button row is one line with labels in brackets, two spaces apart."""
    assert e2e.format_message("hola", [["Si", "No"]]) == "hola\n[Si]  [No]"


def test_format_message_two_rows() -> None:
    """D216: each button row is its own line."""
    assert e2e.format_message("hola", [["Si", "No"], ["Cancelar"]]) == "hola\n[Si]  [No]\n[Cancelar]"


def test_find_button_picks_newest_message() -> None:
    """D216: the newest message (highest id) holding the label wins."""
    messages = [_message(5, ("a", "x")), _message(9, ("b",), ("c", "x")), _message(7, ("x",))]
    assert e2e.find_button(messages, "x") == (9, 1, 1)


def test_find_button_absent_is_none() -> None:
    """D216: a label on no message gives None."""
    assert e2e.find_button([_message(1, ("a",))], "z") is None
    assert e2e.find_button([], "z") is None


def test_find_button_matches_exactly() -> None:
    """D216: a label is matched whole, not as a prefix."""
    assert e2e.find_button([_message(1, ("✏️ total2",))], "✏️ total") is None
    assert e2e.find_button([_message(1, ("✏️ total2", "✏️ total"))], "✏️ total") == (1, 0, 1)


def test_load_credentials_accepts_full_mapping() -> None:
    """D216: a full mapping loads, session included."""
    credentials = e2e.load_credentials(FULL)
    assert (credentials.api_id, credentials.bot, credentials.session) == (12345, "@my_bot", "sess-token")


def test_load_credentials_session_optional() -> None:
    """D216: before login there is no session."""
    credentials = e2e.load_credentials({k: v for k, v in FULL.items() if k != "session"})
    assert credentials.session is None


@pytest.mark.parametrize(
    ("bad", "key"),
    [
        ({k: v for k, v in FULL.items() if k != "api_id"}, "api_id"),
        ({**FULL, "api_id": "12345"}, "api_id"),
        ({**FULL, "api_id": True}, "api_id"),
        ({**FULL, "bot": "my_bot"}, "bot"),
        ({**FULL, "api_hash": ""}, "api_hash"),
    ],
)
def test_load_credentials_refuses_bad_values(bad: dict[str, object], key: str) -> None:
    """D216: a bad mapping raises ValueError naming the key and holding no value."""
    with pytest.raises(ValueError, match=key) as caught:
        e2e.load_credentials(bad)
    message = str(caught.value)
    for value in bad.values():
        if isinstance(value, str) and value:
            assert value not in message


@pytest.fixture
def config_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the script's credentials and identity at a fresh ``tmp_path`` holding a new identity."""
    import pyrage  # noqa: PLC0415  # only these tests need the age bindings

    identity = tmp_path / "identity.txt"
    identity.write_text(f"# test identity\n{pyrage.x25519.Identity.generate()}\n", encoding="utf-8")
    identity.chmod(0o600)
    monkeypatch.setattr(e2e, "IDENTITY_PATH", identity)
    monkeypatch.setattr(e2e, "CREDENTIALS_PATH", tmp_path / "e2e.age")
    return tmp_path


def test_written_credentials_read_back_and_are_mode_0600(config_dir: Path) -> None:
    """D216: the credentials round-trip through age and the file is readable by its owner only."""
    e2e._write_document(FULL)

    assert e2e._read_document() == FULL
    assert (config_dir / "e2e.age").stat().st_mode & 0o777 == 0o600


def test_undecryptable_credentials_exit_2_with_a_plain_error(
    config_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """D216: a credentials file the identity cannot open is a plain error, never a traceback."""
    (config_dir / "e2e.age").write_bytes(b"not an age file")

    assert e2e.main(["text", "hola"]) == 2
    assert "cannot be decrypted" in capsys.readouterr().err


def test_bad_identity_exits_2_without_echoing_it(
    config_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """D216: an identity file without a valid age identity is a plain error that echoes nothing."""
    e2e._write_document(FULL)
    (config_dir / "identity.txt").write_text("AGE-SECRET-KEY-NOT-VALID\n", encoding="utf-8")

    assert e2e.main(["text", "hola"]) == 2
    err = capsys.readouterr().err
    assert "no valid age identity" in err
    assert "AGE-SECRET-KEY-NOT-VALID" not in err


def test_identity_readable_by_others_is_refused(config_dir: Path) -> None:
    """D217: an identity file at mode 0644 is refused with a chmod 600 message."""
    (config_dir / "identity.txt").chmod(0o644)

    with pytest.raises(ValueError, match="readable only by its owner"):
        e2e._load_identity()


def test_identity_at_mode_0600_loads(config_dir: Path) -> None:
    """D217: an identity file at mode 0600 loads."""
    (config_dir / "identity.txt").chmod(0o600)

    assert e2e._load_identity() is not None


def test_identity_symlink_is_refused(config_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """D217: an identity path that is a symlink is refused, even to a 0600 file."""
    link = config_dir / "identity-link.txt"
    link.symlink_to(config_dir / "identity.txt")
    monkeypatch.setattr(e2e, "IDENTITY_PATH", link)

    with pytest.raises(ValueError, match="must not be a symlink"):
        e2e._load_identity()


def test_identity_that_is_not_a_regular_file_is_refused(
    config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D217: an identity path that is a directory is refused."""
    monkeypatch.setattr(e2e, "IDENTITY_PATH", config_dir)

    with pytest.raises(ValueError, match="must be a regular file"):
        e2e._load_identity()
