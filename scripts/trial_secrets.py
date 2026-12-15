"""Store the trial bot's Telegram token and make the trial stack's other secrets (turn-on).

Usage: ``TRIAL_ROOT=<dir> uv run python scripts/trial_secrets.py``

The master copies stay in ``TRIAL_ROOT`` for this user. The containers read their own copies in
``TRIAL_ROOT/config``, owned by the container's user. Both are mode 600. The database password is made
once in ``TRIAL_ROOT/db`` (mode 600, as the live stack's) and never written in the repository.
Run it again after editing the master ``secrets.age`` with ``secrets_edit.py``; Enter keeps the stored token.
"""

from __future__ import annotations

import getpass
import os
import re
import secrets
import subprocess
import sys
import warnings
from collections.abc import Mapping
from pathlib import Path

import pyrage  # type: ignore[import-untyped]  # pyrage ships no type information
import secrets_edit
import yaml

REPO_DIR = Path(__file__).resolve().parents[1]
#: The live stack's default folder (deploy.sh); ``LIVE_ROOT`` moves it.
DEFAULT_LIVE_ROOT = "~/.local/share/invoicebot"
DEFAULT_TRIAL_ROOT = "~/.local/share/invoicebot-trial"
IDENTITY_FILE = "age-identity.txt"
SECRETS_FILE = "secrets.age"
DB_DIR = "db"
DB_PASSWORD_FILE = "postgres-password"  # noqa: S105 - a file name, not a password
DB_PGPASS_FILE = "pgpass"
DB_USER = "invoicebot"
#: The image's ``bot`` user (deploy/Dockerfile).
CONTAINER_OWNER = "10001:10001"
TOKEN_PATTERN = re.compile(r"[0-9]{5,20}:[A-Za-z0-9_-]{30,}")
PROMPT = "Pega el token del bot de PRUEBA, nunca el del bot real (Enter: conservar el guardado): "


def trial_root(env: Mapping[str, str]) -> Path:
    """Return the trial folder, refusing one inside the repository or the live folder."""
    root = Path(env.get("TRIAL_ROOT") or DEFAULT_TRIAL_ROOT).expanduser().resolve()
    live = Path(env.get("LIVE_ROOT") or DEFAULT_LIVE_ROOT).expanduser().resolve()
    if root.is_relative_to(REPO_DIR) or root.is_relative_to(live):
        raise ValueError("TRIAL_ROOT debe estar fuera del repositorio y de la carpeta del bot real")
    return root


def store_token(root: Path, token: str) -> None:
    """Write ``token`` and any missing secret to the master store; an empty token keeps the stored one."""
    identity_path = root / IDENTITY_FILE
    if not identity_path.exists():
        _write_private(identity_path, f"{pyrage.x25519.Identity.generate()}\n".encode())
    identity = secrets_edit.load_identity(identity_path)
    store = secrets_edit.decrypt(root / SECRETS_FILE, identity)
    if token:
        if not TOKEN_PATTERN.fullmatch(token):
            raise ValueError("Eso no parece un token de bot; cópialo otra vez desde BotFather")
        store["telegram_bot_token"] = token
    elif "telegram_bot_token" not in store:
        raise ValueError("Todavía no hay un token guardado; pega el del bot de prueba")
    store.setdefault("telegram_webhook_secret", secrets.token_urlsafe(48))
    store.setdefault("sender_hash_key", secrets.token_hex(32))
    secrets_edit.write_encrypted(root / SECRETS_FILE, store, identity.to_public())


def publish(root: Path) -> None:
    """Copy the master store and identity to ``config/`` and give them to the container's user."""
    config = root / "config"
    config.mkdir(exist_ok=True)
    # The container's user must be able to enter the folder.
    config.chmod(0o755)
    copies = []
    for name in (IDENTITY_FILE, SECRETS_FILE):
        copy = config / name
        # An earlier copy belongs to the container's user: replace it, never write into it.
        copy.unlink(missing_ok=True)
        _write_private(copy, (root / name).read_bytes())
        copies.append(str(copy))
    subprocess.run(["podman", "unshare", "chown", CONTAINER_OWNER, *copies], check=True)  # noqa: S603, S607 - fixed program, paths built here


def ensure_db_password(root: Path) -> None:
    """Make the database password once in ``db/`` beside the secrets; ``pgpass`` goes to the container."""
    folder = root / DB_DIR
    folder.mkdir(exist_ok=True)
    folder.chmod(0o700)
    password_path, pgpass_path = folder / DB_PASSWORD_FILE, folder / DB_PGPASS_FILE
    if not password_path.exists():
        _write_private(password_path, f"{secrets.token_hex(32)}\n".encode())
    if not pgpass_path.exists():
        # Also the way back when an earlier run stopped between the two files.
        password = password_path.read_text(encoding="utf-8").strip()
        _write_private(pgpass_path, f"*:*:*:{DB_USER}:{password}\n".encode())
    subprocess.run(["podman", "unshare", "chown", CONTAINER_OWNER, str(pgpass_path)], check=True)  # noqa: S603, S607 - fixed program, path built here


def _write_private(path: Path, content: bytes) -> None:
    """Create ``path`` with mode 600 and never over an existing file."""
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as handle:
        handle.write(content)


def main() -> int:
    """Ask for the token with hidden input and write the trial secrets; return the exit code."""
    try:
        root = trial_root(os.environ)
        root.mkdir(parents=True, exist_ok=True)
        # As the live folder: its ids are no other user's business.
        root.chmod(0o700)
        with warnings.catch_warnings():
            # Without a terminal getpass would echo the token: fail instead.
            warnings.simplefilter("error", getpass.GetPassWarning)
            token = getpass.getpass(PROMPT).strip()
        store_token(root, token)
        publish(root)
        ensure_db_password(root)
    except getpass.GetPassWarning:
        print("error: ejecútalo en una terminal", file=sys.stderr)
        return 1
    except yaml.YAMLError:
        # The parser's message quotes the decrypted text.
        print("error: el archivo de secretos no se puede leer", file=sys.stderr)
        return 1
    except (OSError, ValueError, subprocess.CalledProcessError, pyrage.DecryptError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"Listo. Los secretos de prueba están en {root}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
