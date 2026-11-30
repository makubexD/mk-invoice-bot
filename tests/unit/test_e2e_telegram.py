"""Tests for ``scripts/e2e_telegram.py`` (D216)."""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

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

    assert e2e.read_document() == FULL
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


class _FakeClient:
    def __init__(self, authorized: bool = True) -> None:
        self.calls: list[tuple[object, ...]] = []
        self.authorized = authorized
        self.connected = False

    async def connect(self) -> None:
        self.connected = True

    async def disconnect(self) -> None:
        self.connected = False

    async def is_user_authorized(self) -> bool:
        return self.authorized

    async def send_message(self, bot: str, text: str) -> None:
        self.calls.append(("message", bot, text))

    async def send_file(self, bot: str, path: str, *, force_document: bool) -> None:
        self.calls.append(("file", bot, path, force_document))

    async def get_messages(self, bot: str, limit: int) -> list[object]:
        return []


def _fixed_replies(monkeypatch: pytest.MonkeyPatch) -> None:
    async def collect(
        client: object, bot: str, act: Callable[[], Awaitable[None]], wait: float, idle: float
    ) -> list[str]:
        await act()
        return ["hola"]

    monkeypatch.setattr(e2e, "_collect", collect)


def test_perform_text_sends_message(monkeypatch: pytest.MonkeyPatch) -> None:
    """D230: perform text sends the text and returns the collected replies."""
    _fixed_replies(monkeypatch)
    client = _FakeClient()
    result = asyncio.run(e2e.perform(client, "@b", e2e.Action("text", "hi", as_file=False, wait=1, idle=1)))
    assert result == ["hola"]
    assert client.calls == [("message", "@b", "hi")]


def test_perform_send_as_file_forces_document(monkeypatch: pytest.MonkeyPatch) -> None:
    """D230: perform send with as_file sends the file as a document."""
    _fixed_replies(monkeypatch)
    client = _FakeClient()
    asyncio.run(e2e.perform(client, "@b", e2e.Action("send", "a.jpg", as_file=True, wait=1, idle=1)))
    assert client.calls == [("file", "@b", "a.jpg", True)]


def test_perform_press_without_button_is_none(monkeypatch: pytest.MonkeyPatch) -> None:
    """D230: perform press with no such button returns None and sends nothing."""
    _fixed_replies(monkeypatch)
    client = _FakeClient()
    assert (
        asyncio.run(e2e.perform(client, "@b", e2e.Action("press", "Nope", as_file=False, wait=1, idle=1)))
        is None
    )
    assert client.calls == []


def test_perform_unknown_action_raises() -> None:
    """D230: an unknown action is a ValueError."""
    with pytest.raises(ValueError, match="unknown action"):
        asyncio.run(e2e.perform(_FakeClient(), "@b", e2e.Action("dance", "x", as_file=False, wait=1, idle=1)))


def test_connect_without_session_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """D230: connect with no session raises and builds no client."""

    def no_client(credentials: object) -> object:
        raise AssertionError("client built")

    monkeypatch.setattr(e2e, "_client", no_client)
    credentials = e2e.load_credentials({**FULL, "session": None})

    async def run() -> None:
        async with e2e.connect(credentials):
            pass

    with pytest.raises(ValueError, match="no session, run login first"):
        asyncio.run(run())


def test_connect_invalid_session_raises_and_disconnects(monkeypatch: pytest.MonkeyPatch) -> None:
    """D230: connect with an unauthorized session raises and disconnects."""
    client = _FakeClient(authorized=False)
    monkeypatch.setattr(e2e, "_client", lambda credentials: client)

    async def run() -> None:
        async with e2e.connect(e2e.load_credentials(FULL)):
            pass

    with pytest.raises(ValueError, match="session is no longer valid, run login again"):
        asyncio.run(run())
    assert client.connected is False


class _Button:
    def __init__(self, text: str) -> None:
        self.text = text


class _Message:
    def __init__(self, message_id: int, *rows: str, out: bool = False) -> None:
        self.id = message_id
        self.raw_text = f"m{message_id}"
        self.out = out
        self.buttons = [[_Button(label) for label in rows]] if rows else None
        self.clicked: list[tuple[int, int]] = []

    async def click(self, row: int, column: int) -> None:
        self.clicked.append((row, column))


class _PressClient(_FakeClient):
    def __init__(self, messages: list[_Message]) -> None:
        super().__init__()
        self.messages = messages

    async def get_messages(self, bot: str, limit: int) -> list[Any]:
        return self.messages


def test_perform_press_clicks_the_button_on_the_right_message(monkeypatch: pytest.MonkeyPatch) -> None:
    """D230: perform press clicks row and column of the label on the newest message that has it."""
    _fixed_replies(monkeypatch)
    older, newer = _Message(3, "Si", "No"), _Message(8, "No")
    client = _PressClient([older, newer])
    result = asyncio.run(e2e.perform(client, "@b", e2e.Action("press", "No", wait=1, idle=1)))
    assert result == ["hola"]
    assert newer.clicked == [(0, 0)]
    assert older.clicked == []


def _fake_main(monkeypatch: pytest.MonkeyPatch, client: object, replies: list[str] | None) -> list[object]:
    actions: list[object] = []

    @contextlib.asynccontextmanager
    async def connect(credentials: object) -> AsyncIterator[object]:
        yield client

    async def perform(client: object, bot: str, action: object) -> list[str] | None:
        actions.append(action)
        return replies

    monkeypatch.setattr(e2e, "read_document", dict)
    credentials = e2e.load_credentials(FULL)
    monkeypatch.setattr(e2e, "load_credentials", lambda data: credentials)
    monkeypatch.setattr(e2e, "connect", connect)
    monkeypatch.setattr(e2e, "perform", perform)
    return actions


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["text", "hola"], e2e.Action("text", "hola")),
        (["send", "a.jpg", "--as-file"], e2e.Action("send", "a.jpg", as_file=True)),
        (["press", "Si", "--wait", "5", "--idle", "2"], e2e.Action("press", "Si", wait=5.0, idle=2.0)),
    ],
)
def test_main_actions_print_replies_and_exit_0(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], argv: list[str], expected: object
) -> None:
    """D230: text, send --as-file and press build the action, print the replies and exit 0."""
    actions = _fake_main(monkeypatch, object(), ["uno", "dos"])
    assert e2e.main(argv) == 0
    assert actions == [expected]
    assert capsys.readouterr().out == "uno\n\ndos\n"


def test_main_press_without_button_exits_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """D230: a press with no such button prints the error and exits 2."""
    _fake_main(monkeypatch, object(), None)
    assert e2e.main(["press", "Nope"]) == 2
    assert capsys.readouterr().err == 'error: no button "Nope"\n'


def test_credentials_repr_hides_hash_and_session() -> None:
    """D230: the repr of Credentials shows neither the api hash nor the session."""
    text = repr(e2e.load_credentials(FULL))
    assert API_HASH not in text
    assert "sess-token" not in text


class _EventClient:
    def __init__(self, newest: list[object], script: list[tuple[str, int]]) -> None:
        self.newest = newest
        self.script = script
        self.handlers: list[tuple[Any, Any]] = []
        self.removed: list[Any] = []

    async def get_messages(self, bot: str, limit: int) -> list[object]:
        return self.newest

    def add_event_handler(self, handler: Any, builder: Any) -> None:
        self.handlers.append((handler, builder))

    def remove_event_handler(self, handler: Any) -> None:
        self.removed.append(handler)

    async def fire(self) -> None:
        for kind, message_id in self.script:
            for handler, builder in self.handlers:
                if type(builder).__name__ == kind:
                    await handler(SimpleNamespace(message=_Message(message_id)))


def test_collect_removes_handlers_and_drops_new_message_at_or_below_floor() -> None:
    """D230: late new messages (id <= newest before act) are ignored, edits count, handlers are removed."""
    pytest.importorskip("telethon")
    client = _EventClient([_Message(10)], [("NewMessage", 10), ("NewMessage", 11), ("MessageEdited", 4)])

    async def run() -> list[str]:
        return await e2e._collect(client, "@b", client.fire, wait=0.3, idle=0.05)

    assert asyncio.run(run()) == ["m11", "m4"]
    assert len(client.handlers) == 2
    assert client.removed == [handler for handler, _ in client.handlers]


def test_collect_removes_handlers_when_act_raises() -> None:
    """D230: the handlers are removed even when the action fails."""
    pytest.importorskip("telethon")
    client = _EventClient([], [])

    async def act() -> None:
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        asyncio.run(e2e._collect(client, "@b", act, wait=1, idle=1))
    assert len(client.removed) == 2
