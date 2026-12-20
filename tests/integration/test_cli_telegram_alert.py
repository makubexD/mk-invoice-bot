"""Integration tests for ``invoicebot telegram alert`` (BR-O11, D240)."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest
import yaml
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.cli import main
from invoicebot.settings import Settings

EXAMPLE_CONFIG = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
OWNER_TELEGRAM_ID = 100000001
OTHER_ADMIN_TELEGRAM_ID = 100000002
OTHER_ADMIN_WHATSAPP = "51977777777"
STUCK_TEXT = (
    "🔗 Vigilante del webhook: Telegram sigue sin entregar los mensajes y no pude repararlo. "
    "Mira el registro del equipo."
)
DIED_TEXT = "🔗 Vigilante del webhook: falló antes de terminar. Mira el registro del equipo."

pytestmark = pytest.mark.usefixtures("db_pool")


def _delete_alerts(database_url: str) -> None:
    """Remove the BR-O11 outbox rows and rate-limit claims."""
    with psycopg.connect(database_url) as conn:
        conn.execute("DELETE FROM outbox WHERE payload_json->>'rule_id' = 'BR-O11'")
        conn.execute("DELETE FROM ops_state WHERE key LIKE %s", ("BR-O11:%",))


@pytest.fixture(autouse=True)
def clean_alerts(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], test_database_url: str
) -> Iterator[None]:
    """Start and finish each test with no BR-O11 rows or rate-limit claims."""
    _delete_alerts(test_database_url)
    yield
    _delete_alerts(test_database_url)


def _config_path(
    tmp_path: Path,
    *,
    owner_telegram_id: int | None = OWNER_TELEGRAM_ID,
    extra_admin: bool = False,
) -> Path:
    """Write the example config with Telegram enabled and the requested owner and admin."""
    document: dict[str, Any] = yaml.safe_load(EXAMPLE_CONFIG.read_text(encoding="utf-8"))
    next(channel for channel in document["channels"] if channel["kind"] == "telegram")["enabled"] = True
    owner = document["profiles"]["yo"]
    if owner_telegram_id is None:
        owner.pop("telegram_user_id", None)
    else:
        owner["telegram_user_id"] = owner_telegram_id
    if extra_admin:
        document["profiles"]["segundo"] = {
            **owner,
            "name": "Segundo",
            "legal_name": "SEGUNDO DE EJEMPLO",
            "whatsapp": OTHER_ADMIN_WHATSAPP,
            "telegram_user_id": OTHER_ADMIN_TELEGRAM_ID,
            "preferred_channel": "telegram",
            "admin": True,
        }
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    return path


def _settings(
    tmp_path: Path,
    *,
    database_url: str | None,
    owner_telegram_id: int | None = OWNER_TELEGRAM_ID,
    extra_admin: bool = False,
) -> Settings:
    """Build settings with no secret store, so an alert must not need one."""
    return Settings(
        config_path=_config_path(tmp_path, owner_telegram_id=owner_telegram_id, extra_admin=extra_admin),
        data_dir=tmp_path / "data",
        database_url=database_url,
    )


def _run(settings: Settings, reason: str, shown: list[str], requests: list[httpx.Request]) -> int:
    """Run ``telegram alert`` and record the output and any HTTP request."""

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True, "result": True})

    return main(
        ["telegram", "alert", reason],
        settings=settings,
        show=shown.append,
        http_transport=httpx.MockTransport(handler),
    )


def _alert_rows(database_url: str) -> list[tuple[str, str, str]]:
    """Return the BR-O11 outbox rows as ``(channel, recipient, text)`` in id order."""
    with psycopg.connect(database_url) as conn:
        rows = conn.execute(
            """SELECT channel, "to", payload_json->>'text'
               FROM outbox WHERE payload_json->>'rule_id' = 'BR-O11' ORDER BY id"""
        ).fetchall()
    return [(str(channel), str(to), str(text)) for channel, to, text in rows]


def test_alert_stuck_queues_one_owner_telegram_message_without_http_or_secrets(
    test_database_url: str, tmp_path: Path
) -> None:
    """BR-O11: alert stuck queues one exact message for the owner on telegram, with no HTTP or age store."""
    shown: list[str] = []
    requests: list[httpx.Request] = []

    code = _run(_settings(tmp_path, database_url=test_database_url), "stuck", shown, requests)

    assert code == 0
    assert shown == ["alert queued"]
    assert requests == []
    assert _alert_rows(test_database_url) == [("telegram", "yo", STUCK_TEXT)]


def test_alert_stuck_twice_inside_the_window_adds_no_row(test_database_url: str, tmp_path: Path) -> None:
    """BR-O11: a second alert stuck inside the window adds no row and prints alert already sent."""
    settings = _settings(tmp_path, database_url=test_database_url)
    requests: list[httpx.Request] = []
    first: list[str] = []

    assert _run(settings, "stuck", first, requests) == 0
    shown: list[str] = []
    code = _run(settings, "stuck", shown, requests)

    assert code == 0
    assert first == ["alert queued"]
    assert shown == ["alert already sent"]
    assert len(_alert_rows(test_database_url)) == 1


def test_alert_died_right_after_stuck_adds_its_own_row(test_database_url: str, tmp_path: Path) -> None:
    """BR-O11: each reason has its own window, so died right after stuck queues another row."""
    settings = _settings(tmp_path, database_url=test_database_url)
    requests: list[httpx.Request] = []

    assert _run(settings, "stuck", [], requests) == 0
    shown: list[str] = []
    code = _run(settings, "died", shown, requests)

    assert code == 0
    assert shown == ["alert queued"]
    assert _alert_rows(test_database_url) == [
        ("telegram", "yo", STUCK_TEXT),
        ("telegram", "yo", DIED_TEXT),
    ]


def test_another_admin_profile_gets_no_row(test_database_url: str, tmp_path: Path) -> None:
    """BR-O11: the alert goes to the owner only, never to another admin profile."""
    settings = _settings(tmp_path, database_url=test_database_url, extra_admin=True)
    shown: list[str] = []

    assert _run(settings, "stuck", shown, []) == 0

    assert shown == ["alert queued"]
    assert _alert_rows(test_database_url) == [("telegram", "yo", STUCK_TEXT)]


def test_owner_without_telegram_user_id_exits_two_without_a_row(
    test_database_url: str, tmp_path: Path
) -> None:
    """BR-O11: an owner profile without telegram_user_id exits 2 and queues nothing."""
    settings = _settings(tmp_path, database_url=test_database_url, owner_telegram_id=None)

    with pytest.raises(SystemExit) as exit_info:
        _run(settings, "stuck", [], [])

    assert exit_info.value.code == 2
    assert _alert_rows(test_database_url) == []


def test_alert_without_database_url_exits_two(tmp_path: Path) -> None:
    """BR-O11: telegram alert without DATABASE_URL exits 2."""
    settings = _settings(tmp_path, database_url=None)

    with pytest.raises(SystemExit) as exit_info:
        _run(settings, "stuck", [], [])

    assert exit_info.value.code == 2


def test_unknown_reason_exits_two(test_database_url: str, tmp_path: Path) -> None:
    """BR-O11: a reason outside the known keys exits 2 before touching the database."""
    settings = _settings(tmp_path, database_url=test_database_url)

    with pytest.raises(SystemExit) as exit_info:
        _run(settings, "unknown", [], [])

    assert exit_info.value.code == 2
    assert _alert_rows(test_database_url) == []
