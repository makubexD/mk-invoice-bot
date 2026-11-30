#!/usr/bin/env python3
"""Drive the live bot from the owner's Telegram account for live checks (D216);
dev only, never imported by `src/`.

Credentials live in one age file, ``~/.config/invoicebot-e2e/e2e.age`` (outside the repo): a YAML mapping
with ``api_id``, ``api_hash``, ``bot`` (the bot's ``@username``) and, after ``login``, ``session`` (a
Telethon ``StringSession``). It is decrypted with the identity in ``~/.config/invoicebot-e2e/identity.txt``
and written back encrypted to that identity's recipient, mode 0600. No credential is read from the
environment, printed or logged.

Usage: ``e2e_telegram.py login | send PHOTO | text TEXT | press LABEL``; the last three take ``--wait``
and ``--idle``. ``send --as-file`` sends the photo as a document, so Telegram keeps the original bytes (D222).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import errno
import os
import stat
import sys
import tempfile
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import pyrage  # type: ignore[import-untyped]  # pyrage ships no type information
import yaml

CONFIG_DIR = Path.home() / ".config" / "invoicebot-e2e"
CREDENTIALS_PATH = CONFIG_DIR / "e2e.age"
IDENTITY_PATH = CONFIG_DIR / "identity.txt"
DEFAULT_WAIT = 60.0
DEFAULT_IDLE = 10.0
RECENT_MESSAGES = 20
GROUP_OTHER_BITS = 0o077


@dataclass(frozen=True)
class BotMessage:
    """One message of the bot: its id, text and inline button labels per row."""

    id: int
    text: str
    buttons: tuple[tuple[str, ...], ...]


ActionKind = Literal["send", "text", "press"]


@dataclass(frozen=True)
class Action:
    """One thing to do in the chat: ``kind`` is ``send`` (a photo path), ``text`` or ``press`` (a label)."""

    kind: ActionKind
    value: str
    as_file: bool = False
    wait: float = DEFAULT_WAIT
    idle: float = DEFAULT_IDLE


@dataclass(frozen=True)
class Credentials:
    """The validated contents of the age file."""

    api_id: int
    api_hash: str = field(repr=False)
    bot: str
    session: str | None = field(default=None, repr=False)


def format_message(text: str, buttons: Sequence[Sequence[str]]) -> str:
    """The text, then one ``[label]`` line per button row, labels separated by two spaces."""
    rows = ["  ".join(f"[{label}]" for label in row) for row in buttons]
    return "\n".join([text, *rows])


def find_button(messages: Sequence[BotMessage], label: str) -> tuple[int, int, int] | None:
    """Message id, row and column of the button ``label`` on the newest message that has it."""
    for message in sorted(messages, key=lambda item: item.id, reverse=True):
        for row, labels in enumerate(message.buttons):
            for column, candidate in enumerate(labels):
                if candidate == label:
                    return message.id, row, column
    return None


def load_credentials(data: Mapping[str, object]) -> Credentials:
    """Validate the YAML mapping; errors name the bad key, never its value."""
    api_id = data.get("api_id")
    if not isinstance(api_id, int) or isinstance(api_id, bool):
        raise ValueError("api_id must be an integer")
    api_hash = _required_text(data, "api_hash")
    bot = _required_text(data, "bot")
    if not bot.startswith("@"):
        raise ValueError("bot must start with @")
    session = data.get("session")
    if session is not None and not isinstance(session, str):
        raise ValueError("session must be a string")
    return Credentials(api_id=api_id, api_hash=api_hash, bot=bot, session=session or None)


def _required_text(data: Mapping[str, object], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be a non-empty string")
    return value


def _identity_text() -> str:
    """Return the identity file's text, refusing a symlink or a file that is not the owner's alone.

    The file is opened once and every check runs on that descriptor, so the file checked is the
    file read. The messages name no path or value.
    """
    try:
        descriptor = os.open(IDENTITY_PATH, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise ValueError("the identity file must not be a symlink") from None
        raise
    try:
        status = os.fstat(descriptor)
        if not stat.S_ISREG(status.st_mode):
            raise ValueError("the identity file must be a regular file")
        if status.st_uid != os.getuid():
            raise ValueError("the identity file must be owned by the current user")
        if status.st_mode & GROUP_OTHER_BITS:
            raise ValueError("the identity file must be readable only by its owner (chmod 600)")
    except ValueError:
        os.close(descriptor)
        raise
    with os.fdopen(descriptor, encoding="utf-8") as handle:
        return handle.read()


def _load_identity() -> Any:
    for line in _identity_text().splitlines():
        candidate = line.strip()
        if candidate and not candidate.startswith("#"):
            try:
                return pyrage.x25519.Identity.from_str(candidate)
            except pyrage.IdentityError:
                raise ValueError("the identity file holds no valid age identity") from None
    raise ValueError("no age identity found in the identity file")


def read_document() -> dict[str, object]:
    """Decrypt the credentials file and return its YAML mapping.

    Raises:
        ValueError: when the identity or the file is unusable (the message names no value).
        OSError: when the credentials or identity file cannot be read.
    """
    try:
        plaintext = pyrage.decrypt(CREDENTIALS_PATH.read_bytes(), [_load_identity()])
    except pyrage.DecryptError:
        raise ValueError("credentials file cannot be decrypted with the identity") from None
    try:
        document = yaml.safe_load(plaintext.decode("utf-8"))
    except yaml.YAMLError:
        raise ValueError("credentials file is not valid YAML") from None
    if not isinstance(document, dict):
        raise ValueError("credentials file is not a YAML mapping")
    return document


def _write_document(document: Mapping[str, object]) -> None:
    """Encrypt to a sibling temp file (mode 0600) and atomically replace the credentials file."""
    payload = yaml.safe_dump(dict(document), sort_keys=True).encode("utf-8")
    ciphertext = pyrage.encrypt(payload, [_load_identity().to_public()])
    fd, name = tempfile.mkstemp(dir=CREDENTIALS_PATH.parent, prefix=".e2e.", suffix=".tmp")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(ciphertext)
            handle.flush()
            os.fsync(handle.fileno())
        Path(name).replace(CREDENTIALS_PATH)
    except BaseException:
        with contextlib.suppress(OSError):
            Path(name).unlink()
        raise


def _client(credentials: Credentials) -> Any:
    from telethon import TelegramClient  # type: ignore[import-untyped]  # noqa: PLC0415  # dev-only, no stubs
    from telethon.sessions import StringSession  # type: ignore[import-untyped]  # noqa: PLC0415  # dev-only, no stubs

    return TelegramClient(StringSession(credentials.session), credentials.api_id, credentials.api_hash)


def _labels(message: Any) -> tuple[tuple[str, ...], ...]:
    return tuple(tuple(button.text for button in row) for row in (message.buttons or ()))


def _as_bot_message(message: Any) -> BotMessage:
    return BotMessage(id=message.id, text=message.raw_text or "", buttons=_labels(message))


async def _collect(
    client: Any, bot: str, act: Callable[[], Awaitable[None]], wait: float, idle: float
) -> list[str]:
    """Run ``act`` and gather the bot's new or edited messages until ``wait`` or ``idle`` seconds pass.

    The first reply may take the whole ``wait``; ``idle`` counts only once a message has arrived. A new
    message at or below the newest id seen before ``act`` is a late reply to an earlier step and is ignored;
    edits always count (a press edits the pressed message). Both handlers are removed on exit, since one
    client serves many steps.
    """
    from telethon import events  # noqa: PLC0415  # dev-only, loaded with the network code

    latest: dict[int, BotMessage] = {}
    order: list[int] = []
    arrived = asyncio.Event()
    newest = await client.get_messages(bot, limit=1)
    floor = newest[0].id if newest else 0

    def record(message: Any) -> None:
        arrived.set()
        if message.id not in latest:
            order.append(message.id)
        latest[message.id] = _as_bot_message(message)

    async def on_new(event: Any) -> None:  # Telethon awaits every handler
        if event.message.id > floor:
            record(event.message)

    async def on_edit(event: Any) -> None:
        record(event.message)

    client.add_event_handler(on_new, events.NewMessage(from_users=bot, incoming=True))
    client.add_event_handler(on_edit, events.MessageEdited(from_users=bot))
    try:
        deadline = time.monotonic() + wait
        await act()
        while (remaining := deadline - time.monotonic()) > 0:
            arrived.clear()
            try:
                async with asyncio.timeout(min(idle, remaining) if order else remaining):
                    await arrived.wait()
            except TimeoutError:
                break
    finally:
        client.remove_event_handler(on_new)
        client.remove_event_handler(on_edit)
    return [format_message(latest[key].text, latest[key].buttons) for key in order]


async def _login(credentials: Credentials) -> None:
    client = _client(credentials)
    await client.start()  # asks for the phone number and the code on the terminal
    try:
        session = client.session.save()
    finally:
        await client.disconnect()
    _write_document({**read_document(), "session": session})
    print("logged in; session stored")


@contextlib.asynccontextmanager
async def connect(credentials: Credentials) -> AsyncIterator[Any]:
    """Yield a connected, authorized client, disconnecting on exit; ``ValueError`` if unusable."""
    if credentials.session is None:
        raise ValueError("no session, run login first")
    client = _client(credentials)
    await client.connect()
    try:
        if not await client.is_user_authorized():
            raise ValueError("session is no longer valid, run login again")
        yield client
    finally:
        await client.disconnect()


async def _run_action(credentials: Credentials, args: argparse.Namespace) -> int:
    try:
        async with connect(credentials) as client:
            return await _act(client, credentials.bot, args)
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


async def _press_action(client: Any, bot: str, label: str) -> Callable[[], Awaitable[None]] | None:
    recent = await client.get_messages(bot, limit=RECENT_MESSAGES)
    found = find_button([_as_bot_message(m) for m in recent if not m.out], label)
    if found is None:
        return None
    message_id, row, column = found
    target = next(m for m in recent if m.id == message_id)

    async def act() -> None:
        await target.click(row, column)

    return act


async def perform(client: Any, bot: str, action: Action) -> list[str] | None:
    """Do ``action``; return the formatted replies, or ``None`` if a ``press`` finds no button."""
    act: Callable[[], Awaitable[None]] | None
    if action.kind == "press":
        act = await _press_action(client, bot, action.value)
        if act is None:
            return None
    elif action.kind == "send":

        async def act() -> None:
            await client.send_file(bot, action.value, force_document=action.as_file)

    elif action.kind == "text":

        async def act() -> None:
            await client.send_message(bot, action.value)

    else:
        raise ValueError(f"unknown action {action.kind}")
    return await _collect(client, bot, act, action.wait, action.idle)


_VALUE_ARGUMENT = {"send": "photo", "text": "text", "press": "label"}


async def _act(client: Any, bot: str, args: argparse.Namespace) -> int:
    action = Action(
        kind=args.command,
        value=getattr(args, _VALUE_ARGUMENT[args.command]),
        as_file=getattr(args, "as_file", False),
        wait=args.wait,
        idle=args.idle,
    )
    replies = await perform(client, bot, action)
    if replies is None:
        print(f'error: no button "{args.label}"', file=sys.stderr)
        return 2
    print("\n\n".join(replies) if replies else "(no reply)")
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Drive the live bot from Telegram (D216).")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("login", help="ask for the phone number and code, then store the session")
    for name, argument, help_text in (
        ("send", "photo", "send PHOTO as a photo and print the replies"),
        ("text", "text", "send TEXT and print the replies"),
        ("press", "label", "press the inline button LABEL on the newest message that has it"),
    ):
        sub = commands.add_parser(name, help=help_text)
        sub.add_argument(argument)
        sub.add_argument("--wait", type=float, default=DEFAULT_WAIT, metavar="S")
        sub.add_argument("--idle", type=float, default=DEFAULT_IDLE, metavar="S")
        if name == "send":
            sub.add_argument("--as-file", action="store_true", help="send PHOTO uncompressed (D222)")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        credentials = load_credentials(read_document())
    except (OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    if args.command == "login":
        asyncio.run(_login(credentials))
        return 0
    return asyncio.run(_run_action(credentials, args))


if __name__ == "__main__":
    sys.exit(main())
