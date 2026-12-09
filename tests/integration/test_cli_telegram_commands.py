"""Integration test for ``invoicebot telegram commands`` with a database person (R-K15, R-K21)."""

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pyrage
import pytest
import pytest_asyncio
import yaml
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.cli import main
from invoicebot.kernel.store import add_db_person, db_now, sync_config_people
from invoicebot.pipeline.commands import menu_entries
from invoicebot.settings import Settings

pytestmark = pytest.mark.asyncio(loop_scope="session")

EXAMPLE_CONFIG = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
DB_PERSON_TELEGRAM_ID = 55
#: The synthetic Telegram id of the admin in ``config/example.yaml``.
CONFIG_ADMIN_TELEGRAM_ID = 100000001


def _commands(entries: list[tuple[str, str]]) -> list[dict[str, str]]:
    """Return the ``setMyCommands`` form of Menú entries."""
    return [{"command": name, "description": description} for name, description in entries]


def _settings(tmp_path: Path, database_url: str) -> Settings:
    """Build settings with Telegram on, the admin module enabled and a synthetic age store."""
    document = yaml.safe_load(EXAMPLE_CONFIG.read_text(encoding="utf-8"))
    next(c for c in document["channels"] if c["kind"] == "telegram")["enabled"] = True
    config_path = tmp_path / "config.yaml"
    config_path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    (tmp_path / "erp.yaml").write_text("enabled: [admin]\n", encoding="utf-8")
    identity = pyrage.x25519.Identity.generate()
    identity_path = tmp_path / "identity.txt"
    identity_path.write_text(str(identity), encoding="utf-8")
    secrets_path = tmp_path / "secrets.age"
    plaintext = yaml.safe_dump({"telegram_bot_token": "synthetic-bot-token"}).encode("utf-8")
    secrets_path.write_bytes(pyrage.encrypt(plaintext, [identity.to_public()]))
    return Settings(
        config_path=config_path,
        data_dir=tmp_path / "data",
        secrets_path=secrets_path,
        age_identity_path=identity_path,
        database_url=database_url,
    )


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def no_people(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """Start with empty people and grants."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM k_grants")
        await conn.execute("DELETE FROM k_people")


async def test_commands_gives_a_database_person_without_commands_only_ayuda(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], test_database_url: str, tmp_path: Path
) -> None:
    """R-K15 that chat gets exactly ``ayuda``; the config people's Menús stay as before."""
    async with db_pool.connection() as conn:
        now = await db_now(conn)
        await sync_config_people(conn, {"yo": "Yo"}, now)
        await add_db_person(conn, "Pia", telegram_user_id=DB_PERSON_TELEGRAM_ID, now=now)
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"ok": True, "result": True})

    settings = _settings(tmp_path, test_database_url)
    # main() runs its own event loop, so it needs a thread without one.
    code = await asyncio.to_thread(
        main, ["telegram", "commands"], settings=settings, http_transport=httpx.MockTransport(handler)
    )

    assert code == 0
    chat = {"type": "chat", "chat_id": DB_PERSON_TELEGRAM_ID}
    assert [b["commands"] for b in bodies if b["scope"] == chat] == [
        [{"command": "ayuda", "description": "Ver qué puedes hacer"}]
    ]
    default, admin, _ = bodies
    assert default == {"commands": _commands(menu_entries(False)), "scope": {"type": "default"}}
    assert admin["scope"] == {"type": "chat", "chat_id": CONFIG_ADMIN_TELEGRAM_ID}
    assert admin["commands"] == _commands(
        [*menu_entries(True), ("admin", "Personas y permisos"), ("guia_admin", "Guía del administrador")]
    )
